"""Offline regression tests for the persisted entrust wire and its legacy fallback."""
import json
import os
import sys
import tempfile
import unittest
from http.client import RemoteDisconnected
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources" / "brain"))


class FakeWorkBench:
    def __init__(self):
        self.modern = True
        self.posts = []
        self.known = {}
        self.fail_reply = False
        self.conflict = None

    def open(self, body=None):
        if body is None:
            return {"items": [], **({"entrust_version": 1} if self.modern else {})}
        self.posts.append(dict(body))
        request = body["request_id"]
        item = {"id": request, "open": True}
        if body["op"] == "respond":
            return {"id": body["id"], "response": body["response"],
                    "open": body["response"] not in ("done", "dropped")}
        if "entrust_version" not in body:
            return {"item": item}
        if request == self.conflict:
            raise HTTPError("", 409, "", {}, None)
        prior = self.known.get(request)
        duplicate = prior == body
        assert duplicate or body["revision"] == (prior["revision"] + 1 if prior else 1)
        self.known[request] = body
        if self.fail_reply:
            self.fail_reply = False
            raise RemoteDisconnected()
        return {"item": item, "entrust_version": 1, "revision": body["revision"],
                "event_id": body["event_id"], "replayed": duplicate}


class EntrustRevisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = tempfile.TemporaryDirectory(dir=Path.cwd(), prefix=".entrust-test-")
        cls.addClassCleanup(cls.runtime.cleanup)
        home = patch.dict(os.environ, {"TAKO_HOME": cls.runtime.name})
        home.start()
        cls.addClassCleanup(home.stop)
        import entrusted
        import hub
        import records
        from settings import ZONE
        cls.Entrusted, cls.Hub, cls.records, cls.zone = entrusted.Entrusted, hub.Hub, records, ZONE

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=self.runtime.name)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        output = patch.object(self.records, "folder", return_value=self.root / "records")
        output.start()
        self.addCleanup(output.stop)
        self.fake = FakeWorkBench()
        self.hand = self.restart()

    def restart(self, url="http://127.0.0.1/api/ontology"):
        self.hand = self.Entrusted()
        self.hand.hub = self.Hub(url, self.root, items=self.hand.items.values())
        self.hand.hub._open = self.fake.open
        return self.hand

    def add(self, text="first", due=None, place=None):
        item = {"id": "a" + str(len(self.hand.items)), "created": 10, "source": "owner"}
        return self.hand.append(item, "keep", state="held", text=text, quote="keep it",
                                due=due, place=place or {})

    def edit(self, item, text, due=None, place=None):
        return self.hand.append(self.hand.items[item["id"]], "change", state="held", text=text,
                                quote="make this change", due=due, place=place or {})

    def sync(self):
        return self.hand.hub.exchange(self.hand.own_pending())

    def center(self, engine):
        self.hand = self.Entrusted()
        self.hand.hub = self.Hub(None, self.root, items=self.hand.items.values(), engine=engine)
        self.hand.hub._open = self.fake.open
        return self.hand

    def entries(self, key):
        return [meta for _, meta, _ in self.records._recent() if meta.get("id") == key]

    def test_center_history_stays_private_to_compatible_readers_through_switch_and_reopen(self):
        import secrets
        from memory_engine import MemoryEngine
        from ontology import owner_actions
        engine = MemoryEngine("http://127.0.0.1:8800/api/memory", secrets.token_hex(20), instance=secrets.token_hex(32))
        self.center(engine)
        kept = self.add()
        key = kept["id"]
        self.restart()
        edited = self.edit(kept, "updated")
        self.hand._observe_place_offer(edited, {"id": key}, {"shown": key}, edited["at"])
        self.assertEqual(self.restart().get(key)["place_shown_at"], edited["at"])
        self.assertTrue(self.hand.respond(key, "later"))
        self.assertTrue(self.hand.respond(key, "done"))
        self.assertTrue(self.restart().respond(key, "restore"))
        self.sync()
        self.assertFalse(self.fake.posts)
        self.assertEqual([m["r"] for m in self.entries(key) if m["r"] != "entrust_delivery"],
                         ["entrusted_memory", "entrusted_memory", "entrusted_memory_exposure",
                          "entrusted_memory", "entrusted_memory", "entrusted_memory"])
        item = self.center(engine).get(key)
        self.assertEqual((item["text"], item["state"]), ("updated", "held"))
        self.assertEqual([e["revision"] for e in item["entrust_events"]], [1, 2])
        self.assertIn(item["text"], self.hand.memory())
        self.assertEqual(self.hand.native_state()["items"][0]["text"], item["text"])
        action = owner_actions()["action:entrusted:" + key]
        self.assertEqual((action["name"], action["status"]), ("updated", "open"))
        self.assertTrue(action["sources"][0].endswith("#entrusted-" + key))

    def test_unbound_and_incomplete_center_never_fall_back_to_legacy_records(self):
        from memory_engine import MemoryEngine
        for engine in (MemoryEngine("http://127.0.0.1:8800/api/memory"), MemoryEngine(None)):
            with self.subTest(url=engine.url):
                self.center(engine)
                key = self.add()["id"]
                self.restart()
                self.assertTrue(self.hand.respond(key, "cancel"))
                self.assertFalse(self.hand.hub.outbox)
                self.assertEqual([m["r"] for m in self.entries(key) if m.get("action")],
                                 ["entrusted_memory", "entrusted_memory"])
                self.assertEqual(self.center(engine).get(key)["state"], "cancelled")

    def test_center_question_and_waiting_draft_do_not_become_legacy_promises(self):
        from memory_engine import MemoryEngine
        engine = MemoryEngine("http://127.0.0.1:8800/api/memory")
        self.center(engine)
        self.hand.append({"id": "draft", "source": "owner", "created": 1}, "ask",
                         state="asked", text="draft", quote="draft words", draft=True, draft_chat="chat", watch=True)
        self.assertTrue(self.restart().accept("draft"))
        self.assertTrue(self.restart().draft_sent("chat", "draft words"))
        self.sync()
        self.assertFalse(self.fake.posts)
        self.assertEqual([m["r"] for m in self.entries("draft")], ["entrusted_memory"] * 3)
        item = self.center(engine).get("draft")
        self.assertEqual((item["source"], item["state"], item["entrust_endpoint"]), ("owner", "held", None))
        self.assertEqual(self.hand.hub.outbox, [])

    def test_pre_split_center_history_replays_without_rewriting_existing_rows(self):
        from memory_engine import MemoryEngine
        engine = MemoryEngine("http://127.0.0.1:8800/api/memory")
        self.center(engine)
        first = self.add()
        role = next(m for m in self.entries(first["id"]) if m.get("action") == "keep")
        # The pre-split format used the same role regardless of destination.
        old = {**role, "id": "prior", "r": "entrusted"}
        old["entrust_event"] = {**old["entrust_event"], "request_id": "tako:prior"}
        self.records._append(self.records._day(old["at"]), self.records._block(old))
        prior = next(m for m in self.entries("prior") if m.get("action") == "keep")
        self.assertEqual(prior["r"], "entrusted")
        self.restart()
        self.edit(old, "updated")
        self.sync()
        self.assertEqual(self.fake.posts, [])
        self.assertEqual([m["r"] for m in self.entries("prior")], ["entrusted", "entrusted_memory"])
        self.assertEqual(self.entries("prior")[0], prior)
        item = self.center(engine).get("prior")
        self.assertEqual([p["revision"] for p in item["entrust_events"]], [1, 2])
        self.assertEqual(item["text"], "updated")

    def test_original_legacy_and_standalone_formats_survive_center_switch(self):
        from memory_engine import MemoryEngine
        legacy = self.add()
        self.restart(None)
        local = self.add("local")
        self.center(MemoryEngine("http://127.0.0.1:8800/api/memory"))
        for item in (legacy, local):
            self.edit(item, "updated")
            self.assertEqual([m["r"] for m in self.entries(item["id"]) if m.get("action")],
                             ["entrusted", "entrusted"])
        self.assertEqual(self.hand.hub.outbox, [])
        self.assertEqual(len(self.restart().own_pending()), 2)

    def test_reused_id_never_inherits_a_different_records_text_or_exposure(self):
        from memory_engine import MemoryEngine
        first = self.add()
        key = first["id"]
        engine = MemoryEngine(None)
        self.center(engine)
        second = self.hand.append({"id": key, "source": "owner", "created": 10}, "keep",
                                  state="held", text="updated", quote="make this change")
        self.records.entrust({"id": key, "at": second["at"], "action": "change", "text": first["text"]})
        self.records.entrust_exposure(key, second["at"], second["at"])
        replay = self.center(engine).get(key)
        self.assertEqual((replay["text"], replay["state"]), ("updated", "held"))
        self.assertNotIn("place_shown_at", replay)
        self.assertEqual(replay["entrust_events"], [second["entrust_event"]])
        self.restart(None)
        self.hand.append({"id": key, "source": "owner", "created": 10}, "keep",
                         state="held", text="local", quote="keep it")
        local = self.restart(None).get(key)
        self.assertEqual(len(local["entrust_events"]), 1)
        self.assertNotIn("entrust_endpoint", local)
        self.assertEqual(local["text"], "local")

    def test_agent_cannot_sign_an_owner_change_or_cancellation(self):
        key = self.add()["id"]
        job = SimpleNamespace(owner_words="replace this", utterances=[], asked_at=10,
                              record_id=2, agent_source="other-client")
        for action in ("change", "cancel", "keep"):
            with self.assertRaises(ValueError):
                self.hand.change(dict(action=action, id=key, text="changed", quote="replace this"), job)
        self.sync()
        self.assertEqual([p["text"] for p in self.fake.posts], ["first"])

    def test_keep_does_not_silently_modify_or_revive_an_existing_card(self):
        key = self.add()["id"]
        job = SimpleNamespace(owner_words="repeat", utterances=[], asked_at=10, record_id=2)
        for state in ("held", "done"):
            if state == "done":
                self.hand.respond(key, "done")
            with self.assertRaises(ValueError):
                self.hand.change(dict(action="keep", id=key, text="changed", quote="repeat"), job)
            self.assertEqual(self.hand.items[key]["state"], state)
            self.assertEqual(self.hand.items[key]["text"], "first")

    def test_mismatched_card_ack_cannot_redirect_a_later_response(self):
        first = self.add()
        self.sync()
        key = first["id"]
        original = self.hand.hub.twins[key]
        self.edit(first, "revised")

        def swapped(body=None):
            result = self.fake.open(body)
            if body:
                result["item"]["id"] = "another-card"
            return result

        self.hand.hub._open = swapped
        self.assertIsNone(self.sync())
        self.assertEqual(self.hand.hub.twins[key], original)
        self.assertEqual(len(self.hand.hub.outbox), 1)
        self.restart()
        self.sync()
        self.assertFalse(self.hand.hub.outbox)

    def test_open_reply_is_not_proof_of_completion(self):
        first = self.add()
        self.sync()
        self.hand.respond(first["id"], "done")

        def wrong(body=None):
            result = self.fake.open(body)
            if body:
                result["open"] = True
            return result

        self.hand.hub._open = wrong
        self.assertIsNone(self.sync())
        self.assertEqual(self.hand.hub.outbox[0]["response"], "done")
        self.restart()
        self.sync()
        self.assertFalse(self.hand.hub.outbox)

    def test_invalid_outlets_do_not_enable_a_legacy_write(self):
        self.add()
        for invalid in ({}, {"items": [], "entrust_version": True}, {"items": [], "entrust_version": 2}):
            self.hand.hub._open = lambda body=None: invalid
            self.assertIsNone(self.sync())
            self.assertEqual(len(self.hand.hub.outbox), 1)
            self.assertNotIn("mode", self.hand.hub.delivery.get("a0", {}))

    def test_normal_owner_tools_create_and_edit_a_sequence(self):
        job = SimpleNamespace(owner_words="remember the item", utterances=[], asked_at=10,
                              record_id=1, key="desktop", name="desktop", chat=None,
                              window=None, chat_name=None)
        first = self.hand.change({"action": "keep", "text": "original", "quote": job.owner_words}, job)
        job.owner_words = "use the new title"
        edited = self.hand.change({"action": "change", "id": first["id"], "text": "changed",
                                   "quote": job.owner_words}, job)
        self.sync()
        self.assertEqual([p["quote"] for p in self.fake.posts], ["remember the item", "use the new title"])
        self.assertEqual(edited["entrust_event"]["revision"], 2)
        self.assertEqual(first["id"], edited["id"])

    def test_unverified_history_does_not_write_legacy_or_block_other_items(self):
        first = self.add()
        self.edit(first, "missing earlier event")
        self.hand.hub.outbox.pop(0)
        self.hand.items[first["id"]].pop("entrust_events")
        other = self.add("separate")
        self.sync()
        self.assertEqual([p["request_id"] for p in self.fake.posts], ["tako:" + other["id"]])
        self.assertEqual(self.hand.hub.outbox[0]["_conflict"], "unverified_history")

    def test_multiple_edits_survive_restart_and_revert_text(self):
        first = self.add(due=1000, place={"chat": "test contact"})
        self.edit(first, "second")
        last = self.edit(first, "first")
        self.assertEqual([p["revision"] for p in self.hand.hub.outbox], [1, 2, 3])
        self.restart()
        self.assertEqual(self.hand.items[first["id"]]["entrust_event"], last["entrust_event"])
        self.assertIsNotNone(self.sync())
        sent = self.fake.posts
        self.assertEqual([(p["revision"], p["text"]) for p in sent], [(1, "first"), (2, "second"), (3, "first")])
        self.assertEqual(len({p["event_id"] for p in sent}), 3)
        self.assertEqual(len({p["request_id"] for p in sent}), 1)
        self.assertIsNone(sent[1]["due"])
        self.assertEqual(sent[1]["people"], [])

    def test_lost_reply_retries_same_packet_without_downgrade(self):
        self.add()
        self.fake.fail_reply = True
        self.assertIsNone(self.sync())
        original = self.fake.posts[0]
        self.restart()
        self.fake.modern = False
        self.assertIsNotNone(self.sync())
        self.assertEqual(self.fake.posts, [original])
        self.fake.modern = True
        self.sync()
        self.assertEqual(self.fake.posts, [original, original])
        self.assertEqual(self.hand.hub.outbox, [])

    def test_legacy_queue_and_fixed_legacy_wire_survive_upgrade(self):
        prior = {"op": "entrust", "request_id": "tako:old", "text": "old", "at": 9}
        self.records.entrust({"id": "old", "at": 9, "action": "keep", "state": "done", "source": "owner"})
        self.records.entrust_delivery("old", self.hand.hub.url)
        (self.root / "hub-outbox.json").write_text(json.dumps([prior]))
        self.restart()
        self.fake.modern = False
        first = self.add()
        self.sync()
        self.assertEqual(self.fake.posts[0], prior)
        self.assertNotIn("entrust_version", self.fake.posts[1])
        self.restart()
        self.fake.modern = True
        self.edit(first, "updated")
        self.sync()
        self.assertEqual(self.fake.posts[-1]["text"], "updated")
        self.assertNotIn("entrust_version", self.fake.posts[-1])

    def test_conflict_is_durable_and_does_not_block_other_items(self):
        first = self.add()
        self.sync()
        self.fake.conflict = "tako:" + first["id"]
        self.edit(first, "conflict")
        self.edit(first, "next")
        other = self.add("separate")
        self.sync()
        self.assertIn("tako:" + other["id"], self.fake.known)
        self.assertEqual([(p["revision"], p.get("_conflict")) for p in self.hand.hub.outbox], [(2, 409), (3, None)])
        self.restart()
        self.fake.posts.clear()
        self.sync()
        self.assertEqual([p["request_id"] for p in self.fake.posts], ["tako:" + other["id"]])

    def test_local_history_recovers_in_order_when_a_hub_is_first_configured(self):
        self.hand.hub = self.Hub(None, self.root)
        first = self.add()
        final = self.edit(first, "second")
        self.assertEqual(self.hand.hub.outbox, [])

        self.restart()
        self.sync()
        self.assertEqual(self.fake.posts, [first["entrust_event"], final["entrust_event"]])
        self.assertEqual(self.fake.posts[-1]["at"], final["at"])
        self.assertEqual(self.fake.posts[0]["at"], first["at"])
        self.assertGreater(final["at"], first["at"])

    def test_offline_completion_uses_persisted_twin_after_restart(self):
        first = self.add()
        self.sync()
        identity = first["id"]
        remote = self.hand.hub.twins[identity]
        self.hand.respond(identity, "done")

        self.restart()
        self.assertEqual(self.hand.hub.twins[identity], remote)
        self.sync()
        self.assertEqual((self.fake.posts[-1]["id"], self.fake.posts[-1]["response"]), (remote, "done"))
        self.assertEqual(self.hand.hub.outbox, [])

    def fail_outbox(self):
        replace = Path.replace
        def replace_except_outbox(path, target):
            if target == self.root / "hub-outbox.json":
                raise OSError("outbox unavailable")
            return replace(path, target)
        return patch.object(Path, "replace", replace_except_outbox)

    def test_hub_only_card_stays_pending_if_its_close_cannot_be_persisted(self):
        self.hand.outside["h:remote"] = {"id": "h:remote", "hub": "remote", "from": "hub", "state": "held"}
        with self.fail_outbox():
            self.assertFalse(self.hand.respond("h:remote", "done"))
            self.assertEqual(self.hand.get("h:remote")["state"], "held")
            self.assertEqual(self.hand.hub.outbox, [])
        self.assertTrue(self.hand.respond("h:remote", "done"))
        self.restart()
        self.sync()
        self.assertEqual([(p["id"], p["response"]) for p in self.fake.posts], [("remote", "done")])
        self.assertEqual(self.records.entrusted(), {})

    def test_unwritten_close_recovers_exactly_once_at_its_original_endpoint(self):
        first, second = self.add(), self.add("second")
        self.sync()
        original = self.fake
        original.posts.clear()
        with self.fail_outbox():
            self.hand.respond(first["id"], "done")
            self.hand.respond(second["id"], "cancel")
        expected = [dict(op="respond", request_id=p["request_id"], at=p["at"], response=p["response"],
                         occasion=p["occasion"], id=self.hand.hub.twins[p["local"]]) for p in self.hand.hub.outbox]
        self.assertEqual([p["response"] for p in expected], ["done", "dropped"])
        self.fake = FakeWorkBench()
        self.restart("http://127.0.0.1:8801/api/ontology")
        self.sync()
        self.assertEqual(self.fake.posts, [])
        self.fake = original
        self.restart()
        self.sync()
        self.restart()
        self.sync()
        self.assertEqual(self.fake.posts, expected)

    def test_restart_between_local_close_and_enqueue_preserves_original_request(self):
        first = self.add()
        self.sync()
        with patch.object(self.hand.hub, "queue_response", side_effect=RuntimeError("interrupted")) as queue:
            with self.assertRaises(RuntimeError):
                self.hand.respond(first["id"], "done")
        packet = queue.call_args.args[0]
        self.restart()
        self.assertEqual(self.hand.hub.outbox, [packet])
        self.sync()
        self.assertEqual(self.fake.posts[-1]["request_id"], packet["request_id"])

    def test_acknowledged_close_does_not_replay_when_queue_removal_failed(self):
        first = self.add()
        self.sync()
        self.hand.respond(first["id"], "done")
        with self.fail_outbox():
            self.sync()
        self.restart()
        self.sync()
        self.assertEqual([p["op"] for p in self.fake.posts], ["entrust", "respond"])
        self.assertEqual(self.hand.hub.outbox, [])
        self.assertEqual(json.loads(self.hand.hub.path.read_text()), [])

    def test_unconfirmed_close_retries_same_request_if_receipt_cannot_be_written(self):
        first = self.add()
        self.sync()
        self.hand.respond(first["id"], "cancel")
        with patch.object(self.records, "entrust_delivery", side_effect=OSError("receipt unavailable")):
            self.assertIsNone(self.sync())
        self.assertEqual(len(self.hand.hub.outbox), 1)
        self.restart()
        self.sync()
        self.assertEqual([p["op"] for p in self.fake.posts], ["entrust", "respond", "respond"])
        self.assertEqual(self.fake.posts[1], self.fake.posts[2])
        self.assertEqual(self.hand.hub.outbox, [])

    def test_lost_queued_create_and_edit_precede_their_close(self):
        with self.fail_outbox():
            first = self.add()
            self.edit(first, "second")
            self.hand.respond(first["id"], "done")
        self.restart()
        self.sync()
        self.assertEqual([p.get("revision", p.get("response")) for p in self.fake.posts], [1, 2, "done"])
        self.assertEqual(self.fake.posts[-1]["id"], self.fake.posts[0]["request_id"])

    def test_prior_local_done_or_mismatched_close_does_not_create_a_response(self):
        first, second = self.add(), self.add("another")
        self.sync()
        at = second["at"] + 1
        self.records.entrust(dict(id=first["id"], at=at, action="done", state="done"))
        alien = self.hand.hub.response_packet(first, "done", "", at)
        self.records.entrust(dict(id=second["id"], at=at, action="done", state="done", hub_close=alien))
        self.restart()
        self.sync()
        self.assertEqual([p["op"] for p in self.fake.posts], ["entrust", "entrust"])

    def test_close_while_an_edit_is_in_flight_survives_its_acknowledgement(self):
        first = self.add()
        self.sync()
        self.edit(first, "updated")
        post = self.fake.open
        def close_during_edit(body=None):
            if body and body.get("revision") == 2:
                self.hand.respond(first["id"], "done")
            return post(body)
        self.hand.hub._open = close_during_edit
        with self.fail_outbox():
            self.sync()
        self.restart()
        self.sync()
        self.assertEqual([p["response"] for p in self.fake.posts if p["op"] == "respond"], ["done"])
        self.assertEqual(self.hand.hub.outbox, [])

    def test_old_respond_without_known_twin_stays_queued(self):
        old = {"op": "respond", "request_id": "old-response", "local": "old", "response": "done"}
        (self.root / "hub-outbox.json").write_text(json.dumps([old]))
        self.restart()
        self.add("separate")
        self.sync()
        self.assertEqual(self.hand.hub.outbox, [old])
        self.assertEqual([entry["op"] for entry in self.fake.posts], ["entrust"])
        self.restart()
        self.assertEqual(self.hand.hub.outbox, [old])

    def test_legacy_field_edits_wait_but_can_close_the_remote_card(self):
        self.fake.modern = False
        scenarios = ((None, {"chat": "first contact"}), (1000, {"chat": "new contact"}), (1000, {}))
        for due, place in scenarios:
            first = self.add(due=1000, place={"chat": "first contact"})
            self.sync()
            identity = first["id"]
            remote = self.hand.hub.twins[identity]
            pending = self.edit(first, "changed", due=due, place=place)["entrust_event"]
            self.hand.respond(identity, "done")

            self.restart()
            self.fake.posts.clear()
            self.sync()
            fields = [p for p in self.hand.hub.outbox if p.get("event_id") == pending["event_id"]]
            self.assertEqual(fields, [{**pending, "_endpoint": self.hand.hub.url, "_conflict": "legacy_fields"}])
            self.assertIn((remote, "done"), [(p.get("id"), p.get("response")) for p in self.fake.posts])
            self.assertFalse(any(p["request_id"] == pending["request_id"] for p in self.fake.posts))

    def test_switching_hubs_preserves_queue_and_does_not_resend_older_words(self):
        original = self.fake
        first = self.add("only for the original endpoint")
        self.sync()
        edited = self.edit(first, "pending edit for the original endpoint")
        self.records.entrust({"id": "pre-upgrade", "at": 9, "action": "keep", "state": "held",
                              "created": 9, "source": "owner", "text": "old private words"})

        self.fake = FakeWorkBench()
        self.restart("http://127.0.0.1:8801/api/ontology")
        different = self.add("new endpoint item")
        self.sync()
        self.assertEqual([p["text"] for p in self.fake.posts], [different["text"]])
        self.assertEqual([p["event_id"] for p in self.hand.hub.outbox], [edited["entrust_event"]["event_id"]])

        self.fake = original
        self.restart()
        self.sync()
        self.assertEqual(self.fake.posts[-1], edited["entrust_event"])
        self.assertEqual(self.hand.hub.outbox, [])

    def test_old_queue_without_endpoint_stays_local(self):
        prior = {"op": "entrust", "request_id": "tako:unknown", "text": "unbound old words", "at": 9}
        (self.root / "hub-outbox.json").write_text(json.dumps([prior]))
        self.restart("http://127.0.0.1:8801/api/ontology")
        self.sync()
        self.assertEqual(self.fake.posts, [])
        self.assertEqual(self.hand.hub.outbox, [prior])

    def test_pacing_changes_preserve_the_exact_edit_and_drafts_stay_legacy(self):
        first = self.add(due=1000)
        packet = first["entrust_event"]
        self.hand.respond(first["id"], "looked")
        self.restart()
        self.assertEqual(self.hand.items[first["id"]]["entrust_event"], packet)
        legacy = self.hand.append({"id": "draft", "source": "owner"}, "keep", state="held",
                                  text="draft", quote="draft words", draft=True)
        self.assertNotIn("entrust_event", legacy)
        self.sync()
        self.assertEqual(self.fake.posts[0], packet)
        self.assertNotIn("entrust_version", self.fake.posts[-1])


if __name__ == "__main__":
    unittest.main()
