"""An office agent the owner already uses (WorkBuddy, Qoder CN or a manually configured Claude Code) as Tako's brain, on the login and credits it already has.

Each ships a command-line agent that speaks ACP (Agent Client Protocol). `AcpRuntime` has the same methods as `CodexRuntime` and turns
them into ACP, so everything above it goes on talking Codex: threads, turns, their events and the requests made of `on_request`.
The agent's own tools are all switched off; the model gets Tako's tools over MCP (`tako_mcp.py`, which comes back here through a socket
only this process can open) and Codex's command and file change as `codex_tools.py` does them. A session is a thread.
Login checks never send a prompt. QwenWork uses the selected desktop account, never an ACP executable.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import json
import mimetypes
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

import brain
import desktop_ai
import codex_tools
from codex_runtime import RuntimeErrorCode
from settings import CONFIG, HERE, OWNER, READ_ONLY_TOOLS, RUNTIME, everyday, everyday_claude

SESSIONS = RUNTIME / "office-sessions"  # The folder every session runs in, so the agent's own record of them can be found and cleared.
HOME = Path.home()

def _application(name, client):
    """Use a complete installation, including a per-user installation."""
    public, local = Path("/Applications") / name, HOME / "Applications" / name
    for app in (public, local):
        if (app / client).is_file() and os.access(app / client, os.X_OK):
            return app
    return public if public.is_dir() else local


WORKBUDDY_APP = _application("WorkBuddy.app", "Contents/Resources/app.asar.unpacked/cli/bin/codebuddy")
WORKBUDDY_CLI = WORKBUDDY_APP / "Contents/Resources/app.asar.unpacked/cli/bin/codebuddy"
# The desktop app keeps its login here, and its command-line agent reads it from here too.
_LOGIN_FILE = Path("Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info")
WORKBUDDY_LOGIN = HOME / _LOGIN_FILE
# What the desktop app does to that file (a new layout, a key only it holds) is its own business and changes with its versions. So the agent can
# also be signed in on its own, by its own sign-in, in a home that is Tako's: it writes and reads that file itself and Tako never opens the tokens.
WORKBUDDY_OWN = RUNTIME / "workbuddy-agent" / "home"
WORKBUDDY_STATE = RUNTIME / "workbuddy-login.json"  # {"own": its own login is the one in use, "refused": when a turn was turned away for its login}
WORKBUDDY_SIGN_IN = "WorkBuddy 要登录一次：点“登录一次”，在浏览器里确认，以后它升级了也不用再管。"
# Every tool WorkBuddy's agent has of its own (2.137.1, and what 2.176.0 added). It has no way to switch them all off, only to refuse them
# by name; anything newer that isn't named here still asks before it runs, and Tako refuses whatever isn't its own (`AcpRuntime.permission`).
WORKBUDDY_TOOLS = ("Agent Read Write Edit Bash Glob Grep PowerShell EnterPlanMode ExitPlanMode TaskCreate TaskGet TaskUpdate TaskList WebFetch "
                   "WebSearch TaskStop TaskOutput Skill AskUserQuestion StructuredOutput ToolSearch DeferExecuteTool SendMessage TeamCreate TeamDelete "
                   "ImageGen VideoGen WeChatReply WeComReply ListMcpResources ReadMcpResource MessageColleague SpeakInChannel NotebookEdit "
                   "ViewImage LibraryUpload DelegateTool Monitor AudioTranscribe").split()

QODER_APP = _application("Qoder CN.app", "Contents/Resources/bin/qoderclicn")
QODER_HOME = HOME / ".qoder-cn"
LEGACY_QWEN = "旧版的千问办公入口用了 Qoder 组件，已暂停。请重新选择账号。"
UNAVAILABLE = "之前选的 AI 暂时无法使用。请重新选择，原设置会保留到连接成功。"


# The only tool of their own Tako keeps: a web search answers questions and changes nothing. Their image and video makers, browsers,
# messaging and shells stay off, as Codex's do (`prompts.BRAIN_CONFIG`).
KEPT = ("WebSearch",)

# Claude Code through its ACP adapter (`claude-agent-acp`), on the Claude login of this Mac's own `claude` command. Only for an owner who
# names it in brain.json or config.json themselves: it is never found, offered or picked by itself, because Anthropic lets no other
# app offer a Claude login (code.claude.com/docs/en/legal-and-compliance). The adapter reads Claude Code's own records under ~/.claude.
CLAUDE_HOME = HOME / ".claude"
# The adapter and its version are named here only: `python3 office.py install-claude` puts it in Tako's own folder, without the copy of
# `claude` it would bring (the one this Mac has is used), and its path below holds no version, so a newer one needs no other change.
CLAUDE_ACP_PACKAGE = "@agentclientprotocol/claude-agent-acp@0.115.0"
CLAUDE_ACP_FOLDER = RUNTIME / "claude-agent"
CLAUDE_ACP = CLAUDE_ACP_FOLDER / "node_modules/@agentclientprotocol/claude-agent-acp/dist/index.js"
# A tier, not a version: Claude Code takes "sonnet" or "opus" to mean the newest of each. brain.json's `model` changes it, a full name too.
CLAUDE_MODEL = "sonnet"
# What would put the turn on another account or bill than the owner's own `claude` login: a key, a relay, or the variables a Claude Code
# that started this Tako passes down to what it runs.
CLAUDE_UNSET = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDECODE")


def _claude_env():
    """What the adapter and `claude` run with, taken away from this process's: a key, a relay, and anything a Claude Code above set."""
    return {name: None for name in os.environ if name in CLAUDE_UNSET or name.startswith("CLAUDE_CODE_")} | {name: None for name in CLAUDE_UNSET}


def sessions_folder():
    """Its real name: the agent finds a session again only by the folder it was made in, and /var and /private/var are one folder by two names."""
    SESSIONS.mkdir(parents=True, exist_ok=True)
    return os.path.realpath(SESSIONS)


def _newest(paths):
    found = [p for p in paths if p.is_file() and os.access(p, os.X_OK)]
    return max(found, key=lambda p: [int(n) for n in re.findall(r"\d+", p.name)] or [0], default=None)


def _qoder_cli():
    """Only Qoder CN. An executable of the same name in another product is not an account."""
    cli = QODER_HOME / "bin/qoderclicn"
    candidates = [cli, *cli.glob("qoderclicn-*"), QODER_APP / "Contents/Resources/bin/qoderclicn"]
    # A wrapper in ~/.local/bin may point into a different application.
    def owned(p):
        try:
            target = p.resolve(strict=True)
            return (target.is_relative_to(QODER_HOME.resolve() / "bin") or
                    target.is_relative_to(QODER_APP.resolve() / "Contents/Resources/bin")) and not any(
                        name.endswith(".app") and name != "Qoder CN.app" for name in target.parts)
        except (OSError, RuntimeError):
            return False
    return _newest(p for p in candidates if owned(p))


def _claude_cli():
    """The `claude` command whose login the adapter uses: one on the PATH or in its usual places, else the copy the Claude app keeps."""
    found = shutil.which("claude") or next((str(p) for p in (HOME / ".local/bin/claude", HOME / ".claude/local/claude", Path("/opt/homebrew/bin/claude"),
                                                                Path("/usr/local/bin/claude")) if os.access(p, os.X_OK)), None)
    if found:
        return found
    kept = [p for p in (HOME / "Library/Application Support/Claude/claude-code").glob("*/*/claude.app/Contents/MacOS/claude") if os.access(p, os.X_OK)]
    return str(max(kept, key=lambda p: [int(n) for n in re.findall(r"\d+", p.parents[4].name)] or [0])) if kept else None


def _node():
    return shutil.which("node") or next((p for p in ("/opt/homebrew/bin/node", "/usr/local/bin/node") if os.access(p, os.X_OK)), None)


