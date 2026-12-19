"""The owner's hub (`hub.py`): one record per entrusted thing, what to bring up comes from there, answers go back.

Run: python3 tests/test_hub.py. A made-up hub on a loopback port speaks the ontology engine's reminders format; the
home and the records are made up too.
"""
import atexit
import datetime
import json
import os
import pathlib
import secrets
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
if "TAKO_HOME" not in os.environ:
    _home = tempfile.mkdtemp(prefix="tako-test-")
    atexit.register(shutil.rmtree, _home, True)
    pathlib.Path(_home, "config.json").write_text(json.dumps({"name": "Alex"}))
    os.environ["TAKO_HOME"] = _home
sys.path.insert(0, str(ROOT / "Sources/brain"))


class FakeHub:
    """Keeps what it is handed, the way the engine does: a request repeated is the same record."""
    def __init__(self):
        self.posts, self.entrusted, self.closed, self.listed, self.down = [], {}, set(), [], False
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body):
                data = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if hub.down:
                    return self.reply(503, {})
                own = [{"id": i, "title": b["text"], "origin": "entrusted", "open": True, "occasions": []}
                       for i, b in hub.entrusted.items() if i not in hub.closed]
                self.reply(200, {"schema": 1, "items": [*own, *(i for i in hub.listed if i["id"] not in hub.closed)]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if hub.down:
                    return self.reply(503, {})
                hub.posts.append(body)
                if body["op"] == "entrust":
                    identity = "e-" + body["request_id"]
                    created = identity not in hub.entrusted
                    hub.entrusted.setdefault(identity, body)
                    return self.reply(201 if created else 200, {"item": {"id": identity, "open": identity not in hub.closed}, "created": created})
                if body["response"] in ("done", "dropped"):
                    hub.closed.add(body["id"])
                self.reply(201, {"id": body["id"], "response": body["response"], "open": body["id"] not in hub.closed})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/ontology"

    def responses(self):
        return [(b["id"], b["response"]) for b in self.posts if b["op"] == "respond"]


class OutboxIsolation(unittest.TestCase):
    """An older client sends every dictionary in hub-outbox.json, ignoring _endpoint."""
    legacy = "http://127.0.0.1:8800/api/ontology"
    center = "http://127.0.0.1:8800/api/memory"

    def setUp(self):
        import records
        from entrusted import Entrusted
        from hub import Hub
        from memory_engine import MemoryEngine
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(records, "folder", return_value=self.root / "records"))
        self.Entrusted, self.Hub = Entrusted, Hub
        self.engine = MemoryEngine(self.center, secrets.token_hex(20), instance=secrets.token_hex(32))

    def start(self, engine):
        hand = self.Entrusted()
        hand.hub = self.Hub(self.legacy, self.root, items=hand.items.values(), engine=engine)
        return hand

    @staticmethod
    def keep(hand, key):
        return hand.append({"id": key, "source": "owner", "created": 1}, "keep", state="held",
                           text="样稿的事", quote="见到林青提醒我样稿的事")

    def test_center_edits_and_hub_only_answers_never_enter_the_old_clients_queue(self):
        from memory_engine import MemoryEngine
        old_path = self.root / "hub-outbox.json"
        for engine in (self.engine, MemoryEngine(self.center, secrets.token_hex(20))):
            with self.subTest(bound=bool(engine.instance)):
                hand = self.start(engine)
                item = self.keep(hand, "bound" if engine.instance else "unbound")
                hand.append(item, "change", text="Edited", quote="Edit now")
                hand.outside["h:remote"] = {"id": "h:remote", "hub": "remote", "from": "hub", "state": "held"}
                self.assertTrue(hand.respond("h:remote", "done"))
                self.assertFalse(old_path.exists())
                queued = hand.hub.outbox
                self.assertEqual([p["op"] for p in queued[-3:]], ["entrust", "entrust", "respond"])
                self.assertEqual([p["revision"] for p in queued[-3:-1]], [1, 2])
                self.assertEqual(self.start(engine).hub.outbox, queued)
                legacy = self.start(None)
                with patch.object(legacy.hub, "_open", return_value={"items": []}) as wire:
                    legacy.hub.exchange(legacy.own_pending())
                    wire.assert_called_once_with()
                self.assertFalse(old_path.exists())

    def test_answer_while_switched_stays_with_original_queue_in_both_directions(self):
        old = self.start(None)
        self.keep(old, "legacy")
        old_path = self.root / "hub-outbox.json"
        initial = old_path.read_bytes()
        center = self.start(self.engine)
        self.keep(center, "central")
        self.assertEqual(old_path.read_bytes(), initial)
        self.assertTrue(center.respond("legacy", "later"))
        legacy = self.start(None)
        self.assertEqual([p.get("response") for p in legacy.hub.outbox], [None, "later"])
        before = old_path.read_bytes()
        self.assertTrue(legacy.respond("central", "later"))
        self.assertTrue(legacy.respond("central", "done"))
        self.assertEqual(old_path.read_bytes(), before)
        pending = self.start(self.engine).hub.outbox
        self.assertEqual([p.get("response") for p in pending], [None, "later", "done"])
        self.assertTrue(all(p["_endpoint"] == center.hub.destination for p in pending))

    def test_unreadable_dormant_queue_is_not_replaced_or_rerouted(self):
        center = self.start(self.engine)
        self.keep(center, "central")
        saved = center.hub.path.read_bytes()
        center.hub.path.write_bytes(saved[:-1])
        legacy = self.start(None)
        self.assertTrue(legacy.respond("central", "done"))
        self.assertFalse(legacy.hub.path.exists())
        self.assertEqual(center.hub.path.read_bytes(), saved[:-1])
        center.hub.path.write_bytes(saved)
        # The close was recorded with the local item and recovers at its original destination.
        restored = self.start(self.engine).hub.outbox
        self.assertEqual([p.get("response") for p in restored], [None, "done"])


class HubScenes(unittest.TestCase):
    def setUp(self):
        import records
        import settings
        from entrusted import Entrusted
        from hub import Hub
        from turns import Job
        self.settings = settings
        self.directory = tempfile.TemporaryDirectory(prefix="tako-hub-")
        self.addCleanup(self.directory.cleanup)
        old = settings.OUTPUT_ROOT
        settings.OUTPUT_ROOT = pathlib.Path(self.directory.name)
        self.addCleanup(setattr, settings, "OUTPUT_ROOT", old)
        self.fake = FakeHub()
        if hasattr(self.fake.server, "server_close"):  # The in-memory replay has no listening socket.
            self.addCleanup(self.fake.server.server_close)
        self.addCleanup(self.fake.server.shutdown)
        self.Hub, self.Entrusted = Hub, Entrusted
        self.hand = Entrusted()
        for key in ("deliveries", "hub_deliveries", "reminder_pacing", "quiet_day", "fewer_deliveries"):
            self.hand.ladder.state.pop(key, None)
        self.hand.daily = {}
        self.hand.hub = Hub(self.fake.url, self.directory.name)
        self.job = Job({"username": "desktop", "name": "你", "kind": "desktop"}, [], None)
        self.job.owner_words = "见到林青提醒我样稿的事"
        self.job.record_id = 1
        self.job.asked_at = 0
        # The two-hour revisit must stay on the same local day even when the
        # suite runs near midnight. Tomorrow is exercised separately.
        self.now = datetime.datetime.fromtimestamp(time.time(), settings.ZONE).replace(hour=12, minute=0, second=0, microsecond=0).timestamp()

    def sync(self, now=None):
        held = [i for i in self.hand.own_pending() if i.get("source") == "owner"]
        outlet = self.hand.hub.exchange(held)
        if outlet is not None:
            self.hand.from_hub(outlet, self.now if now is None else now)
        return outlet

    def tick(self, now=None, **context):
        return self.hand.tick({"matched": [], "fullscreen": False, **context}, self.now if now is None else now)

    def listed(self, identity, title, *occasions, **extra):
        self.fake.listed.append({"id": identity, "title": title, "origin": "ledger", "open": True, "reason": "", "speak": True,
                                 "occasions": list(occasions), **extra})

    def test_what_the_owner_entrusts_is_one_record_there_and_one_in_the_hand(self):
        item = self.hand.change({"action": "keep", "quote": "见到林青提醒我样稿的事", "text": "样稿的事", "place": {"chat": "林青"}}, self.job)
        self.sync(); self.sync()
        handed = [b for b in self.fake.posts if b["op"] == "entrust"]
        self.assertEqual([(b["request_id"], b["text"], b["people"]) for b in handed], [("tako:" + item["id"], "样稿的事", ["林青"])])
        self.assertEqual([i["id"] for i in self.hand.pending()], [item["id"]])  # the hub's copy is this same thing
        self.hand.respond(item["id"], "done")
        self.sync()
        self.assertEqual(self.fake.responses(), [("e-tako:" + item["id"], "done")])

    def test_what_cannot_be_delivered_waits_and_goes_once(self):
        self.fake.down = True
        item = self.hand.change({"action": "keep", "quote": "见到林青提醒我样稿的事", "text": "样稿的事"}, self.job)
        self.assertIsNone(self.sync())
        self.hand.respond(item["id"], "done")
        self.assertIsNone(self.sync())
        self.assertEqual(self.fake.posts, [])
        later = self.Hub(self.fake.url, self.directory.name)  # Tako restarted meanwhile: what waited is still there
        self.assertEqual([b["op"] for b in later.outbox], ["entrust", "respond"])
        self.fake.down = False
        self.assertIsNotNone(later.exchange())
        self.assertIsNotNone(later.exchange())
        self.assertEqual([b["op"] for b in self.fake.posts], ["entrust", "respond"])
        self.assertEqual(self.fake.responses(), [("e-tako:" + item["id"], "done")])

    def test_a_person_from_the_hub_comes_up_in_their_chat_once_a_day_with_the_reason(self):
        person = {"type": "person", "why": "concerns", "people": [{"id": "p1", "name": "林青", "aliases": ["青姐"]}]}
        self.listed("a1", "核对报价", person)
        self.listed("a2", "发样稿", person)
        self.sync()
        state = self.hand.native_state()
        self.assertEqual({i["place"]["names"] for i in state["items"]}, {"林青\n青姐"})
        self.assertIsNone(self.tick()["offer"])  # nothing by itself: the occasion is seeing them
        offer = self.tick(matched=["h:a1", "h:a2"])["offer"]
        self.assertEqual((offer["id"], offer["reason"], offer["text"]), ("h:a1", "place", "打开了林青的聊天，有 2 件：核对报价"))
        self.assertTrue(self.hand.respond("h:a1", "later"))
        self.assertEqual(self.hand.later_line("h:a1"), "好，今天不再提。")
        self.sync()
        self.assertEqual(self.fake.responses(), [("a1", "later")])
        self.assertEqual(self.fake.posts[-1]["occasion"], {"type": "person", "reason": "place"})
        self.hand.visited.clear()
        self.assertIsNone(self.tick(now=self.now + 7200, matched=["h:a1", "h:a2"])["offer"])  # both were said today
        tomorrow = self.now + 86400
        self.sync(tomorrow)
        self.assertEqual(self.tick(now=tomorrow, matched=["h:a1", "h:a2"])["offer"]["id"], "h:a1")

    def test_a_clock_time_rings_and_done_goes_back(self):
        at = datetime.datetime.fromtimestamp(self.now + 60, self.settings.ZONE).isoformat(timespec="seconds")
        self.listed("t1", "给客户回电话", {"type": "time", "at": at, "kind": "appointment", "due": False})
        self.sync()
        self.assertIsNone(self.tick()["offer"])
        offer = self.tick(now=self.now + 61)["offer"]
        self.assertEqual((offer["reason"], offer["text"]), ("due", "到点了：给客户回电话"))
        self.assertTrue(self.hand.respond("h:t1", "done"))
        self.sync(self.now + 62)
        self.assertEqual(self.fake.responses(), [("t1", "done")])
        self.assertEqual(self.hand.pending(), [])  # ended there, gone from the hand

    def test_only_the_longest_stalled_is_asked_about_with_three_answers(self):
        self.listed("s1", "换宽带", {"type": "state", "state": "stalled", "days": 20})
        self.listed("s2", "核对费用", {"type": "state", "state": "stalled", "days": 50})
        self.listed("d1", "交报告", {"type": "time", "at": "2000-01-01", "kind": "target", "due": True}, reason="已过期")
        self.sync()
        asked = self.tick(now=self.now + 10, returned=True)["offer"]   # a day long past is the hub's to show, not pushed here
        self.assertEqual((asked["id"], asked["text"], asked["choice"]), ("h:s2", "停了 50 天：核对费用", "stalled"))
        self.assertTrue(self.hand.respond("h:s2", "today"))
        self.assertEqual(self.hand.later_line("h:s2", "today"), "好，今天做。")
        self.sync(self.now + 11)
        self.assertEqual(self.fake.responses(), [("s2", "later")])
        self.assertIsNone(self.tick(now=self.now + 3600, returned=True)["offer"])

    def test_the_hubs_to_dos_are_never_listed_or_counted(self):
        person = {"type": "person", "why": "concerns", "people": [{"id": "p1", "name": "林青", "aliases": []}]}
        for n in range(4):
            self.listed(f"p{n}", f"事情{n}", person)
        self.fake.listed.append({"id": "mine", "title": "手机上交代的事", "origin": "entrusted", "open": True, "occasions": []})
        self.sync()
        state = self.tick()
        self.assertEqual((state["count"], state["holding"]), (1, True))   # only what the owner entrusted themselves
        native = self.hand.native_state()["items"]
        self.assertEqual(sorted(i["id"] for i in native if not i.get("quiet")), ["h:mine"])
        self.assertEqual(len(native), 5)   # the rest still reach the app, to be matched with the open chat

    def test_what_the_hub_does_not_mark_is_never_said(self):
        person = {"type": "person", "why": "concerns", "people": [{"id": "p1", "name": "林青", "aliases": []}]}
        self.listed("q1", "核对报价", person, speak=False)
        self.fake.listed[-1].pop("speak")
        self.sync()
        self.assertEqual(self.hand.pending(), [])
        self.assertIsNone(self.tick(matched=["h:q1"])["offer"])

    def test_ended_somewhere_else_tako_puts_it_down(self):
        item = self.hand.change({"action": "keep", "quote": "见到林青提醒我样稿的事", "text": "样稿的事"}, self.job)
        self.sync()
        self.fake.closed.add("e-tako:" + item["id"])
        self.hand.hub.twins.clear()  # as after a restart: it asks again and learns it is closed
        self.sync()
        self.assertEqual(self.hand.items[item["id"]]["state"], "done")
        self.assertEqual(self.hand.items[item["id"]]["reason"], "elsewhere")

    def test_a_small_group_about_it_only_points_at_the_count(self):
        person = {"type": "person", "why": "concerns", "people": [{"id": "p1", "name": "林青", "aliases": []}]}
        self.listed("g1", "核对报价", person, project={"id": "x", "name": "纸鸢展", "aliases": ["风筝展"]})
        self.sync()
        item = next(i for i in self.hand.native_state()["items"] if i["id"] == "h:g1")
        self.assertEqual(item["place"], {"chat": "林青", "names": "林青", "project": "纸鸢展\n风筝展"})
        state = self.tick(near=["h:g1"])
        self.assertTrue(state["nudge"])
        self.assertIsNone(state["offer"])           # no bubble in a group
        self.assertNotIn("nudge", self.tick(near=["h:g1"]))   # once while that chat stays open
        self.tick()
        self.assertTrue(self.tick(near=["h:g1"])["nudge"])   # back there later: once more

    def test_what_only_the_owner_can_do_is_said_with_why_and_one_action(self):
        self.fake.listed.append({"id": "k1", "title": "会议记录停了一天", "origin": "handoff", "open": True, "speak": True,
                                 "reason": "要你重新登录才能继续读", "link": "/?action=k1", "occasions": [],
                                 "action": {"label": "去登录", "command": "meeting login"}})
        self.sync()
        item = self.hand.get("h:k1")
        self.assertEqual((item["kind"], item["link"]), ("ask", self.fake.url.split("/api/")[0] + "/?action=k1"))
        self.assertEqual(item["act"], {"label": "去登录", "command": "meeting login"})
        self.assertTrue(next(i for i in self.hand.native_state()["items"] if i["id"] == "h:k1")["quiet"])  # a bubble, not a row
        offer = self.tick(now=self.now + 10, returned=True)["offer"]
        self.assertEqual((offer["id"], offer["choice"], offer["action"]), ("h:k1", "ask", "去登录"))
        self.assertEqual(offer["text"], "要你重新登录才能继续读\n会议记录停了一天")   # why first, then the thing: whole
        self.assertTrue(self.hand.respond("h:k1", "looked"))   # 打开 or its action keeps it: it ends there, not here
        self.assertEqual(self.hand.get("h:k1")["state"], "held")
        self.sync(self.now + 20)
        self.assertEqual(self.fake.responses(), [])            # nothing answered for the owner
        self.fake.closed.add("k1")                             # done there: put down by itself
        self.sync(self.now + 30)
        self.assertIsNone(self.hand.get("h:k1"))

    def handed_over(self, reason="DeepSeek 余额只剩 ¥41.86，要充值吗？"):
        self.fake.listed[:] = [i for i in self.fake.listed if i["id"] != "handoff-k2"]
        self.fake.listed.append({"id": "handoff-k2", "title": "DeepSeek 余额提醒", "origin": "handoff", "open": True, "speak": True,
                                 "reason": reason, "link": "/?action=handoff-k2", "occasions": []})

    def restarted(self):
        """A new Tako on the same home: what was said about a card is read back from where it is kept."""
        self.hand = self.Entrusted()
        self.hand.daily = {}
        self.hand.hub = self.Hub(self.fake.url, self.directory.name)

    def test_a_handed_over_card_can_be_put_off_for_two_hours(self):
        """a card with only 打开 stayed on the body with no way to put it away. 稍后 brings it back in two
        hours, today included, keeps it open there, and a restart in between does not bring it back early."""
        start = time.time()
        self.handed_over()
        self.sync(start)
        offer = self.tick(now=start + 10, returned=True)["offer"]
        self.assertEqual((offer["id"], offer["choice"]), ("h:handoff-k2", "ask"))
        self.assertTrue(self.hand.respond("h:handoff-k2", "later"))
        self.assertEqual(self.hand.later_line("h:handoff-k2"), "好，两小时后再提醒你。")
        self.assertEqual(self.hand.get("h:handoff-k2")["state"], "held")     # not done
        self.sync(start + 20)
        self.assertNotIn(("handoff-k2", "done"), self.fake.responses())
        self.restarted()
        self.sync(start + 30)
        self.assertIsNone(self.tick(now=start + 3600, returned=True)["offer"])
        self.sync(start + 7210)
        self.assertEqual(self.tick(now=start + 7220, returned=True)["offer"]["id"], "h:handoff-k2")

    def test_a_handed_over_card_put_away_waits_until_it_changes(self):
        """收起 puts this card away as it reads now: open in the hub and in the list, never brought up by itself again,
        after a restart or the next day included, until the hub says something new about it."""
        start = time.time()
        self.handed_over()
        self.sync(start)
        self.assertEqual(self.tick(now=start + 10, returned=True)["offer"]["id"], "h:handoff-k2")
        self.assertTrue(self.hand.respond("h:handoff-k2", "put_away"))
        self.assertIsNone(self.hand.offering)
        self.assertEqual(self.hand.get("h:handoff-k2")["state"], "held")     # still there, not done
        self.sync(start + 20)
        self.assertEqual([r for r in self.fake.responses() if r[0] == "handoff-k2"], [])   # nothing answered for the owner
        self.restarted()
        tomorrow = start + 86400
        self.sync(tomorrow)
        self.assertIn("h:handoff-k2", [i["id"] for i in self.hand.pending()])
        self.assertIsNone(self.tick(now=tomorrow + 10, returned=True)["offer"])
        self.handed_over("DeepSeek 余额只剩 ¥8.20，要充值吗？")              # something new about it
        self.sync(tomorrow + 20)
        self.assertEqual(self.tick(now=tomorrow + 30, returned=True)["offer"]["id"], "h:handoff-k2")

    # ---- a message the hub already wrote for someone: offered in their chat, put into its input on a press ----

    def drafted(self, identity="w1", body="林青，上周说的样稿这两天方便发我看一眼吗？不急，周五前就行。", days=4, **draft):
        person = {"type": "person", "why": "waiting", "days": days, "people": [{"id": "p1", "name": "林青", "aliases": ["青姐"]}]}
        written = datetime.datetime.fromtimestamp(self.now - 3600, self.settings.ZONE).isoformat(timespec="seconds")
        self.listed(identity, "等林青发样稿", person, link=f"/?action={identity}", draft={"to": "林青", "body": body, "at": written, **draft})
        self.sync()
        return self.hand.get("h:" + identity)

    def test_a_draft_from_the_hub_is_offered_in_that_persons_chat_with_how_it_begins(self):
        item = self.drafted()
        self.assertEqual((item["kind"], item["place"]["chat"], item["place"]["names"]), ("draft", "林青", "林青\n青姐"))
        self.assertEqual(item["link"], self.fake.url.split("/api/")[0] + "/?action=w1")
        self.assertEqual(item["draft"]["body"], "林青，上周说的样稿这两天方便发我看一眼吗？不急，周五前就行。")
        self.assertAlmostEqual(item["draft"]["at"], self.now - 3600, delta=2)
        self.assertTrue(next(i for i in self.hand.native_state()["items"] if i["id"] == "h:w1")["quiet"])  # a bubble, never a row
        # Only in that chat: not on coming back to the desktop, not before a meeting with them.
        self.assertIsNone(self.tick(now=self.now + 10, returned=True)["offer"])
        self.hand.calendar = [{"id": "m1", "title": "和林青过样稿", "start": self.now + 500, "attendees": ["林青"]}]
        self.assertIsNone(self.tick(now=self.now + 20)["offer"])
        self.hand.calendar = []
        offer = self.tick(now=self.now + 30, matched=["h:w1"])["offer"]
        self.assertEqual((offer["id"], offer["reason"], offer["choice"], offer["action"]), ("h:w1", "place", "draft", "填入"))
        self.assertEqual(offer["text"], "等林青 4 天了\n林青，上周说的样稿这两天方便发我看一眼吗…")   # why now, then the message itself
        self.assertNotIn("等林青发样稿", offer["text"])                                  # not the to-do's title
        self.assertTrue(self.hand.respond("h:w1", "later"))
        self.assertEqual(self.hand.later_line("h:w1"), "好，今天不再提。")
        self.sync()
        self.assertEqual(self.fake.responses(), [("w1", "later")])

    def test_a_draft_without_days_waited_says_it_wrote_a_line(self):
        from hub import held_items, line
        entry = {"id": "w2", "title": "问林青排期", "origin": "ledger", "open": True, "speak": True,
                 "occasions": [{"type": "person", "why": "concerns", "people": [{"id": "p1", "name": "林青", "aliases": []}]}],
                 "draft": {"to": "林青", "body": "周三能定吗？", "at": "2026-01-05T09:00:00+08:00"}}
        item = held_items({"items": [entry]}, self.now)["h:w2"]
        self.assertEqual(line(item, "place"), "给林青拟了一句\n周三能定吗？")
        self.assertEqual(item["link"], "")   # no page given: its words open nothing

    def test_a_draft_put_in_is_kept_and_not_said_again_today(self):
        self.drafted()
        self.assertEqual(self.tick(now=self.now + 30, matched=["h:w1"])["offer"]["choice"], "draft")
        self.hand.withdraw("h:w1")                               # the press: out of the hand before the words land
        self.assertIsNone(self.tick(now=self.now + 31, matched=["h:w1"])["offer"])
        self.assertTrue(self.hand.respond("h:w1", "filled"))
        self.assertEqual(self.hand.get("h:w1")["state"], "held")  # sending a line does not finish the to-do: the hub says when
        self.sync(self.now + 40)
        self.assertEqual(self.fake.responses(), [("w1", "later")])
        self.assertEqual(self.fake.posts[-1]["occasion"], {"type": "person", "reason": "place"})
        self.hand.visited.clear()
        self.assertIsNone(self.tick(now=self.now + 7200, matched=["h:w1"])["offer"])
        tomorrow = self.now + 86400
        self.fake.listed[0]["last_response"] = {"at": datetime.datetime.fromtimestamp(self.now + 40, self.settings.ZONE).isoformat()}
        self.sync(tomorrow)
        self.hand.visited.clear()
        self.assertEqual(self.tick(now=tomorrow, matched=["h:w1"])["offer"]["id"], "h:w1")   # still open there: another day
        item = self.keep_plain()
        self.assertFalse(self.hand.respond(item["id"], "filled"))   # only a draft can be put in

    def keep_plain(self):
        return self.hand.change({"action": "keep", "quote": "见到林青提醒我样稿的事", "text": "样稿的事"}, self.job)

    def test_a_draft_that_did_not_go_in_or_was_only_looked_into_comes_up_again_in_that_chat(self):
        self.drafted()
        self.assertIsNotNone(self.tick(now=self.now + 30, matched=["h:w1"])["offer"])
        self.assertTrue(self.hand.put_back("h:w1"))
        self.assertIsNone(self.tick(now=self.now + 31, matched=["h:w1"])["offer"])   # not twice in the same visit
        self.assertIsNone(self.tick(now=self.now + 32)["offer"])                    # they left that chat
        self.assertEqual(self.tick(now=self.now + 60, matched=["h:w1"])["offer"]["id"], "h:w1")   # back there: once more, today
        self.sync(self.now + 61)
        self.assertEqual(self.fake.responses(), [])   # nothing was answered for the owner

    def test_a_draft_written_before_the_chat_last_moved_is_not_offered(self):
        self.drafted()
        self.assertIsNone(self.tick(now=self.now + 30, matched=["h:w1"], stale=["h:w1"])["offer"])
        self.assertEqual(self.tick(now=self.now + 31, matched=["h:w1"])["offer"]["id"], "h:w1")
        self.assertIsNone(self.tick(now=self.now + 32, matched=["h:w1"], stale=["h:w1"])["offer"])   # a message came while it was out: taken back
        self.sync(self.now + 33)
        self.assertEqual(self.fake.responses(), [])   # the hub judges it again; nothing is answered here

    def test_a_draft_comes_first_and_alone_and_the_rest_are_said_after(self):
        person = {"type": "person", "why": "concerns", "people": [{"id": "p1", "name": "林青", "aliases": ["青姐"]}]}
        self.listed("a1", "核对报价", person)
        self.drafted()
        offer = self.tick(now=self.now + 30, matched=["h:a1", "h:w1"])["offer"]
        self.assertEqual((offer["id"], offer["text"].split("\n")[0]), ("h:w1", "等林青 4 天了"))
        self.assertTrue(self.hand.respond("h:w1", "filled"))
        offer = self.tick(now=self.now + 40, matched=["h:a1", "h:w1"])["offer"]
        self.assertEqual((offer["id"], offer["text"], offer.get("choice")), ("h:a1", "打开了林青的聊天：核对报价", None))

    def test_a_draft_for_someone_else_or_too_long_is_not_a_draft(self):
        from hub import DRAFT_CHARS
        self.assertEqual(self.drafted("x1", to="周岚")["kind"], "")                     # not who this to-do waits for
        self.assertEqual(self.drafted("x2", body="长" * (DRAFT_CHARS + 1))["kind"], "")  # never cut short: carried without it
        self.assertEqual(self.drafted("x3", body="  ")["kind"], "")
        self.assertNotIn("draft", self.hand.get("h:x1"))
        self.assertIsNone(self.drafted("x4", at="not a time")["draft"]["at"])           # no time: still a draft, only never judged out of date
        at = datetime.datetime.fromtimestamp(self.now + 60, self.settings.ZONE).isoformat(timespec="seconds")
        self.fake.listed[-1]["occasions"].append({"type": "time", "at": at, "kind": "appointment", "due": False})
        self.sync()
        self.assertEqual(self.hand.get("h:x4")["kind"], "")                             # with a clock time it rings, as before

    def test_a_draft_offered_and_put_in_is_counted_without_its_words(self):
        import settings
        self.drafted()
        before = len(settings.METRICS.read_text().splitlines()) if settings.METRICS.exists() else 0
        self.tick(now=self.now + 30, matched=["h:w1"])
        self.assertTrue(self.hand.respond("h:w1", "filled"))
        lines = settings.METRICS.read_text().splitlines()[before:]
        rows = [json.loads(row) for row in lines]
        offer, answer = (next(r for r in rows if r["kind"] == kind) for kind in ("offer", "answer"))
        self.assertEqual((offer["source"], offer["reason"], offer["what"]), ("hub", "place", "draft"))
        self.assertEqual((answer["action"], answer["what"], answer["source"]), ("filled", "draft", "hub"))
        self.assertIn("after", answer)
        words = ("offer", "answer", "hub", "place", "draft", "filled")
        self.assertTrue(all(not isinstance(v, str) or v in words for r in rows for v in r.values()))
        for private in ("林青", "样稿", "青姐", "w1"):
            self.assertNotIn(private, "\n".join(lines))

    def test_an_ask_only_ever_opens_a_web_page_or_shows_a_command(self):
        from hub import held_items
        outlet = {"items": [{"id": "x", "title": "t", "origin": "handoff", "open": True, "speak": True, "reason": "r",
                             "link": "file:///etc", "action": {"label": "去", "url": "file:///etc"}, "occasions": []}]}
        item = held_items(outlet, self.now)["h:x"]
        self.assertEqual((item["link"], "act" in item), ("", False))

    def test_only_a_loopback_hub_is_spoken_to(self):
        from hub import endpoint
        self.assertEqual(endpoint("http://127.0.0.1:8766/api/ontology"), "http://127.0.0.1:8766/api/ontology/reminders")
        for url in ("https://example.com/api/ontology", "http://127.0.0.1:1/other", "http://user@127.0.0.1:1/api/ontology", None):
            self.assertIsNone(endpoint(url))
        self.assertFalse(self.Hub(None, self.directory.name).enabled)


if __name__ == "__main__":
    unittest.main()
