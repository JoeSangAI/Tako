"""What the model can reach for: the tools, the cards that wait for the owner, and the bridge to the app, the only process with the permissions."""
from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import chats
import feedback as fb
import webfill
import wechat_reader as reader
from back_watch import BackWatch
from chats import render
from guards import LOCAL_NAMES, SCRIPTABLE, clipboard_workaround, clipped, full_chat_name, lasting_command, normalized, overwritten_paths, plain_command, same_chat, risky_script, unsafe_script, workbench_packet
from outputs import back_up, change_problem, file_in_title, file_pictures, output_roots, replace_file
from file_access import protected_denial
from entrusted import display_time
from memory_engine import EngineError
from prompts import STEP_NAMES
from settings import CONFIG, DINGTALK, HAS_WECHAT, conversation_key, MEMORY_ENGINE, OWNER, WECHAT, WORKBENCH, WORKBENCH_CARDS, ZONE, local_today, note_metric

FEEDBACK_KINDS = {"bug": "出了问题", "rough": "不好用", "wish": "想用的场景"}
COMING_BACK_SECONDS = 1800  # How long the last step of a job waits for the owner to come back to its window.
OWNER_WENT_SECONDS = 3  # A window coming to the front this soon after the owner's own click or key is them going there.
LATE = "这一轮开始后才交来的文件"  # why a card asks: the turn was already running when the owner handed it over (Hands._late)
PLACE_STILL_SECONDS = 3   # a queued hand-over goes in only after the owner's hands have rested this long
BORROW_STILL_SECONDS = 5  # The app the owner named comes to the front only after their hands have rested this long.
RESUME_WAIT_SECONDS = 18  # A picked-up step waits this long for the owner's hand to rest before it is short again.
PICK_UPS = 2  # Turns a step that needs the window in front may start by itself before it stops asking the model.

# The panel only waits for a passive movement to end. It never takes the
# front back, clicks again or replays an inconclusive clipboard operation.
PANEL_WAIT = {
    "hand_moving": "鼠标还在移动，未粘贴。停稳后再点填入。",
    "not_front": "微信不在前台，未粘贴。回到原聊天后再点填入。",
    "sibling": "当前是另一个微信窗口，未粘贴。请回到原聊天。",
    "covered": "微信窗口被遮挡，未粘贴。请先收起遮挡的窗口。",
    "interrupted": "检测到新的操作，未粘贴。请确认聊天后再试。",
    "focus": "输入框还没就绪，未粘贴。请点一下微信输入框。",
}


def _wechat_stage(result):
    if result.get("noAnswer"):
        return "timeout"
    if result.get("ok"):
        return "verified"
    stage = result.get("stage") or result.get("why")
    if isinstance(stage, str) and stage in fb.FILL_STAGES and stage != "verified":
        return stage
    if result.get("attempted") or result.get("unverified"):
        return "uncertain"
    return "window" if result.get("targetChanged") else "other"


def _count_handover(feedback, source, result, shape, elapsed, native=None, waits=0):
    if not getattr(feedback, "handover", None):
        return
    stage = _wechat_stage(result)
    if result.get("unverified") or result.get("attempted") and not result.get("ok"):
        outcome = "uncertain"
    elif result.get("ok"):
        outcome = "verified"
    elif result.get("needsFront") and source == "task":
        outcome = "queued"
    elif stage in ("duplicate", "cancelled"):
        outcome = stage
    else:
        outcome = "stopped"
    feedback.handover(source, stage, outcome, shape, elapsed, native=native, waits=waits,
                      client=result.get("clientSeries"), method=result.get("editorPath"))


def _shape(text, files):
    return ("mixed" if text else "files") if files else "text"


GENERIC_APP_WORDS = {"microsoft", "google", "apple", "office", "app", "the"}


def named_app(words, app):
    """Whether the owner's words name this app: its name, or a distinctive word of it ("Keynote", "WPS" for "WPS Office")."""
    words, app = str(words or "").lower(), str(app or "").strip().lower()
    if not app:
        return False
    if app in words:
        return True
    return any(len(part) >= 3 and part not in GENERIC_APP_WORDS and part in words for part in app.split())

