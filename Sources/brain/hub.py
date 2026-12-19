"""The owner's hub: where their to-dos live when they have one (the ontology engine's reminders door).

Tako is the hand, not the book. With a local memory service or a legacy `ontology_source` configured, what the
owner entrusts goes there at once as one record, what is worth bringing up comes from there, and what the owner answers
goes back to that same record. Without one, the same things stay in Tako's own records, as before.

Nothing here decides a moment or calls a model. Undelivered edits wait in separate local outboxes for the memory
service and the legacy reminders door. They are retried in order at their original destination.
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import tempfile
import threading
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import records
from settings import ZONE

LEGACY_PATH = "/api/ontology/reminders"
LEGACY_OUTBOX = "hub-outbox.json"
MEMORY_OUTBOX = "hub-outbox-memory.json"
TIMEOUT = 20   # a write to the hub can take several seconds under load; a repeat is the same record
LATE = 1800          # a clock time missed by more than this (Tako was not running) is no longer rung as "now"
# `filled`: the draft the hub wrote went into the chat's input. The to-do is not done by that (the hub says when it is): not again today.
RESPONSES = {"done": "done", "cancel": "dropped", "later": "later", "today": "later", "filled": "later", "ignored": "ignored"}
DRAFT_CHARS = 600    # a message written for the owner to send is short; a longer one is not carried as a draft
DRAFT_PEEK = 22      # how much of it the bubble shows under the reason: one line of the card


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def endpoint(url):
    """The reminders door beside an explicit loopback ontology endpoint, or None."""
    try:
        parts = urlsplit(url)
    except (TypeError, ValueError):
        return None
    if (parts.scheme not in ("http", "https") or parts.hostname not in ("127.0.0.1", "::1")
            or parts.username is not None or parts.password is not None or parts.query or parts.fragment
            or parts.path.rstrip("/") not in ("", "/api/ontology")):
        return None
    return parts._replace(path=LEGACY_PATH).geturl()


def entrust_packet(item, *, revision=None, event_id=None):
    """Capture just the owner's business edit, before a local offer or snooze changes its display."""
    body = {"op": "entrust", "request_id": "tako:" + item["id"], "text": item["text"],
            "at": item["at"] if revision is not None else (item.get("created") or time.time())}
    if item.get("due") is not None:
        body["due"] = datetime.datetime.fromtimestamp(item["due"], ZONE).isoformat(timespec="seconds")
    if chat := (item.get("place") or {}).get("chat"):
        body["people"] = [chat]
    if item.get("quote"):
        body["quote"] = str(item["quote"])[:2000]
    if revision is not None:
        body.update(entrust_version=1, revision=revision, event_id=event_id)
        body.setdefault("due", None)
        body.setdefault("people", [])
    return body


