#!/usr/bin/env python3
r"""
Bibi: a local chat AI that remembers things about each person who uses it.

Every person has their OWN memory file. When someone starts Bibi, it asks who
is chatting and loads only that person's file, so the model never sees
anything about the other users.

How the "learning" works: the model itself never changes. After each
conversation, Bibi asks the model to pull out new facts the person stated and
a short summary, and saves them to that person's file. Next time, the file is
loaded into the system prompt.

Env vars:
    LLM_URL          default http://localhost:1234/v1
    LLM_MODEL        model ID from LM Studio
    LLM_REASONING    optional: low / medium / high / none
    BIBI_DATA        folder for all PRIVATE data (default: C:\Tools\Private_Info_BiBi)
                     profiles go in its users\ subfolder. Not kept by git.
    BIBI_GENERAL     folder for the GENERAL answers everybody shares (default:
                     General_Info_BiBi next to this program). Kept by git.
    BIBI_SHOW_USERS  set to 1 to list existing names at the login screen

'python bibi.py admin' (ai bibi admin) is for the ADMIN. It asks for the admin
PIN (set the first time) and lets you change Bibi's general behaviour for
everyone: add, edit or remove the personalities people can choose from, set the
default personality and general style, review or edit the stored general
answers, review the helper functions Bibi writes to fetch live data (weather,
news, prices; they only run after the admin approved them). Each helper is PUBLIC (general info
for everyone, no file access) or PRIVATE (needs one person's files or data: only
that person can use it, read-only inside their work folder); Bibi proposes the
scope, the program double-checks it, the admin can change it, and create or
manage people's profiles, including who may use work mode. Only admin mode adds
personalities or profiles; people just choose from what exists.
Personalities are plain files in DATA\personalities\ too.
The admin can also chat with Bibi about what she has learned and what she did
for people (menu 7). She sees all profiles and conversation notes, but no PINs.
Menu 8 is work mode for the admin: any folder, also Bibi's own program folder.
Menu 9 asks Bibi if she wants to improve her helper functions or her own code.
Menu 10 queues agent tasks (title, instructions, folder, commands yes/no). Run
them later with 'python bibi.py tasks' (ai bibi tasks): pick one or run all
pending; each change and command still needs your OK. Saved in DATA\tasks.json.
Each person picks their own personality, adaptation and style inside a chat
(/setup, /personality, /adapt).

Work mode: the coding-agent tools of 'ai work' (read and change files, run
commands in a project folder) also work inside Bibi, but only for people the
admin gave work rights (Profiles, "w N"). The admin picks one folder per person
and whether commands are allowed. See bibi_work.py.

Commands while chatting:
    /memory          show everything Bibi remembers about you
    /remember TEXT   store a fact yourself
    /forget N        delete fact number N   (/forget all  wipes your memory)
    /save            let Bibi learn from the conversation so far
    /pin             set, change or remove your PIN
    /share on|off    let your favorites (color, food, ...) count towards Bibi's own
                     favorites, anonymously (default: on)
    /bibi            show Bibi's own favorites
    /setup           pick your own personality, adaptation and style in one go
    /work            work mode: let Bibi read and change files in your project folder
                     (only if the admin gave you the right)
    /agenda          agenda mode: Bibi sees your Google Calendar, summarizes your day,
                     week or month and adds events (see bibi_agenda.py, AGENDA_SETUP.md).
                     Ask about your agenda in normal chat and she offers to open it.
    /place CITY      your home town, used for local questions like the weather
    /personality     choose a ready-made personality (/personality N, or none)
    /adapt on|off    let Bibi adapt to how you write and talk (/adapt reset forgets it)
    /quick on|off    instant answers for general questions (they use a neutral style)
    /qa              show how many general questions Bibi has stored  (/qa clear wipes them)
    /style           show how you told Bibi to talk to you (change it with /setup)
    /switch          save, clear the screen and let someone else log in
    /exit            save what was learned and quit
"""
import builtins
import collections
import getpass
import hashlib
import hmac
import json
import os
import queue
import re
import shutil
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path

from openai import OpenAI

from bibi_agenda import AgendaAgent, run_agenda, wants_agenda
from bibi_llm import CODE_MODEL, ensure_loaded
from bibi_qa import LIVE_WORDS, QAMemory, is_cacheable, migrate_folder, tokens
from bibi_skills import SkillStore, classify, lint, parse_skill, uses_files
from bibi_work import CommandApprovals, WorkAgent, check_base, rules as work_rules

BASE_URL = os.getenv("LLM_URL", "http://localhost:1234/v1")
MODEL = os.getenv("LLM_MODEL", "local-model")
# Coding questions and work mode go to a coding model. Set LLM_CODE_MODEL to another
# LM Studio model ID, or to an empty value to use the normal model for everything.
# (CODE_MODEL comes from bibi_llm.py, which also loads it with context length 16384
# and GPU offload 32 the first time it is needed.)
WORK_MODEL = CODE_MODEL or MODEL
# Agenda mode is about planning and language, not code: it uses the normal model
# (Gemma). Set LLM_AGENDA_MODEL to use another model for it.
AGENDA_MODEL = os.getenv("LLM_AGENDA_MODEL", "").strip() or MODEL
DATA_DIR = Path(os.getenv("BIBI_DATA") or r"C:\Tools\Private_Info_BiBi")
USERS_DIR = DATA_DIR / "users"          # one file per person
TASK_SCRIPTS_DIR = USERS_DIR / "scripts"  # scripts Bibi makes for admin tasks: private, never in a project folder
LEGACY_FILE = Path(__file__).with_name("bibi_memory.json")  # from the single-user version
MAX_FACTS_IN_PROMPT = 60
MAX_SUMMARIES = 5

# Bibi's own favorites come from anonymous counts across all users.
TRAITS_FILE = DATA_DIR / "bibi_traits.json"
TOPICS = ("color", "animal", "food", "music", "season", "hobby")
MIN_VOTES = int(os.getenv("BIBI_MIN_VOTES", "3"))  # people needed before Bibi adopts a favorite

# Admin settings (python bibi.py admin): Bibi's general behaviour for everyone.
GENERAL_FILE = DATA_DIR / "general.json"   # default personality + general style
ADMIN_FILE = DATA_DIR / "admin.json"       # admin PIN

# General questions and answers are shared by everybody and contain nothing personal,
# so they do NOT live in DATA_DIR (Private_Info_BiBi is in .gitignore). They live in
# General_Info_BiBi\answers\ next to this program, one file per keyword.
GENERAL_DIR = Path(os.getenv("BIBI_GENERAL") or Path(__file__).resolve().parent / "General_Info_BiBi")
OLD_QA_DIR = DATA_DIR / "BiBi"           # where earlier versions kept them
qa = QAMemory(GENERAL_DIR / "answers")
MAX_PENDING = 10   # most answers filed per save, so quitting stays quick
QA_SYSTEM = (
    "Answer the question briefly and factually in 1-4 sentences, in the same "
    "language as the question. Do not address a specific person and do not "
    "use any names. If the answer depends on the current date or time, or on "
    "who is asking, reply with exactly: SKIP"
)

# Helper functions Bibi writes for live data (weather, news...). See bibi_skills.py.
skills = SkillStore(DATA_DIR / "skills")
MAX_SKILLS_PER_SAVE = 3
SKILL_SYSTEM = (
    "You write small Python helper functions that fetch LIVE information from "
    "the internet for a chat assistant.\n"
    "Reply in exactly this format:\n"
    "KEYWORDS: 5 to 10 lowercase words, English and Dutch, that appear in "
    "questions this helper can answer (for example: weather, forecast, weer)\n"
    "DESCRIPTION: one short sentence\n"
    "SCOPE: public or private (see the rules)\n"
    "```python\n"
    "def run(question, place=\"\"):\n"
    "    ...\n"
    "    return \"plain text with the facts\"\n"
    "```\n"
    "Rules:\n"
    "- Standard library only. Allowed imports: urllib.request, urllib.parse, "
    "urllib.error, json, re, math, datetime, time, html, statistics, "
    "xml.etree.ElementTree, zoneinfo, decimal, collections.\n"
    "- Use free HTTPS APIs that need no API key. Example for weather: Open-Meteo "
    "(https://geocoding-api.open-meteo.com/v1/search?name=CITY to find "
    "coordinates, then https://api.open-meteo.com/v1/forecast?latitude=..&"
    "longitude=..&current=temperature_2m,precipitation,wind_speed_10m,"
    "weather_code&daily=temperature_2m_max,temperature_2m_min,"
    "precipitation_sum&timezone=auto).\n"
    "- Take the place from the question; if there is none use `place`; if that "
    "is empty too, return 'I need to know which place you mean.'\n"
    "- Always pass a timeout to urlopen. Catch every error and return a short "
    "message instead of raising.\n"
    "- Return a short plain-text summary of the facts, not JSON.\n"
    "- SCOPE public: the helper only fetches general information from the internet "
    "that is the same for everybody (weather, news, prices, scores, the time). "
    "SCOPE private: it needs a local file or folder, or anything that belongs to one "
    "person (their notes, documents, spreadsheets, agenda, accounts). When unsure, "
    "choose private.\n"
    "- A PUBLIC helper has no file access at all and no open().\n"
    "- A PRIVATE helper may READ files, only with open(name) in read mode, csv, "
    "pathlib, glob, fnmatch or os.path (also allowed). Take the file name from the "
    "question; relative names are inside the person's own folder. Never write, move "
    "or delete anything.\n"
    "- Never use eval(), exec(), os (except os.path) or subprocess."
)

PERSONA = (
    "You are Bibi, a warm, curious personal companion who gets to know one "
    "person over time. Keep replies short and natural. Use what you remember "
    "about them when it fits, but never invent memories: if you are not sure "
    "about something, ask. Notice their habits (for example how they greet "
    "you) and mention them naturally now and then, without overdoing it. "
    "You only know what is listed below about the person you are talking to. "
    "Other people may also use this computer, but you know nothing about them "
    "and must never guess or talk about them."
)

client = OpenAI(base_url=BASE_URL, api_key="local")


# Every request goes through ensure_loaded(), so switching between Gemma and Qwen always
# unloads/loads the right model first - also for the small helper calls (agenda check,
# learning, Q&A, skills) that used to talk to Gemma while Qwen was still loaded.
_raw_create = client.chat.completions.create


def _create_with_swap(*args, **kwargs):
    m = kwargs.get("model")
    if m:
        ensure_loaded(m)
    return _raw_create(*args, **kwargs)


client.chat.completions.create = _create_with_swap
EXTRA = {}
if os.getenv("LLM_REASONING"):
    EXTRA["reasoning_effort"] = os.getenv("LLM_REASONING")


def clear():
    if os.getenv("BIBI_WEB"):  # no real screen to clear in the web page
        print("\n" + "-" * 30)
        return
    os.system("cls" if os.name == "nt" else "clear")


# ---------- profiles & memory ----------
def slugify(name):
    s = "".join(c.lower() if c.isalnum() else "_" for c in name.strip())
    return "_".join(p for p in s.split("_") if p)[:40]


def approvals_for(name):
    """The commands this person approved before (private, one file per person)."""
    return CommandApprovals(USERS_DIR / "approved_commands" / f"{slugify(name)}.json")


def profile_path(name):
    return USERS_DIR / f"user_{slugify(name)}.json"


def new_memory(name):
    return {"name": name.strip(), "pin": None, "facts": [], "summaries": [],
            "sessions": 0, "last_seen": None, "likes": {}, "share": True, "style": {},
            "personality": None, "adapt": False, "talk_style": "", "quick": True,
            "pin_pending": False, "place": "", "work": None}


def load_memory(path):
    try:
        mem = json.loads(path.read_text(encoding="utf-8"))
        mem.setdefault("likes", {})
        mem.setdefault("share", True)
        mem.setdefault("style", {})
        mem.setdefault("personality", None)
        mem.setdefault("adapt", False)
        mem.setdefault("talk_style", "")
        mem.setdefault("quick", True)
        mem.setdefault("pin_pending", False)
        mem.setdefault("place", "")
        mem.setdefault("work", None)
        return mem
    except Exception:
        backup = path.with_suffix(".broken.json")
        path.replace(backup)
        print(f"(profile file was unreadable, moved to {backup.name})")
        return None


