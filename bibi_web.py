#!/usr/bin/env python3
r"""Use Bibi from your phone: a small web page that runs on this PC.

    python bibi_web.py                 (or: ai web)
    python bibi_web.py --allow-admin   also allow the Tasks tab and the 'ai bibi admin' menu from the phone

It starts the real Bibi (bibi.py) in the background and shows her text in your
phone's browser, with a box to type in. So PIN login, memory, work mode, the
y/n approvals and 'ai bibi tasks' all work exactly as on the PC.

Safety:
  * it listens only on your Tailscale address (100.x.x.x), never on the open internet;
  * only Tailscale addresses (and this PC itself) are let in;
  * you must open the link that has the secret key. The key is in
    Private_Info_BiBi\web_key.txt (delete that file to make a new one);
  * then every person logs in with their name and PIN, exactly like 'ai bibi'.
    Each login gets its own Bibi, so people never see each other's chat;
  * 5 wrong PINs in a row lock that name for 60 seconds.
Needs only Python and Tailscale on the PC and the phone. No extra packages.
"""
import argparse
import codecs
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
DATA = Path(os.getenv("BIBI_DATA") or r"C:\Tools\Private_Info_BiBi")
TAILNET = ipaddress.ip_network("100.64.0.0/10")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
MAX_BUFFER = 2_000_000
USERS = DATA / "users"
IDLE_SECONDS = 12 * 3600       # a login that is not used for this long is closed
MAX_FAILS, LOCK_SECONDS = 5, 60


def slugify(name):             # same rule as bibi.py
    s = "".join(c.lower() if c.isalnum() else "_" for c in name.strip())
    return "_".join(p for p in s.split("_") if p)[:40]


def hash_pin(pin, salt_hex):   # same rule as bibi.py
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt_hex), 100_000).hex()


def profile_file(name):
    return USERS / f"user_{slugify(name)}.json"


