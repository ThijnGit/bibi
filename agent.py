#!/usr/bin/env python3
"""
Minimal local coding agent (Cursor/Roo-style) for any OpenAI-compatible server.

Setup:
    pip install openai
    ollama pull qwen2.5-coder:32b      # or any model with tool-calling support

Run (from inside your project folder):
    python agent.py

Commands while it runs:
    /cd FOLDER    switch to another folder (/cd .. = up, /cd - = back, /cd = show subfolders)
    /folder       show the current folder

Env vars:
    LLM_URL    default http://localhost:11434/v1   (LM Studio: http://localhost:1234/v1)
    LLM_MODEL  default qwen2.5-coder:32b
"""
import difflib
import json
import os
import subprocess
from pathlib import Path

from openai import OpenAI

BASE_URL = os.getenv("LLM_URL", "http://localhost:11434/v1")
MODEL = os.getenv("LLM_MODEL", "qwen2.5-coder:32b")
ROOT = Path.cwd().resolve()   # the project folder; /cd changes it
PREVIOUS = None               # the folder before the last /cd
SKIP = {".git", "node_modules", "vendor", "__pycache__", ".venv"}

client = OpenAI(base_url=BASE_URL, api_key="local")


# ---------- helpers ----------
def safe(path: str) -> Path:
    """Resolve a path and refuse anything outside the project folder."""
    p = (ROOT / path).resolve()
    if p != ROOT and ROOT not in p.parents:
        raise ValueError("Path is outside the project folder")
    return p


def change_folder(arg: str) -> str:
    """The /cd command: switch the project folder. Only the person typing can
    do this; the AI's own file tools stay locked inside whichever folder is
    current. Returns a message to show."""
    global ROOT, PREVIOUS
    arg = arg.strip().strip('"')
    if not arg:
        try:
            subs = sorted(p.name for p in ROOT.iterdir()
                          if p.is_dir() and p.name not in SKIP and not p.name.startswith("."))
        except OSError:
            subs = []
        return (f"Working folder: {ROOT}\nSubfolders: {', '.join(subs[:40]) or '(none)'}\n"
                "Use /cd NAME, /cd .., /cd C:\\path or /cd - to go back.")
    if arg == "-":
        if PREVIOUS is None:
            return "There is no previous folder yet."
        target = PREVIOUS
    else:
        target = (ROOT / Path(arg).expanduser()).resolve()  # a full path replaces ROOT
    if not target.is_dir():
        return f"Not a folder: {target}"
    if target.parent == target:
        return "Pick a project folder, not a whole drive."
    if target == ROOT:
        return f"Already in {ROOT}"
    PREVIOUS, ROOT = ROOT, target
    return f"Working folder is now {ROOT}"


def confirm(question: str) -> bool:
    return input(f"\n{question} [y/N] ").strip().lower() == "y"


# ---------- tools ----------
def list_files(path: str = ".") -> str:
    base = safe(path)
    out = []
    for p in sorted(base.rglob("*")):
        if any(part in SKIP for part in p.parts) or p.is_dir():
            continue
        out.append(str(p.relative_to(ROOT)))
    return "\n".join(out[:300]) or "(empty)"


def read_file(path: str) -> str:
    p = safe(path)
    if p.suffix.lower() == ".docx":
        try:
            from docx import Document  # pip install python-docx
        except ImportError:
            return "Error: run 'pip install python-docx' to read Word files."
        doc = Document(p)
        parts = [para.text for para in doc.paragraphs if para.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n".join(parts)[:30000]
    return p.read_text(encoding="utf-8", errors="replace")[:30000]


def write_file(path: str, content: str) -> str:
    p = safe(path)
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    diff = "".join(difflib.unified_diff(
        old.splitlines(True), content.splitlines(True), "before", "after"))
    print(f"\n--- write_file: {path} ---\n{diff or '(new/identical file)'}")
    if not confirm("Apply this change?"):
        return "User rejected the change."
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"Wrote {path}"


def replace_in_file(path: str, old: str, new: str) -> str:
    p = safe(path)
    text = p.read_text(encoding="utf-8")
    if text.count(old) != 1:
        return f"Error: 'old' must match exactly once (found {text.count(old)})."
    return write_file(path, text.replace(old, new))


def run_command(command: str) -> str:
    print(f"\n--- run_command: {command}")
    if not confirm("Run this command?"):
        return "User rejected the command."
    r = subprocess.run(command, shell=True, cwd=ROOT, capture_output=True,
                       text=True, timeout=120)
    return (r.stdout + r.stderr)[-8000:] or "(no output)"


FUNCS = {f.__name__: f for f in
         (list_files, read_file, write_file, replace_in_file, run_command)}


def spec(name, desc, props, required):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": {
            k: {"type": "string", "description": v} for k, v in props.items()},
            "required": required}}}


