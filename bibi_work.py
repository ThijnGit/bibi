#!/usr/bin/env python3
r"""
Work mode for Bibi: the coding-agent tools of 'ai work', inside a Bibi chat.

It works when you gave yourself work rights (python bibi.py admin, menu 4):

  * ONE folder Bibi may work in (or "admin" = anywhere on this PC). She can list,
    read and change files inside it, and /cd cannot leave it.
  * whether Bibi may also run shell commands. A shell command is NOT limited
    to the folder, so choose that level knowingly.

Every file change and every command is shown first and only happens after you
type y. Bibi's own data and program files are off limits, except in the admin
variant (WorkAgent(admin=True), python bibi.py admin): any folder, including the
one with Bibi's own program files, so she can improve herself. Her stored data
(profile, PIN, answers) stays off limits to the file tools. Before an existing
file is changed in that variant, a copy of the old file is saved in a _backups
folder inside the work folder.

SAFE MODE: when it is on (/safe on), writing files, replacing text and running
commands are refused in the code itself (not just in the prompt), and the tools
are not even offered to the model. Reading and listing still work. Only you can
switch it off again, with /safe off and your PIN (see bibi.py).
"""
import difflib
import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path


SKIP = {".git", "node_modules", "vendor", "__pycache__", ".venv", "_backups"}
ANYWHERE = "admin"  # typed as the work folder: no folder limit at all
SAFE_REFUSAL = ("Safe mode is ON, so nothing on this computer can be changed or run right now "
                "(reading files is still fine). Tell the person that they can switch safe mode off "
                "with /safe off, which needs their PIN. Do not try again before that.")
SAFE_NOTE = ("\n\nSAFE MODE IS ON: you can only read and list files. You cannot write or change "
             "files and you cannot run commands, and you must not try. If the task needs a "
             "change, say what you would do and that the person must switch safe mode off "
             "first with /safe off (it needs their PIN).")
MAX_ROUNDS = 15  # safety limit on tool-call rounds per go (the person can continue)
LIMIT_NOTE = (
    "[System note: you have almost used up your tool rounds for this go. Do NOT call "
    "any more tools. Write a short summary, in the language the person uses: what you "
    "have done so far (files read, changed or created, commands run), what is still "
    "left to do, and then ask whether the person wants you to continue.]")
CONTINUE_NOTE = ("[The person wants you to continue. Tools are available again. "
                 "Carry on with the remaining work.]")


def check_base(base, trees, flats):
    """Why this folder can't be given as a work folder, or None if it is fine.
    trees: Bibi's stored data. A work folder may not be that data or inside it.
    A bigger folder (even a whole drive) is fine: the file tools still treat
    the data as off limits inside it (see WorkAgent._protected).
    flats: Bibi's program folders; their own files stay protected the same way."""
    base = Path(base).resolve()
    for t in trees:
        t = Path(t).resolve()
        if base == t or t in base.parents:
            return "That folder is inside Bibi's own data, so it can't be used."
    return None


def check_admin_base(base, trees):
    """Admin version of check_base: any folder is fine except Bibi's data
    itself (a folder that merely CONTAINS the data is fine, the data stays
    protected inside it) or a whole drive."""
    base = Path(base).resolve()
    if base.parent == base:
        return "Pick a project folder, not a whole drive."
    for t in trees:
        t = Path(t).resolve()
        if base == t or t in base.parents:
            return "That folder is inside Bibi's stored data, which is managed from the admin menus."
    return None


def check_unrestricted(trees):
    """The 'admin' (no folder limit) setting is only a problem if Bibi has no
    stored data folder to protect, which never happens in normal use."""
    return None


def rules(root, commands, unrestricted=False, scripts_dir=None):
    """Instructions added to Bibi's normal system prompt while working."""
    reach = ("You can reach files anywhere on this device (use full paths outside "
             "this folder), except Bibi's own stored data." if unrestricted
             else "You can only reach files inside this folder. ")
    text = (f"WORK MODE: you are also a coding agent working in the person's project "
            f"folder, {root}. {reach}"
            "Always read a file before editing it. Prefer replace_in_file for small "
            "changes. Make the smallest change that solves the task, then briefly "
            "explain what you did. The person approves every change before it happens.")
    where = (f"this private folder: {scripts_dir} (never in the project's own 'scripts' folder)"
             if scripts_dir else "a 'scripts' subfolder")
    if not commands:
        text += " You cannot run commands."
    else:
        text += (" AUTOMATE, DON'T TYPE: every command costs the person an approval, so "
                 "never run a job as a series of separate commands. If a job needs two or more "
                 "commands, or could be needed again, first write ONE script (Python, or a .bat "
                 f"file on Windows) in {where} with write_file, then run it with a "
                 f"SINGLE run_command. Before writing a new script, list_files {where} "
                 "and the work folder and reuse a script that already does the job. "
                 "Make scripts non-interactive (no questions), print what they do, and exit "
                 "with an error message when something fails. After running one, tell the person "
                 "its name so they can run it again themselves.")
        if (Path(root) / "github_upload.py").is_file():
            text += (" UPLOADING TO GITHUB: a ready script exists. Run exactly one command: "
                     "python github_upload.py \"short description of the change\" . Do not run "
                     "git add, commit or push yourself, and do not write another uploader. If "
                     "the script prints STOP or ERROR, show that message to the person and "
                     "stop.")
    return text