AGENTS = {
    "workbuddy": {"name": "WorkBuddy", "app": "WorkBuddy"},
    "qoder": {"name": "Qoder", "app": "Qoder CN"},
    "qwenwork": {"name": "千问办公", "app": "千问办公"},
    # Takes its tools, system prompt and model with each session, in its own dialect of ACP's `_meta`; never in `installed()`: see CLAUDE_HOME.
    "claude": {"name": "Claude", "app": "Claude Code", "model": CLAUDE_MODEL, "per_session": "claudeCode"},
}


def installed():
    """The office agents on this Mac, in the order the panel offers them."""
    found = []
    if os.access(WORKBUDDY_CLI, os.R_OK) and os.access(WORKBUDDY_APP / "Contents/MacOS/Electron", os.X_OK):
        found.append("workbuddy")
    if _qoder_cli():
        found.append("qoder")
    if desktop_ai.installed():
        found.append("qwenwork")
    return found


def current():
    """The office agent Tako uses instead of Codex, or None. Always on the model its own app is set to. A `cli` is only for the tests' stand-in."""
    found = brain.current()
    if found["kind"] != "acp":
        return None
    if not isinstance(found.get("agent"), str) or found["agent"] not in AGENTS:
        return {"id": "unknown", "name": "原来的 AI", "app": "原来的 AI"}
    # An agent that takes a model takes the owner's own (a tier such as "sonnet", or a full name); the others are on the model their own app is set to.
    known = AGENTS[found["agent"]]
    model = {"model": str(found.get("model") or known["model"])} if "model" in known else {}
    if model and found.get("light_model"):  # throwaway threads (greetings, notes, feedback) on a cheaper tier, as Codex's `light_model`
        model["light_model"] = str(found["light_model"])
    if found["agent"] == "claude" and everyday():
        model = {key: everyday_claude(value) for key, value in model.items()}
    if found["agent"] == "claude" and found.get("effort") in ("low", "medium", "high", "xhigh", "max"):
        model["effort"] = found["effort"]
    if found["agent"] == "qwenwork":
        model["profile"] = desktop_ai.PROFILE if desktop_ai.matches(found) else "legacy"
    standin = {"cli": found["cli"]} if os.environ.get("TAKO_HOME") and found.get("cli") and found["agent"] != "qwenwork" else {}
    return {**known, "id": found["agent"], **model, **standin}


def selection_problem():
    """Even background work must fail closed when the saved provider cannot be identified."""
    import provider
    found = brain.current()
    kind = found["kind"]
    if kind == "acp":
        if found.get("agent") == "qwenwork":
            if desktop_ai.matches(found):
                return "" if desktop_ai.bound(found) else desktop_ai.MESSAGES["changed"]
            return LEGACY_QWEN
        if not isinstance(found.get("agent"), str) or found["agent"] not in AGENTS:
            return UNAVAILABLE
    elif kind == "provider":
        if not provider.current():
            return UNAVAILABLE
    elif kind != "codex":
        return UNAVAILABLE
    return ""


def save(agent, profile=None, *, binding=None):
    if agent not in AGENTS:
        raise ValueError("unknown_agent")
    choice = {"kind": "acp", "agent": agent}
    if agent == "qwenwork":
        if profile == desktop_ai.PROFILE:
            choice.update(profile=profile, salt=(binding or {}).get("salt"), account=(binding or {}).get("account"))
            if not desktop_ai.bound(choice):
                raise ValueError("qwenwork_requires_confirmation")
        else:
            raise ValueError("qwenwork_requires_authorization")
    brain.save(choice)


def forget():
    brain.leave("acp")


def _wb_state():
    with contextlib.suppress(OSError, ValueError):
        state = json.loads(WORKBUDDY_STATE.read_text())
        if isinstance(state, dict):
            return state
    return {}


def _wb_keep(**changes):
    state = {**_wb_state(), **changes}
    WORKBUDDY_STATE.parent.mkdir(parents=True, exist_ok=True)
    temporary = WORKBUDDY_STATE.with_name(WORKBUDDY_STATE.name + ".tmp")
    temporary.write_text(json.dumps({k: v for k, v in state.items() if v is not None}))
    os.chmod(temporary, 0o600)
    os.replace(temporary, WORKBUDDY_STATE)


def workbuddy_own():
    """Whether WorkBuddy's agent runs on the login it made in Tako's own home rather than the one its desktop app keeps."""
    return bool(_wb_state().get("own"))


def refused(found):
    """A turn was turned away for this agent's login, whatever the file looks like: it is not asked again on the same login, only signed in anew."""
    if found["id"] == "workbuddy":
        with contextlib.suppress(OSError):
            _wb_keep(refused=time.time())


def sign_in_action(found):
    """What the panel's one button says when the agent's login is the thing in the way, or None for the ones that are signed in in their own app."""
    if desktop_ai.matches(found):
        return None
    return {"workbuddy": "登录一次", "qoder": "登录 Qoder"}.get(found["id"])


def _record_home(found):
    """Find the same home for cleanup without locating an executable or preparing a login."""
    if found.get("id") not in ("claude", "workbuddy", "qoder"):
        raise RuntimeErrorCode("agent_missing")
    if found.get("cli") and os.environ.get("TAKO_HOME"):
        return RUNTIME / "office-agent"
    if found["id"] == "claude":
        return CLAUDE_HOME
    if found["id"] == "workbuddy":
        return RUNTIME / "workbuddy-agent"
    if found["id"] == "qoder":
        return QODER_HOME
    raise RuntimeErrorCode("agent_missing")


def _client_env(found):
    if found.get("id") != "qoder":
        raise RuntimeErrorCode("agent_missing")
    # Qoder CN has shipped both spellings. Status, login and ACP use the same directory.
    root = str(_record_home(found))
    return {"QODER_CONFIG_DIR": root, "QODERCN_CONFIG_DIR": root}


def command(found, *, tools, own=None):
    """How to start the agent: (argv, environment, the folder it keeps its records in). `tools` False: none at all, not even a search."""
    home = _record_home(found)
    keep = KEPT if tools else ()
    if found.get("cli") and os.environ.get("TAKO_HOME"):  # A stand-in: told which agent it plays, nothing else.
        return [found["cli"], "--acp", "--plays", found["id"], *(["--keep", *keep] if keep else [])], {}, home
    if found["id"] == "claude":
        # Its tools, model and system prompt go with each session (`session_meta`); here only which `claude` to run, on its own login.
        env = _claude_env() | {"CLAUDE_CODE_EXECUTABLE": _claude_cli() or "claude", "CLAUDE_AGENT_ACP_PROTOCOL": "v1"}
        if everyday():  # the adapter may put a model from the environment or the owner's Claude settings over the session's: the environment's comes first
            env["ANTHROPIC_MODEL"] = found["model"]
        # `--acp` means nothing to it; it is how Tako's watcher and `end_agents` know an agent of Tako's own.
        return [_node() or "node", str(CLAUDE_ACP), "--acp"], env, home
    if found["id"] == "workbuddy":
        # Its own copy of node, as the desktop app runs it; a folder of Tako's own for its records, so nothing lands in the owner's WorkBuddy.
        # WorkBuddy 5.11 ships one build of its agent, the desktop app's own, and that build only speaks ACP on stdin beside its
        # local server (loopback, behind a password it makes up and keeps in `home`); started the old way it finds nothing to run.
        desktop_only = (not (WORKBUDDY_CLI.parents[1] / "dist/codebuddy-headless.js").exists()
                        and (WORKBUDDY_CLI.parents[1] / "dist/codebuddy-lite-wb.mjs").exists())
        argv = [str(WORKBUDDY_APP / "Contents/MacOS/Electron"), str(WORKBUDDY_CLI), "--acp", *(["--serve"] if desktop_only else []),
                "--setting-sources", "project", "--no-session-persistence", "--disallowedTools", *[t for t in WORKBUDDY_TOOLS if t not in keep]]
        # Without the last of these its agent hides tools that come from outside behind a search the model has to know to make.
        env = {"ELECTRON_RUN_AS_NODE": "1", "CODEBUDDY_CONFIG_DIR": str(home), "CODEBUDDY_DEFER_TOOL_LOADING": "false"}
        if workbuddy_own() if own is None else own:
            WORKBUDDY_OWN.mkdir(parents=True, exist_ok=True)
            env["HOME"] = str(WORKBUDDY_OWN)  # where the agent looks for its login, and the only thing this changes for it
        return argv, env | ({"CODEBUDDY_FORCE_LITE_WB_BUNDLE": "1"} if desktop_only else {}), home
    cli = _qoder_cli()
    if not cli:
        raise RuntimeErrorCode("agent_missing")
    cli = str(cli)
    return [cli, "--acp", "--setting-sources", "project", "--tools", *(keep or ("",))], _client_env(found), home


