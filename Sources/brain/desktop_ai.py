"""A text-only connection to the owner's selected desktop assistant.

The panel commits one opaque profile after a successful local check. The native
side alone can see the app. No token, conversation title, window, transcript,
tool, attachment or other provider is accepted by this interface.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import sys
import time
from pathlib import Path

import brain
from codex_runtime import CodexRuntime, RuntimeErrorCode

PROVIDER = "qwenwork"
PROFILE = "client"
SEAL = re.compile("[a-f0-9]{64}")
MAX_TEXT = 32000
MESSAGES = {
    "missing": "没找到千问办公桌面版。安装后点「重新扫描」。",
    "closed": "请打开千问办公，登录后回到 Tako。无需单独登录其他应用。",
    "signed_out": "请在千问办公里登录，再回到 Tako。原来的账号会保留。",
    "permission": "需要允许 Tako 使用辅助功能，才能连接千问办公。",
    "identity": "没能确认千问办公的应用签名。请使用官方桌面版。",
    "changed": "千问办公的账号或组织变了。请在模型设置里重新选择千问办公。",
    "draft": "千问办公里有未发的内容。请保留或处理好草稿，再试一次。",
    "busy": "千问办公还有任务在进行。请等它结束再试。",
    "foreground": "你正在使用千问办公。回到原来的窗口，再从 Tako 提问。",
    "ambiguous": "没能确定是哪个千问办公窗口。请只保留一个任务窗口。",
    "incompatible": "暂时认不出这个版本的千问办公。请在千问办公打开「新任务」后再试。",
    "interrupted": "千问办公的窗口或输入内容变了，已停下。请检查草稿。",
    "expired": "千问办公已切到别的任务。为避免串话，这次没有提交。请重新提问。",
    "explicit_only": "千问办公只接收你在面板输入的文字。文件、截图和窗口内容没有发送。",
    "too_long": "这段文字太长，请分成几段再试。",
    "action_required": "千问办公需要你确认下一步。Tako 没有代你授权，请在原任务里查看。",
    "quota": "千问办公提示额度不足，请检查当前账号的剩余额度。",
    "uncertain": "千问办公可能已收到任务，请先查看原任务。Tako 没有重复提交。",
    "timeout": "等待千问办公超时，请先查看原任务。Tako 没有重复提交。",
    "no_text": "千问办公已结束，但没读到文字结果。请在原任务里查看。",
    "unavailable": "暂时没能确认千问办公的状态，请打开客户端后再试。",
}


def installed():
    """Hints for discovery only. Actual identity and capabilities are checked by the native client."""
    if os.environ.get("TAKO_HOME"):
        return False
    if sys.platform == "darwin":
        return any((root / app / "Contents/Info.plist").is_file()
                   for root in (Path("/Applications"), Path.home() / "Applications")
                   for app in ("QwenWorkCN.app", "千问办公.app"))
    if sys.platform != "win32":
        return False
    for key in ("LOCALAPPDATA", "ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if not os.environ.get(key):
            continue
        root = Path(os.environ[key])
        for folder in ("QwenWorkCN", "QwenWork", "千问办公", "Programs/QwenWorkCN", "Programs/千问办公"):
            if any((root / folder / file).is_file() for file in ("QwenWorkCN.exe", "千问办公.exe")):
                return True
    # Custom destinations can also register a display name. Never execute an uninstall command.
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        with contextlib.suppress(OSError):
            with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Uninstall") as entries:
                for i in range(min(winreg.QueryInfoKey(entries)[0], 1024)):
                    with contextlib.suppress(OSError):
                        with winreg.OpenKey(entries, winreg.EnumKey(entries, i)) as entry:
                            if winreg.QueryValueEx(entry, "DisplayName")[0] in ("千问办公", "QwenWorkCN"):
                                return True
    return False


def matches(found):
    return found.get("agent", found.get("id")) == PROVIDER and found.get("profile") == PROFILE


def bound(found):
    return matches(found) and all(isinstance(found.get(k), str) and SEAL.fullmatch(found[k])
                                  for k in ("salt", "account"))


def _reason(reply):
    status = reply.get("status")
    return status if isinstance(status, str) and status in MESSAGES else "unavailable"


def open_client(companion):
    """Only the user's Connect action can ask the shell to open a verified app."""
    if os.environ.get("TAKO_HOME"):
        return
    try:
        companion.submit(companion.native("desktopAI", operation="open", provider=PROVIDER,
                                           salt=secrets.token_hex(32), timeout=6, until=time.time() + 5)).result(timeout=7)
    except (OSError, RuntimeError, TimeoutError, asyncio.CancelledError):
        pass


