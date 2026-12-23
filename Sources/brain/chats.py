"""Which conversation it is on and what arrives there: sticking to a window, following the chat open in WeChat or DingTalk, reading it when the owner speaks, and learning from what they send."""
from __future__ import annotations

import asyncio
import contextlib
import difflib
import hashlib
import json
import os
import re
import threading
import time
import uuid
import records
from pathlib import Path

import greetings as greet
import wechat_reader as reader
from guards import COUNT_SUFFIX, digits, group_by_members, learned_notes, normalized, one_letter_off, same_chat
from prompts import LEARN_PROMPT
from settings import (CONTEXT_MESSAGES, DINGTALK, FULL_READ_SECONDS, HAS_WECHAT, MAX_MESSAGE_CHARS, OWNER, POLL_SECONDS, SENT_SETTLE_SECONDS, VOICE, WECHAT,
                      clock, local_today, note_metric, voice_notes)


GOING_SECONDS = 15   # a tap on a line and the goo landing on that window
SETTLE_SECONDS = 3   # the longest a word in a chat app waits to know which chat it was said in
LOOKING_SECONDS = 3  # a chat app said its chat may be changing and never said what it read: by then it is a chat it could not tell
FIRST_READ = threading.RLock()  # the name list, chat list and groups are read the first time once, by whoever comes first
SHOW_LOOKING_SECONDS = 0.5  # unconfirmed this long, the panel says 正在看… instead of the chat before; a quicker answer goes straight from one name to the next
CLIPPED_TITLE = re.compile(r"(?:[⋯…]+|\.{2,})\s*(?:[(（]\s*\d{1,5}\s*[)）])?\s*$")


def render(rows):
    def where(message):
        if "file" not in message:
            return ""
        return f"（本机路径：{message['file']}）" if message["file"] else "（这个文件微信还没下到本机）"

    def when(message):  # WeChat's database has the moment; DingTalk only the time line the window shows above it, if any
        return message["time"] if isinstance(message["time"], str) else clock(message["time"])

    return "\n".join(f"[{when(m)}] {m['who']}: {m['text'][:MAX_MESSAGE_CHARS]}{where(m)}" for m in rows)


CHAT_APPS = {"wechat": "微信", "dingtalk": "钉钉"}  # a chat's kind -> what the owner calls the app


def named_chat_app(app):
    name = app.casefold()
    if name in ("微信", "wechat", WECHAT.casefold()):
        return "wechat"
    if name in ("钉钉", "dingtalk", DINGTALK.casefold()):
        return "dingtalk"
    return None


def chat_app(bundle):
    """Reading the visible title does not require a message reader."""
    return "wechat" if bundle == WECHAT else "dingtalk" if bundle == DINGTALK else None


def dingtalk_chat(name):
    """A DingTalk chat is known by the name its window shows; no list of contacts is read."""
    return f"dingtalk:{normalized(name)}", {"username": f"dingtalk:{normalized(name)}", "name": name.strip(), "kind": "dingtalk"}