def session_meta(found, system, tools):
    """What a session is made with beyond ACP's own fields, for an agent that takes its tools, settings, model and system prompt per session (the
    Agent SDK's options, under the agent's own key): none of its own tools but the web search, none of the owner's own settings, hooks, plugins
    or instructions for it, and only Tako's MCP server."""
    dialect = found.get("per_session")
    if not dialect:
        return {}
    keep = list(KEPT) if tools else []
    options = {"tools": keep, "allowedTools": keep + (["mcp__tako", *(f"mcp__{name}" for name in READ_ONLY_TOOLS)] if tools else []), "settingSources": [], "extraArgs": {"strict-mcp-config": None},
               **({"model": found["model"] if tools else found.get("light_model") or found["model"]} if found.get("model") else {})}
    if tools and found.get("effort") and dialect == "claudeCode":
        options["effort"] = found["effort"]
    return {"_meta": {dialect: {"options": options}, **({"systemPrompt": system} if system else {})}}


def problem(found):
    """What stands between this agent and a first answer, in the owner's words, or ''. Read from disk: nothing is sent anywhere."""
    if found.get("cli"):
        return "" if os.access(found["cli"], os.X_OK) else f"找不到 {found['name']}。"
    if found["id"] == "claude":
        cli = _claude_cli()
        if not (cli and _node() and CLAUDE_ACP.exists()):
            return "这台 Mac 上没找到 Claude Code 和它的 ACP 适配器。"
        try:
            result = subprocess.run([cli, "auth", "status"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8,
                                    env=_environment(_claude_env()))
            logged_in = json.loads(result.stdout).get("loggedIn")
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
            return "暂时无法确认 Claude Code 登录，请稍后再试。"
        if logged_in is False:
            return "Claude Code 还没登录。在终端里运行 claude auth login 登录后再试。"
        return "" if logged_in is True and not result.returncode else "暂时无法确认 Claude Code 登录，请稍后再试。"
    if found["id"] == "workbuddy":
        if "workbuddy" not in installed():
            return "这台 Mac 上没找到 WorkBuddy。装好并登录后再选它。"
        own = workbuddy_own()
        login = WORKBUDDY_OWN / _LOGIN_FILE if own else WORKBUDDY_LOGIN
        if not login.exists() or (not own and login.with_name(login.name + ".logged-out").exists()):
            return WORKBUDDY_SIGN_IN
        try:
            refused_at = float(_wb_state().get("refused") or 0)
            auth = json.loads(login.read_text())["auth"]
            if float(auth.get("refreshExpiresAt") or auth.get("expiresAt") or 0) / 1000 < time.time():
                return "WorkBuddy 的登录过期了：点“登录一次”，在浏览器里确认一次就好。"
            # Only what kind of thing the token is, never what it says: the desktop app can keep it in a form that only it can open
            # (today an `$wbEncrypted` object where a string was), which no other process can use; whatever the form, that is told by not being text.
            if not auth.get("accessToken") or (not own and not isinstance(auth["accessToken"], str)):
                return WORKBUDDY_SIGN_IN
            written = login.stat().st_mtime
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return "暂时无法读取 WorkBuddy 登录状态。等它启动完再试一次。"
        # A turn was turned away for this login whatever the file says. The desktop app writing it anew is the one thing that gives it another try;
        # its own login only goes by signing in.
        if refused_at and (own or written <= refused_at):
            return WORKBUDDY_SIGN_IN
        return ""
    if found.get("id") in ("qwenwork", "qoder"):
        return office_status(found)[1]
    return "这台 Mac 上找不到可用的连接组件。"


def _status_result(stdout, stderr, returncode):
    """Read only authentication evidence. Account fields and raw command output never enter feedback."""
    clean = lambda value: re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", value).strip().lstrip("\ufeff")
    out, err = clean(stdout), clean(stderr)
    # --output json is supported on both the desktop 1.1.71 and standalone 1.1.62 builds.
    # Updates / launch warnings may precede the object. Never treat a nonempty string as a boolean.
    for raw in (out, err):
        # A one-line warning can surround a multi-line JSON reply. Ignore nested objects.
        for start in re.finditer(r"(?m)^[ \t]*\{", raw):
            try:
                body, _ = json.JSONDecoder().raw_decode(raw, start.end() - 1)
            except ValueError:
                continue
            if not isinstance(body, dict):
                break
            signed = body.get("logged_in", body.get("loggedIn"))
            if signed is False:
                return "signed_out"
            if signed is True:
                return "ready" if returncode == 0 else "failed"
            break
    said = out + "\n" + err
    if re.search(r"(?im)^\s*(?:(?:account|status|login status|账号|账户|状态|登录状态)\s*[:：]\s*)?(?:not logged in|logged out|not signed in|未登录|未登陆|登录已过期)\s*[.。!！]?\s*$", said):
        return "signed_out"
    if re.search(r"(?i)\b(?:econn\w+|enetunreach|enotfound|etimedout|timeout|timed out|network error)\b|网络错误|连接超时", said):
        return "network"
    if re.search(r"(?i)unknown (?:flag|option|argument)|unrecognized (?:flag|option|argument)|flag provided but not defined|未知选项", said):
        return "unsupported"
    if returncode != 0:
        return "failed"
    # Older clients only print a text status. Require a complete field with a real value.
    for line in said.splitlines():
        match = re.fullmatch(r"\s*(?:user\s*name|用户名|登录用户|logged in as)\s*[:：]\s*(\S.*?)\s*", line, re.I)
        if match and match[1].casefold() not in {"-", "none", "n/a", "null", "unknown", "未登录", "not logged in"}:
            return "ready"
    return "unknown"


def office_status(found):
    """A non-billable login check. An unrecognized client is never silently adopted or declared signed out."""
    if found.get("id") == "qwenwork":
        if desktop_ai.matches(found):
            return "unavailable", desktop_ai.MESSAGES["unavailable"]  # Only native confirmation can vouch for this profile.
        return "unavailable", LEGACY_QWEN
    if found.get("id") != "qoder" or found.get("cli"):
        message = problem(found)
        if found.get("id") == "workbuddy" and message and "登录一次" in message:
            return "signed_out", message
        return ("unavailable" if message else "ready"), message
    name = found["name"]
    cli = _qoder_cli()
    if not cli:
        return "missing", f"这台 Mac 上没找到 {name} 的连接组件。请先更新 {name}。"
    for flags in (("--output", "json"), ()):
        try:
            result = subprocess.run([str(cli), "status", *flags], stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, errors="replace", timeout=6, env=_environment(_client_env(found)))
        except subprocess.TimeoutExpired:
            reason = "timeout"
            break
        except (OSError, subprocess.SubprocessError):
            reason = "launch"
            break
        reason = _status_result(result.stdout, result.stderr, result.returncode)
        if reason not in {"unsupported", "unknown", "failed"}:
            break
    if reason == "ready":
        return reason, ""
    if reason == "signed_out":
        return reason, "Qoder 还没登录。点「登录 Qoder」，在官方页面确认后会自动接上。"
    if reason == "timeout":
        return reason, f"{name} 响应较慢，暂时没能确认登录。等它启动完再点一次。"
    if reason == "network":
        return reason, f"暂时连不上 {name}，请检查网络后再试。"
    if reason == "launch":
        return reason, f"{name} 的连接组件没能启动。请更新应用后再试。"
    return reason, f"暂时读不懂这个版本的 {name} 返回的状态。请更新应用后再试。"


def for_setup(agent):
    """No other product or alternate profile may satisfy this check."""
    found = {**AGENTS[agent], "id": agent}
    if agent == "qwenwork":
        found["profile"] = desktop_ai.PROFILE
    return found, *office_status(found)


def stale_login(found):
    """The agent turned a turn away for its login. What to do about it, in one sentence."""
    if found["id"] == "qwenwork":
        if desktop_ai.matches(found):
            return desktop_ai.MESSAGES["changed"]
        return LEGACY_QWEN
    if found["id"] == "qoder":
        return "Qoder 的登录已过期，请在面板里重新登录 Qoder。"
    if found["id"] == "workbuddy":
        return "WorkBuddy 的登录这边用不了了。点小章鱼打开面板，点“登录一次”，在浏览器里确认一次，然后再说一次。"
    if found["id"] == "claude":
        return "Claude Code 的登录过期了：在终端里运行 claude auth login 重新登录，然后再说一次。"
    return f"{found['name']} 的登录过期了：打开 {found['app']} 重新登录，然后再说一次。"


@contextlib.contextmanager
def _record_directory(root, *parts):
    """Open from / one component at a time. Never resolve a link, even above the agent's home."""
    if not root.is_absolute() or ".." in root.parts:
        raise PermissionError
    with contextlib.ExitStack() as stack:
        parent = None
        for index, part in enumerate((*root.parts, *parts)):
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if index >= len(root.parts) - 1 and (info.st_uid != os.getuid() or info.st_mode & 0o022):
                raise PermissionError
            if index >= len(root.parts) and info.st_dev != os.fstat(parent).st_dev:
                raise PermissionError
            parent = fd
        if sys.platform == "darwin":
            # APFS may open a differently spelled directory. Check the descriptor without scanning sibling projects.
            actual = fcntl.fcntl(parent, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0]
            if actual != os.fsencode(root.joinpath(*parts)):
                raise PermissionError
        yield parent


def _record_info(parent, name):
    entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if entry.st_uid != os.getuid() or entry.st_dev != os.fstat(parent).st_dev or entry.st_mode & 0o022:
        raise PermissionError
    if not (stat.S_ISDIR(entry.st_mode) or (stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1)):
        raise PermissionError
    return entry


def _remove_record(parent, name, entry):
    if stat.S_ISDIR(entry.st_mode):
        child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            if not os.path.samestat(entry, os.fstat(child)):
                raise PermissionError
            for part in os.listdir(child):
                _remove_record(child, part, _record_info(child, part))
        finally:
            os.close(child)
    if not os.path.samestat(entry, _record_info(parent, name)):
        raise PermissionError
    remove = os.rmdir if stat.S_ISDIR(entry.st_mode) else os.unlink
    remove(name, dir_fd=parent)


def clear_records(found):
    """Only this agent's project for the exact, existing working directory."""
    if not found or found.get("id") not in ("claude", "workbuddy", "qoder") or SESSIONS != RUNTIME / "office-sessions":
        return
    # sessions_folder() would create a missing directory and resolve links. Neither can prove ownership.
    project = re.sub(r"[^A-Za-z0-9]", "-", str(SESSIONS))
    destination = _record_directory(_record_home(found), "projects", project)
    with contextlib.suppress(OSError), _record_directory(RUNTIME, SESSIONS.name), destination as folder:
        names = set(os.listdir(folder))
        for name in names:
            with contextlib.suppress(OSError, RecursionError):
                record = _record_info(folder, name)
                if found["id"] == "claude":
                    # Only the transcript identifies its companion directory. Leave unrelated files and orphans alone.
                    if not stat.S_ISREG(record.st_mode) or not name.endswith(".jsonl"):
                        continue
                    session = name.removesuffix(".jsonl")
                    if not re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", session):
                        continue
                    if session in names:
                        tree = _record_info(folder, session)
                        if not stat.S_ISDIR(tree.st_mode):
                            continue
                        _remove_record(folder, session, tree)
                _remove_record(folder, name, record)


SOCKET = RUNTIME / "office-tools.sock"
RUNNING = RUNTIME / "office-agents.json"  # the agents this brain started: they don't go when it does (WorkBuddy's ignores its stdin closing)
UNAUTHORIZED = ("authentication required", "authentication failed", "unauthorized", "401", "not logged in", "login required", "please login", "please log in", "未登录", "请登录", "登录过期", "登录已过期", "重新登录", "登录失效")
QUOTA = ("quota", "credit", "insufficient", "balance", "rate limit", "too many requests", "429", "积分", "额度", "余额", "限流")


def _remember(pid, alive):
    pids = set()
    with contextlib.suppress(OSError, ValueError):
        pids = set(json.loads(RUNNING.read_text()))
    pids = pids | {pid} if alive else pids - {pid}
    with contextlib.suppress(OSError):
        RUNNING.write_text(json.dumps(sorted(pids)))


def end_agents():
    """Every agent a Tako on this Mac started and left behind (a crash, a kill), or the ones of this one as the app quits. Only an ACP agent with
    Tako's own flags: a number that has since gone to another process is left alone."""
    with contextlib.suppress(OSError, ValueError):
        for pid in json.loads(RUNNING.read_text()):
            try:
                command = subprocess.run(["ps", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            if "--acp" in command and ("--setting-sources" in command or "--plays" in command or str(CLAUDE_ACP_FOLDER) in command):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(int(pid), 9)
    with contextlib.suppress(OSError):
        RUNNING.unlink()


def failure_info(message):
    """Codex's word for what went wrong, from what the agent said: the panel's sentence for it is in `turns.plain_failure`."""
    said = str(message or "").lower()
    if any(word in said for word in QUOTA):
        return "usageLimitExceeded"
    if any(word in said for word in ("econn", "network", "timed out", "timeout", "socket", "fetch failed", "502", "503", "504")):
        return "httpConnectionFailed"
    if any(word in said for word in UNAUTHORIZED):
        return "unauthorized"
    return "other"


def mcp_content(result):
    """Codex's tool answer (`Hands._reply`) as MCP content: words, and pictures as base64."""
    content = []
    for item in (result or {}).get("contentItems") or []:
        if item.get("type") == "inputText":
            content.append({"type": "text", "text": item.get("text") or ""})
        elif item.get("type") == "inputImage" and str(item.get("imageUrl") or "").startswith("data:"):
            head, _, data = item["imageUrl"].partition(",")
            content.append({"type": "image", "data": data, "mimeType": head[5:].split(";")[0] or "image/jpeg"})
    return {"content": content or [{"type": "text", "text": ""}], "isError": not (result or {}).get("success", True)}


def _tool_name(update):
    """Which tool an agent says it is calling: each keeps the name somewhere of its own in `_meta`."""
    for key, value in (update.get("_meta") or {}).items():
        found = value.get("toolName") if isinstance(value, dict) else value if key.endswith("toolName") else None
        if found:
            return str(found)
    return str(update.get("title") or "")


def ours(name):
    return name.startswith("mcp__tako__") or "(tako" in name or name in KEPT or bool(looked_up(name))


def looked_up(name):
    """Which of the owner's read-only lookups (`read_only_tools`) a tool belongs to, or ''."""
    return next((server for server in READ_ONLY_TOOLS if name.startswith(f"mcp__{server}__") or f"({server})" in name), "")


def acp_servers(tools=READ_ONLY_TOOLS):
    """The owner's read-only lookups as ACP stdio servers, beside Tako's own."""
    return [{"name": name, "command": spec["command"], "args": spec["args"], "env": [{"name": k, "value": v} for k, v in spec["env"].items()]}
            for name, spec in tools.items()]


def _environment(changes):
    """This process's environment with the agent's own changes: a None takes a variable away."""
    return {k: v for k, v in {**brain.client_env(), **changes}.items() if v is not None}


class QoderLogin:
    """Only Qoder CN's own browser flow. Its CLI keeps credentials and refreshes them."""
    PATIENCE = 300

    def __init__(self, on_url=None):
        self.on_url, self.process, self.failed, self.cancelled = on_url, None, "", False

    def cancel(self):
        self.cancelled = True
        self._stop()

    def _stop(self):
        if self.process and self.process.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(self.process.pid, signal.SIGTERM)

    def run(self):
        import threading
        from urllib.parse import urlsplit
        cli = _qoder_cli()
        if not cli or self.cancelled:
            self.failed = "没找到 Qoder CN 的连接组件，请更新 Qoder。"
            return False
        found = {"id": "qoder", **AGENTS["qoder"]}
        try:
            self.process = proc = subprocess.Popen([str(cli), "login"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                 stderr=subprocess.STDOUT, cwd=str(HOME), text=True, errors="replace",
                                                 env=_environment(_client_env(found)), start_new_session=True)
        except OSError:
            self.failed = "没能启动 Qoder 登录，请更新 Qoder 后再试。"
            return False

        def drain():
            # Some versions print the URL if the browser does not open. Only official domains can reach the button.
            try:
                with proc.stdout:
                    for line in proc.stdout:
                        for link in re.findall(r"https://[^\s\x1b<>]+", line):
                            dest = urlsplit(link)
                            if (dest.username is None and dest.port in (None, 443) and dest.query and self.on_url and
                                    any(dest.hostname == domain or (dest.hostname or "").endswith("." + domain)
                                        for domain in ("qoder.cn", "qoder.com.cn", "qoder.com"))):
                                self.on_url(link)
            except (OSError, ValueError):
                return

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            if self.cancelled:
                self._stop()
                return False
            if proc.wait(timeout=self.PATIENCE) == 0 and not self.cancelled:
                if _qoder_cli() == cli and office_status(found)[0] == "ready":
                    return True
            self.failed = "Qoder 授权还没完成。请在 Qoder CN 中确认账号，再点一次。"
            return False
        except subprocess.TimeoutExpired:
            self.failed = "Qoder 登录超时了，请重新确认。"
            return False
        finally:
            self._stop()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            reader.join(1)


class WorkBuddyLogin:
    """WorkBuddy's own sign-in, run by its own agent (ACP `authenticate`) in Tako's home for it. The agent opens the browser, waits, and keeps
    the login in its own way; nothing here reads it. Succeeds only when the agent says it is signed in, and from then on that login is the one in use."""
    PATIENCE = 330  # its own wait for the browser is five minutes

    def __init__(self, on_url=None):
        self.on_url, self.process, self.failed, self.cancelled = on_url, None, "", False

    def cancel(self):
        self.cancelled = True
        self._stop()

    def _stop(self):
        process = self.process
        if process and process.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, 9)

    def accept(self):
        if self.cancelled or not (WORKBUDDY_OWN / _LOGIN_FILE).is_file():
            raise ValueError("confirmation_missing")
        _wb_keep(own=True, refused=None)

    def run(self):
        import queue
        import threading
        if self.cancelled:
            return False
        argv, env, _ = command({"id": "workbuddy"}, tools=False, own=True)
        try:
            self.process = process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                                      env=_environment(env), cwd=str(WORKBUDDY_OWN), start_new_session=True)
        except OSError:
            self.failed = "WorkBuddy 没能启动起来。确认它装好了，再点一次。"
            return False
        _remember(process.pid, True)
        lines = queue.Queue()

        def read():
            try:
                with process.stdout:
                    for line in process.stdout:
                        lines.put(line)
            finally:
                lines.put(None)  # EOF can follow a successful initialize without an authenticate reply.

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            for number, method, params in ((1, "initialize", {"protocolVersion": 1}), (2, "authenticate", {"methodId": "external"})):
                process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}) + "\n")
                process.stdin.flush()
            deadline = time.time() + self.PATIENCE
            while time.time() < deadline and not self.cancelled:
                try:
                    line = lines.get(timeout=1)
                except queue.Empty:
                    continue
                if line is None:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if message.get("method") == "_codebuddy.ai/authUrl" and self.on_url:
                    self.on_url(str((message.get("params") or {}).get("authUrl") or ""))
                elif message.get("id") == 2:
                    if message.get("result") is not None and (WORKBUDDY_OWN / _LOGIN_FILE).exists():
                        return not self.cancelled
                    break
            if not self.cancelled:
                self.failed = ("等了五分钟，浏览器那边没有完成。再点一次“登录一次”。" if time.time() >= deadline
                               else "WorkBuddy 没能完成登录，再点一次试试。")
            return False
        except (OSError, ValueError):
            self.failed = "WorkBuddy 没能完成登录，再点一次试试。"
            return False
        finally:
            self._stop()  # normal cleanup is not a user cancellation
            with contextlib.suppress(OSError):
                process.stdin.close()
            process.wait()
            reader.join(timeout=1)
            _remember(process.pid, False)