def check(companion, saved=None):
    """Called on a setup worker. No launch, write or model request. Discard labels before returning."""
    if saved is not None and not bound(saved):
        return {}, "changed", MESSAGES["changed"]
    salt = saved["salt"] if saved else secrets.token_hex(32)
    if not getattr(companion, "native", None) or not getattr(companion, "submit", None):
        return {}, "unavailable", MESSAGES["unavailable"]
    try:
        reply = companion.submit(companion.native("desktopAI", operation="probe", provider=PROVIDER,
                                                   salt=salt, timeout=5, until=time.time() + 4.8)).result(timeout=6)
    except (OSError, RuntimeError, TimeoutError, asyncio.CancelledError):
        reply = {}
    if not isinstance(reply, dict):
        reply = {}
    account = reply.get("account")
    if reply.get("status") == "ready" and isinstance(account, str) and SEAL.fullmatch(account):
        if saved and not secrets.compare_digest(saved["account"], account):
            return {}, "changed", MESSAGES["changed"]
        return {"profile": PROFILE, "salt": salt, "account": account}, "ready", ""
    reason = _reason(reply)
    return {}, reason, MESSAGES[reason]


async def confirm(companion, token, phase):
    """One local acknowledgement immediately before each irreversible step."""
    runtime = getattr(companion, "runtime", None)
    return isinstance(runtime, Runtime) and runtime.confirm(token, phase)