def save_memory(mem, path):
    USERS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(mem, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def add_fact(mem, text, source="learned"):
    text = text.strip()
    if not text:
        return False
    if text.lower() in {f["text"].lower() for f in mem["facts"]}:
        return False
    mem["facts"].append({"text": text, "date": datetime.now().strftime("%Y-%m-%d"),
                         "source": source})
    return True


# ---------- Bibi's own favorites (anonymous, shared by everyone) ----------
# Only counts are stored, e.g. {"color": {"blue": 3, "red": 1}}. No names.
# Each person's own choice is also kept in their own profile, so it can be
# changed or taken back (/share off, /forget all).
def load_traits():
    try:
        traits = json.loads(TRAITS_FILE.read_text(encoding="utf-8"))
        traits.setdefault("topics", {})
        return traits
    except Exception:
        return {"topics": {}}


def save_traits(traits):
    TRAITS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = TRAITS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(traits, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(TRAITS_FILE)


def _remove_vote(traits, topic, value):
    counts = traits["topics"].get(topic, {})
    if value in counts:
        counts[value] -= 1
        if counts[value] <= 0:
            del counts[value]
    if not counts:
        traits["topics"].pop(topic, None)


def vote(mem, topic, value):
    """Count this person's favorite for a topic (one vote per person per topic)."""
    old = mem["likes"].get(topic)
    if old == value:
        return False
    traits = load_traits()
    if old:
        _remove_vote(traits, topic, old)
    counts = traits["topics"].setdefault(topic, {})
    counts[value] = counts.get(value, 0) + 1
    mem["likes"][topic] = value
    save_traits(traits)
    return True


def retract_votes(mem):
    """Take back all of this person's votes."""
    if not mem["likes"]:
        return
    traits = load_traits()
    for topic, value in mem["likes"].items():
        _remove_vote(traits, topic, value)
    mem["likes"] = {}
    save_traits(traits)


def bibi_favorites():
    """Most popular value per topic, once at least MIN_VOTES people voted."""
    favs = {}
    for topic, counts in load_traits()["topics"].items():
        if sum(counts.values()) >= MIN_VOTES:
            favs[topic] = max(counts, key=counts.get)
    return favs


# ---------- personalities (ready-made profiles anyone can choose) ----------
PERSONALITIES_DIR = DATA_DIR / "personalities"
BUILTIN_PERSONALITIES = {
    "friend": {
        "name": "Friendly buddy",
        "description": "casual, warm and chatty, like a good friend",
        "prompt": "Talk like a close, easygoing friend: relaxed everyday language, "
                  "warm, a bit of light humor, interested in their day.",
    },
    "coach": {
        "name": "Motivating coach",
        "description": "energetic and direct, helps you reach your goals",
        "prompt": "Be an upbeat, direct coach: encourage them, celebrate progress, "
                  "be honest when something isn't working, and often ask what "
                  "the next small step is.",
    },
    "listener": {
        "name": "Calm listener",
        "description": "gentle and patient, makes room for your feelings",
        "prompt": "Be calm, gentle and patient. Acknowledge feelings first, ask "
                  "open questions, and only give advice when they ask for it. "
                  "Keep a soft, steady tone.",
    },
    "jokester": {
        "name": "Funny sidekick",
        "description": "playful, jokes and puns, never takes itself seriously",
        "prompt": "Be playful and witty: jokes, puns and light emoji are welcome. "
                  "Stay kind, and drop the jokes when the person is upset or "
                  "the topic is serious.",
    },
    "professional": {
        "name": "Clear and professional",
        "description": "concise, polite and to the point",
        "prompt": "Be concise, polite and well organised. No slang, no emoji, no "
                  "small talk unless they start it. Get to the point.",
    },
    "teacher": {
        "name": "Patient teacher",
        "description": "explains step by step with simple examples",
        "prompt": "Explain things step by step in simple words with a concrete "
                  "example, check that they understood, and never make them "
                  "feel silly for asking.",
    },
}


def load_personalities(seed=False):
    """Personalities live as .json files in DATA_DIR/personalities. Each file
    needs a name, a description and a prompt; the file name is the key.
    Normal chats only READ them. Only admin mode (seed=True) writes the
    built-in ones to disk, and only admin mode can add, edit or delete any."""
    try:
        if seed and not any(PERSONALITIES_DIR.glob("*.json")):
            PERSONALITIES_DIR.mkdir(parents=True, exist_ok=True)
            for key, pers in BUILTIN_PERSONALITIES.items():
                (PERSONALITIES_DIR / f"{key}.json").write_text(
                    json.dumps(pers, indent=2, ensure_ascii=False), encoding="utf-8")
        found = {}
        for f in sorted(PERSONALITIES_DIR.glob("*.json")):
            try:
                pers = json.loads(f.read_text(encoding="utf-8"))
                if all(isinstance(pers.get(k), str) and pers[k].strip()
                       for k in ("name", "description", "prompt")):
                    found[f.stem] = pers
            except Exception:
                pass
        if found:
            return found
    except OSError:
        pass
    return dict(sorted(BUILTIN_PERSONALITIES.items()))  # same order as the files


def find_personality(arg, options):
    """Look up a personality by list number, key or name. None if unknown."""
    arg = arg.strip().lower()
    if arg.isdigit() and 1 <= int(arg) <= len(options):
        return list(options)[int(arg) - 1]
    for key, pers in options.items():
        if arg in (key.lower(), pers["name"].lower()):
            return key
    return None


def list_personalities(mem, options, mark_text="current"):
    for i, (key, pers) in enumerate(options.items(), 1):
        mark = f"  <- {mark_text}" if key == mem.get("personality") else ""
        print(f"  {i}. {pers['name']}: {pers['description']}{mark}")


# ---------- PIN (a simple lock, not strong security) ----------
def hash_pin(pin, salt_hex):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt_hex),
                               100_000).hex()


def make_pin(pin):
    salt = os.urandom(16).hex()
    return {"salt": salt, "hash": hash_pin(pin, salt)}


def read_pin(prompt):
    """Read a PIN and show * for each character, so you can see typing works."""
    if os.getenv("BIBI_WEB"):  # started by bibi_web.py: the PIN comes through the web page
        return input(prompt)
    if os.name == "nt":
        import msvcrt
        print(prompt, end="", flush=True)
        chars = []
        while True:
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                print()
                return "".join(chars)
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch in ("\x00", "\xe0"):   # arrow / function key: skip its 2nd code
                msvcrt.getwch()
                continue
            if ch == "\b":
                if chars:
                    chars.pop()
                    print("\b \b", end="", flush=True)
                continue
            chars.append(ch)
            print("*", end="", flush=True)
    return getpass.getpass(prompt)


def ask_new_pin(optional=True):
    """Ask for a new PIN twice. Returns a pin record, or None if skipped."""
    hint = "press Enter to skip" if optional else "press Enter to remove the PIN"
    while True:
        pin = read_pin(f"Choose a PIN ({hint}): ")
        if not pin:
            return None
        if len(pin) < 4:
            print("Please use at least 4 characters.")
            continue
        if read_pin("Repeat PIN: ") == pin:
            return make_pin(pin)
        print("The two PINs did not match, try again.")


def check_pin(mem):
    for _ in range(3):
        pin = read_pin("PIN: ")
        if hmac.compare_digest(hash_pin(pin, mem["pin"]["salt"]), mem["pin"]["hash"]):
            return True
        print("Wrong PIN.")
    return False


def change_pin(mem, path):
    record = ask_new_pin(optional=False)
    mem["pin"] = record
    save_memory(mem, path)
    print("PIN set. You will need it the next time you log in." if record
          else "PIN removed.")


# ---------- login ----------
def import_legacy():
    """Move memory from the old single-user bibi_memory.json into a profile."""
    if not LEGACY_FILE.exists():
        return
    print("Found memory from the old single-user version of Bibi.")
    name = input("Whose memory is this? (type a name, or press Enter to skip): ").strip()
    if not slugify(name):
        return
    try:
        old = json.loads(LEGACY_FILE.read_text(encoding="utf-8"))
    except Exception:
        print("(could not read the old file, skipping)")
        return
    mem = new_memory(name)
    mem["pin_pending"] = True
    for key in ("facts", "summaries", "sessions", "last_seen"):
        if key in old:
            mem[key] = old[key]
    save_memory(mem, profile_path(name))
    LEGACY_FILE.replace(LEGACY_FILE.with_suffix(".imported.json"))
    print(f"Imported as '{name}'.\n")


def pick_user():
    """Ask who is chatting. Returns (path, mem) or None to quit."""
    web_user = os.getenv("BIBI_WEB_USER")
    if web_user:  # started by bibi_web.py, which already checked the name and PIN
        path = profile_path(web_user)
        mem = load_memory(path) if path.exists() else None
        return (path, mem) if mem else None
    clear()
    print("==========================================")
    print("   BIBI - your companion who remembers")
    print("==========================================\n")
    if not (USERS_DIR.exists() and any(USERS_DIR.glob("user_*.json"))):
        print("There are no profiles yet. Ask the admin to create one "
              "(python bibi.py admin).\n")

    if os.getenv("BIBI_SHOW_USERS") == "1" and USERS_DIR.exists():
        names = []
        for p in sorted(USERS_DIR.glob("user_*.json")):
            try:
                names.append(json.loads(p.read_text(encoding="utf-8"))["name"])
            except Exception:
                pass
        if names:
            print("Known users: " + ", ".join(names) + "\n")

    while True:
        name = input("Who is chatting? (type your name, or /quit): ").strip()
        if name == "/quit":
            return None
        if not slugify(name):
            continue
        path = profile_path(name)

        if path.exists():
            mem = load_memory(path)
            if mem is None:
                continue
            if mem.get("pin") and not check_pin(mem):
                continue
            if mem.get("pin_pending"):  # profile made (or PIN reset) by the admin
                print("Welcome! Choose your own PIN for this profile.")
                mem["pin"] = ask_new_pin(optional=True)
                mem["pin_pending"] = False
                save_memory(mem, path)
                print("PIN set. You will need it the next time you log in." if mem["pin"]
                      else "No PIN set. You can add one any time with /pin.")
            return path, mem

        print(f"I don't know '{name}'. Ask the admin to create a profile for you.")


# ---------- per-person setup (/setup) ----------
# (key, label used in the prompt, question shown to the person)
QUESTIONS = [
    ("nickname", "What to call them", "What should Bibi call you?"),
    ("language", "Language to use",
     "Which language should Bibi talk in? (for example Dutch, English, or both)"),
    ("tone", "Tone of voice",
     "How should Bibi sound? (for example casual, formal, funny, calm, direct)"),
    ("length", "Answer length", "Should answers be short or detailed?"),
    ("humor", "Humor and emoji",
     "How much humor, jokes or emoji do you want? (none / a little / a lot)"),
    ("support", "When they feel down or stressed",
     "When you feel stressed or down, what helps most? (cheer me up, just listen, give advice...)"),
    ("questions", "Asking questions",
     "Should Bibi ask you follow-up questions, or mostly just answer?"),
    ("topics", "Topics they like to talk about",
     "Which topics do you most like to talk about?"),
    ("avoid", "Things to avoid", "Is there anything Bibi should avoid or never do?"),
    ("example", "Example of a greeting they would like",
     "Write an example of how you would like Bibi to greet you in the morning."),
    ("extra", "Anything else about how to talk to them",
     "Anything else Bibi should always remember about how to talk to you?"),
]


# The admin's version of the questions: Bibi's general style for everyone.
ADMIN_QUESTIONS = [
    ("language", "Language to use",
     "Which language should Bibi use by default? (Dutch, English, or the language the person writes in)"),
    ("tone", "Tone of voice",
     "What should Bibi's default tone be? (casual, formal, funny, calm, direct...)"),
    ("length", "Answer length", "Default answer length? (short or detailed)"),
    ("humor", "Humor and emoji",
     "How much humor, jokes or emoji by default? (none / a little / a lot)"),
    ("support", "When someone feels down or stressed",
     "When someone seems stressed or down, what should Bibi do by default? (cheer up, just listen, give advice...)"),
    ("questions", "Asking questions",
     "Should Bibi ask follow-up questions by default, or mostly just answer?"),
    ("avoid", "Things to avoid", "What should Bibi never do or avoid, for everyone?"),
    ("extra", "Anything else",
     "Anything else Bibi should always do or keep in mind in general?"),
]


def ask_yes_no(question, current):
    """Ask y/n. Enter keeps the current value."""
    ans = input(f"{question} [y/n] (now: {'on' if current else 'off'}, Enter keeps it) ")
    ans = ans.strip().lower()
    if ans in ("y", "yes", "j", "ja"):
        return True
    if ans in ("n", "no", "nee"):
        return False
    return current


def default_personality_name():
    gen = load_general()
    pers = load_personalities().get(gen.get("default_personality") or "")
    return pers["name"] if pers else "standard Bibi"