class Agent:
    """One running copy of the agent, with one system prompt. JSON-RPC over its stdin and stdout, one message a line."""

    def __init__(self, runtime, argv, env):
        self.runtime, self.argv, self.env = runtime, argv, env
        self.process, self.reader, self.drain = None, None, None
        self.pending, self.next_id = {}, 0
        self.dead, self.capabilities, self.watch = False, {}, None
        self.write_lock = asyncio.Lock()
        self.sessions = set()
        self.ready = None  # its start, which every thread asked for meanwhile waits on too
        self.system, self.tools = None, False  # the system prompt and tools of its sessions, for an agent that takes them per session
        self.last_said = b""  # the end of what it said on stderr, in memory only, to tell why it went

    def why_gone(self):
        """Codex's word for why the process went, when its last words say so; else that it went."""
        kind = failure_info(self.last_said.decode(errors="replace"))
        return kind if kind != "other" else "runtime_disconnected"

    async def start(self):
        SESSIONS.mkdir(parents=True, exist_ok=True)
        try:
            self.process = await asyncio.create_subprocess_exec(*self.argv, cwd=sessions_folder(), stdin=asyncio.subprocess.PIPE,
                                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                                limit=32 * 1024 * 1024, env=_environment(self.env), start_new_session=True)
        except OSError as exc:
            raise RuntimeErrorCode("agent_missing") from exc
        _remember(self.process.pid, True)
        # It doesn't go when its stdin closes, so something has to see that this brain went: a kill -9 runs nothing of ours.
        agent = self.process.pid
        self.watch = subprocess.Popen(["/bin/sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null && kill -0 {agent} 2>/dev/null; do sleep 2; done; "
                                       f"ps -o command= -p {agent} | grep -q -- --acp && kill -9 -{agent} 2>/dev/null; exit 0"],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.reader = asyncio.create_task(self._read())
        self.drain = asyncio.create_task(self._drain())
        result = await self.request("initialize", {"protocolVersion": 1, "clientInfo": {"name": "tako", "title": "Tako", "version": "1"},
                                                   "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, timeout=90)
        self.capabilities = (result or {}).get("agentCapabilities") or {}

    async def _drain(self):
        # What it says on stderr may name files or people: only its last lines stay, in memory, to sort a death into a kind; nothing is written.
        while chunk := await self.process.stderr.read(8192):
            self.last_said = (self.last_said + chunk)[-4096:]

    async def send(self, message, *, before_write=None):
        async with self.write_lock:
            if self.dead:
                raise RuntimeErrorCode("runtime_disconnected")
            # Stop can arrive while another request owns the pipe. No await between this check and the write.
            if before_write:
                before_write()
            try:
                self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode() + b"\n")
                await self.process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise RuntimeErrorCode("runtime_disconnected") from exc

    async def request(self, method, params, timeout=60, *, before_write=None):
        self.next_id += 1
        ident = self.next_id
        future = asyncio.get_running_loop().create_future()

        def register():
            if before_write:
                before_write()
            self.pending[ident] = future

        try:
            await self.send({"id": ident, "method": method, "params": params}, before_write=register)
            return await (asyncio.wait_for(future, timeout) if timeout else future)
        except asyncio.TimeoutError as exc:
            raise RuntimeErrorCode("rpc_outcome_unknown") from exc
        finally:
            self.pending.pop(ident, None)

    async def _read(self):
        try:
            while line := await self.process.stdout.readline():
                with contextlib.suppress(ValueError):
                    message = json.loads(line)
                    if not isinstance(message, dict):
                        continue
                    if "method" in message and "id" in message:
                        self.runtime.later(self._answer(message))
                    elif "id" in message:
                        future = self.pending.get(message["id"])
                        if future and not future.done():
                            if "error" in message:
                                future.set_exception(AgentFailed((message["error"] or {}).get("message")))
                            else:
                                future.set_result(message.get("result"))
                    elif message.get("method") == "session/update":
                        await self.runtime.update(message.get("params") or {})
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            self.dead = True
            if self.drain:  # its last words, so the kind is known
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(self.drain), 1)
            for future in list(self.pending.values()):
                if not future.done():
                    future.set_exception(RuntimeErrorCode("runtime_disconnected"))
            await self.runtime.lost(self)

    async def _answer(self, message):
        method, params = message.get("method"), message.get("params") or {}
        if method == "session/request_permission":
            result = self.runtime.permission(params)
        else:
            # It was told this client reads no files and runs no terminal: it may ask for nothing else.
            return await self.send({"id": message["id"], "error": {"code": -32601, "message": "not offered"}})
        with contextlib.suppress(RuntimeErrorCode):
            await self.send({"id": message["id"], "result": result})

    async def close(self):
        self.dead = True
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(self.process.pid, 15)
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.killpg(self.process.pid, 9)
                await self.process.wait()
        if self.process:
            _remember(self.process.pid, False)
        if self.watch and self.watch.poll() is None:
            self.watch.kill()
        for task in (self.reader, self.drain):
            if task:
                task.cancel()


class _Cancelled(Exception):
    pass


class AgentFailed(RuntimeErrorCode):
    """The agent refused a turn and said why: kept as its words, sorted into Codex's kinds."""

    def __init__(self, message):
        super().__init__(failure_info(message))
        self.message = str(message or "")

    def __str__(self):
        return self.message or self.code


class AcpRuntime:
    def __init__(self, found, *, on_request=None):
        self.found, self.on_request = found, on_request
        self.executable = ""  # Codex's tools look for each other next to it; nothing here needs that.
        self.agents = {}  # (system prompt, has tools) -> Agent: one process for every brain and limb thread, one per kind of throwaway thread
        self.session_agent = {}
        self.turns, self.tools_of, self.tokens = {}, {}, {}  # session -> (turn id, its answer so far, its context); session -> tool list; token -> session
        self.cost_so_far = {}  # session -> what Claude Code says the whole session has cost: its figure is a running total, a turn's is the difference
        self._events = defaultdict(deque)
        self._event_failures = {}
        self._changed = asyncio.Condition()
        self._accepted = defaultdict(set)
        self._workers = set()
        self.server = None
        self.socket_path, self.socket_dir = SOCKET, None
        self.closed, self.failure = True, None
        self.last_gone = None  # the last process that went away, for why
        self.owner = OWNER

    # ---- the same methods as CodexRuntime ----
    async def start(self):
        if not self.closed:
            raise RuntimeErrorCode("already_started")
        status, message = await asyncio.to_thread(office_status, self.found)
        if message:
            if status in ("network", "timeout"):
                raise RuntimeErrorCode("httpConnectionFailed")
            raise RuntimeErrorCode("unauthorized" if status in ("signed_out", "unavailable") else "agent_wont_start")
        await asyncio.to_thread(end_agents)
        await asyncio.to_thread(clear_records, self.found)
        if self.server:
            await self._close_tools()
        # Darwin's sun_path holds 104 bytes including the terminator. A long home
        # can exceed this even when it contains fewer than 104 characters.
        if len(os.fsencode(SOCKET)) >= 104:
            self.socket_dir = tempfile.TemporaryDirectory(prefix="tako-acp-", dir="/tmp")
            self.socket_path = Path(self.socket_dir.name) / SOCKET.name
        else:
            SOCKET.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                SOCKET.unlink()
        try:
            self.server = await asyncio.start_unix_server(self._serve_tools, path=str(self.socket_path), limit=64 * 1024 * 1024)
            os.chmod(self.socket_path, 0o600)
        except BaseException:
            await self._close_tools()
            raise
        self.closed = False
        return {}

    async def _agent(self, developer_instructions, tools, found):
        """The running process for this system prompt, started once however many threads ask for it at the same moment."""
        # Per-process environment fixes the model. Never reuse a greeting's
        # lightweight process for the next reader (or vice versa).
        key = (developer_instructions or "", tools, found.get("model") if everyday() else None)
        agent = self.agents.get(key)
        if agent is None or agent.dead:
            argv, env, _ = command(found, tools=tools)
            per_session = bool(found.get("per_session"))
            argv = [*argv, *(["--system-prompt", developer_instructions] if developer_instructions and not per_session else [])]
            agent = self.agents[key] = Agent(self, argv, env)
            agent.system, agent.tools, agent.found = developer_instructions, tools, found
            agent.ready = asyncio.ensure_future(agent.start())
        try:
            await asyncio.shield(agent.ready)
        except BaseException:
            if self.agents.get(key) is agent:
                self.agents.pop(key, None)
                await agent.close()
            raise
        return agent

    async def start_thread(self, cwd, *, sandbox="read-only", approval_policy="on-request", dynamic_tools=None, developer_instructions=None,
                           model=None, effort=None, config=None, base_instructions=None):
        tools = bool(dynamic_tools)
        found = self.found
        if not tools and everyday() and found["id"] == "claude":
            # A throwaway thread runs on the model asked for it (a greeting's is lighter than the rest).
            chosen = everyday_claude(model)
            found = {**found, "model": chosen, "light_model": chosen}
        for attempt in (1, 2):
            # Nothing has gone to the model yet: a process that goes away while starting is started once more before anyone hears of it.
            try:
                agent = await self._agent(developer_instructions, tools, found)
                session = await self._session(agent, dynamic_tools)
                break
            except RuntimeErrorCode as exc:
                if exc.code not in ("runtime_disconnected", "agent_missing") or self.closed:
                    raise  # not a start that failed, or Tako itself let the agents go (a new login, quitting)
                if attempt == 2 or exc.code == "agent_missing":
                    gone = self.last_gone.why_gone() if self.last_gone else "runtime_disconnected"
                    raise RuntimeErrorCode("agent_wont_start" if gone == "runtime_disconnected" else gone) from exc
        agent.sessions.add(session)
        self.session_agent[session] = agent
        return {"thread": {"id": session}}

    async def _session(self, agent, dynamic_tools):
        tools = bool(dynamic_tools)
        token = secrets.token_urlsafe(18)
        if tools:  # The agent lists them while the session is still being made.
            self.tools_of[token] = [{"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]} for t in dynamic_tools] + list(codex_tools.TOOLS)
        servers = [{"name": "tako", "command": sys.executable, "args": ["-I", str(HERE / "tako_mcp.py")],
                    "env": [{"name": "TAKO_TOOLS_SOCKET", "value": str(self.socket_path)}, {"name": "TAKO_TOOLS_TOKEN", "value": token}]}, *acp_servers()] if tools else []
        try:
            result = await agent.request("session/new", {"cwd": sessions_folder(), "mcpServers": servers,
                                                          **session_meta(getattr(agent, "found", self.found), agent.system, agent.tools)}, timeout=120)
        except BaseException:
            self.tools_of.pop(token, None)
            raise
        session = result["sessionId"]
        if tools:
            self.tokens[token] = session
        return session

    async def start_turn(self, thread_id, text, *, execution_directory=None, writable=None, images=None, approval_policy="never", network=True):
        agent = self.session_agent.get(thread_id)
        if agent is None or agent.dead:
            raise RuntimeErrorCode("thread_not_found")
        if thread_id in self.turns:
            raise RuntimeErrorCode("turn_start_requires_reconciliation")
        turn = str(uuid.uuid4())
        self.turns[thread_id] = {"id": turn, "text": "", "cwd": execution_directory, "writable": list(writable or []), "sent": False, "cancelled": False}
        prompt = [{"type": "text", "text": text}]
        for path in images or []:
            with contextlib.suppress(OSError):
                kind = mimetypes.guess_type(path)[0] or "image/png"
                prompt.append({"type": "image", "mimeType": kind, "data": base64.b64encode(Path(path).read_bytes()).decode()})
        self.emit(thread_id, "turn/started", turn={"id": turn, "status": "inProgress"})
        self.later(self._prompt(agent, thread_id, turn, prompt))
        return {"turn": {"id": turn, "status": "inProgress"}}

    def _current_turn(self, agent, thread, turn):
        current = self.turns.get(thread)
        if not current or current["id"] != turn or self.session_agent.get(thread) is not agent:
            raise _Cancelled()
        return current

    async def _prompt(self, agent, thread, turn, prompt):
        def sending():
            current = self._current_turn(agent, thread, turn)
            if current["cancelled"]:
                raise _Cancelled()
            current["sent"] = True

        error, status = None, "completed"
        try:
            result = await agent.request("session/prompt", {"sessionId": thread, "prompt": prompt}, timeout=None, before_write=sending)
            stop = (result or {}).get("stopReason")
            said = (self.turns.get(thread) or {}).get("text", "")
            spent = (result or {}).get("usage")
            if isinstance(spent, dict) and spent.get("totalTokens"):
                # What the turn spent, as Codex reports it; `used` from the last update is how full the context is now.
                cost = (self.turns.get(thread) or {}).get("cost")
                if cost is not None:
                    before = self.cost_so_far.get(thread, 0)
                    self.cost_so_far[thread] = cost
                    cost = round(cost - before, 6) if cost >= before else cost
                self.emit(thread, "thread/tokenUsage/updated", turnId=turn, tokenUsage={
                    "last": {"inputTokens": (self.turns.get(thread) or {}).get("used") or spent.get("inputTokens"),
                             "cachedInputTokens": spent.get("cachedReadTokens"), "outputTokens": spent.get("outputTokens")},
                    "total": {"totalTokens": spent["totalTokens"]}, **({"costUsd": cost} if cost is not None else {}),
                    **({"limits": (self.turns.get(thread) or {})["limits"]} if (self.turns.get(thread) or {}).get("limits") else {})})
            if stop == "cancelled":
                status = "interrupted"
            elif stop == "refusal" and not said.strip():
                # WorkBuddy turns a turn away like this when its login needs refreshing, and says nothing else.
                error = {"codexErrorInfo": "unauthorized", "message": ""}
            if said.strip():
                self.emit(thread, "item/completed", turnId=turn, item={"type": "agentMessage", "id": str(uuid.uuid4()), "text": said})
        except _Cancelled:
            status = "interrupted"
        except AgentFailed as exc:
            error = {"codexErrorInfo": exc.code, "message": exc.message}
        except RuntimeErrorCode as exc:
            if exc.code == "runtime_disconnected":
                return  # `lost` has already told whoever waits on this thread.
            error = {"codexErrorInfo": "unauthorized" if exc.code == "unauthorized" else "other", "message": exc.code}
        finally:
            if (self.turns.get(thread) or {}).get("id") == turn:
                self.turns.pop(thread, None)
        self.emit(thread, "turn/completed", turn={"id": turn, "status": "failed" if error else status, "error": error})

    async def request(self, method, params=None, *, timeout=30):
        params = params or {}
        if method == "thread/compact/start":
            # The agent keeps its own context short. A summary Tako asks for is done as soon as it is asked.
            turn = str(uuid.uuid4())
            self.emit(params.get("threadId"), "turn/started", turn={"id": turn})
            self.emit(params.get("threadId"), "turn/completed", turn={"id": turn, "error": None})
            return {}
        # Words for a running turn (`turn/steer`) have nowhere to go in ACP: they wait for a turn of their own.
        raise RuntimeErrorCode("unsupported")

    async def interrupt(self, thread_id, turn_id):
        agent, turn = self.session_agent.get(thread_id), self.turns.get(thread_id)
        if not turn or turn["id"] != turn_id:
            return {}
        if not turn["sent"]:
            turn["cancelled"] = True
        elif agent and not agent.dead:
            # ACP cancels a session, so a queued cancellation must never catch the next turn.
            with contextlib.suppress(RuntimeErrorCode, _Cancelled):
                await agent.send({"method": "session/cancel", "params": {"sessionId": thread_id}},
                                 before_write=lambda: self._current_turn(agent, thread_id, turn_id))
        return {}

    async def let_go(self, thread_id):
        """A thread is done: the agent forgets it, and its record of the session goes too if it can say so."""
        agent = self.session_agent.pop(thread_id, None)
        for token, session in list(self.tokens.items()):
            if session == thread_id:
                self.tokens.pop(token, None)
                self.tools_of.pop(token, None)
        self._accepted.pop(thread_id, None)
        if agent and not agent.dead:
            agent.sessions.discard(thread_id)
            sessions = agent.capabilities.get("sessionCapabilities") or {}
            for method in ("session/delete", "session/close"):
                if method.split("/")[1] in sessions:
                    with contextlib.suppress(RuntimeErrorCode, AgentFailed):
                        await agent.request(method, {"sessionId": thread_id}, timeout=15)
                    break
        self._events.pop(thread_id, None)
        self._event_failures.pop(thread_id, None)

    def give_up(self, thread_id):
        self._event_failures[thread_id] = "given_up"
        self._events[thread_id].clear()
        self.later(self._wake())

    async def event(self, thread_id, *, timeout=120):
        async def take():
            async with self._changed:
                while not self._events[thread_id]:
                    if thread_id in self._event_failures:
                        raise RuntimeErrorCode(self._event_failures[thread_id])
                    if self.closed:
                        raise RuntimeErrorCode(self.failure or "runtime_disconnected")
                    await self._changed.wait()
                return self._events[thread_id].popleft()
        return await asyncio.wait_for(take(), timeout)

    def discard_temporary_socket(self):
        # Also used by the server just before os._exit, when finalizers won't run.
        if self.socket_dir:
            self.socket_dir.cleanup()

    async def _close_tools(self):
        try:
            if self.server:
                self.server.close()
                with contextlib.suppress(Exception):
                    await self.server.wait_closed()
        finally:
            if self.server:
                self.server = None
                with contextlib.suppress(OSError):
                    self.socket_path.unlink()
            self.discard_temporary_socket()
            self.socket_path, self.socket_dir = SOCKET, None

    async def close(self):
        self.closed = True
        try:
            for agent in list(self.agents.values()):
                await agent.close()
        finally:
            await self._close_tools()
        self.agents.clear()
        for task in list(self._workers):
            task.cancel()
        with contextlib.suppress(OSError):
            await asyncio.to_thread(clear_records, self.found)
        await self._wake()

    # ---- what the agent says ----
    async def update(self, params):
        thread, update = params.get("sessionId"), params.get("update") or {}
        kind = update.get("sessionUpdate")
        turn = self.turns.get(thread)
        if not turn:
            return
        if kind == "agent_message_chunk" and (update.get("content") or {}).get("type") == "text":
            delta = update["content"].get("text") or ""
            turn["text"] += delta
            self.emit(thread, "item/agentMessage/delta", turnId=turn["id"], delta=delta)
        elif kind == "tool_call":
            # Tako's own tools say themselves where they arrive (`_call`); the agent's web search is shown as Codex shows one.
            name = _tool_name(update)
            if name in KEPT or "search" in str(update.get("kind") or "").lower():
                query = (update.get("rawInput") or {}).get("query") or update.get("title") or ""
                self.emit(thread, "item/started", turnId=turn["id"], item={"type": "webSearch", "id": update.get("toolCallId"), "query": str(query)})
            elif looked_up(name):  # a lookup of the owner's shows as Codex shows an MCP call
                self.emit(thread, "item/started", turnId=turn["id"], item={"type": "mcpToolCall", "id": update.get("toolCallId"),
                                                                           "server": looked_up(name), "tool": name.split("__")[-1]})
        elif kind == "usage_update" and update.get("used"):
            if isinstance(update.get("cost"), dict) and update["cost"].get("amount") is not None:
                turn["cost"] = update["cost"]["amount"]  # what the same turn would cost on the API, the only measure Claude Code gives
            turn["used"] = update["used"]
            windows = ((update.get("_meta") or {}).get("_claude/rateLimit") or {}).get("unifiedWindows") or {}
            if windows:  # how much of the plan's own limits is used, as Claude Code is told it: numbers only
                turn["limits"] = {name: (value or {}).get("utilization") for name, value in windows.items() if isinstance(value, dict)}
            self.emit(thread, "thread/tokenUsage/updated", turnId=turn["id"], tokenUsage={"last": {"inputTokens": update["used"]}, "total": {"totalTokens": update["used"]}})

    def permission(self, params):
        """Its own tools are off; if one still asks, it is refused. Tako's tools decide inside themselves, so they are let through."""
        name = _tool_name(params.get("toolCall") or {})
        options = params.get("options") or []
        if ours(name):
            pick = next((o for o in options if o.get("kind") == "allow_once"), None) or next((o for o in options if o.get("kind", "").startswith("allow")), None)
        else:
            pick = next((o for o in options if o.get("kind", "").startswith("reject")), None)
        return {"outcome": {"outcome": "selected", "optionId": pick["optionId"]}} if pick else {"outcome": {"outcome": "cancelled"}}

    async def lost(self, agent):
        """The process went away: whoever waits on one of its threads hears so, and a brain without its process starts again."""
        self.last_gone = agent
        for session in list(agent.sessions):
            self._event_failures[session] = "runtime_disconnected"
            self.turns.pop(session, None)
            self.cost_so_far.pop(session, None)
        # Only threads it held are lost with it; one that went while starting had none, and is started again where it was asked for.
        if agent.sessions and any(key[1] and value is agent for key, value in self.agents.items()):
            self.closed, self.failure = True, "runtime_disconnected"
        await self._wake()

    # ---- what the tools need ----
    def turn_context(self, thread):
        return self.turns.get(thread) or {}

    def accepted(self, thread):
        return self._accepted[thread]

    async def ask_owner(self, method, params):
        try:
            return ((await self.on_request(method, params)) or {}).get("decision")
        except Exception:
            return "decline"  # Never a yes when nobody could be asked.

    def emit(self, thread, method, **params):
        if not thread:
            return
        turn = self.turns.get(thread)
        if method == "item/started" and turn and turn["text"].strip():
            # What it said before a step is an aside, as Codex keeps it: only the words after the last step are the answer.
            aside, turn["text"] = turn["text"], ""
            self._events[thread].append({"method": "item/completed", "params": {"threadId": thread, "turnId": turn["id"], "item": {
                "type": "agentMessage", "id": str(uuid.uuid4()), "text": aside, "phase": "commentary"}}})
        self._events[thread].append({"method": method, "params": {"threadId": thread, **params}})
        self.later(self._wake())

    async def _wake(self):
        async with self._changed:
            self._changed.notify_all()

    def later(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self._workers.add(task)
        task.add_done_callback(self._workers.discard)
        return task

    async def _call(self, thread, name, args):
        turn = (self.turns.get(thread) or {}).get("id")
        if name in codex_tools.NAMES:
            text, ok = await codex_tools.run(self, thread, turn, name, args)
            return {"content": [{"type": "text", "text": text}], "isError": not ok}
        item = str(uuid.uuid4())
        self.emit(thread, "item/started", turnId=turn, item={"type": "dynamicToolCall", "id": item, "tool": name, "arguments": args})
        try:
            result = await self.on_request("item/tool/call", {"threadId": thread, "turnId": turn, "callId": item, "tool": name, "arguments": args})
        except Exception:
            result = {"success": False, "contentItems": [{"type": "inputText", "text": "这个工具这次没有回应。"}]}
        self.emit(thread, "item/completed", turnId=turn, item={"type": "dynamicToolCall", "id": item, "tool": name})
        return mcp_content(result)

    async def _serve_tools(self, reader, writer):
        """`tako_mcp.py` asking, one question a connection: which tools this session has, or a call. Only a session's own token gets an answer."""
        try:
            asked = json.loads(await reader.readline())
            token = str(asked.get("token") or "")
            thread = self.tokens.get(token)
            if asked.get("op") == "list" and token in self.tools_of:
                answer = {"tools": self.tools_of[token]}
            elif not thread:
                answer = {"error": "这个会话没有工具。"}
            else:
                answer = await self._call(thread, str(asked.get("tool") or ""), asked.get("arguments") or {})
            writer.write(json.dumps(answer, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
        except (OSError, ValueError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


def install_claude():
    """For an owner who wants Claude Code as the brain on this Mac: the adapter, in Tako's own folder. Nothing else is installed."""
    CLAUDE_ACP_FOLDER.mkdir(parents=True, exist_ok=True)
    npm = shutil.which("npm") or "/opt/homebrew/bin/npm"
    subprocess.run([npm, "install", "--prefix", str(CLAUDE_ACP_FOLDER), "--omit=optional", "--no-fund", "--no-audit", CLAUDE_ACP_PACKAGE], check=True)


def brain_runtime(on_request):
    """The runtime and every standing thread are bound to one committed choice."""
    revision = brain.revision()
    runtime = _runtime(on_request)
    runtime.choice = revision
    return runtime


def _runtime(on_request):
    found = current()
    if selection_problem():
        # A blocked choice still has a closed runtime. Warm-up and non-panel callers cannot fall through to Codex.
        return AcpRuntime({"id": "blocked", "name": "原来的 AI"}, on_request=on_request)
    if found and desktop_ai.matches(found):
        return desktop_ai.Runtime(getattr(on_request, "__self__", None), brain.current())
    if found:
        return AcpRuntime(found, on_request=on_request)
    from first_run import find_codex
    from codex_runtime import CodexRuntime
    return CodexRuntime(find_codex() or "codex", on_request=on_request)


if __name__ == "__main__" and sys.argv[1:] == ["install-claude"]:
    install_claude()
