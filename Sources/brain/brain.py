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
import tempfile

from settings import CONFIG, RUNTIME

FILE = RUNTIME / "brain.json"
LEGACY = (("acp", RUNTIME / "office.json"), ("provider", RUNTIME / "provider.json"))
KINDS = ("codex", "provider", "acp")


def _read(path):
    with contextlib.suppress(OSError, ValueError):
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else None
    return None


def selected():
    """An explicit, even temporarily unreadable choice must not turn into automatic discovery."""
    return (FILE.exists() or any(path.exists() for _, path in LEGACY)
            or any(isinstance(CONFIG.get(field), dict) and CONFIG[field] for field in ("brain", "office", "provider")))


def current():
    """Return an unavailable choice on corruption. Never retry a different account from older settings."""
    if FILE.exists():
        found = _read(FILE)
        return found if found and found.get("kind") in KINDS else {"kind": "unavailable"}
    for kind, path in LEGACY:
        if path.exists():
            found = _read(path)
            return {**found, "kind": kind} if found else {"kind": "unavailable"}
    if isinstance(CONFIG.get("brain"), dict) and CONFIG["brain"]:
        return dict(CONFIG["brain"]) if CONFIG["brain"].get("kind") in KINDS else {"kind": "unavailable"}
    for kind, name in (("acp", "office"), ("provider", "provider")):
        if isinstance(CONFIG.get(name), dict) and CONFIG[name]:
            return {**CONFIG[name], "kind": kind}
    return {"kind": "codex"}


def client_env():
    """A host app may set its own credentials, endpoint or profile. Keep the selected client's login authoritative."""
    prefixes = ("QODER_", "QODERCN_", "QWENWORK_", "QWEN_WORK_", "WORKBUDDY_", "CODEBUDDY_",
                "OPENAI_", "ANTHROPIC_", "CLAUDE_CODE_", "DASHSCOPE_", "DEEPSEEK_", "MOONSHOT_", "ZHIPUAI_")
    excluded = {"TAKO_PROVIDER_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "CODEX_AUTH_TOKEN", "CLAUDECODE"}
    return {k: v for k, v in os.environ.items() if not k.startswith(prefixes) and k not in excluded}


def revision():
    """The serial of the committed choice, without copying or logging any account data."""
    for path in (FILE, *(p for _, p in LEGACY)):
        try:
            info = path.stat()
            return path.name, info.st_ino, info.st_mtime_ns
        except OSError:
            pass
    return None


def save(found):
    """This brain from now on, and only it: the file the panel and the owner both change, readable by the owner alone (a key may be in it)."""
    FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, part = tempfile.mkstemp(dir=FILE.parent, prefix=".brain-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(found, out, ensure_ascii=False)
        os.replace(part, FILE)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(part)
    for _, path in LEGACY:
        with contextlib.suppress(OSError):
            path.unlink()


def leave(kind):
    """Back to the owner's Codex (on config.json's models), if this kind is the brain now."""
    if current()["kind"] == kind:
        save({"kind": "codex"})
