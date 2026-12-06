"""Which brain Tako runs on, in one place: `brain.json` (0600) in Tako's folder. Changing brains is changing this one file.

  {"kind": "codex", "model": "...", "light_model": "..."}            the owner's Codex on their ChatGPT login (models default to config.json's)
  {"kind": "provider", "preset": "qwen", "key": "...", ...}          a service that speaks Responses, through the same Codex (`provider.py`)
  {"kind": "acp", "agent": "claude", "model": "sonnet", ...}         an agent that speaks ACP (`office.py`)

A brain.json that isn't there yet is read from what came before it: `office.json` over `provider.json`, then config.json's `brain`, `office`
or `provider`. The first write moves Tako onto brain.json and the old files go, so nothing older can win over it again.
"""
from __future__ import annotations

import contextlib
import json
import os

from settings import CONFIG, RUNTIME

FILE = RUNTIME / "brain.json"
LEGACY = (("acp", RUNTIME / "office.json"), ("provider", RUNTIME / "provider.json"))
KINDS = ("codex", "provider", "acp")


def _read(path):
    with contextlib.suppress(OSError, ValueError):
        found = json.loads(path.read_text())
        return found if isinstance(found, dict) else None
    return None


def current():
    """The brain picked, always with a `kind`; {"kind": "codex"} when nothing else is."""
    found = _read(FILE)
    if found and found.get("kind") in KINDS:
        return found
    for kind, path in LEGACY:
        found = _read(path)
        if found:
            return {"kind": kind, **found}
    if isinstance(CONFIG.get("brain"), dict) and CONFIG["brain"].get("kind") in KINDS:
        return dict(CONFIG["brain"])
    for kind, name in (("acp", "office"), ("provider", "provider")):
        if isinstance(CONFIG.get(name), dict):
            return {"kind": kind, **CONFIG[name]}
    return {"kind": "codex"}


def save(found):
    """This brain from now on, and only it: the file the panel and the owner both change, readable by the owner alone (a key may be in it)."""
    FILE.parent.mkdir(parents=True, exist_ok=True)
    part = FILE.with_name(FILE.name + ".part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(found, out, ensure_ascii=False)
    os.chmod(part, 0o600)
    os.replace(part, FILE)
    for _, path in LEGACY:
        with contextlib.suppress(OSError):
            path.unlink()


def leave(kind):
    """Back to the owner's Codex (on config.json's models), if this kind is the brain now."""
    if current()["kind"] == kind:
        save({"kind": "codex"})
