#!/usr/bin/env python3
r"""
Bibi's general question memory.

When somebody asks a general question (e.g. "What colour is the sky?"), the
answer is filed in the General_Info_BiBi\answers\ folder (next to the program,
NOT inside Private_Info_BiBi, so git keeps it), one file per keyword:

    General_Info_BiBi\answers\
        colour.json     <- every saved question that contains the word "colour"
        sky.json        <- the same question is also filed under "sky"
        ...

Next time a question is asked, Bibi only opens the files named after the
keywords in that question and looks for a (nearly) identical question there.
If she finds one she answers instantly, without asking the language model.

Nothing personal is stored here: questions that mention "I", "my", "you",
"today", "now" and so on are never saved, because their answer depends on who
is asking or on the moment. This folder is shared by all users.
"""
import hashlib
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path

# Words that carry no topic. Keywords are what is left after removing these.
STOPWORDS = set("""
a an the is are was were be been am do does did of in on at to for from with by
and or but if then so as it its this that these those what which who whom whose
when where why how can could would should will shall may might have has had
there here about into than too very just not no yes tell please give me
de het een en of van voor op aan met door te zijn waren wat wie waar wanneer
waarom hoe welke dat dit die deze er ook niet wel maar als dan om tot bij uit
over naar kan kun kunnen wordt worden heeft hebben
""".split())

# A question containing one of these is never saved or answered from memory:
# the answer depends on who asks, on the conversation, or on the moment.
SKIP_WORDS = set("""
i me my mine myself we our ours you your yours yourself he she him her it
they them their today tonight tomorrow yesterday now currently current
latest recent recently weather forecast news
ik mij mijn me mezelf wij ons onze jij je jou jouw u uw hij zij ze hem haar
dit dat deze vandaag vanavond morgen gisteren nu huidige nieuws weer
""".split())
# Questions about things that change all the time need live data. They are never
# answered from the stored answers (see bibi_skills.py for how Bibi fetches them).
LIVE_WORDS = set("""
weather forecast temperature rain snow wind news headlines price prices stock
stocks bitcoin crypto score scores traffic sunrise sunset
weer weerbericht temperatuur regen sneeuw nieuws prijs koers uitslag verkeer
zonsopgang zonsondergang
""".split())
SKIP_WORDS |= LIVE_WORDS
SKIP_PHRASES = ("what time", "what day", "what date", "which day",
                "hoe laat", "welke dag", "welke datum")

QUESTION_STARTS = set("""
what which who whom whose when where why how is are can could does do did
will would should
wat welke wie waar wanneer waarom hoe is zijn kan kun kunnen doet heeft
""".split())

MAX_KEYWORDS = 6        # a question is filed under at most this many keywords
CONTENT_MATCH = 0.8     # how similar the topic words must be to count as "same"
FULL_MATCH = 0.7        # ...and how similar the whole sentence must be
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)")  # not allowed as Windows file names


