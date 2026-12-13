"""Run with python3 -B tests/test_memory_engine.py. The transport is real HTTP over an in-memory socket."""
import asyncio
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Sources/brain"))

from memory_engine import EngineError, MemoryEngine

URL = "http://127.0.0.1:8800/api/memory"
OTHER = "http://127.0.0.1:8801/api/memory"
LEGACY = "http://127.0.0.1:8800/api/ontology"
DAY = "2026-01-15"


class Socket:
    """HTTPConnection writes to this instead of connecting to a host."""
    def __init__(self, service):
        self.service, self.sent = service, bytearray()

    def setsockopt(self, *args):
        pass

    def close(self):
        pass

    def sendall(self, data):
        self.sent.extend(data)

    def makefile(self, mode):
        headers, raw = bytes(self.sent).split(b"\r\n\r\n", 1)
        lines = headers.decode().split("\r\n")
        assert lines[0] == "POST /api/memory HTTP/1.1"
        binding = self.service.binding
        scheme = "Memory-Bound" if binding else "Bearer"
        assert "Authorization: " + scheme + " " + self.service.token in lines
        assert [line for line in lines if line.startswith("X-Memory-Instance:")] == (
            ["X-Memory-Instance: " + binding] if binding else [])
        assert "Content-Type: application/json" in lines
        assert self.service.token.encode() not in raw
        body = json.loads(raw)
        assert set(body) == {"op", "version", "request_id", "args"} and body["version"] == "1.0"
        assert body["request_id"]
        self.service.calls.append(body)
        status, data = self.service.reply(body)
        echoed = self.service.echo if body["op"] == "tell" and self.service.echo is not None else [binding]
        binding_headers = "".join(f"X-Memory-Instance: {value}\r\n" for value in echoed if value)
        encoded = data if isinstance(data, bytes) else json.dumps(data).encode()
        message = (f"HTTP/1.1 {status} Response\r\n{binding_headers}Content-Length: {len(encoded)}\r\n"
                   "Location: http://127.0.0.1:8802/other\r\n\r\n").encode()
        return io.BytesIO(message + encoded)


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = tempfile.TemporaryDirectory(dir=ROOT, prefix=".central-tests-")
        cls.addClassCleanup(home.cleanup)
        env = patch.dict(os.environ, HOME=home.name, TAKO_HOME=home.name)
        env.start()
        cls.addClassCleanup(env.stop)
        for key in ("MEMORY_ENGINE_URL", "MEMORY_ENGINE_TOKEN", "MEMORY_ENGINE_TOKEN_FILE"):
            os.environ.pop(key, None)
        import entrusted
        import hands
        import hub
        import ontology
        import records
        import turns
        cls.Entrusted, cls.Hub = entrusted.Entrusted, hub.Hub
        cls.hands, cls.ontology, cls.turns, cls.records = hands, ontology, turns, records

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=os.environ["TAKO_HOME"])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.token = secrets.token_hex(20)
        self.binding = self.echo = None
        self.calls = []
        self.engine = MemoryEngine(URL, self.token)
        self.connections = self.enterContext(patch("socket.create_connection", side_effect=lambda *_: Socket(self)))
        self.enterContext(patch.object(self.records, "folder", return_value=self.root / "records"))
        for module in (self.hands, self.ontology, self.turns):
            self.enterContext(patch.object(module, "MEMORY_ENGINE", self.engine))
        self.enterContext(patch.object(self.hands, "local_today", return_value=DAY))
        self.card = {"id": "item-a", "action_id": "action-a", "revision": 2, "date": DAY,
                     "title": "Test task", "status": "open", "can_complete": True, "next_action": "Review"}
        self.subject = {"id": "project:one", "kind": "project", "name": "Example", "status": "open"}
        self.restart(self.engine)

    def restart(self, engine):
        self.hand = self.Entrusted()
        self.hand.hub = self.Hub(LEGACY, self.root, items=self.hand.items.values(), engine=engine)

    def add(self, key="first", **fields):
        return self.hand.append({"id": key, "source": "owner", "created": 1}, "keep", state="held",
                                text="Test task", quote="Keep task", **fields)

    def sync(self):
        return self.hand.hub.exchange(self.hand.own_pending())

    @staticmethod
    def envelope(req, data):
        return {"version": "1.0", "request_id": req["request_id"], "ok": True, "data": data}

    def reply(self, req):
        op, args = req["op"], req["args"]
        if op == "today" and args == {"view": "reminders"}:
            result = {"items": [], "entrust_version": 1}
        elif op == "today" and args == {"date": DAY}:
            result = {"date": DAY, "items": [self.card]}
        elif op == "show" and args == {"view": "ontology"}:
            statement = {"id": "claim", "kind": "statement", "name": "Test claim", "state": "valid"}
            result = {"schema_version": 1, "redirects": {"old": self.subject["id"]}, "items": [self.subject, statement]}
        elif op == "show" and args.get("id", "").startswith("remote:tako:"):
            result = {"item": {"id": "Test task", "kind": "action", "status": "open"}}
        elif op == "correct":
            self.subject.update(args["correction"]["fields"])
            result = {}
        elif args.get("target") in ("capture", "action"):
            result = {}
        elif op == "tell":
            result = {"item": {"id": "remote:" + req["request_id"], "open": True},
                      "entrust_version": 1, "event_id": args["event_id"], "revision": args["revision"]}
        elif op == "respond":
            result = {"id": args["id"], "response": args["response"], "open": args["response"] == "later"}
        else:
            raise AssertionError("Unexpected operation")
        return 200, self.envelope(req, result)

    def writes(self):
        return [req for req in self.calls if req["op"] in ("tell", "respond", "correct")]

    def start_app(self, config, *, checks="", **variables):
        env = {"HOME": str(self.root), "TAKO_HOME": str(self.root), "TMPDIR": str(self.root), **variables}
        (self.root / "config.json").write_text(json.dumps({"ontology_source": {"url": LEGACY}, **config}))
        check = """
import os, sys
from unittest.mock import patch
sys.path.insert(0, "Sources/brain")
url = sys.argv[1]
with patch("socket.create_connection", side_effect=AssertionError):
    import settings, tako_server, prompts
    assert "MEMORY_ENGINE_TOKEN" not in os.environ and "MEMORY_ENGINE_URL" not in os.environ
    assert settings.HAS_WORKBENCH and settings.MEMORY_ENGINE.ready
    with patch.object(tako_server, "brain_runtime"):
        app = tako_server.Companion(None)
    assert app.entrusted.hub.url == url
    assert app.entrusted.hub.engine is app.memory.source.client is settings.MEMORY_ENGINE
    description = next(t for t in prompts.TOOLS if t["name"] == "tell_workbench")["description"]
    assert "can_complete" in description and "/api/desk" not in description
"""
        proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", check + checks, URL], env=env,
                              cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        self.assertNotIn(self.token.encode(), proc.stdout + proc.stderr)

    def test_startup_uses_one_engine_and_does_not_pass_credentials_to_children(self):
        self.start_app({"MEMORY_ENGINE_URL": OTHER}, MEMORY_ENGINE_URL=URL, MEMORY_ENGINE_TOKEN=self.token)

    def test_startup_uses_top_level_config_without_environment_variables(self):
        path = self.root / "credential"
        path.write_text(self.token + "\n")
        path.chmod(0o600)
        self.start_app({"MEMORY_ENGINE_URL": URL, "MEMORY_ENGINE_TOKEN_FILE": "~/credential"})

    def test_folder_routes_coexist_with_one_engine_without_expanding_a_readers_access(self):
        self.start_app({"own_hosts": ["existing-box"], "read_only_tools": {
            "catalog": {"read_only": True, "command": "test-catalog", "about": "本机目录"},
            "undeclared": {"command": "test-untrusted"}}},
            MEMORY_ENGINE_URL=URL, MEMORY_ENGINE_TOKEN=self.token, checks="""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

async def verify():
    app.runtime = SimpleNamespace(
        start_thread=AsyncMock(return_value={"thread": {"id": "fixture"}}),
        start_turn=AsyncMock(return_value={"turn": {"id": "1"}}),
        event=AsyncMock(return_value={"method": "turn/completed", "params": {"turn": {"id": "1"}}}),
        let_go=AsyncMock())
    await app._owner_thread()
    owner = app.runtime.start_thread.await_args.kwargs
    rule = owner["developer_instructions"]
    assert "所在文件夹和它上一级的 AGENTS.md、README" in rule and "只按已有权限查询" in rule
    assert "只读查询" in rule and "写外部事项服务的唯一方式" in rule
    assert "mcp_servers.catalog" in owner["config"] and "mcp_servers.undeclared" not in owner["config"]
    tool, = [t for t in owner["dynamic_tools"] if t["name"] == "tell_workbench"]
    assert "can_complete" in tool["description"] and "/api/desk" not in tool["description"]
    assert owner["sandbox"] == "read-only" and owner["config"]["features.apps"] is False

    # A route mentioned in a document cannot register a host or a new capability.
    # These are approval requests against the real gate, never shell executions.
    app.on_thread["owner"] = SimpleNamespace(writable=[], late=[])
    app._card = AsyncMock(return_value=False)
    async def command(host):
        return await app.on_server_request("item/commandExecution/requestApproval",
                                           {"threadId": "owner", "command": "ssh " + host + " hostname"})
    assert await command("existing-box") == {"decision": "acceptForSession"}
    app._card.assert_not_awaited()
    assert await command("folder-claim") == {"decision": "decline"}
    app._card.assert_awaited_once()
    assert await app.on_server_request("item/permissions/requestApproval", {"threadId": "owner"}) == {
        "permissions": {}, "scope": "turn"}

    app._alive = AsyncMock()
    await app._reader("Read the supplied data.", "fixture", kind="feedback")
    reader = app.runtime.start_thread.await_args.kwargs
    assert reader["config"]["mcp_servers"] == {} and not reader.get("dynamic_tools")
    assert reader["config"]["project_doc_max_bytes"] == 0 and not reader["config"]["features.shell_tool"]
    assert "AGENTS.md" not in reader["developer_instructions"]
    assert app.runtime.start_turn.await_args.kwargs["network"] is False
    assert await app.on_server_request("item/commandExecution/requestApproval",
                                       {"threadId": "fixture", "command": "ssh existing-box hostname"}) == {
        "decision": "decline"}
asyncio.run(verify())
""")

    def test_office_agent_routes_and_memory_tools_both_at_startup_and_per_session(self):
        # Exercise the real ACP session construction without starting an agent or its socket.
        self.start_app({"read_only_tools": {"catalog": {"read_only": True, "command": "test-catalog"}}},
                       MEMORY_ENGINE_URL=URL, MEMORY_ENGINE_TOKEN=self.token, checks="""
import asyncio
import office
from unittest.mock import AsyncMock

async def verify():
    for dialect in (None, "claudeCode"):
        app.runtime = office.AcpRuntime({"per_session": dialect})
        request = AsyncMock(return_value={"sessionId": "owner"})
        with (patch.object(office, "command", return_value=(["fixture"], {}, None)),
              patch.object(office.Agent, "start", new_callable=AsyncMock),
              patch.object(office.Agent, "request", request)):
            await app._owner_thread()
        method, payload = request.await_args.args
        assert method == "session/new"
        agent = app.runtime.session_agent["owner"]
        if dialect:
            assert "--system-prompt" not in agent.argv
            instructions = payload["_meta"]["systemPrompt"]
            options = payload["_meta"][dialect]["options"]
            assert options["settingSources"] == [] and options["tools"] == ["WebSearch"]
        else:
            instructions = agent.argv[agent.argv.index("--system-prompt") + 1]
        assert "所在文件夹和它上一级的 AGENTS.md、README" in instructions
        assert {s["name"] for s in payload["mcpServers"]} == {"tako", "catalog"}
        tools, = app.runtime.tools_of.values()
        tool, = [t for t in tools if t["name"] == "tell_workbench"]
        assert "can_complete" in tool["description"] and "/api/desk" not in tool["description"]
asyncio.run(verify())
""")

    def test_credentials_are_mutually_exclusive_and_hard_links_are_refused(self):
        path = self.root / "credential"
        path.write_text(self.token)
        path.chmod(0o600)
        pair = {"MEMORY_ENGINE_URL": URL, "MEMORY_ENGINE_TOKEN_FILE": str(path), "MEMORY_ENGINE_TOKEN": self.token}
        for client in (MemoryEngine.configured({}, dict(pair)), MemoryEngine.configured(pair, {}),
                       MemoryEngine(URL, self.token, token_file=str(path))):
            with self.assertRaises(EngineError):
                client.today(DAY)
        os.link(path, self.root / "duplicate")
        self.assertFalse(MemoryEngine(URL, token_file=str(path)).ready)
        self.connections.assert_not_called()

    def test_token_file_rotation_and_revocation_take_effect_on_the_next_request(self):
        path = self.root / "credential"
        client = MemoryEngine.configured({"MEMORY_ENGINE_URL": URL, "MEMORY_ENGINE_TOKEN_FILE": str(path)}, {})
        self.assertTrue(client.configured_for_requests)
        self.assertFalse(client.ready)
        for _ in range(2):
            self.token = secrets.token_hex(20)
            staged = path.with_suffix(".new")
            staged.write_text(self.token)
            staged.chmod(0o600)
            staged.replace(path)
            self.assertEqual(client.today(DAY), [self.card])
            self.assertNotIn(self.token, vars(client).values())
        path.chmod(0o644)
        with self.assertRaises(EngineError):
            client.today(DAY)
        path.unlink()
        with self.assertRaises(EngineError):
            client.today(DAY)
        self.assertEqual(len(self.calls), 2)

    def test_strict_endpoint_accepts_only_the_local_service(self):
        for url in ("https://[::1]:1234/api/memory", URL):
            self.assertTrue(MemoryEngine(url, self.token).ready)
        for url in (None, LEGACY, URL + "?", URL + "#", URL + "/", URL + "\n", URL.replace(":8800", ":0"),
                    URL.replace("8800", "99999"), URL.replace("127.0.0.1", "localhost"),
                    URL.replace("127.0.0.1", "user@127.0.0.1"), URL.replace("127.0.0.1", "example.org")):
            with self.subTest(url=url), self.assertRaises(EngineError):
                MemoryEngine(url, self.token).today(DAY)
        for token in (None, "", "short", "with space", "with\r\nheader", "a" * 257):
            with self.assertRaises(EngineError):
                MemoryEngine(URL, token).today(DAY)
        self.connections.assert_not_called()

    def test_credentials_are_private_and_explicit_options_are_never_mixed(self):
        self.assertIsNone(MemoryEngine.configured({}, {}))
        path = self.root / "key"
        path.write_text(self.token + "\n")
        config = {"MEMORY_ENGINE_URL": OTHER, "MEMORY_ENGINE_TOKEN_FILE": str(path)}
        path.chmod(0o644)
        self.assertFalse(MemoryEngine.configured(config, {}).ready)
        path.chmod(0o600)
        self.assertTrue(MemoryEngine.configured(config, {}).ready)
        link = self.root / "link"
        link.symlink_to(path)
        self.assertFalse(MemoryEngine(OTHER, token_file=str(link)).ready)
        self.assertFalse(MemoryEngine.configured(config, {"MEMORY_ENGINE_URL": URL}).ready)
        self.assertFalse(MemoryEngine.configured(config, {"MEMORY_ENGINE_TOKEN": self.token}).ready)
        env = {"MEMORY_ENGINE_URL": URL, "MEMORY_ENGINE_TOKEN": self.token}
        explicit = MemoryEngine.configured(config, env)
        self.assertEqual(env, {})
        self.assertEqual(explicit.url, URL)
        self.assertNotIn(self.token, repr(explicit))
        self.assertEqual(explicit.today(DAY), [self.card])

    def test_no_proxy_redirect_http_error_or_unmatched_response_is_accepted(self):
        good = self.reply
        with patch.dict(os.environ, HTTP_PROXY="http://127.0.0.1:9999"):
            for status, changed in ((302, {}), (307, {}), (500, {}), (200, {"request_id": "other"}),
                                    (200, {"version": "2.0"}), (200, {"ok": 1}), (200, {"data": []})):
                self.reply = lambda req: (status, {**good(req)[1], **changed})
                with self.assertRaises(EngineError):
                    self.engine.today(DAY)
        self.assertEqual(len(self.calls), 7)
        self.assertEqual({c.args[0] for c in self.connections.call_args_list}, {("127.0.0.1", 8800)})

    def test_malformed_or_ambiguous_response_cannot_clear_the_queue(self):
        self.add()
        good = self.reply
        for bad in (b"{", b'{"ok":false,', b'{"error":{},'):
            def invalid(req):
                if req["op"] == "tell":
                    return 200, bad + json.dumps(good(req)[1])[1:].encode() if bad != b"{" else bad
                return good(req)
            self.reply = invalid
            self.assertIsNone(self.sync())
            self.assertEqual(len(self.hand.hub.outbox), 1)
        self.reply = good
        self.sync()
        self.assertEqual(self.hand.hub.outbox, [])

    def test_bad_configuration_and_missing_token_never_enable_a_legacy_route(self):
        self.restart(MemoryEngine("https://example.org/api/memory", self.token))
        self.add("invalid")
        self.assertFalse(self.hand.hub.enabled)
        self.restart(MemoryEngine(URL, None))
        self.add("no-token")
        self.assertIsNone(self.sync())
        self.connections.assert_not_called()
        self.restart(self.engine)
        self.sync()
        self.assertEqual([r["request_id"] for r in self.writes()], ["tako:no-token"])

    def desk_owner(self):
        from tako_server import Companion
        owner = Companion(None)
        owner.said = [("note", "Task done")]
        self.enterContext(patch.object(self.turns, "local_today", return_value=DAY))
        return owner

    def test_terminal_items_never_return_as_todos_or_take_a_second_response(self):
        owner = self.desk_owner()
        args = {"kind": "answer", "text": "Task done", "item": "item-a", "action": "action-a", "revision": 2, "date": DAY}
        for status in ("completed", "cancelled", "superseded"):
            self.card["status"] = status
            self.assertEqual(self.turns.fetch_desk(DAY), "")
            self.assertFalse(asyncio.run(owner._tell_workbench(args))["success"])
        self.assertEqual(self.writes(), [])
        self.card.update(status="waiting_user", can_complete=False)
        self.assertIn("Test task", self.turns.fetch_desk(DAY))
        self.card.pop("status")  # a narrow grant need not include this field
        self.assertIn("Test task", self.turns.fetch_desk(DAY))

    def test_legacy_desk_keeps_open_cards_and_omits_undo_rows(self):
        rows = [{"title": "Open", "actions": [{"state": "active"}]},
                {"title": "Wait", "status_label": "等待客户"},
                {"title": "Ended", "actions": [{"state": "completed"}]},
                {"title": "Cancelled", "status_label": "已取消"},
                {"title": "Replaced", "state": "superseded"}]
        raw = json.dumps({"today": {"items": rows}}).encode()
        with patch.object(self.turns, "MEMORY_ENGINE", None), patch("urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(raw)
            text = self.turns.fetch_desk(DAY)
        self.assertEqual([line.split("｜")[0] for line in text.splitlines()], ["- Open", "- Wait"])

    def test_changed_or_lost_desk_supersedes_an_old_list_once_per_thread(self):
        owner = self.desk_owner()
        brains = [self.turns.Brain(k) for k in ("", "desktop")]
        for key in ("desk", "entrusted", "voice"):
            self.assertNotIn(key, brains[0].told)
        for _ in range(2):
            owner.desk = {"date": DAY, "text": "Old task", "expires": time.time() + 300}
            for brain in brains:
                self.assertIn("Old task", "\n".join(owner._news_for_brain(brain)))
                self.assertEqual(owner._news_for_brain(brain), [])
            owner.desk = None
            for brain in brains:
                notice = "\n".join(owner._news_for_brain(brain))
                self.assertIn("失效", notice)
                self.assertNotIn("Old task", notice)
                self.assertNotIn("desk", brain.told)
                self.assertEqual(owner._news_for_brain(brain), [])
        for day, expires in ((DAY, 0), ("2026-01-14", time.time() + 300)):
            owner.desk = {"date": day, "text": "Do not use", "expires": expires}
            self.assertEqual(owner._desk_text(), "")

    def test_revoked_access_before_dispatch_clears_the_desk_and_recovers(self):
        async def exercise():
            owner = self.desk_owner()
            brain = self.turns.Brain("desktop")
            with patch.object(self.turns, "fetch_desk", side_effect=["Old task", EngineError(), "New task"]):
                poll = asyncio.create_task(owner.desk_forever())
                try:
                    await asyncio.sleep(0)
                    await asyncio.wait_for(owner.desk_ready.wait(), timeout=1)
                    self.assertIn("Old task", "\n".join(owner._news_for_brain(brain)))
                    await owner._desk_for_turn()
                    self.assertIsNone(owner.desk)
                    self.assertIn("失效", "\n".join(owner._news_for_brain(brain)))
                    await owner._desk_for_turn()
                    self.assertIn("New task", "\n".join(owner._news_for_brain(brain)))
                finally:
                    poll.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await poll
        asyncio.run(exercise())

    def test_lost_access_clears_only_hub_items_and_offers(self):
        async def exercise():
            owner = self.desk_owner()
            self.add()
            owner.entrusted = self.hand
            visible = {"items": [{"id": "other", "origin": "entrusted", "open": True, "title": "Other device"}]}
            self.hand.from_hub(visible)
            self.hand.offering = {"id": "h:other"}
            shown = asyncio.Queue()

            async def native(command, **payload):
                if command == "entrustedSync":
                    await shown.put([row["id"] for row in payload["items"]])

            owner.native = native
            with patch.object(self.hand.hub, "exchange", side_effect=[None, visible]):
                poll = asyncio.create_task(owner.hub_forever())
                try:
                    self.assertEqual(await asyncio.wait_for(shown.get(), timeout=1), ["first"])
                    self.assertIsNone(self.hand.offering)
                    self.assertEqual(len(self.hand.hub.outbox), 1)
                    owner.hub_soon()
                    self.assertEqual(set(await asyncio.wait_for(shown.get(), timeout=1)), {"first", "h:other"})
                finally:
                    poll.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await poll
        asyncio.run(exercise())

    def test_desk_drops_failed_reads_and_recovers_at_the_next_wake(self):
        async def exercise():
            owner = self.desk_owner()
            owner.desk = {"date": DAY, "text": "Old task", "expires": time.time() + 300}
            async def wait_for_read():
                for _ in range(200):
                    if owner.desk_wake is not None and not owner.desk_wake.is_set() and reads.call_count:
                        # Give the executor a chance to deliver the result to the loop.
                        if not owner._desk_text() or "Recovered" in owner._desk_text():
                            return
                    await asyncio.sleep(0.005)
                self.fail("A broken desk reply stopped the refresh loop")
            with patch.object(self.turns, "fetch_desk", side_effect=[EngineError(), AttributeError(), "Recovered"]) as reads:
                poll = asyncio.create_task(owner.desk_forever())
                try:
                    for _ in range(2):
                        await wait_for_read()
                        self.assertEqual(owner._desk_text(), "")
                        owner.desk = {"date": DAY, "text": "Old task", "expires": time.time() + 300}
                        owner.desk_wake.set()
                    await wait_for_read()
                    self.assertEqual(owner._desk_text(), "Recovered")
                    self.assertEqual(reads.call_count, 3)
                finally:
                    poll.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await poll
        asyncio.run(exercise())

    def test_write_during_refresh_invalidates_the_cache_and_discards_the_in_flight_result(self):
        import threading
        async def exercise():
            owner = self.desk_owner()
            owner.desk = {"date": DAY, "text": "Before", "expires": time.time() + 300}
            blocked, release = threading.Event(), threading.Event()
            seen = []
            def read(day):
                seen.append(day)
                if len(seen) == 1:
                    blocked.set()
                    release.wait(2)
                    return "Stale"
                return "Fresh"
            with patch.object(self.turns, "fetch_desk", side_effect=read):
                poll = asyncio.create_task(owner.desk_forever())
                try:
                    self.assertTrue(await asyncio.to_thread(blocked.wait, 1))
                    result = await owner._tell_workbench({"kind": "capture", "text": "Task done"})
                    self.assertTrue(result["success"])
                    self.assertEqual(owner._desk_text(), "")
                    release.set()
                    for _ in range(200):
                        if owner._desk_text():
                            break
                        await asyncio.sleep(0.005)
                    self.assertEqual(owner._desk_text(), "Fresh")
                    self.assertEqual(seen, [DAY, DAY])
                    self.assertEqual(len(self.writes()), 1)
                finally:
                    release.set()
                    poll.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await poll
        asyncio.run(exercise())

    def test_stale_or_untrusted_action_and_non_owner_words_are_blocked(self):
        owner = self.hands.Hands()
        owner.said = [("note", "Task done")]
        args = {"kind": "complete", "item": "item-a", "action": "action-a", "revision": 2, "date": DAY}
        for changed in ({"text": "other"}, {"revision": 1}, {"action": "other"}, {"item": "other"}):
            result = asyncio.run(owner._tell_workbench({**args, "text": "Task done", **changed}))
            self.assertFalse(result["success"])
        self.card["can_complete"] = False
        self.assertFalse(asyncio.run(owner._tell_workbench({**args, "text": "Task done"}))["success"])
        self.assertEqual(self.writes(), [])

    def test_stop_while_checking_the_current_card_does_not_send_the_answer(self):
        owner = self.desk_owner()
        job = self.turns.Job(None, [], None)
        original = self.reply

        def reply(req):
            if req["op"] == "today":
                job.stopping = True
            return original(req)

        self.reply = reply
        args = {"kind": "complete", "text": "Task done", "item": self.card["id"], "action": self.card["action_id"],
                "revision": self.card["revision"], "date": DAY}
        result = asyncio.run(owner._run_tool("tell_workbench", args, job))
        self.assertTrue(job.stopping)
        self.assertEqual([req["op"] for req in self.calls], ["today"])
        self.assertFalse(result["success"])
        self.assertFalse(self.writes())

    def test_daily_items_and_original_workbench_actions_share_one_endpoint(self):
        self.card["private_extra"] = "omitted"
        shown = json.loads(self.turns.fetch_desk(DAY))
        self.assertEqual(shown["action_id"], "action-a")
        self.assertEqual(shown["revision"], 2)
        self.assertNotIn("private_extra", shown)
        owner = self.hands.Hands()
        owner.said = [("message", "These are test words")]
        for kind in ("capture", "supplement", "answer", "complete"):
            args = {"kind": kind, "text": "test words", "item": shown["id"], "action": shown["action_id"],
                    "revision": shown["revision"], "date": shown["date"]}
            self.assertTrue(asyncio.run(owner._tell_workbench(args))["success"])
            packet = self.hands.workbench_packet(args, owner.said, DAY)
            req = self.writes()[-1]
            self.assertEqual(req["request_id"], packet.pop("source_id"))
            self.assertEqual(req["op"], "tell" if kind == "capture" else "respond")
            self.assertEqual(req["args"], packet)

    def test_no_fallback_to_file_live_source_script_or_old_desk_when_unavailable(self):
        self.connections.side_effect = OSError("offline")
        old = {"ontology_source": {"url": LEGACY, "snapshot": str(self.root / "old")}}
        owner = self.hands.Hands()
        owner.said = [("note", "Test")]
        with (patch.object(self.ontology, "CONFIG", old), patch.object(self.ontology, "FileOntology") as file,
              patch.object(self.hands.subprocess, "run") as script,
              patch("urllib.request.build_opener") as desk, patch("hub.build_opener") as hub):
            memory = self.ontology.Memory(root=self.root)
            self.assertIsNone(memory.journal)
            self.assertEqual(asyncio.run(memory.context()), "")
            self.assertFalse(asyncio.run(owner._tell_workbench({"kind": "capture", "text": "Test"}))["success"])
            with self.assertRaises(EngineError):
                self.turns.fetch_desk(DAY)
            self.add()
            self.assertIsNone(self.sync())
            self.assertEqual(self.hand.get("first")["state"], "held")
            for old_route in file, script, desk, hub:
                old_route.assert_not_called()

    def test_owner_correction_is_cited_and_requires_a_matching_receipt(self):
        memory = self.ontology.Memory(root=self.root)
        words = "纠正：old.status = paused"
        event = {"role": "owner", "text": words, "at": time.time()}
        self.assertIsNone(asyncio.run(memory.correct(words, {**event, "role": "tako"}, "desktop", {})))
        self.assertEqual(self.calls, [])
        self.assertEqual(asyncio.run(memory.correct(words, event, "desktop", {})), "")
        context = asyncio.run(memory.context())
        self.assertIn('"status":"paused"', context)
        self.assertIn('"kind":"statement"', context)
        req = self.writes()[0]
        change = req["args"]["correction"]
        self.assertEqual(change["id"], "project:one")
        self.assertEqual(change["evidence"][0]["quote"], words)
        self.assertTrue(change["evidence"][0]["ref"].startswith("tako:"))
        self.assertNotIn(str(self.root), json.dumps(req))
        original = {**change, "evidence": [{"ref": str(self.root / "records" / (self.records._day(event["at"]) + ".md"))
                                            + "#owner-" + str(event["at"]), "quote": words}]}
        self.engine.correct(original)
        self.assertEqual(self.writes()[1], req)
        self.assertTrue(original["evidence"][0]["ref"].startswith("/"))
        with self.assertRaises(EngineError):
            self.engine.correct({**original, "fields": {"home": "private"}})
        self.reply = lambda body: (200, {**self.envelope(body, {}), "request_id": "wrong"})
        with self.assertRaises(EngineError):
            self.engine.correct(change)

    def test_offline_owner_edits_and_closure_replay_in_order_with_stable_evidence(self):
        self.add()
        self.hand.append(self.hand.items["first"], "change", text="Edited", quote="Edit now")
        self.hand.respond("first", "done")
        queued = list(self.hand.hub.outbox)
        with patch.object(self, "reply", side_effect=OSError("offline")):
            self.assertIsNone(self.sync())
        self.restart(self.engine)
        self.sync()
        self.assertEqual(self.hand.hub.outbox, [])
        writes = self.writes()
        self.assertEqual([r["op"] for r in writes], ["tell", "tell", "respond"])
        self.assertEqual([r["request_id"] for r in writes], [p["request_id"] for p in queued])
        self.assertEqual([r["args"]["quote"] for r in writes[:2]], ["Keep task", "Edit now"])
        self.assertEqual([r["args"]["revision"] for r in writes[:2]], [1, 2])
        self.assertEqual([r["args"]["event_id"] for r in writes[:2]], [p["event_id"] for p in queued[:2]])
        self.assertEqual(writes[-1]["args"]["id"], "remote:tako:first")
        self.assertNotIn("quote", writes[-1]["args"])
        self.assertEqual(len({r["args"]["ref"] for r in writes}), 3)
        for r in writes:
            self.assertFalse(set(r["args"]) & {"op", "request_id", "_endpoint", "local"})
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(self.token.encode(), path.read_bytes())

    def test_retry_after_lost_reply_preserves_the_identical_request(self):
        self.add()
        good = self.reply
        self.reply = lambda req: (200, {**good(req)[1], "request_id": "other"}) if req["op"] == "tell" else good(req)
        self.assertIsNone(self.sync())
        self.restart(self.engine)
        self.reply = good
        self.sync()
        self.assertEqual(len(self.writes()), 2)
        self.assertEqual(self.writes()[0], self.writes()[1])
        self.assertEqual(self.hand.hub.outbox, [])

    def test_remote_completion_and_undo_do_not_generate_owner_writes(self):
        self.add()
        self.sync()
        remote = self.hand.hub.twins["first"]
        self.assertEqual(remote, "remote:tako:first")
        normal = self.reply
        status, visible = None, []

        def reply(req):
            if req["op"] == "show":
                self.assertEqual(req["args"], {"id": remote})
                if status is None:
                    raise OSError("access denied")
                return 200, self.envelope(req, {"item": {"id": "Test task", "kind": "action", "status": status}})
            if req["op"] == "today":
                return 200, self.envelope(req, {"items": visible, "entrust_version": 1})
            return normal(req)

        self.reply = reply
        for status in (None, "open", "completed"):
            self.hand.from_hub(self.sync())
            self.assertEqual(self.hand.get("first")["state"], "done" if status == "completed" else "held")
        self.assertEqual(self.hand.hub.outbox, [])
        self.restart(self.engine)
        self.assertFalse(self.hand.pending())
        visible.append({"id": remote, "origin": "entrusted", "open": True, "title": "Test task"})
        self.hand.from_hub(self.sync())
        self.assertEqual([row["id"] for row in self.hand.pending()], ["first"])
        self.assertEqual(self.hand.hub.outbox, [])
        self.assertEqual([req["op"] for req in self.writes()], ["tell"])

    def test_switches_never_move_the_queue_between_channels_or_endpoints(self):
        self.add()
        self.restart(MemoryEngine(OTHER, self.token))
        self.add("second")
        self.sync()
        self.assertEqual([r["request_id"] for r in self.writes()], ["tako:second"])
        self.restart(None)
        with patch.object(self.hand.hub, "_open", return_value={"items": [], "entrust_version": 1}) as legacy:
            self.sync()
            legacy.assert_called_once_with()
        self.add("third")
        self.restart(self.engine)
        self.sync()
        self.assertEqual([r["request_id"] for r in self.writes()], ["tako:second", "tako:first"])
        self.assertEqual(self.hand.hub.outbox, [])
        self.restart(None)
        self.assertEqual(self.hand.hub.outbox[0]["request_id"], "tako:third")

    def test_a_crash_before_queue_or_binding_cannot_redirect_an_owner_request(self):
        with patch.object(self.hand.hub, "entrusted", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.add()
        self.restart(MemoryEngine(OTHER, self.token))
        self.sync()
        self.assertEqual(self.writes(), [])
        self.restart(self.engine)
        self.sync()
        self.assertEqual(self.writes()[0]["request_id"], "tako:first")

    def test_draft_unbound_old_queue_and_missing_revision_support_stay_local(self):
        self.add(draft=True)
        self.hand.respond("first", "done")
        self.assertEqual(self.hand.hub.outbox, [])
        old = {"op": "entrust", "request_id": "tako:old", "text": "old"}
        self.hand.hub.path.write_text(json.dumps([old]))
        self.restart(self.engine)
        self.sync()
        self.assertEqual(self.hand.hub.outbox, [old])
        self.add("second")
        self.reply = lambda req: (200, self.envelope(req, {"items": []}))
        self.assertIsNone(self.sync())
        self.assertEqual(self.writes(), [])

    def test_permanent_rejection_parks_one_task_and_never_persists_the_error_body(self):
        self.add()
        self.add("second")
        good = self.reply
        def reply(req):
            if req["request_id"] == "tako:first":
                return 409, {"version": "1.0", "request_id": req["request_id"], "ok": False,
                             "error": {"code": self.token, "retryable": False}}
            return good(req)
        self.reply = reply
        self.sync()
        self.assertEqual(self.hand.hub.outbox[0]["_conflict"], "rejected")
        self.assertNotIn(self.token, self.hand.hub.path.read_text())
        self.assertIn("second", self.hand.hub.twins)

    def test_auth_failure_never_permanently_blocks_recovery(self):
        self.add()
        good = self.reply
        def reply(req):
            if req["op"] == "tell":
                return 401, {"version": "1.0", "request_id": req["request_id"], "ok": False,
                             "error": {"code": "forbidden", "retryable": False}}
            return good(req)
        self.reply = reply
        self.assertIsNone(self.sync())
        self.assertNotIn("_conflict", self.hand.hub.outbox[0])
        self.reply = good
        self.sync()
        self.assertEqual(self.hand.hub.outbox, [])

    def test_read_only_scope_keeps_the_view_and_replays_the_original_edit_after_restart(self):
        self.add()
        good = self.reply
        def read_only(req):
            if req["op"] == "tell":
                return 200, {"version": "1.0", "request_id": req["request_id"], "ok": False,
                             "error": {"code": "FORBIDDEN", "retryable": False}}
            return good(req)
        self.reply = read_only
        self.assertIsNotNone(self.sync())
        original, = self.writes()
        self.assertNotIn("_conflict", self.hand.hub.outbox[0])
        self.restart(self.engine)
        self.reply = good
        self.sync()
        self.assertEqual(self.writes(), [original, original])
        self.assertEqual(self.hand.hub.outbox, [])

    def test_an_error_with_success_data_is_not_a_permanent_rejection(self):
        self.add()
        good = self.reply
        def ambiguous(req):
            status, result = good(req)
            if req["op"] == "tell":
                result.update(ok=False, error={"code": "CONFLICT", "retryable": False})
            return status, result
        self.reply = ambiguous
        self.assertIsNone(self.sync())
        self.assertNotIn("_conflict", self.hand.hub.outbox[0])
        self.reply = good
        self.sync()
        self.assertEqual(self.hand.hub.outbox, [])

    def test_memory_check_never_writes_or_displays_config_or_people(self):
        import tako_cli
        token = self.root / "access"
        config = self.root / "config.json"
        with patch.object(tako_cli, "HOME", self.root):
            self.assertTrue(tako_cli.memory_status()["next_step"])
            config.write_text(json.dumps({"MEMORY_ENGINE_URL": URL, "MEMORY_ENGINE_TOKEN_FILE": str(token)}))
            self.assertIn("授权", tako_cli.memory_status()["next_step"])
            self.connections.assert_not_called()
            token.write_text(self.token)
            token.chmod(0o600)
            self.assertEqual(tako_cli.memory_status(), {"ok": True, "next_step": None})
            self.reply = lambda req: (403, {"version": "1.0", "request_id": None, "ok": False,
                                           "error": {"code": "FORBIDDEN", "retryable": False}})
            self.assertIn("授权", tako_cli.memory_status()["next_step"])
            self.reply = lambda req: (500, {})
            self.assertIn("服务", tako_cli.memory_status()["next_step"])
            self.assertEqual([req["op"] for req in self.calls], ["show"] * 3)
            self.assertFalse((self.root / "agent.json").exists())

    def test_instance_is_optional_but_invalid_or_partial_binding_is_never_downgraded(self):
        fingerprint = secrets.token_hex(32)
        config = {"MEMORY_ENGINE_URL": URL, "MEMORY_ENGINE_TOKEN_FILE": str(self.root / "access"),
                  "MEMORY_ENGINE_INSTANCE": fingerprint}
        self.assertEqual(MemoryEngine.configured(config, {}).instance, fingerprint)
        for value in (None, False, "", fingerprint + "\n", fingerprint[:-1], "A" * 64):
            bad = dict(config, MEMORY_ENGINE_INSTANCE=value)
            self.assertFalse(MemoryEngine.configured(bad, {}).configured_for_requests)
        env = {"MEMORY_ENGINE_INSTANCE": fingerprint}
        self.assertFalse(MemoryEngine.configured(config, env).configured_for_requests)
        self.assertEqual(env, {})
        env = dict(MEMORY_ENGINE_INSTANCE=fingerprint, MEMORY_ENGINE_URL=URL, MEMORY_ENGINE_TOKEN=self.token)
        engine = MemoryEngine.configured({}, env)
        self.assertEqual(env, {})
        self.binding = fingerprint
        self.assertEqual(engine.today(DAY), [self.card])

    def test_bound_queue_requires_one_matching_header_before_acknowledgement(self):
        self.binding = secrets.token_hex(32)
        self.restart(MemoryEngine(URL, self.token, instance=self.binding))
        self.add()
        for self.echo in ([], [secrets.token_hex(32)], [self.binding, self.binding]):
            self.assertIsNone(self.sync())
            self.assertEqual(len(self.hand.hub.outbox), 1)
        self.echo = None
        self.sync()
        self.assertEqual(self.hand.hub.outbox, [])
        self.assertEqual(self.writes(), [self.writes()[0]] * 4)

    def test_same_port_and_request_id_keep_bound_and_unbound_edits_separate(self):
        a, b = secrets.token_hex(32), secrets.token_hex(32)
        def select(instance):
            self.binding = instance
            self.restart(MemoryEngine(URL, self.token, instance=instance))
        self.add("older")
        select(a)
        self.add()
        first = self.hand.hub.outbox[-1]["event_id"]
        select(b)
        self.sync()
        self.assertFalse(self.writes())
        self.add()
        second = self.hand.hub.outbox[-1]["event_id"]
        self.assertNotEqual(first, second)
        self.sync()
        self.assertEqual([r["args"]["event_id"] for r in self.writes()], [second])
        select(None)
        self.sync()
        self.assertEqual([r["request_id"] for r in self.writes()], ["tako:first", "tako:older"])
        select(a)
        self.sync()
        self.assertEqual(self.writes()[-1]["args"]["event_id"], first)
        self.assertEqual(self.hand.hub.outbox, [])

    def test_unacknowledged_close_never_follows_a_port_to_another_instance(self):
        self.binding = secrets.token_hex(32)
        old = MemoryEngine(URL, self.token, instance=self.binding)
        self.restart(old)
        self.add()
        self.hand.respond("first", "done")
        self.binding = secrets.token_hex(32)
        self.restart(MemoryEngine(URL, self.token, instance=self.binding))
        self.sync()
        self.assertFalse(self.writes())
        self.binding = old.instance
        self.restart(old)
        self.sync()
        self.assertEqual([r["op"] for r in self.writes()], ["tell", "respond"])

    def test_same_port_and_id_after_interrupted_keep_replay_only_that_centers_history(self):
        first, second = secrets.token_hex(32), secrets.token_hex(32)
        def use(instance):
            self.binding = instance
            self.restart(MemoryEngine(URL, self.token, instance=instance))
        use(first)
        self.add()
        old = self.hand.hub.outbox[0]
        use(second)
        with patch.object(self.hand.hub, "entrusted", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.add()
        use(second)
        current = self.hand.items["first"]["entrust_event"]["event_id"]
        self.assertNotEqual(current, old["event_id"])
        self.sync()
        self.assertEqual([r["args"]["event_id"] for r in self.writes()], [current])
        self.assertEqual(self.hand.hub.outbox, [old])
        use(first)
        self.sync()
        self.assertEqual([r["args"]["event_id"] for r in self.writes()], [current, old["event_id"]])
        self.assertEqual(self.hand.hub.outbox, [])

    def test_missing_history_binding_is_not_inferred_from_a_shared_id_or_receipt(self):
        self.binding = secrets.token_hex(32)
        self.restart(MemoryEngine(URL, self.token, instance=self.binding))
        self.add()
        item = dict(self.hand.items["first"])
        item.pop("entrust_endpoint")
        hub = self.Hub(None, self.root / "new", items=[item], engine=self.hand.hub.engine)
        hub.bindings[item["id"]] = {hub.destination}
        hub.entrusted(item)
        self.assertIsNone(hub.response_packet(item, "done", "time", time.time()))
        self.assertEqual(hub.outbox, [])


if __name__ == "__main__":
    unittest.main()