TOOLS = [
    spec("list_files", "List project files.", {"path": "Folder, default '.'"}, []),
    spec("read_file", "Read a file.", {"path": "File path"}, ["path"]),
    spec("write_file", "Create or overwrite a file with full content.",
         {"path": "File path", "content": "Full new content"}, ["path", "content"]),
    spec("replace_in_file", "Replace one exact snippet in a file. Prefer this for small edits.",
         {"path": "File path", "old": "Exact text to replace (must be unique)",
          "new": "Replacement text"}, ["path", "old", "new"]),
    spec("run_command", "Run a shell command in the project folder.",
         {"command": "Shell command"}, ["command"]),
]

SYSTEM = (
    "You are a coding agent working in the user's project folder. "
    "Always read a file before editing it. Prefer replace_in_file for small changes. "
    "Make the smallest change that solves the task, then briefly explain what you did."
)


def system_prompt() -> str:
    return SYSTEM + f" The current working folder is {ROOT}."


# ---------- agent loop ----------
MAX_ROUNDS = 15  # safety limit on tool-call rounds per go (the person can continue)
LIMIT_NOTE = (
    "[System note: you have almost used up your tool rounds for this go. Do NOT call "
    "any more tools. Write a short summary, in the language the person uses: what you "
    "have done so far (files read, changed or created, commands run), what is still "
    "left to do, and then ask whether the person wants you to continue.]")
CONTINUE_NOTE = ("[The person wants you to continue. Tools are available again. "
                 "Carry on with the remaining work.]")


def run_turn(messages):
    while True:
        if run_rounds(messages):
            return
        try:
            answer = input("\nReached the limit of tool rounds for one go. "
                           "Continue with the task? [y/N]: ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes", "j", "ja"):
            print("(Stopped. You can tell the agent to continue later.)")
            return
        messages.append({"role": "user", "content": CONTINUE_NOTE})


def run_rounds(messages):
    """True = task finished. False = limit reached (last round = summary, no tools)."""
    for i in range(MAX_ROUNDS):
        last = i == MAX_ROUNDS - 1
        if last:
            messages.append({"role": "user", "content": LIMIT_NOTE})
        kwargs = {} if last else {"tools": TOOLS}
        resp = client.chat.completions.create(model=MODEL, messages=messages, **kwargs)
        msg = resp.choices[0].message
        if last or not msg.tool_calls:
            text = msg.content or ""
            if last and not text.strip():
                text = "(Ran out of tool rounds before a summary could be written.)"
            messages.append({"role": "assistant", "content": text})
            print(f"\n{text}")
            return not last
        messages.append(msg)
        for call in msg.tool_calls:
            name = call.function.name
            try:
                args = json.loads(call.function.arguments or "{}")
                result = FUNCS[name](**args)
            except Exception as e:
                result = f"Error: {e}"
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": str(result)})
    return False


def main():
    print(f"Agent in {ROOT} using {MODEL} @ {BASE_URL}.")
    print("Type /cd FOLDER to switch folder, /help for commands, Ctrl+C to quit.")
    messages = [{"role": "system", "content": system_prompt()}]
    folder_note = ""  # tells the AI about a folder switch, once, with the next task
    try:
        while True:
            task = input(f"\n{ROOT.name or ROOT}> ").strip()
            if not task:
                continue
            cmd = task.split(None, 1)[0].lower()
            if cmd == "/cd":
                message = change_folder(task[3:])
                print(message)
                if message.startswith("Working folder is now"):
                    messages[0]["content"] = system_prompt()
                    folder_note = (f"[The working folder changed to {ROOT}. Files from "
                                   "the previous folder are not available here.]\n")
                continue
            if cmd in ("/folder", "/pwd"):
                print(ROOT)
                continue
            if cmd == "/help":
                print("  /cd FOLDER   switch folder (/cd .. up, /cd - back, /cd alone = list)\n"
                      "  /folder      show the current folder")
                continue
            messages.append({"role": "user", "content": folder_note + task})
            folder_note = ""
            run_turn(messages)
    except (KeyboardInterrupt, EOFError):
        print()


if __name__ == "__main__":
    main()