def tokens(text):
    """Lowercase words without accents or punctuation."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.findall(r"[a-z0-9]+", text.lower())


def keywords(toks):
    """Topic words of a question, longest first (they are the most specific)."""
    seen, out = set(), []
    for t in toks:
        if (t not in STOPWORDS and len(t) > 2 and len(t) <= 30
                and not _RESERVED.fullmatch(t) and t not in seen):
            seen.add(t)
            out.append(t)
    out.sort(key=len, reverse=True)
    return out[:MAX_KEYWORDS]


def is_cacheable(question):
    """True for a general, self-contained question."""
    toks = tokens(question)
    if not 3 <= len(toks) <= 30:
        return False
    if set(toks) & SKIP_WORDS:
        return False
    key = " ".join(toks)
    if any(p in key for p in SKIP_PHRASES):
        return False
    if not keywords(toks):
        return False
    return question.strip().endswith("?") or toks[0] in QUESTION_STARTS


def _jaccard(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a | b else 0.0


def migrate_folder(old, new):
    """Move answer files from an older folder into `new`. Safe to run at every
    start: it does nothing when `old` is gone, and it never loses an answer.

    A file that already exists in `new` is merged (entries are keyed by id; the
    one already in `new` wins). The old file is only deleted after the new one
    was written. Files that don't look like answer files are left alone.
    Returns the number of files moved."""
    old, new = Path(old), Path(new)
    if not old.is_dir() or old.resolve() == new.resolve():
        return 0

    def read_entries(path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        entries = data["entries"]
        if not isinstance(entries, dict):
            raise ValueError("entries is not a dict")
        return entries

    moved = 0
    for src in sorted(old.glob("*.json")):
        try:
            entries = read_entries(src)
        except Exception:
            continue                      # not one of ours, or broken: leave it
        dst = new / src.name
        merged = dict(entries)
        if dst.exists():
            try:
                merged.update(read_entries(dst))   # what is already in `new` wins
            except Exception:
                continue                  # can't read the target: don't risk it
        new.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(".tmp")
        tmp.write_text(json.dumps({"entries": merged}, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(dst)
        src.unlink()
        moved += 1
    try:
        old.rmdir()                       # only works if it is empty now
    except OSError:
        pass
    return moved


class QAMemory:
    def __init__(self, folder):
        self.folder = Path(folder)

    # ----- files -----
    def _file(self, keyword):
        return self.folder / f"{keyword}.json"

    def _load(self, keyword):
        try:
            data = json.loads(self._file(keyword).read_text(encoding="utf-8"))
            return data if isinstance(data.get("entries"), dict) else {"entries": {}}
        except Exception:
            return {"entries": {}}

    def _save(self, keyword, data):
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._file(keyword)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    # ----- use -----
    def store(self, question, answer):
        """File a question + answer under each of its keywords.
        No duplicate check needed: the entry id comes from the question, so
        saving the same question again just overwrites the same entry."""
        toks = tokens(question)
        key = " ".join(toks)
        kws = keywords(toks)
        if not kws or not answer.strip():
            return False
        entry_id = hashlib.sha1(key.encode()).hexdigest()[:12]
        entry = {"question": question.strip(), "key": key, "answer": answer.strip(),
                 "date": datetime.now().strftime("%Y-%m-%d"), "hits": 0}
        for kw in kws:
            data = self._load(kw)
            data["entries"][entry_id] = entry
            self._save(kw, data)
        return True

    def lookup(self, question):
        """Return a saved answer for (nearly) the same question, or None.
        Only the files named after the question's keywords are opened."""
        toks = tokens(question)
        key = " ".join(toks)
        has_digit = any(c.isdigit() for c in key)
        content = keywords(toks)
        best, best_score, best_kw, best_id = None, 0.0, None, None
        for kw in content:
            if not self._file(kw).exists():
                continue
            for entry_id, entry in self._load(kw)["entries"].items():
                if entry["key"] == key:
                    score = 1.0
                elif has_digit:
                    continue  # numbers: only an exact match is safe ("2+2" vs "2+3")
                else:
                    stored = entry["key"].split()
                    if (_jaccard(content, keywords(stored)) < CONTENT_MATCH
                            or _jaccard(toks, stored) < FULL_MATCH):
                        continue
                    score = _jaccard(toks, stored)
                if score > best_score:
                    best, best_score, best_kw, best_id = entry, score, kw, entry_id
        if best is None:
            return None
        try:  # count how often this answer is used
            data = self._load(best_kw)
            data["entries"][best_id]["hits"] = data["entries"][best_id].get("hits", 0) + 1
            self._save(best_kw, data)
        except Exception:
            pass
        return best["answer"]

    # ----- housekeeping -----
    def stats(self):
        """(number of saved questions, number of keyword files)"""
        ids, files = set(), 0
        if self.folder.is_dir():
            for p in self.folder.glob("*.json"):
                files += 1
                try:
                    ids.update(json.loads(p.read_text(encoding="utf-8"))["entries"])
                except Exception:
                    pass
        return len(ids), files

    def clear(self):
        if self.folder.is_dir():
            for p in self.folder.glob("*.json"):
                p.unlink()

    # ----- admin: review and edit stored answers -----
    def entries(self):
        """All stored questions as (id, entry), sorted by question."""
        found = {}
        if self.folder.is_dir():
            for p in sorted(self.folder.glob("*.json")):
                for entry_id, entry in self._load(p.stem)["entries"].items():
                    found.setdefault(entry_id, entry)
        return sorted(found.items(), key=lambda kv: kv[1]["question"].lower())

    def _files_with(self, entry_id):
        if self.folder.is_dir():
            for p in sorted(self.folder.glob("*.json")):
                data = self._load(p.stem)
                if entry_id in data["entries"]:
                    yield p, data

    def delete(self, entry_id):
        for p, data in list(self._files_with(entry_id)):
            del data["entries"][entry_id]
            if data["entries"]:
                self._save(p.stem, data)
            else:
                p.unlink()

    def update(self, entry_id, answer):
        for p, data in list(self._files_with(entry_id)):
            data["entries"][entry_id]["answer"] = answer.strip()
            self._save(p.stem, data)