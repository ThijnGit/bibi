#!/usr/bin/env python3
r"""
Bibi's helper functions for live data (weather, news, prices, scores...).

Answers to questions like "what is the weather today?" can't be stored: they
are different every day. Instead Bibi writes a small Python function that
FETCHES the answer, and keeps the function. Next time she runs it instead of
working it out again.

Because the code is written by an AI model, it is never trusted blindly:

  * A new helper is saved as "pending". It does NOT run until the admin has
    read the code and approved it (python bibi.py admin).
  * Every helper is checked before it runs: only a short list of harmless
    standard-library modules may be imported, and open(), eval(), exec() and
    similar are not allowed.
  * It runs in its own process, in an empty temporary folder, with a time limit
    and without your environment variables. Only https:// addresses can be opened.

Public or private: every helper has a scope.
  * PUBLIC  = only fetches general information from the internet that is the
    same for everybody (weather, news, prices...). Anyone's question can use it.
    It gets the strict rules above: no file access at all.
  * PRIVATE = needs something of one person: a local file or folder, or their
    own data. Only its OWNER can use it. It may READ files, but only inside the
    owner's work folder (never Bibi's own data folder), never write or delete.
Bibi proposes the scope, but the program double-checks it (see classify):
when in doubt, or when the code touches files, it is private. The admin can
see and change the scope when reviewing, and a helper that is made public
has to be approved again.

This is a safety net, not a perfect sandbox: the admin's review is what
really protects you. Helpers live in DATA\skills\ (one .py and one .json each).
"""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from bibi_qa import STOPWORDS, tokens

ALLOWED_IMPORTS = {
    "urllib.request", "urllib.parse", "urllib.error", "json", "re", "math",
    "datetime", "time", "html", "statistics", "xml.etree.ElementTree",
    "zoneinfo", "decimal", "collections", "itertools", "textwrap",
}
BANNED_NAMES = {
    "open", "exec", "eval", "compile", "__import__", "input", "globals",
    "locals", "vars", "getattr", "setattr", "delattr", "breakpoint", "exit", "quit",
}
SAFE_ENV = {  # the only environment variables a helper gets
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATH", "TEMP", "TMP",
    "HOME", "USERPROFILE", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR",
}
PRIVATE_EXTRA_IMPORTS = {"csv", "pathlib", "glob", "fnmatch", "os.path"}
FILE_IMPORTS = {"csv", "pathlib", "glob", "fnmatch", "os", "os.path", "io", "shutil", "tempfile"}
MAX_CODE = 6000

# Words in a question that point at one person's own things.
PERSONAL = re.compile(
    r"\b(my|mine|mijn|mijne|our|ons|onze)\b.{0,30}\b(files?|folders?|map|notes?|documents?|"
    r"bestand(en)?|agenda|calendar|spreadsheets?|csv|pdf|diary|dagboek|photos?|foto'?s?|"
    r"passwords?|wachtwoord|portfolio|budget|accounts?|contacts?|inbox|mail|email)\b",
    re.I | re.S)
# A file name or path in the question.
PATHISH = re.compile(
    r"[A-Za-z]:\\|\\\\|~/|/home/|\b[\w-]+\.(txt|csv|json|xlsx?|docx?|pdf|md|log|ini|db)\b", re.I)

# Runs inside the helper's own process. Reads the job from stdin.
_HEAD = r"""
import json, sys, urllib.request as _ur
_job = json.loads(sys.stdin.read())
_orig = _ur.urlopen
def _guarded(url, *args, **kwargs):
    target = getattr(url, "full_url", url)
    if not str(target).lower().startswith("https://"):
        raise ValueError("only https:// addresses are allowed")
    if len(args) < 2:
        kwargs.setdefault("timeout", 10)
    return _orig(url, *args, **kwargs)
_ur.urlopen = _guarded
"""
# Only added for PRIVATE helpers: files may be READ inside the allowed folders,
# nothing can be written, moved, deleted or started.
_GUARD = r"""
import builtins, io, os, csv, glob, fnmatch, pathlib
_real = lambda p: os.path.normcase(os.path.realpath(os.fspath(p)))
_blocked = [_real(b) for b in _job["blocked"]]
_roots = [_real(r) for r in _job["roots"]]
def _inside(rp, base):
    return rp == base or rp.startswith(base.rstrip(os.sep) + os.sep)
def _ok(p):
    try:
        rp = _real(p)
    except Exception:
        return False
    if any(_inside(rp, b) for b in _blocked):
        return False
    return _job["files"] == "any" or any(_inside(rp, r) for r in _roots)
_open = builtins.open
def _safe_open(file, mode="r", *a, **k):
    if isinstance(file, int) or any(c in mode for c in "wax+"):
        raise PermissionError("helpers may only read files")
    if not _ok(file):
        raise PermissionError("that file or folder is not allowed")
    return _open(file, mode, *a, **k)
builtins.open = _safe_open
io.open = _safe_open
def _deny(*a, **k):
    raise PermissionError("not allowed in a helper")
for _n in ("remove", "unlink", "rmdir", "removedirs", "rename", "renames", "replace", "mkdir",
           "makedirs", "chmod", "chown", "symlink", "link", "truncate", "utime", "system",
           "popen", "startfile", "chdir", "execv", "execl", "spawnv", "kill", "putenv"):
    if hasattr(os, _n):
        setattr(os, _n, _deny)
_scandir, _listdir = os.scandir, os.listdir
def _safe_scandir(path="."):
    if not _ok(path):
        raise PermissionError("that folder is not allowed")
    return _scandir(path)
def _safe_listdir(path="."):
    if not _ok(path):
        raise PermissionError("that folder is not allowed")
    return _listdir(path)
os.scandir, os.listdir = _safe_scandir, _safe_listdir
"""
_TAIL = r"""
_ns = {"__name__": "bibi_helper"}
exec(compile(_job["code"], "helper", "exec"), _ns)
print(json.dumps({"text": str(_ns["run"](_job["question"], _job["place"]))}))
"""
HARNESS = _HEAD + _TAIL                    # public helpers
HARNESS_PRIVATE = _HEAD + _GUARD + _TAIL   # private helpers


