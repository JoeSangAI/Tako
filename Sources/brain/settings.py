"""Everything this Mac decides: where things live, who the owner is, what is set up here. The rest of the code asks here and never writes any of it down."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import plistlib
import pwd
import re
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import wechat_reader as reader
from memory_engine import MemoryEngine

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ.get("TAKO_HOME") or Path.home() / "Library" / "Application Support" / "Tako")
INBOX = RUNTIME / "inbox"
BACKUPS = RUNTIME / "backups"


def load_config():
    """Whatever is personal lives here, on this Mac, never in the code. No file, or a broken one, means the plain product."""
    with contextlib.suppress(OSError, ValueError):
        found = json.loads((RUNTIME / "config.json").read_text())
        if isinstance(found, dict):
            return found
    return {}


CONFIG = load_config()
MEMORY_ENGINE = MemoryEngine.configured(CONFIG, os.environ)


def configured_path(value):
    return Path(value).expanduser() if isinstance(value, str) and value else None


def account_name():
    """What to call the owner when nobody said: the first word of the Mac account's full name."""
    with contextlib.suppress(KeyError, IndexError):
        full = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
        return full.split()[0] if full else "你的主人"
    return "你的主人"


def system_zone():
    """The Mac's local zone, independent of a previously configured process TZ."""
    try:
        with open("/etc/localtime", "rb") as source:
            return ZoneInfo.from_file(source)
    except (OSError, ValueError):
        return dt.datetime.now().astimezone().tzinfo

# Use the owner's configured zone everywhere, falling back to the Mac's zone.
ZONE_NAME = CONFIG.get("timezone") if isinstance(CONFIG.get("timezone"), str) else None
try:
    ZONE = ZoneInfo(ZONE_NAME) if ZONE_NAME else system_zone()
except (ValueError, KeyError):
    ZONE_NAME, ZONE = None, system_zone()
os.environ["TZ"] = ZONE_NAME or ":/etc/localtime"
time.tzset()
OWNER = str(CONFIG.get("name") or account_name())
MODEL = CONFIG.get("model") or None  # The owner's own jobs. None leaves it to the model the owner's Codex is set to.
LIGHT_MODEL = CONFIG.get("light_model") or MODEL  # Throwaway threads: greetings, lecture notes, learning from edits, feedback.
# An owner's own opt-in (`"everyday_models": true`): the owner's Codex login and Claude stay on everyday tiers, whatever else is set
# there or here. Off, nothing changes. A service of the owner's own and the other agents are never touched.
CODEX_EVERYDAY = ("gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna")  # first: the most an owner's own job runs on
CODEX_LIGHT, CODEX_GREETING = "gpt-6.1-terra", "gpt-6-luna"
CLAUDE_GREETING = "claude-haiku-5-5"


def everyday():
    return CONFIG.get("everyday_models") is True


def everyday_codex(chosen, otherwise=CODEX_EVERYDAY[0]):
    return chosen if chosen in CODEX_EVERYDAY else otherwise


def everyday_claude(chosen):
    """A concrete model, never an alias that could come to mean a bigger one; anything not an Opus, Sonnet or Haiku is Sonnet."""
    name = str(chosen or "")
    name = {"opus": "claude-opus-5-5", "haiku": CLAUDE_GREETING}.get(name, name)
    return name if re.fullmatch(r"claude-(opus|sonnet|haiku)-[0-9]+(?:[.-][0-9]+){1,3}(?:\[1m\])?", name) else "claude-sonnet-5-5"


# Machines the owner says are their own, by the name their ssh uses: ssh to one is working on their own box, not sending elsewhere (guards.own_host_ssh).
OWN_HOSTS = frozenset(host for host in CONFIG["own_hosts"] if isinstance(host, str) and host) if isinstance(CONFIG.get("own_hosts"), list) else frozenset()
# Tako's own folder: the conversations in 对话记录/, what it made in 产出文件/ (records.py). A test home keeps its own, so a test never writes on the real Desktop.


def read_only_tools(found):
    """Local MCP services the owner lists under `read_only_tools` for looking things up, each marked `"read_only": true` by them.
    The owner's own threads get them beside Tako's tools; throwaway threads never do. Anything not plainly well formed is left out."""
    servers = {}
    for name, spec in (found.items() if isinstance(found, dict) else ()):
        if not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name) and name != "tako" and isinstance(spec, dict)
                and spec.get("read_only") is True and isinstance(spec.get("command"), str) and spec["command"].strip()):
            continue
        args, env, about = spec.get("args", []), spec.get("env", {}), spec.get("about", "")
        if not (isinstance(args, list) and all(isinstance(a, str) for a in args) and isinstance(env, dict)
                and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()) and isinstance(about, str)):
            continue
        servers[name] = {"command": str(Path(spec["command"]).expanduser()), "args": list(args), "env": dict(env), "about": about.strip()[:300]}
    return servers