def _spec(name, desc, props, required):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": {
            k: {"type": "string", "description": v} for k, v in props.items()},
            "required": required}}}


class CommandApprovals:
    """Commands you already approved, remembered per folder, so the same command in the
    same folder is not asked again. One private file in Bibi's stored data (the
    file tools can't reach it, so Bibi can't approve things for herself)."""
    MAX = 200

    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [x for x in data if isinstance(x, list) and len(x) == 2] if isinstance(data, list) else []

    def _save(self, items):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(items[-self.MAX:], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def has(self, folder, command):
        return [str(folder), command.strip()] in self._load()

    def add(self, folder, command):
        items, entry = self._load(), [str(folder), command.strip()]
        if entry not in items:
            self._save(items + [entry])

    def items(self):
        return self._load()

    def forget(self, number):
        items = self._load()
        if 1 <= number <= len(items):
            removed = items.pop(number - 1)
            self._save(items)
            return removed
        return None

    def clear(self):
        self._save([])


class WorkAgent:
    def __init__(self, client, model, extra, trees=(), flats=(), admin=False, allow=(), approvals=None,
                 locked=None):
        self.client, self.model, self.extra = client, model, extra
        self.locked = locked  # callable: True while safe mode is on (re-checked on every change/command)
        self.approvals = approvals  # CommandApprovals of the person working, or None
        # folders inside Bibi's stored data that the agent may still use (private task scripts)
        self.allow = [Path(a).resolve() for a in allow]
        self.admin = admin
        self.trees = [Path(t).resolve() for t in trees]
        self.flats = [Path(f).resolve() for f in flats]
        self.base = self.root = self.previous = None
        self.commands = False
        self.unrestricted = False
        self.command_log = []  # commands the person approved and that ran, in order
        self.ok_log = []       # the ones that finished with exit code 0 (used to build task scripts)
        self.messages = []        # the work conversation, kept apart from the normal chat
        self.folder_note = ""     # tells the model about a folder switch, once

    def is_locked(self):
        """Safe mode. If the check itself fails we stay locked: never guess towards 'allowed'."""
        try:
            return bool(self.locked and self.locked())
        except Exception:
            return True

    # ----- rights -----
    def sync(self, folder, commands):
        """Apply the rights the admin gave. Returns a problem text, or None."""
        unrestricted = str(folder).strip().lower() == ANYWHERE
        if unrestricted:  # start in Bibi's own program folder when known, else home
            prog = self.flats[0] if self.flats and self.flats[0].is_dir() else Path.home()
            base = prog.resolve()
        else:
            base = Path(folder).resolve()
        problem = None if base.is_dir() else f"The work folder {base} does not exist."
        if not problem and unrestricted:
            problem = check_unrestricted(self.trees)
        elif not problem:
            problem = (check_admin_base(base, self.trees) if self.admin
                       else check_base(base, self.trees, self.flats))
        if problem:
            return problem
        self.commands = bool(commands)
        if unrestricted != self.unrestricted:
            self.base = None  # switching between limited and unlimited: start clean
        self.unrestricted = unrestricted
        if base != self.base:  # new or changed folder: start clean
            self.base = self.root = base
            self.previous = None
            self.messages = []
            self.folder_note = ""
        return None

    # ----- folders -----
    def change_folder(self, arg):
        """/cd: switch folder, but never outside the folder the admin allowed."""
        arg = arg.strip().strip('"')
        if not arg:
            try:
                subs = sorted(p.name for p in self.root.iterdir()
                              if p.is_dir() and p.name not in SKIP
                              and not p.name.startswith(".") and not self._protected(p))
            except OSError:
                subs = []
            return (f"Working folder: {self.root}\nSubfolders: {', '.join(subs[:40]) or '(none)'}\n"
                    "Use /cd NAME, /cd .. or /cd - to go back. You can work inside "
                    f"{self.base} only." if not self.unrestricted
                    else "You can go to any folder on this device (/cd C:\\path or /cd /path).")
        if arg == "-":
            if self.previous is None:
                return "There is no previous folder yet."
            target = self.previous
        else:
            target = (self.root / Path(arg)).resolve()
        if not target.is_dir():
            return f"Not a folder: {target}"
        if (not self.unrestricted and target != self.base
                and self.base not in target.parents):
            return f"You can only work inside {self.base}."
        if self._protected(target):
            return "That folder is off limits."
        if target == self.root:
            return f"Already in {self.root}"
        self.previous, self.root = self.root, target
        self.folder_note = (f"[The working folder changed to {self.root}. Files from the "
                            "previous folder are not available here.]\n")
        return f"Working folder is now {self.root}"

    # ----- safety -----
    def _allowed(self, p):
        return any(p == a or a in p.parents for a in self.allow)

    def _protected(self, p):
        if self._allowed(p):
            return False  # an exception the program made on purpose, e.g. the private task scripts
        if any(p == t or t in p.parents for t in self.trees):
            return True  # Bibi's stored data is always off limits
        # Bibi's program files are off limits too, except with the "admin"
        # (no folder limit) right, so the admin can improve Bibi herself.
        return (not self.unrestricted) and any(p.parent == f for f in self.flats)

    def safe(self, path):
        p = (self.root / path).resolve()
        if (not self.unrestricted and p != self.root and self.root not in p.parents
                and not self._allowed(p)):
            raise ValueError("Path is outside the work folder")
        if self._protected(p):
            raise ValueError("Bibi's own files are off limits")
        return p

    @staticmethod
    def confirm(question):
        return input(f"\n{question} [y/N] ").strip().lower() == "y"

    # ----- tools -----
    def list_files(self, path="."):
        base = self.safe(path)
        out = []
        for p in sorted(base.rglob("*")):
            if any(part in SKIP for part in p.parts) or p.is_dir() or self._protected(p):
                continue
            try:
                out.append(str(p.relative_to(self.root)))
            except ValueError:
                out.append(str(p))
        return "\n".join(out[:300]) or "(empty)"

    def read_file(self, path, start_line="", end_line=""):
        p = self.safe(path)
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
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines(True)
        try:
            first = max(1, int(start_line)) if str(start_line).strip() else 1
            last = int(end_line) if str(end_line).strip() else len(lines)
        except ValueError:
            return "Error: start_line and end_line must be numbers."
        text, shown = "", 0
        for line in lines[first - 1:last]:
            if len(text) + len(line) > 30000:
                break
            text += line
            shown += 1
        end = first + shown - 1
        if first == 1 and end >= len(lines):
            return text  # the whole file, same as before
        note = f"\n[Lines {first}-{end} of {len(lines)}."
        if end < len(lines):
            note += f" Call read_file again with start_line={end + 1} to continue."
        return text + note + "]"

    def write_file(self, path, content):
        if self.is_locked():
            return SAFE_REFUSAL
        p = self.safe(path)
        old = p.read_text(encoding="utf-8") if p.exists() else ""
        diff = "".join(difflib.unified_diff(
            old.splitlines(True), content.splitlines(True), "before", "after"))
        print(f"\n--- write_file: {path} ---\n{diff or '(new/identical file)'}")
        if not self.confirm("Apply this change?"):
            return "The person rejected the change."
        if (self.admin or self.unrestricted) and p.exists():  # keep the old version, so a change can be undone
            try:
                try:
                    rel = p.relative_to(self.base)
                except ValueError:  # a file outside the home folder: keep its full path
                    rel = Path(p.anchor.replace(":", "").strip("\\/") or "root", *p.parts[1:])
                saved = (self.base / "_backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
                         / rel)
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, saved)
                print(f"(old version saved in {saved})")
            except Exception as e:
                print(f"(could not save a backup: {e})")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"Wrote {path}"

    def replace_in_file(self, path, old, new):
        if self.is_locked():
            return SAFE_REFUSAL
        p = self.safe(path)
        text = p.read_text(encoding="utf-8")
        if text.count(old) != 1:
            return f"Error: 'old' must match exactly once (found {text.count(old)})."
        return self.write_file(path, text.replace(old, new))

    def run_command(self, command):
        if self.is_locked():
            return SAFE_REFUSAL
        if not self.commands:
            return "Not allowed: this person has no permission to run commands."
        print(f"\n--- run_command: {command}")
        if self.approvals and self.approvals.has(self.root, command):
            print("(you approved this exact command in this folder before, running it)")
        else:
            if not self.confirm("Run this command?"):
                return "The person rejected the command."
            if self.approvals:
                try:
                    self.approvals.add(self.root, command)  # remember it for next time
                except OSError as e:
                    print(f"(could not remember this approval: {e})")
        self.command_log.append(command)
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")  # git must never wait for typing
        try:
            r = subprocess.run(command, shell=True, cwd=self.root, capture_output=True,
                               text=True, timeout=300, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return ("Error: the command took longer than 300 seconds and was stopped. "
                    "It may be waiting for input; use a non-interactive command or script.")
        out = (r.stdout + r.stderr)[-8000:] or "(no output)"
        if r.returncode == 0:
            self.ok_log.append(command)
        return out if r.returncode == 0 else f"[exit code {r.returncode}]\n{out}"

    def _funcs(self):
        funcs = {"list_files": self.list_files, "read_file": self.read_file}
        if not self.is_locked():
            funcs.update({"write_file": self.write_file, "replace_in_file": self.replace_in_file})
            if self.commands:
                funcs["run_command"] = self.run_command
        return funcs

    def _tools(self):
        tools = [
            _spec("list_files", "List project files.", {"path": "Folder, default '.'"}, []),
            _spec("read_file", "Read a file. Long files can be read in parts.",
                  {"path": "File path",
                   "start_line": "Optional first line number to read",
                   "end_line": "Optional last line number to read"}, ["path"]),
        ]
        if self.is_locked():
            return tools   # safe mode: reading only
        tools += [
            _spec("write_file", "Create or overwrite a file with full content.",
                  {"path": "File path", "content": "Full new content"}, ["path", "content"]),
            _spec("replace_in_file",
                  "Replace one exact snippet in a file. Prefer this for small edits.",
                  {"path": "File path", "old": "Exact text to replace (must be unique)",
                   "new": "Replacement text"}, ["path", "old", "new"]),
        ]
        if self.commands:
            tools.append(_spec("run_command", "Run ONE shell command in the project folder (it is approved by the person). "
                               "For a job with several steps, write a script file first and run it with one command here.",
                               {"command": "Shell command"}, ["command"]))
        return tools

    # ----- one task -----
    def turn(self, task, system):
        """Do one task. `system` is Bibi's system prompt plus the work rules."""
        if self.is_locked():
            system += SAFE_NOTE
        if not self.messages:
            self.messages = [{"role": "system", "content": system}]
        else:
            self.messages[0]["content"] = system
        snapshot = list(self.messages)  # to undo a half-finished task if it fails
        self.messages.append({"role": "user", "content": self.folder_note + task})
        self.folder_note = ""
        try:
            self._loop()
        except Exception as e:
            self.messages = snapshot
            print(f"\n(error: {e})")
        except KeyboardInterrupt:
            self.messages = snapshot
            raise

    def _loop(self):
        funcs = self._funcs()
        tools = self._tools()
        while True:
            if self._rounds(funcs, tools):
                return
            # Round limit reached and Bibi has summed up what she did so far.
            # Let the person decide whether she carries on.
            try:
                answer = input("\nBibi reached the limit of tool rounds for one go. "
                               "Continue with the task? [y/N]: ").strip().lower()
            except EOFError:
                answer = ""
            if answer not in ("y", "yes", "j", "ja"):
                print("(Stopped. You can tell Bibi to continue later.)")
                return
            self.messages.append({"role": "user", "content": CONTINUE_NOTE})

    def _rounds(self, funcs, tools):
        """Up to MAX_ROUNDS model calls. True = the task is finished. False = the
        limit was reached (the last round has no tools and ends in a summary)."""
        for i in range(MAX_ROUNDS):
            last = i == MAX_ROUNDS - 1
            if last:
                # Nearly out of rounds: no more tools, write a summary instead.
                self.messages.append({"role": "user", "content": LIMIT_NOTE})
            kwargs = {} if last else {"tools": tools}
            resp = self.client.chat.completions.create(
                model=self.model, messages=self.messages, **kwargs, **self.extra)
            msg = resp.choices[0].message
            if last or not msg.tool_calls:
                text = msg.content or ""
                if last and not text.strip():
                    text = "(I ran out of tool rounds before I could write a summary.)"
                # Store plain text only: a stray tool call here would have no answer.
                self.messages.append({"role": "assistant", "content": text})
                print(f"\nBibi: {text}")
                return not last
            self.messages.append(msg)
            for call in msg.tool_calls:
                name = call.function.name
                try:
                    args = json.loads(call.function.arguments or "{}")
                    result = funcs[name](**args)
                except Exception as e:
                    result = f"Error: {e}"
                self.messages.append({"role": "tool", "tool_call_id": call.id,
                                      "content": str(result)})
        return False