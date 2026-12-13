"""The optional local memory service. One endpoint, no proxy or redirect handling, no request logging."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import stat
import uuid
from urllib.parse import urlsplit

_URL = "MEMORY_ENGINE_URL"
_TOKEN = "MEMORY_ENGINE_TOKEN"
_FILE = "MEMORY_ENGINE_TOKEN_FILE"
_INSTANCE = "MEMORY_ENGINE_INSTANCE"
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_ENDPOINT = re.compile(r"https?://(?:127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?/api/memory")
_MAX_REPLY = 8 * 1024 * 1024


def desk_terminal(row):
    """Completed cards remain on the workbench for undo, not as tasks to act on."""
    closed = ("completed", "cancelled", "superseded", "已完成", "已取消", "已替代")
    return any(row.get(key) in closed for key in ("status", "state", "status_label"))


class EngineError(OSError):
    """Never propagate the service's text, exception details or credentials to a log or model."""
    def __init__(self, *, retryable=True, denied=False):
        super().__init__("Memory request not confirmed")
        self.retryable = retryable
        self.denied = denied


def _unique_object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate field")
    return values


def _private_token(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            meta = os.fstat(stream.fileno())
            if (stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and meta.st_nlink == 1
                    and stat.S_IMODE(meta.st_mode) == 0o600 and meta.st_size <= 4096):
                return stream.read(4097).decode("ascii").rstrip("\r\n")
    except (ValueError, OSError):
        pass
    return None


class MemoryEngine:
    @classmethod
    def configured(cls, config, environ):
        # Consume the entire pair before any model or tool starts. Never combine credentials across sources.
        keys = (_URL, _TOKEN, _FILE, _INSTANCE)
        env = {key: environ.pop(key) for key in keys if key in environ}
        if not env and not any(key in config for key in keys):
            return None
        chosen = env or config
        instance = chosen.get(_INSTANCE)
        if _INSTANCE in chosen and (not isinstance(instance, str) or not _FINGERPRINT.fullmatch(instance)):
            return cls(None)
        if _TOKEN in chosen and (not env or _FILE in chosen):
            return cls(chosen.get(_URL), instance=instance)  # Invalid credentials still disable all legacy routes.
        return cls(chosen.get(_URL), env.get(_TOKEN), token_file=chosen.get(_FILE), instance=instance)

    def __init__(self, url, token=None, *, token_file=None, instance=None):
        self.url = self.instance = None
        self._token = self._file = None
        if instance is not None and (not isinstance(instance, str) or not _FINGERPRINT.fullmatch(instance)):
            return
        if not isinstance(url, str) or not _ENDPOINT.fullmatch(url):
            return
        try:
            if urlsplit(url).port == 0:
                return
        except ValueError:
            return
        self.url = url
        self.instance = instance
        if token_file is not None:
            if token is None and isinstance(token_file, str):
                path = os.path.expanduser(token_file)
                if os.path.isabs(path):
                    self._file = path
        elif isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9._~-]{32,256}", token):
            self._token = token

    @property
    def configured_for_requests(self):
        # A missing or rotated file can become valid while the app is running.
        return self._token is not None or self._file is not None

    def _credential(self):
        if self._file is None:
            return self._token
        token = _private_token(self._file)
        return token if token and re.fullmatch(r"[A-Za-z0-9._~-]{32,256}", token) else None

    @property
    def ready(self):
        return self._credential() is not None

    def call(self, op, args, *, request_id=None, timeout=5, stopped=None):
        token = self._credential()
        if token is None:
            raise EngineError()
        if request_id is None and op in ("today", "show"):
            request_id = "tako:" + uuid.uuid4().hex
        if not isinstance(request_id, str) or not request_id.strip():
            raise EngineError()
        body = {"version": "1.0", "op": op, "request_id": request_id, "args": args}
        parts = urlsplit(self.url)
        connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
        if self.instance:
            # Older services must refuse a bound write before processing the request.
            headers.update({"Authorization": "Memory-Bound " + token, "X-Memory-Instance": self.instance})
        try:
            conn = connection(parts.hostname, parts.port, timeout=timeout)
            try:
                payload = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
                # A card check or credential read may have waited. Only an unsent write can be cancelled.
                if stopped is not None and stopped():
                    return None
                conn.request("POST", parts.path, payload, headers)
                with conn.getresponse() as response:
                    status = response.status
                    if 300 <= status < 400:
                        raise EngineError()
                    if (self.instance and status not in (401, 403)
                            and response.headers.get_all("X-Memory-Instance", []) != [self.instance]):
                        raise EngineError()
                    raw = response.read(_MAX_REPLY + 1)
            finally:
                conn.close()
            reply = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object) if len(raw) <= _MAX_REPLY else None
        except (OSError, ValueError, TypeError, RecursionError, http.client.HTTPException):
            raise EngineError() from None
        if status in (401, 403):
            raise EngineError(denied=True)
        if not isinstance(reply, dict) or reply.get("version") != "1.0" or reply.get("request_id") != request_id:
            raise EngineError()
        if reply.get("ok") is False:
            error = reply.get("error")
            if ("data" in reply or not isinstance(error, dict) or not isinstance(error.get("code"), str)
                    or not error["code"].strip() or error.get("retryable") is not False):
                raise EngineError()
            # A valid read credential can lack write scope. Keep the owner's original edit
            # for renewed authorization, without treating the readable view as offline.
            if status == 200 and error["code"].upper() == "FORBIDDEN":
                raise EngineError(retryable=False, denied=True)
            refused = (status in (400, 404, 409, 422) or status == 200 and error["code"].upper() in
                       ("INVALID_ARGUMENT", "CONFLICT", "NOT_FOUND", "TOO_LARGE"))
            raise EngineError(retryable=not refused)
        if (not 200 <= status < 300 or reply.get("ok") is not True or "error" in reply
                or not isinstance(reply.get("data"), dict)):
            raise EngineError()
        return reply["data"]

    def reminder(self, body, *, timeout):
        if body is None:
            return self.call("today", {"view": "reminders"}, timeout=timeout)
        request_id = body["request_id"]
        args = {key: value for key, value in body.items() if key not in ("op", "request_id")}
        args["ref"] = "tako:" + hashlib.sha256((body.get("event_id") or request_id).encode()).hexdigest()
        op = {"entrust": "tell", "respond": "respond"}[body["op"]]
        return self.call(op, args, request_id=request_id, timeout=timeout)

    def correct(self, change):
        digest = hashlib.sha256(json.dumps(change, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        request_id = change.get("request_id", "tako:correct:" + digest)
        if "home" in change["fields"]:
            raise EngineError(retryable=False)
        # Evidence points at the panel entry. Never send the owner's filesystem location.
        evidence = [{**entry, "ref": "tako:" + hashlib.sha256(entry["ref"].encode()).hexdigest()}
                    for entry in change["evidence"]]
        correction = {**change, "evidence": evidence}
        return self.call("correct", {"correction": correction}, request_id=request_id)

    def today(self, date):
        data = self.call("today", {"date": date}, timeout=30)
        if data.get("date") != date or not isinstance(data.get("items"), list):
            raise EngineError()
        for row in data["items"]:
            if (not isinstance(row, dict) or row.get("date") != date or type(row.get("revision")) is not int
                    or row["revision"] < 0 or type(row.get("can_complete")) is not bool
                    or any(not isinstance(row.get(key), str) or not row[key] for key in ("id", "action_id"))):
                raise EngineError()
        return data["items"]

    def workbench(self, packet, *, stopped=None):
        args = dict(packet)
        request_id = args.pop("source_id")
        if args["target"] == "action":
            # Recheck the actual card, including the seen revision, before sending any owner text.
            match = [row for row in self.today(args["date"])
                     if all(args[key] == row.get(key) for key in ("id", "action_id", "revision", "date"))]
            if (len(match) != 1 or desk_terminal(match[0]) or type(args["revision"]) is not int
                    or (args["kind"] == "complete" and match[0].get("can_complete") is not True)):
                raise EngineError(retryable=False)
        op = {"capture": "tell", "action": "respond"}[args["target"]]
        return self.call(op, args, request_id=request_id, timeout=30, stopped=stopped)