class Hub:
    def __init__(self, url, root, *, items=None, engine=None):
        self.engine = engine
        self.url = engine.url if engine is not None else endpoint(url) if url else None
        # This local key also scopes historical receipts, closes and recovered revisions.
        instance = getattr(engine, "instance", None)
        self.destination = self.url + "#instance=" + instance if self.url and instance else self.url
        # Older clients send every entry in hub-outbox.json without checking _endpoint.
        # A memory request must stay out of that file even without an instance binding.
        self.path = Path(root) / (MEMORY_OUTBOX if engine is not None else LEGACY_OUTBOX)
        self.twins = {}      # Tako's id of something the owner entrusted here -> the hub's id of that same record
        self.closed = {}     # confirmed terminal state of a twin, consumed by Entrusted.from_hub
        self.lock = threading.Lock()  # the outbox is filled on the Companion loop and emptied on a worker thread
        self.exchange_lock = threading.Lock()
        if self.destination and items is None:
            items = records.entrusted().values()
        items = tuple(items or ())
        self.bindings = {item["id"]: set(item.get("entrust_delivery", {})) for item in items}
        for item in items:
            if target := item.get("entrust_endpoint"):
                self.bindings[item["id"]].add(target)
        self.delivery = {item["id"]: item.get("entrust_delivery", {}).get(self.destination, {}) for item in items}
        self.twins.update({identity: info["receipt"]["id"] for identity, info in self.delivery.items()
                           if info.get("receipt")})
        self.delivered = {}
        try:
            self.outbox = [b for b in json.loads(self.path.read_text()) if isinstance(b, dict)] if self.destination else []
        except (OSError, TypeError, ValueError):
            self.outbox = []
        for packet in self.outbox:
            if (local := self._local(packet)) and (target := packet.get("_endpoint")):
                self.bindings.setdefault(local, set()).add(target)
        if self.enabled:
            self._restore_closes(items)

    def _restore_closes(self, items):
        """Recover only a locally recorded, endpoint-bound close. Never replay a bare done."""
        original = list(self.outbox)
        for item in items:
            close = item.get("hub_close")
            action = item.get("action")
            if (not isinstance(close, dict) or close.get("_endpoint") != self.destination
                    or item.get("source") != "owner" or item.get("from")
                    or (action, item.get("state")) not in (("done", "done"), ("cancel", "cancelled"))
                    or not isinstance(close.get("occasion"), dict) or not isinstance(item.get("at"), (int, float))):
                continue
            reason = close["occasion"].get("reason")
            if not isinstance(reason, str) or close != self.response_packet(item, action, reason, item["at"]):
                continue
            identity = item["id"]
            info = self.delivery.get(identity, {})
            # A failed rename when removing an acknowledged packet can leave a stale disk copy.
            if info.get("closed_request") == close["request_id"]:
                self.outbox = [p for p in self.outbox if p != close]
                continue
            receipt = info.get("receipt") or {}
            event = item.get("entrust_event")
            if isinstance(event, dict) and type(event.get("revision")) is int and event["revision"] > receipt.get("revision", 0):
                self.entrusted(item)  # restore earlier missing edits before their close
            if not any(p.get("request_id") == close["request_id"] and self._target(p) == self.destination
                       for p in self.outbox):
                self.outbox.append(dict(close))
        if self.outbox != original:
            self._save()

    @property
    def enabled(self):
        return self.destination is not None

    def _save(self):
        return self._write(self.path, self.outbox)

    @staticmethod
    def _write(path, packets):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".hub-", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(packets, stream, ensure_ascii=False)
            temporary.replace(path)
            return True
        except OSError:
            if temporary is not None:
                with contextlib.suppress(OSError):
                    temporary.unlink()
            return False

    def _open(self, body=None):
        if self.engine is not None:
            return self.engine.reminder(body, timeout=TIMEOUT)
        request = Request(self.url, data=None if body is None else json.dumps(body, ensure_ascii=False).encode(),
                          method="GET" if body is None else "POST", headers={"Content-Type": "application/json"})
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=TIMEOUT) as response:
            return json.load(response)

    # ---- what Tako hands in (called on the Companion loop: only queues) ----
    def entrusted(self, item, *, fresh=False):
        """Something the owner entrusted in their own words: one record there, keyed by Tako's id so a repeat is the same one."""
        if not self.enabled or item.get("source") != "owner":
            return
        event = item.get("entrust_event")
        identity = item["id"]
        if (("entrust_endpoint" in item or getattr(self.engine, "instance", None))
                and item.get("entrust_endpoint") != self.destination):
            return
        if self.engine is not None and (not event or not event.get("quote") or item.get("draft")):
            return
        with self.lock:
            candidates = self.bindings.get(identity)
            if candidates and self.destination not in candidates:
                if not fresh or item.get("entrust_endpoint") != self.destination:
                    return
            if not candidates or self.destination not in candidates:
                # A pre-upgrade item without an endpoint cannot safely be attributed
                # on a background sync. A new item or its local edit history can.
                if not fresh and (not event or self.engine is not None):
                    return
                records.entrust_delivery(identity, self.destination)
                self.bindings.setdefault(identity, set()).add(self.destination)
            if not event:
                packet = {**entrust_packet(item), "_endpoint": self.destination}
                if packet in self.outbox:
                    return
                self.outbox.append(packet)
            else:
                receipt = self.delivery.get(identity, {}).get("receipt") or {}
                known = receipt.get("revision", 0)
                waiting = {packet["revision"] for packet in self.outbox if packet.get("event_id")
                           and packet.get("request_id") == event["request_id"]
                           and self._target(packet) == self.destination}
                history = item.get("entrust_events") or [event]
                history = [packet for packet in history if packet.get("request_id") == "tako:" + item["id"]
                           and packet.get("entrust_version") == 1 and packet.get("op") == "entrust"
                           and type(packet.get("revision")) is int and packet["revision"] > 0
                           and packet.get("event_id") and packet.get("quote")]
                pending = [packet for packet in history if packet["revision"] > known] or history[-1:]
                additions = [{**packet, "_endpoint": self.destination} for packet in pending
                             if packet["revision"] not in waiting]
                if not additions:
                    return
                # Recovered edits precede pending edits or responses for the same task.
                for packet in additions:
                    revision = packet["revision"]
                    position = next((i for i, queued in enumerate(self.outbox)
                                     if self._local(queued) == item["id"] and self._target(queued) == self.destination
                                     and (queued["op"] == "respond" or queued.get("revision", 0) > revision)),
                                    len(self.outbox))
                    self.outbox.insert(position, packet)
            self._save()

    def responded(self, item, action, reason, now):
        return self.queue_response(self.response_packet(item, action, reason, now))

    def response_packet(self, item, action, reason, now):
        """What the owner did when it came up, with why it came up."""
        if not self.enabled or action not in RESPONSES:
            return
        if item.get("from") != "hub" and item.get("source") != "owner":
            return
        target = item.get("entrust_endpoint")
        if "entrust_endpoint" not in item and not getattr(self.engine, "instance", None):
            target = self._known_endpoint(item["id"])
        if self.engine is not None and item.get("from") != "hub" and (
                not target or target not in self.bindings.get(item["id"], ())):
            return  # A local-only draft or an unbound historical item has no central twin.
        response = RESPONSES[action]
        # Put off something that has a day or has stood still: that is "another day", not "in a while".
        if action == "later" and item.get("kind") in ("day", "stalled"):
            response = "another_day"
        occasion = {"type": {"due": "time", "place": "person", "meeting": "person"}.get(reason, "state"), "reason": reason}
        body = {"op": "respond", "request_id": f"tako:{item['id']}:{action}:{int(now * 1000)}", "response": response,
                "at": now, "occasion": occasion}
        if item.get("from") == "hub":
            body.update(id=item["hub"], _endpoint=self.destination)
        else:
            body.update(local=item["id"], _endpoint=target)
        return body

    def _append_elsewhere(self, path, body):
        """The other queue may have pending edits. Never replace it if it cannot be read."""
        try:
            waiting = json.loads(path.read_text())
        except FileNotFoundError:
            waiting = []
        except (OSError, ValueError):
            return False
        return isinstance(waiting, list) and self._write(path, [*waiting, body])

    def queue_response(self, body):
        if body:
            with self.lock:
                # A local promise can be answered after switching services. Its response
                # still belongs to the queue of the original destination.
                target = body.get("_endpoint")
                if isinstance(target, str) and target and target != self.destination:
                    name = LEGACY_OUTBOX if target.endswith(LEGACY_PATH) else MEMORY_OUTBOX
                    if name != self.path.name:
                        return self._append_elsewhere(self.path.with_name(name), body)
                self.outbox.append(body)
                if self._save():
                    return True
                if not body.get("local") and body["response"] in ("done", "dropped"):
                    self.outbox.pop()  # the hub-only card stays open; a later retry must not send two closes
        return False

    # ---- the wire (blocking: run in a thread) ----
    def _pending(self):
        with self.lock:
            return list(self.outbox)

    @staticmethod
    def _local(body):
        if body.get("op") == "entrust":
            request = body.get("request_id", "")
            return request[5:] if request.startswith("tako:") else None
        return body.get("local")

    def _known_endpoint(self, local):
        options = self.bindings.get(local, ())
        return next(iter(options)) if len(options) == 1 else None

    def _target(self, packet):
        if self.engine is not None:
            return packet.get("_endpoint")  # Never adopt an unbound legacy queue.
        return packet.get("_endpoint") or self._known_endpoint(self._local(packet))

    @staticmethod
    def _supports_entrust(outlet):
        return isinstance(outlet, dict) and type(outlet.get("entrust_version")) is int and outlet["entrust_version"] == 1

    def _wire(self, packet, modern):
        body = {k: v for k, v in packet.items() if not k.startswith("_")}
        if packet.get("op") != "entrust":
            return body
        if self.engine is not None and (not modern or packet.get("entrust_version") != 1
                                        or not packet.get("event_id") or not packet.get("quote")):
            return None
        local = self._local(packet)
        delivery = self.delivery.setdefault(local, {})
        if "event_id" in packet:
            mode = delivery.get("mode")
            if mode is None:
                # A lost reply cannot tell us which wire was accepted.
                if packet["revision"] != 1:
                    self._conflict(packet, "unverified_history")
                    return None
                mode = "v1" if modern else "legacy"
                records.entrust_delivery(local, self.destination, mode=mode)
                delivery["mode"] = mode
            if mode == "v1":
                return body if modern else None
            for field in ("entrust_version", "revision", "event_id"):
                body.pop(field)
        receipt = delivery.get("receipt")
        if receipt and ((receipt.get("due") and body.get("due") is None)
                        or receipt.get("people", []) != body.get("people", [])):
            self._conflict(packet, "legacy_fields")
            return None
        if body.get("due") is None:
            body.pop("due", None)
        if body.get("people") == []:
            body.pop("people", None)
        return body

    def _remove(self, packet):
        with self.lock:
            self.outbox.remove(packet)
            self._save()

    def _conflict(self, packet, status):
        with self.lock:
            packet["_conflict"] = status
            self._save()

    def _deliver(self, packet, modern):
        local = self._local(packet)
        if "_conflict" in packet:
            return False
        body = self._wire(packet, modern)
        if body is None:
            return False
        if body.pop("local", None) is not None:
            if local not in self.twins:
                return False
            body["id"] = self.twins[local]
        try:
            reply = self._open(body)
        except HTTPError as error:
            status = error.code
            error.close()
            if status >= 500 or status in (408, 429):
                raise
            self._conflict(packet, status)
            return False
        except OSError as error:
            if self.engine is None or getattr(error, "retryable", True):
                raise
            if getattr(error, "denied", False):
                return False  # Current scope is read-only. Leave this edit and its successors in order.
            self._conflict(packet, "rejected")
            return False
        if body["op"] == "respond":
            if (not isinstance(reply, dict) or reply.get("id") != body["id"]
                    or reply.get("response") != body["response"] or type(reply.get("open")) is not bool
                    or (body["response"] in ("done", "dropped") and reply["open"])):
                raise ValueError("Invalid response acknowledgement")
            if local and body["response"] in ("done", "dropped"):
                records.entrust_delivery(local, self.destination, closed_request=body["request_id"])
        if body["op"] == "entrust":
            item = reply.get("item") if isinstance(reply, dict) else None
            item_id = item.get("id") if isinstance(item, dict) else None
            if (not isinstance(item_id, str) or not item_id.strip()
                    or (local in self.twins and self.twins[local] != item_id)):
                raise ValueError("Mismatched entrust identity")
            if body.get("entrust_version") == 1 and (
                not self._supports_entrust(reply) or type(reply.get("revision")) is not int
                or reply["revision"] != body["revision"] or reply.get("event_id") != body["event_id"]
                or type(item.get("open")) is not bool
            ):
                raise ValueError("Invalid entrust acknowledgement")
            delivery = self.delivery.setdefault(local, {})
            old = delivery.get("receipt") or {}
            revision = packet.get("revision", 0)
            if revision >= old.get("revision", 0):
                receipt = {"id": item_id, "revision": revision, "due": packet.get("due"),
                           "people": packet.get("people", [])}
                if receipt != old:
                    records.entrust_delivery(local, self.destination, receipt=receipt)
                    delivery["receipt"] = receipt
            self.twins[local] = item_id
            if item.get("open") is False:
                self.closed[local] = "done"
            elif item.get("open") is True:
                self.closed.pop(local, None)
            self.delivered[local] = packet.get("event_id")
        self._remove(packet)
        return True

    def _check_missing(self, held, outlet):
        """An omitted reminder can also mean less access. Only the exact action's status ends a local promise."""
        listed = {i.get("id") for i in outlet["items"] if isinstance(i, dict)}
        for item in held:
            local = item["id"]
            remote = self.twins.get(local)
            event = item.get("entrust_event", {})
            receipt = self.delivery.get(local, {}).get("receipt", {})
            if (not remote or remote in listed or item.get("entrust_endpoint") != self.destination
                    or receipt.get("id") != remote or receipt.get("revision") != event.get("revision")):
                continue
            try:
                # The resolved display id may differ. Keep the original identifier from the receipt.
                row = self.engine.call("show", {"id": remote}, timeout=1).get("item")
            except OSError:
                continue
            if isinstance(row, dict) and row.get("kind") == "action":
                status = row.get("status")
                if status in ("completed", "cancelled", "superseded"):
                    self.closed[local] = "done" if status == "completed" else status

    def exchange(self, held=()):
        """Verify the wire and deliver edits in order for each promise. A refused edit parks only its own promise."""
        if not self.enabled:
            return None
        with self.exchange_lock:
            for item in held:
                event_id = item.get("entrust_event", {}).get("event_id")
                if (item["id"] not in self.twins or item["id"] not in self.delivered
                        or self.delivered[item["id"]] != event_id):
                    self.entrusted(item)
            try:
                outlet = self._open()
                if not isinstance(outlet, dict) or not isinstance(outlet.get("items"), list):
                    return None
                modern = self._supports_entrust(outlet)
                if (self.engine is not None or "entrust_version" in outlet) and not modern:
                    return None
                blocked = {}
                changed = False
                for packet in self._pending():
                    if self._target(packet) != self.destination:
                        continue
                    local = self._local(packet)
                    if local in blocked and not (blocked[local] == "legacy_fields"
                                                 and packet.get("response") in ("done", "dropped")):
                        continue
                    if self._deliver(packet, modern):
                        changed = True
                    elif local is not None and (packet["op"] == "entrust" or local in self.twins):
                        blocked[local] = packet.get("_conflict")
                if changed:
                    outlet = self._open()
                if self.engine is not None:
                    if not self._supports_entrust(outlet) or not isinstance(outlet.get("items"), list):
                        return None
                    self.closed.clear()
                    self._check_missing(held, outlet)
            except (OSError, ValueError, HTTPException):
                return None
        return outlet if isinstance(outlet, dict) and isinstance(outlet.get("items"), list) else None


