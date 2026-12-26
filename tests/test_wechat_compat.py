"""Mac WeChat regressions. Reuse the isolated brain and public cases from test_turns and wechat_fill.swift."""
import asyncio
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_turns as scenes


class WeChatCompatibility(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        scenes.Inside.setUpClass()
        cls.addClassCleanup(scenes.Inside.tearDownClass)

    async def asyncSetUp(self):
        self.tako = scenes.Inside.server.Companion(None)
        self.tako.loop = asyncio.get_running_loop()
        self.addAsyncCleanup(self.tako.runtime.close)
        self.app = scenes.Inside.server.WECHAT
        self.window = {"app": "微信", "bundle": self.app, "id": "9", "title": "微信"}
        self.title = "产品讨论组 (12)"
        self.text = "周三下午两点开产品评审，每人准备一页纸。"
        self.enterContext(patch("chats.HAS_WECHAT", False))
        self.enterContext(patch("chats.reader.WXEXPORT", None))
        self.enterContext(patch("hands.HAS_WECHAT", False))
        await self.tako.stick(self.window)
        await self.tako.follow_header([self.title], window_id="9")
        self.job = scenes.Inside.turns.Job(self.tako.chat, self.tako.events, self.window)

    async def test_panel_generation_is_checked_on_the_loop_before_any_native_work(self):
        calls = []
        async def native(command, **args):
            calls.append(command)
            return {"ok": False}
        self.tako.native = native
        shown = self.tako.generation
        await self.tako.stick({**self.window, "id": "10"})
        await self.tako.follow_header([self.title], window_id="10")
        calls.clear()
        self.assertNotEqual(self.tako.generation, shown)
        result = await self.tako.fill(self.text, panel_generation=shown)
        self.assertTrue(result["targetChanged"])
        self.assertFalse(result["attempted"])
        self.assertEqual(calls, [])

    async def test_panel_wait_has_a_reason_and_a_bound_even_when_the_pointer_never_settles(self):
        # The local receipt took 9175 ms (8473 ms after the header match),
        # reached no paste and used to lose the final reason as "other".
        details = []
        async def native(command, **args):
            if command == "resolve":
                return dict(self.window, ok=True, stuck=True)
            if command == "bringForward":
                return {"ok": True}
            if command == "titles":
                return {"ok": True, "lines": [self.title]}
            self.assertEqual(command, "fill")
            details.append(args)
            return {"ok": False, "needsFront": True, "attempted": False,
                    "why": "hand_moving", "error": "微信在前台但用户的手一直在动"}
        self.tako.native = native
        with patch("hands.note_metric") as note, patch.object(self.tako.feedback, "handover") as counted:
            result = await self.tako.fill(self.text, panel_generation=self.tako.generation)
        counted.assert_called_once()
        self.assertEqual(counted.call_args.args[:4], ("panel", "hand_moving", "stopped", "text"))
        self.assertEqual(counted.call_args.kwargs["waits"], 2)
        self.assertGreaterEqual(counted.call_args.args[4], counted.call_args.kwargs["native"])
        self.assertFalse(result["ok"])
        self.assertEqual(result.get("stage"), "hand_moving")
        self.assertFalse(result["attempted"])
        self.assertFalse(result.get("needsFront"))
        self.assertFalse(self.tako.held)
        self.assertLessEqual(len(details), 2)
        self.assertTrue(details[0].get("panelStarted"))
        self.assertTrue(all(c["panelStarted"] == details[0]["panelStarted"] for c in details))
        receipts = [c.kwargs for c in note.call_args_list if c.kwargs["kind"] == "wechat_fill"]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["stage"], "hand_moving")
        self.assertEqual(receipts[0]["waits"], len(details))
        self.assertTrue(receipts[0]["proof"])
        self.assertFalse(receipts[0]["queued"])
        self.assertNotIn(self.text, json.dumps(receipts, ensure_ascii=False))
        self.assertNotIn(self.title, json.dumps(receipts, ensure_ascii=False))

    async def test_old_press_never_activates_another_chat_or_reads_its_title(self):
        for wrong_id in (False, True):
            commands = []
            async def native(command, **kwargs):
                commands.append(command)
                if command == "resolve":
                    return dict(self.window, id="10" if wrong_id else "9", ok=True, stuck=True)
                self.assertEqual(command, "bringForward")
                self.assertIn("panelStarted", kwargs)
                return {"ok": False, "stage": "cancelled", "attempted": False}
            self.tako.native = native
            with patch.object(self.tako.feedback, "handover") as counted:
                result = await self.tako.fill(self.text, panel_generation=self.tako.generation)
            self.assertEqual(commands, ["resolve"] if wrong_id else ["resolve", "bringForward"])
            self.assertFalse(result["attempted"])
            counted.assert_called_once()
            self.assertEqual(counted.call_args.args[1], "window" if wrong_id else "cancelled")

    async def test_visible_title_is_a_match_even_without_message_access(self):
        with patch.object(self.tako.feedback, "count") as count:
            self.tako.looking(self.app, selection=True)
            await self.tako.follow_header(["文件传输助手"], window_id="9")
            self.assertTrue(self.tako.chat["unreadable"])
            self.assertTrue(self.tako.chat["visible"])
            self.tako.looking(self.app, selection=False)
            await self.tako.follow_header(["文件传输助手"], window_id="9")
            self.tako.looking(self.app, selection=True)
            await self.tako.follow_header([], window_id="9")
            self.tako.looking(self.app, selection=True)
            await self.tako._confirm(None, "looking")
            self.assertEqual([a.args[0] for a in count.call_args_list if a.args[0].startswith("wx.match.")],
                             ["wx.match.visible", "wx.match.unreadable", "wx.match.unreadable"])

    async def test_only_the_current_panel_can_select_a_chat(self):
        import http.client
        import secrets
        import routes

        token = secrets.token_hex(16)
        original = routes.ThreadingHTTPServer

        def server(*args):
            instance = original(*args)
            self.addCleanup(instance.server_close)
            self.addCleanup(instance.shutdown)
            return instance

        with patch.object(routes, "ThreadingHTTPServer", server):
            port = routes.serve(self.tako, token, 0)

        def choose(**fields):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
            try:
                body = {"username": "xiaolin", "name": "小林", **fields}
                client.request("POST", "/attach?t=" + token, json.dumps(body))
                return json.loads(client.getresponse().read())["ok"]
            finally:
                client.close()

        with patch.object(routes, "HAS_WECHAT", True), patch.object(self.tako.greetings, "chat_lines_are_old", return_value=False):
            before = self.tako.generation
            self.assertFalse(await asyncio.to_thread(choose))
            self.tako.looking(self.app, selection=True)
            self.assertFalse(await asyncio.to_thread(choose, gen=before))
            await self.tako.follow_header([], window_id="9")
            current = self.tako.generation
            self.assertNotEqual(before, current)
            self.assertFalse(await asyncio.to_thread(choose, gen=before))
            self.assertTrue(self.tako.snapshot()["unknown"])
            self.assertTrue(await asyncio.to_thread(choose, gen=current))
            self.assertEqual(self.tako.snapshot()["chat"], "小林")
            self.assertFalse(await asyncio.to_thread(choose, gen=current))

    async def test_a_group_caption_can_name_the_panel_but_cannot_replace_a_fresh_paste_check(self):
        newer = "产品讨论组 (13)"
        self.tako.looking(self.app, seq=["panel", 2], selection=True)
        await self.tako.follow_header([newer], seq=["panel", 4], window_id="9")
        await self.tako.follow_header([self.title], seq=["panel", 3], window_id="9")
        self.assertEqual(self.tako.snapshot()["chat"], newer)
        commands = []

        async def native(command, **kwargs):
            commands.append(command)
            if command == "resolve":
                return dict(self.window, ok=True, stuck=True)
            if command == "bringForward":
                return {"ok": True}
            self.assertEqual(command, "titles")
            return {"ok": False, "pictureUnavailable": True}

        self.tako.native = native
        result = await self.tako.fill(self.text, panel_generation=self.tako.generation)
        self.assertFalse(result["attempted"])
        self.assertEqual(result["stage"], "header_empty")
        self.assertEqual(commands, ["resolve", "bringForward", "titles"])
        self.assertFalse(self.tako.held)
        self.tako.looking(self.app, seq=["panel", 5], selection=True)
        await self.tako.follow_header([], seq=["panel", 6], window_id="9")
        self.assertTrue(self.tako.snapshot()["unknown"])
        self.assertNotEqual(self.tako.snapshot()["chat"], newer)

    async def test_reader_loading_recovers_only_the_current_window_without_a_handover(self):
        self.tako.looking(self.app, selection=True)
        with patch.object(self.tako.feedback, "count") as count:
            await self.tako.follow_header([], window_id="9", reader_loading=True)
            self.assertTrue(self.tako.snapshot()["wechat_preparing"])
            self.assertEqual(count.call_args.args[0], "wx.match.preparing")
            await self.tako.follow_header([self.title], window_id="10")
            self.assertTrue(self.tako.snapshot()["wechat_preparing"])
            await self.tako.follow_header([self.title], window_id="9")
            self.assertFalse(self.tako.snapshot()["wechat_preparing"])
            self.assertEqual(self.tako.chat["name"], self.title)
            self.assertEqual([a.args[0] for a in count.call_args_list if a.args[0].startswith("wx.match.")],
                             ["wx.match.preparing"])
        commands = []
        async def native(command, **kwargs):
            commands.append(command)
            if command == "resolve":
                return dict(self.window, ok=True, stuck=True)
            if command == "bringForward":
                return {"ok": True}
            self.assertEqual(command, "titles")
            return {"ok": False, "readerLoading": True}
        self.tako.native = native
        with patch.object(self.tako.feedback, "handover") as counted:
            result = await self.tako.fill(self.text, panel_generation=self.tako.generation)
        self.assertEqual(commands, ["resolve", "bringForward", "titles"])
        self.assertFalse(result["attempted"])
        self.assertEqual(result["stage"], "reader_loading")
        self.assertFalse(self.tako.held)
        counted.assert_called_once()
        self.assertEqual(counted.call_args.args[:4], ("panel", "reader_loading", "stopped", "text"))

    def test_daily_check_separates_unexplained_waits_from_success_after_a_pause(self):
        health = __import__("guards").handover_health
        older = dict(kind="wechat_fill", stage="other", t=1, elapsed_ms=9175, native_ms=8473,
                     proof=True, attempted=False, queued=False, uncertain=False, verified=False)
        recovered = dict(older, stage="verified", button=True, t=2, waits=1, elapsed_ms=743,
                         attempted=True, verified=True, native_ms=620)
        data = health([older, recovered], 1)
        self.assertEqual(data["unclassified_waits"], 1)
        self.assertEqual(data["waits_recovered"], 1)
        self.assertEqual(data["panel_requests"], data["panel_verified"])
        self.assertEqual(data["violations"], 0)
        self.assertNotIn("unclassified_waits", health([older], 2))
        for unsafe in (dict(older, queued=True, uncertain=True), dict(older, queued=True, button=True),
                       dict(older, waits=3, button=True), dict(recovered, proof=False)):
            self.assertEqual(health([unsafe], 1)["violations"], 1)

    async def test_panel_does_not_reclick_the_editor_or_reclaim_focus(self):
        for why, extra in (("hand_moving", {"clicked": True}), ("covered", {}),
                           ("not_front", {}), ("sibling", {}), ("interrupted", {})):
            calls = []
            async def native(command, **args):
                calls.append(command)
                return {"ok": False, "needsFront": True, "attempted": False, "why": why, **extra}
            self.tako.native = native
            result = await self.tako._unless_needs_front(None, "fill", chatProof=[self.title], _current=lambda: True)
            self.assertEqual(calls, ["fill"])
            self.assertEqual(result.get("stage"), why)
            self.assertFalse(result.get("needsFront"))
            self.assertFalse(result["attempted"])

    async def test_panel_revalidates_after_wait_before_even_requesting_the_second_hand(self):
        calls = []
        live = True
        async def native(command, **args):
            calls.append(command)
            return {"ok": False, "needsFront": True, "attempted": False, "why": "hand_moving"}
        async def switched(_):
            nonlocal live
            live = False
        self.tako.native = native
        with patch("hands.asyncio.sleep", switched):
            result = await self.tako._unless_needs_front(None, "fill", chatProof=[self.title], _current=lambda: live)
        self.assertEqual(calls, ["fill"])
        self.assertEqual(result["stage"], "cancelled")
        self.assertFalse(result.get("needsFront"))
        self.assertFalse(result["attempted"])

    async def test_background_fill_never_gets_the_owners_button_privilege(self):
        seen = []
        async def native(command, **args):
            if command == "resolve":
                return dict(self.window, ok=True, stuck=True)
            if command == "titles":
                return {"ok": True, "lines": [self.title]}
            seen.append(args)
            return {"ok": True, "attempted": True}
        self.tako.native = native
        result = await self.tako.fill(self.text, job=self.job)
        self.assertTrue(result["ok"])
        self.assertEqual(len(seen), 1)
        self.assertNotIn("panelStarted", seen[0])

    async def test_switch_while_submitting_does_not_move_the_question_or_stop_the_next_task(self):
        generation = self.tako.generation
        shown = self.tako.chat["username"]
        self.tako.looking(self.app)
        pending = asyncio.create_task(asyncio.to_thread(self.tako.ask, self.text, shown=shown, generation=generation))
        await asyncio.sleep(.06)
        self.assertFalse(pending.done())
        await self.tako.follow_header(["文件传输助手"], window_id="9")
        self.assertFalse(await pending)
        self.assertFalse(self.tako.active)
        self.assertNotIn(self.text, [e.get("text") for e in self.tako.events])
        with patch.object(self.tako, "_drop_fills") as clear:
            await self.tako.stop(panel_generation=generation)
            clear.assert_not_called()
        self.assertEqual(self.tako.chat["name"], "文件传输助手")

    async def test_delayed_panel_request_cannot_follow_a_same_name_to_another_window(self):
        generation = self.tako.generation
        shown = self.tako.chat["username"]
        await self.tako.stick({**self.window, "id": "10"})
        await self.tako.follow_header([self.title], window_id="10")
        self.assertFalse(await asyncio.to_thread(self.tako.ask, self.text, shown=shown, generation=generation))
        self.assertFalse(self.tako.active)
        self.assertFalse(self.tako.events)

    async def test_current_panel_request_after_a_short_refresh_preserves_its_recipient(self):
        generation = self.tako.generation
        shown = self.tako.chat["username"]
        self.tako.looking(self.app, selection=False)
        with patch.object(scenes.Inside.server.greet, "secret", return_value=self.title):
            accepted = asyncio.create_task(asyncio.to_thread(self.tako.ask, self.text, shown=shown, generation=generation))
            await asyncio.sleep(.06)
            self.tako.stop_looking()
            self.assertTrue(await accepted)
            await asyncio.sleep(0)
        self.assertEqual([e.get("text") for e in self.tako.events if e.get("role") == "owner"], [self.text])

    async def test_same_name_reselected_while_the_native_hand_waits(self):
        # After the title check, the native hand waits for the pointer. The
        # panel can open another same-named group before it takes the clipboard.
        permission = []

        async def native(command, **args):
            if command == "resolve":
                return dict(self.window, ok=True, stuck=True)
            if command == "titles":
                return {"ok": True, "lines": [self.title]}
            self.assertEqual(command, "fill")
            current = args["_current"]
            permission.append(current())
            self.tako.looking(self.app, selection=True)
            permission.append(current())
            await self.tako.follow_header([self.title], window_id="9")
            permission.append(current())
            return {"ok": False, "attempted": False, "stage": "header"}

        self.tako.native = native
        result = await self.tako.fill(self.text, job=self.job)
        self.assertEqual(permission, [True, False, False])
        self.assertFalse(result["ok"])
        self.assertFalse(self.tako.held)

    async def test_late_settle_does_not_attach_an_old_window_to_a_new_one(self):
        # A title read started before the current window and click changed.
        async def native(command, **args):
            self.assertEqual(command, "titles")
            await self.tako.stick(dict(self.window, id="10"))
            await self.tako.follow_header(["小林"], window_id="10")
            return {"ok": True, "lines": [self.title]}

        self.tako.native = native
        await self.tako.settle_chat()
        self.assertEqual(self.tako.chat["name"], "小林")
        self.assertEqual(self.tako.chat["visible_window"], "10")

    async def test_near_name_or_secondary_title_does_not_select_a_recipient(self):
        name = "产品讨论组"
        room = {"username": "project@chatroom", "name": name}
        with patch("chats.HAS_WECHAT", True), patch("chats.reader.WXEXPORT", scenes.Inside.home):
            self.tako._index_names = lambda: {name: [room]}
            self.tako._sessions = lambda: {room["username"]: 1}
            self.assertTrue(self.tako.fill_target(name, [self.title], [], room))
            for target in (room, None):
                self.assertFalse(self.tako.fill_target(name, ["产品讨论群 (12)"], [self.title], target))
                self.assertFalse(self.tako.fill_target(name, ["小林", self.title], [], target))
            with patch.object(self.tako, "_index_names", side_effect=PermissionError):
                self.assertFalse(self.tako.fill_target(name, [self.title], [], room))
        person = {"username": "xiaolin", "name": "小林"}
        self.assertFalse(self.tako.fill_target("小林", ["小林"], [], person), "lost reader")

    async def test_truncation_is_never_a_shorter_room_or_a_name_only_address(self):
        # The visible prefix is also a complete name in the contact list.
        prefix = "产品讨论组"
        small = {"username": "g3@chatroom", "name": prefix}
        large = {"username": "g6@chatroom", "name": prefix + "1"}
        self.tako._index_names = lambda: {c["name"]: [c] for c in (small, large)}
        self.tako.groups = {"sizes": {small["username"]: 3, large["username"]: 6}}
        self.tako.groups_stamp = (1,)
        partial = [prefix + "… (6)"]
        self.assertFalse(self.tako.fill_target(prefix, partial, []))
        self.assertIsNone(self.tako.open_chat(partial))
        with patch("chats.HAS_WECHAT", True), patch("chats.reader.WXEXPORT", scenes.Inside.home), \
             patch("chats.reader.contact_signature", return_value=(1,)):
            self.assertEqual(self.tako.open_chat(partial), large)
            self.assertTrue(self.tako.fill_target(large["name"], partial, [], large))
            self.assertFalse(self.tako.fill_target(prefix, partial, [], small))
            self.assertFalse(self.tako.fill_target(prefix, partial, []))
            self.assertIsNone(self.tako.open_chat([prefix + "..."]))
            self.tako.groups["sizes"][small["username"]] = 6
            self.assertIsNone(self.tako.open_chat(partial))
            self.assertFalse(self.tako.fill_target(large["name"], partial, [], large))

    async def test_closed_window_keeps_the_queued_text_available_without_pasting(self):
        callbacks, messages = [], []
        self.tako._later = callbacks.append
        self.tako._say_to_owner = lambda _, text, mark: messages.append(text)
        self.tako._tell_threads = lambda *a, **kw: None

        async def native(command, **args):
            self.assertIn(command, ("isBack", "followDone"))
            return {"error": "窗口已关闭"}

        self.tako.native = native
        key = self.tako._fill_key(self.job, "9", self.title)
        self.tako._hold_fill(key, self.text, [], "9", None, self.job, "微信")
        with patch.object(self.tako.feedback, "handover") as counted:
            await callbacks.pop()
        counted.assert_called_once()
        self.assertEqual(counted.call_args.args[:4], ("queue", "window", "stopped", "text"))
        self.assertFalse(self.tako.held)
        self.assertEqual(__import__("guards").last_draft(messages[-1]), self.text)

    async def test_a_cached_unnamed_room_is_not_proof_after_losing_access(self):
        self.tako._index_names = lambda: {}
        self.tako._sessions = lambda: {}
        self.tako.groups = {"unnamed": [("g3@chatroom", 3, ["阿青", "老马"])]}
        self.tako.groups_stamp = (1,)
        title = ["阿青、老马(3)"]
        with patch("chats.HAS_WECHAT", True), patch("chats.reader.WXEXPORT", scenes.Inside.home), \
             patch("chats.reader.contact_signature", return_value=(1,)) as signature:
            room = self.tako.open_chat(title)
            self.assertEqual(room["username"], "g3@chatroom")
            self.assertTrue(self.tako.fill_target(room["name"], title, [], room))
            signature.side_effect = PermissionError
            self.assertFalse(self.tako.fill_target(room["name"], title, [], room))
            self.assertNotEqual((self.tako.open_chat(title) or {}).get("username"), room["username"])

    async def test_files_not_verified_leave_only_a_never_attempted_caption(self):
        files = [str(scenes.ROOT / "docs/assets/icon.png")]
        for attempted in (False, True):
            calls = []
            job = scenes.Inside.turns.Job(self.tako.chat, self.tako.events, self.window)

            async def native(command, **args):
                if command == "resolve":
                    return dict(self.window, ok=True, stuck=True)
                if command == "titles":
                    return {"ok": True, "lines": [self.title]}
                self.assertEqual(command, "fill")
                calls.append(command)
                return {"ok": False, "attempted": True, "filesAttempted": True, "textAttempted": attempted,
                        "unverified": True, "error": "请核对附件"}

            self.tako.native = native
            for _ in range(2):
                result = await self.tako.fill(self.text, files=files, job=job)
                self.assertTrue(result["unverified"])
            self.assertEqual(calls, ["fill"])
            shown = self.tako._with_unplaced_draft(job, result["error"])
            self.assertEqual(__import__("guards").last_draft(shown) or "", "" if attempted else self.text)