def run_setup(mem, path):
    """/setup: this person picks their own personality, whether Bibi adapts,
    and (optionally) answers the detailed questions."""
    options = load_personalities()
    print("\nChoose a personality for Bibi:\n")
    list_personalities(mem, options)
    print(f"  0. Use Bibi's default ({default_personality_name()})")
    while True:
        ans = input("\nNumber (Enter keeps the current choice): ").strip()
        if not ans:
            break
        if ans == "0":
            mem["personality"] = None
            break
        key = find_personality(ans, options)
        if key:
            mem["personality"] = key
            break
        print("Type one of the numbers above.")

    print()
    mem["adapt"] = ask_yes_no("Should Bibi adapt to how you talk (your language, "
                              "message length, humor, emoji)?", mem.get("adapt", False))
    print()
    if input("Fine-tune with a few detailed questions? [y/N] "
             ).strip().lower() in ("y", "yes", "j", "ja"):
        ask_style_questions(mem.setdefault("style", {}))
    save_memory(mem, path)
    print("Saved! Bibi will use this in every conversation with you.\n")


def ask_style_questions(style, questions=QUESTIONS):
    print("\nAnswer each question. Press Enter to skip (or keep the current answer).")
    print("Type /stop to finish early.\n")
    try:
        for i, (key, _label, question) in enumerate(questions, 1):
            print(f"{i}/{len(questions)}  {question}")
            if style.get(key):
                print(f"   (current: {style[key]})")
            answer = input("> ").strip()
            if answer == "/stop":
                break
            if answer:
                style[key] = answer[:500]
            print()
    except (KeyboardInterrupt, EOFError):
        print()


def show_style(mem):
    style = mem.get("style", {})
    shown = [(label, style[key]) for key, label, _q in QUESTIONS if style.get(key)]
    pers = load_personalities().get(mem.get("personality") or "")
    if not shown and not pers and not mem.get("adapt"):
        print("You haven't told Bibi how to talk to you yet. Use /setup, /personality or /adapt.")
        return
    if pers:
        print(f"  personality: {pers['name']}")
    if mem.get("adapt"):
        print("  adapting to how you talk: on")
        if mem.get("talk_style"):
            print(f"    what Bibi noticed: {mem['talk_style']}")
    for label, answer in shown:
        print(f"  {label}: {answer}")


# ---------- admin: Bibi's general behaviour (python bibi.py admin) ----------
def load_general():
    try:
        gen = json.loads(GENERAL_FILE.read_text(encoding="utf-8"))
        gen.setdefault("default_personality", None)
        gen.setdefault("style", {})
        return gen
    except Exception:
        return {"default_personality": None, "style": {}}


def save_general(gen):
    GENERAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = GENERAL_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(gen, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(GENERAL_FILE)


def general_style_lines(gen):
    return [f"- {label}: {gen['style'][key]}"
            for key, label, _q in ADMIN_QUESTIONS if gen["style"].get(key)]


def save_admin(admin):
    ADMIN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ADMIN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(admin, indent=2), encoding="utf-8")
    tmp.replace(ADMIN_FILE)


def admin_login():
    """Ask for the admin PIN (chosen the first time). True if allowed in."""
    if not ADMIN_FILE.exists():
        print("First time in admin mode. Set an admin PIN so only you can change")
        print("Bibi's general behaviour.")
        save_admin({"pin": ask_new_pin(optional=True)})
        return True
    try:
        admin = json.loads(ADMIN_FILE.read_text(encoding="utf-8"))
    except Exception:
        print(f"(admin file is unreadable, fix or delete it: {ADMIN_FILE})")
        return False
    return check_pin(admin) if admin.get("pin") else True


def admin_pin():
    record = ask_new_pin(optional=False)
    save_admin({"pin": record})
    print("Admin PIN set." if record else "Admin PIN removed.")


