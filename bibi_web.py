#!/usr/bin/env python3
r"""Use Bibi from your phone: a small web page that runs on this PC.

    python bibi_web.py                 (or: ai web)
    python bibi_web.py --allow-admin   also allow the 'ai bibi admin' menu from the phone

It starts the real Bibi (bibi.py) in the background and shows her text in your
phone's browser, with a box to type in. So PIN login, memory, work mode, the
y/n approvals and 'ai bibi tasks' all work exactly as on the PC.

Safety:
  * it listens only on your Tailscale address (100.x.x.x), never on the open internet;
  * only Tailscale addresses (and this PC itself) are let in;
  * you must open the link that has the secret key. The key is in
    Private_Info_BiBi\web_key.txt (delete that file to make a new one).
Needs only Python and Tailscale on the PC and the phone. No extra packages.
"""
import argparse
import codecs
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


class Session:
    """One running Bibi process and everything it printed so far."""

    def __init__(self, args, script):
        env = dict(os.environ, BIBI_WEB="1", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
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
        self._add("\n[Bibi has stopped. Tap Bibi chat or Tasks to start again.]\n")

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


class App:
    def __init__(self, key, allow_admin, script):
        self.key, self.allow_admin, self.script = key, allow_admin, script
        self.session = None
        self.mode = None
        self.lock = threading.Lock()

    def start(self, mode):
        modes = {"chat": [], "tasks": ["tasks"]}
        if self.allow_admin:
            modes["admin"] = ["admin"]
        if mode not in modes:
            return False
        with self.lock:
            if self.session:
                self.session.stop()
            self.session, self.mode = Session(modes[mode], self.script), mode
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
#log{flex:1;overflow:auto;margin:0;padding:10px;white-space:pre-wrap;word-wrap:break-word;
font:14px ui-monospace,Menlo,Consolas,monospace}
#bar{display:flex;gap:6px;padding:8px;border-top:1px solid var(--line)}
#in{flex:1;min-width:0;font:inherit;padding:10px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--fg)}
#quick{display:flex;gap:6px;padding:0 8px 8px}
</style></head><body>
<header><button onclick="start('chat')">Bibi chat</button><button onclick="start('tasks')">Tasks</button>
ADMINBTN<span id="st" style="margin-left:auto;opacity:.6;font-size:13px"></span></header>
<pre id="log">Choose Bibi chat or Tasks to start.</pre>
<div id="quick"><button onclick="q('y')">y</button><button onclick="q('n')">n</button>
<button onclick="q('')">Enter</button><button onclick="q('/back')">/back</button><button onclick="q('/work')">/work</button></div>
<div id="bar"><input id="in" autocomplete="off" autocapitalize="none" placeholder="Type here">
<button class="p" onclick="send()">Send</button></div>
<script>
let pos=0,busy=false;const log=document.getElementById('log'),inp=document.getElementById('in'),st=document.getElementById('st');
async function api(path,body){const r=await fetch(path,{method:body?'POST':'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
if(r.status==401||r.status==403){st.textContent='no access';throw 0}return r.json()}
async function start(m){const r=await api('/start',{mode:m});if(r.ok){pos=0;log.textContent=''}}
function secret(){const t=log.textContent.split('\n').pop();return /\bpin\b[^\n]*:\s*$/i.test(t)}
async function send(v){const txt=v===undefined?inp.value:v,s=secret();if(v===undefined)inp.value='';await api('/send',{text:txt,secret:s});poll()}
function q(v){send(v)}
inp.addEventListener('keydown',e=>{if(e.key==='Enter')send()});
async function poll(){if(busy)return;busy=true;try{const d=await api('/out?pos='+pos);
if(d.reset){pos=0;log.textContent=''}
if(d.text){const atEnd=log.scrollHeight-log.scrollTop-log.clientHeight<80;log.textContent+=d.text;if(atEnd)log.scrollTop=log.scrollHeight}
pos=d.pos;st.textContent=d.alive?'● running':'○ stopped';inp.type=secret()?'password':'text'}catch(e){}busy=false}
setInterval(poll,500);poll();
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

        def _authed(self):
            c = SimpleCookie(self.headers.get("Cookie", ""))
            got = c["bibi_key"].value if "bibi_key" in c else ""
            return hmac.compare_digest(got.encode(), app.key.encode())

        def _gate(self):
            if not self._ip_ok():
                self._send(403, '{"error":"forbidden"}')
                return False
            if not self._authed():
                self._send(401, '{"error":"no access"}')
                return False
            return True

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
                btn = '<button onclick="start(\'admin\')">Admin</button>' if app.allow_admin else ""
                return self._send(200, PAGE.replace("ADMINBTN", btn), "text/html")
            if u.path == "/out":
                if not self._gate():
                    return
                s = app.session
                if not s:
                    return self._send(200, json.dumps({"text": "", "pos": 0, "alive": False}))
                pos = int(parse_qs(u.query).get("pos", ["0"])[0] or 0)
                text, new = s.since(pos)
                return self._send(200, json.dumps({"text": text, "pos": new, "alive": s.alive(),
                                                   "reset": pos > new}))
            self._send(404, "Not found", "text/plain")

        def do_POST(self):
            if not self._gate():
                return
            try:
                n = min(int(self.headers.get("Content-Length", "0")), 20000)
                body = json.loads(self.rfile.read(n) or b"{}")
            except (ValueError, OSError):
                return self._send(400, '{"error":"bad request"}')
            if self.path == "/start":
                return self._send(200, json.dumps({"ok": app.start(str(body.get("mode", "")))}))
            if self.path == "/send":
                s = app.session
                ok = bool(s) and s.send(str(body.get("text", "")).replace("\n", " "),
                                        echo=not body.get("secret"))
                return self._send(200, json.dumps({"ok": ok}))
            self._send(404, '{"error":"not found"}')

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
    print("Keep that link private: it is the password. Press Ctrl+C here to stop.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if app.session:
            app.session.stop()


if __name__ == "__main__":
    main()