class Session:
    """One running Bibi process and everything it printed so far."""

    def __init__(self, args, script, user=None):
        extra = {"BIBI_WEB_USER": user} if user else {}
        env = dict(os.environ, **extra, BIBI_WEB="1", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
                   LLM_URL=os.getenv("LLM_URL", "http://localhost:1234/v1"),
                   LLM_MODEL=os.getenv("LLM_MODEL", "google/gemma-4-e4b"))
        self.proc = subprocess.Popen([sys.executable, "-u", str(script), *args], cwd=HERE, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, bufsize=0)
        self.text = ""
        self.base = 0          # characters dropped from the start when the buffer got too long
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            chunk = os.read(self.proc.stdout.fileno(), 4096)
            if not chunk:
                break
            self._add(dec.decode(chunk).replace("\r\n", "\n").replace("\r", "\n"))
        self._add("\n[Bibi has stopped. Tap Bibi chat to start again.]\n")

    def _add(self, s):
        s = ANSI.sub("", s)
        with self.lock:
            self.text += s
            if len(self.text) > MAX_BUFFER:
                cut = len(self.text) - MAX_BUFFER // 2
                self.text, self.base = self.text[cut:], self.base + cut

    def alive(self):
        return self.proc.poll() is None

    def send(self, line, echo=True):
        if not self.alive():
            return False
        if echo:
            self._add(line + "\n")
        try:
            self.proc.stdin.write((line + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except OSError:
            return False
        return True

    def since(self, pos):
        with self.lock:
            start = max(pos - self.base, 0)
            return self.text[start:], self.base + len(self.text)

    def stop(self):
        if self.alive():
            self.proc.kill()


class Login:
    """One person who is logged in, with their own Bibi process."""

    def __init__(self, name, setup):
        self.name, self.setup = name, setup      # setup: must still choose a PIN
        self.session, self.mode = None, None
        self.last = time.time()


class App:
    def __init__(self, key, allow_admin, script):
        self.key, self.allow_admin, self.script = key, allow_admin, script
        self.logins = {}       # token -> Login
        self.fails = {}        # (ip, slug) -> [count, locked_until]
        self.lock = threading.Lock()

    # ----- logins -----
    def get(self, token):
        with self.lock:
            now = time.time()
            for t, lg in list(self.logins.items()):
                if now - lg.last > IDLE_SECONDS:
                    self._drop(t)
            lg = self.logins.get(token)
            if lg:
                lg.last = now
            return lg

    def _drop(self, token):                      # caller holds the lock
        lg = self.logins.pop(token, None)
        if lg and lg.session:
            lg.session.stop()

    def logout(self, token):
        with self.lock:
            self._drop(token)

    def login(self, ip, name, pin):
        """Returns (ok, message, token, setup). Same checks as 'ai bibi'."""
        slug = slugify(name)
        bad = (False, "Wrong name or PIN.", None, False)
        if not slug:
            return bad
        k = (ip, slug)
        with self.lock:
            until = self.fails.get(k, [0, 0])[1]
            if until > time.time():
                wait = int(until - time.time()) + 1
                return (False, f"Too many tries. Wait {wait} seconds.", None, False)
        mem = None
        try:
            mem = json.loads(profile_file(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        ok = False
        if isinstance(mem, dict):
            rec = mem.get("pin")
            if rec:
                try:
                    ok = hmac.compare_digest(hash_pin(pin, rec["salt"]), rec["hash"])
                except (KeyError, ValueError, TypeError):
                    ok = False
            else:        # no PIN yet (new profile, or reset by the admin): same as on the PC
                ok = True
        if not ok:
            time.sleep(1)
            with self.lock:
                count = self.fails.get(k, [0, 0])[0] + 1
                self.fails[k] = [0, time.time() + LOCK_SECONDS] if count >= MAX_FAILS else [count, 0]
            return bad
        with self.lock:
            self.fails.pop(k, None)
            # one Bibi per person: two processes must never write the same profile
            for t, lg in list(self.logins.items()):
                if slugify(lg.name) == slug:
                    self._drop(t)
            token = secrets.token_urlsafe(32)
            setup = bool(mem.get("pin_pending"))
            self.logins[token] = Login(str(mem.get("name") or name).strip(), setup)
        return True, "", token, setup

    def set_pin(self, lg, pin):
        """First-time PIN (or after an admin reset). Empty = no PIN, like on the PC."""
        if pin and len(pin) < 4:
            return False, "Use at least 4 characters."
        path = profile_file(lg.name)
        try:
            mem = json.loads(path.read_text(encoding="utf-8"))
            if pin:
                salt = os.urandom(16).hex()
                mem["pin"] = {"salt": salt, "hash": hash_pin(pin, salt)}
            else:
                mem["pin"] = None
            mem["pin_pending"] = False
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(mem, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        except (OSError, ValueError):
            return False, "Could not save the PIN."
        lg.setup = False
        return True, ""

    def can_tasks(self, lg):
        """Tasks are allowed from the phone with --allow-admin, or for a person whose profile has
        the "admin" (no folder limit) work right. Tasks still asks for the admin PIN."""
        if self.allow_admin:
            return True
        try:
            mem = json.loads(profile_file(lg.name).read_text(encoding="utf-8"))
            work = mem.get("work")
            return isinstance(work, dict) and str(work.get("folder", "")).strip().lower() == "admin"
        except (OSError, ValueError, AttributeError):
            return False

    # ----- Bibi process -----
    def start(self, lg, mode):
        modes = {"chat": []}                     # everybody starts with chat only
        if self.can_tasks(lg):                   # Tasks: --allow-admin, or the unrestricted "admin" work right
            modes["tasks"] = ["tasks"]
        if self.allow_admin:                     # Admin menu: only if the PC was started with --allow-admin
            modes["admin"] = ["admin"]
        if mode not in modes or lg.setup:
            return False
        with self.lock:
            if lg.session:
                lg.session.stop()
            lg.session = Session(modes[mode], self.script, user=lg.name if mode == "chat" else None)
            lg.mode = mode
        return True


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Bibi</title><style>
:root{--bg:#fff;--fg:#1b1b1f;--card:#f2f2f6;--acc:#5b5bd6;--line:#d9d9e0}
@media(prefers-color-scheme:dark){:root{--bg:#101014;--fg:#ececf1;--card:#1b1b22;--line:#2c2c36}}
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--fg);font:16px system-ui,sans-serif;display:flex;flex-direction:column;
padding:env(safe-area-inset-top) 0 env(safe-area-inset-bottom)}
header{display:flex;gap:6px;padding:8px;border-bottom:1px solid var(--line);flex-wrap:wrap;align-items:center}
button{background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:10px;padding:9px 12px;font:inherit}
button.p{background:var(--acc);color:#fff;border-color:var(--acc)}
input{font:inherit;padding:10px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--fg);min-width:0}
.hide{display:none!important}
#gate{flex:1;display:flex;align-items:center;justify-content:center;padding:16px}
#gate form{width:100%;max-width:320px;display:flex;flex-direction:column;gap:10px}
#gate h1{margin:0 0 4px;font-size:22px}#gate p{margin:0;opacity:.7;font-size:14px}
#err{color:#d33;min-height:1.2em;font-size:14px}
#chat{flex:1;display:flex;flex-direction:column;min-height:0}
#log{flex:1;overflow:auto;margin:0;padding:10px;white-space:pre-wrap;word-wrap:break-word;
font:14px ui-monospace,Menlo,Consolas,monospace}
#bar{display:flex;gap:6px;padding:8px;border-top:1px solid var(--line)}
#in{flex:1}
#quick{display:flex;gap:6px;padding:0 8px 8px}
</style></head><body>
<div id="gate" class="hide"><form id="lf">
<h1 id="gt">Bibi</h1><p id="gp">Log in with your name and PIN.</p>
<input id="nm" placeholder="Your name" autocomplete="username" autocapitalize="none">
<input id="pn" type="password" placeholder="PIN" autocomplete="current-password">
<input id="pn2" type="password" placeholder="Repeat PIN" class="hide" autocomplete="new-password">
<div id="err"></div>
<button class="p" type="submit" id="go">Log in</button>
<button type="button" id="skip" class="hide">Skip (no PIN)</button>
</form></div>
<div id="chat" class="hide">
<header><button onclick="start('chat')">Bibi chat</button>
ADMINBTN<span id="st" style="margin-left:auto;opacity:.6;font-size:13px"></span>
<span id="who" style="opacity:.8;font-size:13px"></span><button onclick="logout()">Log out</button></header>
<pre id="log">Tap Bibi chat to start.</pre>
<div id="quick"><button onclick="q('y')">y</button><button onclick="q('n')">n</button>
<button onclick="q('')">Enter</button><button onclick="q('/back')">/back</button><button onclick="q('/work')">/work</button></div>
<div id="bar"><input id="in" autocomplete="off" autocapitalize="none" placeholder="Type here">
<button class="p" onclick="send()">Send</button></div></div>
<script>
const $=id=>document.getElementById(id);
let pos=0,busy=false,timer=null,setup=false;
const log=$('log'),inp=$('in'),st=$('st');
async function api(path,body){const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
if(r.status==401||r.status==403){const d=await r.json().catch(()=>({}));if(d.error==='login')showGate();throw 0}return r.json()}
function showGate(sp,name){clearInterval(timer);timer=null;$('chat').classList.add('hide');$('gate').classList.remove('hide');
setup=!!sp;$('pn2').classList.toggle('hide',!sp);$('skip').classList.toggle('hide',!sp);$('nm').classList.toggle('hide',!!sp);
$('gt').textContent=sp?'Welcome'+(name?', '+name:'')+'!':'Bibi';
$('gp').textContent=sp?'Choose your own PIN (at least 4 characters).':'Log in with your name and PIN.';
$('go').textContent=sp?'Save PIN':'Log in';$('pn').placeholder=sp?'New PIN':'PIN';$('pn').value=$('pn2').value='';$('err').textContent='';
$('pn').autocomplete=sp?'new-password':'current-password';(sp?$('pn'):$('nm')).focus()}
function showChat(name,tasks){const tb=$('tb');if(tb)tb.classList.toggle('hide',!tasks);$('gate').classList.add('hide');$('chat').classList.remove('hide');$('who').textContent=name;
pos=0;log.textContent='Tap Bibi chat to start.';if(!timer)timer=setInterval(poll,500);poll()}
async function boot(){const d=await fetch('/me').then(r=>r.json()).catch(()=>({}));
if(!d.user)return showGate();if(d.setup)return showGate(true,d.user);showChat(d.user,d.tasks)}
$('lf').addEventListener('submit',async e=>{e.preventDefault();$('err').textContent='';
const r=await fetch(setup?'/setpin':'/login',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify(setup?{pin:$('pn').value,pin2:$('pn2').value}:{name:$('nm').value,pin:$('pn').value})}).then(r=>r.json()).catch(()=>({error:'No connection.'}));
$('pn').value=$('pn2').value='';
if(r.error){$('err').textContent=r.error;return}
if(r.setup)return showGate(true,r.user);showChat(r.user,r.tasks)});
$('skip').onclick=async()=>{const r=await fetch('/setpin',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin:'',pin2:''})}).then(r=>r.json());
if(r.error){$('err').textContent=r.error;return}showChat(r.user,r.tasks)};
async function logout(){await fetch('/logout',{method:'POST'});log.textContent='';showGate()}
async function start(m){const r=await api('/start',{mode:m});if(r.ok){pos=0;log.textContent=''}}
function secret(){const t=log.textContent.split('\n').pop();return /\bpin\b[^\n]*:\s*$/i.test(t)}
async function send(v){const txt=v===undefined?inp.value:v,s=secret();if(v===undefined)inp.value='';await api('/send',{text:txt,secret:s});poll()}
function q(v){send(v)}
inp.addEventListener('keydown',e=>{if(e.key==='Enter')send()});
async function poll(){if(busy)return;busy=true;try{const d=await api('/out?pos='+pos);
if(d.reset){pos=0;log.textContent=''}
if(d.text){const atEnd=log.scrollHeight-log.scrollTop-log.clientHeight<80;log.textContent+=d.text;if(atEnd)log.scrollTop=log.scrollHeight}
pos=d.pos;st.textContent=d.alive?'● running':'○ stopped';inp.type=secret()?'password':'text'}catch(e){}busy=false}
boot();
</script></body></html>"""


def make_handler(app):
    class H(BaseHTTPRequestHandler):
        server_version = "BibiWeb"

        def log_message(self, *a):
            pass

        def _ip_ok(self):
            try:
                ip = ipaddress.ip_address(self.client_address[0])
            except ValueError:
                return False
            return ip in TAILNET or ip.is_loopback

        def _send(self, code, body, ctype="application/json", headers=()):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _json(self, obj, code=200, headers=()):
            self._send(code, json.dumps(obj), headers=headers)

        def _cookie(self, name):
            c = SimpleCookie(self.headers.get("Cookie", ""))
            return c[name].value if name in c else ""

        def _authed(self):                      # the secret link was opened on this device
            return hmac.compare_digest(self._cookie("bibi_key").encode(), app.key.encode())

        def _who(self):                         # the person who is logged in, or None
            tok = self._cookie("bibi_session")
            return (tok, app.get(tok)) if tok else (None, None)

        def _gate(self):
            """IP + secret link + login. Returns the Login, or None after answering."""
            if not self._ip_ok():
                self._json({"error": "forbidden"}, 403)
                return None
            if not self._authed():
                self._json({"error": "no access"}, 401)
                return None
            lg = self._who()[1]
            if not lg:
                self._json({"error": "login"}, 401)
            return lg

        def do_GET(self):
            u = urlparse(self.path)
            if not self._ip_ok():
                return self._send(403, "Forbidden", "text/plain")
            if u.path == "/":
                key = parse_qs(u.query).get("key", [""])[0]
                if key:  # first visit with the secret link: set the cookie, hide the key
                    if hmac.compare_digest(key.encode(), app.key.encode()):
                        return self._send(302, "", "text/plain", [
                            ("Location", "/"),
                            ("Set-Cookie", f"bibi_key={app.key}; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000")])
                    time.sleep(1)
                    return self._send(403, "Wrong key.", "text/plain")
                if not self._authed():
                    return self._send(401, "Open the link that contains ?key=... (see the PC window).", "text/plain")
                btn = ('<button id="tb" class="hide" onclick="start(\'tasks\')">Tasks</button>'
                       + ('<button onclick="start(\'admin\')">Admin</button>' if app.allow_admin else ""))
                return self._send(200, PAGE.replace("ADMINBTN", btn), "text/html")
            if u.path == "/me":
                if not self._authed():
                    return self._json({"error": "no access"}, 401)
                lg = self._who()[1]
                return self._json({"user": lg.name if lg else None, "setup": bool(lg and lg.setup),
                                   "tasks": bool(lg and app.can_tasks(lg))})
            if u.path == "/out":
                lg = self._gate()
                if not lg:
                    return
                s = lg.session
                if not s:
                    return self._json({"text": "", "pos": 0, "alive": False})
                try:
                    pos = int(parse_qs(u.query).get("pos", ["0"])[0] or 0)
                except ValueError:
                    pos = 0
                text, new = s.since(pos)
                return self._json({"text": text, "pos": new, "alive": s.alive(), "reset": pos > new})
            self._send(404, "Not found", "text/plain")

        def do_POST(self):
            if not self._ip_ok():
                return self._json({"error": "forbidden"}, 403)
            if not self._authed():
                return self._json({"error": "no access"}, 401)
            try:
                n = min(int(self.headers.get("Content-Length", "0")), 20000)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except (ValueError, OSError):
                return self._json({"error": "bad request"}, 400)

            if self.path == "/login":
                ok, msg, tok, setup = app.login(self.client_address[0], str(body.get("name", "")),
                                                str(body.get("pin", "")))
                if not ok:
                    return self._json({"error": msg}, 401)
                lg = app.get(tok)
                return self._json({"ok": True, "user": lg.name, "setup": setup, "tasks": app.can_tasks(lg)}, headers=[
                    ("Set-Cookie", f"bibi_session={tok}; Path=/; HttpOnly; SameSite=Strict")])
            if self.path == "/logout":
                app.logout(self._who()[0] or "")
                return self._json({"ok": True}, headers=[
                    ("Set-Cookie", "bibi_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")])

            lg = self._gate()
            if not lg:
                return
            if self.path == "/setpin":
                if not lg.setup:
                    return self._json({"error": "No PIN change needed."}, 400)
                pin, pin2 = str(body.get("pin", "")), str(body.get("pin2", ""))
                if pin != pin2:
                    return self._json({"error": "The two PINs did not match."}, 400)
                ok, msg = app.set_pin(lg, pin)
                return self._json({"ok": True, "user": lg.name} if ok else {"error": msg}, 200 if ok else 400)
            if self.path == "/start":
                return self._json({"ok": app.start(lg, str(body.get("mode", "")))})
            if self.path == "/send":
                s = lg.session
                ok = bool(s) and s.send(str(body.get("text", "")).replace("\n", " "),
                                        echo=not body.get("secret"))
                return self._json({"ok": ok})
            self._json({"error": "not found"}, 404)

    return H


def tailscale_ip():
    for cmd in (["tailscale", "ip", "-4"], [r"C:\Program Files\Tailscale\tailscale.exe", "ip", "-4"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.split()
            if out and ipaddress.ip_address(out[0]) in TAILNET:
                return out[0]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if ipaddress.ip_address(info[4][0]) in TAILNET:
                return info[4][0]
    except OSError:
        pass
    return None


def load_key():
    f = DATA / "web_key.txt"
    if f.exists() and f.read_text().strip():
        return f.read_text().strip()
    DATA.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(24)
    f.write_text(key)
    return key


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", help="address to listen on (default: this PC's Tailscale address)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--allow-admin", action="store_true", help="allow the admin menu from the phone")
    ap.add_argument("--script", default=str(HERE / "bibi.py"), help=argparse.SUPPRESS)
    a = ap.parse_args()
    host = a.host or tailscale_ip()
    if not host:
        sys.exit("Could not find this PC's Tailscale address. Is Tailscale running and signed in?\n"
                 "Find it with:  tailscale ip -4   then run:  python bibi_web.py --host THAT_ADDRESS")
    key = load_key()
    app = App(key, a.allow_admin, a.script)
    srv = ThreadingHTTPServer((host, a.port), make_handler(app))
    print("Bibi web is running. Open this link on your phone (Tailscale must be on):\n")
    print(f"    http://{host}:{a.port}/?key={key}\n")
    print("Keep that link private. Everyone then logs in with their name and PIN.")
    print("Press Ctrl+C here to stop.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for lg in list(app.logins.values()):
            if lg.session:
                lg.session.stop()


if __name__ == "__main__":
    main()