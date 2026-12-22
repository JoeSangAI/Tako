"""Local discovery shared by the two desktop shells. A suggestion is never a saved choice."""
from __future__ import annotations

import os
import threading
import time

import brain
import desktop_ai


class Discovery:
    def __init__(self, companion):
        self.companion = companion
        self.local = not os.environ.get("TAKO_HOME") and callable(getattr(companion, "native", None))
        self.lock = threading.Lock()
        self.scan = None
        self.was_using = None

    def reset(self):
        with self.lock:
            self.scan = None

    def first_use(self):
        # Previous installations without a settings file may already have a working ChatGPT login.
        if not self.local or brain.selected():
            return False
        if self.was_using is None:
            self.was_using = bool(getattr(self.companion, "saved", None))
        return not self.was_using

    def _run(self, job, agent, check):
        try:
            status = check()
        except Exception:
            status = "unknown"
        with self.lock:
            if self.scan is job:
                job["results"][agent] = status

    def describe(self, offices, chatgpt, office, *, preferred="", selected=""):
        """Probe known adapters concurrently. No key search, generation, setup action or fall-through."""
        ids = tuple(item["id"] for item in offices)
        with self.lock:
            if self.scan is None or self.scan["ids"] != ids:
                job = self.scan = {"ids": ids, "results": {}, "start": time.monotonic()}
                if self.local:
                    clients = {"chatgpt": chatgpt}
                    for agent in ids:
                        if agent == desktop_ai.PROVIDER:
                            clients[agent] = lambda: desktop_ai.check(self.companion)[1]
                        else:
                            clients[agent] = lambda who=agent: office(who)
                    for agent, check in clients.items():
                        threading.Thread(target=self._run, args=(job, agent, check), daemon=True).start()
            job = self.scan
            known = dict(job["results"])
            elapsed = time.monotonic() - job["start"]
        # A slow client must not keep the whole setup waiting. Don't move buttons under the pointer.
        waiting = self.local and elapsed < 1.8 and len(known) < 1 + len(ids)
        order = ["chatgpt", *ids]
        ready = [agent for agent in order if known.get(agent) == "ready"]
        if selected in order:
            recommended = selected
        elif preferred in ids:
            recommended = preferred
        elif ready:
            recommended = ready[0]
        else:
            recommended = next((k for k in ids if known.get(k) in ("closed", "signed_out", "permission")), "chatgpt")
        with self.lock:
            if not waiting:
                # Keep the first published primary action for this scan. Later observations may update its status only.
                recommended = job.setdefault("primary", recommended)
        return {"recommended": recommended, "confirmed": ready, "scanning": waiting,
                "desktop_state": known.get(desktop_ai.PROVIDER, "")}


class PendingDesktop:
    """One explicit connection attempt. Discovery alone cannot start this worker."""
    delay = 1.5
    timeout = 150

    def __init__(self, setup, reason, *, saved=None):
        self.saved = saved
        self.setup, self.reason = setup, reason
        self.stop = threading.Event()
        self.began = time.monotonic()
        self.expires = self.began + self.timeout
        self.config = brain.revision()
        self.stamp = setup.revision

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def current(self):
        return (not self.stop.is_set() and self.setup.pending_desktop is self
                and self.setup.revision == self.stamp and self.config == brain.revision())

    def run(self):
        setup = self.setup
        if self.reason == "closed" and self.current():
            try:
                desktop_ai.open_client(setup.companion)
            except Exception:
                pass  # Manual launch still works.
        while not self.stop.wait(self.delay):
            if not self.current() or time.monotonic() >= self.expires:
                break
            try:
                binding, reason, message = desktop_ai.check(setup.companion, self.saved)
            except Exception:
                binding, reason, message = {}, "unavailable", desktop_ai.MESSAGES["unavailable"]
            with setup.starting:
                if not self.current() or time.monotonic() >= self.expires:
                    break
                if reason == "ready" and binding:
                    setup.pending_desktop = None
                    if setup._available(desktop_ai.PROVIDER):
                        try:
                            if self.saved is None:
                                setup._save_office(desktop_ai.PROVIDER, desktop_ai.PROFILE, binding)
                            else:
                                # A retry is permission to reconnect only to the original account.
                                setup._connected()
                                setup.office_seen = (time.time(), (desktop_ai.PROVIDER, desktop_ai.PROFILE), ("ready", ""))
                                setup.companion.submit(setup.companion.start_over())
                        except (ValueError, OSError):
                            setup.failed, setup.failed_for = "没能保存登录选择，请再试一次。", desktop_ai.PROVIDER
                    return
                if reason == "incompatible" and time.monotonic() < self.began + 8:
                    continue  # The just-launched client may still be loading its task view.
                if reason in ("closed", "signed_out", "permission", "unavailable", "interrupted"):
                    self.reason = reason
                    continue
                setup.failed, setup.failed_for = message, desktop_ai.PROVIDER
                setup.pending_desktop = None
                return
        with setup.starting:
            if setup.pending_desktop is self:
                setup.pending_desktop = None
                setup.failed, setup.failed_for = "连接已暂停，原来的选择没有变。", desktop_ai.PROVIDER


def selected_id():
    saved = brain.current()
    kind = saved.get("kind")
    if kind == "acp":
        return saved.get("agent", "")
    if kind == "codex" and brain.selected():
        return "chatgpt"
    return ""
