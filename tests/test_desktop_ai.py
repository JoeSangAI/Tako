"""Desktop account and turn boundaries against the real server and public project text.

Replay only the native status contract. This suite never contacts a real model or client.
"""
import asyncio
import concurrent.futures
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "Sources/brain"), str(ROOT / "tests")]
import brain
import desktop_ai
import first_run
import office
from codex_runtime import RuntimeErrorCode

QUESTION = next(line.strip() for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines() if line.startswith("## "))
REPLY = "你在哪个窗口干活，AI 就跟到哪个窗口搭把手。"
FOLLOW = (ROOT / "VERSION").read_text().strip()


def choice():
    return {"kind": "acp", "agent": "qwenwork", "profile": "client",
            "salt": secrets.token_hex(32), "account": secrets.token_hex(32)}


class Isolated:
    def isolate(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, TAKO_HOME=tmp))
        self.enterContext(patch.multiple(brain, FILE=Path(tmp) / "brain.json", CONFIG={}, LEGACY=()))
        self.choice = choice()


class Discovery(Isolated, unittest.TestCase):
    def setUp(self):
        self.isolate()
        self.active = []
        self.status = "ready"
        self.calls = []
        self.setup = first_run.Setup(self)
        self.enterContext(patch.object(office, "installed", return_value=["qwenwork"]))
        self.enterContext(patch.object(first_run, "find_codex", return_value=None))

    async def native(self, command, **args):
        self.calls.append((command, args["operation"]))
        return {"status": self.status, "account": self.choice["account"]}

    def submit(self, work):
        task = concurrent.futures.Future()
        task.set_result(asyncio.run(work))
        return task

    async def start_over(self):
        pass

    def discover(self):
        self.setup.discovery.local = True
        limit = time.monotonic() + 3
        while time.monotonic() < limit:
            report = self.setup.state()
            if not report.get("scanning"):
                return report
            time.sleep(.01)
        self.fail("scan did not settle")

    def test_scan_is_read_only_and_only_a_confirmed_choice_is_saved(self):
        with patch.object(office, "_qoder_cli", side_effect=AssertionError("crossed providers")):
            state = self.discover()
            self.assertEqual(state["recommended"], "qwenwork")
            self.assertEqual(state["confirmed"], ["qwenwork"])
            self.assertFalse(brain.selected())
            self.assertNotIn(self.choice["account"], json.dumps(state))
            self.assertEqual(self.calls, [("desktopAI", "probe")])
            self.assertTrue(self.setup.use_office("qwenwork"))
            self.assertTrue(desktop_ai.bound(brain.current()))
            self.assertEqual(self.setup.state()["service"], "qwenwork")
            self.assertEqual(len(self.calls), 2)

    def test_closed_signed_out_or_changed_account_does_not_replace_a_working_choice(self):
        brain.save({"kind": "codex"})
        self.setup.choose()
        for status in ("closed", "signed_out", "identity", "permission", "incompatible", "ambiguous"):
            self.status = status
            self.assertFalse(self.setup.use_office("qwenwork"))
            self.assertEqual(brain.current()["kind"], "codex")
            self.assertEqual(self.setup.state()["desktop_state"], status)
        self.status = "ready"
        self.assertTrue(self.setup.use_office("qwenwork"))
        before = brain.current()
        self.choice = choice()
        self.assertEqual(desktop_ai.check(self, before)[1], "changed")
        self.assertEqual(brain.current(), before)

    def test_first_scan_prefers_ready_over_installed_without_switching(self):
        self.status = "closed"
        with patch.object(office, "installed", return_value=["qwenwork", "workbuddy"]), \
             patch.object(office, "for_setup", return_value=({}, "ready", "")):
            state = self.discover()
            self.assertEqual((state["recommended"], state["confirmed"]), ("workbuddy", ["workbuddy"]))
            self.assertFalse(brain.selected())
            self.setup.rescan()
            self.status = "ready"
            self.assertEqual(self.discover()["recommended"], "qwenwork")

    def wait_for_connection(self):
        limit = time.monotonic() + 2
        while time.monotonic() < limit:
            with self.setup.starting:
                if self.setup.pending_desktop is None:
                    return
            time.sleep(.01)
        self.fail("connection remained pending")

    def test_open_only_after_explicit_choice_then_finish_without_another_click(self):
        self.status = "closed"
        with patch.object(desktop_ai, "open_client") as opening, \
             patch.object(first_run.connections.PendingDesktop, "delay", .01):
            self.assertEqual(self.discover()["desktop_state"], "closed")
            opening.assert_not_called()
            self.assertFalse(self.setup.use_office("qwenwork", follow=True))
            self.assertEqual(self.setup.state()["connecting"], "qwenwork")
            self.assertFalse(brain.selected())
            self.status = "ready"
            self.wait_for_connection()
            opening.assert_called_once_with(self)
        self.assertTrue(desktop_ai.bound(brain.current()))
        self.assertEqual(self.setup.state()["service"], "qwenwork")
        self.assertEqual(set(op for _, op in self.calls), {"probe"})

    def test_pending_connection_can_be_cancelled_or_overtaken(self):
        for action in ("rescan", "close", "choose", "active", "external"):
            with self.subTest(action=action), patch.object(first_run.connections.PendingDesktop, "delay", .02):
                brain.save({"kind": "codex"})
                self.active = []
                self.setup.choose()
                self.status = "signed_out"
                self.assertFalse(self.setup.use_office("qwenwork", follow=True))
                pending = self.setup.pending_desktop
                self.assertTrue(pending.current())
                if action == "active":
                    self.active = [self]
                elif action == "external":
                    brain.save({"kind": "codex"})
                else:
                    getattr(self.setup, action)()
                self.status = "ready"
                self.wait_for_connection()
                self.assertFalse(pending.current())
                self.assertEqual(brain.current()["kind"], "codex")

    def test_retry_never_rebinds_another_organization(self):
        self.assertTrue(self.setup.use_office("qwenwork"))
        saved = brain.current()
        self.status = "signed_out"
        self.setup.office_status(office.current(), fresh=True)
        with patch.object(first_run.connections.PendingDesktop, "delay", .01):
            self.setup.next_step()
            self.assertEqual(self.setup.state().get("connecting"), "qwenwork")
            self.choice = choice()
            self.status = "ready"
            self.wait_for_connection()
        self.assertEqual(saved, brain.current())
        self.assertIn("组织", self.setup.state()["error"])

    def test_no_native_probe_interleaves_with_a_desktop_answer(self):
        self.assertTrue(self.setup.use_office("qwenwork"))
        self.active = [self]
        self.setup.office_seen = (0, None, "")
        with patch.object(desktop_ai, "check", side_effect=AssertionError("extra probe")):
            self.assertEqual(self.setup.state()["service"], "qwenwork")

    def test_legacy_profiles_cannot_start_a_desktop_turn(self):
        for profile in ("desktop", "shared", "", "client"):
            brain.save({"kind": "acp", "agent": "qwenwork", "profile": profile})
            self.assertTrue(office.selection_problem())
            runtime = office.brain_runtime(None)
            self.assertEqual(runtime.found["id"], "blocked")
        self.assertFalse(self.calls)

    def test_late_client_confirmation_cannot_replace_another_choice(self):
        self.setup.choose()
        with patch.object(desktop_ai, "check", side_effect=self.reopen):
            self.assertFalse(self.setup.use_office("qwenwork"))
        self.assertFalse(brain.selected())

    def reopen(self, companion):
        self.setup.close()
        return self.choice, "ready", ""