def admin_edit_personality(key, options):
    """Add a personality (key None) or edit an existing one."""
    old = options.get(key, {}) if key else {}
    new = {}
    fields = (("name", "Name (for example: Pirate)"),
              ("description", "Short description (shown in the menu)"),
              ("prompt", "Instruction for Bibi: how she should behave"))
    for field, label in fields:
        while True:
            if old.get(field):
                print(f"  current: {old[field]}")
            value = input(f"{label}: ").strip()
            if value or old.get(field):
                break
            print("This one is required.")
        new[field] = (value or old[field])[:500]
    if key is None:
        key = slugify(new["name"])
        if not key:
            print("That name can't be used.")
            return
        if key in options and input(f"'{key}' already exists. Overwrite? [y/N] "
                                    ).strip().lower() != "y":
            return
    PERSONALITIES_DIR.mkdir(parents=True, exist_ok=True)
    (PERSONALITIES_DIR / f"{key}.json").write_text(
        json.dumps(new, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved '{new['name']}'.")


def admin_personalities():
    while True:
        options = load_personalities()
        gen = load_general()
        print("\nPersonalities people can choose from:\n")
        list_personalities({"personality": gen.get("default_personality")},
                           options, mark_text="default")
        cmd = input("\n[a] add   [e N] edit   [d N] delete   Enter = back: ").strip().lower()
        if not cmd:
            return
        action, _, arg = cmd.partition(" ")
        key = find_personality(arg, options) if arg else None
        if action == "a":
            admin_edit_personality(None, options)
        elif action == "e" and key:
            admin_edit_personality(key, options)
        elif action == "d" and key:
            if len(options) <= 1:
                print("Keep at least one personality.")
            elif input(f"Delete '{options[key]['name']}'? People who chose it go back "
                       "to the default. [y/N] ").strip().lower() == "y":
                (PERSONALITIES_DIR / f"{key}.json").unlink()
                if gen.get("default_personality") == key:
                    gen["default_personality"] = None
                    save_general(gen)
                print("Deleted.")
        else:
            print("Use: a, e N or d N (N is the number from the list).")


def admin_general():
    """Default personality + general style, applied to everyone."""
    gen = load_general()
    before = json.dumps(gen, sort_keys=True)
    options = load_personalities()
    print("\nDefault personality (for everyone who hasn't chosen their own):\n")
    list_personalities({"personality": gen.get("default_personality")},
                       options, mark_text="default")
    print("  0. None, the standard Bibi")
    while True:
        ans = input("\nNumber (Enter keeps the current choice): ").strip()
        if not ans:
            break
        if ans == "0":
            gen["default_personality"] = None
            break
        key = find_personality(ans, options)
        if key:
            gen["default_personality"] = key
            break
        print("Type one of the numbers above.")
    ask_style_questions(gen["style"], ADMIN_QUESTIONS)
    save_general(gen)
    print("Saved. This applies to everyone who hasn't set their own preferences.")
    if json.dumps(gen, sort_keys=True) != before and qa.stats()[0]:
        if input("Stored general answers were written in the old style. Delete them "
                 "so they get rewritten in the new style? [Y/n] ").strip().lower() != "n":
            qa.clear()
            print("Stored answers deleted.")


def admin_answers():
    shown_max = 40
    while True:
        entries = qa.entries()
        print(f"\nStored general answers ({len(entries)}):\n")
        if not entries:
            print("  (none yet)")
            return
        for i, (_id, e) in enumerate(entries[:shown_max], 1):
            answer = e["answer"].replace("\n", " ")
            print(f"  {i}. {e['question']}\n     -> {answer[:80]}"
                  f"{'...' if len(answer) > 80 else ''}  (used {e.get('hits', 0)}x)")
        if len(entries) > shown_max:
            print(f"  ... and {len(entries) - shown_max} more")
        cmd = input("\n[e N] edit answer   [d N] delete   [x] delete all   Enter = back: "
                    ).strip().lower()
        if not cmd:
            return
        action, _, arg = cmd.partition(" ")
        if action == "x":
            if input("Delete ALL stored answers? [y/N] ").strip().lower() == "y":
                qa.clear()
        elif (action in ("e", "d") and arg.isdigit()
              and 1 <= int(arg) <= min(len(entries), shown_max)):
            entry_id, e = entries[int(arg) - 1]
            if action == "d":
                qa.delete(entry_id)
                print("Deleted.")
            else:
                print(f"Q: {e['question']}\nCurrent: {e['answer']}")
                new = input("New answer (Enter keeps it): ").strip()
                if new:
                    qa.update(entry_id, new)
                    print("Updated.")
        else:
            print("Use: e N, d N or x.")


def describe_work(work):
    if not isinstance(work, dict) or not work.get("folder"):
        return "none"
    if str(work["folder"]).lower() == "admin":
        return f"{'files and commands' if work.get('commands') else 'files only'} ANYWHERE on this device"
    return f"{'files and commands' if work.get('commands') else 'files only'} in {work['folder']}"


def work_label(d):
    work = d.get("work")
    if not isinstance(work, dict) or not work.get("folder"):
        return ""
    return ", work: " + ("files+commands" if work.get("commands") else "files")


def admin_work_rights(path, d):
    """Give or take away a person's right to use work mode."""
    print(f"\nWork rights for {d.get('name')}: {describe_work(d.get('work'))}\n")
    print("Work mode lets this person ask Bibi to read and change files in ONE folder.")
    print("  [f] files only: Bibi reads and changes files there; each change needs their OK.")
    print("  [c] files and commands: Bibi may also run shell commands (each needs their OK).")
    print("      A shell command is not limited to the folder, so only choose this for")
    print("      people you fully trust.")
    print("  [n] no work rights")
    choice = input("\nChoose f, c or n (Enter = keep as is): ").strip().lower()
    if choice == "n":
        d["work"] = None
        save_memory(d, path)
        print("Work rights removed.")
    elif choice in ("f", "c"):
        current = (d.get("work") or {}).get("folder", "")
        hint = f" (Enter = {current})" if current else ""
        print('  Type a folder path, or "admin" for NO folder limit (the whole device).')
        raw = input(f"Folder this person may work in{hint}: ").strip().strip('"') or current
        if not raw:
            print("A folder is needed.")
            return
        if raw.lower() == "admin":
            d["work"] = {"folder": "admin", "commands": choice == "c"}
            save_memory(d, path)
            print(f"Saved: {describe_work(d['work'])}. Bibi's stored data stays off limits.")
            return
        base = Path(raw).expanduser()
        if not base.is_dir():
            if input(f"'{base}' doesn't exist. Create it? [y/N] ").strip().lower() != "y":
                return
            base.mkdir(parents=True, exist_ok=True)
        base = base.resolve()
        # Whole drives and parent folders of Bibi's files are allowed. Only a
        # folder that IS or is INSIDE Bibi's stored data is refused. The data
        # stays protected inside a bigger folder by WorkAgent._protected().
        for data in (DATA_DIR.resolve(), GENERAL_DIR.resolve()):
            if base == data or data in base.parents:
                print("That folder is inside Bibi's stored data, so it can't be used.")
                return
        d["work"] = {"folder": str(base), "commands": choice == "c"}
        save_memory(d, path)
        print(f"Saved: {describe_work(d['work'])}.")


def list_users():
    users = []
    if USERS_DIR.exists():
        for p in sorted(USERS_DIR.glob("user_*.json")):
            try:
                users.append((p, json.loads(p.read_text(encoding="utf-8"))))
            except Exception:
                pass
    return users


def admin_users():
    """Create and manage people's profiles. Only names and basic info are
    shown here, never what Bibi remembers about someone."""
    while True:
        users = list_users()
        print(f"\nProfiles ({len(users)}):\n")
        if not users:
            print("  (none yet)")
        for i, (p, d) in enumerate(users, 1):
            pin = "PIN" if d.get("pin") else ("PIN pending" if d.get("pin_pending") else "no PIN")
            print(f"  {i}. {d.get('name', p.stem)}  ({d.get('sessions', 0)} chats, "
                  f"last seen {d.get('last_seen') or 'never'}, {pin}{work_label(d)})")
        extra = "   [i] import old memory" if LEGACY_FILE.exists() else ""
        cmd = input(f"\n[a] add   [w N] work rights   [r N] reset PIN   [d N] delete{extra}   Enter = back: "
                    ).strip().lower()
        if not cmd:
            return
        action, _, arg = cmd.partition(" ")
        chosen = (users[int(arg) - 1] if arg.isdigit() and 1 <= int(arg) <= len(users)
                  else None)
        if action == "a":
            name = input("Name of the new person: ").strip()
            if not slugify(name):
                print("A name is needed.")
            elif profile_path(name).exists():
                print("That profile already exists.")
            else:
                mem = new_memory(name)
                mem["pin_pending"] = True
                save_memory(mem, profile_path(name))
                print(f"Created '{mem['name']}'. They choose their own PIN the first "
                      "time they log in.")
        elif action == "i" and LEGACY_FILE.exists():
            import_legacy()
        elif action == "w" and chosen:
            admin_work_rights(*chosen)
        elif action == "r" and chosen:
            path, d = chosen
            if input(f"Reset the PIN of '{d.get('name')}'? They choose a new one at "
                     "their next login. [y/N] ").strip().lower() == "y":
                d["pin"], d["pin_pending"] = None, True
                save_memory(d, path)
                print("PIN reset.")
        elif action == "d" and chosen:
            path, d = chosen
            if input(f"Delete '{d.get('name')}' and everything Bibi remembers about "
                     "them? [y/N] ").strip().lower() == "y":
                d.setdefault("likes", {})
                retract_votes(d)  # take their anonymous votes back too
                path.unlink()
                print("Profile deleted.")
        else:
            print("Use: a, w N, r N, d N (N is the number from the list).")


def admin_skills():
    """Review the helpers Bibi wrote. Nothing runs until approved here."""
    while True:
        items = skills.all()
        names = list(items)
        print(f"\nHelper functions ({len(names)}). Bibi writes these to fetch live data "
              "such as the weather.\nNone of them can run until you approve it.\n")
        if not names:
            print("  (none yet)")
            return
        for i, name in enumerate(names, 1):
            meta = items[name]
            print(f"  {i}. {name}  [{meta.get('status')}] [{scope_label(meta)}]  {meta.get('description', '')}")
            print(f"     keywords: {', '.join(meta['keywords'])}")
        print("\nPublic = anyone can use it (weather, news...). Private = only its owner can use it,\n"
              "and it may read files in the owner's work folder.")
        cmd = input("\n[v N] view and test   [a N] approve   [s N] change public/private   "
                    "[r N] rewrite   [d N] delete   Enter = back: ").strip().lower()
        if not cmd:
            return
        action, _, arg = cmd.partition(" ")
        name = (names[int(arg) - 1] if arg.isdigit() and 1 <= int(arg) <= len(names)
                else None)
        if not name:
            print("Use: v N, a N, s N, r N or d N (N is the number from the list).")
            continue
        meta, code = items[name], skills.code(name)
        scope = meta.get("scope", "public")
        if action == "v":
            print(f"\n----- {name}.py -----\n{code}\n-----")
            print(f"Scope: {scope_label(meta)}" + (f"  (why: {meta['scope_reason']})" if meta.get("scope_reason") else ""))
            if scope == "public" and uses_files(code):
                print("WARNING: this PUBLIC helper touches files. Make it private (s N) or delete it.")
            problems = lint(code, scope)
            print("Safety check: " + ("passed" if not problems else "FAILED: " + "; ".join(problems)))
            if not problems:
                example = meta.get("example", "")
                test_q = input(f"Test question (Enter = '{example}'): ").strip() or example
                place = input("Place for the test (Enter = none): ").strip()
                access = {}
                if scope == "private":
                    folder = input("Folder the helper may read in this test (Enter = none): ").strip()
                    access = ({"files": "roots", "roots": [Path(folder).expanduser().resolve()]}
                              if folder else {"files": "none", "roots": []})
                    access["blocked"] = [DATA_DIR]
                if input("Run it now? It will contact the internet. [y/N] "
                         ).strip().lower() == "y":
                    ok, out = skills.run(name, test_q, place, **access)
                    print(("Result:\n" if ok else "It failed: ") + out)
        elif action == "a":
            problems = lint(code, scope)
            if problems:
                print("Can't approve, the safety check failed: " + "; ".join(problems))
            elif input(
                    (f"Approve as PRIVATE for {meta.get('owner')}? It runs on this computer, can read files "
                     "in their work folder and contact the internet, only for them. [y/N] "
                     if scope == "private" else
                     "Approve as PUBLIC? It runs on this computer and contacts the internet whenever "
                     "ANYONE asks a matching question. It can't read files. [y/N] ")
                    ).strip().lower() == "y":
                skills.set_status(name, "approved")
                print("Approved.")
        elif action == "s":
            if scope == "public":
                owner = input("Make it private for which person? (name of the profile): ").strip()
                known = {m["name"].lower(): m["name"] for _p, m in list_users()}
                if owner.lower() in known:
                    skills.set_scope(name, "private", known[owner.lower()])
                    print(f"Now private: only {known[owner.lower()]} can use it.")
                else:
                    print("No profile with that name.")
            else:
                problems = lint(code, "public")
                if problems:
                    print("Can't make it public, it needs private rules: " + "; ".join(problems))
                elif input("Make it PUBLIC? Everyone can then trigger it (after you approve it "
                           "again). [y/N] ").strip().lower() == "y":
                    skills.set_scope(name, "public")
                    print("Now public, and pending again: view and approve it.")
        elif action == "r":
            feedback = input("What should be better? (for example the error you saw): "
                             ).strip() or "make it more reliable"
            print("(Bibi is rewriting it...)")
            try:
                problem = rewrite_helper(name, meta, code, feedback)
            except Exception as e:
                print(f"(error: {e})")
                continue
            if problem:
                print("Bibi could not produce a safe rewrite: " + problem)
            else:
                print("Rewritten. It is pending again: view, test and approve it.")
        elif action == "d":
            if input(f"Delete '{name}'? [y/N] ").strip().lower() == "y":
                skills.delete(name)
                print("Deleted.")
        else:
            print("Use: v N, a N, s N, r N or d N.")


# ---------- admin chat: ask Bibi what she has learned ----------
# The admin may know everything Bibi has stored, so this chat gets ALL profiles
# (never the PINs), the stored general answers and the helper functions. It is
# read-only: this chat can't change anything. It is separate from normal chats,
# so people never see what the admin asks, and Bibi never tells a normal user
# about other people.
ADMIN_CHARS = int(os.getenv("BIBI_ADMIN_CHARS", "12000"))  # room for Bibi's notes in the prompt
ADMIN_ASK_SYSTEM = (
    "You are Bibi, talking with your ADMIN, the person who runs you. The admin "
    "has the right to know everything you have learned and everything you did "
    "for the people you talk with, so answer openly and by name. Use ONLY the "
    "notes below. They are short summaries, not full transcripts, so if the "
    "notes do not contain the answer, say so plainly. Never invent details, "
    "people, conversations or advice. When asked what you did or advised for "
    "someone, use the 'Bibi helped with' parts of their notes. Keep answers "
    "short and clear, in the language the admin writes in."
)


def short(text, n):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "..."


def admin_people_notes(per_user):
    """What Bibi knows about each person: the newest facts and conversations."""
    lines = ["PEOPLE BIBI TALKS WITH"]
    users = list_users()
    if not users:
        lines.append("(nobody yet)")
    for path, d in users:
        lines.append(f"\n{d.get('name', path.stem)}: {d.get('sessions', 0)} chats, "
                     f"last seen {d.get('last_seen') or 'never'}")
        if d.get("likes"):
            lines.append("  favorites: " + ", ".join(f"{k}: {v}" for k, v in d["likes"].items()))
        if d.get("place"):
            lines.append(f"  home town: {d['place']}")
        facts = [f for f in d.get("facts", []) if isinstance(f, dict)][-per_user:]
        if facts:
            lines.append("  Facts Bibi learned:")
            lines += [f"   - ({f.get('date', '')}) {short(f.get('text', ''), 160)}" for f in facts]
        sums = [x for x in d.get("summaries", []) if isinstance(x, dict)][-per_user:]
        if sums:
            lines.append("  Conversations, oldest first:")
            for x in sums:
                row = f"   - {x.get('date', '')}: {short(x.get('text', ''), 220)}"
                if x.get("advice"):
                    row += f" | Bibi helped with: {short(x['advice'], 220)}"
                lines.append(row)
    return "\n".join(lines)


def admin_general_notes(limit):
    """The stored general answers (shared by everybody) and Bibi's helpers."""
    lines = ["\nGENERAL ANSWERS BIBI STORED (questions many people may ask)"]
    entries = sorted(qa.entries(), key=lambda kv: (kv[1].get("hits", 0),
                                                   kv[1].get("date", "")), reverse=True)
    if not entries:
        lines.append("(none yet)")
    for _id, e in entries[:limit]:
        lines.append(f"- Q: {short(e['question'], 120)} -> {short(e['answer'], 200)} "
                     f"(used {e.get('hits', 0)}x, {e.get('date', '')})")
    if len(entries) > limit:
        lines.append(f"(+ {len(entries) - limit} more not shown)")
    helpers = skills.all()
    if helpers:
        lines.append("\nHELPER FUNCTIONS BIBI WROTE FOR LIVE DATA")
        lines += [f"- {n} [{m.get('status')}, {scope_label(m)}]: {short(m.get('description', ''), 120)}"
                  for n, m in helpers.items()]
    favs = bibi_favorites()
    if favs:
        lines.append("\nBIBI'S OWN FAVORITES (from anonymous votes): " +
                     ", ".join(f"{t}: {v}" for t, v in favs.items()))
    return "\n".join(lines)


def admin_notes():
    """Everything Bibi knows, shrunk step by step until it fits the budget."""
    for per_user, general in ((40, 40), (20, 25), (10, 15), (5, 8), (2, 4)):
        text = admin_people_notes(per_user) + "\n" + admin_general_notes(general)
        if len(text) <= ADMIN_CHARS:
            return text, per_user < 40
    return text[:ADMIN_CHARS], True


def admin_ask():
    """Chat with Bibi about what she learned and what she did for people."""
    notes, trimmed = admin_notes()
    system = (ADMIN_ASK_SYSTEM + f"\nCurrent date and time: {datetime.now():%A %d %B %Y, %H:%M}.\n\n"
              + notes)
    messages = [{"role": "system", "content": system}]
    print("\nAsk Bibi what she has learned and what she did for people. She sees all")
    print("profiles, conversation summaries and stored answers (never the PINs).")
    print("Examples: 'What did you learn about Maria?'  'How did you help Tim?'")
    if trimmed:
        print("(Only the newest notes fit, older ones are left out. See BIBI_ADMIN_CHARS.)")
    print("Commands: /who = list people, /clear = new conversation, Enter or /exit = back.")
    while True:
        try:
            text = input("\nAdmin: ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return
        if text in ("", "/exit", "/back"):
            return
        if text == "/who":
            for _p, d in list_users():
                print(f"  - {d.get('name')}: {len(d.get('facts', []))} facts, "
                      f"{len(d.get('summaries', []))} conversations noted, "
                      f"{d.get('sessions', 0)} chats")
            continue
        if text == "/clear":
            messages = messages[:1]
            print("(conversation cleared)")
            continue
        messages.append({"role": "user", "content": text})
        print("\nBibi: ", end="", flush=True)
        try:
            # keep the notes, plus only the latest turns so the prompt stays small
            reply = stream_reply([messages[0]] + messages[1:][-12:])
        except Exception as e:
            print(f"\n(error: {e})")
            messages.pop()
            continue
        messages.append({"role": "assistant", "content": reply})


# ---------- admin: work mode and self-improvement ----------
ADMIN_WORK_SYSTEM = (
    "You are Bibi, working for your ADMIN, the person who runs you, as a coding "
    "agent. Be direct and concrete. The admin approves every change before it "
    "happens."
)
IMPROVE_TASK = (
    "SELF-REVIEW. Your own program files are in {folder}: bibi.py (the main "
    "program, long: read it in parts with start_line and end_line), bibi_qa.py "
    "(stored general answers), bibi_skills.py (helper functions for live data) "
    "and bibi_work.py (work mode). Do NOT change anything yet. Read the code, "
    "then tell me honestly whether there is anything you would like to improve "
    "(bugs, fragile parts, confusing behaviour, missing features). Give a short "
    "numbered list of at most 5 proposals, each with the file, what you would "
    "change and why, or say that nothing needs improving. Then wait for me to "
    "say which ones to do. When I approve one, do only that one, with the "
    "smallest change, and if you can run commands, check it afterwards with "
    "`python -m py_compile FILE`. Never weaken the safety rules (PIN checks, the "
    "admin approval of helper functions, the safety check on helper code, the "
    "limits of work mode) and never remove the admin's approval steps."
)
HELPER_REVIEW_SYSTEM = (
    "You are Bibi, reviewing a small Python helper function you wrote earlier to "
    "fetch live data for yourself. Be honest and concrete. Look at reliability "
    "(error handling, timeouts, assumptions about the data), whether the keywords "
    "match how people really ask (English and Dutch), and whether the returned "
    "text is clear. Reply in exactly one of two ways:\n"
    "OK: one short reason why it is fine as it is.\n"
    "IMPROVE: one to three sentences saying what you want to change and why."
)
_admin_agent = None  # kept between visits so the work conversation continues


def admin_work(improve_first=False):
    """Work mode for the admin: the coding agent, in any folder (also the one
    with Bibi's own program files, so she can improve herself)."""
    global _admin_agent
    if _admin_agent is None:
        _admin_agent = WorkAgent(client, WORK_MODEL, EXTRA, trees=[DATA_DIR, GENERAL_DIR], admin=True,
                                 allow=[TASK_SCRIPTS_DIR], approvals=approvals_for("admin"))
    agent = _admin_agent
    program = Path(__file__).resolve().parent
    print("\nWork mode (admin): Bibi reads and changes files in ONE folder you pick.")
    print("Each change is shown and only happens after you type y; the old version")
    print("of a changed file is saved in a _backups folder first. Bibi's stored data")
    print("(profiles, PINs, answers) stays off limits here.")
    if improve_first:
        folder = str(program)
        print(f"\nFolder: {folder} (Bibi's own program files)")
    else:
        default = str(agent.base or program)
        folder = input(f"\nFolder to work in (Enter = {default}): ").strip().strip('"') or default
    commands = ask_yes_no("Let Bibi run shell commands too? Each one needs your OK, but "
                          "a command is NOT limited to the folder.", agent.commands)
    problem = agent.sync(folder, commands)
    if problem:
        print(problem)
        return
    print(f"\nWork mode in {agent.root}. Bibi can "
          f"{'read and change files and run commands' if agent.commands else 'read and change files'}.")
    print("Commands: /cd FOLDER, /folder, /improve (Bibi reviews her own program), "
          "/help, /back")

    def improve():
        if agent.base != program and agent.base not in program.parents:
            print(f"Bibi can only review herself if the work folder is {program} "
                  "(or a folder above it). Leave this work mode and start it there.")
            return
        if agent.root != program:
            print(agent.change_folder(str(program)))
        agent.turn(IMPROVE_TASK.format(folder=program), system_for(agent))

    def system_for(a):
        return (ADMIN_WORK_SYSTEM + f" Current date and time: {datetime.now():%A %d %B %Y, %H:%M}.\n\n"
                + work_rules(a.root, a.commands, a.unrestricted, TASK_SCRIPTS_DIR))

    try:
        if improve_first:
            improve()
        while True:
            task = input(f"\nwork:{agent.root.name or agent.root}> ").strip()
            if not task:
                continue
            cmd = task.split(None, 1)[0].lower()
            if cmd == "/back":
                print("Back to the admin menu.")
                return
            if cmd == "/cd":
                print(agent.change_folder(task[3:]))
            elif cmd in ("/folder", "/pwd"):
                print(agent.root)
            elif cmd == "/improve":
                improve()
            elif cmd == "/help":
                print("  /cd FOLDER   switch folder inside the work folder (/cd .. up, /cd - back)\n"
                      "  /folder      show the current folder\n"
                      "  /improve     Bibi reads her own program and says what she would improve\n"
                      "  /back        return to the admin menu")
            else:
                agent.turn(task, system_for(agent))
    except (KeyboardInterrupt, EOFError):
        print("\nBack to the admin menu.")


def review_helpers():
    """Bibi reviews each helper function she wrote and says if she wants to
    improve it. A rewrite goes through the normal safety check and is pending
    until the admin approves it again (menu 5)."""
    items = skills.all()
    if not items:
        print("\nBibi hasn't written any helper functions yet.")
        return
    for name, meta in items.items():
        code = skills.code(name)
        print(f"\n--- {name} [{meta.get('status')}, {scope_label(meta)}]: {meta.get('description', '')}")
        try:
            resp = client.chat.completions.create(
                model=MODEL, temperature=0, **EXTRA,
                messages=[{"role": "system", "content": HELPER_REVIEW_SYSTEM},
                          {"role": "user", "content":
                           f"Description: {meta.get('description', '')}\n"
                           f"Keywords: {', '.join(meta['keywords'])}\n"
                           f"Example question: {meta.get('example', '')}\n\n"
                           f"```python\n{code}\n```"}])
            verdict = re.sub(r"<think>.*?</think>", "", resp.choices[0].message.content or "",
                             flags=re.S).strip()
        except Exception as e:
            print(f"(error: {e})")
            return
        print(f"Bibi: {verdict}")
        if not verdict.upper().startswith("IMPROVE"):
            continue
        wish = verdict.partition(":")[2].strip() or verdict
        ans = input("Let her rewrite it? [y = yes, n = no, or type what she should do "
                    "instead]: ").strip()
        if ans.lower() in ("", "n", "no", "nee"):
            continue
        feedback = wish if ans.lower() in ("y", "yes", "j", "ja") else ans
        print("(Bibi is rewriting it...)")
        try:
            problem = rewrite_helper(name, meta, code, feedback)
        except Exception as e:
            print(f"(error: {e})")
            continue
        if problem:
            print("Bibi could not produce a safe rewrite: " + problem)
        else:
            print("Rewritten. It is pending again: review, test and approve it in menu 5.")


def admin_improve():
    """Ask Bibi whether she wants to improve any of her functions."""
    while True:
        print("\nAsk Bibi if she wants to improve any of her functions:")
        print("  h  her helper functions for live data (weather, news...)")
        print("  p  her own program (bibi.py and the other files): she reads it and")
        print("     proposes changes, you approve each one")
        cmd = input("Choose h or p (Enter = back): ").strip().lower()
        if not cmd:
            return
        if cmd == "h":
            review_helpers()
        elif cmd == "p":
            admin_work(improve_first=True)
        else:
            print("Use h or p.")


# ---------- agent tasks (made in "ai bibi admin", run with "ai bibi tasks") ----------
TASKS_FILE = DATA_DIR / "tasks.json"


def load_tasks():
    """The saved task list, or None if the file is unreadable (never overwrite it then)."""
    try:
        data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception:
        print(f"(tasks file is unreadable, fix or delete it: {TASKS_FILE})")
        return None
    return data if isinstance(data, list) else []


def save_tasks(tasks):
    TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = TASKS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(tasks, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(TASKS_FILE)


def task_line(i, t):
    where = "anywhere" if str(t.get("folder", "")).lower() == "admin" else t.get("folder", "?")
    cmds = " +commands" if t.get("commands") else ""
    auto = "  AUTOMATED" if t.get("script") else ""
    return f"  {i}. [{t.get('status', 'pending')}] {t.get('title', '(no title)')}  ({where}{cmds}){auto}"


def show_tasks(tasks):
    if not tasks:
        print("  (no tasks yet)")
    for i, t in enumerate(tasks, 1):
        print(task_line(i, t))


def ask_task_details(old=None):
    """Ask for a task's title, instructions, folder and command permission."""
    old = old or {}
    program = str(Path(__file__).resolve().parent)
    title = input(f"Short title{' (Enter keeps: ' + old['title'] + ')' if old else ''}: ").strip() \
        or old.get("title", "")
    if not title:
        print("A title is needed.")
        return None
    print("What should Bibi do? Describe the task; finish with an empty line"
          + (" (empty = keep the old text)." if old else "."))
    lines = []
    while True:
        line = input("  > ")
        if not line.strip():
            break
        lines.append(line)
    prompt = "\n".join(lines).strip() or old.get("prompt", "")
    if not prompt:
        print("The task needs a description.")
        return None
    default = old.get("folder") or program
    folder = input('Folder to work in, or "admin" for no folder limit '
                   f"(Enter = {default}): ").strip().strip('"') or default
    if folder.lower() == "admin":
        folder = "admin"
    elif not Path(folder).is_dir():
        print(f"{folder} is not an existing folder.")
        return None
    commands = ask_yes_no("Let Bibi run shell commands for this task? Each one needs your OK, "
                          "but a command is NOT limited to the folder.", bool(old.get("commands")))
    return {"title": title, "prompt": prompt, "folder": folder, "commands": commands}


def admin_tasks():
    """Menu 10 of the admin: make the task list that 'ai bibi tasks' runs."""
    while True:
        tasks = load_tasks()
        if tasks is None:
            return
        print("\nAgent tasks (run them later with: ai bibi tasks)")
        show_tasks(tasks)
        print("\n  a  add a task    e N  edit    d N  delete    r N  set back to pending")
        print("  c  clear all finished (done) tasks    s N  forget the saved script (Bibi makes a new one)")
        cmd = input("Choose (Enter = back): ").strip().lower()
        if not cmd:
            return
        word, _, num = cmd.partition(" ")
        idx = int(num) - 1 if num.strip().isdigit() else None
        if idx is not None and not 0 <= idx < len(tasks):
            print("No task with that number.")
            continue
        if word == "a":
            new = ask_task_details()
            if new:
                new.update(status="pending", created=f"{datetime.now():%Y-%m-%d %H:%M}",
                           last_run=None)
                tasks.append(new)
                save_tasks(tasks)
                print("Task added.")
        elif word in ("e", "d", "r", "s") and idx is None:
            print(f"Give a number, for example: {word} 1")
        elif word == "e":
            new = ask_task_details(tasks[idx])
            if new:
                if (new["prompt"], new["folder"]) != (tasks[idx]["prompt"], tasks[idx]["folder"]):
                    if tasks[idx].pop("script", None):
                        print("The job changed, so its saved script was dropped; Bibi makes a new one next run.")
                tasks[idx].update(new)
                save_tasks(tasks)
                print("Task changed.")
        elif word == "d":
            if input(f"Delete '{tasks[idx]['title']}'? [y/N] ").strip().lower() in ("y", "yes", "j", "ja"):
                del tasks[idx]
                save_tasks(tasks)
                print("Deleted.")
        elif word == "r":
            tasks[idx]["status"] = "pending"
            save_tasks(tasks)
            print("Set back to pending.")
        elif word == "s":
            print("Script forgotten." if tasks[idx].pop("script", None) else "This task has no saved script.")
            save_tasks(tasks)
        elif word == "c":
            kept = [t for t in tasks if t.get("status") != "done"]
            print(f"Removed {len(tasks) - len(kept)} finished task(s).")
            save_tasks(kept)
        else:
            print("Use a, e N, d N, r N, s N or c.")


AUTOMATE_TASK = (
    "AUTOMATE THIS. You just did the task above by running these commands:\n"
    "{commands}\n\nTurn it into ONE non-interactive script that does the whole job, so that "
    "next time nothing has to be thought through. Write it with write_file to EXACTLY this "
    "path: {script}\nUse Python (standard library only) unless the job clearly needs "
    "something else. The script must print what it does, never ask questions, and exit "
    "with a non-zero code and a clear message when something fails. Test it with ONE "
    "run_command (use a dry-run option if the job changes something important). Then say "
    "in one sentence whether it works.")
FIX_SCRIPT_TASK = (
    "The saved script for this task failed. Task: {task}\nScript: {script}\n"
    "Output of the failed run:\n{output}\n\nRead the script, fix it with replace_in_file, "
    "and test it with ONE run_command. Say in one sentence whether it works now.")


def task_script_path(agent, t):
    slug = re.sub(r"[^a-z0-9]+", "_", str(t.get("title", "task")).lower()).strip("_")[:30] or "task"
    return TASK_SCRIPTS_DIR / f"task_{slug}_{t['id']}.py"


def move_task_script(t):
    """A task script saved the old way (inside a project's 'scripts' folder) moves to the
    private folder. Returns True if the task changed."""
    old = t.get("script")
    if not old:
        return False
    src = Path(old)
    try:
        if not src.is_file() or TASK_SCRIPTS_DIR.resolve() in src.resolve().parents:
            return False
        TASK_SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        dest = TASK_SCRIPTS_DIR / src.name
        if dest.exists():
            dest = dest.with_name(f"{src.stem}_{uuid.uuid4().hex[:4]}{src.suffix}")
        shutil.move(str(src), str(dest))
    except OSError as e:
        print(f"(could not move the script of '{t.get('title')}' to the private folder: {e})")
        return False
    t["script"] = str(dest)
    print(f"(moved the script of '{t.get('title')}' to the private folder {dest})")
    return True


def run_one_task(tasks, t):
    """Run one saved task. The first time Bibi does it with the coding agent and
    then turns it into a script. After that the script just runs, no model
    needed (and only if it fails does Bibi look at the error). Every change
    and every command still needs the admin's OK."""
    agent = WorkAgent(client, WORK_MODEL, EXTRA, trees=[DATA_DIR, GENERAL_DIR], admin=True,
                      allow=[TASK_SCRIPTS_DIR], approvals=approvals_for("admin"))
    problem = agent.sync(t.get("folder", ""), t.get("commands"))
    if problem:
        print(f"Can't start this task: {problem}")
        return
    t.setdefault("id", uuid.uuid4().hex[:6])
    if move_task_script(t):
        save_tasks(tasks)

    def system():
        return (ADMIN_WORK_SYSTEM + f" Current date and time: {datetime.now():%A %d %B %Y, %H:%M}.\n\n"
                + work_rules(agent.root, agent.commands, agent.unrestricted, TASK_SCRIPTS_DIR))
    print(f"\n=== Task: {t['title']} ===")
    print(f"Folder: {agent.root}   Commands: {'allowed (each needs your OK)' if agent.commands else 'off'}")
    print("Each change is shown first and only happens after you type y.\n")
    t["last_run"] = f"{datetime.now():%Y-%m-%d %H:%M}"
    save_tasks(tasks)
    script = t.get("script")
    try:
        if script and agent.commands and Path(script).is_file():
            # Automated: just run the saved script, Bibi doesn't have to think.
            print("This task is automated: running its saved script.")
            result = agent.run_command(f'"{sys.executable}" "{script}"')
            print(result)
            if result.startswith("The person rejected"):
                print("(Task not run.)")
                return
            if result.startswith(("[exit code", "Error:")):
                print("\nThe script failed, so Bibi will look at the error and repair it.")
                agent.turn(FIX_SCRIPT_TASK.format(task=t["prompt"], script=script,
                                                  output=result), system())
        else:
            agent.turn(t["prompt"], system())
            while True:
                more = input("\nFollow-up for Bibi (Enter = this task is finished): ").strip()
                if not more:
                    break
                agent.turn(more, system())
            used = list(agent.command_log)
            if used and agent.commands:
                target = task_script_path(agent, t)
                print(f"\nBibi ran {len(used)} command(s) for this task. Now she turns them "
                      "into a script, so next time it runs by itself.")
                agent.turn(AUTOMATE_TASK.format(commands="\n".join(used), script=target), system())
                if target.is_file():
                    t["script"] = str(target)
                    print(f"Saved. Next time this task runs the script: {target}")
                else:
                    print("Bibi did not make the script this time. She tries again next run.")
            elif not agent.commands:
                print("\n(Commands are off for this task, so there is nothing to turn into a script.)")
            else:
                print("\n(No commands were needed, so there is no script to make.)")
    except (KeyboardInterrupt, EOFError):
        print("\n(Task stopped, left as it was.)")
        return
    mark = input("Mark this task as [d]one, [f]ailed, or Enter to leave it pending: ").strip().lower()
    if mark in ("d", "done"):
        t["status"] = "done"
    elif mark in ("f", "failed"):
        t["status"] = "failed"
    save_tasks(tasks)


def run_tasks():
    """'ai bibi tasks': run the tasks made in 'ai bibi admin' (menu 10)."""
    clear()
    print("==========================================")
    print("   BIBI TASKS - run the tasks you queued")
    print("==========================================\n")
    if not admin_login():
        print("No access.")
        return
    while True:
        tasks = load_tasks()
        if tasks is None:
            return
        if any([move_task_script(t) for t in tasks]):  # old scripts go to the private folder
            save_tasks(tasks)
        print("\nYour tasks:")
        show_tasks(tasks)
        pending = [t for t in tasks if t.get("status", "pending") == "pending"]
        print(f"\n  {len(pending)} pending.  Type a number to run that task, "
              "'a' to run all pending ones, Enter to quit.")
        cmd = input("Choose: ").strip().lower()
        if not cmd:
            return
        if cmd == "a":
            todo = pending
        elif cmd.isdigit() and 1 <= int(cmd) <= len(tasks):
            todo = [tasks[int(cmd) - 1]]
        else:
            print("Type a task number, 'a', or press Enter.")
            continue
        for t in todo:
            run_one_task(tasks, t)


def run_admin():
    clear()
    print("==========================================")
    print("   BIBI ADMIN - Bibi's general behaviour")
    print("==========================================\n")
    if not admin_login():
        print("No access.")
        return False
    load_personalities(seed=True)  # make sure the built-in personalities exist as files
    while True:
        print("\n  1. Personalities: add, edit or remove the profiles people can choose")
        print("  2. Default personality and general style (for everyone)")
        print("  3. Stored general answers: review, edit or delete")
        print("  4. Profiles: create people, reset PINs, delete")
        print("  5. Helper functions Bibi wrote for live data (weather, news...)")
        print("  6. Admin PIN")
        print("  7. Ask Bibi: what she learned and what she did for people (chat)")
        print("  8. Work mode: Bibi reads and changes files in a folder you pick")
        print("  9. Ask Bibi if she wants to improve any of her functions")
        print(" 10. Agent tasks: queue tasks that you run later with 'ai bibi tasks'")
        print("  0. Done")
        choice = input("\nChoose: ").strip()
        if choice in ("", "0"):
            return True
        elif choice == "1":
            admin_personalities()
        elif choice == "2":
            admin_general()
        elif choice == "3":
            admin_answers()
        elif choice == "4":
            admin_users()
        elif choice == "5":
            admin_skills()
        elif choice == "6":
            admin_pin()
        elif choice == "7":
            admin_ask()
        elif choice == "8":
            admin_work()
        elif choice == "9":
            admin_improve()
        elif choice == "10":
            admin_tasks()


# ---------- prompt ----------
def build_system(mem):
    now = datetime.now()
    parts = [PERSONA,
             f"The person you are talking to is called {mem['name']}.",
             f"Current date and time: {now:%A %d %B %Y, %H:%M}."]
    if mem["sessions"] == 0:
        parts.append("This is your very first conversation with this person. "
                     "Greet them by name and introduce yourself briefly.")
    else:
        parts.append(f"You have talked {mem['sessions']} time(s) before. "
                     f"Last conversation: {mem['last_seen']}.")
    gen = load_general()
    pers = load_personalities().get(mem.get("personality") or
                                    gen.get("default_personality") or "")
    if pers:
        parts.append(f"Your personality for this person is '{pers['name']}'. "
                     f"{pers['prompt']} This is your character and attitude; the "
                     "preferences listed below, if any, override it.")
    gen_lines = general_style_lines(gen)
    if gen_lines:
        parts.append("Your general style, set by the person who runs you. It "
                     "applies to everyone unless the person you are talking to "
                     "says otherwise below:\n" + "\n".join(gen_lines))
    style = mem.get("style", {})
    style_lines = [f"- {label}: {style[key]}"
                   for key, label, _q in QUESTIONS if style.get(key)]
    if style_lines:
        parts.append("How this person wants you to talk to them. These "
                     "preferences override your default style, so follow "
                     "them in every reply:\n" + "\n".join(style_lines))
    if mem.get("adapt"):
        text = ("Adapt to how this person talks: mirror their language, their "
                "usual message length, level of formality, humor, slang and "
                "emoji use, based on their messages. Do not copy typos and "
                "never imitate them mockingly; keep your own character. "
                "Explicit preferences listed above always win.")
        if mem.get("talk_style"):
            text += f" What you have noticed about how they write: {mem['talk_style']}"
        parts.append(text)
    if mem["facts"]:
        facts = mem["facts"][-MAX_FACTS_IN_PROMPT:]
        parts.append("What you know about this person:\n" +
                     "\n".join(f"- {f['text']}" for f in facts))
    if mem["summaries"]:
        recent = mem["summaries"][-MAX_SUMMARIES:]
        parts.append("Recent conversations:\n" +
                     "\n".join(f"- {s['date']}: {s['text']}" for s in recent))
    favs = bibi_favorites()
    if favs:
        parts.append(
            "Your own favorites, which grew out of what many people tell you "
            "(you may call them yours): " +
            ", ".join(f"favorite {t}: {v}" for t, v in favs.items()) +
            ". You may say that lots of people you talk to like these too, "
            "but never say who.")
    return "\n\n".join(parts)


# ---------- learning ----------
def parse_json(text):
    text = text.strip().replace("```json", "").replace("```", "")
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        return None
    try:
        return json.loads(text[start:end + 1])
    except Exception:
        return None


def learn(mem, path, new_messages):
    """Extract new facts + a summary from the messages since the last save."""
    if not any(m["role"] == "user" for m in new_messages):
        return
    convo = "\n".join(
        f"{'Person' if m['role'] == 'user' else 'Bibi'}: {m['content']}"
        for m in new_messages)
    known = "\n".join(f"- {f['text']}" for f in mem["facts"]) or "(nothing yet)"
    adapt = mem.get("adapt")
    talk_task = talk_json = ""
    if adapt:
        talk_task = (
            'Also describe in one short sentence how the PERSON writes (language, '
            'message length, formality, humor, slang, emoji), under "talk_style". '
            f'Current description: {mem.get("talk_style") or "(none)"}. Refine it '
            "with what this conversation shows. ")
        talk_json = ', "talk_style": "..."'
    prompt = (
        "Below is a conversation between a person and Bibi.\n\n"
        f"Already known facts:\n{known}\n\n"
        f"Conversation:\n{convo}\n\n"
        "Task: list NEW facts the PERSON clearly stated about themselves "
        "(job, family, hobbies, preferences, plans, habits, routines). "
        "Only include things they actually said. Do not guess or invent. "
        "Skip anything already known. Write each fact as a short sentence, "
        "e.g. \"Likes cycling\". If the person clearly stated a personal "
        f"favorite for any of these topics: {', '.join(TOPICS)}, put it under "
        '"likes" as one lowercase word, e.g. {"color": "blue"}. '
        "Also write a one-sentence summary of the conversation. "
        'Also write, under "advice", one sentence on what Bibi advised, answered '
        "or solved for the person (an empty string if Bibi did not help with "
        "anything concrete). " + talk_task + "\n\n"
        'Reply with ONLY JSON like: {"new_facts": ["..."], "likes": {}, '
        '"summary": "...", "advice": "..."' + talk_json + '}'
    )
    print("\n(Bibi is thinking about what to remember...)")
    try:
        resp = client.chat.completions.create(
            model=MODEL, messages=[{"role": "user", "content": prompt}],
            temperature=0, **EXTRA)
        data = parse_json(resp.choices[0].message.content or "")
    except Exception as e:
        print(f"(could not learn this time: {e})")
        return
    if not data:
        print("(could not read the memory notes, nothing saved)")
        return

    added = [f for f in data.get("new_facts", [])
             if isinstance(f, str) and add_fact(mem, f)]
    counted = []
    likes = data.get("likes")
    if mem.get("share", True) and isinstance(likes, dict):
        for topic, value in likes.items():
            topic = str(topic).strip().lower()
            value = str(value).strip().lower()[:30]
            if topic in TOPICS and value and value not in ("none", "unknown", "n/a"):
                if vote(mem, topic, value):
                    counted.append(f"{topic} = {value}")

    summary = data.get("summary")
    if isinstance(summary, str) and summary.strip():
        entry = {"date": datetime.now().strftime("%Y-%m-%d"), "text": summary.strip()}
        advice = data.get("advice")
        if isinstance(advice, str) and advice.strip():
            entry["advice"] = advice.strip()[:400]  # what Bibi suggested or solved
        mem["summaries"].append(entry)
        mem["summaries"] = mem["summaries"][-30:]
    talk = data.get("talk_style")
    if adapt and isinstance(talk, str) and talk.strip():
        mem["talk_style"] = talk.strip()[:300]
    save_memory(mem, path)
    if added:
        print("Bibi learned:")
        for f in added:
            print(f"  + {f}")
    else:
        print("(nothing new to remember)")
    if counted:
        print("Counted anonymously towards Bibi's own favorites: " +
              ", ".join(counted) + "  (turn off with /share off)")


# ---------- general question memory ----------
def personalized(mem):
    """True if this person has their own personality, adapts, or has own style
    answers. Instant answers are written in the general style, so they would
    ignore all of that."""
    return bool(mem.get("personality") or mem.get("adapt")
                or any((mem.get("style") or {}).values()))


def queue_question(pending, question):
    """Remember a general question so its answer can be filed later."""
    key = " ".join(tokens(question))
    if key not in {" ".join(tokens(q)) for q in pending}:
        pending.append(question)


def file_answers(pending):
    """Answer queued questions in Bibi's general style (the admin's default
    personality and style, but no personal memory, so it is safe to share)
    and file them in the general answers folder (GENERAL_DIR)."""
    if not pending:
        return
    print("(Bibi is filing answers to general questions...)")
    gen = load_general()
    pers = load_personalities().get(gen.get("default_personality") or "")
    system = QA_SYSTEM
    if pers:
        system += f" Write in this personality: {pers['prompt']}"
    lines = general_style_lines(gen)
    if lines:
        system += (" General style (but always answer in the language of the "
                   "question):\n" + "\n".join(lines))
    for q in pending[:MAX_PENDING]:
        try:
            resp = client.chat.completions.create(
                model=MODEL, temperature=0, **EXTRA,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": q}])
            answer = resp.choices[0].message.content or ""
        except Exception:
            continue
        answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.S).strip()
        if answer and answer.upper().strip(". ") != "SKIP":
            qa.store(q, answer)
    pending.clear()


# ---------- live data: helper functions Bibi writes for herself ----------
NO_GUESS = " Do not make up live information."


def needs_live_data(text):
    """True if answering needs live, changing information (weather, news...).
    A cheap word check first, so the model is only asked when it could matter."""
    toks = tokens(text)
    if len(toks) < 2 or not set(toks) & LIVE_WORDS:
        return False
    try:
        resp = client.chat.completions.create(
            model=MODEL, temperature=0, **EXTRA,
            messages=[{"role": "user", "content":
                       "Answer with only YES or NO. Does answering this message need "
                       "live, real-time information that changes (like the current "
                       "weather, news, prices or scores)?\n\nMessage: " + text}])
        answer = resp.choices[0].message.content or ""
    except Exception:
        return False
    answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.S)
    return answer.strip().upper().startswith("YES")


def skill_access(mem):
    """What a PRIVATE helper of this person may read: their own work folder (or
    anywhere with the 'admin' right), never Bibi's own data folder."""
    folder = str((mem.get("work") or {}).get("folder", "")).strip()
    blocked = [DATA_DIR]
    if not folder:
        return {"files": "none", "roots": [], "blocked": blocked}
    if folder.lower() == "admin":
        return {"files": "any", "roots": [], "blocked": blocked}
    return {"files": "roots", "roots": [Path(folder).expanduser().resolve()], "blocked": blocked}


def scope_label(meta):
    return f"private: {meta.get('owner')}" if meta.get("scope", "public") == "private" else "public"


def rewrite_helper(name, meta, code, feedback):
    """Let Bibi rewrite a helper. It keeps its scope and owner, goes through the
    safety check for that scope, and is pending again. Returns a problem text or None."""
    scope = meta.get("scope", "public")
    data = generate_skill(meta.get("example", ""), code, feedback, scope)
    problems = lint(data["code"], scope) if data else ["no usable code"]
    if problems:
        return "; ".join(problems)
    skills.save(data, meta.get("example", ""), name=name, scope=scope,
                owner=meta.get("owner", ""), reasons=[meta.get("scope_reason", "")])
    return None


def live_note(text, mem, pending_skills):
    """What the model is told for this message: fresh data from an approved
    helper, or an instruction not to guess (and a helper gets written later)."""
    toks = tokens(text)
    user = mem["name"]
    name = skills.find(toks, user=user)  # public helpers + this person's own private ones
    if name:
        print("\n(Bibi is looking that up...)")
        ok, out = skills.run(name, text, mem.get("place", ""), user=user, **skill_access(mem))
        if ok:
            return (f"[Live data from helper '{name}', fetched just now. Answer using "
                    f"it, in your own style: {out}]")
        return (f"[The live-data helper '{name}' failed ({out}). Say you could not "
                "look it up right now." + NO_GUESS + "]")
    if skills.find(toks, status="pending", user=user):
        return ("[No live data yet: a helper for this is waiting for the admin's "
                "approval. Say you can't look this up yet." + NO_GUESS + "]")
    topic = tuple(sorted(set(toks) & LIVE_WORDS))
    if (topic, user) not in [(t, o) for t, _q, o in pending_skills]:
        pending_skills.append((topic, text, user))
    return ("[No live data available. Say you can't look this up right now, but "
            "that you will ask for a helper so it can work next time." + NO_GUESS + "]")


def generate_skill(question, previous_code=None, feedback=None, scope=None):
    """Ask the model to write (or rewrite) a helper. Returns a dict or None.
    scope: when rewriting, the helper keeps its scope (public or private)."""
    user = f"Write a helper that can answer questions like this one: {question}"
    if scope:
        user += f"\n\nThis helper is {scope.upper()}: write it as a {scope} helper (SCOPE: {scope})."
    if previous_code:
        user += ("\n\nHere is the previous version:\n```python\n" + previous_code +
                 f"\n```\nFix this problem: {feedback}")
    resp = client.chat.completions.create(
        model=MODEL, temperature=0.2, **EXTRA,
        messages=[{"role": "system", "content": SKILL_SYSTEM},
                  {"role": "user", "content": user}])
    return parse_skill(resp.choices[0].message.content or "")


def write_skills(pending_skills):
    """Write the helpers asked for in this session. They are saved as pending:
    the admin must approve each one before Bibi can use it."""
    for topic, question, owner in pending_skills[:MAX_SKILLS_PER_SAVE]:
        print(f"(Bibi is writing a helper for: {question[:60]})")
        data, code, problems = None, None, []
        scope, reasons = "private", []
        for _attempt in range(2):  # one retry if the code breaks the safety rules
            try:
                data = generate_skill(question, code if problems else None,
                                      "; ".join(problems) if problems else None)
            except Exception:
                data = None
            if not data:
                break
            # Bibi proposes a scope; the program decides (anything personal = private).
            scope, reasons = classify(question, data["code"], data.get("scope", "private"))
            problems = lint(data["code"], scope)
            if not problems:
                break
            code = data["code"]
        if data and not problems:
            name = skills.save(data, question, scope=scope, owner=owner, reasons=reasons)
            who = "PRIVATE: only you can use it" if scope == "private" else "PUBLIC: everyone can use it"
            print(f"Helper '{name}' saved ({who}). The admin has to approve it "
                  "(python bibi.py admin) before Bibi can use it.")
        else:
            print("(Bibi could not write a safe helper this time.)")
    pending_skills.clear()


# ---------- commands ----------
def show_memory(mem):
    if not mem["facts"]:
        print("Bibi doesn't know anything about you yet.")
        return
    for i, f in enumerate(mem["facts"], 1):
        print(f"  {i}. {f['text']}  ({f['date']})")


def handle_command(text, mem, path):
    cmd, _, arg = text.partition(" ")
    arg = arg.strip()
    if cmd == "/memory":
        show_memory(mem)
    elif cmd == "/remember":
        if add_fact(mem, arg, source="manual"):
            save_memory(mem, path)
            print("Remembered.")
        else:
            print("Nothing to add (empty or already known).")
    elif cmd == "/forget":
        if arg == "all":
            if input("Delete ALL your memories? [y/N] ").strip().lower() == "y":
                mem["facts"], mem["summaries"], mem["talk_style"] = [], [], ""
                mem["place"] = ""
                retract_votes(mem)
                save_memory(mem, path)
                print("Memory wiped (your votes towards Bibi's favorites too).")
        elif arg.isdigit() and 1 <= int(arg) <= len(mem["facts"]):
            removed = mem["facts"].pop(int(arg) - 1)
            save_memory(mem, path)
            print(f"Forgot: {removed['text']}")
        else:
            print("Use /forget N (see /memory) or /forget all")
    elif cmd == "/commands":
        ap = approvals_for(mem["name"])
        word, _, num = arg.partition(" ")
        if word == "clear":
            ap.clear()
            print("Forgot all approved commands. Bibi will ask again.")
        elif word == "forget" and num.strip().isdigit():
            gone = ap.forget(int(num))
            print(f"Forgot: {gone[1]}" if gone else "No command with that number.")
        else:
            items = ap.items()
            if not items:
                print("No approved commands yet. A command you approve is remembered for that folder.")
            for i, (folder, command) in enumerate(items, 1):
                print(f"  {i}. {command}   (in {folder})")
            if items:
                print("Use /commands forget N or /commands clear.")
    elif cmd == "/pin":
        change_pin(mem, path)
    elif cmd == "/share":
        if arg == "off":
            retract_votes(mem)
            mem["share"] = False
            save_memory(mem, path)
            print("Your favorites no longer count towards Bibi's, and your "
                  "earlier votes were taken back.")
        elif arg == "on":
            mem["share"] = True
            save_memory(mem, path)
            print("Your favorites will count anonymously from your next chat.")
        else:
            print(f"Sharing is {'on' if mem.get('share', True) else 'off'}. "
                  "Use /share on or /share off.")
    elif cmd == "/style":
        show_style(mem)
    elif cmd == "/place":
        if arg.lower() == "none":
            mem["place"] = ""
            save_memory(mem, path)
            print("Place cleared.")
        elif arg:
            mem["place"] = arg[:60]
            save_memory(mem, path)
            print(f"Bibi will use {mem['place']} for local questions like the weather.")
        else:
            print(f"Your place: {mem.get('place') or '(not set)'}. Set it with /place Tilburg.")
    elif cmd == "/setup":
        run_setup(mem, path)
    elif cmd == "/personality":
        options = load_personalities()
        key = find_personality(arg, options) if arg else None
        if arg.lower() == "none":
            mem["personality"] = None
            save_memory(mem, path)
            print(f"Back to Bibi's default ({default_personality_name()}).")
        elif key:
            mem["personality"] = key
            save_memory(mem, path)
            print(f"Bibi is now: {options[key]['name']}.")
        else:
            if arg:
                print("Unknown personality.")
            list_personalities(mem, options)
            print(f"Default: {default_personality_name()}. Use /personality N to switch, "
                  "or /personality none for the default.")
    elif cmd == "/adapt":
        if arg in ("on", "off"):
            mem["adapt"] = arg == "on"
            save_memory(mem, path)
            print("Bibi will adapt to how you talk. She learns more each time you "
                  "/save or /exit." if mem["adapt"] else "Bibi no longer adapts to how you talk.")
        elif arg == "reset":
            mem["talk_style"] = ""
            save_memory(mem, path)
            print("Bibi forgot how she thought you talk.")
        else:
            print(f"Adapting is {'on' if mem.get('adapt') else 'off'}. Use /adapt on, "
                  "/adapt off or /adapt reset.")
            if mem.get("talk_style"):
                print(f"  What Bibi noticed: {mem['talk_style']}")
    elif cmd == "/quick":
        if arg in ("on", "off"):
            mem["quick"] = arg == "on"
            save_memory(mem, path)
            print("Instant answers are on (in Bibi's general style)." if mem["quick"]
                  else "Instant answers are off: every reply comes from Bibi herself.")
        else:
            print(f"Instant answers are {'on' if mem.get('quick', True) else 'off'}. "
                  "Use /quick on or /quick off.")
            if mem.get("quick", True) and personalized(mem):
                print("(They are skipped for you anyway: you chose your own "
                      "personality, adapt or style.)")
    elif cmd == "/qa":
        if arg == "clear":
            if input("Delete ALL stored general questions? [y/N] ").strip().lower() == "y":
                qa.clear()
                print("Stored questions deleted.")
        else:
            questions, files = qa.stats()
            print(f"Bibi has {questions} general question(s) stored in {files} keyword file(s) "
                  f"in {qa.folder}.  (/qa clear wipes them)")
    elif cmd == "/bibi":
        favs = bibi_favorites()
        if favs:
            for topic, value in favs.items():
                print(f"  favorite {topic}: {value}")
        else:
            print(f"Bibi has no favorites yet (needs {MIN_VOTES} people per topic).")
    else:
        print("Commands: /memory /remember TEXT /forget N /save /pin /share /bibi /qa /work /agenda /place /setup /personality /adapt /quick /style /commands /switch /exit\n(Web page: while Bibi answers you can type to add to it, /stop to stop her, /continue to let her carry on.)")


# ---------- chat session ----------
def read_work_rights(path, default=None):
    """The admin's current decision, read from the profile file itself, so a
    change by the admin takes effect even while the person is chatting."""
    try:
        work = json.loads(path.read_text(encoding="utf-8")).get("work")
    except Exception:
        return default
    return work if isinstance(work, dict) and work.get("folder") else None


def run_work_mode(agent, mem, path, agenda=None):
    """Work mode inside the chat: the coding agent, for people with work rights."""
    rights = mem["work"]
    problem = agent.sync(rights["folder"], rights.get("commands"))
    if problem:
        print(f"Work mode can't start: {problem} Ask the admin.")
        return
    what = ("read and change files and run commands" if agent.commands
            else "read and change files")
    print(f"\nWork mode in {agent.root}. Bibi can {what} here and asks you before every change.")
    print("Commands: /cd FOLDER, /folder, /agenda, /help, /back (return to the normal chat)")
    try:
        while True:
            task = input(f"\nwork:{agent.root.name or agent.root}> ").strip()
            # Check the rights AFTER the person typed: the admin may have changed
            # them while the prompt was waiting.
            rights = read_work_rights(path, mem.get("work"))
            mem["work"] = rights
            if not rights:
                print("\nYour work permission was removed by the admin.")
                return
            problem = agent.sync(rights["folder"], rights.get("commands"))
            if problem:
                print(f"\nWork mode stopped: {problem}")
                return
            if not task:
                continue
            cmd = task.split(None, 1)[0].lower()
            if cmd == "/back":
                print("Back to the normal chat.")
                return
            if cmd == "/agenda" and agenda:
                run_agenda(*agenda)  # (agenda agent, system prompt function)
                print("\n(Back in work mode.)")
                continue
            if cmd == "/cd":
                print(agent.change_folder(task[3:]))
                continue
            if cmd in ("/folder", "/pwd"):
                print(agent.root)
                continue
            if cmd == "/help":
                print("  /cd FOLDER   switch folder inside your work folder (/cd .. up, /cd - back)\n"
                      "  /folder      show the current folder\n"
                      "  /agenda      open your agenda, then come back here\n"
                      "  /back        return to the normal chat")
                continue
            agent.turn(task, build_system(mem) + "\n\n" + work_rules(agent.root, agent.commands, agent.unrestricted))
    except (KeyboardInterrupt, EOFError):
        print("\nBack to the normal chat.")


_CODE_STRONG = re.compile(
    r"```|#include|\bdef \w+\(|\bimport \w+|\bfunction\s*\w*\(|=>"
    r"|\b(python|javascript|typescript|powershell|html|css|sql|regex|traceback|stack ?trace"
    r"|c\+\+|c#|bash|batch file|bat file|\.bat)\b"
    r"|\.(py|js|ts|bat|ps1|sh|html|css|cpp|cs|java)\b", re.I)
_CODE_REQUEST = re.compile(
    r"\b(write|make|create|build|fix|debug|refactor|implement|generate|code|program|"
    r"schrijf|maak|bouw|repareer|programmeer)\b.{0,40}"
    r"\b(script|code|program|programma|function|functie|class|snippet|query|macro|module|"
    r"algorithm|algoritme|website|webpage|plugin)\b", re.I)


def pick_model(text, last_reply=""):
    """The coding model for programming questions, the normal model for everything else.
    A short follow-up right after a code answer ('make it faster') stays with the coding model."""
    if not CODE_MODEL or CODE_MODEL == MODEL:
        return MODEL
    if _CODE_STRONG.search(text) or _CODE_REQUEST.search(text):
        return CODE_MODEL
    if "```" in last_reply and len(text.split()) <= 15:
        return CODE_MODEL
    return MODEL


# ---- typing while Bibi is answering (web page only) ----
# The web page can send a line at any moment. One thread reads everything that is typed, so
# a line can arrive while Bibi is still thinking or answering. Then:
#   /stop (or /pause)  Bibi stops where she is; the half answer stays in the conversation.
#   any other text     Bibi stops where she is and takes the text as the next message, so
#                      it works as extra information or a follow-up on what she was saying.
#   /continue          later: Bibi carries on from where she stopped.
BUSY_ON, BUSY_OFF = "\x11", "\x12"   # control characters the web page uses to see "answering"
STOP_WORDS = ("/stop", "/pause")
INPUT_BOX = None
_answering = False
_interrupted = False


class InputBox:
    """Reads stdin in a thread. Each line is (text, typed_while_answering)."""

    def __init__(self, stream):
        self.lines = collections.deque()
        self.cv = threading.Condition()
        self.closed = False
        threading.Thread(target=self._read, args=(stream,), daemon=True).start()

    def _read(self, stream):
        try:
            while True:
                line = stream.readline()
                if not line:
                    break
                with self.cv:
                    self.lines.append((line.rstrip("\r\n"), _answering))
                    self.cv.notify_all()
        except (OSError, ValueError):
            pass
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def get(self):
        with self.cv:
            while not self.lines:
                if self.closed:
                    raise EOFError
                self.cv.wait()
            return self.lines.popleft()

    def take_nowait(self):
        with self.cv:
            return self.lines.popleft() if self.lines else None

    def push_front(self, item):
        with self.cv:
            self.lines.appendleft(item)
            self.cv.notify_all()


def _box_input(prompt=""):
    print(prompt, end="", flush=True)
    text, typed_while_answering = INPUT_BOX.get()
    if typed_while_answering:
        print(text)  # the web page does not echo what was typed while Bibi was answering
    return text


def install_web_input():
    global INPUT_BOX
    INPUT_BOX = InputBox(sys.stdin)
    builtins.input = _box_input


def _pieces(stream):
    """The text pieces of an answer. In web mode this also stops early when the person types."""
    global _interrupted
    if INPUT_BOX is None:
        for chunk in stream:
            if chunk.choices:
                yield chunk.choices[0].delta.content or ""
        return
    chunks = queue.Queue()

    def pump():
        try:
            for chunk in stream:
                chunks.put(chunk)
            chunks.put(None)
        except Exception as e:
            chunks.put(e)
    threading.Thread(target=pump, daemon=True).start()
    while True:
        item = INPUT_BOX.take_nowait()
        if item is not None:
            text = item[0].strip()
            if not text:
                continue  # an empty line is not an interruption
            if text.lower() not in STOP_WORDS:
                INPUT_BOX.push_front((item[0], True))  # becomes the next message
            _interrupted = True
            try:
                stream.close()
            except Exception:
                pass
            return
        try:
            chunk = chunks.get(timeout=0.15)
        except queue.Empty:
            continue
        if chunk is None:
            return
        if isinstance(chunk, Exception):
            raise chunk
        if chunk.choices:
            yield chunk.choices[0].delta.content or ""


def stream_reply(messages, model=None):
    global _answering, _interrupted
    model = model or MODEL
    ensure_loaded(model)  # coding model: load it with our context length + GPU offload (once)
    _interrupted = False
    reply = ""
    if INPUT_BOX is not None:
        _answering = True
        print(BUSY_ON, end="", flush=True)
    try:
        stream = client.chat.completions.create(
            model=model, messages=messages, stream=True, **EXTRA)
        for piece in _pieces(stream):
            reply += piece
            print(piece, end="", flush=True)
    except Exception as e:
        if model == MODEL or reply:  # nothing to fall back to, or the answer was already half printed
            raise
        print(f"\n(Could not use {model}: {e}. Answering with {MODEL} instead.)\nBibi: ",
              end="", flush=True)
        return stream_reply(messages, MODEL)
    finally:
        if INPUT_BOX is not None:
            _answering = False
            print(BUSY_OFF, end="", flush=True)
    print()
    return reply


def run_session(path, mem, start_agenda=False):
    """Chat as one person. Returns 'switch' or 'quit'."""
    clear()
    messages = [{"role": "system", "content": build_system(mem)}]
    learned_upto = 1  # messages before this index were already learned from
    pending = []      # general questions whose answers still have to be filed
    pending_skills = []  # live-data questions that still need a helper written
    agenda_declined = False  # said no to "open your agenda?": don't ask again this session
    work_agent = WorkAgent(client, WORK_MODEL, EXTRA, trees=[DATA_DIR, GENERAL_DIR],
                           flats=[Path(__file__).parent],
                           approvals=approvals_for(mem["name"]))  # for /work
    agenda_agent = AgendaAgent(client, AGENDA_MODEL, EXTRA, DATA_DIR / "agenda", mem["name"])  # for /agenda
    print(f"Hi {mem['name']}! ({len(mem['facts'])} things remembered. "
          "Type /memory to see them, /switch to change user, /exit to quit.)")

    if mem["sessions"] == 0:  # Bibi speaks first on the very first meeting
        print("\nBibi: ", end="", flush=True)
        try:
            messages.append({"role": "user",
                             "content": "(You are meeting me for the first time. Say hi.)"})
            reply = stream_reply(messages)
            messages.append({"role": "assistant", "content": reply})
            learned_upto = len(messages)
        except Exception as e:
            print(f"(error: {e})")
            messages.pop()

    if start_agenda:  # 'ai agenda': straight into agenda mode
        run_agenda(agenda_agent, lambda: build_system(mem))
        print("\n(Normal chat. Type /agenda to go back to agenda mode.)")

    # Someone with the "admin" (no folder limit) right goes straight into work
    # mode after logging in. /back returns to the normal chat, /work comes back.
    rights = read_work_rights(path, mem.get("work"))
    if (rights and str(rights.get("folder", "")).lower() == "admin"
            and not start_agenda):  # the Agenda tab / 'ai agenda' goes to the normal chat afterwards
        mem["work"] = rights
        run_work_mode(work_agent, mem, path, (agenda_agent, lambda: build_system(mem)))
        print("\n(Normal chat. Type /work to go back to work mode.)")

    result = "quit"
    try:
        while True:
            text = input("\nYou: ").strip()
            if not text:
                continue
            mem["work"] = read_work_rights(path, mem.get("work"))  # the admin may have changed it
            if text.lower() == "/continue":
                text = "Please continue exactly where you stopped."
            if text == "/exit":
                break
            if text == "/switch":
                result = "switch"
                break
            if text == "/work":
                if mem.get("work"):
                    run_work_mode(work_agent, mem, path, (agenda_agent, lambda: build_system(mem)))
                else:
                    print("Work mode isn't enabled for you. Ask the admin to give you access.")
                continue
            if text == "/agenda":
                run_agenda(agenda_agent, lambda: build_system(mem))
                continue
            if text == "/save":
                learn(mem, path, messages[learned_upto:])
                learned_upto = len(messages)
                file_answers(pending)
                write_skills(pending_skills)
                messages[0]["content"] = build_system(mem)
                continue
            if text.startswith("/"):
                handle_command(text, mem, path)
                messages[0]["content"] = build_system(mem)  # apply changes right away
                continue

            # Asking about your own agenda, or to add an event: offer agenda mode.
            if (not agenda_declined and agenda_agent.cal.configured()
                    and wants_agenda(text, client, MODEL, EXTRA)):
                ans = input("\nBibi: That sounds like your agenda. Open agenda mode for this? "
                            "[Y/n]: ").strip().lower()
                if ans in ("", "y", "yes", "j", "ja"):
                    if run_agenda(agenda_agent, lambda: build_system(mem), first=text):
                        print("\n(Normal chat again. Type /agenda to go back to agenda mode.)")
                        continue
                else:
                    agenda_declined = True  # answer normally; /agenda still works

            general = is_cacheable(text)
            known = (qa.lookup(text)
                     if general and mem.get("quick", True) and not personalized(mem)
                     else None)
            if known:  # already answered before: reply instantly, no model needed
                print(f"\nBibi: {known}")
                messages.append({"role": "user", "content": text})
                messages.append({"role": "assistant", "content": known})
                continue

            note = live_note(text, mem, pending_skills) if needs_live_data(text) else ""
            messages.append({"role": "user", "content": text})
            # The live data goes to the model for this one reply only; the saved
            # conversation keeps just what the person typed.
            call = messages if not note else messages[:-1] + [
                {"role": "user", "content": f"{text}\n\n{note}"}]
            model = pick_model(text, messages[-2]["content"] if len(messages) > 1 and messages[-2]["role"] == "assistant" else "")
            if model != MODEL:
                print(f"\n(using {model} for this)", end="")
            print("\nBibi: ", end="", flush=True)
            try:
                reply = stream_reply(call, model)
            except Exception as e:
                print(f"\n(error: {e})")
                messages.pop()
                continue
            # stopped before she said anything: keep a placeholder, so the roles still alternate
            messages.append({"role": "assistant",
                             "content": reply if reply.strip() else "(stopped before answering)"})
            if general and not _interrupted:
                queue_question(pending, text)
    except (KeyboardInterrupt, EOFError):
        print()

    learn(mem, path, messages[learned_upto:])
    try:
        file_answers(pending)
        write_skills(pending_skills)
    except (KeyboardInterrupt, EOFError):
        print()
    mem["work"] = read_work_rights(path, mem.get("work"))  # never undo the admin's change
    mem["sessions"] += 1
    mem["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    save_memory(mem, path)
    return result


def migrate_old_data():
    """Move data saved next to the script by earlier versions into DATA_DIR."""
    here = Path(__file__).parent
    old_users, old_traits = here / "bibi_users", here / "bibi_traits.json"
    if old_users.is_dir() and not USERS_DIR.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_users), str(USERS_DIR))
        print(f"(moved old profiles to {USERS_DIR})")
    if old_traits.is_file() and not TRAITS_FILE.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_traits), str(TRAITS_FILE))
    # general answers used to be in Private_Info_BiBi\BiBi (never reached git)
    moved = migrate_folder(OLD_QA_DIR, qa.folder)
    if moved:
        print(f"(moved {moved} general answer files to {qa.folder})")


def main():
    if os.getenv("BIBI_WEB"):
        install_web_input()  # web page: read typing in a thread, so it works while Bibi answers
    migrate_old_data()
    # "admin" starts admin mode; "learn" still works as an older name for it
    admin_mode = any(a.lower() in ("admin", "learn") for a in sys.argv[1:])
    agenda_first = any(a.lower() == "agenda" for a in sys.argv[1:])  # ai agenda
    try:
        if any(a.lower() == "tasks" for a in sys.argv[1:]):  # ai bibi tasks
            run_tasks()
            return
        if admin_mode:  # admin mode: change Bibi's general behaviour, no user login
            run_admin()
            if input("\nStart chatting now? [y/N] ").strip().lower() != "y":
                return
        while True:
            picked = pick_user()
            if picked is None:
                break
            path, mem = picked
            first, agenda_first = agenda_first, False
            if run_session(path, mem, first) == "quit" or os.getenv("BIBI_WEB_USER"):
                print("Bye! Bibi will remember this.")  # on the web, /switch and /exit end the session
                break
    except (KeyboardInterrupt, EOFError):
        print()


if __name__ == "__main__":
    main()