def card_mark(item):
    """What a card handed over says now (its title, why, its action): 收起 holds until this changes."""
    act = item.get("act") or {}
    words = "\n".join([str(item.get("text") or ""), str(item.get("why") or ""), str(act.get("label") or ""), str(act.get("url") or act.get("command") or "")])
    return hashlib.sha256(words.encode()).hexdigest()[:16]


def _link(entry, base):
    """The hub's page for a thing: a web address, its own when it is given relative to itself; anything else is no link."""
    link = str(entry.get("link") or "")
    if base and link.startswith("/"):
        link = base + link
    return link if link.startswith(("https://", "http://")) else ""


def _draft(entry, names):
    """A message the hub wrote for the owner to send to the person this to-do waits for: who, the words, and when it was
    written. Only for someone the to-do's own occasion names; anything else is not a draft, and the to-do is carried without one."""
    draft = entry.get("draft")
    if not isinstance(draft, dict) or not isinstance(draft.get("body"), str):
        return None
    to, body = str(draft.get("to") or "").strip(), draft["body"].strip()
    if not body or len(body) > DRAFT_CHARS or to not in names:
        return None
    try:
        at = datetime.datetime.fromisoformat(str(draft.get("at")).replace("Z", "+00:00"))
        at = (at if at.tzinfo else at.replace(tzinfo=ZONE)).timestamp()
    except ValueError:
        at = None
    return {"to": to, "body": body, "at": at}