class Hands:
    desk_wake = None  # Only set while the optional desk is in use.

    def _back_observer(self):
        if not hasattr(self, "_back_watch"):
            self._back_watch = BackWatch(self.native)
        return self._back_watch

    async def on_server_request(self, method, params):
        # A throwaway thread is never on this list, so it has no tools and can ask for nothing. If it ever tried, no running job answers for it.
        job = self.on_thread.get(params.get("threadId"))
        if method == "item/tool/call":
            if not job:
                return self._reply("这个线程没有工具。", ok=False)
            result = await self._tool(params.get("tool"), params.get("arguments") or {}, job)
            self._weigh(job, sum(len(item.get("imageUrl") or "") for item in result.get("contentItems") or []))
            # A failure says which kind it was, in one fixed word: the reason itself never leaves (docs/PRIVACY.md).
            reason = ((result.get("contentItems") or [{}])[0]).get("text")
            tool = params.get("tool")
            if not isinstance(tool, str) or tool not in STEP_NAMES:
                tool = "other"
            self.feedback.count(f"tool.{tool}" if result.get("success") else f"tool_failed.{tool}.{fb.failure_kind(reason)}")
            return result
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            if not job:
                return {"decision": "decline"}
            # The owner is asked only about what can't be taken back.
            if method == "item/fileChange/requestApproval":
                await asyncio.sleep(0.1)  # the item's own start event carries the paths
                paths = [str(path) for path in job.changing.get(params.get("itemId")) or [] if path]
                late = self._late(job, paths)
                if paths and not late and await asyncio.to_thread(self._backed_up, paths):
                    job.touched.update(path for path in paths if not any(Path(path).resolve().is_relative_to(root.resolve()) for root in output_roots()))
                    note_metric(kind="approval", by="itself", what="file")
                    return {"decision": "accept"}  # Not for the session: the next change gets its own backup.
                text = "改动文件：" + "、".join(paths) if paths else f"改动文件：{params.get('grantRoot') or '不知道改哪里'}"
                why = LATE if late else str(params.get("reason") or "")[:200]
            else:
                text = plain_command(params.get("command")) or "运行命令"
                if getattr(job, "wechat_handoff", False) and clipboard_workaround(text):
                    return {"decision": "decline"}
                # The turn's scratch folder comes first in job.writable: clearing its own renders there asks nobody.
                why = lasting_command(params.get("command") or text, job.writable[0] if job.writable else None, params.get("cwd")) or (LATE if self._late(job, [], params.get("command") or text) else "")
                if not why:
                    note_metric(kind="approval", by="itself", what="command")
                    # Writing over a file with > or tee: what was there is backed up first, and the next time asks again so it gets its own.
                    over = [path for path in overwritten_paths(params.get("command") or text, params.get("cwd")) if Path(path).is_file()]
                    if over and await asyncio.to_thread(self._backed_up, over):
                        return {"decision": "accept"}
                    return {"decision": "acceptForSession"}
            note_metric(kind="approval", by="owner", what="file" if method == "item/fileChange/requestApproval" else why)
            accepted = await self._card({"kind": "approval", "text": clipped(str(text)), "reason": why}, job)
            # Asked once: the same thing doesn't come back to the owner for the rest of this session.
            return {"decision": "acceptForSession" if accepted else "decline"}
        if method == "item/permissions/requestApproval":
            return {"permissions": {}, "scope": "turn"}
        if method == "item/tool/requestUserInput":
            return {"answers": {}}
        if method == "mcpServer/elicitation/request":
            return {"action": "decline"}
        raise RuntimeError("unsupported_server_request")

    @staticmethod
    def _late(job, paths, command=""):
        """Files the owner handed over while this turn was running (`Turns._steer`): where it may write was fixed when it started,
        so writing them is asked on the usual card rather than taken as a thing of its own."""
        if not job.late:
            return []
        command = " ".join(command) if isinstance(command, list) else str(command or "")
        return [late for late in job.late if late in command or any(os.path.realpath(path) == late or Path(path).resolve().is_relative_to(late) for path in paths)]

    @staticmethod
    def _backed_up(paths):
        """A file the owner didn't name may still be changed: what was there goes to the backups first, so it can always be had back."""
        if any(Path(path).is_dir() for path in paths):
            return False
        for path in map(Path, paths):
            if path.exists():
                back_up(path)
        return True

    async def _card(self, card, job):
        card["id"], card["job"] = secrets.token_hex(4), job
        card["future"] = self.loop.create_future()
        self.pending[card["id"]] = card
        timing = getattr(job, "timing", None)
        if timing:
            timing.change("approval", 1)
        try:
            return await card["future"]
        finally:
            if timing:
                timing.change("approval", -1)
            self.pending.pop(card["id"], None)

    def _dismiss_cards(self, job):
        for card in list(self.pending.values()):
            if card["job"] is job and not card["future"].done():
                card["future"].set_result(False)

    def decide(self, card_id, accepted):
        card = self.pending.get(card_id)
        if card and not card["future"].done():
            self.loop.call_soon_threadsafe(card["future"].set_result, accepted)

    async def fill_is_current(self, request):
        """Checked by the app just before using the pointer/clipboard, on the owning event loop."""
        mark = self.live_fills.get(request)
        future = self.waiting.get(request)
        return bool(mark and future and not future.done() and time.monotonic() < mark[0] and mark[1]())

    async def native(self, command, timeout=30, *, _current=None, **args):
        """Ask the app side to do something only it has the permissions for."""
        request = secrets.token_hex(16 if command == "fill" else 4)
        future = self.loop.create_future()
        deadline = time.monotonic() + timeout
        self.waiting[request] = future
        if command == "fill" and _current is not None:
            self.live_fills[request] = deadline, _current
        try:
            self.outbox.put({"id": request, "command": command, "expires": deadline, **{k: v for k, v in args.items() if v is not None}})
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            return {"ok": False, "noAnswer": True, "error": "TAKO 那边没有回应"}
        finally:
            self.waiting.pop(request, None)
            self.live_fills.pop(request, None)

    async def _panel_wechat(self, timeout, args):
        started = time.monotonic()
        waits = 0
        current = args.get("_current")
        while True:
            if not current or not current():
                return {"ok": False, "attempted": False, "targetChanged": True, "stage": "cancelled",
                        "waits": waits, "error": "对话或任务已变化，未粘贴。"}
            result = await self.native("fill", timeout=timeout, **args)
            if result.get("attempted") or result.get("unverified") or result.get("noAnswer"):
                return {**result, "needsFront": False, "waits": waits}
            if not result.get("needsFront"):
                return {**result, "waits": waits}
            waits += 1
            if result.get("targetChanged") or not current():
                return {"ok": False, "attempted": False, "targetChanged": True, "stage": "cancelled",
                        "waits": waits, "error": "对话或任务已变化，未粘贴。"}
            why = result.get("why")
            if (why == "hand_moving" and waits == 1 and not result.get("clicked")
                    and result.get("attempted") is False and time.monotonic() - started < 1.2):
                await asyncio.sleep(0.16)
                continue
            stage = why if why in PANEL_WAIT else "window"
            return {**result, "ok": False, "stage": stage, "attempted": False, "needsFront": False, "waits": waits,
                    "error": PANEL_WAIT.get(stage, "原微信窗口未就绪，未粘贴。")}

    async def _unless_needs_front(self, job, command, timeout=30, **args):
        """Nearly everything happens behind the owner's back. What needs the real pointer never takes it and never asks them over: the model finds another way or finishes the rest, and if they happen on that window later it goes on by itself."""
        if not job and command == "fill" and args.get("chatProof"):
            return await self._panel_wechat(timeout, args)
        began = time.time()
        while True:
            result = await self.native(command, timeout=timeout, **args)
            if job and result.get("noAnswer"):
                job.blocked.append("no_answer")
            if command == "fill" and args.get("chatProof"):
                if result.get("attempted") or result.get("unverified") or result.get("noAnswer"):
                    return {**result, "needsFront": False}
                if result.get("needsFront") and (result.get("targetChanged") or not args["_current"]()):
                    return {"ok": False, "stage": "cancelled", "error": "对话或任务已变化，未粘贴。"}
            if not result.get("needsFront"):
                return result
            # A turn that picked the step up because the window came back finds the owner's hand still on it more often than
            # not: it waits for that hand to rest, up to RESUME_WAIT_SECONDS, before calling the step short again.
            if (job and self.picked_up.get(self._conversation(job)) and result.get("why") in ("hand_moving", "not_front", "covered")
                    and result.get("bundle") != WECHAT and time.time() - began < RESUME_WAIT_SECONDS):
                await asyncio.sleep(1)
                continue
            # The one exception to never taking the front: the app the owner named in their own words this turn, once their hands
            # have rested 5 seconds; the app that was in front gets it back when the turn ends.
            if job and not job.front_lent and result.get("why") in ("not_front", "covered") and self.may_borrow_front(job, result):
                job.front_lent = True
                lent = await self.native("borrowFront", timeout=40, window=str(result.get("id") or args.get("window") or ""),
                                         bundle=result.get("bundle"), still=BORROW_STILL_SECONDS)
                if lent.get("ok"):
                    continue
            if job and job.front_lent and result.get("why") == "hand_moving":
                await self.native("giveFrontBack", timeout=5, why="owner_moved")
            if job:
                job.blocked.append(result.get("why") or "front")
                if result.get("bundle") == WECHAT and (getattr(job, "wechat_handoff", False) or self._fills(job.key)):
                    # A second action behind an already queued fill used to wake
                    # the model on arrival, racing the queue with another paste.
                    self._bridged(job, args.get("window"), WECHAT)
                    return {"ok": False, "error": "这次微信填写已有结果或在排队。以 fill_input 回执为准，勿用快捷键、脚本或剪贴板重试。"}
                job.left_for_owner = {"window": str(result.get("id") or args.get("window") or job.window_id or ""), "app": result.get("app"), "bundle": result.get("bundle")}
                # WeChat shows little to Accessibility, so a click there wants the real pointer; its own ways behind the owner's back are these two.
                if result.get("bundle") == WECHAT:
                    return {"ok": False, "error": "微信需要前台。放文字和文件用一次 fill_input，当前群省略 chat，其他对话用 fill_input 的 chat。要看对话用 read_wechat。勿用脚本、剪贴板或快捷键代填。"}
                return {"ok": False, "error": f"{result.get('error')}，先没做。不要让 {OWNER} 切窗口，也不要说在等TA。先换条路：文件、命令、脚本接口、聊天记录；换不了就把其余做完，最后说清差什么。"}
            # The owner just pressed a button on the panel: a few seconds for their hand to settle is all this takes.
            if time.time() - began > 8:
                return {"ok": False, "error": f"{result.get('error')}，这一步没有做"}
            await asyncio.sleep(0.5)

    @staticmethod
    def may_borrow_front(job, result):
        """Only a turn the owner started with their own words, only for an app those words name, never WeChat (its hand-overs queue)."""
        return bool(job.by_owner and result.get("bundle") and result.get("bundle") != WECHAT and named_app(job.owner_words, result.get("app")))

    @staticmethod
    def _conversation(job):
        return job.key

    def _say_to_owner(self, events, text, where=None):
        """In the conversation it belongs to. If the owner has another one open, there it is only a line above the panel
        that takes them back (once, gone when seen or tapped), never written into that conversation's record."""
        self.add("tako", text, events)
        if events is not self.events and where and where.get("key"):
            self.finished[where["key"]] = {k: where.get(k) for k in ("name", "window", "chat", "key")} | {"said": text}

    @staticmethod
    def _bridged(job, window, bundle=None):
        """A step left for the owner, then another way on that same window that worked (a click WeChat refused, then the hand-over queued; a drag refused, then a menu): nothing is left.
        Kept, it woke a model turn on their arrival to do again what was done, and counted as a step short."""
        left = job and job.left_for_owner
        if left and ((window and str(window) == left["window"]) or (bundle == WECHAT and left.get("bundle") == WECHAT)):
            job.left_for_owner = None

    async def _pick_up_when_back(self, job):
        key = self._conversation(job)
        window, app = job.left_for_owner["window"], job.left_for_owner.get("app") or (job.window or {}).get("app") or "那个窗口"
        self.picked_up[key] = self.picked_up.get(key, 0) + 1
        # The window was in front and the step still could not be done: asking the model again only spends money until the owner leaves.
        if self.picked_up[key] > PICK_UPS:
            self.feedback.count("job.gave_up")
            self._say_to_owner(job.events, "差的这一步在后台没走通，放下了，其余的都在上面。",
                               {"name": job.name, "window": job.goes_to, "chat": job.wechat_chat, "key": job.key})
            return
        mark = self.held[key] = {"name": job.name, "events": job.events, "key": job.key, "window": window, "chat": job.wechat_chat, "trouble": f"差一步在后台做不了。不用专门切过去，你之后用到 {app} 时我接上。"}
        deadline = time.time() + COMING_BACK_SECONDS
        observations = self._back_observer().observe(window, 2, immediate=False)
        try:
            async for seen in observations:
                if self.held.get(key) is not mark or time.time() >= deadline:
                    return
                if seen.get("error") and not seen.get("noAnswer"):  # The window has gone.
                    return
                if seen.get("ok") and self.held.get(key) is mark:
                    del self.held[key]
                    await self.turn(f"{app} 回到前台了。把刚才差的那一步做完，做完说一声。", where=(job.chat, job.events, job.window))
                    return
        finally:
            await observations.aclose()
            if self.held.get(key) is mark:
                del self.held[key]

    def _hands_on(self, job, window):
        """A job's hands on a window other than its own, doing something there; a look is not that, and the result of one belongs where it was asked.
        That window now shows the job's conversation, its line goes there, and the owner going to it brings Tako along."""
        found = str((window or {}).get("id") or "")
        if not job or found in ("", "0", job.window_id or "") or window.get("bundle") in (WECHAT, DINGTALK):
            return
        job.hands_on = {"id": found, "app": window.get("app"), "bundle": window.get("bundle")}
        if job.chat:
            self.worked[f"window:{window.get('bundle')}:{found}"] = job.chat
        if not job.following:
            job.following = True
            self._later(self._follow_hands(job))

    async def _follow_hands(self, job):
        """While it works, the owner going to the window its hands are on finds Tako there, once each time they go: put somewhere else, it stays put."""
        front_window = None
        try:
            while job in self.active:
                window = job.hands_on["id"]
                seen = await self.native("isBack", timeout=5, window=window)
                if job.hands_on["id"] != window:
                    continue  # Even "closed" only applies to the window that was probed.
                if seen.get("error") and not seen.get("noAnswer"):  # the window has gone
                    return
                front = bool(seen.get("front"))
                # Only the owner's own going there: a window that came up by itself (an app opened for the job) is no reason, and they get only the result.
                went = front and front_window != window and float(seen.get("input", 99)) < OWNER_WENT_SECONDS
                if went and job in self.active and (await self.native("followTo", timeout=5, window=window)).get("ok"):
                    await asyncio.sleep(0.4)  # the panel moves over with the goo before it opens there
                    await self.native("followDone", timeout=5)
                front_window = window if front else None
                await asyncio.sleep(1)
        finally:
            job.following = False

    @staticmethod
    def _fill_key(job, window, chat):
        """One hand-over waits per place it goes: Queue each destination independently. A new hand-over replaces the one for the same destination."""
        return ("fill", Hands._conversation(job), normalized(chat) if chat else str(window or ""))

    def _fills(self, conversation):
        return [key for key in self.held if key[0] == "fill" and key[1] == conversation]

    def _drop_fills(self, conversation, chat=None):
        """All of this conversation's hand-overs, or the one going to `chat`."""
        return [self.held.pop(key) for key in self._fills(conversation) if not chat or key[2] == normalized(chat)]

    def _hold_fill(self, key, text, files, window, chat, job, app, why=None):
        """The hand-over itself is known exactly, so no model is needed to finish it: the owner getting to that window is enough."""
        where = f"{app}「{chat}」" if chat else app
        what = "、".join(Path(f).name for f in files) or "这段话"
        mark = self.held[key] = {"id": secrets.token_hex(4), "name": job.name, "events": job.events, "key": job.key, "what": what, "where": where, "app": app, "window": window or (WECHAT if chat else None), "chat": chat or job.wechat_chat,
                                 "payload": (text, tuple(files)), "trouble": f"{what} 备好了，切到{app}就自动放进去。", "placed": asyncio.Event()}
        self._later(self._place_when_back(key, mark, text, files, window, chat, job))
        # Report the failed attempt as context. The owner can still direct a retry.
        why = why or f"{app}的输入框要用真鼠标放字"
        return {"ok": True, "message": f"还没放进去，排着：{why}。{OWNER} 到{app}、手停下时系统自己放，不用你再做什么。跟 {OWNER} 照实说“排着，切过去就放”，不要说已经放进去了。给同一个地方再调 fill_input 会换掉排着的这条，给别的人或窗口的各排各的，按顺序放；cancel:true 取消（带 chat 只取消给那个人的）。"}

    async def _place_when_back(self, key, mark, text, files, window, chat, job):
        ending = f"文件在这里：{' '.join(f'[{Path(f).name}](</{f.lstrip(chr(47))}>)' for f in files)}" if files else ""
        deadline = time.time() + COMING_BACK_SECONDS
        wechat = window == WECHAT or Hands._pinned_chat(job, window, chat) or bool(job and chat)
        queued_at = time.monotonic()
        here = False
        interrupted = 0
        try:
            while self.held.get(key) is mark:
                if time.time() > deadline:
                    if wechat:
                        await self._placed(mark, {"ok": False, "stage": "expired", "attempted": False,
                                                  "error": "等了半小时，原微信对话仍未就绪，已结束等待"}, ending)
                    else:
                        self._say_to_owner(mark["events"], f"等了半小时{mark['app']}都没到前台，{mark['what']}没放进去。{ending}", mark)
                    return
                # Their hands rest 3 seconds before anything is put in, not 1.
                seen = await self.native("isBack", timeout=5, window=window, still=PLACE_STILL_SECONDS)
                if self.held.get(key) is not mark:
                    return
                if seen.get("error") and not seen.get("noAnswer"):
                    if wechat:
                        await self._placed(mark, {"ok": False, "stage": "window", "attempted": False,
                                                  "error": "原微信窗口已关闭"}, ending)
                    else:
                        self._say_to_owner(mark["events"], f"{mark['app']}的窗口没了，{mark['what']}没放进去。{ending}", mark)
                    return
                if seen.get("front") and not here:
                    await self.native("followTo", timeout=5, window=window)
                    mark["trouble"] = f"到{mark['app']}了，鼠标停一下就放。"
                    await asyncio.sleep(0.4)  # The panel moves over with the goo before it says anything there.
                elif not seen.get("front") and here:
                    mark["trouble"] = f"{mark['what']} 备好了，切到{mark['app']}就自动放进去。"
                here = bool(seen.get("front"))
                if seen.get("ok"):
                    # Several waiting for the same WeChat go one after another: each opens its own chat with the real pointer.
                    async with self.placing:
                        if self.held.get(key) is not mark:
                            return
                        result = await self._place(text, files, window, chat, job, pending=(key, mark))
                        mark["result"] = result
                        mark["placing"] = False
                        if self.held.get(key) is not mark or (job and job.stopping):
                            return
                    if not result.get("needsFront"):  # The owner's hand came back: not a failure, only not yet.
                        await self._placed(mark, result, ending)
                        return
                    if result.get("bundle") == WECHAT and result.get("why") == "hand_moving":
                        # The chat was confirmed, yet the editor never became safe.
                        # Repeated focus clicks disrupt the owner and can loop for half an hour.
                        interrupted += 1
                        if interrupted >= 2:
                            if getattr(self, "feedback", None):
                                self.feedback.count("wechat.queue.interrupted")
                            why = "微信输入框一直没稳定下来，已停止自动尝试，未粘贴。"
                            await self._placed(mark, {"ok": False, "attempted": False, "stage": "focus", "error": why}, ending)
                            return
                    else:
                        interrupted = 0
                    if result.get("chat_not_open"):  # their WeChat shows another chat: the panel's 现在放 opens it, nothing else does
                        mark["trouble"] = f"{mark['what']} 备好了，微信开着的不是「{chat}」。点「现在放」就打开它放进去，或者你自己点开它。"
                        # An explicit press wakes the wait immediately. Still
                        # recheck the owner has let go and the mark is current.
                        try:
                            await asyncio.wait_for(mark["wake"].wait(), 2)
                            mark["wake"].clear()
                        except asyncio.TimeoutError:
                            pass
                        continue
                await asyncio.sleep(0.7)
        finally:
            mark["placed"].set()
            if self.held.get(key) is mark:
                del self.held[key]
            if wechat:
                # One exit, regardless of how many isBack polls or transient
                # preflight waits occurred. Replacement and withdrawal count too.
                final = mark.get("result")
                if not final or final.get("needsFront"):
                    final = {"stage": "cancelled"}
                _count_handover(getattr(self, "feedback", None), "queue", final, _shape(text, files),
                                time.monotonic() - queued_at)
            await self.native("followDone", timeout=5)

    async def _placed(self, mark, result, ending):
        mark["result"] = result
        if result.get("unverified") or result.get("attempted") and not result.get("ok"):
            why = result.get("error") or "微信里还看不清填写结果"
            self._tell_threads(f"（{why}。没有发送，不要重复粘贴。）", key=mark["key"])
            message = why if "未发送" in why else f"{why.rstrip('。')}。没有发送，请核对输入框。"
            if result.get("filesAttempted") and result.get("textAttempted") is False:
                message = self._append_draft(message, mark["payload"][0])
            self._say_to_owner(mark["events"], message, mark)
            return
        if result.get("ok"):
            said = str(result.get("message") or "").replace(" 用户 ", "你")
            self._tell_threads(f"（刚才排着的一步系统已做完：{mark['what']} 放进了{mark['where']}的输入框，没有发送。不要再放一次。）", key=mark["key"])
            self._say_to_owner(mark["events"], f"{mark['what']} 放进{mark['where']}了。{said}", mark)
        else:
            why = result.get('error') or '这一步没走通'
            # The model was told it is queued and not to try again; left at that, "just paste it" next gets nothing done.
            self._tell_threads(f"（刚才排着的一步没做成：{mark['what']} 没放进{mark['where']}，{why}。现在没有排着的了，{OWNER} 再要就重新调 fill_input。）", key=mark["key"])
            message = f"{mark['what']} 没放进{mark['where']}：{why}。{ending}"
            if result.get("attempted") is False and result.get("stage") in ("window", "header", "header_missing", "header_mismatch", "header_empty", "editor", "focus", "expired", "interrupted", "clipboard", "permission", "selection"):
                message = self._append_draft(message, mark["payload"][0])
            self._say_to_owner(mark["events"], message, mark)

    async def place_now(self, identity):
        """现在放 on the panel: the owner lets this waiting hand-over open its chat in WeChat and go in."""
        for mark in self.held.values():
            if mark.get("id") == identity and mark.get("ask"):
                mark["go"] = True
                mark.pop("ask", None)
                mark["wake"].set()
                mark["trouble"] = f"好，手停下 3 秒就打开「{mark.get('chat') or mark.get('where') or '那段对话'}」放进去。"
                return True
        return False

    def _waiting_fill_note(self):
        """The owner is talking while a hand-over waits: the model should know, and only it can tell whether this calls it off. No paths here: this reads as the owner's own words."""
        marks = [self.held[key] for key in self._fills(conversation_key(self.chat, self.events))]
        if not marks:
            return ""
        waiting = "；".join(f"把 {mark['what']} 放进{mark['where']}" for mark in marks)
        return f"（系统提示，不是 {OWNER} 说的：还排着：{waiting}，TA切过去就自动放。下面这句话如果是不要了，调 fill_input 传 cancel:true（带 chat 只取消给那个人的）；给同一个地方再调 fill_input 会换掉排着的那条。）\n"

    def native_done(self, request, result):
        def resolve():
            future = self.waiting.get(request)
            if future and not future.done():
                future.set_result(result)
        self.loop.call_soon_threadsafe(resolve)

    @staticmethod
    def _reply(text, image=None, ok=True):
        items = [{"type": "inputText", "text": text}]
        if image:
            items.append({"type": "inputImage", "imageUrl": f"data:image/jpeg;base64,{image}"})
        return {"success": ok, "contentItems": items}

    async def _point_when_back(self, text, window):
        """A ring nobody saw is no answer: it goes round again when the owner gets to that window. Only the latest one for a window."""
        self.rings[window] = mark = object()
        deadline = time.time() + COMING_BACK_SECONDS
        observations = self._back_observer().observe(window, 1, immediate=False)
        try:
            async for seen in observations:
                if self.rings.get(window) is not mark or time.time() >= deadline:
                    return
                if seen.get("error"):
                    return
                if seen.get("front"):
                    await self.native("point", text=text, window=window)
                    return
        finally:
            await observations.aclose()
            if self.rings.get(window) is mark:
                del self.rings[window]

    @staticmethod
    def _once_is_enough(result, job, name):
        """The same refusal twice means a third try won't change it. The model hears so, whichever tool and whatever the reason."""
        if result.get("success", True):
            return result
        said = " ".join(item.get("text", "") for item in result.get("contentItems", []))
        key = (name, said[:200])
        job.refused[key] = job.refused.get(key, 0) + 1
        if job.refused[key] >= 2:
            result["contentItems"].append({"type": "inputText", "text": "这一步已经同样失败两次，不要再试。先把能做的做完，用一句话告诉 {} 结果和差什么。".format(OWNER)})
        return result

    async def _tool(self, name, args, job):
        label = name if isinstance(name, str) and name in STEP_NAMES else "other"
        job.call_waiting, job.calls_came = None, job.calls_came + 1
        job.tools_running += 1
        job.status = "working"
        timing = getattr(job, "timing", None)
        phase = "window" if name == "look_at_window" else "tool"
        if timing:
            started = timing.change(phase, 1)
        try:
            result = self._once_is_enough(await self._run_tool(name, args, job), job, name)
            job.trail.append(f"{label}:{'ok' if result.get('success', True) else 'failed'}")
            return result
        except Exception as exc:
            # Whatever went wrong here, the model hears it and the turn goes on.
            self.feedback.error(f"tool.{label}", exc)
            return self._reply(f"这一步出错了（{type(exc).__name__}），没有做成。", ok=False)
        finally:
            if timing:
                duration = timing.change(phase, -1) - started
                if phase == "window":
                    timing.reads.append(duration)
            job.tools_running -= 1
            # A tool can outlive its turn when the owner stops it, and it must not bring the busy state back.
            if not job.tools_running and job.status == "working":
                job.status = "thinking"

    async def _run_tool(self, name, args, job):
        # Tied to where it was asked: the goo may be on another window by now.
        window = str(args.get("window") or "") or job.window_id
        needs_window = name in ("look_at_window", "operate_window", "point_at") or (name == "fill_input" and not args.get("chat") and not args.get("cancel")) or (name == "run_in_app" and not args.get("app")) or (name == "listen" and args.get("action") == "start")
        if needs_window and not window:
            return self._reply("这段对话没有窗口。只按主人交代的事做；要操作某个应用须明确指定它，不读取或操作碰巧在前台的窗口。", ok=False)
        if name == "entrust":
            if args.get("action") == "list":
                return self._reply(self.entrusted.memory(full=True) or "现在没有要提醒的事。")
            if args.get("action") == "quiet":
                if not str(args.get("quote") or "").strip() or str(args["quote"]).strip() not in job.owner_words:
                    return self._reply("只认这一轮主人原话，请逐字给 quote", ok=False)
                self.entrusted.ladder.stop_asking()
                return self._reply("好，不再主动问要不要提醒；主人自己再托付一件事时恢复。")
            if args.get("action") == "ask":
                try:
                    watch = bool(chats.HAS_WECHAT and job.chat and job.chat.get("kind", "wechat") == "wechat")
                    item = self.entrusted.ask(args, job, watch=watch)
                except ValueError as exc:
                    return self._reply(str(exc), ok=False)
                self.keep_now()
                return self._reply(f"好，id={item['id']}。这句问话会接在你的答复末尾，主人点「好」或说好才算托付；你的答复里不要再问一遍。"
                                   + ("草稿里的承诺要等草稿发出去才算数。" if item.get("draft") else ""))
            try:
                fresh = not self.entrusted.items.get(str(args.get("id") or ""))
                item = self.entrusted.change(args, job)
            except ValueError as exc:
                return self._reply(str(exc), ok=False)
            self.keep_now()
            teach = self.entrusted.ladder.first_kept(item) if fresh and args.get("action", "keep") == "keep" else ""
            result = await self.native("entrustedSync", **self.entrusted.native_state(), **({"teach": teach} if teach else {}), timeout=30)
            scheduled = item.get("due") is not None and item["id"] in result.get("scheduled", [])
            if item.get("state") != "held":
                note = "已放下，系统通知已撤回。" if result.get("ok") else "已放下；系统通知撤回尚未确认，不能说已经撤回。"
            else:
                state = ("scheduled" if scheduled else "disabled" if result.get("allowed") is False else "failed") if item.get("due") else ""
                note = ""
                if state and state != self.entrusted.notice_state:
                    note = "通知已排好。" if scheduled else ("通知未开启" if state == "disabled" else "通知未排好") + "；Tako 运行时会递泡泡，退出后无法保证提醒。"
                    self.entrusted.notice_state = state
            when = f"到点时间（系统时区）：{display_time(item['due'])}。回答主人时若说时间，以此为准。" if item.get("state") == "held" and item.get("due") is not None else ""
            return self._reply(f"已记录，id={item['id']}。{when}{note}")
        if name == "list_windows":
            result = await self.native("windows")
            lines = [f"{w['id']}｜{w['app']}｜{w['title']}" + ("｜TAKO 粘在这里" if w.get("stuck") else "") for w in result.get("windows", [])]
            return self._reply("\n".join(lines) or "没有打开的窗口")
        if name == "look_at_window":
            return await self._look(window, job)
        if name == "look_at_file":
            return await self._look_at_file(str(args.get("path") or ""), int(args.get("first") or 1))
        if name == "operate_window":
            return await self._operate(args.get("steps") or [], window, job)
        if name == "fill_input":
            if args.get("cancel"):
                job.unplaced_wechat = ""
                dropped = self._drop_fills(self._conversation(job), str(args.get("chat") or "") or None)
                return self._reply(f"不放了：{'、'.join(mark['what'] for mark in dropped)}。" if dropped else "没有排着的。")
            chat = str(args.get("chat") or "") or None
            if chat or self._pinned_chat(job, window, chat):
                job.wechat_handoff = True
                self._bridged(job, window, WECHAT)
                if job.thread and hasattr(self.runtime, "turn_context"):
                    self.runtime.turn_context(job.thread)["wechatHandoff"] = True
            result = await self.fill(str(args.get("text") or ""), [str(f) for f in args.get("files") or []], window, chat, job,
                                     field=str(args.get("field") or "") or None)
            if result.get("ok"):  # placed, or queued to place itself: either way that hand-over is no longer a step short
                self._bridged(job, window or (job.window_id if job else None), WECHAT if chat else (job.window or {}).get("bundle") if job else None)
            return self._reply(result.get("message") or result.get("error") or "", ok=bool(result.get("ok")))
        if name == "read_wechat":
            # Several model calls can arrive in parallel. Do not repeatedly probe an unavailable store.
            async with job.wechat_read_lock:
                if not job.wechat_read_issue:
                    try:
                        return await self._read_wechat(str(args.get("chat") or ""), int(args.get("limit") or 30))
                    except (FileNotFoundError, PermissionError, json.JSONDecodeError) as exc:
                        self.feedback.error("tool.read_wechat", exc)
                        reason = ("本机缺少所需文件" if isinstance(exc, FileNotFoundError) else
                                  "本机文件无法访问" if isinstance(exc, PermissionError) else "本机文件格式暂时无法读取")
                        job.wechat_read_issue = (
                            f"暂时读不到微信历史，{reason}。本轮不要重试，也不要猜测聊天对象或内容。"
                            "先用已有材料完成能做的部分，需要原文时再请用户提供。")
                return self._reply(job.wechat_read_issue, ok=False)
        if name == "point_at":
            text = str(args.get("text") or "")
            result = await self.native("point", text=text, window=window)
            if not result.get("ok"):
                return self._reply(result.get("error", "窗口上没找到这段文字"), ok=False)
            if result.get("seen", True):
                return self._reply("标好了")
            self._later(self._point_when_back(text, window))
            return self._reply(f"标好了，但这个窗口现在不在前台，{OWNER} 切过来时会再标一次。回答里也用文字说清在哪。")
        if name == "run_in_app":
            return await self._script(str(args.get("script") or ""), str(args.get("app") or ""), job)
        if name == "tell_workbench":
            return await self._tell_workbench(args, job)
        if name == "report_feedback":
            return await self._report_feedback(args, job)
        if name == "listen":
            return await self._listen(str(args.get("action") or ""), str(args.get("text") or ""), window)
        if name == "propose_file_change":
            return await self._propose(str(args.get("original")), str(args.get("edited")), str(args.get("summary")), job)
        return self._reply("没有这个工具", ok=False)

    async def _look(self, window, job=None):
        result = await self._unless_needs_front(job, "look", window=window)
        if not result.get("ok"):
            return self._reply(result.get("error", "看不到窗口"), ok=False)
        document = result.get("document") or await asyncio.to_thread(file_in_title, result.get("title"))
        if job is not None and CONFIG.get("look_dedup", True) and result.get("id") and result.get("image"):
            # A fingerprint holds no screen content. Include every native field, including the image,
            # the requested window and the separately resolved file, so any change sends the whole view.
            snapshot = json.dumps([job.thread, window, result, document], sort_keys=True, ensure_ascii=False, default=str)
            fingerprint = hashlib.sha256(snapshot.encode()).digest()
            if getattr(job, "last_look", None) == fingerprint:
                return self._reply("这个窗口的画面、元素和文字与刚才看到的没有变化；元素编号仍按上一次结果使用。")
            job.last_look = fingerprint
        elif job is not None:
            job.last_look = None
        lines = [f"窗口 id：{result.get('id')}", f"应用：{result.get('app')}", f"标题：{result.get('title')}"]
        if result.get("note"):
            lines.append(result["note"])
        if result.get("imageScale", 1) != 1:
            lines.append(f"截图比例：1 个窗口坐标点 = {result['imageScale']:.3f} 像素")
        if document:
            lines.append(f"文件：{document}")
        if result.get("elements"):
            lines.append("可以按的元素（编号 角色 名称 (x,y,宽,高)，编号到下次看窗口前有效）：\n" + str(result["elements"])[:14000])
        if result.get("lines"):
            lines.append("画面上的文字 (x,y,宽,高)：\n" + str(result["lines"])[:9000])
        if result.get("text") and not result.get("lines"):
            lines.append("窗口文字：\n" + str(result["text"])[:9000])
        return self._reply("\n".join(lines), result.get("image"))

    async def _look_at_file(self, path, first):
        try:
            pages = await asyncio.to_thread(file_pictures, path, max(1, first))
        except PermissionError:
            if protected_denial("Operation not permitted", path=Path(path).expanduser().absolute()):
                await self.native("filePermission", timeout=5)
            return self._reply("这个文件读不到；请检查文件权限和系统的文件与文件夹设置。", ok=False)
        except (OSError, subprocess.SubprocessError) as exc:
            return self._reply(f"这个文件转不成图片（{type(exc).__name__}），先读它的内容。", ok=False)
        if not pages:
            return self._reply("这个文件转不成图片，或者已经没有更多页了。先读它的内容。", ok=False)
        said = f"{Path(path).name}：从第 {max(1, first)} 页起的 {len(pages)} 页。一次最多 6 页，后面还有就把 first 往后传。"
        return {"success": True, "contentItems": [{"type": "inputText", "text": said}, *({"type": "inputImage", "imageUrl": f"data:image/jpeg;base64,{page}"} for page in pages)]}

    async def _operate(self, steps, window, job):
        target = await self.native("resolve", window=window)
        if not target.get("ok"):
            return self._reply(target.get("error", "没找到窗口"), ok=False)
        if target.get("bundle") == WECHAT and self._fills(job.key):
            return self._reply("微信还有填写在排队，已保留。不要再点输入框或粘贴，需要取消用 fill_input 的 cancel。", ok=False)
        window = str(target.get("id") or "") or window  # Named once, the same window for every step, whatever comes to the front.
        self._hands_on(job, target)
        done = []
        fell_short = False
        run = job.running
        try:
            batch = [dict(s) for s in steps[:40]]
            for item in batch:
                item.pop('_replacePair', None)
            if target.get('bundle') != WECHAT:
                for key, text in zip(batch, batch[1:]):
                    if (key.get('action') == 'key' and text.get('action') == 'type'
                            and str(key.get('keys')).lower().replace(' ', '') in ('cmd+a', 'command+a')):
                        key['_replacePair'] = text['_replacePair'] = secrets.token_hex(12)
            for step in batch:
                if job.stopping or job.running != run:
                    done.append(f"{OWNER} 让停下，后面的没有做。")
                    return self._reply("\n".join(done))
                result = await self._unless_needs_front(job, "step", timeout=40, window=window, step=step)
                if result.get("needs"):
                    accepted = await self._card({"kind": "approval", "text": str(result["needs"])[:400], "reason": ""}, job)
                    if not accepted:
                        done.append(f"{OWNER} 没批准：{result['needs']}。已停下")
                        break
                    result = await self._unless_needs_front(job, "step", timeout=40, window=window, step=step, confirmed=True)
                if not result.get("ok"):
                    done.append(str(result.get("error") or "这一步没做成") + ("" if not result.get("refused") else "（这是底线，不要换办法绕过）"))
                    fell_short = True
                    break
                done.append(str(result.get("did") or "完成"))
            if not fell_short:
                self._bridged(job, window, target.get("bundle"))
        finally:
            await self.native("endSteps")
        # An upload button clicked opens the system's file chooser, which nothing behind the owner's back can work (GitHub issue 3).
        if target.get("bundle") in webfill.BROWSERS and any(str(s.get("action")) in ("click", "double_click") for s in steps[:40]):
            if (await self.native("closeFileChooser", window=window)).get("closed"):
                done.append("这一下打开了系统的文件选择框，后台选不了文件，已经点“取消”关掉了，什么都没选。"
                            "要传文件，用 fill_input 的 files（文件路径）和 field（上传按钮或那一块上的字），它在后台直接交给网页，不要再点上传按钮。")
        seen = await self.native("look", window=window)
        report = "\n".join(done)
        if seen.get("ok"):
            more = str(seen.get("elements") or "")[:6000]
            return self._reply(f"{report}\n\n现在的窗口：{seen.get('title')}\n可以按的元素：\n{more}", seen.get("image"), ok=not fell_short)
        return self._reply(report, ok=not fell_short)

    async def _report_feedback(self, args, job):
        """Something the owner chose to say: nothing leaves until they have read exactly what would, and pressed send."""
        kind = args.get("kind")
        text = fb.scrub(str(args.get("text") or ""), self._private_names(job))
        if kind not in FEEDBACK_KINDS or not text or not fb.URL:
            return self._reply("这条反馈发不了。", ok=False)
        packet = self.feedback.say_packet(kind, text)
        shown = f"{text}\n\n{FEEDBACK_KINDS[kind]} · Tako {packet['version']} · macOS {packet['macos']}"
        if not await self._card({"kind": "feedback", "text": shown}, job):
            return self._reply(f"{OWNER} 决定不发，这条反馈没有离开这台电脑。")
        try:
            await asyncio.to_thread(self.feedback.send, packet)
        except (OSError, ValueError):
            return self._reply("没发出去，可能是网络问题。可以稍后再说一次。", ok=False)
        return self._reply("发给作者了。")

    async def _tell_workbench(self, args, job=None):
        try:
            packet = workbench_packet(args, self.said, local_today())
        except ValueError as exc:
            return self._reply(str(exc), ok=False)
        try:
            return await self._write_workbench(packet, job)
        finally:
            # A conflict, lost receipt or revoked access makes the previous list unreliable too.
            self.desk = None
            if self.desk_wake is not None:
                self.desk_wake.set()

    async def _write_workbench(self, packet, job=None):
        if job and job.stopping:
            return self._reply("这一步已取消。", ok=False)
        if MEMORY_ENGINE is not None:
            try:
                result = await asyncio.to_thread(MEMORY_ENGINE.workbench, packet, stopped=lambda: job and job.stopping)
                if result is None:  # cancelled before dispatch, never an ambiguous receipt
                    return self._reply("这一步已取消。", ok=False)
            except EngineError as exc:
                reason = "写入结果还没确认，先核对事项，不要直接重试。" if exc.retryable else "这次写入没有通过，请核对最新事项和操作权限。"
                return self._reply(reason, ok=False)
            return self._reply("外部事项服务收到了。")
        # The external task service's client owns its session check and idempotency; TAKO keeps no copy of either.
        done = await asyncio.to_thread(subprocess.run, [sys.executable, str(WORKBENCH_CARDS), "respond", "--base", WORKBENCH, "--packet", "-"],
                                       input=json.dumps(packet, ensure_ascii=False), capture_output=True, text=True, timeout=70)
        try:
            result = json.loads(done.stdout)
        except ValueError:
            return self._reply("外部事项服务没有给出结果，不确定写进去没有，先读 /api/desk 核对，不要直接重试。", ok=False)
        if done.returncode:
            conflict = "事项刚变过，重新读一次再写。" if result.get("http_status") == 409 else "不确定写进去没有，先读 /api/desk 核对，不要直接重试。"
            return self._reply(f"外部事项服务未接受这次写入：{result.get('error')} {conflict}", ok=False)
        return self._reply(str(result.get("message") or "外部事项服务收到了。"))

    async def _read_wechat(self, name, limit):
        chats = await asyncio.to_thread(reader.find_chats, name)
        if not chats:
            return self._reply(f"没找到叫“{name}”的对话", ok=False)
        chat = await asyncio.to_thread(self._latest, chats[:8])
        if not chat:
            return self._reply(f"“{name}”不在当前可读的消息库里", ok=False)
        rows = await asyncio.to_thread(self._read_tail, chat, max(1, min(limit, 200)))
        return self._reply(f"对话：{chat['name']}\n\n{render(rows)}" if rows else "这段对话没有可读的消息")

    def _read_tail(self, chat, limit):
        con, _ = reader.open_shard()
        try:
            return reader.read_messages(con, chat["username"], 0, limit) or []
        finally:
            con.close()

    async def _script(self, script, app_name, job):
        if app_name:
            app = LOCAL_NAMES.get(app_name) or next((name for name in SCRIPTABLE.values() if app_name.lower() in name.lower() or name.lower() in app_name.lower()), None)
            app = app if app in SCRIPTABLE.values() else None
        else:
            app = SCRIPTABLE.get((job.window or {}).get("bundle"))
        if not app:
            return self._reply(f"{app_name or (job.window or {}).get('app') or '这个应用'} 没有脚本接口。", ok=False)
        bundle = next(key for key, name in SCRIPTABLE.items() if name == app)
        if problem := unsafe_script(script, app):
            return self._reply(problem, ok=False)
        if word := risky_script(script):
            if not await self._card({"kind": "approval", "text": clipped(script), "reason": f"在 {app} 里运行这段脚本（含 {word}）"}, job):
                return self._reply(f"{OWNER} 没批准这段脚本，没有运行。")
        result = await self.native("script", timeout=90, script=script, bundle=bundle)
        if not result.get("ok") and not result.get("consent") and not result.get("denied") and not result.get("error"):
            return self._reply(f"{app} 80 秒没有回应，脚本被停下了。", ok=False)  # killed for taking too long: nothing on stderr
        return self._reply(str(result.get("output") or result.get("error") or "完成"), ok=bool(result.get("ok")))

    def _page_runner(self, app, bundle, window, within=15):
        """Runs Tako's own page code in the browser: (output, None), or (None, why it can't run there)."""
        async def run(source):
            result = await self.native("script", timeout=within + 10, script=source, bundle=bundle, within=within, window=window)
            if result.get("ok"):
                return result.get("output") or "", None
            if result.get("consent") or result.get("denied"):
                return None, f"{result.get('error')}（{app}）"
            if webfill.scripting_off(result.get("error")):
                return None, f"{app} 没开「允许 Apple 事件中的 JavaScript」（菜单 显示 › 开发者），{OWNER} 打开一次，网页就都能在后台填了"
            return None, f"{app} 没有回应" + (f"：{str(result.get('error')).strip()[:200]}" if result.get("error") else "")
        return run

    async def _fill_page(self, text, field, shown, window, job=None):
        """Into a field of a web page, behind the owner's back (`webfill`). None: the page code can't run here, and why, for the usual way to go on."""
        app, bundle = webfill.BROWSERS[shown["bundle"]], shown["bundle"]
        text = text.rstrip("\r\n")  # a line break at the end becomes an empty paragraph in a rich editor
        run = self._page_runner(app, bundle, window)

        listed, why = await run(webfill.windows_script(app))
        if listed is None:
            return None, why
        found = webfill.which_window(listed, shown.get("title"), shown.get("frame"))
        if not found:
            return {"ok": False, "error": f"认不出是 {app} 的哪个窗口，没有填"}, None
        page, address = found
        mark = secrets.token_hex(4)

        async def step(name):
            if job and job.stopping:
                return {"error": "script", "why": "这一步已取消。"}
            output, why = await run(webfill.run_script(app, page, name, field, text, mark))
            return webfill.answer(output) if why is None else {"error": "script", "why": why}

        async def settled():
            """An editor can take the words in a moment late: read back for up to about 1.5 seconds before anything else is tried."""
            said = {}
            for _ in range(5):
                await asyncio.sleep(0.3)
                said = await step("check")
                if said.get("ok") or said.get("error") or said.get("dup"):
                    break
            return said

        said = await step("start")
        if said.get("pending"):
            for again in (False, True):
                if again:  # the editor let the paste go by: its own typing
                    await step("reselect")
                await asyncio.sleep(webfill.SETTLE)
                await step("type" if again else "paste")
                said = await settled()
                if said.get("ok") or said.get("error") or said.get("dup"):
                    break
        name = said.get("name") or field or "输入框"
        errors = {"which": f"页面上不止一个输入框，用 field 说填哪个：{'、'.join(said.get('fields') or [])}",
                  "none": f"页面上没找到「{field}」这个输入框。看得到的有：{'、'.join(said.get('fields') or []) or '没有'}。可能要先切模式或展开那一块",
                  "hidden": f"「{name}」现在看不见，可能要先切到对应的模式或展开那一块，没有填",
                  "refused": f"「{name}」是密码或支付信息框，不填，留给 {OWNER}",
                  "readonly": f"「{name}」现在不能输入，没有填",
                  "gone": "页面刷新或换了，没有填完",
                  "script": said.get("why"), "unreadable": f"{app} 回的话看不懂，没有填"}
        if said.get("error"):
            return {"ok": False, "error": errors.get(said["error"], "没有填")}, None
        if said.get("dup"):
            return {"ok": False, "error": f"「{name}」里这段话出现了两遍：重复了，已停，勿再填。请 {OWNER} 删掉多的一遍"}, None
        if said.get("ok"):
            return {"ok": True, "message": f"在后台填进了「{name}」，读回核对一致（{said.get('length', 0)} 字）。没有点任何按钮。"}, None
        return {"ok": False, "error": f"填了「{name}」但读回不对，现在框里是：{said.get('now', '')}"}, None

    async def _upload_page(self, files, field, shown, window, job):
        """Files into a web page's upload box, behind the owner's back (`webfill.UPLOAD`): never through the system's file chooser,
        which only the real pointer can work. The files leave this Mac, so the owner sees which ones and where first, once per site
        in a job. Then the page is read to see whether the upload began. None: the page code can't run here, and why."""
        app, bundle = webfill.BROWSERS[shown["bundle"]], shown["bundle"]
        paths = [Path(f).expanduser() for f in files]
        missing = [str(p) for p in paths if not p.is_file()]
        if missing:
            return {"ok": False, "error": f"没有这个文件：{'、'.join(missing)}，什么都没传"}, None
        sizes = [p.stat().st_size for p in paths]
        if sum(sizes) > webfill.UPLOAD_LIMIT:
            return {"ok": False, "error": f"这些文件一共 {sum(sizes) / 1e9:.1f} GB，太大了，后台交不过去；一次少传几个"}, None
        run = self._page_runner(app, bundle, window, within=30)
        listed, why = await run(webfill.windows_script(app))
        if listed is None:
            return None, why
        found = webfill.which_window(listed, shown.get("title"), shown.get("frame"))
        if not found:
            return {"ok": False, "error": f"认不出是 {app} 的哪个窗口，什么都没传"}, None
        page, address = found
        site = urlparse(address).hostname or address[:60]
        mark = secrets.token_hex(4)

        async def step(name, data=None):
            # Reading the next piece (including EOF) yields. Stop must still allow cleanup.
            if job.stopping and name not in ("drop", "check"):
                return {"error": "script", "why": "这一步已取消。"}
            output, why = await run(webfill.upload_script(app, page, name, field, data, mark))
            return webfill.answer(output) if why is None else {"error": "script", "why": why}

        # A chooser opened by an earlier click would sit over the page for nothing: close it (it is the Cancel button, nothing chosen).
        if job.stopping:
            return {"ok": False, "error": "这一步已取消。"}, None
        closed = await self.native("closeFileChooser", window=window)
        said = await step("find", {"kind": webfill.kind_of(paths)})
        if said.get("error") == "button":
            said = await step("catch", {"kind": webfill.kind_of(paths)})
        boxes = "、".join(said.get("boxes") or []) or "没有"
        errors = {"none": f"页面上没找到「{field}」对应的上传框。页面上的上传框有：{boxes}。可能要先切到对应的模式或展开那一块",
                  "which": f"页面上不止一个上传框，用 field 说传到哪个（上传按钮或那一块上的字）：{boxes}",
                  "nobox": f"点了「{said.get('button')}」，没等到上传框出来，也没打开系统的选择框。可能要先选上传方式；look_at_window 看看现在是什么样",
                  "script": said.get("why"), "unreadable": f"{app} 回的话看不懂，什么都没传"}
        if not said.get("found"):
            return {"ok": False, "error": errors.get(said.get("error"), "没找到上传框，什么都没传")}, None
        box = said.get("name") or field or "上传框"
        if len(paths) > 1 and not said.get("multiple"):
            return {"ok": False, "error": f"「{box}」一次只收一个文件：一个一个传，每次 files 只给一个"}, None
        # The one card: these files, to this site. Once said yes to, the rest of this job's files for the same site go ahead.
        if job.stopping:
            await step("drop")
            return {"ok": False, "error": "这一步已取消。"}, None
        allowed = job.uploads_allowed
        if site not in allowed:
            listed_files = "\n".join(f"{p.name}（{size / 1e6:.1f} MB）" for p, size in zip(paths, sizes))
            if not await self._card({"kind": "approval", "text": listed_files, "reason": f"把这些文件传到 {site} 的「{box}」"}, job):
                await step("drop")
                return {"ok": False, "error": f"{OWNER} 没批准上传，什么都没传"}, None
            allowed.add(site)
        for path, size in zip(paths, sizes):
            said = await step("file", {"name": path.name, "type": webfill.type_of(path), "size": size, "modified": int(path.stat().st_mtime * 1000)})
            if not said.get("ok"):
                break
            with path.open("rb") as handle:
                while said.get("ok") and (piece := await asyncio.to_thread(handle.read, webfill.CHUNK)):
                    said = await step("chunk", base64.b64encode(piece).decode())
                    if job and job.stopping:
                        await step("drop")
                        return {"ok": False, "error": f"{OWNER} 让停下，没有上传"}, None
            if not said.get("ok"):
                break
        else:
            said = await step("set")
        if not said.get("ok"):
            await step("drop")
            problems = {"gone": "页面刷新或换了，上传框不在了，什么都没传", "lost": "页面没接住文件（可能刷新了），什么都没传",
                        "single": f"「{box}」一次只收一个文件：一个一个传",
                        "accept": f"「{box}」不收「{said.get('name')}」这种文件（它只收 {said.get('accept')}），没有传。看看是不是传错了框",
                        "script": said.get("why")}
            return {"ok": False, "error": problems.get(said.get("error"), "没传进去")}, None
        given = said.get("given") or [p.name for p in paths]
        # The uploader starts on the change event; a moment later the page shows whether it did.
        seen = {}
        for wait in (1.5, 2.5, 4):
            await asyncio.sleep(wait)
            seen = await step("check", {"names": given})
            if seen.get("failed") or seen.get("done") or seen.get("uploading") or seen.get("percent") or seen.get("bars"):
                break
        signs = [f"页面出现了文件名 {'、'.join(seen['seen'])}" if seen.get("seen") else "",
                 f"进度 {seen['percent']}%" if seen.get("percent") else ("有进度条" if seen.get("bars") else ""),
                 f"页面上写着「{seen['uploading']}」" if seen.get("uploading") else "",
                 f"页面上写着「{seen['done']}」" if seen.get("done") else ""]
        signs = "；".join(s for s in signs if s)
        head = f"在后台把 {'、'.join(given)} 交给了 {site} 的「{box}」，没有打开系统的选择框，也没有点发布或提交。" + ("（先关掉了一个开着的系统文件选择框。）" if closed.get("closed") else "")
        if seen.get("failed"):
            return {"ok": False, "error": f"{head}但页面上写着「{seen['failed']}」：上传没成。看一眼窗口，告诉 {OWNER} 差在哪"}, None
        if signs:
            return {"ok": True, "message": f"{head}看到：{signs}。上传要一会儿，传完前不要保存或发布；用 look_at_window 核对传完了再接着做"}, None
        return {"ok": True, "message": f"{head}但页面上还看不出开始上传了：look_at_window 看一眼。没开始就说清停在哪一步，不要说传好了"}, None

    @staticmethod
    def _pinned_chat(job, window, chat):
        if not job or not job.window_id or (job.window or {}).get("bundle") != WECHAT:
            return False
        if chat:
            return bool(job.wechat_chat and normalized(chat) and normalized(chat) == normalized(job.wechat_chat))
        return str(window or job.window_id) in (job.window_id, WECHAT)

    def _with_unplaced_draft(self, job, answer):
        """Only the panel gets a copy button. No new message to a model, no
        implicit retry, and no change to the turn's receipts or promises."""
        return answer if job.stopping else self._append_draft(answer, getattr(job, "unplaced_wechat", ""))

    @staticmethod
    def _append_draft(answer, text):
        if not answer or not text.strip() or re.search(r"(?m)^\s*(?:`{3,}|~{3,})draft\b", answer):
            return answer
        # A draft containing code cannot close its own block.
        fence = "`" * max(3, 1 + max(map(len, re.findall(r"`+", text)), default=0))
        card = f"{fence}draft\n{text}\n{fence}"
        if text in answer:
            before, _, after = answer.partition(text)
            return f"{before.rstrip()}\n\n{card}\n\n{after.lstrip()}".strip()
        return f"{answer.rstrip()}\n\n{card}"

    async def fill(self, text, files=(), window=None, chat=None, job=None, field=None, *, panel_generation=None):
        """Into a window's input. `job` left out: the owner pressed the panel's button, right here. A job's fill that needs the window in front waits for the owner to get there, and that is not a failure."""
        panel_started = time.monotonic() if job is None else None
        generation = self.generation
        # Check on the event loop too. A switch can finish after HTTP admission and before resolve.
        if panel_generation is not None and panel_generation != generation:
            return {"ok": False, "targetChanged": True, "attempted": False, "error": "窗口或对话已切换，这份草稿留在原处。"}
        if (chat and job and job.wechat_chat and job.window_id and
                (job.window or {}).get("bundle") == WECHAT and "、" in chat and
                (job.chat.get("username") or "").endswith("@chatroom") and
                normalized(chat) != normalized(job.wechat_chat)):
            # A model can spell the current room differently from the header.
            # Only accept an alias resolved to the same room by the local reader.
            if await asyncio.to_thread(self.fill_target, job.wechat_chat, [chat], [], job.chat):
                chat = job.wechat_chat
            elif same_chat(chat, job.wechat_chat):
                return {"ok": False, "targetChanged": True, "error": "相似的群名无法唯一确认，未搜索或粘贴。"}
        pinned = self._pinned_chat(job, window, chat)
        if pinned:
            window = job.window_id
        key = self._fill_key(job, window, job.wechat_chat if pinned else chat) if job else None
        if job:
            earlier = self.held.get(key)
            if earlier and not earlier.get("placing") and earlier.get("payload") == (text, tuple(files)):
                return {"ok": True, "message": "同一份内容还排着，没重复操作，未发送。"}
            if earlier and earlier.get("placing"):  # Going in right now: another one would make two.
                # Wait for that native attempt, not for the owner to return
                # (the queue can remain alive for half an hour).
                async with self.placing:
                    pass
                if (earlier.get("result") or {}).get("unverified"):
                    return earlier["result"]
                if (earlier.get("result") or {}).get("ok"):
                    if earlier["payload"] != (text, tuple(files)):
                        return {"ok": False, "error": "上一份已填，变更未放。请先核对输入框，未发送。"}
                    return {"ok": True, "message": "刚才排着的那一步刚放好，没有再放一次。"}
            if self.held.get(key) is earlier:
                self.held.pop(key, None)
        if chat and HAS_WECHAT and not pinned:
            known = await asyncio.to_thread(lambda: [found["name"] for found in reader.find_chats(chat)[:40]])
            chat, others = full_chat_name(chat, known, ((job.chat if job else self.chat) or {}).get("name"))
            if others:
                return {"ok": False, "error": f"微信里有几个「{chat}」：{'、'.join(others[:5])}。问 {OWNER} 是哪一个，再填，chat 写全名"}
        why = None
        # A web page fills from inside, in the background, whatever editor it uses: nothing to wait for.
        if job and not chat and not pinned:
            shown = await self.native("resolve", window=window)
            if job.stopping:
                return {"ok": False, "error": "这一步已取消。"}
            if shown.get("ok") and shown.get("bundle") in webfill.BROWSERS:
                self._hands_on(job, shown)
                if files:  # a page's upload box takes the files from inside too: the system's file chooser is never opened (GitHub issue 3)
                    result, why = await self._upload_page(files, field, shown, str(shown.get("id") or window or ""), job)
                    if result is not None:
                        return result
                    return {"ok": False, "error": f"没有上传：{why}。不要去点上传按钮：系统的文件选择框后台选不了。{OWNER} 打开那个开关后再调一次就行；"
                                                  f"要是TA宁愿自己选，告诉TA在选择框里选哪个文件（{'、'.join(files)}），选好说一声你再接着做"}
                result, why = await self._fill_page(text, field, shown, str(shown.get("id") or window or ""), job)
                if result is not None:
                    return result
        if job and job.stopping:
            return {"ok": False, "error": "这一步已取消。"}
        async with self.placing:
            result = await self._place(text, files, window, chat, job, generation=generation, panel_started=panel_started)
        if job and not job.stopping and result.get("needsFront"):
            target = WECHAT if result.get("bundle") == WECHAT and chat and not pinned else str(result.get("id") or window or "")
            result = self._hold_fill(key, text, files, target, chat, job, result.get("app") or "那个窗口", result.get("why"))
        if why:  # the model hears why the page's own way was missed, and can tell the owner the one thing that turns it on
            told = "message" if result.get("ok") else "error"
            result = {**result, told: f"{result.get(told) or ''}（网页里的后台填法没用上：{why}）"}
        return result

    async def _place(self, text, files, window, chat, job, *, pending=None, generation=None, panel_started=None):
        """A current chat is pinned to both the window and the conversation.
        Searching for a named recipient from elsewhere is a separate action."""
        began = time.monotonic()
        run = job.running if job else None
        if generation is None:
            generation = self.generation

        def current():
            if job is None:
                return generation == self.generation
            if job.stopping:
                return False
            if pending:
                return self.held.get(pending[0]) is pending[1]
            return job.running == run

        async def hand(command, **args):
            if not current():
                return {"ok": False, "error": "这一步已取消。"}
            if command == "fill":
                if pending:
                    pending[1]["placing"] = True
                if args.get("chatProof"):
                    # The native hand checks again after waiting for focus and
                    # before each paste. Two selections can have identical pixels.
                    visible = asked if here and (asked or {}).get("visible") else None
                    args["_current"] = lambda: current() and (visible is None or self._visible_current(visible, window))
            if not job:
                return await self._unless_needs_front(None, command, **args)
            return await self.native(command, **args)

        def observe(result, native=None, proof=False):
            stage = _wechat_stage(result)
            elapsed = time.monotonic() - (panel_started if not job and panel_started is not None else began)
            waits = result.get("waits") if not job else None
            waits = waits if type(waits) is int and 0 <= waits <= 2 else 0
            # Waiting to open the destination is not an editor operation.
            # Keep the queue entry apart from the one eventual hand-over.
            event = "wechat_wait" if native is None and result.get("needsFront") else "wechat_fill"
            note_metric(kind=event, stage=stage, elapsed_ms=round(elapsed * 1000),
                        attempted=bool(result.get("attempted")), queued=bool(result.get("needsFront")),
                        uncertain=bool(result.get("unverified")), verified=bool(result.get("ok")), proof=proof,
                        button=job is None, resumed=bool(pending), waits=waits,
                        **({"native_ms": round(native * 1000)} if native is not None else {}))
            if not pending:
                _count_handover(getattr(self, "feedback", None), "task" if job else "panel", result,
                                _shape(text, files), elapsed, native, waits)
            return stage

        def stopped(stage, message, **detail):
            # These checks run before the native paste. Keep the same timed,
            # local receipt, without the error text, window or conversation.
            observe({"stage": stage})
            if job and not pending and current():
                job.unplaced_wechat = text
            return {"ok": False, "error": message, "stage": stage, "attempted": False, **detail}

        asked = job.chat if job else self.chat
        pinned = self._pinned_chat(job, window, chat)
        if pinned:
            window = job.window_id
        attached = (self.window or {}) if not job else {}
        panel_chat = bool(attached.get("bundle") == WECHAT and not chat and
                          (not window or str(window) == str(attached.get("id"))))
        shown = await self.native("resolve", window=window or (WECHAT if chat else None))
        if panel_chat and (shown.get("bundle") != WECHAT or str(shown.get("id")) != str(attached.get("id")) or
                           not shown.get("stuck")):
            return stopped("window", "原微信窗口已变化，未粘贴。", targetChanged=True)
        if pinned and (shown.get("bundle") != WECHAT or str(shown.get("id")) != window):
            return stopped("window", "原来的微信窗口已变，没有填，也不会改投别的窗口。", targetChanged=True)
        if chat and shown.get("bundle") != WECHAT:
            shown = await self.native("resolve", window=WECHAT)
        if not shown.get("ok"):
            if chat or window == WECHAT or panel_chat:
                return stopped("window", "原微信窗口未就绪，未粘贴。", targetChanged=True)
            return shown
        window = str(shown.get("id") or "") or window
        if not current():
            if shown.get("bundle") == WECHAT:
                return stopped("cancelled", "对话或任务已变化，未粘贴。", targetChanged=True)
            return {"ok": False, "error": "这一步已取消。"}
        if not job:
            activation = {"panelStarted": panel_started} if panel_chat and panel_started is not None else {}
            raised = await self.native("bringForward", window=window, **activation)
            if panel_chat and (not current() or not (raised or {}).get("ok")):
                if not current():
                    return stopped("cancelled", "对话已变化，未粘贴。", targetChanged=True)
                reason = _wechat_stage(raised or {})
                return stopped(reason if reason != "other" else "window",
                               (raised or {}).get("error") or "原微信窗口未就绪，未粘贴。", targetChanged=True)
        self._hands_on(job, shown)
        waiting = {"needsFront": True, "app": shown.get("app"), "bundle": shown.get("bundle"), "id": shown.get("id")}
        is_wechat = shown.get("bundle") == WECHAT
        query = {}
        receipts = []
        if is_wechat:
            here = (asked or {}).get("kind", "wechat") == "wechat" and (pinned or not chat and (job or shown.get("stuck")))
            want = (asked or {}).get("name") if here else chat
            if not want or not normalized(want):
                if not chat and self.wechat_preparing():
                    return stopped("reader_loading", "系统正在准备文字识别，稍后会自动重读微信标题。这次没有粘贴。")
                return stopped("header_missing", "还无法确认这段微信对话，没有填。")
            if not str(window or "").isdigit() or str(window) == "0":
                return stopped("window", "微信窗口未确认，没有填。")
            if job:
                # An uncertain paste is a write, too. Never resend a subset,
                # or replay the same files because the caption changed.
                scope = (asked or {}).get("username") if here else normalized(want or "") or window
                if (scope, "uncertain") in job.paste_receipts:
                    return job.paste_receipts[scope, "uncertain"]
                receipts = [(scope, "file", os.path.abspath(f)) for f in files]
                if text:
                    receipts.append((scope, "text", hashlib.sha256(text.encode()).digest()))
                earlier = next((job.paste_receipts[r] for r in receipts if r in job.paste_receipts), None)
                if earlier:
                    if not earlier.get("ok"):
                        return earlier
                    if all(job.paste_receipts.get(r) is earlier for r in receipts):
                        return {"ok": True, "message": "这份内容刚才已填过，没有重复粘贴，也没有发送。"}
                    return {"ok": False, "error": "部分内容已经填过。只处理缺少的部分，不要重复粘贴。"}
                if not pending:
                    job.unplaced_wechat = ""

            reader_loading = False
            picture_unavailable = False

            async def inspect():
                nonlocal reader_loading, picture_unavailable
                seen = await self.native("titles", timeout=8, window=window)
                reader_loading = seen.get("readerLoading") is True
                picture_unavailable = seen.get("pictureUnavailable") is True
                lines = [t for t in seen.get("lines") or [] if isinstance(t, str) and t.strip()]
                alternatives = [t for t in seen.get("others") or [] if isinstance(t, str) and t.strip()]
                match = bool(seen.get("ok", True) and lines and current() and
                             await asyncio.to_thread(self.fill_target, want, lines, alternatives, asked if here else None))
                return lines, match

            lines, match = await inspect()
            if picture_unavailable:
                # The panel may have a system caption, but there is no
                # independent visual proof for a paste. No search or retry.
                return stopped("header_empty", "无法核对微信标题，未填入。")
            if reader_loading and not match:
                return stopped("reader_loading", "系统正在准备文字识别，无法确认微信对话，未粘贴。请稍后再试。")
            if not match and current() and chat and not here and pending and not pending[1].get("go"):
                # Waiting for the owner, it never searches WeChat and switches the chat they have open: the panel
                # offers 现在放, and only that press (or their opening the chat themselves) lets it go on.
                pending[1]["ask"] = True
                pending[1].setdefault("wake", asyncio.Event())
                return {**waiting, "ok": False, "why": "目标对话没开着，等用户点「现在放」", "chat_not_open": True}
            if not match and current() and chat and not here:
                opened = await hand("openChat", timeout=15, window=window, name=want)
                if opened.get("needsFront"):
                    observe({**opened, "stage": opened.get("why") or "not_front"})
                    return {**opened, **waiting, "why": "微信不在前台，尚未打开目标对话"}
                if not opened.get("ok"):
                    observe({**opened, "stage": "header"})
                    return opened
            if not match:
                # Redraws are transient. Re-read locally, never search the
                # current room by an OCR spelling or a list of member names.
                for delay in (0.15, 0.4, 0.7):
                    if not current():
                        return {"ok": False, "error": "这一步已取消。"}
                    await asyncio.sleep(delay)
                    lines, match = await inspect()
                    if picture_unavailable:
                        return stopped("header_empty", "无法核对微信标题，未填入。")
                    if reader_loading and not match:
                        return stopped("reader_loading", "系统正在准备文字识别，无法确认微信对话，未粘贴。请稍后再试。")
                    if match:
                        break
            if not match:
                if job and current() and not lines:
                    seen = await self.native("isBack", timeout=4, window=window)
                    if seen.get("front") is False and not seen.get("error") and not seen.get("noAnswer"):
                        observe({**waiting, "stage": "not_front"})
                        return {**waiting, "ok": False, "why": "原微信窗口还不在前台，暂时看不到对话标题"}
                if getattr(self, "feedback", None):
                    self.feedback.count("wechat.header.mismatch" if lines else "wechat.header.empty")
                why = f"对不上「{want}」" if want else "尚未确认当前对话"
                return stopped("header_mismatch" if lines else "header_empty",
                               f"微信标题{why}，没有填。不能改用剪贴板、脚本或键盘重试。", targetChanged=True)
            query["chatProof"] = lines
            if panel_chat and here and panel_started is not None:
                query["panelStarted"] = panel_started
        fill_started = time.monotonic()
        result = await hand("fill", timeout=45 if is_wechat else 20, text=text, files=list(files), window=window, **query)
        if is_wechat and result.get("noAnswer"):
            result = {**result, "attempted": True, "unverified": True, "ok": False,
                      "error": "微信没有回传填写结果，请核对输入框。不要重复粘贴。"}
        if is_wechat:
            if result.get("unverified") or result.get("attempted") and not result.get("ok"):
                result = {**result, "ok": False, "needsFront": False, "unverified": True}
            duration = time.monotonic() - fill_started
            stage = observe(result, duration, bool(query.get("chatProof")))
            if getattr(self, "feedback", None):
                self.feedback.count(f"wechat.fill.{stage}", duration)
        if result.get("needsFront") and not result.get("attempted"):
            return {**result, **waiting}
        if (is_wechat and job and not pending and current() and result.get("attempted") is False
                and not result.get("ok") and not result.get("unverified")
                and stage in ("header", "editor", "focus", "window", "interrupted", "clipboard", "permission", "selection")):
            job.unplaced_wechat = text
        if (is_wechat and job and not pending and current() and result.get("unverified")
                and result.get("filesAttempted") and result.get("textAttempted") is False):
            # The files may already be there. A caption known never to have
            # been tried can still be copied without repeating the file batch.
            job.unplaced_wechat = text
        if is_wechat and job and (result.get("ok") or result.get("attempted") or result.get("unverified")):
            if not result.get("ok"):
                job.paste_receipts[scope, "uncertain"] = result
            for receipt in receipts:
                flag = "filesAttempted" if receipt[1] == "file" else "textAttempted"
                if result.get(flag, True):
                    job.paste_receipts[receipt] = result
        if result.get("ok") and is_wechat and text and asked and (not chat or same_chat(chat, asked["name"])):
            self._remember_draft(text, asked, filled=True)
        return result

    async def _propose(self, original, edited, summary, job):
        source, copy = Path(original).expanduser(), Path(edited).expanduser()
        # Every touch of these files runs in a thread: the system may stop to ask the owner for a folder, and nothing else should wait for that.
        problem = await asyncio.to_thread(change_problem, source, copy)
        if problem:
            return self._reply(problem, ok=False)
        # The original is backed up before anything happens, so this goes ahead without a card. What changed is in the answer.
        backup = await asyncio.to_thread(back_up, source)
        # The card's 看副本 leaves the copy open beside the original. It has done its job; if it won't go, nothing depends on it.
        await self.native("closeDocument", timeout=25, document=str(copy), held=True)
        close = await self._unless_needs_front(job, "closeDocument", timeout=25, document=str(source))
        if not close.get("ok"):
            if close.get("closing"):  # It may close late: the owner keeps their document either way.
                await self.native("openDocument", timeout=15, document=str(source), app=close.get("app"))
            return self._reply(close.get("error", "关不掉原文档，没有替换"), ok=False)
        problem = await asyncio.to_thread(replace_file, source, copy)
        opened = await self.native("openDocument", timeout=15, document=str(source), app=close.get("app"))
        if problem:
            return self._reply(f"替换失败（{problem}），原文件没动，已重新打开。", ok=False)
        if not opened.get("ok"):
            return self._reply(f"已替换，但没能重新打开：{opened.get('error') or '没有回应'}。原文件备份在 {backup}", ok=False)
        job.touched.add(str(source))
        return self._reply(f"已替换并重新打开，原文件备份在 {backup}")

    def _private_names(self, job):
        return (OWNER, *(CONFIG.get("calls") or []), (job.chat or {}).get("name"), (job.window or {}).get("title"))
