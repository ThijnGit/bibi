"""Automation notes: things Bibi did that people may ask often.

After Bibi finishes a task with real actions (for example adding or deleting an agenda
event) she judges the task: is this a KIND of request people will ask again and again,
where a dedicated function would be faster and more reliable than improvising with her
general tools? Or was it a one-time question or a one-off job? Only the first kind is
written down, in ONE private file in Bibi's stored data:

    Private_Info_BiBi\\automation_notes.json

When the admin runs /improve in admin work mode, Bibi reads the open notes and proposes
(and, after the admin's OK, writes) the functions. The admin marks a note as done with
/notes done N. Nothing here changes any code by itself.
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path

MAX_EXAMPLES = 3
MAX_NOTES = 60
MAX_IN_PROMPT = 12  # most open notes put in the /improve prompt

JUDGE_SYSTEM = (
    "You are Bibi, looking back at a task you just finished for a person. Decide if it is "
    "worth AUTOMATING: building a dedicated function or command for this KIND of request, "
    "because people will ask for it again and again and a dedicated function would be "
    "faster and more reliable than you improvising with your general tools each time.\n\n"
    "AUTOMATE when it is a routine, repeatable kind of request, such as a multi-step job "
    "you had to put together yourself (for example 'move an event' = delete + add, or "
    "'find a free hour and add an event there'), or something clearly useful on a regular "
    "basis (a daily or weekly routine).\n"
    "ONCE when it was a one-time question, a one-off job, small talk, something personal "
    "to one moment, or something that is already built in (see the list of built-in "
    "features: do not note what already exists as a command).\n"
    "SAME when it is the same kind of request as a note that is already written down.\n\n"
    "For a request answered in the normal chat (no tools): a plain answer, advice, an "
    "explanation, a recipe, small talk or a general knowledge question is ONCE. Weather, "
    "news, prices and scores are already handled by live-data helper functions: ONCE. Only "
    "AUTOMATE a routine job someone would repeat (a daily or weekly routine, the same kind "
    "of report, conversion or form filled in again and again) where a dedicated function "
    "or command would clearly beat a normal chat answer.\n\n"
    "Reply with exactly ONE line, nothing else:\n"
    "ONCE\n"
    "SAME: <name of the existing note>\n"
    "AUTOMATE: <short_name_with_underscores> | <what the function would do, 1-2 sentences> "
    "| <an example request, written generally: no names, no private details>"
)


def worth_judging(actions):
    """Only tasks where Bibi really DID something are judged (so normal chatting stays fast):
    an event was added or deleted, or it took several steps. A single look at the agenda is
    just a question."""
    names = [a[0] for a in actions]
    return any(n in ("add_event", "delete_event") for n in names) or len(names) >= 3


# A request typed in the normal chat that looks like a JOB (an order, or something that comes
# back regularly). Only these are judged, so normal chatting stays fast.
_TASK_START = re.compile(
    r"^(please\s+|can you\s+|could you\s+|would you\s+|kun je\s+|kan je\s+|wil je\s+|"
    r"alsjeblieft\s+)?(make|create|write|draft|give|send|remind|summari[sz]e|list|translate|"
    r"convert|rename|sort|plan|schedule|track|check|compare|calculate|prepare|organi[sz]e|"
    r"generate|fill|format|schrijf|maak|geef|stuur|herinner|vat|vertaal|bereken|controleer|"
    r"bepaal)\b", re.I)
_TASK_RECUR = re.compile(
    r"\b(every|each|daily|weekly|monthly|always|again|as usual|elke|iedere|dagelijks|"
    r"wekelijks|maandelijks|altijd|weer|zoals gisteren|zoals vorige)\b", re.I)


def looks_like_task(text):
    t = text.strip()
    return len(t.split()) >= 4 and not t.startswith("/") and bool(
        _TASK_START.search(t) or _TASK_RECUR.search(t))


def format_steps(actions):
    lines = []
    for name, args, result in actions:
        if name == "chat_answer":
            lines.append("- answered in the normal chat: " + str(result).strip().replace("\n", " ")[:300])
            continue
        shown = ", ".join(f"{k}={str(v)[:40]!r}" for k, v in (args or {}).items())
        lines.append(f"- {name}({shown}) -> {str(result).strip().splitlines()[0][:100] if str(result).strip() else ''}")
    return "\n".join(lines)


def clean_name(text):
    name = re.sub(r"[^a-z0-9_]+", "_", str(text).strip().lower()).strip("_")
    return name[:40]


class AutomationNotes:
    def __init__(self, path):
        self.path = Path(path)

    # ----- storage -----
    def all(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [n for n in data if isinstance(n, dict) and n.get("name")] if isinstance(data, list) else []

    def _save(self, notes):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(notes[-MAX_NOTES:], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def open(self):
        return [n for n in self.all() if n.get("status", "open") == "open"]

    def find(self, name):
        name = clean_name(name)
        for n in self.all():
            if clean_name(n["name"]) == name:
                return n
        return None

    # ----- writing notes -----
    def add(self, name, idea, example, source):
        notes = self.all()
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        note = {"name": clean_name(name), "idea": idea.strip(), "examples": [example.strip()] if example.strip() else [],
                "source": source, "count": 1, "first": now, "last": now, "status": "open"}
        self._save(notes + [note])
        return note

    def bump(self, name, example=""):
        notes = self.all()
        for n in notes:
            if clean_name(n["name"]) == clean_name(name):
                n["count"] = int(n.get("count", 1)) + 1
                n["last"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                if example.strip() and example.strip() not in n.get("examples", []):
                    n["examples"] = (n.get("examples", []) + [example.strip()])[-MAX_EXAMPLES:]
                self._save(notes)
                return n
        return None

    def set_status(self, number, status):
        """number = the number shown in the list of OPEN notes. status: 'done' or 'dropped'."""
        opened = self.open()
        if not 1 <= number <= len(opened):
            return None
        target = opened[number - 1]
        notes = self.all()
        for n in notes:
            if n is not None and n["name"] == target["name"] and n.get("first") == target.get("first"):
                n["status"] = status
                self._save(notes)
                return n
        return None

    # ----- showing notes -----
    def describe(self, notes=None):
        notes = self.open() if notes is None else notes
        out = []
        for i, n in enumerate(notes[:MAX_IN_PROMPT], 1):
            ex = "; ".join(n.get("examples", [])) or "-"
            out.append(f"{i}. {n['name']} (asked {n.get('count', 1)}x, first {n.get('first', '?')})\n"
                       f"   Idea: {n['idea']}\n   Example: {ex}")
        return "\n".join(out)


def judge(client, model, extra, source, request, actions, builtin, notes):
    """Ask the model for one verdict line. Returns None (once / nothing useful), or
    ('SAME', name) or ('AUTOMATE', name, idea, example)."""
    known = "\n".join(
        f"- {n['name']}: {n['idea']}" + (" (already built)" if n.get("status") == "done" else "")
        for n in notes.all()) or "(nothing yet)"
    user = (f"Where: {source}\nThe request: {request}\n\nWhat you did:\n{format_steps(actions)}\n\n"
            f"Built-in features (do not note these):\n{builtin}\n\nNotes already written down:\n{known}")
    resp = client.chat.completions.create(
        model=model, temperature=0, **(extra or {}),
        messages=[{"role": "system", "content": JUDGE_SYSTEM}, {"role": "user", "content": user}])
    text = re.sub(r"<think>.*?</think>", "", resp.choices[0].message.content or "", flags=re.S).strip()
    line = next((l.strip() for l in text.splitlines() if l.strip()), "")
    head, _, rest = line.partition(":")
    head = head.strip().upper()
    if head == "SAME" and rest.strip():
        return ("SAME", rest.strip())
    if head == "AUTOMATE":
        parts = [p.strip() for p in rest.split("|")]
        if len(parts) >= 2 and clean_name(parts[0]) and parts[1]:
            return ("AUTOMATE", parts[0], parts[1], parts[2] if len(parts) > 2 else "")
    return None


def note_after_task(notes, client, model, extra, source, request, actions, builtin, force=False):
    """Judge a finished task and write it down if it should be automated.
    Returns ('new', note), ('again', note) or None. force=True skips the 'did she really do
    something' check (used for requests answered in the normal chat)."""
    if not force and not worth_judging(actions):
        return None
    verdict = judge(client, model, extra, source, request, actions, builtin, notes)
    if verdict is None:
        return None
    if verdict[0] == "SAME":
        hit = notes.find(verdict[1])
        return ("again", notes.bump(hit["name"])) if hit else None
    _, name, idea, example = verdict
    if notes.find(name):  # same name as a note that exists: count it, don't repeat it
        return ("again", notes.bump(name, example))
    return ("new", notes.add(name, idea, example, source))


def improve_task_part(notes):
    """The extra part of the /improve task when there are open automation notes."""
    return (
        "\n\nAUTOMATION NOTES. While working for people you wrote down requests that may be "
        "asked often, with how many times each was asked. They are listed below. Put them "
        "FIRST in your list (they do not count towards the 5 proposals). For each note say "
        "which function you would write, in which file (the agenda is in bibi_agenda.py), "
        "and how a person would use it (for example a new /command), or say why it is not "
        "worth a function. Prefer the notes that were asked most. When I approve one, write "
        "it as the smallest working function, keep every approval step the person has "
        "today, and check it with `python -m py_compile FILE`. Then tell me the number of "
        "the note so I can mark it as done.\n\nOPEN NOTES:\n" + notes)