def _ask(entry, base):
    """What the hub hands over because only the owner can do it: why, the one thing to do, and where the detail is."""
    # `act`, not `action`: an item's `action` is the last thing done with it.
    item = {"kind": "ask", "link": _link(entry, base)}
    action = entry.get("action")
    if isinstance(action, dict) and str(action.get("label") or "").strip():
        if str(action.get("url") or "").startswith(("https://", "http://")):
            item["act"] = {"label": str(action["label"])[:8], "url": str(action["url"])}
        elif isinstance(action.get("command"), str) and action["command"].strip() and "\n" not in action["command"]:
            item["act"] = {"label": str(action["label"])[:8], "command": action["command"].strip()[:300]}
    return item


def base_of(url):
    """The hub's own address (scheme, host, port), for the links it hands out relative to itself."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return ""
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme in ("http", "https") and parts.netloc else ""


def held_items(outlet, now, twins=(), base=""):
    """The hub's open things as things in the hand: a clock time rings, a person waits for their chat, a day reached or
    something that stood still waits for a free moment. Only the one that stood still longest is carried."""
    today = datetime.datetime.fromtimestamp(now, ZONE).date()
    found, stalled = {}, None
    for entry in outlet.get("items") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or entry.get("open") is False:
            continue
        if entry.get("snoozed_until") or entry["id"] in twins:
            continue
        # Whether a to-do is worth saying out loud is the hub's judgment, not the hand's: it marks those (`speak`).
        # Unmarked, only what the owner entrusted themselves is carried; the rest stays in the hub's own list.
        if entry.get("origin") != "entrusted" and entry.get("speak") is not True:
            continue
        item = {"id": "h:" + entry["id"], "hub": entry["id"], "from": "hub", "state": "held", "k": "desktop",
                "text": " ".join(str(entry.get("title") or "").split()), "due": None, "created": now, "held_since": now,
                "why": str(entry.get("reason") or ""), "kind": "plain" if entry.get("origin") == "entrusted" else "",
                "own": entry.get("origin") == "entrusted"}
        if not item["text"]:
            continue
        if entry.get("origin") == "handoff":   # only the owner can do it: said with why, one thing to do, and its card
            item.update(_ask(entry, base))
            found[item["id"]] = item
            continue
        project = entry.get("project")
        if isinstance(project, dict) and project.get("name"):  # the names a group chat about it would carry
            item["project"] = "\n".join(dict.fromkeys(str(n).strip() for n in (project["name"], *(project.get("aliases") or [])) if len(str(n).strip()) >= 2))
        last = entry.get("last_response") or {}
        try:
            if datetime.datetime.fromisoformat(str(last.get("at"))).astimezone(ZONE).date() == today:
                item["said_day"] = today.isoformat()  # answered today on any device: not again today
        except ValueError:
            pass
        for occasion in entry.get("occasions") or []:
            kind = occasion.get("type") if isinstance(occasion, dict) else None
            if kind == "time" and isinstance(occasion.get("at"), str):
                at = occasion["at"]
                try:
                    if len(at) > 10:
                        stamp = datetime.datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
                        if stamp > now - LATE:
                            item["due"] = stamp
                        else:
                            item["kind"] = "day"
                    elif datetime.date.fromisoformat(at) <= today:
                        item["kind"] = "day"
                except ValueError:
                    continue
            elif kind == "person" and "place" not in item:
                people = [p for p in occasion.get("people") or [] if isinstance(p, dict) and p.get("name")]
                names = list(dict.fromkeys(str(n).strip() for p in people for n in (p["name"], *(p.get("aliases") or [])) if str(n).strip()))
                if names:
                    item["place"] = {"chat": names[0], "names": "\n".join(names)}
                    if occasion.get("why") == "waiting" and isinstance(occasion.get("days"), int):
                        item["waiting"] = occasion["days"]
            elif kind == "state" and occasion.get("state") == "stalled" and isinstance(occasion.get("days"), int):
                item["stalled"] = occasion["days"]
        # Written for that person already: offered in their chat and nowhere else, with the words ready to go into its input.
        if "place" in item and item["due"] is None and (draft := _draft(entry, item["place"]["names"].split("\n"))):
            item.update(kind="draft", draft=draft, link=_link(entry, base), place={**item["place"], "chat": draft["to"]})
        if item["due"] is None and "place" not in item and not item["kind"]:
            if "stalled" not in item:
                continue  # a day not reached yet, and nobody to see about it: not for today
            item["kind"] = "stalled"
            if stalled is None or item["stalled"] > stalled["stalled"]:
                stalled = item
            continue
        found[item["id"]] = item
    if stalled:
        found[stalled["id"]] = stalled
    return found


def line(item, reason, siblings=1):
    """What the bubble says for something from the hub, with the reason it is being said now."""
    text = item["text"]
    chat = (item.get("place") or {}).get("chat")
    # The card holds two short lines: the reason first, in a few words, then the thing itself.
    if reason == "due":
        return f"到点了：{text}"
    if item.get("kind") == "draft" and reason == "place" and chat:   # why now, then how the message written for them begins
        body = " ".join(item["draft"]["body"].split())
        peek = body if len(body) <= DRAFT_PEEK else body[:DRAFT_PEEK - 1].rstrip(" ，。、；：？！,.;:?!") + "…"
        return f"等{chat} {item['waiting']} 天了\n{peek}" if item.get("waiting") else f"给{chat}拟了一句\n{peek}"
    if reason in ("place", "meeting") and chat:
        if siblings > 1:
            return f"打开了{chat}的聊天，有 {siblings} 件：{text}"
        if item.get("waiting") is not None:
            return f"等{chat} {item['waiting']} 天了：{text}"
        return f"打开了{chat}的聊天：{text}"
    if item.get("kind") == "ask":   # two lines: why it needs the owner, then the thing itself
        return f"{item['why']}\n{text}" if item.get("why") else text
    if item.get("kind") == "stalled":
        return f"停了 {item.get('stalled', 0)} 天：{text}"
    return f"{item['why']}：{text}" if item.get("why") else text