def lint(code, scope="public"):
    """Return a list of problems; an empty list means the code may be used.
    A private helper may also read files (csv, pathlib, glob, open); the run
    harness then limits where, and nothing can be written."""
    private = scope == "private"
    allowed = ALLOWED_IMPORTS | PRIVATE_EXTRA_IMPORTS if private else ALLOWED_IMPORTS
    banned = BANNED_NAMES - {"open"} if private else BANNED_NAMES
    problems = []
    if len(code) > MAX_CODE:
        problems.append("code is too long")
    if re.search(r"\b(file|ftp):", code, re.I):
        problems.append("only https addresses are allowed")
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"syntax error: {e.msg} (line {e.lineno})"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in allowed:
                    problems.append(f"import not allowed: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            ok = node.level == 0 and (
                node.module in allowed
                or (node.module == "urllib"
                    and all(a.name in ("request", "parse", "error") for a in node.names))
                or (private and node.module == "os"
                    and all(a.name == "path" for a in node.names)))
            if not ok:
                problems.append(f"import not allowed: {node.module}")
        elif isinstance(node, ast.Name) and node.id in banned:
            problems.append(f"not allowed: {node.id}")
        elif (private and isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
              and node.value.id == "os" and node.attr != "path"):
            problems.append(f"not allowed: os.{node.attr}")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            problems.append(f"not allowed: .{node.attr}")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        problems.append("there must be a function run(question, place='')")
    return list(dict.fromkeys(problems))


def uses_files(code):
    """True if the code touches files in any way (open, csv, pathlib, os...)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in ("open", "Path"):
            return True
        if isinstance(node, ast.Import) and any(a.name in FILE_IMPORTS for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.module in FILE_IMPORTS:
            return True
    return False


def classify(question, code, model_scope="public"):
    """Decide public or private. Returns (scope, [reasons]).
    ANY sign of something personal makes it private; only a helper with no such
    sign at all is public. The model's own opinion can only make it MORE private."""
    reasons = []
    if uses_files(code):
        reasons.append("the code reads local files")
    if PERSONAL.search(question or ""):
        reasons.append("the question is about the person's own things")
    if PATHISH.search(question or ""):
        reasons.append("the question names a file or path")
    if model_scope == "private":
        reasons.append("Bibi judged it personal")
    return ("private" if reasons else "public"), reasons