class Runtime(CodexRuntime):
    """Use only the shared event queue. Never start Codex or hand text to an ACP process."""
    poll = .65
    patience = 780

    def __init__(self, companion, saved):
        super().__init__("", on_request=None)
        self.companion = companion
        self.saved = saved
        self.threads = {}
        self.pending = None
        self.choice = brain.revision()

    async def start(self):
        if not bound(self.saved) or self.companion is None or not self._selected():
            raise RuntimeErrorCode("desktop_changed")
        self.closed = False
        return {}

    def _selected(self):
        return self.choice == brain.revision() and brain.current() == self.saved

    async def request(self, method, params=None, *, timeout=30):
        raise RuntimeErrorCode("desktop_explicit_only")

    async def start_thread(self, cwd, *, owner_input=False, **options):
        if self.closed or not owner_input or options or cwd:
            raise RuntimeErrorCode("desktop_explicit_only")
        thread = secrets.token_hex(16)
        self.threads[thread] = {"session": "", "turn": None, "stop": False}
        return {"thread": {"id": thread}}

    async def _emit(self, thread, method, **params):
        async with self._changed:
            if thread in self.threads:
                self._events[thread].append({"method": method, "params": {"threadId": thread, **params}})
                self._changed.notify_all()

    async def start_turn(self, thread_id, text, *, owner_input=False, **options):
        if self.closed or not owner_input or options or not isinstance(text, str) or not text.strip() or "\0" in text:
            raise RuntimeErrorCode("desktop_explicit_only")
        if len(text.encode("utf-16-le")) > MAX_TEXT * 2:
            raise RuntimeErrorCode("desktop_too_long")
        state = self.threads.get(thread_id)
        if not state or state["stop"]:
            raise RuntimeErrorCode("desktop_expired")
        if not self._selected():
            raise RuntimeErrorCode("desktop_changed")
        if self.pending or state["turn"]:
            raise RuntimeErrorCode("desktop_busy")
        turn = secrets.token_hex(16)
        state.update(turn=turn, gate=secrets.token_hex(32), phase="prepare", deadline=time.monotonic() + 11)
        self.pending = state
        await self._emit(thread_id, "turn/started", turn={"id": turn, "status": "inProgress"})
        task = asyncio.create_task(self._complete(thread_id, turn, text, state))
        self._workers.add(task)
        task.add_done_callback(self._workers.discard)
        return {"turn": {"id": turn, "status": "inProgress"}}

    def confirm(self, token, phase):
        state = self.pending
        if (not state or state["stop"] or self.closed or not isinstance(token, str)
                or not token.isascii() or not secrets.compare_digest(token, state["gate"])
                or state["phase"] != phase or phase not in ("prepare", "write", "commit")
                or time.monotonic() >= state["deadline"] or not self._selected()):
            return False
        state["phase"] = {"prepare": "write", "write": "commit", "commit": "sent"}[phase]
        return True

    async def _complete(self, thread, turn, text, state):
        error, result = None, "completed"
        args = {"provider": PROVIDER, "turn": turn, "salt": self.saved["salt"], "account": self.saved["account"]}
        try:
            if state["stop"] or self.closed:
                return
            # One submission, including when a native reply is lost. Only reads may repeat.
            ack = await self.companion.native("desktopAI", operation="submit", gate=state["gate"],
                                               session=state["session"], text=text, timeout=12, until=time.time() + 11, **args)
            if state["stop"] or self.closed:
                return
            if state["phase"] != "sent" or ack.get("status") != "accepted" or ack.get("turn") != turn:
                reason = "uncertain" if state["phase"] == "sent" else _reason(ack)
                raise RuntimeErrorCode("desktop_" + reason)
            deadline, last = time.monotonic() + self.patience, None
            while not state["stop"] and time.monotonic() < deadline:
                await asyncio.sleep(self.poll)
                if state["stop"] or self.closed:
                    return
                if not self._selected():
                    raise RuntimeErrorCode("desktop_uncertain")
                reply = await self.companion.native("desktopAI", operation="read", timeout=6, until=time.time() + 5.7, **args)
                if reply.get("turn") != turn:
                    raise RuntimeErrorCode("desktop_uncertain")
                status = reply.get("status")
                if status == "running":
                    last = None
                    continue
                if status != "completed":
                    reason = _reason(reply)
                    if reason not in ("action_required", "quota", "no_text"):
                        reason = "uncertain"
                    raise RuntimeErrorCode("desktop_" + reason)
                answer, session = reply.get("text"), reply.get("session")
                if (not isinstance(answer, str) or not answer.strip() or len(answer) > 500000
                        or not isinstance(session, str) or not SEAL.fullmatch(session)):
                    raise RuntimeErrorCode("desktop_no_text")
                if last != (answer, session):
                    last = answer, session
                    continue
                if state["stop"] or self.closed:
                    return
                if not self._selected():
                    raise RuntimeErrorCode("desktop_uncertain")
                state["session"] = session
                await self._emit(thread, "item/completed", turnId=turn,
                                 item={"type": "agentMessage", "id": turn, "text": answer})
                break
            else:
                raise RuntimeErrorCode("desktop_timeout")
        except Exception as exc:
            code = exc.code if isinstance(exc, RuntimeErrorCode) else (
                "desktop_uncertain" if state["phase"] == "sent" else "desktop_unavailable")
            error = {"codexErrorInfo": code, "message": ""}
        finally:
            if state["stop"] or self.closed:
                result, error = "interrupted", None
            state["turn"] = None
            if error:
                state["stop"] = True
            if self.pending is state:
                self.pending = None
            await self._emit(thread, "turn/completed", turn={"id": turn, "status": "failed" if error else result, "error": error})

    async def interrupt(self, thread_id, turn_id):
        state = self.threads.get(thread_id)
        if state and state["turn"] == turn_id:
            state["stop"] = True

    async def let_go(self, thread_id):
        state = self.threads.pop(thread_id, None)
        if state:
            state["stop"] = True
        self._events.pop(thread_id, None)
        self._event_failures.pop(thread_id, None)

    async def close(self):
        self.closed = True
        for thread in list(self.threads):
            await self.let_go(thread)
        async with self._changed:
            self._changed.notify_all()
