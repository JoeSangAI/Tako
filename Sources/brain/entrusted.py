"""Things the owner entrusted to Tako. Replay the one record; deliver without a model.

The native side compares app/title strings locally. Only matching ids and quiet-state
booleans arrive here; a window's title or contents never do. All methods run on the
Companion loop, including HTTP requests, so a response and a timer cannot race.
"""
from __future__ import annotations

import datetime
import math
import re
import time
import uuid

import hub as hubs
import records
import ladder as rungs
import settings
from settings import ZONE

RELATIVE = re.compile(r"(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百半几]+)\s*(?:个)?(?:秒|分钟|分|小时|钟头)\s*(?:以?后|之后)|\bin\s+\d+(?:\.\d+)?\s+(?:seconds?|minutes?|hours?)\b", re.I)
CLOCK_TIME = re.compile(r"\d{1,2}[:：]\d{2}|(?:\d+|[一二两三四五六七八九十]+)\s*点")
# How often Tako comes up, said the ways an owner says it. Each pattern is the whole sentence: one with anything more in it
# (以后少提醒我喝水, 今天别找我要报价) is about a thing and stays a job for the turn. Compared here, no model.
_COME = r"(?:主动)?(?:来)?(?:找|提醒|打扰|烦)"
_TO_ME = _COME + "我"
_SOFT = r"(?:了|吧|啦|哈|啊|呀|好吗|行吗|可以吗|好不好)*"
_LESS = r"(?:一?点儿?|一些)"
PACE = (
    ("today", re.compile(rf"(?:今天|今日)(?:先|就)?(?:别|不要|不用)(?:再)?{_TO_ME}{_SOFT}")),
    ("fewer", re.compile(rf"(?:(?:以后|今后|往后)?(?:请)?少{_COME}我?{_LESS}?|(?:以后|今后|往后)?提醒(?:得)?少{_LESS}"
                         rf"|(?:你)?提醒(?:得)?太多了?(?:少{_LESS})?){_SOFT}")),
    ("normal", re.compile(rf"(?:(?:可以)?恢复(?:正常|主动|原来的?|平时的?)?提醒我?|(?:现在|今天)?(?:可以)?(?:照常|正常){_TO_ME}"
                          rf"|(?:现在|今天)?可以(?:再)?{_TO_ME}){_SOFT}")),
)
_CALLED = re.compile(r"^(?:tako|章鱼|小章鱼)[，,：:\s]*", re.I)
SYSTEM_PACING = ("deferred", "deferred_at", "ignored_streak", "place_shown_at", "said_day", "later_until", "put_away")
ASK_LATER_SECONDS = 2 * 3600  # 稍后 on something only the owner can do: back in two hours, today included
HUB_DAILY = 3  # things from the hub brought up unasked in a day; the rest wait in the list
PLACE_WAIT_SECONDS = 4 * 3600  # Prefer a relevant place first; a morning promise can still surface that afternoon.
PLACE_REPEAT_SECONDS = 30 * 60
MEASURED = ("offered", "done", "looked", "later", "today", "filled", "ignored", "cancel")  # what metrics.jsonl counts of a thing brought up
REASONS = ("due", "place", "transition", "meeting", "elsewhere")
HOURS = {1: "一", 2: "两", 4: "四", 8: "八", 16: "十六"}


def pace_mode(words):
    """today, fewer or normal when the whole sentence is about how often Tako comes up; None for everything else."""
    said = re.sub(r"[\s，,。！!～~、]+", "", _CALLED.sub("", str(words or "").strip()))
    return next((mode for mode, pattern in PACE if pattern.fullmatch(said)), None)


def wait_after(deferred):
    """How long a deferred or opened item waits before another occasion: half an hour, doubling, at most a day."""
    return min(86400, 1800 * 2 ** min(6, max(0, deferred - 1)))


def later_line(seconds):
    """What 稍后 says before the hand goes back: the real wait, in plain words."""
    if seconds < 3600:
        return "好，半小时后再说。"
    if seconds >= 86400:
        return "好，明天再说。"
    hours = seconds // 3600
    return f"好，{HOURS.get(hours, str(hours))}小时后再说。"


def with_age(text, created, now):
    """A promise about someone, a day old or more, says how long ago it was made: 你问过他排期 becomes 你 5 天前问过他排期."""
    days = int((now - created) // 86400)
    if days < 1:
        return text
    return f"你 {days} 天前{text[1:]}" if text.startswith("你") and not text.startswith("你们") else f"{text}（{days} 天前）"


def same_words(a, b):
    return bool(a) and "".join(str(a).split()) == "".join(str(b or "").split())


def display_time(timestamp):
    return datetime.datetime.fromtimestamp(timestamp, ZONE).isoformat(timespec="microseconds")


def due_time(value):
    if value in (None, ""):
        return None
    stamp = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=ZONE)
    return stamp.timestamp()