def parse_skill(text):
    """Read the model's answer: KEYWORDS line, DESCRIPTION line, python block."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    block = re.search(r"```(?:python)?[ \t]*\n(.*?)```", text, re.S)
    if not block:
        return None
    kw = re.search(r"KEYWORDS:\s*(.+)", text)
    desc = re.search(r"DESCRIPTION:\s*(.+)", text)
    scope = re.search(r"SCOPE:\s*(public|private)", text, re.I)
    words = []
    for w in tokens(kw.group(1) if kw else ""):
        if w not in STOPWORDS and len(w) > 2 and w not in words:
            words.append(w)
    if not words:
        return None
    return {"keywords": words[:12],
            "description": (desc.group(1).strip() if desc else "")[:150],
            "scope": scope.group(1).lower() if scope else "private",  # no answer = private
            "code": block.group(1).strip()}


class SkillStore:
    def __init__(self, folder):
        self.folder = Path(folder)

    def _meta(self, name):
        return self.folder / f"{name}.json"

    def _code(self, name):
        return self.folder / f"{name}.py"

    def all(self):
        """name -> info, for every helper that has both its files."""
        found = {}
        if self.folder.is_dir():
            for p in sorted(self.folder.glob("*.json")):
                try:
                    meta = json.loads(p.read_text(encoding="utf-8"))
                    if self._code(p.stem).exists() and isinstance(meta.get("keywords"), list):
                        found[p.stem] = meta
                except Exception:
                    pass
        return found

    def code(self, name):
        return self._code(name).read_text(encoding="utf-8")

    def save(self, data, example, name=None, scope="public", owner="", reasons=()):
        """Save a helper as PENDING (not usable until approved). Reusing a
        name replaces that helper. Returns the name. A private helper
        belongs to `owner` and can only be used by that person."""
        if scope == "private" and not owner:
            raise ValueError("a private helper needs an owner")
        self.folder.mkdir(parents=True, exist_ok=True)
        if name is None:
            existing = self.all()
            base = f"get_{data['keywords'][0]}"[:40]
            name, n = base, 2
            while name in existing:
                name, n = f"{base}{n}", n + 1
        self._code(name).write_text(data["code"], encoding="utf-8")
        self._meta(name).write_text(json.dumps({
            "description": data["description"], "keywords": data["keywords"],
            "example": example, "status": "pending",
            "scope": scope, "owner": owner if scope == "private" else "",
            "scope_reason": "; ".join(reasons),
            "created": datetime.now().strftime("%Y-%m-%d")}, indent=2,
            ensure_ascii=False), encoding="utf-8")
        return name

    def set_status(self, name, status):
        meta = self.all()[name]
        meta["status"] = status
        self._meta(name).write_text(json.dumps(meta, indent=2, ensure_ascii=False),
                                    encoding="utf-8")

    def delete(self, name):
        for p in (self._code(name), self._meta(name)):
            if p.exists():
                p.unlink()

    def usable_by(self, meta, user):
        """Public helpers: everyone. Private helpers: only the owner.
        user=None means the admin looking at it (no limit)."""
        if user is None or meta.get("scope", "public") == "public":
            return True
        return meta.get("owner") == user

    def set_scope(self, name, scope, owner=""):
        """Change who can use a helper. Making it public needs a new approval."""
        meta = self.all()[name]
        meta["scope"], meta["owner"] = scope, owner if scope == "private" else ""
        if scope == "public":
            meta["status"] = "pending"
        self._meta(name).write_text(json.dumps(meta, indent=2, ensure_ascii=False),
                                    encoding="utf-8")

    def find(self, toks, status="approved", user=None):
        """Name of the helper whose keywords best match these words, or None.
        With user=<name> only helpers that person may use are considered."""
        best, best_score = None, 0
        for name, meta in self.all().items():
            if meta.get("status") != status or not self.usable_by(meta, user):
                continue
            score = len(set(meta["keywords"]) & set(toks))
            if score > best_score:
                best, best_score = name, score
        return best

    def run(self, name, question, place="", timeout=20, user=None,
            files="none", roots=(), blocked=()):
        """Run a helper in its own process. Returns (ok, text_or_error).
        user: who is asking (None = the admin testing). A private helper only
        runs for its owner. files/roots/blocked say what a PRIVATE helper may
        read: files = "none", "roots" (inside `roots`) or "any"; `blocked`
        folders are never readable."""
        try:
            code = self.code(name)
            meta = self.all().get(name, {})
        except OSError:
            return False, "the helper's file is missing"
        scope = meta.get("scope", "public")
        if not self.usable_by(meta, user):
            return False, "this helper is private to someone else"
        problems = lint(code, scope)
        if problems:
            return False, "helper not allowed: " + "; ".join(problems[:3])
        env = {k: v for k, v in os.environ.items() if k.upper() in SAFE_ENV}
        job = {"code": code, "question": question, "place": place}
        harness, workdir = HARNESS, None
        if scope == "private":
            harness = HARNESS_PRIVATE
            job.update(files=files, roots=[str(r) for r in roots],
                       blocked=[str(b) for b in blocked])
            if files == "roots" and roots and Path(roots[0]).is_dir():
                workdir = str(roots[0])  # relative file names work inside the person's folder
        try:
            with tempfile.TemporaryDirectory() as tmp:
                r = subprocess.run(
                    [sys.executable, "-I", "-c", harness],
                    input=json.dumps(job),
                    capture_output=True, text=True, timeout=timeout,
                    cwd=workdir or tmp, env=env)
        except subprocess.TimeoutExpired:
            return False, f"it took longer than {timeout} seconds"
        except Exception as e:
            return False, str(e)[:300]
        lines = [l for l in r.stdout.strip().splitlines() if l.strip()]
        if r.returncode == 0 and lines:
            try:
                return True, json.loads(lines[-1])["text"][:3000]
            except Exception:
                pass
        err = (r.stderr.strip().splitlines() or ["no output"])[-1]
        return False, err[:300]