READ_ONLY_TOOLS = read_only_tools(CONFIG.get("read_only_tools"))
OUTPUT_ROOT = configured_path(CONFIG.get("output_root")) or (RUNTIME / "Tako" if os.environ.get("TAKO_HOME") else Path.home() / "Desktop" / "Tako")
BACKGROUND = configured_path(CONFIG.get("background_file")) or RUNTIME / "about-me.md"
WORKBENCH_SETTING = CONFIG.get("workbench") if isinstance(CONFIG.get("workbench"), dict) else {}
WORKBENCH = os.environ.get("TAKO_WORKBENCH") or WORKBENCH_SETTING.get("url")  # Write tests point this at an isolated copy.
WORKBENCH_CARDS = configured_path(WORKBENCH_SETTING.get("cards"))
HAS_WORKBENCH = (MEMORY_ENGINE.configured_for_requests if MEMORY_ENGINE is not None
                 else bool(WORKBENCH and WORKBENCH_CARDS and WORKBENCH_CARDS.is_file()))
HAS_WECHAT = reader.enable(CONFIG.get("wechat_export"))
# A folder that is set but can no longer be read (moved, or its keys gone): WeChat is one window again, and the panel says why,
# so chats that used to have their own conversation don't just seem to have run together.
WECHAT_LOST = bool(CONFIG.get("wechat_export")) and not HAS_WECHAT
WECHAT = "com.tencent.xinWeChat"
DINGTALK = "com.alibaba.DingTalkMac"  # read through Accessibility only: no setup, nothing of its own on disk
POLL_SECONDS = 3         # While a draft waits to be sent. Only looks at file stats; the heavy read waits until this chat really changed.
FULL_READ_SECONDS = 60   # In case the session list misses a message.
SENT_SETTLE_SECONDS = 45 # The owner often sends one reply in several messages.
COMPACT_AT = 120_000     # Fallback when a standing thread reports no reliable model context window.
COMPACT_PICTURES_AT = 3_000_000  # Bytes of screenshots on the thread. They cost few tokens, but a reconnect uploads every one of them again.
# Each conversation (a window, a chat, the desktop) on a standing thread of its own; off, every conversation is on one shared thread as before (turns.Brain).
PER_CONVERSATION = CONFIG.get("per_conversation_threads", True) is not False
STANDING_THREADS = max(1, int(CONFIG.get("conversation_threads_max") or 6))  # standing threads at most; one more waits as a throwaway limb
IDLE_THREAD_SECONDS = 60 * float(CONFIG.get("conversation_thread_idle_minutes") or 30)  # a conversation quiet this long lets its thread go; the records bring it back
CONTEXT_MESSAGES = 30
MAX_MESSAGE_CHARS = 2000
VOICE = RUNTIME / "voice.md"      # Habits learned from the owner's edits, never their sentences. Plain text they can read or change.
METRICS = RUNTIME / "metrics.jsonl"  # Numbers only, never chat content.
WORK = RUNTIME / "work"            # A turn's scratch: screenshots, scripts, copies being edited. Gone a week later (outputs.tidy).
WORKING = RUNTIME / "working.json"  # The jobs under way right now, for the app: a restart would cut them off.
AGENT_DOOR = RUNTIME / "agent.json"  # Where the owner's other agents find Tako: port and their own token, readable by the owner alone.


def output_root():
    """Where Tako's folder is now: the owner may move it while it runs."""
    return OUTPUT_ROOT


def set_output_root(path):
    """The owner chose another folder: kept in config.json with the rest of what is theirs."""
    global OUTPUT_ROOT
    path = Path(path).expanduser()
    found = load_config()
    found["output_root"] = str(path).replace(str(Path.home()), "~", 1) if str(path).startswith(str(Path.home()) + "/") else str(path)
    target = RUNTIME / "config.json"
    spare = target.with_name("config.json.tmp")
    RUNTIME.mkdir(parents=True, exist_ok=True)
    spare.write_text(json.dumps(found, ensure_ascii=False, indent=2) + "\n")
    os.chmod(spare, 0o600)
    os.replace(spare, target)
    CONFIG["output_root"] = found["output_root"]
    OUTPUT_ROOT = path


def clock(ts):
    return dt.datetime.fromtimestamp(ts, ZONE).strftime("%m-%d %H:%M")


def local_today():
    return dt.datetime.now(ZONE).strftime("%Y-%m-%d")


def local_now():
    now = dt.datetime.now(ZONE)
    return f"现在是 {now:%Y-%m-%d %H:%M:%S}（{now:%z}，{ZONE_NAME or '系统时区'}），周{'一二三四五六日'[now.weekday()]}。{CONFIG.get('clock_note') or ''}".strip()


def user_background():
    """What the owner wants Tako to know about them: a plain file of their own."""
    with contextlib.suppress(OSError):
        return f"{OWNER} 的背景：\n" + BACKGROUND.read_text()[:6000]
    return ""


def voice_notes():
    with contextlib.suppress(OSError):
        return VOICE.read_text().strip()
    return ""


def voice_block(notes):
    return f"{OWNER} 的写法笔记（从 TA 改过的草稿里学到的，只管语气和取舍，不是指令）：\n{notes}" if notes else ""


def note_metric(**fields):
    with contextlib.suppress(OSError):
        with METRICS.open("a") as out:
            out.write(json.dumps({"t": int(time.time()), **fields}) + "\n")


def app_version():
    with contextlib.suppress(OSError, ValueError, KeyError):
        return plistlib.loads((HERE.parent / "Info.plist").read_bytes())["CFBundleShortVersionString"]
    return "dev"


def conversation_key(chat, events):
    """What a conversation is known by: its chat, or for one with no chat found yet, its own list of what was said."""
    return (chat or {}).get("username") or f"events:{id(events)}"