class Transport(Isolated, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.isolate()
        brain.save(self.choice)
        self.runtime = desktop_ai.Runtime(self, self.choice)
        self.runtime.poll = .001
        await self.runtime.start()
        self.addAsyncCleanup(self.runtime.close)
        self.thread = (await self.runtime.start_thread("", owner_input=True))["thread"]["id"]
        self.calls, self.answers, self.phases = [], [], []
        self.behavior = "normal"
        self.seen = asyncio.Event()
        self.release = asyncio.Event()
        self.session = secrets.token_hex(32)

    async def native(self, command, **data):
        self.calls.append((command, data))
        turn = data["turn"]
        if data["operation"] == "submit":
            self.seen.set()
            if self.behavior == "pause":
                await self.release.wait()
            if self.behavior in ("busy", "draft", "incompatible", "expired", "changed"):
                return {"turn": turn, "status": self.behavior}
            for phase in ("prepare", "write", "commit"):
                permitted = await desktop_ai.confirm(self, data["gate"], phase)
                self.phases.append((phase, permitted))
                if not permitted:
                    return {"turn": turn, "status": "interrupted"}
            if self.behavior == "lost":
                return {"noAnswer": True}
            return {"turn": turn, "status": "accepted"}
        if self.behavior == "wrong_turn":
            turn = secrets.token_hex(16)
        if self.behavior == "permission":
            return {"turn": turn, "status": "action_required"}
        status = self.answers.pop(0) if self.answers else REPLY
        if not status:
            return {"turn": turn, "status": "running"}
        return {"turn": turn, "status": "completed", "session": self.session, "text": status}

    async def invoke(self, text=QUESTION):
        return (await self.runtime.start_turn(self.thread, text, owner_input=True))["turn"]["id"]

    async def drain(self):
        answers = []
        for _ in range(8):
            event = await self.runtime.event(self.thread, timeout=2)
            params = event["params"]
            if event["method"] == "item/completed":
                answers.append(params["item"]["text"])
            if event["method"] == "turn/completed":
                return answers, params["turn"]
        self.fail("completion missing")

    async def test_single_event_reply_has_a_first_text_measurement(self):
        from feedback import TurnTiming
        from turns import Job, Turns
        job = Job(None, [], None)
        job.timing = TurnTiming("qwenwork")
        job.timing.change("prepare", -1)
        job.running = (self.thread, await self.invoke())
        self.assertEqual(await Turns._finish(self, job), REPLY)
        fields = dict(job.timing.fields())
        self.assertGreater(fields["first_text"], 0)
        self.assertLessEqual(fields["first_text"], fields["elapsed"])
        self.assertNotIn(REPLY, str(fields))

    async def test_exact_question_only_stable_answer_and_bound_followup(self):
        self.answers = [None, REPLY[:5], None, REPLY]
        await self.invoke()
        answers, done = await self.drain()
        self.assertEqual((answers, done["status"]), ([REPLY], "completed"))
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(self.phases, [("prepare", True), ("write", True), ("commit", True)])
        self.assertFalse(self.runtime.confirm(self.calls[0][1]["gate"], "commit"))
        await self.invoke(FOLLOW)
        await self.drain()
        writes = [v for c, v in self.calls if v["operation"] == "submit"]
        self.assertEqual([(v["text"], v["session"]) for v in writes], [(QUESTION, ""), (FOLLOW, self.session)])
        for command, args in self.calls:
            self.assertEqual(command, "desktopAI")
            self.assertTrue(set(args) <= {"operation","gate","session","text","provider","salt","account","turn","timeout","until"})
            if args["operation"] == "read":
                self.assertNotIn("text", args)

    async def test_duplicate_submit_is_impossible_after_lost_receipt(self):
        self.behavior = "lost"
        await self.invoke()
        answers, done = await self.drain()
        self.assertFalse(answers)
        self.assertEqual(done["error"]["codexErrorInfo"], "desktop_uncertain")
        self.assertEqual(len(self.calls), 1)
        with self.assertRaises(RuntimeErrorCode):
            await self.invoke()

    async def test_changed_thread_cannot_return_another_answer(self):
        self.behavior = "wrong_turn"
        await self.invoke()
        answers, done = await self.drain()
        self.assertFalse(answers)
        self.assertEqual(done["error"]["codexErrorInfo"], "desktop_uncertain")

    async def test_never_accept_an_approval(self):
        self.behavior = "permission"
        await self.invoke()
        answers, done = await self.drain()
        self.assertFalse(answers)
        self.assertEqual(done["error"]["codexErrorInfo"], "desktop_action_required")
        self.assertEqual([v["operation"] for _,v in self.calls], ["submit", "read"])

    async def test_cancellation_and_parallel_submit(self):
        self.behavior = "pause"
        turn = await self.invoke()
        await self.seen.wait()
        another = (await self.runtime.start_thread("", owner_input=True))["thread"]["id"]
        with self.assertRaisesRegex(RuntimeErrorCode, "desktop_busy"):
            await self.runtime.start_turn(another, FOLLOW, owner_input=True)
        gate = self.calls[0][1]["gate"]
        self.assertFalse(self.runtime.confirm(gate, "commit"))
        await self.runtime.interrupt(self.thread, turn)
        self.release.set()
        self.assertEqual((await self.drain())[1]["status"], "interrupted")
        self.assertEqual(self.phases, [("prepare", False)])

    async def test_changed_account_invalidates_permit_before_any_write(self):
        self.behavior = "pause"
        await self.invoke()
        await self.seen.wait()
        brain.save(choice())
        self.release.set()
        await self.drain()
        self.assertEqual(self.phases, [("prepare", False)])

    async def test_no_background_inputs(self):
        for extra in ({}, {"owner_input": True, "images": [str(ROOT / "README.md")]}, {"owner_input": True, "network": True}):
            with self.assertRaisesRegex(RuntimeErrorCode, "desktop_explicit_only"):
                await self.runtime.start_turn(self.thread, QUESTION, **extra)
        with self.assertRaises(RuntimeErrorCode):
            await self.runtime.start_thread("", dynamic_tools=[])
        with self.assertRaises(RuntimeErrorCode):
            await self.runtime.request("turn/steer")
        self.assertFalse(self.calls)


@unittest.skipIf(sys.platform == "win32", "shell-based test peer. Native desktop tests cover the packaged executable.")
@unittest.skipUnless(sys.platform == "darwin" and (ROOT / "tests/desktop_turn.swift").exists() and shutil.which("swiftc"), "requires macOS")
class Transcript(unittest.TestCase):
    def test_native_receipt_requires_a_new_complete_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            executable = Path(tmp) / "transcript"
            subprocess.run(["swiftc", str(ROOT / "Sources/native/DesktopTurn.swift"),
                            str(ROOT / "tests/desktop_turn.swift"), "-o", str(executable)], check=True, timeout=120)
            subprocess.run([str(executable), str(ROOT)], check=True, timeout=10)


class Panel(unittest.TestCase):
    def test_panel_event_loop_two_windows_and_no_attachments(self):
        from test_turns import Tako
        saved = choice()
        app = Tako({"brain": saved})
        self.addCleanup(app.close)
        jobs, gates = [], []
        def reply(command):
            op, turn = command["operation"], command.get("turn")
            if op == "probe":
                return {"status": "ready", "account": saved["account"]}
            if op == "submit":
                jobs.append((command["text"], command["session"]))
                for phase in ("prepare", "write", "commit", "commit"):
                    gates.append(app.call("/native/assistant-current", {"phase": phase, "gate": command["gate"]})["ok"])
                return {"status": "accepted", "turn": turn}
            return {"status": "completed", "turn": turn, "text": REPLY, "session": saved["salt"]}
        app.native["desktopAI"] = reply
        app.stick(title=FOLLOW, window="1")
        app.ask(QUESTION)
        seen = app.idle()
        self.assertFalse(seen["error"])
        self.assertIn(REPLY, [e["text"] for e in seen["events"]])
        app.ask(FOLLOW)
        app.idle()
        app.stick(app="Preview", bundle="com.apple.Preview", title=REPLY, window="2")
        app.ask(QUESTION)
        app.idle()
        self.assertEqual(jobs, [(QUESTION,""),(FOLLOW,saved["salt"]),(QUESTION,"")])
        self.assertEqual(gates, [True,True,True,False]*3)
        source = ROOT / "README.md"
        app.call("/ask", {"text": source.name, "files": [str(source)]})
        app.until(lambda s: app.owner_said(source.name,s)[1] > 0, "attachment")
        self.assertIn("没有发送", app.idle()["error"])
        self.assertEqual(len(jobs), 3)
        self.assertFalse(app.log.exists() and app.log.stat().st_size)


if __name__ == "__main__":
    unittest.main()