@unittest.skipUnless(shutil.which("swiftc"), "needs Swift")
class NativeCompatibility(unittest.TestCase):
    def test_header_and_editor(self):
        # Timings and dimensions measured on the main window. Only public
        # names, text and real project files are used to exercise the draft.
        harness = r'''
import Foundation
import QuartzCore
import ApplicationServices
@_silgen_name("_AXUIElementGetWindow")
func _AXUIElementGetWindow(_ element: AXUIElement, _ id: UnsafeMutablePointer<CGWindowID>) -> AXError
@main struct Checks {
    static func main() async {
        // A nonactivating panel can be key while the host is still frontmost.
        for code: Int64 in [36, 48, 76, 125, 126, 49, 53, 0] {
            precondition(ChatHeaderInput.key(code, panelKey: true, weChat: true) == .ignore)
            precondition(ChatHeaderInput.key(code, panelKey: true, weChat: false) == .ignore)
            let routed = ChatHeaderInput.key(code, panelKey: false, weChat: true)
            precondition(routed == ([36, 48, 76, 125, 126].contains(code) ? .selection : .refresh))
        }
        precondition(ChatHeaderInput.pointer(onPanel: true, onTarget: false, primary: false) == .ignore)
        precondition(ChatHeaderInput.pointer(onPanel: false, onTarget: true, primary: true) == .selection)
        precondition(ChatHeaderInput.pointer(onPanel: false, onTarget: true, primary: false) == .refresh)
        let title = ["产品讨论组 (12)"]
        let text = "周三下午两点开产品评审，每人准备一页纸。"
        let first = String(text.prefix(6)), rest = String(text.dropFirst(6))
        let draft = WeChatDraft(proof: title, files: [], text: text, textAttempted: true)
        precondition(draft.alreadyPresent(in: [first, rest]))
        precondition(draft.alreadyPresent(in: ["PNG", first, rest, "GIF"]))
        precondition(!draft.alreadyPresent(in: [first, String(rest.dropLast())]))
        precondition(!draft.verified(before: [first, rest], after: [text]))
        precondition(draft.verified(before: [], after: [first, rest]))
        let mixed = WeChatDraft(proof: title, files: [], text: text + "\n" + text, textAttempted: true)
        precondition(mixed.alreadyPresent(in: [first, rest, first, rest]))
        precondition(mixed.verified(before: [], after: [first, rest, first, rest]))
        precondition(!mixed.verified(before: [], after: [first, rest, first, String(rest.dropLast())]))
        let asset = URL(fileURLWithPath: "docs/assets/icon.png")
        precondition(FileManager.default.fileExists(atPath: asset.path))
        let batch = WeChatDraft(proof: title, files: [asset.path], text: text, filesAttempted: true, textAttempted: true)
        precondition(batch.verified(before: [], after: [asset.lastPathComponent, first, rest], withFiles: [asset.lastPathComponent]))
        precondition(!batch.verified(before: [], after: [first, rest], withFiles: [asset.lastPathComponent]))
        let search: WeChatHeaderLayout.Observation = (156, 195, 20/62, 34/62, "Q 搜索", [])
        let chat: WeChatHeaderLayout.Observation = (316, 427, 19/62, 34/62, title[0], [])
        let menu: WeChatHeaderLayout.Observation = (716, 732, 19/62, 34/62, "更多", [])
        let above: WeChatHeaderLayout.Observation = (316, 427, 0, 12/62, "微信", [])
        let result = WeChatHeaderLayout.read([above, search, menu, chat], width: 758, known: 0)
        precondition(result.lines == title)
        var icon = search; icon.text = "O 搜索"
        var left = chat; left.text = "产品"; left.right = 348; left.others = ["产品组"]
        var right = chat; right.text = "讨论组"; right.x = 350; right.right = 398
        var count = chat; count.text = "(12)"; count.x = 405
        let pieces = WeChatHeaderLayout.read([icon, right, left, count, menu], width: 758, known: 480)
        precondition(pieces.lines == title && pieces.others.isEmpty && pieces.listEnd < left.x)
        precondition(WeChatHeaderLayout.read([icon, count, menu], width: 758, known: 0).lines.isEmpty)
        precondition(WeChatCaption.group(title[0]) == title[0])
        precondition(WeChatCaption.group("产品讨论组（12）") == "产品讨论组（12）")
        for excluded in ["微信", "微信 (3)", "WeChat (12)", "Weixin（3）", "聊天 (5)", "搜索", "(12)", "产品… (12)", "产品\n讨论组 (12)"] {
            precondition(WeChatCaption.group(excluded) == nil)
        }
        let panel = CGRect(x: 0, y: 0, width: 758, height: 700)
        let box = CGRect(x: 316, y: 19, width: 111, height: 15)
        precondition(WeChatCaption.heading(box, in: panel))
        // The control holding the title can span all 52 pt of the bar.
        let fullBar = CGRect(x: 316, y: 0, width: 148, height: 52)
        precondition(WeChatCaption.heading(fullBar, in: panel))
        precondition(WeChatCaption.heading(fullBar.offsetBy(dx: 0, dy: 1), in: panel))
        precondition(WeChatCaption.heading(CGRect(x: 301, y: 0, width: 146, height: 54), in: panel))
        precondition(!WeChatCaption.heading(fullBar.offsetBy(dx: 0, dy: 3), in: panel))
        precondition(!WeChatCaption.heading(fullBar.offsetBy(dx: -314, dy: 0), in: panel))
        // A member count is often exposed as a very short label of its own.
        let suffix = CGRect(x: 430, y: 19, width: 21, height: 15)
        precondition(WeChatCaption.heading(suffix, in: panel))
        precondition(!WeChatCaption.heading(suffix.offsetBy(dx: 0, dy: 45), in: panel))
        precondition(WeChatCaption.label(value: "", title: nil, description: "产品讨论组 (12)") == "产品讨论组 (12)")
        precondition(WeChatCaption.label(value: "产品讨论组 (13)", title: "产品讨论组 (12)", description: nil) == nil)
        precondition(WeChatCaption.label(value: "产品讨论组", title: nil, description: "文本") == "产品讨论组")
        precondition(WeChatCaption.label(value: nil, title: nil, description: "微信 (3)") == nil)
        precondition(WeChatCaption.label(value: nil, title: "", description: "通讯录") == nil)
        precondition(WeChatCaption.label(value: "(8)", title: nil, description: nil) == "(8)")
        precondition(!WeChatCaption.heading(box.offsetBy(dx: 0, dy: 45), in: panel))
        precondition(!WeChatCaption.heading(box.offsetBy(dx: -300, dy: 0), in: panel))
        // Exercise the actual pixel classifier with the dimensions of the
        // Retina strip, including row padding, transparency and clipped corners.
        let bitmap = CGContext(data: nil, width: 1516, height: 124, bitsPerComponent: 8, bytesPerRow: 1536 * 4,
            space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        let all = CGRect(x: 0, y: 0, width: 1516, height: 124)
        func rejectBlank() {
            let empty = bitmap.makeImage()!
            precondition(WindowPixels(empty)?.hasContent == false)
            precondition(Skin(wechatHeader: empty) == nil)
        }
        bitmap.clear(all)
        rejectBlank()
        bitmap.setFillColor(gray: 0, alpha: 1)
        bitmap.addPath(CGPath(roundedRect: all, cornerWidth: 20, cornerHeight: 20, transform: nil))
        bitmap.fillPath()
        rejectBlank()
        bitmap.setFillColor(red: 0.03, green: 0.04, blue: 0.05, alpha: 1)
        bitmap.fill(all)
        bitmap.setFillColor(gray: 0.3, alpha: 1)
        bitmap.fill(CGRect(x: 0, y: 0, width: 1516, height: 2))
        rejectBlank()
        precondition(Skin(systemDark: false).paper == [255, 255, 255])
        precondition(Skin(systemDark: true).dark)
        // The same material across the strip can vary in opacity. Do not
        // confuse premultiplication with ink, or discard text on glass.
        bitmap.clear(all)
        for (index, opacity) in [0.68, 0.82, 0.98].enumerated() {
            bitmap.setFillColor(gray: 1, alpha: CGFloat(opacity))
            bitmap.fill(CGRect(x: index * 506, y: 0, width: 506, height: 124))
        }
        rejectBlank()
        bitmap.setFillColor(gray: 0, alpha: 1)
        bitmap.fill(CGRect(x: 632, y: 56, width: 222, height: 30))
        let glass = bitmap.makeImage()!
        precondition(WindowPixels(glass)?.hasContent == true)
        precondition(Skin(wechatHeader: glass)?.paper == [255, 255, 255])
        for dark in [true, false] {
            bitmap.clear(all)
            bitmap.setFillColor(gray: dark ? 0.13 : 1, alpha: 1)
            bitmap.fill(all.insetBy(dx: 26, dy: 0))
            bitmap.setFillColor(gray: dark ? 1 : 0, alpha: 1)
            bitmap.fill(CGRect(x: 632, y: 56, width: 222, height: 30))
            let valid = bitmap.makeImage()!
            precondition(WindowPixels(valid)?.hasContent == true)
            let sampled = Skin(wechatHeader: valid)!
            precondition(sampled.dark == dark && sampled.paper.min()! > 0)
            if !dark { precondition(sampled.paper == [255, 255, 255]) }
        }
        let a = WeChatHeaderRound.titleStamp((1, title, [], result.listEnd))
        let b = WeChatHeaderRound.titleStamp((2, title, ["小林"], result.listEnd))
        precondition(a != nil && a == b)
        precondition(a != WeChatHeaderRound.titleStamp((2, ["产品讨论组 (13)"], [], result.listEnd)))
        var round = WeChatHeaderRound()
        let start = round.observe(band: a, sent: 0, waiting: true, elapsed: 0.592, duration: 0.469)
        precondition(start.send && !start.settled && (start.delay ?? 1) < 0.12)
        let end = round.observe(band: b, sent: a!, waiting: true, elapsed: 0.806, duration: 0.105)
        precondition(end.send && end.settled && end.delay == nil)
        // On this Mac two reads finished without a picture, and the window
        // exposed only system buttons. A selection doesn't need to spend the
        // entire OCR deadline in that state. Never cache it for another event.
        func missing(_ before: WeChatCaption.State, _ after: WeChatCaption.State,
                     hidden: Bool = true, blank: Bool = true, loading: Bool = false) -> Bool {
            WeChatCaption.noTitleSource(before: before, after: after, hidden: hidden,
                                         missingFrame: blank, preparing: loading)
        }
        let noTitleSource = missing(.noHeading, .noHeading)
        precondition(noTitleSource && missing(.noControls, .noControls))
        precondition(!missing(.noHeading, .heading) && !missing(.noControls, .noHeading))
        precondition(!missing(.noHeading, .noHeading, hidden: false))
        precondition(!missing(.noHeading, .noHeading, blank: false))
        precondition(!missing(.noHeading, .noHeading, loading: true))
        for state: WeChatCaption.State in [.unavailable, .noWindow, .incomplete, .ambiguous, .heading] {
            precondition(!missing(state, state))
        }
        // Repeated protected-window failures on this Mac: 51 stream starts
        // with no title. A real frame, even without OCR text, restores reads.
        var pictures = WeChatPicturePolicy()
        var starts = 0
        for _ in 0..<51 {
            if pictures.permits(pid: 2, window: 9, hidden: true) {
                starts += 1
                pictures.record(pid: 2, window: 9, hidden: true, missing: true)
            }
        }
        precondition(starts == 2)
        precondition(pictures.permits(pid: 2, window: 10, hidden: true))
        precondition(pictures.permits(pid: 3, window: 9, hidden: true))
        precondition(!pictures.permits(pid: 2, window: 9, hidden: true))
        pictures.retry(pid: 2, window: 9)
        precondition(pictures.permits(pid: 2, window: 9, hidden: true))
        pictures.record(pid: 2, window: 9, hidden: true, missing: true)
        precondition(!pictures.permits(pid: 2, window: 9, hidden: true))
        pictures.record(pid: 2, window: 9, hidden: true, missing: false)
        pictures.record(pid: 2, window: 9, hidden: true, missing: true)
        precondition(pictures.permits(pid: 2, window: 9, hidden: true))
        pictures.record(pid: 2, window: 9, hidden: true, missing: true)
        precondition(pictures.permits(pid: 2, window: 9, hidden: false))
        precondition(pictures.permits(pid: 2, window: 9, hidden: true))
        var hidden = WeChatHeaderRound(selection: true)
        let stop = hidden.observe(band: nil, sent: a!, waiting: true, elapsed: 0.806, duration: 0.679, noSource: noTitleSource)
        precondition(stop.send && stop.unreadable && stop.settled && stop.delay == nil)
        var transient = WeChatHeaderRound(selection: true)
        let tryAgain = transient.observe(band: nil, sent: a!, waiting: true, elapsed: 0.806, duration: 0.679)
        precondition(!tryAgain.send && !tryAgain.settled && tryAgain.delay != nil)
        let returned = transient.observe(band: a, sent: 0, waiting: true, elapsed: 1.11, duration: 0.105)
        precondition(returned.send && !returned.settled && !returned.unreadable)
        let confirm = transient.observe(band: b, sent: a!, waiting: true, elapsed: 1.31, duration: 0.105)
        precondition(confirm.send && confirm.settled && !confirm.unreadable)
        var repaint = WeChatHeaderRound(selection: true)
        let tooEarly = repaint.observe(band: nil, sent: 0, waiting: true, elapsed: 0.396, duration: 0.059, noSource: true)
        precondition(!tooEarly.settled && tooEarly.delay != nil)
        _ = repaint.observe(band: a, sent: 0, waiting: true, elapsed: 0.806, duration: 0.105)
        let interrupted = repaint.observe(band: nil, sent: a!, waiting: true, elapsed: 1.76, duration: 0.679, noSource: true)
        precondition(!interrupted.settled && interrupted.delay != nil)
        var redraw = WeChatHeaderRound()
        _ = redraw.observe(band: a, sent: a!, waiting: true, elapsed: 0.126, duration: 0.061)
        let old = redraw.observe(band: b, sent: a!, waiting: true, elapsed: 0.396, duration: 0.059)
        precondition(old.send && old.settled && old.delay != nil)
        var slowList = WeChatHeaderRound(selection: true)
        _ = slowList.observe(band: a, sent: a!, waiting: true, elapsed: 0.126, duration: 0.061)
        _ = slowList.observe(band: b, sent: a!, waiting: true, elapsed: 0.396, duration: 0.059)
        let lastCheck = slowList.observe(band: b, sent: a!, waiting: false, elapsed: 0.91, duration: 0.059)
        precondition(!lastCheck.send && lastCheck.delay != nil)
        let late = slowList.observe(band: 43, sent: a!, waiting: false, elapsed: 1.76, duration: 0.061)
        let newTitle = slowList.observe(band: 43, sent: 43, waiting: false, elapsed: 1.98, duration: 0.061)
        precondition(late.send && !late.settled && newTitle.send && newTitle.settled && newTitle.delay == nil)
        let editClick = redraw.observe(band: b, sent: a!, waiting: false, elapsed: 0.92, duration: 0.059)
        precondition(!editClick.send && editClick.delay == nil)
        let window = CGRect(x: -800, y: 80, width: 800, height: 530)
        let spot = WeChatDraft.spot(in: window, listEnd: 270)!
        let field = CGRect(x: -510, y: 450, width: 490, height: 125)
        func accepts(_ role: String, _ subrole: String = "", _ box: CGRect? = nil, _ length: Int? = nil) -> Bool {
            WeChatDraft.editor(role: role, subrole: subrole, box: box, in: window, at: spot,
                               selection: length.map { CFRange(location: 0, length: $0) })
        }
        precondition(accepts("AXTextArea", "", field, 0))
        precondition(accepts("AXTextField", "", field))
        precondition(accepts("AXGroup"))
        precondition(!accepts("AXTextArea", "", field, 1))
        precondition(!accepts("AXTextField", "AXSecureTextField", field, 0))
        precondition(!accepts("AXTextField", "AXSearchField", field, 0))
        precondition(!accepts("AXTextArea", "", window, 0))
        precondition(!accepts("AXTextArea", "", field.offsetBy(dx: 800, dy: 0), 0))
        precondition(!accepts("AXButton", "", field))
        precondition(WeChatDraft.ownsFocus(window: 9, focused: 9, first: 10))
        precondition(!WeChatDraft.ownsFocus(window: 9, focused: 10, first: 9))
        precondition(WeChatDraft.ownsFocus(window: 9, focused: nil, first: 9))
        precondition(!WeChatDraft.ownsFocus(window: 9, focused: nil, first: 10))
        precondition(!WeChatDraft.ownsFocus(window: 9, focused: nil, first: nil))
        let cached = HeaderCapture(reader: { _, width, _, edge, _ in
            (Int(width), title, [], edge)
        }, front: { _ in true }, maxAge: 10)
        let wide = await cached.read(windowID: 9, width: 800, listEnd: 480, frontPID: 1)
        let narrow = await cached.read(windowID: 9, width: 758, listEnd: 480, frontPID: 1)
        precondition(wide?.band == 800 && narrow?.band == 758)
        precondition(wide?.listEnd == 480 && narrow?.listEnd == 0)
        actor Permission {
            var on = true
            var reads = 0
            func grant(_ v: Bool) { on = v }
            func read() -> Int { reads += 1; return reads }
        }
        let permission = Permission()
        let gated = HeaderCapture(reader: { _, _, _, _, _ in
            let n = await permission.read()
            if n == 2 { await permission.grant(false) }
            return (n, title, [], 0)
        }, front: { _ in await permission.on }, maxAge: 10)
        let initial = await gated.read(windowID: 9, width: 800, listEnd: 0, frontPID: 1)
        await permission.grant(false)
        let revoked = await gated.read(windowID: 9, width: 800, listEnd: 0, frontPID: 1)
        await permission.grant(true)
        let revokedDuringRead = await gated.read(windowID: 9, width: 800, listEnd: 0, frontPID: 1)
        await permission.grant(true)
        let fresh = await gated.read(windowID: 9, width: 800, listEnd: 0, frontPID: 1)
        await gated.discard()
        let afterReset = await gated.read(windowID: 9, width: 800, listEnd: 0, frontPID: 1)
        precondition(initial?.band == 1 && revoked == nil && revokedDuringRead == nil)
        precondition(fresh?.band == 3 && afterReset?.band == 4)
        // Hold the first system read open, like a cold Vision model after an OS update.
        // Only that first call can wait. The fallback and later reads must use their own frame.
        actor FirstFrame {
            var waiting: CheckedContinuation<Void, Never>?
            var cpuCalls = 0
            func delay() async { await withCheckedContinuation { waiting = $0 } }
            func counted() { cpuCalls += 1 }
            func finish() { waiting?.resume(); waiting = nil }
            func started() -> Bool { waiting != nil }
        }
        let beforeResize = FirstFrame()
        let moved = HeaderCapture(reader: { _, width, _, _, _ in
            if width == 800 { await beforeResize.delay() }
            return (Int(width), width == 800 ? title : ["产品讨论组 (13)"], [], 0)
        }, front: { _ in true })
        let outdated = Task { await moved.read(windowID: 9, width: 800, listEnd: 480, frontPID: 1) }
        while !(await beforeResize.started()) { await Task.yield() }
        let updated = await moved.read(windowID: 9, width: 758, listEnd: 480, frontPID: 1)
        await beforeResize.finish()
        let stale = await outdated.value
        precondition(stale == nil && updated?.lines == ["产品讨论组 (13)"])
        // Closing a window can strand a ScreenCaptureKit callback. A late
        // answer must neither resume it twice nor win the next selection.
        var closed: ((String?) -> Void)?
        let expiredWindow: String? = await CaptureReply.within(0.02) { closed = $0 }
        precondition(expiredWindow == nil)
        let reopened: String? = await CaptureReply.within(1) { done in
            closed?(title[0])
            done("产品讨论组 (13)")
            done(title[0])
        }
        precondition(reopened == "产品讨论组 (13)")
        let unavailable: String? = await CaptureReply.within(0) { _ in preconditionFailure() }
        precondition(unavailable == nil)
        let slow = FirstFrame()
        let recognizer = HeaderRecognition(grace: 30_000_000)
        let delayed = await recognizer.read { cpu in
            if cpu { await slow.counted() } else { await slow.delay() }
            return (cpu ? 4 : 3, ["文件传输助手"], [], 0)
        }
        precondition(delayed?.band == 4)
        while !(await slow.started()) { await Task.yield() }
        let switched = await recognizer.read { cpu in
            precondition(cpu)
            await slow.counted()
            return (5, ["微信团队"], [], 0)
        }
        precondition(switched?.band == 5 && switched?.lines == ["微信团队"])
        await slow.finish()
        while await recognizer.loading { await Task.yield() }
        let later = await recognizer.read { cpu in
            precondition(!cpu)
            return (6, ["微信团队"], [], 0)
        }
        let cpuCalls = await slow.cpuCalls
        precondition(later?.band == 6 && cpuCalls == 2)
        let fast = HeaderRecognition()
        let prompt = await fast.read { cpu in
            precondition(!cpu)
            return (7, title, [], 0)
        }
        precondition(prompt?.band == 7)
        let broken = HeaderRecognition()
        let retry = await broken.read { cpu in cpu ? (8, title, [], 0) : nil }
        precondition(retry?.band == 8)
        let revokedRead = HeaderRecognition(grace: 500_000_000)
        let suspended = FirstFrame()
        let cancelled = Task {
            await revokedRead.read { cpu in
                if cpu { await suspended.counted() } else { await suspended.delay() }
                return (9, title, [], 0)
            }
        }
        while !(await suspended.started()) { await Task.yield() }
        cancelled.cancel()
        await suspended.finish()
        let ignored = await cancelled.value
        let extra = await suspended.cpuCalls
        precondition(ignored == nil && extra == 0)
        // Both devices can be blocked by the same system compilation. Neither
        // old result can escape. A new event replaces the waiting callback.
        let normalGate = FirstFrame(), cpuGate = FirstFrame(), callbacks = FirstFrame()
        let bounded = HeaderRecognition(grace: 20_000_000, fallback: 20_000_000)
        let expired = await bounded.read { cpu in
            if cpu { await cpuGate.delay() } else { await normalGate.delay() }
            return (10, ["文件传输助手"], [], 0)
        }
        precondition(expired == nil)
        while !(await normalGate.started()) { await Task.yield() }
        while !(await cpuGate.started()) { await Task.yield() }
        let skipped = await bounded.read { _ in preconditionFailure("duplicate loading task") }
        precondition(skipped == nil)
        let preparing = await bounded.preparing
        precondition(preparing)
        await bounded.retryWhenAvailable { preconditionFailure("superseded callback") }
        await bounded.retryWhenAvailable { await callbacks.counted() }
        await normalGate.finish()
        while (await callbacks.cpuCalls) == 0 { await Task.yield() }
        let next = await bounded.read { cpu in
            precondition(!cpu)
            return (11, ["微信团队"], [], 0)
        }
        precondition(next?.band == 11 && next?.lines == ["微信团队"])
        let available = await bounded.preparing
        precondition(!available)
        await cpuGate.finish()
        try? await Task.sleep(nanoseconds: 60_000_000)
        let times = await callbacks.cpuCalls
        precondition(times == 1)
        let once = HeaderRecognition()
        await once.prepare { cpu in
            precondition(!cpu)
            return (12, ["Tako 微信"], [], 0)
        }
        await once.prepare { _ in preconditionFailure("repeated preparation") }
        let firstReal = await once.read { cpu in
            precondition(!cpu)
            return (13, ["文件传输助手"], [], 0)
        }
        precondition(firstReal?.band == 13)
    }
}
'''
        with tempfile.TemporaryDirectory(prefix="tako-wechat-") as directory:
            root = pathlib.Path(directory)
            script, binary = root / "Checks.swift", root / "checks"
            script.write_text(harness)
            cache = os.environ.get("SWIFT_MODULECACHE_PATH") or str(root / "cache")
            subprocess.run(["swiftc", "-parse-as-library", "-module-cache-path", cache,
                            "Sources/native/HeaderCapture.swift", "Sources/native/WindowAppearance.swift",
                            "Sources/native/WeChatCaption.swift", str(script), "-o", str(binary)], cwd=scenes.ROOT, check=True)
            subprocess.run([str(binary)], cwd=scenes.ROOT, check=True, timeout=20)


if __name__ == "__main__":
    unittest.main()
