#!/usr/bin/env python3
"""Loads the coding model (Qwen) in LM Studio with the settings we want.

LM Studio only applies "context length" and "GPU offload" when a model is
LOADED. If Bibi just sends a request for a model that is not loaded yet,
LM Studio loads it on its own with default settings. So the first time Bibi
switches to the coding model, ensure_loaded() loads it properly with the `lms`
command that comes with LM Studio:

    lms load qwen/qwen3.5-9b --context-length 16384 --gpu max

Settings (environment variables, defaults are what we want now):
    LLM_CODE_MODEL     model ID, default qwen/qwen3.5-9b ("" = no separate coding model)
    LLM_CODE_CONTEXT   context length, default 16384
    LLM_CODE_GPU       GPU offload in LAYERS, default 32
    LLM_CODE_LAYERS    how many layers the model has, default 32 (Qwen3.5-9B)

`lms load --gpu` does not take a number of layers, it takes a part from 0 to 1
(or "max" / "off"). So 32 of 32 layers is turned into "max", and for example
16 of 32 layers into 0.5. If you use another model, set LLM_CODE_LAYERS to its
number of layers.

If the model is already loaded with the right context length nothing happens.
If it is loaded with another context length (for example JIT-loaded by LM
Studio with its default), it is unloaded and loaded again with these settings.
If `lms` cannot be found, Bibi says so once and carries on with whatever
LM Studio does by itself.
"""
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

CODE_MODEL = os.getenv("LLM_CODE_MODEL", "qwen/qwen3.5-9b").strip()


