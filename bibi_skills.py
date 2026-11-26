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
MAX_CODE = 6000

# Runs inside the helper's own process. Reads the job from stdin.
HARNESS = r'''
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
_ns = {"__name__": "bibi_helper"}
exec(compile(_job["code"], "helper", "exec"), _ns)
print(json.dumps({"text": str(_ns["run"](_job["question"], _job["place"]))}))
'''


def lint(code):
    """Return a list of problems; an empty list means the code may be used."""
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
                if alias.name not in ALLOWED_IMPORTS:
                    problems.append(f"import not allowed: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            ok = node.level == 0 and (
                node.module in ALLOWED_IMPORTS
                or (node.module == "urllib"
                    and all(a.name in ("request", "parse", "error") for a in node.names)))
            if not ok:
                problems.append(f"import not allowed: {node.module}")
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            problems.append(f"not allowed: {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            problems.append(f"not allowed: .{node.attr}")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        problems.append("there must be a function run(question, place='')")
    return list(dict.fromkeys(problems))


def parse_skill(text):
    """Read the model's answer: KEYWORDS line, DESCRIPTION line, python block."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    block = re.search(r"```(?:python)?[ \t]*\n(.*?)```", text, re.S)
    if not block:
        return None
    kw = re.search(r"KEYWORDS:\s*(.+)", text)
    desc = re.search(r"DESCRIPTION:\s*(.+)", text)
    words = []
    for w in tokens(kw.group(1) if kw else ""):
        if w not in STOPWORDS and len(w) > 2 and w not in words:
            words.append(w)
    if not words:
        return None
    return {"keywords": words[:12],
            "description": (desc.group(1).strip() if desc else "")[:150],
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

    def save(self, data, example, name=None):
        """Save a helper as PENDING (not usable until approved). Reusing a
        name replaces that helper. Returns the name."""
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

    def find(self, toks, status="approved"):
        """Name of the helper whose keywords best match these words, or None."""
        best, best_score = None, 0
        for name, meta in self.all().items():
            if meta.get("status") != status:
                continue
            score = len(set(meta["keywords"]) & set(toks))
            if score > best_score:
                best, best_score = name, score
        return best

    def run(self, name, question, place="", timeout=20):
        """Run a helper in its own process. Returns (ok, text_or_error)."""
        try:
            code = self.code(name)
        except OSError:
            return False, "the helper's file is missing"
        problems = lint(code)
        if problems:
            return False, "helper not allowed: " + "; ".join(problems[:3])
        env = {k: v for k, v in os.environ.items() if k.upper() in SAFE_ENV}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                r = subprocess.run(
                    [sys.executable, "-I", "-c", HARNESS],
                    input=json.dumps({"code": code, "question": question, "place": place}),
                    capture_output=True, text=True, timeout=timeout, cwd=tmp, env=env)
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