class Chats:
    async def desktop(self):
        self.window, self.watching = None, False
        if (self.chat or {}).get("username") != "desktop":
            if "desktop" not in self.saved:
                back = await asyncio.to_thread(records.conversation, "desktop")
                if back:
                    self.saved["desktop"] = back
            await self.attach({"username": "desktop", "name": "你", "kind": "desktop"})

    async def accept_asked(self, identity):
        """好 tapped under an answer: the promise it asked about is kept, as it was put. No model."""
        if not self.entrusted.accept(identity):
            return {"ok": False}
        self.keep_now()
        teach = self.entrusted.ladder.first_kept(self.entrusted.items[identity])
        await self.native("entrustedSync", **self.entrusted.native_state(), **({"teach": teach} if teach else {}), timeout=30)
        return {"ok": True, "state": self.entrusted.items[identity]["state"]}

    def chat_names(self):
        """Chats the owner has, as Tako already holds them in memory: WeChat's own chat list (when it has been read), the chats they
        talked to Tako in, and the people promises are held for. Nothing is read for this."""
        names = {str(c.get("name") or "") for c in [self.chat or {}, *(s.get("chat") or {} for s in self.saved.values())] if c.get("kind", "wechat") in ("wechat", "dingtalk")}
        names |= {str((i.get("place") or {}).get("chat") or "") for i in self.entrusted.own_pending()}
        if isinstance(self.sessions, dict) and isinstance(self.index, dict):
            names |= {p["name"] for people in self.index.values() for p in people if p["username"] in self.sessions}
        return {n for n in names if len(n.strip()) >= 2}

    async def ladder_step(self, step, body):
        """The ladder's doors (`ladder.py`): the one next step, an invitation the panel showed, what the app read from Reminders and Calendar."""
        ladder = self.entrusted.ladder
        if step == "next":
            # What only the app knows (the two switches, whether a chat app is on this Mac, what the owner has done once) is kept for the panel's next look.
            self.facts = {k: body[k] for k in ("trusted", "capture", "chat_apps", "learned") if k in body}
            return self.next_step(take=bool(body.get("take")), now=body.get("now"))
        if step == "seen":
            ladder.seen(str(body.get("id") or ""), now=body.get("now"))
            return {"ok": True}
        if step == "memory":
            if body.get("access") in ("connected", "declined"):
                ladder.state["memory_access"] = body["access"]
                ladder._save()
                if body["access"] == "connected":
                    self._later(self.native("refreshSystemSources", timeout=3))
            return {"ok": True}
        if step == "sources":
            if body.get("access"):
                ladder.set_sources(str(body["access"]))
            if isinstance(body.get("reminders"), list) or isinstance(body.get("events"), list):
                self.memory.system(body.get("reminders") or [], body.get("events") or [])
                before = [i["id"] for i in self.entrusted.pending()]
                self.entrusted.sources(body.get("reminders") or [], body.get("events") or [], self.chat_names())
                if [i["id"] for i in self.entrusted.pending()] != before:
                    self._later(self.native("entrustedSync", **self.entrusted.native_state(), timeout=30))
            return {"ok": True, "sources": ladder.sources, **self.entrusted.native_state()}
        return {"ok": False}

    def next_step(self, *, take=False, now=None):
        """The one thing that may come before the owner now (`Ladder.next`), from what the brain has and what the app said last."""
        facts = getattr(self, "facts", {})
        now = time.time() if now is None else float(now)
        # Used before this run began (a promise or a record): never a newcomer. Looked at once a run, nothing read for it again.
        if not hasattr(self, "used_before"):
            self.used_before = bool(self.entrusted.items) or any(records.folder().glob("*.md"))
        used = self.used_before
        asking = any(i.get("state") == "asked" and now - i.get("at", 0) < 12 * 3600 for i in self.entrusted.items.values())
        learned = set(facts.get("learned") or [])
        home = self.memory.root / "agents" if os.environ.get("TAKO_HOME") else Path.home()
        if self.memory.external or not (self.entrusted.ladder.sources == "connected" or any((home / p).is_dir() for p in (".codex/sessions", ".claude/projects"))):
            learned.add("memory")
        return self.entrusted.ladder.next(ready=self.setup.state().get("step") == "ready", trusted=bool(facts.get("trusted")),
                                          capture=bool(facts.get("capture")), chat_apps=bool(facts.get("chat_apps")),
                                          learned=learned, used=used, asking=asking, now=now, take=take)

    def panel_step(self):
        """Only an invitation the desktop panel draws itself (to-dos and calendar), and only once the app has said what it knows."""
        if (self.chat or {}).get("kind") != "desktop" or not getattr(self, "facts", None):
            return ""
        step = self.next_step()
        return step["id"] if step.get("id") in ("sources", "memory") else ""

    async def look_entrusted(self, identity, act=False):
        """Find where to open a to-do. Looking keeps it pending and does not call a model.

        Something the hub handed over opens its own page there; ``act`` is its one action instead: a page to open, or a
        command the app shows in Terminal and runs only after the owner presses Return. It ends when the hub says so."""
        item = self.entrusted.get(identity)
        if item and item.get("state") == "held" and item.get("kind") == "draft":
            if act:
                return await self.fill_draft(item)
            # Its words open the hub's page for it, to see why. Nothing is answered by that: back in that chat it comes up again.
            self.entrusted.put_back(identity, "looked")
            return {"ok": True, "url": item.get("link") or ""}
        if not item or not self.entrusted.respond(identity, "looked"):
            return {"ok": False}
        if item.get("kind") == "ask":
            action = item.get("act") or {}
            if act and action.get("url"):
                return {"ok": True, "url": action["url"]}
            if act and action.get("command"):
                return {"ok": True, "run": action["command"]}
            return {"ok": True, "url": item.get("link") or ""}
        key = item.get("k", "desktop")
        if not self._chat_of(key):
            back = await asyncio.to_thread(records.conversation, key)
            if back:
                self.saved[key] = back
        window, chat = "", ""
        place = item.get("place") or {}
        name, app = place.get("chat"), place.get("app", "")
        target = named_chat_app(app)
        if name and (target == "dingtalk" or not app and key.startswith("dingtalk:")):
            window = DINGTALK
        elif name and (target == "wechat" or not app and HAS_WECHAT):
            window, chat = WECHAT, name
        elif key.startswith("window:"):
            window = key.rsplit(":", 1)[1]
            if window.startswith("file-"):
                window = key
            await self.going_to(key, window)
        elif key.startswith("dingtalk:"):
            window = DINGTALK  # Its chat is opened by the owner; the panel follows it there.
        elif key != "desktop" and HAS_WECHAT:
            window, chat = WECHAT, item.get("n", "")
        return {"ok": True, "key": key, "window": window, "chat": chat}

    async def fill_draft(self, item):
        """填入 on a message the hub wrote for someone: into that person's chat and no other, only while it is the chat open, through
        the same fill as any draft, so whether it was sent and how it was changed are learned the same way. No model, and nothing is
        sent. Filled, the thing is the owner's: held, and not said again today. Not filled, it says why in a few words and may come up again."""
        identity, draft, place = item["id"], item["draft"], item.get("place") or {}
        names = list(dict.fromkeys(n for n in (draft["to"], *str(place.get("names") or "").split("\n")) if n))
        self.entrusted.withdraw(identity)  # from the press on it is in the owner's hands: the bubble does not wait for the words to land
        showing = None
        window = await self.native("resolve", window=WECHAT)
        if window.get("ok"):
            seen = await self.native("titles", timeout=10, window=str(window.get("id") or ""))
            titles = [str(t) for t in [*(seen.get("lines") or []), *(seen.get("others") or [])]][:12]
            chat = await asyncio.to_thread(self.open_chat, titles) if titles else None
            if chat and any(same_chat(name, chat["name"], allow_typo=False) for name in names):
                showing = chat
        if not showing:
            self.entrusted.put_back(identity)
            return {"ok": True, "filled": False, "say": f"微信现在开着的不是{draft['to']}的聊天，没有填。"}
        if await self._moved_since(names, draft["at"]):
            self.entrusted.put_back(identity)
            return {"ok": True, "filled": False, "say": "这段聊天刚有新消息，这句可能过时了，没有填。"}
        result = await self.fill(draft["body"], chat=showing["name"])
        if not result.get("ok"):
            self.entrusted.put_back(identity)
            return {"ok": True, "filled": False, "say": "没填进去，下次打开这段聊天再给你。"}
        # Watched like a draft written in conversation, wherever Tako was when it went in: sent as it was, changed, or not at all.
        if not showing.get("unreadable") and self.drafts.get(showing["username"], {}).get("text") != draft["body"]:
            self._remember_draft(draft["body"], {"username": showing["username"], "name": showing["name"]}, filled=True)
        self.entrusted.respond(identity, "filled")
        self.hub_soon()
        return {"ok": True, "filled": True}

    async def _moved_since(self, names, at):
        """Whether that person's WeChat chat has a message newer than `at`: one time out of WeChat's own chat list, no words and not
        whose. Only with the reader and while Tako is reading at all; False whenever it can't tell."""
        if at is None or not (HAS_WECHAT and reader.WXEXPORT and self.watching):
            return False

        def newest():
            _, chats = self._candidates(names)
            if not chats:
                return 0
            username, session = self._pick(chats)["username"], self._db_signature(reader.SESSION)
            known = self.draft_marks.get(username)
            if not known or known[0] != session:  # read again only when the chat list itself changed
                mark = reader.session_mark(username)
                known = self.draft_marks[username] = (session, (mark or [0])[0] or 0)
            return known[1] / 1000 if known[1] > 1e11 else known[1]
        with contextlib.suppress(Exception):
            return await asyncio.to_thread(newest) > at
        return False

    async def stale_drafts(self, matched):
        """Of the things whose place is here, the drafts written before that chat last moved: likely out of date, so not brought up."""
        today, out, stale = local_today(), (self.entrusted.offering or {}).get("id"), []
        for identity in matched:
            item = self.entrusted.get(identity) or {}
            # Only one that could come up now or is out now: one said today already is not looked at again.
            if item.get("kind") == "draft" and item.get("state") == "held" and (item.get("said_day") != today or identity == out):
                place = item.get("place") or {}
                if await self._moved_since([item["draft"]["to"], *str(place.get("names") or "").split("\n")], item["draft"]["at"]):
                    stale.append(identity)
        return stale

    async def open_recorded_conversation(self, key):
        """Open a recorded conversation in the panel even after the owner went elsewhere."""
        chat = self._chat_of(key)
        if not chat and (self.chat or {}).get("username") == key:
            chat = self.chat
        if not chat:
            back = await asyncio.to_thread(records.conversation, key)
            if not back:
                return {"ok": False}
            self.saved[key] = back
            chat = back["chat"]
        self.window, self.watching = None, False
        await self.attach(chat, greet_here=False)
        return {"ok": True}

    # ---- WeChat ----
    def _db_signature(self, shard):
        root, _ = reader.account()
        path = root / "db_storage" / shard
        wal = Path(str(path) + "-wal")
        parts = [os.stat(path)]
        if wal.is_file():
            parts.append(os.stat(wal))
        return tuple((p.st_size, p.st_mtime_ns) for p in parts)

    def _chat_changed(self, username):
        """Reading the message shard means decrypting all of it, so first ask the small session list whether this chat moved."""
        changed = False
        session = self._db_signature(reader.SESSION)
        if session != self.signature:
            self.signature = session
            mark = reader.session_mark(username)
            if mark != self.mark:
                self.mark, changed = mark, True
        shard = self._db_signature(reader.SHARD)
        if shard != self.shard_signature and time.time() - self.read_at >= FULL_READ_SECONDS:
            changed = True
        if changed:
            self.shard_signature, self.read_at = shard, time.time()
        return changed

    def _read(self, chat, after_id, limit):
        con, stats = reader.open_shard()
        try:
            if stats.get("bad_mac"):
                raise RuntimeError("wal_mac_mismatch")
            return reader.read_messages(con, chat["username"], after_id, limit)
        finally:
            con.close()

    # ---- which conversation is open ----
    #
    # One answer, for WeChat and DingTalk alike.
    # The app says a chat may be changing (`looking`: a click on that window, or the app coming forward), then what it read (`follow_header`,
    # `follow_dingtalk`); `_confirm` alone changes the conversation. Until it is confirmed nothing goes under the chat before: the panel shows
    # neither its name nor its words if it takes long, a word said asks again (`settle_chat`), and a fill reads the header again itself (`is_showing`).
    # Matching a title to a chat is in memory: the name list, and WeChat's own chat list and its groups nobody named, kept and read again in the
    # background, because each read takes seconds.

    def _newest(self, seq):
        """Reads arrive on connections of their own and can cross: only one sent after the last one taken counts. `seq` is [the app's run, its count]."""
        if not isinstance(seq, (list, tuple)) or len(seq) != 2:
            return True
        run, count = str(seq[0]), int(seq[1])
        last_run, last = self.header_seq
        if run == last_run and count <= last:
            return False
        self.header_seq = (run, count)
        return True

    def _index_names(self):
        path = reader.WXEXPORT / "work/namemap.json"
        stamp = os.stat(path).st_mtime_ns
        # The name list is refreshed as people are added and renamed: a chat with someone new has to be found without a restart.
        if self.index is None or stamp != self.index_stamp:
            with FIRST_READ:
                return self._index_again(path, stamp)
        return self.index

    def _index_again(self, path, stamp):
        if self.index is None or stamp != self.index_stamp:
            names, index = json.loads(path.read_text())["names"], {}
            for username, name in names.items():
                if isinstance(name, str) and (key := normalized(name)):
                    index.setdefault(key, []).append({"username": username, "name": name})
            self.index, self.index_stamp = index, stamp  # whole, never half-built for a read meanwhile
        return self.index

    def _kept(self, what, read, stamp_of):
        """WeChat's chat list or its groups nobody named, as last read. The first time it is read here and now; after that a change is read in the background
        and this answers at once with what it has. None when it can't be read."""
        def status(outcome):
            previous = self.index_health.get(what)
            self.index_health[what] = (outcome, time.monotonic())
            if not previous or previous[0] != outcome:
                note_metric(kind="wechat_index", stage=what, outcome=outcome)

        def load():
            try:
                found = read()
            except Exception as exc:
                status("denied" if isinstance(exc, PermissionError) else "unavailable")
                raise
            status("ready")
            return found

        value, stamp = getattr(self, what), getattr(self, f"{what}_stamp")
        try:
            now = stamp_of()
        except Exception as exc:
            status("denied" if isinstance(exc, PermissionError) else "unavailable")
            return value
        outcome, checked = self.index_health.get(what, ("ready", 0))
        # The owner can restore access without changing a file. Retry only
        # on a later lookup, with no timer or permission request.
        retry = outcome != "ready" and time.monotonic() - checked > 15
        if value is None or stamp is None:
            with FIRST_READ:  # Being read already (`_warm`): wait for it rather than read it twice.
                if getattr(self, what) is None or getattr(self, f"{what}_stamp") is None:
                    try:
                        setattr(self, what, load())
                    except Exception:
                        setattr(self, what, type(value or {})())  # Not again on every title: once more when it changes.
                    setattr(self, f"{what}_stamp", now)
        elif (now != stamp or retry) and what not in self.refreshing:
            self.refreshing.add(what)

            def again():
                try:
                    setattr(self, what, load())
                    setattr(self, f"{what}_stamp", now)
                except Exception:
                    pass
                finally:
                    self.refreshing.discard(what)
                # A title known only by itself may be a chat the list holds only now: look once more.
                titles, seq = self.header_titles, self.header_seq
                window_id = str((self.window or {}).get("id") or "")

                def recheck():
                    if (self.header_titles is titles and titles is not self.refollowed and self.header_seq == seq
                            and (self.window or {}).get("bundle") == WECHAT and not self.looking_since
                            and ((self.chat or {}).get("unreadable") or (self.chat or {}).get("unknown"))):
                        self.refollowed = titles
                        self._later(self.follow_header(titles, window_id=window_id))

                if titles and self.loop and self.index_health.get(what, ("",))[0] == "ready":
                    self.loop.call_soon_threadsafe(recheck)
            threading.Thread(target=again, daemon=True).start()
        return getattr(self, what)

    def _warm(self):
        with contextlib.suppress(Exception):
            self._index_names()
            self._sessions()
            self._group_headers()

    def _sessions(self):
        return self._kept("sessions", reader.sessions, lambda: self._db_signature(reader.SESSION))

    def near_in_group(self, limit=20):
        """Stuck on a WeChat group whose members can be read: what is held for someone in it, if the group is small.
        Only ids come out; a group that is big, or can't be read, concerns nothing."""
        room = str((self.chat or {}).get("username") or "")
        held = [i for i in self.entrusted.pending() if (i.get("place") or {}).get("chat")]
        if not HAS_WECHAT or not room.endswith("@chatroom") or not held:
            return []
        people = (self._kept("members", reader.group_members, reader.contact_signature) or {}).get(room) or []
        if not people or len(people) + 1 > limit:
            return []
        there = {normalized(name) for name in people}
        return [i["id"] for i in held if any(normalized(name) in there for name in [i["place"]["chat"], *str(i["place"].get("names") or "").split("\n")] if name)]

    def _group_headers(self):
        headers = self._kept("groups", reader.group_headers, reader.contact_signature)
        # The cache can survive a permission change or an account refresh.
        # Names assembled from members need the same proof as matching counts.
        if not headers or self.index_health.get("groups", ("ready",))[0] != "ready":
            return {}
        with contextlib.suppress(Exception):
            if self.groups_stamp and self.groups_stamp == reader.contact_signature() and headers is self.groups:
                return headers
        return {}

    def _room_by_count(self, titles, rooms, *, clipped=False):
        """Two actual rooms with the same title. Only the first reading counts,
        and only when every candidate has a current, known membership."""
        if not titles or not all(c["username"].endswith("@chatroom") for c in rooms):
            return None
        key = normalized(titles[0])
        count = re.search(r"[(（]\s*(\d{1,5})\s*[)）]\s*$", titles[0])
        if not key or not count or not rooms:
            return None
        if not clipped and any(normalized(c["name"]) != key for c in rooms):
            return None
        sizes = self._group_headers().get("sizes") or {}
        if not all(c["username"] in sizes for c in rooms):
            return None
        matches = [c for c in rooms if sizes[c["username"]] == int(count[1])]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _cut_name(titles):
        # Unnamed rooms have a separate, member-based resolver.
        return bool(titles and "、" not in titles[0] and CLIPPED_TITLE.search(titles[0]))

    def _cut_room(self, titles):
        # An ellipsis is not an exact match for a shorter contact. A room
        # requires both a substantial prefix and its current, unique count.
        prefix = normalized(titles[0])
        if len(prefix) < 4 or not HAS_WECHAT or not reader.WXEXPORT:
            return None
        rooms = [c for key, choices in self._index_names().items() if key.startswith(prefix) for c in choices]
        return self._room_by_count(titles, rooms, clipped=True)

    def _candidates(self, titles):
        """Chats whose name matches what was read off the window header. Every exact match before any near one: a second guess read right beats a first guess read nearly.
        A near one is a name of at least four letters with exactly one letter misread, dropped or added, the same digits, and no other chat that close;
        a shorter name, or a title of names joined by 、, only ever matches exactly. Anything else is a chat known only by its title (`_by_title`)."""
        index = self._index_names()
        keys = [key for key in map(normalized, titles) if len(key) >= 2 or "一" <= key <= "鿿"]
        for key in keys:
            if key in index:
                return key, index[key]
        listed = self._sessions()
        for line, key in ((line, normalized(line)) for line in titles):
            if len(key) < 4 or "、" in line:
                continue
            near = [k for k in index if abs(len(k) - len(key)) <= 1 and one_letter_off(k, key) and digits(k) == digits(key)]
            if listed:  # Only chats in WeChat's own list can be open.
                near = [k for k in near if any(chat["username"] in listed for chat in index[k])]
            if len(near) == 1:
                return key, index[near[0]]
        # A group nobody named is titled with its other members' names, cut short when long, and its head count.
        # Every line is tried, like the names above: the longest one may be a misread line from under the title.
        lines = [line for line in titles if len(normalized(line)) >= 4]
        groups = self._group_headers().get("unnamed", []) if lines else []
        for title in lines:
            if rooms := group_by_members([title], groups):
                name = COUNT_SUFFIX.sub("", title).strip()
                return normalized(title), [{"username": room, "name": name} for room in rooms]
        return None, []

    @staticmethod
    def _by_title(titles):
        """A chat known only by its title: nothing of its history can be read, but the job asked there is filed under it, not under the chat before."""
        title = next((line for line in titles if len(normalized(line)) >= 2), "")
        if not title:
            return None, None
        return normalized(title), {"username": f"title:{normalized(title)}", "name": COUNT_SUFFIX.sub("", title).strip() or title, "unreadable": True}

    def _pick(self, chats):
        """Same-named chats exist (thousands of names are shared, mostly by people in groups who were never chatted with): the one in WeChat's chat list,
        and of several there the one that moved last. Without the list, the one already open, else the first."""
        if len(chats) == 1:
            return chats[0]
        listed = self._sessions()
        live = [chat for chat in chats if listed and chat["username"] in listed]
        if live:
            return max(live, key=lambda chat: listed[chat["username"]])
        here = (self.chat or {}).get("username")
        return next((chat for chat in chats if chat["username"] == here), chats[0])

    def _latest(self, chats):
        """For reading a chat by name (`read_wechat`), not for following one: the one with the newest message, skipping chats with no table. Decrypts the message shard."""
        con, _ = reader.open_shard()
        try:
            best = None
            for chat in chats:
                rows = reader.read_messages(con, chat["username"], 0, 1)
                if rows and (best is None or rows[-1]["time"] > best[0]):
                    best = (rows[-1]["time"], chat)
            return best[1] if best else None
        finally:
            con.close()

    def which_chat(self, titles):
        """The chat a header read means: (key, chat) or (None, None). The one answer to "which chat is open": the panel follows it, and a fill checks against it,
        so Tako never tells the owner it is in a chat and then refuses to write there."""
        if self._cut_name(titles):
            return normalized(titles[0]), self._cut_room(titles)
        key, chats = self._candidates(titles)
        if not chats:
            return None, None
        if len(chats) > 1 and any(c["username"].endswith("@chatroom") for c in chats):
            # A known collision cannot become a shared title-only conversation.
            return key, self._room_by_count(titles, chats)
        return key, self._pick(chats)

    def open_chat(self, titles):
        """What the header means, known or only by its title; None when nothing on it reads as a title."""
        if HAS_WECHAT and reader.WXEXPORT:
            with contextlib.suppress(Exception):
                key, chat = self.which_chat(titles)
                if key:
                    return chat
                return self._by_title(titles)[1]
        # A visible title alone is not a stable account or contact id. Only
        # the primary reading counts, including punctuation and group size.
        if self._cut_name(titles):
            return None
        title = titles[0].strip() if titles else ""
        if not normalized(title):
            return None
        return {"username": "title:visible:" + uuid.uuid4().hex, "name": title, "visible": True, "unreadable": True}

    def is_showing(self, want, titles):
        """Whether WeChat's header shows the chat called `want`, decided the way the panel follows it: a title the names know is that chat and no other. Only a title they don't know falls back to the name rule."""
        if HAS_WECHAT and reader.WXEXPORT:
            with contextlib.suppress(Exception):
                key, chat = self.which_chat(titles)
                if chat:
                    return normalized(chat["name"]) == normalized(want)
                if key:
                    return False
        return not self._cut_name(titles) and any(same_chat(want, line) for line in titles)

    def _visible_current(self, chat, window):
        """A title without a stable id belongs only to this one selection."""
        shown = self.window or {}
        return bool(not self.looking_since and not self.visible_selection and self.chat is chat
                    and shown.get("bundle") == WECHAT and chat.get("visible_window") == str(shown.get("id")) == str(window))

    def fill_target(self, name, primary, alternatives, current=None):
        """Bind to the conversation that took the request. Group display names
        made up of members can change between two reads of the *same* room.
        Neither a recent chat nor a plausible OCR spelling selects a recipient."""
        if not primary or not any(normalized(line) for line in primary):
            return False
        if not name or not normalized(name):
            return False
        if self._cut_name(primary):
            if not (current or {}).get("username", "").endswith("@chatroom"):
                return False
            with contextlib.suppress(Exception):
                room = self._cut_room(primary)
                return bool(room and room["username"] == current["username"])
            return False
        if (current or {}).get("visible"):
            return bool(self._visible_current(current, current.get("visible_window"))
                        and len(primary) == 1 and primary[0].strip() == name == current["name"])
        requested = (current or {}).get("username", "")
        stable = requested and not requested.startswith(("title:", "window:"))
        first = normalized(primary[0])
        if not first:
            return False
        if HAS_WECHAT and reader.WXEXPORT:
            try:
                # Recognition can suggest a nearby spelling to the panel. A
                # paste needs an exact primary title. For unnamed groups the
                # member-based resolver returns the actual rendered title.
                _, choices = self._candidates(primary[:1])
                if choices:
                    if any(normalized(c["name"]) != first for c in choices):
                        return False
                    ids = {c.get("username") for c in choices}
                    if len(ids) > 1:
                        # The recent list can lag or omit a room. A count can
                        # only corroborate a known job's exact room, never pick a
                        # recipient for a name-only request.
                        if any(str(uid).endswith("@chatroom") for uid in ids):
                            room = self._room_by_count(primary, choices) if stable else None
                            return bool(room and requested == room["username"] and normalized(name) == normalized(primary[0]))
                        listed = self._sessions() or {}
                        ids = ids.intersection(listed)
                    if len(ids) != 1 or not next(iter(ids)):
                        return False
                    if stable:
                        return requested in ids
                    return any(c.get("username") in ids and normalized(c["name"]) == normalized(name)
                               for c in choices)
                if stable:
                    return False
            except Exception:
                # A title is not proof of a database identity if the lookup failed.
                if stable:
                    return False
        if stable:
            # Losing the reader cannot downgrade an established account,
            # contact or room id to a comparison of two display names.
            return False
        if current:
            return normalized(name) == first
        return same_chat(name, primary[0], allow_typo=False)

    def looking(self, bundle, seq=None, *, selection=True):
        """A click on the chat app's window, or the app coming forward: the chat may be changing. The answer is unconfirmed until the app says what it read;
        if it never does, the chat is one it could not tell, never the one before."""
        if not self._newest(seq) or not chat_app(bundle) or (self.window or {}).get("bundle") != bundle:
            return
        if bundle == WECHAT and selection:
            self.visible_selection = True
        self.measuring_selection = bundle == WECHAT and selection
        self.looking_since = stamp = time.monotonic()
        if self.loop:
            self.loop.call_later(LOOKING_SECONDS, lambda: self.looking_since == stamp and self._later(self._confirm(None, "looking")))

    def stop_looking(self, seq=None):
        if self._newest(seq):
            self.looking_since = 0

    def unconfirmed(self):
        """Long enough unconfirmed that the panel says so rather than show the chat before. Under half a second it doesn't: a click inside the same chat,
        or a switch read that fast, goes straight from one name to the next with nothing in between."""
        return bool(self.looking_since) and time.monotonic() - self.looking_since >= SHOW_LOOKING_SECONDS

    async def _confirm(self, chat, how="header", *, preparing=False):
        """The one place the chat open in a chat app is decided. None: it could not tell, and that is the window's own conversation, said plainly and usable as ever."""
        if (self.looking_since and self.measuring_selection and how in ("header", "looking")
                and (self.window or {}).get("bundle") == WECHAT and getattr(self, "feedback", None)):
            # Message history can be unavailable even with a perfectly legible title.
            # Include a timed-out read once, without identifying the conversation.
            outcome = "preparing" if preparing else "unreadable"
            if chat and not chat.get("unknown"):
                outcome = "visible" if chat.get("visible") or chat.get("unreadable") else "identified"
            self.feedback.count("wx.match." + outcome, time.monotonic() - self.looking_since)
        was_looking, self.looking_since = bool(self.looking_since), 0
        if chat is None:
            chat = self._unknown_here()
            if chat is None:
                return
        if chat.get("visible"):
            window_id = str((self.window or {}).get("id"))
            here = self.chat or {}
            if (not self.visible_selection and here.get("visible") and here.get("visible_window") == window_id
                    and here["name"] == chat["name"]):
                chat = here
            else:
                chat["visible_window"] = window_id
            self.visible_selection = False
        # The same title read again without a click (a scroll redraws the strip) leaves a conversation the owner picked in the panel where it is.
        # Only that one: whatever else the panel came to show since (a job's own conversation, the window's) goes back to the chat WeChat shows.
        if how == "header" and not was_looking and chat["username"] == self.last_header and (self.chat or {}).get("username") == self.picked:
            return
        self.last_header = chat["username"]
        if (self.chat or {}).get("username") != chat["username"]:
            await self.attach(self._chat_of(chat["username"]) or chat, greet_here=not chat.get("visible"))

    def _unknown_here(self):
        window = self.window or {}
        app = chat_app(window.get("bundle"))
        if not app:
            return None
        key = f"window:{window['bundle']}:{window.get('id')}"
        if app == "wechat":
            here = self.chat or {}
            if not self.visible_selection and here.get("unknown") and here["username"].startswith(key + ":"):
                return here
            key += ":" + uuid.uuid4().hex
            self.visible_selection = False
        chat = self._chat_of(key) or {"username": key, "name": window.get("app") or CHAT_APPS[app], "kind": "window"}
        chat["unknown"] = True
        return chat

    def wechat_preparing(self):
        current = self.window or {}
        pending = getattr(self, "_reading_header", None)
        return bool(pending and current.get("bundle") == WECHAT and str(current.get("id")) == pending[0]
                    and (self.chat or {}).get("unknown") and time.monotonic() < pending[1])

    async def follow_header(self, titles, seq=None, settled=True, window_id="", *, reader_loading=False):
        """What WeChat's header read. The newest read always wins; one still being matched is let go. A read taken while the chat was still drawing (`settled` False)
        is taken only if the names know it: a half-drawn title reads as nonsense, and that waits for the next read."""
        if not self._newest(seq):
            return
        self.wanted_titles = (titles, settled, self.header_seq, window_id, reader_loading)
        if self.following:
            while self.following:  # The app is told the answer once this read is matched.
                await asyncio.sleep(0.02)
            return
        self.following = True
        try:
            while self.wanted_titles is not None:
                (titles, settled, reading, source, pending), self.wanted_titles = self.wanted_titles, None
                chat = await asyncio.to_thread(self.open_chat, titles) if titles else None
                if self.wanted_titles is not None or self.header_seq != reading:
                    continue
                if (self.window or {}).get("bundle") != WECHAT or (source and source != str(self.window.get("id"))):
                    self.read_early[WECHAT] = (time.time(), titles, source, settled)
                    continue
                self.header_titles = titles
                if not settled and (chat is None or chat.get("unreadable")):
                    continue
                preparing = pending and not titles and chat is None
                self._reading_header = (str(self.window.get("id")), time.monotonic() + 90) if preparing else None
                await self._confirm(chat, preparing=preparing)
        finally:
            self.following = False

    async def follow_dingtalk(self, name, seq=None):
        """DingTalk says which chat is open through Accessibility, in milliseconds: its name is the conversation, like a WeChat title. No name: it could not tell."""
        if not self._newest(seq):
            return
        if (self.window or {}).get("bundle") != DINGTALK:
            self.read_early[DINGTALK] = (time.time(), name)
            return
        await self._confirm(dingtalk_chat(name)[1] if normalized(name) else None)

    def open_now(self):
        """What the app is told after each read: the chat it settled on, for the promises it compares locally, and nothing while that is unconfirmed."""
        chat = self.chat or {}
        known = bool(chat) and not self.looking_since and not chat.get("unknown") and chat.get("kind") not in ("window", "desktop")
        return {"ok": True, "chat": chat.get("name", "") if known else "", "looking": bool(self.looking_since)}

    @staticmethod
    def window_key(window):
        token = str(window.get("documentKey") or "")
        if chat_app(window.get("bundle")) or not re.fullmatch(r"file-[0-9a-f]{32}", token):
            token = window.get("id")
        return f"window:{window.get('bundle')}:{token}"

    async def stick(self, window):
        """Stuck onto a window. A chat app picks its conversation from the chat open in it; any other window is its own session."""
        previous = self.window or {}
        self.window = window
        if app := chat_app(window.get("bundle")):
            if app == "wechat" and not HAS_WECHAT and (previous.get("bundle") != WECHAT or previous.get("id") != window.get("id")):
                self.visible_selection = True
                await self._confirm(None)
            if app == "wechat" and previous.get("bundle") == WECHAT and previous.get("id") != window.get("id"):
                self.header_titles = None
                self.last_header = ""
                self.looking(WECHAT)
            if self.chat and self.chat.get("kind") == "window" and not (self.chat.get("unknown") and self.chat["username"].startswith(f"window:{window.get('bundle')}:")):
                self._park()
                self.chat, self.events = None, []
                self.last_header = ""
                self.generation += 1
            if self.chat is None:
                self.looking(window.get("bundle"))  # Which chat is open isn't known yet: not the chat before, and said so if it takes long.
            if app == "wechat" and HAS_WECHAT and self.loop:
                self._later(asyncio.to_thread(self._warm))  # Ready before the first title, not read while it waits.
            heard = self.read_early.pop(window.get("bundle"), None)
            if heard and time.time() - heard[0] < GOING_SECONDS:
                if app != "wechat":
                    await self.follow_dingtalk(heard[1])
                elif len(heard) == 2 or not heard[2] or heard[2] == str(window.get("id")):
                    await self.follow_header(heard[1], settled=heard[3] if len(heard) > 3 else True)
            return
        key = self.window_key(window)
        if (shown := self._shown_on(key, str(window.get("id") or ""))) is not None:
            if (self.chat or {}).get("username") != shown["username"]:
                await self.attach(shown)
            return
        name = window.get("title") or window.get("app") or "这个窗口"
        if self.chat and self.chat["username"] == key:
            self.chat["name"] = name
            return
        chat = {"username": key, "name": name, "kind": "window"}
        app = window.get("app") or ""
        if not (self.saved.get(key) or {}).get("events"):
            chat["greeting"] = self.greetings.pick(app)
            if self.greetings.wants_more(app):
                self._later(self._more_greetings(app))
        await self.attach(chat)

    def _shown_on(self, key, window_id):
        """Another conversation a window shows instead of its own, or None. The one the owner just tapped a line to go to comes first: that line is what they want to see.
        Otherwise a window a job worked shows that job's conversation, so the owner finds it where it was done, unless the window's own conversation has changed since the job last worked there."""
        going = self.going
        if going and (going["window"] == window_id or
                      (going["window"] == key and going["key"] == key)):
            self.going = None
            if time.time() - going["at"] < GOING_SECONDS and (chat := self._chat_of(going["key"])):
                return chat
        worked = self.worked.get(key)
        if worked and self._last_said(worked["username"]) >= self._last_said(key):
            return worked
        return None

    def _chat_of(self, key):
        if self.chat and self.chat["username"] == key:
            return self.chat
        return (self.saved.get(key) or {}).get("chat")

    def _last_said(self, key):
        events = self.events if self.chat and self.chat["username"] == key else (self.saved.get(key) or {}).get("events") or []
        return events[-1].get("at", 0) if events else 0

    async def going_to(self, key, window):
        """The owner tapped the line about a job elsewhere: that is them seeing it, wherever the panel ends up. The window it lands on shows that job."""
        self.finished.pop(key, None)
        self.going = {"key": key, "window": str(window or ""), "at": time.time()}
        # Already on that window, the goo doesn't move and nothing says it landed.
        if self.window and str(self.window.get("id") or "") == self.going["window"] and not chat_app(self.window.get("bundle")):
            await self.stick(self.window)

    async def chat_shown(self, shown):
        """Before a word from the panel is taken: the chat it belongs to is the one the panel showed when the owner pressed send (`shown`, its key), as they saw it,
        and nothing read again after the press can make it another. With no chat settled there yet, a click a moment ago is still being read: its answer, which the
        panel then shows, decides. Still none: the word goes on as the window's, counted here and said in a line in the panel by the caller (`_ask`), never quietly.
        True when it is a chat it could not tell."""
        if not chat_app((self.window or {}).get("bundle")):
            return False
        chat = self._chat_of(shown) if shown else None
        if (self.window or {}).get("bundle") == WECHAT and not HAS_WECHAT:
            # Never reload an old account's saved conversation by a visible name.
            if self.looking_since or not (chat or {}).get("visible") or chat is not self.chat:
                chat = None
        if chat and not chat.get("unknown") and chat.get("kind") not in ("window", "desktop"):
            if (self.chat or {}).get("username") != shown:
                await self.attach(chat)
            return False
        while self.looking_since and time.monotonic() - self.looking_since < LOOKING_SECONDS:
            await asyncio.sleep(0.05)
        if self.looking_since or self.chat is None:
            await self._confirm(None, "asked")
        unknown = bool(self.chat and self.chat.get("unknown"))
        if unknown:
            note_metric(kind="chat_unknown", app=chat_app(self.window.get("bundle")))
        return unknown

    async def settle_chat(self):
        """Before a word in a chat app is taken: which chat is open now, read again then and there, so a chat clicked a moment ago is never the chat before. Nothing read leaves a chat already confirmed where it is; with none confirmed, it is one it could not tell, said plainly."""
        app = chat_app((self.window or {}).get("bundle"))
        if not app:
            return
        # While Vision or a cold index is running another event may already
        # have identified the new chat. The earlier answer belongs only there.
        def origin():
            shown = self.window or {}
            return str(shown.get("id") or ""), shown.get("bundle"), self.generation, self.header_seq, self.looking_since

        before = origin()
        seen = await self.native("titles", timeout=SETTLE_SECONDS, window=before[0])
        if origin() != before:
            return
        lines = [str(t) for t in (seen.get("lines") or []) + (seen.get("others") or [])][:12]
        if app == "dingtalk":
            chat = dingtalk_chat(lines[0])[1] if lines and normalized(lines[0]) else None
        else:
            chat = await asyncio.to_thread(self.open_chat, lines) if lines else None
            if origin() != before:
                return
        # DingTalk's Accessibility is exact: no name there is no chat open. WeChat's picture read is not: nothing read now (a pop-up over the strip, say)
        # leaves a chat confirmed since the last click where it is; unconfirmed, it is one it could not tell.
        if chat or app == "dingtalk" or not (self.chat and not self.looking_since and not self.chat.get("unknown")):
            await self._confirm(chat, "asked")

    async def _more_greetings(self, app):
        """Only the app's name goes out, on a throwaway thread with no tools. If it comes back in time, a stock line on an empty panel gives way."""
        try:
            self.greetings.take(app, await self._reader(greet.PROMPT, greet.ask_for(app), effort="low", kind="greeting"))
        except Exception:
            return  # No model right now: the stock lines will do, and it asks again later.
        chat = self.chat or {}
        if (self.window or {}).get("app") == app and not self.events and chat.get("greeting") in greet.PLAIN:
            chat["greeting"] = self.greetings.next(app) or chat["greeting"]

    async def _new_chat_lines(self):
        """Only the word WeChat goes out, on a throwaway thread with no tools, and nothing from any chat."""
        try:
            self.greetings.take_chat_lines(await self._reader(greet.CHAT_PROMPT, greet.ask_for(greet.WECHAT_NAME), effort="low", kind="greeting"))
        except Exception:
            return  # No model right now: the lines it has will do, and it asks again later.

    def _park(self):
        if self.chat:
            self.saved[self.chat["username"]] = {"events": self.events, "chat": self.chat}

    async def pick(self, chat, *, panel_generation=None):
        """The owner picked a chat in the panel: it stays until a click in the chat app says otherwise, whatever the same header reads meanwhile (`_confirm`)."""
        if panel_generation is not None and (panel_generation != self.generation or self.looking_since
                                             or (self.window or {}).get("bundle") != WECHAT):
            return False
        self.picked = chat["username"]
        await self.attach(chat)
        return True

    async def attach(self, chat, greet_here=True):
        """Bind to one conversation. Nothing is read until the owner speaks."""
        self._park()
        self.generation += 1
        if greet_here and chat.get("kind") not in ("window", "desktop"):
            chat["greeting"] = self.greetings.in_a_chat()
            if self.greetings.chat_lines_are_old():
                self._later(self._new_chat_lines())
        back = self.saved.get(chat["username"])
        self.chat, self.signature, self.mark = chat, None, None
        self.events = back["events"] if back else []
        self.finished.pop(chat["username"], None)  # They're back: it's in front of them.
        self.status, self.error = "idle", ""  # A running job keeps its own status and stop button, in its own conversation.

    async def _said_since(self, chat, seen, window=None):
        """What a chat has said that the model hasn't seen, read now because the owner spoke. Empty when there is nothing new, None when it can't be read.
        seen: the newest message of each chat the thread was given (`Brain.read_up_to`); a new thread has seen none of it."""
        if chat and chat.get("kind") == "dingtalk":
            return await self._dingtalk_since(chat, seen, window)
        if not HAS_WECHAT or not chat or chat.get("kind") in ("window", "desktop"):
            return []
        if chat.get("unreadable"):
            return None
        after = seen.get(chat["username"], 0)
        for wait in (0, 1, 2):  # WeChat may be mid-write.
            await asyncio.sleep(wait)
            with contextlib.suppress(Exception):
                return await asyncio.to_thread(self._read, chat, after, CONTEXT_MESSAGES * 2 if after else CONTEXT_MESSAGES)
        return None

    async def _dingtalk_since(self, chat, given, window):
        """DingTalk's messages as its window shows them, through Accessibility, only if it still shows this chat: who said each, and which are the owner's own.
        No history beyond what is on screen. What the model was given last is remembered by a fingerprint, in memory only."""
        seen = await self.native("chatMessages", timeout=5, window=str((window or {}).get("id") or "") or None)
        if not seen.get("ok") or normalized(str(seen.get("chat") or "")) != normalized(chat["name"]):
            return None
        about = str(seen.get("about") or "").strip()[:40]
        if about and about != chat["name"]:
            chat["about"] = about  # The line DingTalk shows under the name, who this is: an organisation, said with the chat's name.
        rows = []
        for row in seen.get("rows") or []:
            text = str(row.get("text") or "")
            if not text:
                continue
            mark = hashlib.sha1(f"{row.get('who')}|{row.get('time')}|{text}".encode()).hexdigest()[:16]
            rows.append({"id": mark, "time": str(row.get("time") or ""), "is_me": bool(row.get("me")), "who": "我" if row.get("me") else str(row.get("who") or chat["name"]), "text": text})
        latest = seen.get("latest") or {}
        if not rows and str(latest.get("text") or "").strip():
            # Nothing in the pane has words to read (a meeting card, a picture): the chat list's line for this chat says what came last, unattributed.
            text = str(latest["text"]).strip()
            mark = hashlib.sha1(f"latest|{latest.get('time')}|{text}".encode()).hexdigest()[:16]
            rows.append({"id": mark, "time": str(latest.get("time") or ""), "is_me": False, "who": "会话列表里的最新一条", "text": text})
        after = given.get(chat["username"])
        marks = [row["id"] for row in rows]
        if after in marks:
            return rows[len(marks) - marks[::-1].index(after):]
        return rows

    async def poll_forever(self):
        """Only for learning: after a draft, whether the owner sent it. File stats until something moves, and no model call to look. No draft, no reading."""
        while True:
            await asyncio.sleep(POLL_SECONDS)
            self._settle_drafts()
            chat = self.chat
            draft = self.drafts.get(chat["username"]) if chat else None
            if not draft or not self.watching:
                continue
            try:
                if await asyncio.to_thread(self._chat_changed, chat["username"]):
                    rows = await asyncio.to_thread(self._read, chat, draft["after"], 200)
                    if rows:
                        draft["after"] = rows[-1]["id"]
                        self._saw_sent(draft, rows)
            except Exception:
                self.shard_signature = None  # The session list won't say it again; the next full read picks these up.

    # ---- learning from what the owner actually sends ----
    def _remember_draft(self, draft, chat, filled=False):
        if draft and chat and chat.get("kind", "wechat") == "wechat":
            self.drafts[chat["username"]] = {"text": draft, "time": time.time(), "filled": filled, "sent": [], "last": 0.0, "after": self.read_up_to.get(chat["username"], 0)}

    def _saw_sent(self, draft, rows):
        for row in rows:
            if row["is_me"] and row["time"] >= draft["time"] - 5 and not re.fullmatch(r"\[[^\]]{1,10}\]", str(row["text"]).strip()):
                draft["sent"].append(str(row["text"]))
                draft["last"] = time.time()

    def _settle_drafts(self):
        for username, draft in list(self.drafts.items()):
            if draft["sent"] and time.time() - draft["last"] >= SENT_SETTLE_SECONDS:
                del self.drafts[username]
                sent = "\n".join(draft["sent"])
                ratio = difflib.SequenceMatcher(None, draft["text"], sent).ratio()
                note_metric(kind="draft", filled=draft["filled"], ratio=round(ratio, 3), draft_chars=len(draft["text"]), sent_chars=len(sent),
                            seconds=int(draft["last"] - draft["time"]))
                # The measure of a hand-over is whether it was used: sent as it was, sent changed, or not sent at all.
                self.feedback.count("draft.sent_as_is" if ratio >= 0.95 else "draft.sent_changed" if ratio >= 0.5 else "draft.sent_other")
                # A promise in that draft the owner said 好 to counts from now: what went out is theirs.
                if self.entrusted.draft_sent(username, sent):
                    self._later(self.native("entrustedSync", **self.entrusted.native_state(), timeout=30))
                if draft["text"].strip() != sent.strip():
                    self._later(self._learn(draft["text"], sent))
            elif not draft["sent"] and time.time() - draft["time"] > 86400:
                del self.drafts[username]
                self.feedback.count("draft.unsent")
                self.entrusted.draft_unsent(username)

    async def _learn(self, draft, sent):
        async with self.learning:
            with contextlib.suppress(Exception):
                known = voice_notes() or "（还没有）"
                text = f"已有笔记：\n{known}\n\n助理的草稿：\n{draft}\n\n{OWNER} 实际发出的：\n{sent}"
                notes = learned_notes(await self._reader(LEARN_PROMPT, text, effort="low", kind="learn"), draft, sent)
                if notes:
                    temporary = VOICE.with_suffix(".tmp")
                    temporary.write_text(notes + "\n")
                    temporary.replace(VOICE)
