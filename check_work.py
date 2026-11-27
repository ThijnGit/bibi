#!/usr/bin/env python3
"""Diagnose Bibi work rights for the Admin user. Run in the Tools folder:
    python check_work.py            (or: python check_work.py Maria)
Prints what is saved, which bibi_work.py is loaded, and tests real paths."""
import json, os, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
name = (sys.argv[1] if len(sys.argv) > 1 else "admin").lower()
data = Path(os.getenv("BIBI_DATA") or r"C:\Tools\Private_Info_BiBi")
if not data.exists() and (HERE / "Private_Info_BiBi").exists():
    data = HERE / "Private_Info_BiBi"
print("Data folder      :", data)
f = data / "users" / f"user_{name}.json"
print("Profile file     :", f, "(exists)" if f.exists() else "(MISSING)")
if not f.exists():
    sys.exit("Profile not found: Bibi may be using a different data folder (BIBI_DATA).")
work = json.loads(f.read_text(encoding="utf-8")).get("work")
print("Saved work right :", work)

import inspect, bibi_work as w
print("bibi_work loaded :", w.__file__)
print("has admin fix    :", "unrestricted" in inspect.getsource(w.WorkAgent._protected))
if not work or not work.get("folder"):
    sys.exit("\nRESULT: no work right is saved for this user. Redo: ai bibi admin, 4, w N.")

a = w.WorkAgent(None, None, {}, trees=[data], flats=[HERE])
print("sync() says      :", a.sync(work["folder"], work.get("commands")) or "OK")
print("unrestricted     :", a.unrestricted, "| commands:", a.commands, "| start folder:", a.root)
for label, p in [("bibi.py (program)", HERE / "bibi.py"),
                 ("a file in Documents", Path.home() / "Documents" / "x.txt"),
                 ("stored data", data / "users" / f"user_{name}.json")]:
    try:
        a.safe(str(p)); print(f"{label:20}: allowed")
    except Exception as e:
        print(f"{label:20}: BLOCKED - {e}")