def _int_env(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


CODE_CONTEXT = _int_env("LLM_CODE_CONTEXT", 16384)
CODE_GPU_LAYERS = _int_env("LLM_CODE_GPU", 32)
CODE_TOTAL_LAYERS = max(_int_env("LLM_CODE_LAYERS", 32), 1)

RETRY_AFTER = 60          # seconds to wait before trying again after a failed load
LOAD_TIMEOUT = 600        # a 9B model loads in seconds; this is only a safety net

_lock = threading.Lock()
_ready = False            # the coding model is loaded the way we want
_warned_no_lms = False
_failed_at = 0.0
_swapped = False           # we had to unload the other models to make room for the coding model
_touched = False           # the coding model was asked for at some point (so it may be loaded)


def gpu_arg():
    """Layers -> the value `lms load --gpu` wants."""
    if CODE_GPU_LAYERS <= 0:
        return "off"
    if CODE_GPU_LAYERS >= CODE_TOTAL_LAYERS:
        return "max"
    return f"{CODE_GPU_LAYERS / CODE_TOTAL_LAYERS:.3f}"


def find_lms():
    found = shutil.which("lms")
    if found:
        return found
    home = Path.home() / ".lmstudio" / "bin"          # where LM Studio installs it
    for name in ("lms.exe", "lms"):
        if (home / name).exists():
            return str(home / name)
    return None


def _run(args, timeout):
    # stdin is closed on purpose: in the web page Bibi's stdin is the person's
    # typing, and lms must never read (or wait for) that.
    # utf-8 + errors="replace": lms prints progress bars and symbols, and the Windows default
    # codec (cp1252) cannot decode all of those bytes - that used to raise and crash Bibi.
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def _walk_ints(obj, key_part):
    """First integer in obj whose key contains key_part (case-insensitive)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if key_part in str(k).lower() and isinstance(v, int) and not isinstance(v, bool):
                return v
        for v in obj.values():
            r = _walk_ints(v, key_part)
            if r is not None:
                return r
    return None


def loaded_info(lms, model):
    """(is it loaded, its context length or None) according to `lms ps --json`."""
    try:
        r = _run([lms, "ps", "--json"], 30)
        items = json.loads(r.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, None
    if isinstance(items, dict):
        items = items.get("models") or items.get("data") or [items]
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        names = {str(it.get(k, "")).lower() for k in ("identifier", "modelKey", "path", "id")}
        if model.lower() in names:
            ctx = it.get("contextLength")
            if not isinstance(ctx, int) or isinstance(ctx, bool):
                # "contextLength" is the loaded one; "maxContextLength" is the model's limit
                ctx = next((v for k, v in it.items()
                            if "context" in k.lower() and "max" not in k.lower()
                            and isinstance(v, int) and not isinstance(v, bool)), None)
            return True, ctx
    return False, None


def ensure_loaded(model, say=print):
    """Call before using `model`. Only does something for the coding model.
    It never raises: if anything goes wrong Bibi says so and LM Studio loads the model itself."""
    global _failed_at
    try:
        if model != CODE_MODEL:
            _release(say)
        else:
            _ensure_loaded(model, say)
    except Exception as e:                      # a failed load must never crash the chat
        _failed_at = time.time()
        try:
            say(f"\n(Could not set up {model}: {type(e).__name__}: {e}. LM Studio will load it by itself.)")
        except Exception:
            pass


def _release(say):
    """Going back to the normal model: if the coding model may still be loaded (even after a
    failed or half-finished load), unload it so there is room and LM Studio can load the
    normal one. Cheap when the coding model was never used."""
    global _ready, _swapped, _touched
    if not (_touched or _swapped or _ready):
        return
    lms = find_lms()
    if lms:
        if loaded_info(lms, CODE_MODEL)[0]:
            say(f"\n(Unloading {CODE_MODEL} to make room for the normal model...)")
            _run([lms, "unload", CODE_MODEL], 120)
    _ready = _swapped = _touched = False


def _ensure_loaded(model, say):
    global _ready, _warned_no_lms, _failed_at, _swapped, _touched
    if not CODE_MODEL or model != CODE_MODEL:
        return
    _touched = True
    if _ready:
        return
    if CODE_MODEL == os.getenv("LLM_MODEL", "").strip():   # coding model = normal model: leave it alone
        return
    with _lock:
        if _ready:
            return
        if _failed_at and time.time() - _failed_at < RETRY_AFTER:
            return
        lms = find_lms()
        if not lms:
            if not _warned_no_lms:
                _warned_no_lms = True
                say(f"\n(Could not find the 'lms' command, so {model} is loaded by LM Studio with "
                    f"its own settings. To get context {CODE_CONTEXT} and GPU offload "
                    f"{CODE_GPU_LAYERS}, set them for this model in LM Studio, or install lms: "
                    f"run LM Studio once, then 'lms bootstrap'.)")
            _ready = True      # do not warn again
            return
        found, ctx = loaded_info(lms, model)
        if found and ctx == CODE_CONTEXT:
            _ready = True
            return
        say(f"\n(Loading {model}: context {CODE_CONTEXT}, GPU offload {CODE_GPU_LAYERS} layers. "
            "One moment...)")
        try:
            # Qwen needs the memory Gemma is using (LM Studio refuses to load it otherwise), so
            # unload everything first, exactly like `lms unload --all` before `lms load`.
            # LM Studio loads the normal model again by itself the next time it is needed.
            say("(Unloading the other model(s) first to make room...)")
            _run([lms, "unload", "--all"], 120)
            _swapped = True
            args = [lms, "load", model, "--context-length", str(CODE_CONTEXT),
                    "--gpu", gpu_arg(), "--identifier", model, "--yes"]
            r = _run(args, LOAD_TIMEOUT)
            text = (r.stderr or "") + (r.stdout or "")
            if r.returncode != 0 and "insufficient system resources" in text.lower():
                # not enough memory with the other model(s) loaded: unload them, then load ours.
                # LM Studio loads the normal model again by itself when it is needed.
                say("(Not enough memory for both models: unloading the other model first...)")
                _run([lms, "unload", "--all"], 120)
                _swapped = True
                r = _run(args, LOAD_TIMEOUT)
                text = (r.stderr or "") + (r.stdout or "")
            if r.returncode != 0 and "already exists" in text.lower():
                # it is loaded (maybe by LM Studio itself, with its default settings), even if
                # `lms ps` did not show it: unload it and load it again with our settings
                _run([lms, "unload", model], 120)
                r = _run(args, LOAD_TIMEOUT)
            if r.returncode == 0:
                _ready = True
                say("(Loaded.)")
                return
            err = (r.stderr or r.stdout or "").strip().splitlines()
            err = err[-1] if err else f"exit code {r.returncode}"
        except (OSError, subprocess.SubprocessError) as e:
            err = str(e)
        _failed_at = time.time()
        say(f"(Could not load {model} with these settings: {err}. LM Studio will load it by itself.)")