class Entrusted:
    def __init__(self, ladder=None):
        self.items = records.entrusted()
        self.revision = max((i.get("revision", 0) for i in self.items.values()), default=0)
        self.ladder = ladder or rungs.Ladder()
        # The owner's own Reminders that name someone they chat with, and today's meetings: memory only, never recorded (`ladder.py`).
        self.outside, self.calendar, self.meetings_said = {}, [], set()
        self.offering = None
        self.visited = set()
        self.nudged = set()  # things a small group chat concerns, pointed at once while that chat stays open
        self.hand = False
        self.completed = False
        self.daily = dict(self.ladder.state.get("deliveries") or {})
        self.notice_state = ""  # Explain each notification state once per running session.
        self.hub = None  # the owner's hub, when they have one (`hub.py`): what is entrusted goes there, what to bring up comes from there

    def get(self, identity):
        return self.items.get(identity) or self.outside.get(identity)

    def pending(self):
        return [item for item in [*self.items.values(), *self.outside.values()] if item.get("state") == "held"]

    def shown(self):
        """What the count counts and the list lists: what the owner entrusted, here or on another of their devices. The hub's
        other to-dos stay in the hub, where their list is; here they are only a bubble when their moment comes."""
        return [item for item in self.pending() if item.get("from") != "hub" or item.get("own")]

    def own_pending(self):
        return [item for item in self.items.values() if item.get("state") == "held"]

    def pace(self, words, now):
        mode = pace_mode(words)
        if not mode:
            return ""
        state = self.ladder.state
        if mode == "today":
            state["quiet_day"] = datetime.datetime.fromtimestamp(now, ZONE).date().isoformat()
            reply = "好，今天只提醒你定了时间的事。"
        elif mode == "fewer":
            state["fewer_deliveries"] = True
            reply = "好，以后这种顺手的提醒一天最多三次。你定了时间的事照常。"
        else:
            state.pop("quiet_day", None)
            state.pop("fewer_deliveries", None)
            reply = "好，恢复正常提醒。"
        if mode != "normal" and (self.offering or {}).get("reason") not in (None, "due"):
            self.offering = None
        self.ladder._save()
        return reply

    def _measure(self, item, action, reason):
        """How a thing brought up was met, as numbers and fixed words only: never its text, its chat or who it concerns."""
        if action not in MEASURED:
            return
        fields = {"kind": "offer" if action == "offered" else "answer", "source": item.get("from") or "own",
                  "reason": reason if reason in REASONS else "",
                  "what": item.get("kind") if item.get("kind") in ("stalled", "ask", "draft") else "timed" if item.get("due") is not None else "plain"}
        if action != "offered":
            fields["action"] = action
            if item.get("action") == "offered":  # answered while it was out, and how long it had been out
                fields["after"] = max(0, int(time.time() - item.get("at", time.time())))
        settings.note_metric(**fields)

    def append(self, item, action, *, mirrored=False, **changes):
        self._measure(item, action, changes.get("reason", ""))
        if item.get("from"):  # the owner's own Reminders, or their hub's to-dos: kept where they live, never written down here
            next_item = {**item, **changes, "action": action, "at": time.time()}
            if item["from"] == "hub":
                queued = self.hub and self.hub.responded(item, action, changes.get("reason", ""), next_item["at"])
                if action in ("done", "cancel") and not queued:
                    return None  # no local record for a hub-only item, so keep the original on screen
            if action in ("done", "looked", "later", "filled", "ignored", "put_away"):
                next_item["outcomes"] = [*item.get("outcomes", []), {"action": action, "at": next_item["at"]}][-8:]
            identity = item["id"][2:]
            pacing = self.ladder.state.setdefault("reminder_pacing", {})
            if action in ("done", "cancel"):
                pacing.pop(identity, None)
                if item["from"] == "reminders":
                    self.ladder.dismiss(identity)
            elif action in ("looked", "later", "today", "filled", "ignored", "offered", "put_away"):
                self._save_reminder_pacing(next_item)
            self.outside[item["id"]] = next_item
            return next_item
        next_item = {**item, **changes, "action": action, "at": time.time(), "revision": self.revision + 1}
        if (next_item.get("source") == "owner" and next_item.get("state") == "held"
                and ((action == "keep" and item.get("state") != "held" and not next_item.get("draft")
                      and next_item.get("quote"))
                     or (action == "change" and item.get("entrust_event") and changes.get("quote")))):
            revision = item.get("entrust_event", {}).get("revision", 0) + 1
            changes["entrust_event"] = next_item["entrust_event"] = hubs.entrust_packet(
                next_item, revision=revision, event_id=uuid.uuid4().hex
            )
            next_item["entrust_events"] = [*item.get("entrust_events", []), next_item["entrust_event"]]
        # Keep the original destination through acceptance, draft delivery and later
        # edits, even if a different service is configured by then. An ask alone is
        # never queued: the owner's confirmation is still required.
        owner = next_item.get("source") == "owner"
        center = self.hub is not None and self.hub.engine is not None
        memory_ask = action == "ask" and owner and center
        first_keep = action == "keep" and item.get("state") != "held"
        if (owner and (memory_ask or first_keep) and "entrust_endpoint" not in item
                and self.hub and (self.hub.enabled or center)):
            scoped = not center or next_item.get("entrust_event") or (memory_ask and not next_item.get("draft"))
            changes["entrust_endpoint"] = next_item["entrust_endpoint"] = self.hub.destination if scoped else None
        memory = records.memory_entrust(next_item)
        # A missing endpoint and an explicit local-only destination are different.
        full = action == "keep" or memory_ask
        delta = {**({k: v for k, v in item.items() if k not in ("outcomes", "entrust_events", "entrust_delivery")}
                    if full else {}),
                 **{k: v for k, v in changes.items() if full or item.get(k) != v},
                 "id": next_item["id"], "action": action, "at": next_item["at"], "revision": next_item["revision"]}
        # The close and its delivery intent share the same append. Even a crash before
        # the outbox rename must not separate them. No inference from old local history.
        response = None
        confirmed = next_item.get("entrust_endpoint") and next_item.get("entrust_event")
        if self.hub and not mirrored and (not memory or confirmed):
            response = self.hub.response_packet(next_item, action, changes.get("reason", ""), next_item["at"])
        if response and response.get("_endpoint") and action in ("done", "cancel"):
            delta["hub_close"] = response
        records.entrust(delta, text=changes.get("offered_text", next_item.get("text", "")), memory=memory)
        self.revision = next_item["revision"]
        if action in ("done", "looked", "later", "ignored"):
            next_item["outcomes"] = [*item.get("outcomes", []), {k: next_item.get(k) for k in ("action", "reason", "at")}][-8:]
        self.items[next_item["id"]] = next_item
        if self.hub and not mirrored:
            if action in ("keep", "change", "restored") and next_item.get("state") == "held":
                self.hub.entrusted(next_item, fresh=action == "keep" and item.get("state") != "held")
            else:
                self.hub.queue_response(response)
        return next_item

    def _save_reminder_pacing(self, item):
        pacing = self.ladder.state.setdefault("reminder_pacing", {})
        pacing[item["id"][2:]] = {k: item[k] for k in SYSTEM_PACING if k in item}
        while len(pacing) > 500:
            del pacing[next(iter(pacing))]
        self.ladder._save()

    def _observe_place_offer(self, item, offer, context, now):
        identity = offer["id"]
        was_touched = offer.get("touched", False)
        touched = was_touched or context.get("touched") == identity
        offer["touched"] = touched
        if offer.get("soft"):
            return
        was_shown = offer.get("shown", False)
        shown = was_shown or context.get("shown") == identity
        offer["shown"] = shown
        if not (shown and (shown != was_shown or touched != was_touched)):
            return
        shown_at = None if touched else now
        if shown_at == item.get("place_shown_at"):
            return
        if identity in self.outside:
            self.outside[identity] = {**item, "place_shown_at": shown_at}
            self._save_reminder_pacing(self.outside[identity])
        else:
            records.entrust_exposure(identity, shown_at, now, memory=records.memory_entrust(item))
            self.items[identity] = {**item, "place_shown_at": shown_at}

    def _words(self, args, job, *, draft=False):
        quote = str(args.get("quote") or "").strip()
        if not quote or (not draft and quote not in job.owner_words):
            raise ValueError("托付只认这一轮主人原话（或主人其他 Agent 转来的原话），请逐字给 quote")
        return quote, next(((words, at) for words, at in reversed(job.utterances) if quote in words), (job.owner_words, job.asked_at))

    def _spec(self, args, job, item, words, asked_at):
        """What a promise says, when and where, from the tool's arguments: the same for keeping one and for asking whether to."""
        text = " ".join(str(args.get("text", (item or {}).get("text", ""))).split())
        if not text:
            raise ValueError("递回时要说一句什么？text 不能为空")
        variants = args.get("variants", (item or {}).get("variants", []))
        if not isinstance(variants, list) or len(variants) > 4 or any(not isinstance(v, str) or not v.strip() for v in variants):
            raise ValueError("variants 请给最多四句非空的话")
        variants = [" ".join(v.split()) for v in variants]
        place = args.get("place", (item or {}).get("place"))
        if place is None:
            window = job.window or {}
            place = {"app": window.get("app", ""), "title": window.get("title", "")}
            if job.chat_name:  # A chat in WeChat or DingTalk: the person, not the window's title.
                place = {"app": window.get("app", ""), "chat": job.chat_name}
        if not isinstance(place, dict) or set(place) - {"app", "title", "chat"}:
            raise ValueError("place 只接受 app、title、chat；空对象表示不限定地方")
        place = {k: str(v).strip() for k, v in place.items() if str(v).strip()}
        if "after" in args and "due" in args:
            raise ValueError("相对时长 after 和钟点 due 只能给一个")
        if args.get("due") and RELATIVE.search(words) and not CLOCK_TIME.search(words):
            raise ValueError("主人说的是相对时间，请用 after 给时长，系统按主人说话时刻计算")
        if "after" in args:
            after = args["after"]
            if not isinstance(after, dict) or set(after) != {"amount", "unit"} or after.get("unit") not in ("seconds", "minutes", "hours"):
                raise ValueError("after 要给 amount 和 unit（seconds、minutes 或 hours）")
            amount = after.get("amount")
            if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount <= 0:
                raise ValueError("相对时长必须是大于零的有限数字")
            due = asked_at + amount * {"seconds": 1, "minutes": 60, "hours": 3600}[after["unit"]]
        else:
            due = due_time(args["due"]) if "due" in args else (item or {}).get("due")
        if ("due" in args or "after" in args) and due is not None and due < asked_at:
            raise ValueError("这个时间早于主人说话的时刻，请重新给未来时间；相对时间用 after")
        if due is not None:
            try:
                if not math.isfinite(due):
                    raise ValueError
                datetime.datetime.fromtimestamp(due, ZONE)
            except (OverflowError, OSError, ValueError):
                raise ValueError("到点时间超出可用范围，请重新给时间") from None
        return text, variants, place, due

    def _base(self, job):
        return {"id": uuid.uuid4().hex, "job": job.record_id, "k": job.key,
                "n": job.name, "c": (job.chat or {}).get("kind", "wechat") if job.chat else "window",
                "source": "agent" if getattr(job, "agent_source", None) else "owner",
                "source_name": getattr(job, "agent_source", None),
                "created": time.time()}

    def change(self, args, job):
        action = args.get("action", "keep")
        if action not in ("keep", "change", "cancel"):
            raise ValueError("托付动作应为 keep、change 或 cancel")
        quote, (words, asked_at) = self._words(args, job)
        item = self.items.get(str(args.get("id") or ""))
        if item and item.get("source") == "owner" and getattr(job, "agent_source", None):
            raise ValueError("这条提醒由主人交办，需要主人直接确认修改。")
        if action == "keep" and item and item.get("state") != "asked":
            raise ValueError("这个编号已用过。修改现有提醒请用 change。")
        if action == "keep" and item and item.get("state") == "asked":
            # 好, said instead of tapped: the promise it asked about, as it was put.
            if not self.accept(item["id"]):
                raise ValueError("这件已经不用再问了")
            return self.items[item["id"]]
        if action != "keep" and (not item or item.get("state") != "held"):
            raise ValueError("这件托付已经结束，或没有这个 id")
        if action == "cancel":
            result = self.append(item, "cancel", state="cancelled", quote=quote)
        else:
            text, variants, place, due = self._spec(args, job, item, words, asked_at)
            result = self.append(item or self._base(job), action, state="held", text=text, variants=variants, due=due, place=place, quote=quote,
                                 snoozed=False, reason="", held_since=time.time(), latest_job=job.record_id, ignored_streak=0,
                                 **({"place_shown_at": None} if item and item.get("place_shown_at") is not None else {}))
            if not item and result["source"] == "owner":
                self.ladder.owner_entrusted()
        if self.offering and self.offering["id"] == result["id"]:
            self.offering = None
        return result

    # ---- asking whether to keep a promise said in this turn (the ladder's second rung) ----
    def ask(self, args, job, *, watch=False):
        """The model saw a promise in the owner's own words, or in a reply it drafted for them, and asks once at the end of its answer
        whether to keep it. Asking holds nothing: only 好 (a tap, or said) makes it a promise. A draft's promise also waits for the
        draft to be sent, where Tako can see that (`watch`: the WeChat chat it is read from); elsewhere the owner's 好 is the word."""
        if not self.ladder.may_ask():
            raise ValueError("主人说过别问，或最近连着几次没理：这次不问，照常答完就好，答复里也不要问")
        if job.asked:
            raise ValueError("一轮最多问一件，这件不问了")
        draft = bool(args.get("draft"))
        quote, (words, asked_at) = self._words(args, job, draft=draft)
        text, variants, place, due = self._spec(args, job, None, words, asked_at)
        line = " ".join(str(args.get("ask") or "").split())[:40] or ("发出去后，需要我提醒你吗？" if draft else "需要我提醒你吗？")
        for other in self.items.values():
            if other.get("state") in ("held", "asked", "waiting_sent") and (same_words(other.get("text"), text) or same_words(other.get("quote"), quote)):
                raise ValueError("这件已经记着或问过了，不用再问")
        item = self.append(self._base(job), "ask", state="asked", text=text, variants=variants, due=due, place=place, quote=quote,
                           ask=line, draft=draft, watch=bool(draft and watch), draft_chat=(job.chat or {}).get("username", "") if draft else "",
                           snoozed=False, reason="", latest_job=job.record_id, offered_text=line)
        job.asked = item["id"]
        return item

    def settle_ask(self, job, answer, draft_text):
        """The turn's answer is out: its question goes under it, unless the promise isn't in the draft it said it was in."""
        item = self.items.get(job.asked or "")
        if not item or item.get("state") != "asked":
            return None
        if not answer or (item.get("draft") and "".join(item["quote"].split()) not in "".join(str(draft_text or "").split())):
            self.append(item, "cancel", state="cancelled", reason="no_draft" if answer else "no_answer")
            return None
        return {"id": item["id"], "line": item["ask"]}

    def accept(self, identity):
        item = self.items.get(identity)
        if not item or item.get("state") != "asked":
            return False
        self.ladder.answered()
        if item.get("watch") and not item.get("sent"):
            self.append(item, "keep", state="waiting_sent", held_since=time.time())
        else:
            self.append(item, "keep", state="held", held_since=time.time())
        return True

    def asking(self, key=None):
        return [i["id"] for i in self.items.values() if i.get("state") == "asked" and (key is None or i.get("k") == key)]

    def left_unanswered(self, job):
        """At the end of the owner's next turn in that conversation a question still open was let pass: counted, never refusing."""
        for item in list(self.items.values()):
            if item.get("state") == "asked" and item.get("k") == job.key and item.get("latest_job") != job.record_id:
                self.append(item, "unanswered", state="unanswered")
                self.ladder.unanswered()

    def draft_sent(self, chat, sent):
        """The draft in that chat went out: a promise in it that the owner said 好 to is held now; asked and not yet answered, it is
        held the moment they say 好. Sent without the promise in it: nothing to keep."""
        changed = False
        for item in list(self.items.values()):
            if item.get("draft_chat") != chat or item.get("state") not in ("asked", "waiting_sent"):
                continue
            if "".join(item["quote"].split()) not in "".join(str(sent).split()):
                if item["state"] == "waiting_sent":
                    self.append(item, "cancel", state="cancelled", reason="sent_without")
                    changed = True
                continue
            if item["state"] == "waiting_sent":
                self.append(item, "keep", state="held", held_since=time.time(), sent=True)
                changed = True
            else:
                self.items[item["id"]] = {**item, "sent": True}
        return changed

    def draft_unsent(self, chat):
        for item in list(self.items.values()):
            if item.get("draft_chat") == chat and item.get("state") == "waiting_sent":
                self.append(item, "cancel", state="cancelled", reason="unsent")

    # ---- the system's Reminders and Calendar, in memory (the third rung) ----
    def sources(self, reminders, events, names):
        found = rungs.reminder_items(reminders, names, self.ladder.dismissed(), self.own_pending())
        for identity, item in found.items():
            if identity in self.outside:  # what was said about it (晚点, 没理会) stays while it is there
                found[identity] = {**item, **{k: v for k, v in self.outside[identity].items() if k not in ("text", "place")}}
            else:
                found[identity] = {**item, **self.ladder.state.get("reminder_pacing", {}).get(identity[2:], {})}
        self.outside = {**{k: v for k, v in self.outside.items() if v.get("from") != "reminders"}, **found}
        self.calendar = [e for e in events or [] if isinstance(e, dict)]
        if self.offering and self.offering["id"] not in self.items and self.offering["id"] not in self.outside:
            self.offering = None

    def from_hub(self, outlet, now=None):
        """What the hub says is worth bringing up, in memory like the system's Reminders: gone from there, gone from the hand.
        Something the owner entrusted here is the same record there, so it is carried once, as their own."""
        now = time.time() if now is None else now
        found = hubs.held_items(outlet, now, set(self.hub.twins.values()), hubs.base_of(self.hub.url))
        for identity, item in found.items():
            kept = self.outside.get(identity) or self.ladder.state.get("reminder_pacing", {}).get(identity[2:], {})
            found[identity] = {**{k: kept[k] for k in (*SYSTEM_PACING, "created", "held_since") if k in kept}, **item,
                               **({"said_day": kept["said_day"]} if "said_day" in kept and "said_day" not in item else {})}
        before = [(i["id"], i.get("due"), i.get("text")) for i in self.pending()]
        self.outside = {**{k: v for k, v in self.outside.items() if v.get("from") != "hub"}, **found}
        for local in list(self.hub.closed):  # ended somewhere else: Tako puts it down by itself
            state = self.hub.closed.pop(local)
            item = self.items.get(local)
            if item and item.get("state") == "held":
                if self.hub.engine is not None:
                    receipt = self.hub.delivery.get(local, {}).get("receipt", {})
                    if (item.get("entrust_endpoint") != self.hub.destination
                            or item.get("entrust_event", {}).get("revision") != receipt.get("revision")):
                        continue  # the owner edited it while the status was being read
                self.append(item, "done" if state == "done" else "cancel", state=state, reason="elsewhere", mirrored=True)
        if self.hub.engine is not None:
            # An undo elsewhere restores just the same confirmed twin. Never undo a local decision
            # on the strength of a stale read, or echo an observed change as a new owner command.
            opened = {row.get("id") for row in outlet["items"] if isinstance(row, dict)
                      and row.get("origin") == "entrusted" and row.get("open") is True}
            for local, remote in self.hub.twins.items():
                item = self.items.get(local)
                if (remote in opened and item and item.get("entrust_endpoint") == self.hub.destination
                        and item.get("state") != "held" and item.get("reason") == "elsewhere"):
                    self.append(item, "restored", state="held", reason="", mirrored=True)
        if self.offering and (self.get(self.offering["id"]) or {}).get("state") != "held":
            self.offering = None
        return before != [(i["id"], i.get("due"), i.get("text")) for i in self.pending()]

    def respond(self, identity, action):
        """做完了 ends the to-do. Opening it or choosing 稍后 keeps it pending."""
        item = self.get(identity)
        if action == "restore":
            if not item or identity not in {recent["id"] for recent in self.recently_put_down()}:
                return False
            due = item.get("due")
            now = time.time()
            self.append(item, "restored", state="held", due=due if due and due > now else None,
                        ignored_streak=0, deferred=0, deferred_at=now, held_since=now, reason="", place_shown_at=None)
            return True
        if not item or item.get("state") != "held":
            return False
        reason = (self.offering or {}).get("reason") if (self.offering or {}).get("id") == identity else item.get("reason") or ("due" if item.get("due") else "transition")
        if action in ("done", "cancel"):
            state = "done" if action == "done" else "cancelled"
            if self.append(item, action, state=state, reason=reason) is None:
                return False
            self.hand = bool(self.shown())
        elif action == "looked":
            # Taken to it: not ended, and not to be handed over again straight away.
            self.append(item, "looked", due=None, snoozed=True, held_since=time.time(), reason=reason,
                        deferred_at=time.time(), ignored_streak=0, place_shown_at=None)
            self.completed = False
        elif action in ("later", "today", "filled"):
            # `filled`: its draft is in the chat's input now, the owner's to send or not. Like 稍后 it stays held and is not
            # said again today; sending a line does not finish the to-do, and the hub says when it is done.
            if action == "filled" and item.get("kind") != "draft":
                return False
            back = {}
            if item.get("from") == "hub" and item.get("kind") == "ask" and action == "later":
                # Only the owner can do it, so it is not put off to another day: back in two hours, kept open in the hub.
                item = {k: v for k, v in item.items() if k != "said_day"}
                back = {"later_until": time.time() + ASK_LATER_SECONDS}
            elif item.get("from") == "hub":
                item = {**item, "said_day": datetime.datetime.fromtimestamp(time.time(), ZONE).date().isoformat()}
            self.append(item, action, due=None, snoozed=True, held_since=time.time(), reason=reason,
                        deferred=int(item.get("deferred", 0)) + 1, deferred_at=time.time(), ignored_streak=0, place_shown_at=None, **back)
            self.completed = False
        elif action == "put_away":
            # 收起: this card, as it reads now, is not brought up again; it stays open in the hub and in the list, and comes up
            # again only once the hub says something new about it. Nothing is sent to the hub: it is not an answer.
            if item.get("from") != "hub" or item.get("kind") != "ask":
                return False
            self.append(item, "put_away", reason=reason, put_away=hubs.card_mark(item), deferred_at=time.time(), ignored_streak=0)
            self.completed = False
        elif action == "ignored":
            if reason == "due":
                return False
            self.append(item, "ignored", reason=reason, deferred=int(item.get("deferred", 0)) + 1, deferred_at=time.time(),
                        ignored_streak=int(item.get("ignored_streak", 0)) + 1)
        else:
            return False
        if (self.offering or {}).get("id") == identity:
            self.offering = None
        return True

    def withdraw(self, identity):
        """Taken from the hand without an answer: the press that puts a draft in is already under way."""
        if (self.offering or {}).get("id") == identity:
            self.offering = None

    def put_back(self, identity, action=""):
        """A draft that was looked into, or pressed and did not go in: nothing was answered, so it may come up again the next
        time that chat is opened, today included."""
        item = self.outside.get(identity)
        if not item or item.get("state") != "held":
            return False
        if action:
            self._measure(item, action, item.get("reason", ""))
        self.outside[identity] = {k: v for k, v in item.items() if k not in ("said_day", "place_shown_at")}
        self._save_reminder_pacing(self.outside[identity])
        self.withdraw(identity)
        return True

    def tick(self, context, now=None):
        now = time.time() if now is None else now
        matched = set(context.get("matched") or [])
        stale = set(context.get("stale") or [])  # drafts written before that chat last moved: the hub judges those again
        self.visited.intersection_update(matched)
        muted = bool(context.get("muted"))
        quiet = bool(context.get("fullscreen")) or muted
        # Stuck to a window it keeps to that window: what is timed, in place, and what concerns that window (native only matches there). Everything else waits for the desktop;
        # peeling it off is itself such an occasion.
        attached = bool(context.get("attached"))
        back = bool(context.get("returned") or context.get("peeled"))
        away = bool(context.get("away"))
        pending = self.pending()
        today = datetime.datetime.fromtimestamp(now, ZONE).date().isoformat()
        cap = 3 if self.ladder.state.get("fewer_deliveries") else 6
        ordinary_allowed = self.ladder.state.get("quiet_day") != today and self.daily.get(today, 0) < cap
        # From the hub a thing is brought up once a day at most; put off, it is not brought up again that day.
        fresh = lambda i: i.get("from") != "hub" or i.get("said_day") != today
        due = sorted((i for i in pending if i.get("due") is not None and i["due"] <= now and fresh(i)), key=lambda i: i["due"])
        blocked = bool(context.get("busy") or quiet or away)
        if self.offering:
            offer = self.offering
            item = self.get(offer["id"])
            if item and item.get("due") is not None and item["due"] <= now:
                offer["reason"] = "due"  # A promise already shown before a meeting can reach its own time while still out.
            if item and item.get("state") == "held" and offer["reason"] == "place":
                self._observe_place_offer(item, offer, context, now)
                item = self.get(offer["id"])
            # A competing match alone must not replace the thing already out.
            # Native reports which matches actually left the scene; an empty
            # scene also withdraws it for callers without that transition data.
            left = offer["reason"] == "place" and (offer["id"] in (context.get("departed") or []) or not matched)
            if context.get("typing"):
                offer.setdefault("typing_since", now)
            else:
                offer.pop("typing_since", None)
            typing_long = now - offer.get("typing_since", now) >= 10
            if typing_long or blocked or left or not item or item.get("state") != "held" or (offer.get("soft") and due) or offer["id"] in stale:
                if typing_long and offer.get("soft"):
                    self.visited.add(offer["id"])
                self.offering = None
            elif offer.get("soft"):
                if context.get("hovered") or offer.get("touched") or (not context.get("typing") and now - offer["since"] >= 1.5):
                    self._deliver(item, offer["reason"], offer["line"], today, now, touched=bool(offer.get("touched") or context.get("hovered")))
            elif context.get("hovered"):
                offer["since"] = now  # Passing the pointer over it is attention, never an ignore.
            elif offer["reason"] != "due" and now - offer["since"] >= 60 and not offer.get("counted"):
                # Ignoring is counted once per visit, but never dismisses a visible bubble.
                self.append(item, "ignored", reason=offer["reason"], ignored_streak=int(item.get("ignored_streak", 0)) + 1,
                            deferred=int(item.get("deferred", 0)) + 1, deferred_at=now)
                offer["counted"] = True
        if not self.offering and not blocked and (not due or not context.get("typing")):
            candidates, reason, line = due, "due", None
            # Put off with 稍后 for a while, or put away (收起) until the hub changes it: not brought up by itself until then.
            waiting = lambda i: now < float(i.get("later_until") or 0) or (i.get("put_away") is not None and i.get("put_away") == hubs.card_mark(i))
            ordinary = [i for i in self.pending() if int(i.get("ignored_streak", 0)) < 3 and fresh(i) and i["id"] not in stale and not waiting(i)] if not due and ordinary_allowed else []
            if self.ladder.state.get("hub_deliveries", {}).get(today, 0) >= HUB_DAILY:
                ordinary = [i for i in ordinary if i.get("from") != "hub"]
            # A draft is for that person's chat only: a meeting with them is no place to put it.
            if not candidates and ordinary and not context.get("typing") and (meeting := rungs.meeting_line(self.calendar, [i for i in ordinary if i.get("kind") != "draft"], now, self.meetings_said)):
                key, item, line = meeting
                self.meetings_said.add(key)
                candidates, reason = [item], "meeting"
            if not candidates and ordinary:
                eligible = lambda i: now >= i.get("deferred_at", 0) + wait_after(i.get("deferred", 0))
                place_waiting = {i["id"] for i in ordinary if i["id"] in matched and i.get("place_shown_at") is not None
                                 and now < i["place_shown_at"] + PLACE_REPEAT_SECONDS}
                candidates = [i for i in ordinary if i.get("due") is None and i["id"] in matched
                              and i["id"] not in self.visited and i["id"] not in place_waiting and eligible(i)]
                reason = "place"
                if not candidates and not attached and (back or self.completed):
                    candidates = [i for i in ordinary if i.get("due") is None and (not i.get("from") or i.get("kind") in ("plain", "stalled", "ask")) and i["id"] not in place_waiting
                                  and (not i.get("place") or i.get("snoozed") or now - i["created"] >= PLACE_WAIT_SECONDS)
                                  and now - i.get("held_since", i["created"]) > 2
                                  and eligible(i)
                                  and (back or i.get("latest_job", i.get("job")) != self.completed)]
                    reason = "transition"
            if candidates:
                item = candidates[0]
                variants = item.get("variants") or []
                repeat = int(item.get("deferred", 0))
                if item.get("from") == "hub" and reason != "meeting":
                    chat = (item.get("place") or {}).get("chat")
                    if reason == "place":  # the one with its words already written comes first, by itself; the rest are said together after
                        item = next((i for i in candidates if i.get("kind") == "draft"), item)
                    together = [i for i in ordinary if i.get("from") == "hub" and i.get("kind") != "draft" and (i.get("place") or {}).get("chat") == chat] if reason == "place" and chat and item.get("kind") != "draft" else [item]
                    line = hubs.line(item, reason, len(together))
                    for other in together:  # said together: the others wait in the list, not in a bubble each
                        if other["id"] != item["id"]:
                            self.append(other, "offered", reason=reason, said_day=today)
                elif line is None:
                    line = variants[min(repeat - 1, len(variants) - 1)] if repeat and variants else item["text"]
                    if reason == "place" and (item.get("place") or {}).get("chat"):
                        line = with_age(line, item.get("created", now), now)
                soft = reason in ("place", "transition") and (context.get("typing") or context.get("arriving"))
                if soft:
                    self.offering = {"id": item["id"], "reason": reason, "since": now, "soft": True, "line": line}
                    if context.get("typing"):
                        self.offering["typing_since"] = now
                else:
                    self._deliver(item, reason, line, today, now)
        if not context.get("busy"):
            self.completed = False  # A job that ended while another, or its answer in the bubble, still had the floor stays an occasion for after.
        self.hand = bool(self.shown())  # Quiet keeps the count, never the private words held out.
        # A small group with the person in it, or the group of the thing's project: the count only, never a bubble (a big group: nothing).
        near = {i["id"] for i in self.pending() if i["id"] in set(context.get("near") or [])} - matched
        nudge = bool(near - self.nudged) and not self.offering and not blocked
        self.nudged = near if nudge else self.nudged & near
        offer = None
        if self.offering:
            item = self.get(self.offering["id"])
            place = item.get("place") or {}
            soft = self.offering.get("soft", False)
            label = place.get("chat") or self.offering.get("line", "")
            offer = {k: self.offering[k] for k in ("id", "reason", "since")}
            if item.get("kind") == "stalled":
                offer["choice"] = "stalled"  # 今天做 / 改天 / 不做了, instead of 做完了 / 稍后
            elif item.get("kind") == "ask":
                offer["choice"] = "ask"      # its one action (if any) and 打开, instead of 做完了 / 稍后: it ends when the hub says so
                offer["action"] = (item.get("act") or {}).get("label", "")
            elif item.get("kind") == "draft":
                offer["choice"] = "draft"    # 填入 / 稍后, instead of 做完了 / 稍后: its words go into that chat's input, and the hub says when it is done
                offer["action"] = "填入"
            offer.update(soft=soft, text=label[:14] if soft else item.get("offered_text", item["text"]),
                         key=item.get("k", "desktop"), repeat=item.get("deferred", 0))
        return {"holding": self.hand, "count": len(self.shown()), "offer": offer, **({"nudge": True} if nudge else {})}

    def _deliver(self, item, reason, line, today, now, *, touched=False):
        if reason != "due":
            self.daily = {today: self.daily.get(today, 0) + 1}
            self.ladder.state["deliveries"] = self.daily
            if item.get("from") == "hub":
                self.ladder.state["hub_deliveries"] = {today: self.ladder.state.get("hub_deliveries", {}).get(today, 0) + 1}
            self.ladder._save()
        self.append(item, "offered", reason=reason, offered_text=line, **({"said_day": today} if item.get("from") == "hub" else {}))
        self.ladder.first_offered(item["id"])
        self.visited.add(item["id"])
        self.offering = {"id": item["id"], "reason": reason, "since": now, "touched": touched}

    def later_line(self, identity, action="later"):
        item = self.get(identity) or {}
        if action == "today":
            return "好，今天做。"
        if item.get("from") == "hub" and item.get("kind") == "ask" and action == "later":
            return "好，两小时后再提醒你。"
        if item.get("from") == "hub":  # once a day at most: put off, it comes back another day
            return "好，改天再说。" if item.get("kind") in ("day", "stalled") else "好，今天不再提。"
        return later_line(wait_after(int(item.get("deferred", 0))))

    def memory(self, *, full=False):
        return records.entrusted_memory(self.items, limit=None if full else 12000)

    def recently_put_down(self):
        ended = [i for i in self.items.values() if i.get("source") == "owner"
                 and i.get("state") in ("done", "cancelled") and i.get("action") in ("done", "cancel")
                 and i.get("reason") not in ("no_answer", "no_draft", "unsent")]
        return sorted(ended, key=lambda i: i["at"], reverse=True)[:3]

    def native_state(self):
        """What the app compares and shows, in the panel's order: what has a time first (soonest first), then what waits for a person
        or a place (the oldest first). Reminders' words reach the app only for its local comparison and the owner's own panel."""
        pending = self.pending()
        timed = sorted((i for i in pending if i.get("due") is not None), key=lambda i: i["due"])
        rest = sorted((i for i in pending if i.get("due") is None), key=lambda i: i.get("created", 0))
        wake = rungs.next_meeting_moment(self.calendar, time.time()) if any((i.get("place") or {}).get("chat") for i in pending) else None
        return {"revision": self.revision, "wake": wake,
                "recently_put_down": [{k: i[k] for k in ("id", "text")} for i in self.recently_put_down()],
                "items": [{**{k: i.get(k) for k in ("id", "due", "place", "text", "created", "ignored_streak")}, **({"from": i["from"]} if i.get("from") else {}),
                           **({"quiet": True} if i.get("from") == "hub" and not i.get("own") else {}),
                           **({"place": {**(i.get("place") or {}), "project": i["project"]}} if i.get("project") else {}),
                           "due_display": display_time(i["due"]) if i.get("due") is not None else ""} for i in [*timed, *rest]]}
