"""The connection to the local Codex app-server: JSON lines over stdio.

No credential files are read, no provider fallback is selected (a key the owner gave goes in as `provider.py` says), and reconnecting
never replays turns. What the server asks of us goes to `on_request`.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
from collections import defaultdict, deque
from typing import Awaitable, Callable

import brain
import provider
from settings import CONFIG, RUNTIME

CODEX_STATE = RUNTIME / "codex-state"


class RuntimeErrorCode(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def fresh_codex_state(executable: str):
    """Codex logs every tool result, whole screenshots included, to a database beside its state, whatever RUST_LOG says.
    Threads here are ephemeral and need none of that state, so this server gets a new one of its own whose log keeps no rows.
    An empty Codex home builds it, or Codex would first copy the first words of every past session into it, for minutes."""
    shutil.rmtree(CODEX_STATE, ignore_errors=True)
    CODEX_STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory() as empty, contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run([executable, "app-server", "--listen", "stdio://"], input=b"", capture_output=True, timeout=30,
                       env={**brain.client_env(), "CODEX_HOME": empty, "CODEX_SQLITE_HOME": str(CODEX_STATE)})
    for log in CODEX_STATE.glob("logs_*.sqlite"):
        with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(log)) as db, db:
            db.execute("DELETE FROM logs")
            if not CONFIG.get("keep_codex_log"):
                db.execute("CREATE TRIGGER keep_nothing BEFORE INSERT ON logs BEGIN SELECT RAISE(IGNORE); END")


class CodexRuntime:
    def __init__(self, executable: str = "codex", *, on_request: Callable[[str, dict], Awaitable[dict]] | None = None):
        self.executable = executable
        self.on_request = on_request
        self.process = None
        self.chatgpt = None  # True only for a confirmed ChatGPT login. Custom providers use their own key.
        self.provider_id = ""
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._events: dict[str, deque] = defaultdict(deque)
        self._event_failures: dict[str, str] = {}
        self._changed = asyncio.Condition()
        self._write_lock = asyncio.Lock()
        self._workers: set[asyncio.Task] = set()
        self._reader = None
        self._stderr = None
        self.closed = True
        self.failure: str | None = None
        self.uncertain_starts: set[str] = set()

    async def start(self):
        if self.process is not None:
            raise RuntimeErrorCode("already_started")
        await asyncio.to_thread(fresh_codex_state, self.executable)
        own_key = provider.current()  # A key of the owner's own instead of a ChatGPT login: read again on every start, the panel may just have saved one.
        if own_key is not None and not own_key["key"]:
            raise RuntimeErrorCode("unauthorized")
        if own_key is None and brain.current().get("kind") != "codex":
            raise RuntimeErrorCode("account_changed")
        self.provider_id = "tako" if own_key else "openai"
        args = provider.codex_args(own_key) if own_key else ["-c", 'model_provider="openai"']
        self.process = await asyncio.create_subprocess_exec(
            self.executable, "app-server", "--listen", "stdio://", *args,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024,
            env={**brain.client_env(), "CODEX_SQLITE_HOME": str(CODEX_STATE), **provider.codex_env(own_key)})
        self.closed = False
        self._reader = asyncio.create_task(self._read())
        self._stderr = asyncio.create_task(self._drain_stderr())
        try:
            # Dynamic tools still count as experimental in the server.
            result = await self.request("initialize", {"clientInfo": {"name": "tako", "title": "Tako", "version": "0.1.0"}, "capabilities": {"experimentalApi": True}})
            await self._send({"method": "initialized", "params": {}})
            if self.provider_id == "openai":
                await self._confirm_chatgpt()
            return result
        except BaseException:
            await self.close()
            raise

    async def _confirm_chatgpt(self):
        """Read only the auth type; never request a refresh, token or account change."""
        try:
            status = await self.request("account/read", {"refreshToken": False}, timeout=10)
        except RuntimeErrorCode as exc:
            if exc.code != "rpc_error_-32601":
                raise
            # Older app servers may not implement account/read. Only the same binary's explicit status counts.
            from first_run import chatgpt_status
            confirmed, _ = await asyncio.to_thread(chatgpt_status, self.executable)
        else:
            account = status.get("account") if isinstance(status, dict) else None
            confirmed = (isinstance(account, dict) and account.get("type") == "chatgpt"
                         and status.get("requiresOpenaiAuth") is not False)
        if not confirmed or self.chatgpt is False:
            self.chatgpt = False
            raise RuntimeErrorCode("unauthorized")
        self.chatgpt = True

    async def _drain_stderr(self):
        # Diagnostic output may contain paths/context; drain without persisting.
        while await self.process.stderr.read(8192):
            pass

    async def _send(self, message):
        if self.closed:
            raise RuntimeErrorCode(self.failure or "runtime_closed")
        async with self._write_lock:
            self.process.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
            try:
                await self.process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise RuntimeErrorCode("runtime_disconnected") from exc

    async def request(self, method: str, params: dict | None = None, *, timeout: float = 30):
        if self.provider_id == "openai" and method in ("thread/start", "thread/resume", "turn/start", "turn/steer") and self.chatgpt is not True:
            raise RuntimeErrorCode("unauthorized")
        self._next_id += 1
        request_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._send({"id": request_id, "method": method, "params": params or {}})
            return await asyncio.wait_for(future, timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
            # A lost response is not evidence that the server did nothing.
            # Keep the thread blocked against another start in this connection;
            # callers must report interruption, never replay the prompt.
            if method == "turn/start" and params and params.get("threadId"):
                self.uncertain_starts.add(params["threadId"])
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise RuntimeErrorCode("rpc_outcome_unknown") from exc
        finally:
            self._pending.pop(request_id, None)

    async def _answer(self, message):
        try:
            if self.on_request is None:
                raise RuntimeErrorCode("approval_ui_unavailable")
            params = dict(message.get("params", {}))
            params["_serverRequestId"] = message["id"]
            result = await self.on_request(message["method"], params)
            await self._send({"id": message["id"], "result": result})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Never silently grant permissions when no approval UI is attached.
            with contextlib.suppress(Exception):
                await self._send({"id": message["id"], "error": {
                    "code": -32000, "message": exc.code if isinstance(exc, RuntimeErrorCode) else "approval_ui_unavailable"}})

    async def _read(self):
        try:
            while line := await self.process.stdout.readline():
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("invalid_message")
                if "method" in message and "id" in message:
                    task = asyncio.create_task(self._answer(message))
                    self._workers.add(task)
                    task.add_done_callback(self._workers.discard)
                elif "id" in message:
                    future = self._pending.get(message["id"])
                    if future is not None and not future.done():
                        if "error" in message:
                            error = message["error"]
                            detail = str(error.get("message", "")).lower()
                            missing_thread = "thread" in detail and ("not found" in detail or "no such thread" in detail)
                            future.set_exception(RuntimeErrorCode("thread_not_found" if missing_thread else
                                "rpc_error_" + str(error.get("code", "unknown"))))
                        else:
                            future.set_result(message.get("result"))
                else:
                    params = message.get("params", {})
                    if message.get("method") == "account/updated" and self.provider_id == "openai":
                        if params.get("authMode") != "chatgpt":
                            self.chatgpt = False
                        continue
                    thread = params.get("threadId") or (params.get("thread") or {}).get("id") or ""
                    if not thread:
                        # Global notifications have no consumer; retaining them
                        # would eventually take down every task in this runtime.
                        continue
                    async with self._changed:
                        if thread in self._event_failures:
                            continue
                        queue = self._events[thread]
                        # A slow consumer must not cause unlimited memory growth.
                        # Drop deltas first; item/completed carries the full text.
                        if len(queue) >= 2048:
                            delta = next((i for i, v in enumerate(queue)
                                          if v.get("method", "").endswith("/delta")), None)
                            if delta is None:
                                self._event_failures[thread] = "event_consumer_overflow"
                                queue.clear()
                                self._changed.notify_all()
                                continue
                            del queue[delta]
                        queue.append(message)
                        self._changed.notify_all()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.failure = exc.code if isinstance(exc, RuntimeErrorCode) else "protocol_error"
        finally:
            self.closed = True
            for future in list(self._pending.values()):
                if not future.done():
                    future.set_exception(RuntimeErrorCode(self.failure or "runtime_disconnected"))
            async with self._changed:
                self._changed.notify_all()

    async def event(self, thread_id: str, *, timeout: float = 120):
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

    async def start_thread(self, cwd: str, *, sandbox: str = "read-only", approval_policy: str = "on-request",
                           dynamic_tools: list[dict] | None = None,
                           developer_instructions: str | None = None,
                           model: str | None = None, effort: str | None = None, config: dict | None = None,
                           base_instructions: str | None = None):
        # Nothing outlives the app: threads are never written to Codex's history.
        params = {"cwd": cwd, "approvalPolicy": approval_policy,
                  "sandbox": sandbox, "ephemeral": True,
                  "config": {"features.multi_agent": False, "features.multi_agent_v2": False, **(config or {})}}
        if model is not None:
            params['model'] = model
        if effort is not None:
            params['config']['model_reasoning_effort'] = effort
        if model is not None:
            params['config']['service_tier'] = 'default'
        if dynamic_tools:
            params["dynamicTools"] = dynamic_tools
        if developer_instructions:
            params["developerInstructions"] = developer_instructions
        if base_instructions is not None:
            params["baseInstructions"] = base_instructions
        result = await self.request("thread/start", params)
        reported = (result.get("thread") or {}).get("modelProvider") or result.get("modelProvider")
        if reported and reported != self.provider_id:
            raise RuntimeErrorCode("account_changed")
        return result

    async def start_turn(self, thread_id: str, text: str, *, execution_directory: str | None = None, writable: list[str] | None = None,
                         images: list[str] | None = None, approval_policy: str = "never", network: bool = True):
        if thread_id in self.uncertain_starts:
            raise RuntimeErrorCode("turn_start_requires_reconciliation")
        content = [{"type": "text", "text": text}] + [{"type": "localImage", "path": path} for path in images or []]
        params = {"threadId": thread_id, "input": content, "approvalPolicy": approval_policy,
                  "sandboxPolicy": {"type": "readOnly", "networkAccess": network}}
        if execution_directory:
            # With a folder of its own, a turn may write there and wherever the owner pointed it, and nowhere else without asking.
            params.update(cwd=execution_directory, sandboxPolicy={"type": "workspaceWrite", "writableRoots": [execution_directory, *(writable or [])], "networkAccess": True})
        return await self.request("turn/start", params)

    async def interrupt(self, thread_id: str, turn_id: str):
        return await self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})

    async def let_go(self, thread_id: str):
        """A throwaway thread is done: the server may unload it, and its events stop being kept."""
        with contextlib.suppress(RuntimeErrorCode):
            await self.request("thread/unsubscribe", {"threadId": thread_id})
        self._events.pop(thread_id, None)
        self._event_failures.pop(thread_id, None)

    def give_up(self, thread_id: str):
        """Whoever is waiting on this thread stops waiting; the process and its other threads go on."""
        self._event_failures[thread_id] = "given_up"
        self._events[thread_id].clear()
        async def wake():
            async with self._changed:
                self._changed.notify_all()
        asyncio.get_running_loop().create_task(wake())

    async def close(self):
        if self.process is None:
            return
        if self.process.returncode is None:
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 5)
            except asyncio.TimeoutError:
                self.process.terminate()
                try:
                    await asyncio.wait_for(self.process.wait(), 3)
                except asyncio.TimeoutError:
                    self.process.kill()
                    await self.process.wait()
        for task in [self._reader, self._stderr, *self._workers]:
            if task is not None:
                task.cancel()
        await asyncio.gather(*(t for t in [self._reader, self._stderr, *self._workers]
                               if t is not None), return_exceptions=True)
        self.closed = True
