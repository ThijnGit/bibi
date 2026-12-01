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


BUSY_ON, BUSY_OFF = "\x11", "\x12"   # bibi.py prints these when it starts / stops answering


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
        self.busy = False      # Bibi is answering right now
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
        self.busy = False
        self._add("\n[Bibi has stopped. Tap Chat to start again.]\n")

    def _add(self, s):
        s = ANSI.sub("", s)
        if BUSY_ON in s or BUSY_OFF in s:
            self.busy = s.rfind(BUSY_ON) > s.rfind(BUSY_OFF)
            s = s.replace(BUSY_ON, "").replace(BUSY_OFF, "")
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
        if echo and not self.busy:   # while Bibi answers, bibi.py shows the line itself, in the right place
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

    def agenda_ok(self):
        """Agenda mode is offered when the admin put the Google client file in place."""
        return (DATA / "agenda" / "client_secret.json").is_file()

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
        if self.agenda_ok():                     # Agenda: Google Calendar (needs the client file, see AGENDA_SETUP.md)
            modes["agenda"] = ["agenda"]
        if self.can_tasks(lg):                   # Tasks: --allow-admin, or the unrestricted "admin" work right
            modes["tasks"] = ["tasks"]
        if self.allow_admin:                     # Admin menu: only if the PC was started with --allow-admin
            modes["admin"] = ["admin"]
        if mode not in modes or lg.setup:
            return False
        with self.lock:
            if lg.session:
                lg.session.stop()
            lg.session = Session(modes[mode], self.script, user=lg.name if mode in ("chat", "agenda") else None)
            lg.mode = mode
        return True


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#1d6e68">
<title>Bibi</title><style>
:root{color-scheme:light dark;--bg:#e9f0ee;--panel:#f8fbfa;--bot:#fff;--ink:#14302b;--mut:#4b6862;--acc:#1d6e68;--on:#fff;--line:#cfdcd8;--bad:#b3261e}
@media(prefers-color-scheme:dark){:root{--bg:#0d1817;--panel:#132321;--bot:#172a28;--ink:#e2eeeb;--mut:#8aa8a1;--acc:#4fbfb1;--on:#07201d;--line:#223936;--bad:#ff8a80}}
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--ink);font:16px/1.5 ui-rounded,"Avenir Next","Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;
display:flex;flex-direction:column;height:100dvh;padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)}
button{font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:12px;padding:9px 14px;cursor:pointer}
button.p{background:var(--acc);color:var(--on);border-color:var(--acc);font-weight:600}
input{font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:12px;padding:12px 14px;min-width:0}
:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.hide{display:none!important}
#gate{flex:1;display:flex;align-items:center;justify-content:center;padding:20px}
#gate form{width:100%;max-width:340px;background:var(--panel);border:1px solid var(--line);border-radius:22px;padding:26px 22px;display:flex;flex-direction:column;gap:12px}
#gate h1{margin:0;font-size:28px;line-height:1.2}#gate p{margin:0 0 4px;color:var(--mut);font-size:15px}
#err{color:var(--bad);min-height:1.3em;font-size:14px}
#chat{flex:1;display:flex;flex-direction:column;min-height:0}
header{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;padding:10px 14px;background:var(--panel);border-bottom:1px solid var(--line)}
#dot{width:9px;height:9px;border-radius:50%;background:var(--mut);opacity:.5}#dot.on{background:var(--acc);opacity:1}
.brand{font-size:19px;font-weight:700}
#who{margin-left:auto;color:var(--mut);font-size:14px}
header .ghost{background:none;border-color:transparent;color:var(--mut);padding:6px 8px;font-size:14px}
#tabs{order:5;width:100%;display:flex;gap:2px;background:var(--bg);border-radius:13px;padding:3px}
#tabs button{flex:1;border:0;background:none;color:var(--mut);font-weight:600;padding:7px 12px;border-radius:10px}
#tabs button.on{background:var(--panel);color:var(--ink);box-shadow:0 1px 2px rgba(0,0,0,.14)}
#log{flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:10px;padding:16px max(14px,calc((100% - 720px)/2))}
.me,.bot{white-space:pre-wrap;overflow-wrap:anywhere;padding:10px 14px}
.me{align-self:flex-end;max-width:85%;background:var(--acc);color:var(--on);border-radius:18px 18px 4px 18px}
.bot a{color:var(--acc);word-break:break-all}
.bot{align-self:flex-start;max-width:92%;background:var(--bot);border:1px solid var(--line);border-radius:18px 18px 18px 4px}
.plain .bot{align-self:stretch;max-width:100%;border-radius:12px;font:13.5px/1.45 ui-monospace,"SF Mono",Menlo,Consolas,monospace}
.note{align-self:flex-start;color:var(--mut);font-size:13px;padding:0 6px}
.hint{margin:auto;color:var(--mut);text-align:center}
#bar{display:flex;align-items:center;gap:8px;padding:10px max(14px,calc((100% - 720px)/2)) 12px;background:var(--panel);border-top:1px solid var(--line)}
#in{flex:1;border-radius:24px;padding:12px 18px}
#sd,#stop{width:46px;height:46px;padding:0;border-radius:50%;display:flex;align-items:center;justify-content:center;flex:none}
#sd svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round}
#stop svg{width:18px;height:18px;fill:currentColor}
</style></head><body>
<div id="gate" class="hide"><form id="lf">
<h1 id="gt">Bibi</h1><p id="gp">Log in with your name and PIN.</p>
<input id="nm" placeholder="Your name" autocomplete="username" autocapitalize="none">
<input id="pn" type="password" placeholder="PIN" autocomplete="current-password">
<input id="pn2" type="password" placeholder="Repeat PIN" class="hide" autocomplete="new-password">
<div id="err" role="alert"></div>
<button class="p" type="submit" id="go">Log in</button>
<button type="button" id="skip" class="hide">Skip (no PIN)</button>
</form></div>
<div id="chat" class="hide">
<header><span id="dot" title="Bibi has stopped"></span><span class="brand">Bibi</span>
<span id="who"></span><button class="ghost" onclick="logout()">Log out</button>
<nav id="tabs"><button data-m="chat" onclick="start('chat')">Chat</button>ADMINBTN</nav></header>
<div id="log" aria-live="polite"></div>
<div id="bar"><input id="in" autocomplete="off" autocapitalize="none" placeholder="Message Bibi" aria-label="Message">
<button id="stop" class="hide" onclick="send('/stop')" aria-label="Stop Bibi" title="Stop"><svg viewBox="0 0 24 24"><rect x="5" y="5" width="14" height="14" rx="3"/></svg></button>
<button class="p" id="sd" onclick="send()" aria-label="Send"><svg viewBox="0 0 24 24"><path d="M12 19V5M5 12l7-7 7 7"/></svg></button></div></div>
<script>
const $=id=>document.getElementById(id);
let pos=0,busy=false,timer=null,setup=false,raw='',shown='',mode='chat',first=true;
const log=$('log'),inp=$('in'),dot=$('dot');
async function api(path,body){const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
if(r.status==401||r.status==403){const d=await r.json().catch(()=>({}));if(d.error==='login')showGate();throw 0}return r.json()}
function showGate(sp,name){clearInterval(timer);timer=null;raw='';$('chat').classList.add('hide');$('gate').classList.remove('hide');
setup=!!sp;$('pn2').classList.toggle('hide',!sp);$('skip').classList.toggle('hide',!sp);$('nm').classList.toggle('hide',!!sp);
$('gt').textContent=sp?'Welcome'+(name?', '+name:'')+'!':'Bibi';
$('gp').textContent=sp?'Choose your own PIN (at least 4 characters).':'Log in with your name and PIN.';
$('go').textContent=sp?'Save PIN':'Log in';$('pn').placeholder=sp?'New PIN':'PIN';$('pn').value=$('pn2').value='';$('err').textContent='';
$('pn').autocomplete=sp?'new-password':'current-password';(sp?$('pn'):$('nm')).focus()}
function setMode(m){mode=m||'chat';document.querySelectorAll('#tabs button').forEach(b=>b.classList.toggle('on',b.dataset.m===mode));log.classList.toggle('plain',mode==='tasks'||mode==='admin');shown='\0'}
function render(){if(raw===shown)return;shown=raw;const box=document.createDocumentFragment(),re=/^(?:You: |agenda> )(.*)$/gm;let last=0,m,n=0;
const add=(cls,t)=>{const d=document.createElement('div');d.className=cls;if(cls==='bot')t.split(/(https?:\/\/[^\s]+)/).forEach(p=>{if(/^https?:\/\//.test(p)){const a=document.createElement('a');a.href=p;a.target='_blank';a.rel='noopener';a.textContent=p;d.appendChild(a)}else d.appendChild(document.createTextNode(p))});else d.textContent=t;box.appendChild(d);n++};
const bot=t=>{t=t.replace(/^\s+/,'').replace(/\s+$/,'');const k=t.match(/^\((using [^)\n]*)\)\s*/);if(k){add('note',k[1]);t=t.slice(k[0].length)}if(t)add('bot',t.replace(/^Bibi:\s?/,''))};
while((m=re.exec(raw))){bot(raw.slice(last,m.index));if(m[1].trim())add('me',m[1]);last=m.index+m[0].length}
bot(raw.slice(last));
if(!n)add('hint','Starting Bibi...');
log.replaceChildren(box)}
function showChat(name,tasks,m,agenda){const tb=$('tb');if(tb)tb.classList.toggle('hide',!tasks);const ab=$('ab');if(ab)ab.classList.toggle('hide',!agenda);
$('tabs').classList.toggle('hide',document.querySelectorAll('#tabs button:not(.hide)').length<2);
$('gate').classList.add('hide');$('chat').classList.remove('hide');$('who').textContent=name;
raw='';first=true;pos=0;setMode(m);render();if(!timer)timer=setInterval(poll,500);poll()}
async function boot(){const d=await fetch('/me').then(r=>r.json()).catch(()=>({}));
if(!d.user)return showGate();if(d.setup)return showGate(true,d.user);showChat(d.user,d.tasks,d.mode,d.agenda)}
$('lf').addEventListener('submit',async e=>{e.preventDefault();$('err').textContent='';
const r=await fetch(setup?'/setpin':'/login',{method:'POST',headers:{'Content-Type':'application/json'},
body:JSON.stringify(setup?{pin:$('pn').value,pin2:$('pn2').value}:{name:$('nm').value,pin:$('pn').value})}).then(r=>r.json()).catch(()=>({error:'No connection.'}));
$('pn').value=$('pn2').value='';
if(r.error){$('err').textContent=r.error;return}
if(r.setup)return showGate(true,r.user);showChat(r.user,r.tasks,r.mode,r.agenda)});
$('skip').onclick=async()=>{const r=await fetch('/setpin',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pin:'',pin2:''})}).then(r=>r.json());
if(r.error){$('err').textContent=r.error;return}showChat(r.user,r.tasks,r.mode,r.agenda)};
async function logout(){await fetch('/logout',{method:'POST'});raw='';showGate()}
async function start(m){const r=await api('/start',{mode:m});if(r.ok){pos=0;raw='';setMode(m);render()}}
function secret(){const t=raw.split('\n').pop();return /\bpin\b[^\n]*:\s*$/i.test(t)}
async function send(v){const txt=v===undefined?inp.value:v,s=secret();if(v===undefined)inp.value='';await api('/send',{text:txt,secret:s});poll()}
inp.addEventListener('keydown',e=>{if(e.key==='Enter')send()});
async function poll(){if(busy)return;busy=true;try{const d=await api('/out?pos='+pos);
if(d.reset){pos=0;raw=''}
if(d.text)raw+=d.text;
pos=d.pos;dot.classList.toggle('on',d.alive);dot.title=d.alive?'Bibi is running':'Bibi has stopped';
const atEnd=log.scrollHeight-log.scrollTop-log.clientHeight<80;render();if(atEnd)log.scrollTop=log.scrollHeight;
const s=secret(),b=!!d.busy;$('stop').classList.toggle('hide',!b);inp.type=s?'password':'text';inp.placeholder=s?'PIN':(b?'Add to this, or tap stop':(mode==='chat'?'Message Bibi':(mode==='agenda'?'Ask about your agenda':'Type here')));
if(first){first=false;if(!d.alive&&!raw)start('chat')}}catch(e){}busy=false}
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
                btn = ('<button id="ab" data-m="agenda" class="hide" onclick="start(\'agenda\')">Agenda</button>'
                       '<button id="tb" data-m="tasks" class="hide" onclick="start(\'tasks\')">Tasks</button>'
                       + ('<button data-m="admin" onclick="start(\'admin\')">Admin</button>' if app.allow_admin else ""))
                return self._send(200, PAGE.replace("ADMINBTN", btn), "text/html")
            if u.path == "/me":
                if not self._authed():
                    return self._json({"error": "no access"}, 401)
                lg = self._who()[1]
                return self._json({"user": lg.name if lg else None, "setup": bool(lg and lg.setup),
                                   "tasks": bool(lg and app.can_tasks(lg)), "agenda": app.agenda_ok(),
                                   "mode": lg.mode if lg else None})
            if u.path == "/out":
                lg = self._gate()
                if not lg:
                    return
                s = lg.session
                if not s:
                    return self._json({"text": "", "pos": 0, "alive": False, "busy": False})
                try:
                    pos = int(parse_qs(u.query).get("pos", ["0"])[0] or 0)
                except ValueError:
                    pos = 0
                text, new = s.since(pos)
                return self._json({"text": text, "pos": new, "alive": s.alive(), "busy": s.busy and s.alive(), "reset": pos > new})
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
                return self._json({"ok": True, "user": lg.name, "setup": setup, "tasks": app.can_tasks(lg), "agenda": app.agenda_ok(), "mode": None}, headers=[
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