"""What stands between a new install and its first answer: finding a Codex that works, installing or updating it, logging in or giving it a key."""
from __future__ import annotations

import asyncio
import base64
import collections
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import tarfile
import threading
import time
from pathlib import Path

import brain
import connections
import desktop_ai
import office
import provider
from settings import RUNTIME

# Codex as npm publishes it, through a mirror that answers in mainland China. Only when OpenAI's installer couldn't get through.
OWN_CODEX = RUNTIME / "codex"

LOGIN_LINK = re.compile(r"https://auth\.openai\.com/\S+")
COLOR = re.compile(r"\x1b\[[0-9;]*m")
SETTINGS_ERROR = re.compile(r"Error loading configuration: (.+?config\.toml):(\d+):\d+: ")


def chatgpt_status(codex):
    """Check this exact client. A successful exit can also mean a paid API-key login."""
    done = subprocess.run([codex, "login", "status"], stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, errors="replace", timeout=8, env=_with_its_folder(codex))
    report = COLOR.sub("", done.stdout + "\n" + done.stderr)
    confirmed = (done.returncode == 0 and bool(re.search("ChatGPT", report, re.I))
                 and not re.search(r"api[ _-]?key|not (?:logged|signed) in|未登录|logged out", report, re.I))
    return confirmed, "" if confirmed else _unreadable_settings(report)


class Setup:
    """What stands between a new install and its first answer. One step at a time, and the panel only ever shows the next one."""
    # OpenAI's own installer. chatgpt.com doesn't open everywhere (mainland China), and the same script ships with every GitHub release;
    # it fetches Codex itself from GitHub when OpenAI's servers don't answer.
    INSTALL = ('f="$(mktemp)" && { curl -fsSL --max-time 30 https://chatgpt.com/codex/install.sh -o "$f" || '
               'curl -fsSL --max-time 120 https://github.com/openai/codex/releases/latest/download/install.sh -o "$f"; } && sh "$f"; code=$?; rm -f "$f"; exit $code')
    MIRROR = "https://registry.npmmirror.com/@openai/codex"
    LOGIN_PATIENCE = 600

    def __init__(self, companion):
        self.companion = companion
        self.working = None    # "install", "update" or "login" while it runs
        self.failed = ""
        self.logged_in = None  # None until Codex has answered once
        self.checked = 0.0
        self.broken = ""       # What Codex can't read in its own settings file; no login gets past that.
        self.link = ""         # The page the browser should be on, in case it didn't open.
        self.signing_in = None  # an office agent's own sign-in while it runs (`_sign_in`)
        self.login = None      # The `codex login` still waiting for the browser
        self.cancelled = False
        self.starting = threading.RLock()
        self.revision = 0  # invalidate discovery, network checks and late browser replies together
        self.checking = None
        self.login_agent = ""
        self.key_refused = False  # The service said no to the owner's own key; only a new key gets past that.
        self.models = []          # What a relay offered when the owner hadn't picked a model yet.
        self.office_refused = False  # The office agent turned a turn away for its login: only opening the app gets past that.
        self.refreshing = None
        self.office_seen = (0.0, None, "")  # when its login was last read from disk, for which agent, and what stands in the way
        self.failed_for = ""  # which way of logging in `failed` is about: an office agent's id, or "chatgpt"
        self.choosing = False  # The owner opened 模型设置 from the menu: the first card again, over a model that already works.
        self.seen = set()  # The steps shown since Tako started, each counted once (`_count`).
        self.outdated = False  # A turn was refused because this Codex is older than the model it is set to needs: only an update gets past that.
        self.discovery = connections.Discovery(companion)
        self.adopt = self.discovery.local and not brain.selected()  # upgrade from an existing unsaved ChatGPT installation only
        self.finding = False
        self.found = ""
        self.desktop_problem = ""
        self.pending_desktop = None

    def rescan(self):
        with self.starting:
            if self.working or self.checking:
                return
            self._invalidate()
            self.discovery.reset()
            self.failed = self.failed_for = self.desktop_problem = ""
            self.office_seen = (0.0, None, "")

    def _probe(self, agent):
        if desktop_ai.matches(agent):
            return desktop_ai.check(self.companion, brain.current())[1:]
        return office.office_status(agent)

    def offices(self):
        return [{"id": key, "name": office.AGENTS[key]["name"]} for key in office.installed()]

    def _available(self, agent):
        if getattr(self.companion, "active", None):
            self.failed, self.failed_for = "还有任务在进行，完成后就可以切换账号。", agent
            return False
        return True

    def _invalidate(self):
        if self.pending_desktop:
            self.pending_desktop.stop.set()
            self.pending_desktop = None
        self.revision += 1
        self.checking = self.refreshing = None
        self.finding = self.adopt = False

    def _begin(self, agent):
        with self.starting:
            if self.working or self.checking or not self._available(agent):
                return None
            self._invalidate()
            self.checking = self.revision
            self.failed, self.failed_for, self.models = "", "", []
            return self.revision

    def _finish(self, stamp, agent):
        if self.checking != stamp or stamp != self.revision:
            return False
        self.checking = None
        return self._available(agent)

    def _connected(self):
        self.discovery.reset()
        self.desktop_problem = ""
        self.failed, self.failed_for, self.models, self.found = "", "", [], ""
        self.office_refused = self.key_refused = self.choosing = False
        self.office_seen = (0.0, None, "")
        self.broken = ""
        self.logged_in, self.checked = None, 0.0
        self._invalidate()

    def office_status(self, agent, fresh=False):
        """A background refresh must not pause the app's event loop or an active turn."""
        current = (agent["id"], agent.get("profile"))
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        when, which, last = self.office_seen
        if not fresh and desktop_ai.matches(agent) and getattr(self.companion, "active", None):
            # The native adapter is busy reading a result. Do not interleave a login probe.
            return last if which == current else ("ready", "")
        if not fresh and which == current and time.time() - when < (4 if last[1] else 30):
            return last
        # HTTP and the desktop status loop may arrive together. Only one check can publish for this choice.
        stamp = (self.revision, current)
        previous = last if which == current else ("checking", "")
        if not fresh and self.refreshing == stamp:
            return previous
        if not fresh and (which == current or (on_loop and agent["id"] in ("qwenwork", "qoder", "claude"))):
            if not self.starting.acquire(blocking=False):
                return previous
            try:
                if self.refreshing == stamp or stamp[0] != self.revision:
                    return previous
                self.refreshing = stamp
            finally:
                self.starting.release()
            def refresh():
                try:
                    result = self._probe(agent)
                except (ValueError, OSError, subprocess.SubprocessError):
                    result = ("unknown", "暂时无法确认登录，请稍后再试。")
                with self.starting:
                    if self.refreshing == stamp:
                        self.refreshing = None
                        if self.revision == stamp[0] and not self.office_refused:
                            self.office_seen = (time.time(), current, result)
            threading.Thread(target=refresh, daemon=True).start()
            return previous
        result = self._probe(agent)
        if fresh and agent["id"] in ("qwenwork", "qoder", "workbuddy"):
            self._count(f"office.{agent['id']}.{result[0]}")
        with self.starting:
            if stamp[0] == self.revision:
                self.refreshing = None
                self.office_seen = (time.time(), current, result)
        return result

    def _count(self, name):
        """Fixed words only (`setup.saw.<step>`, `setup.failed.<what>`, `setup.ok.<way>`): where a new install gets stuck, never what was typed or said."""
        feedback = getattr(self.companion, "feedback", None)
        if feedback:
            feedback.count(f"setup.{name}")

    def state(self):
        seen = self._state()
        step = "settings" if seen.get("choosing") else seen["step"]  # 模型设置 from the menu is not a new install stuck at login
        if not seen["busy"] and step not in self.seen:
            self.seen.add(step)
            self._count(f"saw.{step}")
        return seen

    def _choices(self, error=""):
        offices = self.offices()
        migration = error == office.LEGACY_QWEN and any(item["id"] == "qwenwork" for item in offices)
        result = {"step": "login", "busy": False, "error": self.failed or ("" if migration else error), "error_for": self.failed_for,
                  "services": provider.services(), "models": self.models, "offices": offices}
        def chatgpt():
            codex = find_codex()
            return "ready" if codex and chatgpt_status(codex)[0] else "signed_out"
        result.update(self.discovery.describe(offices, chatgpt, lambda agent: office.for_setup(agent)[1],
                                             preferred="qwenwork" if migration else "", selected=connections.selected_id()))
        if self.desktop_problem:
            result["desktop_state"] = self.desktop_problem
        if migration:
            result["migration"] = "旧版连接已暂停。重新选择千问办公，就能用桌面版当前账号的额度。"
        if self.choosing:
            result.update(choosing=True, current=self.current_name())
        return result

    def _state(self):
        waiting = self.pending_desktop
        if waiting is not None:
            return {"step": "login", "busy": False, "error": "", "connecting": desktop_ai.PROVIDER,
                    "desktop_state": waiting.reason, "choosing": self.choosing}
        if self.working:
            name = office.AGENTS.get(self.login_agent, {}).get("name", "ChatGPT")
            return {"step": self.working, "busy": True, "error": "", "link": self.link, "name": name}
        blocked = office.selection_problem()
        if self.choosing or blocked or self.discovery.first_use():
            return self._choices(blocked)
        agent = office.current()
        if agent:
            reason, problem = self.office_status(agent)
            if reason == "checking" and not self.office_refused:
                return {"step": "finding", "busy": True, "error": ""}
            if problem or self.office_refused:
                action = office.sign_in_action(agent) if reason == "signed_out" or self.office_refused else None
                if desktop_ai.matches(agent) and reason == "closed":
                    action = "打开千问办公"
                return {"step": "office", "busy": False, "error": self.failed or problem or office.stale_login(agent).replace("然后再说一次", "然后点“再试一次”"),
                        "office": agent["id"], "name": agent["name"], "offices": self.offices(), **({"action": action} if action else {})}
            return {"step": "ready", "busy": False, "error": "", "service": agent["id"], **({"found": self.found} if self.found else {})}
        codex = find_codex()
        if (not codex and _installed()) or (codex and self.outdated):
            return {"step": "update", "busy": False, "error": self.failed}
        own_key = provider.current()
        if own_key and not codex:
            # A key needs Codex: it goes on once Codex is in. Only here, after the owner chose a key, is installing a step of its own.
            return {"step": "install", "busy": False, "error": self.failed, "service": own_key.get("preset") or "custom"}
        if own_key:
            # No ChatGPT login needed: the key is the login.
            if self.key_refused or not own_key["key"]:
                return {"step": "key", "busy": False, "error": self.failed or ("这个 key 用不了了，换一个。" if own_key["key"] else ""), "service": own_key.get("preset") or "custom",
                        "services": provider.services(), "models": self.models}
            return {"step": "ready", "busy": False, "error": "", "service": own_key.get("preset") or "custom"}
        if codex:
            revision = self.revision
            if self.logged_in or self._logged_in():
                with self.starting:
                    if revision != self.revision:
                        return self._state()
                    if self.adopt and not brain.selected():
                        # Remember the first confirmed choice across restarts, including after it expires.
                        brain.save({"kind": "codex"})
                    self.adopt = False
                return {"step": "ready", "busy": False, "error": ""}
            if self.logged_in is None:
                return {"step": "finding", "busy": True, "error": ""}
        if self.broken:
            return {"step": "config", "busy": False, "error": self.broken}
        return self._choices()

    def current_name(self):
        if office.selection_problem():
            return ""
        agent = office.current()
        if agent:
            if self.office_refused:
                return ""
            return agent["name"]
        own_key = provider.current()
        if own_key:
            return provider.PRESETS.get(own_key.get("preset"), {}).get("name") or own_key.get("name") or "中转站"
        return "ChatGPT" if self.logged_in else ""

    def choose(self):
        with self.starting:
            if not self.working:
                self._invalidate()
                self.discovery.reset()
                self.desktop_problem = ""
                self.choosing, self.failed, self.failed_for, self.models = True, "", "", []

    def close(self):
        with self.starting:
            self._invalidate()
            self.cancel()
            self.choosing, self.failed, self.failed_for, self.models = False, "", "", []

    def _logged_in(self):
        # Asked at most every few seconds; a slow answer is not evidence of a missing login, and neither is no answer yet.
        if time.time() - self.checked < 4:
            return self.logged_in is True
        self.checked = time.time()
        codex = find_codex()
        try:
            self.logged_in, self.broken = chatgpt_status(codex)
        except subprocess.TimeoutExpired:
            self.logged_in = False
            self.failed = "暂时无法确认登录状态，请稍后重试。"
        except OSError:
            self.logged_in = False
        return self.logged_in

    def too_old(self):
        """The model said this Codex is too old for it: the update card comes up, and the update clears it."""
        self.outdated = True

    def logged_out(self):
        """The model said so: ask again, so the panel can show the step."""
        self.adopt = False
        self.logged_in, self.checked = False, 0.0
        self.key_refused = bool(provider.current())
        self.office_refused = bool(office.current())
        self.refreshing = None
        if office.current():
            office.refused(office.current())
            self.office_seen = (0.0, None, "")  # not the half-minute-old answer: the panel is about to ask

    def use_office(self, agent, *, follow=False):
        stamp = self._begin(agent)
        if stamp is None:
            return False
        self.desktop_problem = ""
        binding = None
        try:
            if not isinstance(agent, str) or agent not in office.AGENTS or agent not in office.installed():
                found, reason, problem = {}, "missing", "这台 Mac 上没找到它。"
            elif agent == desktop_ai.PROVIDER:
                binding, reason, problem = desktop_ai.check(self.companion)
                found = {"id": agent, "profile": desktop_ai.PROFILE}
            else:
                found, reason, problem = office.for_setup(agent)
        except (ValueError, OSError, subprocess.SubprocessError):
            found, reason, problem = {}, "launch", "暂时无法检查这个账号，请稍后再试。"
        with self.starting:
            if not self._finish(stamp, agent):
                return False
            if binding is not None and reason != "ready":
                self.desktop_problem = reason
            if agent in ("qwenwork", "qoder", "workbuddy"):
                self._count(f"office.{agent}.{reason}")
            if reason == "signed_out" and office.sign_in_action(found):
                return self._sign_in(agent)
            if binding is not None and follow and reason in ("closed", "signed_out", "permission"):
                self.pending_desktop = connections.PendingDesktop(self, reason)
                self.pending_desktop.start()
                return False
            if problem or reason != "ready":
                self.failed, self.failed_for = problem or "没能确认账号，请稍后再试。", agent
                self._count("failed.office")
                return False
            self._save_office(agent, found.get("profile"), binding)
            return True

    def _save_office(self, agent, profile, binding):
        office.save(agent, profile, binding=binding)
        self._connected()
        self.office_seen = (time.time(), (agent, profile), ("ready", ""))
        self._count("ok.office")
        self.companion.submit(self.companion.start_over())

    def use_key(self, service, key, base_url="", model=""):
        """The owner's own key, only from the panel's button: a service in `provider.PRESETS`, or any address that speaks Responses (`custom`, a relay).
        Checked first, at no cost, so a wrong one says so now; the models the service offers come back for the owner to pick from."""
        stamp = self._begin("key")
        if stamp is None:
            return False
        key = (key or "").strip()
        if (service not in provider.PRESETS and service != "custom") or not key or re.search(r"\s", key):
            problem, models = "选你用的服务，再粘贴完整的密钥。", []
        else:
            try:
                problem, models = provider.check(service, key, base_url, model)
            except (ValueError, OSError, subprocess.SubprocessError):
                problem, models = "没能确认密钥，请检查网络和服务地址。", []
        with self.starting:
            if not self._finish(stamp, "key"):
                return False
            if problem:
                self.failed, self.failed_for, self.models = problem, "key", models
                self._count("failed.key")
                return False
            provider.save(service, key, base_url, model)
            self._connected()
            self._count("ok.key")
            if not find_codex():
                self.working = "install"
                threading.Thread(target=self._run, args=("install",), daemon=True).start()
                return True
            self.companion.submit(self.companion.start_over())
            return True

    def use_login(self):
        """Old panels used this route. It no longer discards a key before ChatGPT is ready."""
        self.choose()
        self.next_step()

    def _accept_chatgpt(self):
        if not self._available("chatgpt"):
            return False
        if brain.current()["kind"] != "codex" or not brain.selected():
            brain.save({"kind": "codex"})
        self._connected()
        self.logged_in, self.checked = True, time.time()
        return True

    def next_step(self):
        """Only ever runs because the owner pressed the button."""
        with self.starting:
            if self.working or self.checking or not self._available("chatgpt"):
                return
            self._invalidate()
            step = "login" if self.choosing else self.state()["step"]
            if step == "office":
                agent = office.current()
                if agent:
                    reason, problem = self.office_status(agent, fresh=True)
                    if desktop_ai.matches(agent) and reason in ("closed", "permission", "signed_out"):
                        self.pending_desktop = connections.PendingDesktop(self, reason, saved=brain.current())
                        self.pending_desktop.start()
                        return
                    if reason == "signed_out" or (self.office_refused and reason == "ready"):
                        if office.sign_in_action(agent):
                            self._sign_in(agent["id"])
                            return
                    if not problem:
                        self.failed, self.office_refused = "", False
                        self.companion.submit(self.companion.start_over())
                    else:
                        self.failed = problem
            elif step == "config":
                self._set_settings_aside()
            elif step in ("install", "update", "login"):
                if step == "login":
                    self.checked = 0.0
                    if find_codex() and self._logged_in() and self.logged_in is True:
                        if self._accept_chatgpt():
                            self.companion.submit(self.companion.start_over())
                        return
                self.working, self.failed, self.failed_for = step, "", ""
                self.cancelled, self.login_agent = False, "chatgpt"
                threading.Thread(target=self._run, args=(step,), daemon=True).start()

    def _sign_in(self, agent):
        factory = {"workbuddy": office.WorkBuddyLogin, "qoder": office.QoderLogin}[agent]
        self.working, self.failed, self.failed_for, self.link, self.login_agent = "login", "", "", "", agent
        self.cancelled = False
        stamp = self.revision
        def on_url(url):
            if (self.revision == stamp and self.working == "login" and not self.cancelled
                    and isinstance(url, str) and re.fullmatch(r"https://[^\s]+", url)):
                self.link = url
        self.signing_in = factory(on_url=on_url)
        threading.Thread(target=self._run_sign_in, args=(agent, stamp, self.signing_in), daemon=True).start()
        return True

    def _run_sign_in(self, agent, stamp, signing_in):
        done = False
        try:
            success = signing_in.run()
            with self.starting:
                if stamp != self.revision or self.cancelled or signing_in.cancelled:
                    return
                if not success:
                    self.failed, self.failed_for = signing_in.failed or "没有完成授权，请再试一次。", agent
                    self._count("failed.office_sign_in")
                    return
                if not self._available(agent):
                    return
                if agent == "workbuddy":
                    signing_in.accept()
                office.save(agent)
                self._connected()
                self.office_seen = (time.time(), (agent, None), ("ready", ""))
                self._count("ok.office_sign_in")
                done = True
        except (OSError, ValueError, subprocess.SubprocessError):
            with self.starting:
                if self.revision == stamp and not self.cancelled:
                    self.failed, self.failed_for = "没能完成连接。请重新选择账号。", agent
                    self._count("failed.office_sign_in")
        finally:
            with self.starting:
                self.working, self.link, self.signing_in, self.login_agent = None, "", None, ""
            self.companion.submit(self.companion.start_over() if done else self.companion.warm())

    def cancel(self):
        """Invalidate late replies before stopping the selected process, including the startup race."""
        with self.starting:
            self._invalidate()
            self.cancelled = True
            if self.signing_in:
                self.signing_in.cancel()
            process = self.login
            if process and process.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(process.pid, signal.SIGKILL)

    def _set_settings_aside(self):
        """Only for the button that says so: the file keeps its contents and its folder, under another name."""
        settings = _codex_home() / "config.toml"
        with contextlib.suppress(OSError):
            settings.rename(settings.with_name(f"config.toml.tako-{time.strftime('%Y%m%d-%H%M%S')}"))
        self.broken, self.failed, self.logged_in, self.checked = "", "", None, 0.0
        self.companion.submit(self.companion.start_over())

    def _log_in(self):
        """Says why when it can't, and shows the page while it waits: Codex prints it long before it ends."""
        codex = find_codex()
        said = collections.deque(maxlen=40)

        def listen(output):
            with output:
                for line in output:
                    line = COLOR.sub("", line).strip()
                    said.append(line)
                    found = LOGIN_LINK.search(line)
                    if found and not self.link:
                        self.link = found[0]

        self.link = ""
        if self.cancelled:
            return False
        self.login = subprocess.Popen([codex, "login"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                      env=_with_its_folder(codex), start_new_session=True)
        if self.cancelled:
            self.cancel()
        listening = threading.Thread(target=listen, args=(self.login.stdout,), daemon=True)
        listening.start()
        try:
            code = self.login.wait(timeout=self.LOGIN_PATIENCE)
        except subprocess.TimeoutExpired:
            self.cancel()
            self.login.wait()
            self.failed = "等了十分钟，浏览器那边没有完成。再点一次登录。"
            self._count("failed.login.timeout")
            return False
        listening.join(1)
        if self.cancelled:
            return False
        if code:
            self.broken = _unreadable_settings("\n".join(said))
            self.failed = _why_login_failed(said)
            self._count(f"failed.login.{_login_failure_kind(said)}")
            return False
        self.checked = 0.0
        if not self._logged_in() or self.logged_in is not True:
            self.failed = "还没有确认 ChatGPT 登录。请在浏览器中确认账号后再试。"
            return False
        self.broken = ""
        self._count("ok.chatgpt")
        return True

    def _install(self):
        try:
            # Four minutes: where OpenAI and GitHub crawl (mainland China) the mirror below is quicker than waiting longer.
            done = not subprocess.run(["/bin/sh", "-c", self.INSTALL], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240,
                                      env={**brain.client_env(), "CODEX_NON_INTERACTIVE": "1"}).returncode
        except subprocess.TimeoutExpired:
            done = False
        if done:
            return True
        if self.MIRROR:
            try:
                install_from_mirror(self.MIRROR)
                self._count("ok.install_mirror")
                return True
            except (OSError, ValueError, KeyError, tarfile.TarError, subprocess.SubprocessError):
                pass
        self.failed = "小帮手没装上，检查网络后再试一次。"
        self._count("failed.install")
        return False

    def _run(self, step):
        changed = False
        try:
            if step == "login":
                # ChatGPT was picked on a Mac without Codex: it goes in first, then straight on to the browser.
                if not find_codex():
                    self.working = "install"
                    if not self._install():
                        self.failed_for = "chatgpt"
                        return
                    self.working = "login"
                success = self._log_in()
                with self.starting:
                    changed = success and not self.cancelled and self._accept_chatgpt()
                if not changed and not self.cancelled:
                    self.failed_for = "chatgpt"
            else:
                changed = self._install()
                if changed:
                    self.outdated = False
                    _serves.clear()
                    _versions.clear()
        except (OSError, subprocess.SubprocessError):
            self.failed = "这一步没有走通，检查网络后再试一次。"
            self._count(f"failed.{step}")
        finally:
            with self.starting:
                self.working, self.login, self.link, self.login_agent = None, None, "", ""
                self.checked = 0.0
            self.companion.submit(self.companion.start_over() if changed else self.companion.warm())


def _codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _with_its_folder(executable):
    """Codex's own tools, and the node a Codex from npm needs, sit next to it."""
    return {**brain.client_env(), "PATH": f"{Path(executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"}


def _unreadable_settings(said):
    """What to tell the owner when Codex stops at its own settings file. Only that one file: anything else isn't ours to offer to move."""
    found = SETTINGS_ERROR.search(said)
    if not found or os.path.realpath(found[1]) != os.path.realpath(_codex_home() / "config.toml"):
        return ""
    return f"{found[1].replace(str(Path.home()), '~', 1)} 的第 {found[2]} 行 Codex 读不懂。"


def _login_failure_kind(said):
    """The same reasons as `_why_login_failed`, as fixed words for counting."""
    text = "\n".join(line for line in said if line and not LOGIN_LINK.search(line) and not line.startswith("WARNING"))
    for words, kind in (("ChatGPT login is disabled", "disabled"), ("already in use", "port"), ("Token exchange failed", "network"),
                        ("error sending request", "network"), ("not completed", "browser"), ("timed out", "browser"), ("cancelled", "browser")):
        if words in text:
            return kind
    return "silent" if not text else "other"


def _why_login_failed(said):
    """The real reason and the one thing to do. Codex's words stay on this Mac; the login page's address is never repeated."""
    words = [line for line in said if line and not LOGIN_LINK.search(line) and not line.startswith("WARNING")]
    text = "\n".join(words)
    if "ChatGPT login is disabled" in text:
        return "这台电脑的 Codex 设置不允许用 ChatGPT 登录。找管这台电脑的人改掉 forced_login_method，再点登录。"
    if "already in use" in text:
        return "登录要用的本机端口被别的程序占着。退出其他正在登录的 Codex，再点登录。"
    if "Token exchange failed" in text or "error sending request" in text:
        return "连不上 ChatGPT，登录没有完成。检查网络或代理，再点登录。"
    if "not completed" in text or "timed out" in text or "cancelled" in text:
        return "浏览器那边没有完成登录。再点一次登录，在打开的页面里确认。"
    if not words:
        return "登录没有走通，Codex 什么也没说。再点一次登录。"
    return f"登录没有走通，Codex 说：{words[-1].removeprefix('Error logging in: ')[:160]}"


def codex_on_path(executable):
    """Codex's own tools expect to find each other."""
    folder = Path(executable).parent
    if str(folder) != "." and str(folder) not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"


def install_from_mirror(mirror):
    """The same Codex npm installs, for this Mac's chip, checked against the registry's own digest before anything is kept. Into Tako's own
    folder, never the owner's: the program, and the tools it looks for next to it."""
    arch = "darwin-arm64" if platform.machine() == "arm64" else "darwin-x64"
    # Through the system's curl, which trusts what this Mac trusts, as `provider._curl` does.
    fetch = lambda url, *more: subprocess.run(["/usr/bin/curl", "-fsSL", "--retry", "2", *more, url], stdin=subprocess.DEVNULL, capture_output=True, timeout=600, check=True).stdout
    dist = json.loads(fetch(f"{mirror}/{arch}", "--max-time", "30"))["dist"]
    kind, _, digest = dist["integrity"].partition("-")
    if kind != "sha512":
        raise ValueError("unknown digest")
    RUNTIME.mkdir(parents=True, exist_ok=True)
    package, staging = RUNTIME / "codex.tgz.part", RUNTIME / "codex.part"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        fetch(dist["tarball"], "--max-time", "540", "-o", str(package))
        hashed = hashlib.sha512()
        with open(package, "rb") as read:
            while chunk := read.read(1 << 20):
                hashed.update(chunk)
        if base64.b64encode(hashed.digest()).decode() != digest:
            raise ValueError("digest differs")
        staging.mkdir()
        with tarfile.open(package) as archive:
            for member in archive.getmembers():
                parts = Path(member.name).parts  # package/vendor/<target>/{bin,codex-path}/<file>
                if member.isfile() and len(parts) == 5 and parts[:2] == ("package", "vendor") and parts[3] in ("bin", "codex-path"):
                    target = staging / parts[4]
                    with archive.extractfile(member) as source, open(target, "wb") as out:
                        shutil.copyfileobj(source, out)
                    target.chmod(0o755)
        if not (staging / "codex").exists():
            raise ValueError("no codex in it")
        shutil.rmtree(OWN_CODEX, ignore_errors=True)
        staging.rename(OWN_CODEX)
    finally:
        package.unlink(missing_ok=True)
        shutil.rmtree(staging, ignore_errors=True)


def _installed():
    """Every Codex on this Mac, in the order it would be used: whatever the login shell knows, then the places installers and version managers put it."""
    home = Path.home()
    newest_first = lambda pattern: sorted(home.glob(pattern), key=lambda path: [int(n) for n in re.findall(r"\d+", str(path.relative_to(home)))], reverse=True)
    places = [home / ".local/bin/codex", home / ".codex/bin/codex", Path("/opt/homebrew/bin/codex"), Path("/usr/local/bin/codex"), home / ".npm-global/bin/codex",
              # A login shell doesn't read .zshrc, so a version manager's PATH never reaches the app.
              *newest_first(".nvm/versions/node/*/bin/codex"), *newest_first(".local/share/fnm/node-versions/*/installation/bin/codex"),
              *newest_first("Library/Application Support/fnm/node-versions/*/installation/bin/codex"), home / ".volta/bin/codex", home / ".asdf/shims/codex",
              home / "Library/pnpm/codex", home / ".local/share/pnpm/codex", home / ".bun/bin/codex",
              # The ChatGPT desktop app carries its own, and shares the login with it.
              Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"), home / "Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
              # The one Tako put in itself from the mirror, last: any the owner has of their own comes first.
              OWN_CODEX / "codex"]
    found = [shutil.which("codex"), *(str(path) for path in places if os.access(path, os.X_OK))]
    return list(dict.fromkeys(path for path in found if path))


_serves = {}


def _can_serve(path):
    """Whether this Codex has the app server Tako talks to; asked once per file. A slow answer is not evidence of an old one."""
    try:
        key = (path, os.stat(path).st_mtime)
    except OSError:
        return False
    if key not in _serves:
        try:
            done = subprocess.run([path, "app-server", "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, env=_with_its_folder(path))
            _serves[key] = "--listen" in done.stdout + done.stderr
        except subprocess.TimeoutExpired:
            return True
        except OSError:
            _serves[key] = False
    return _serves[key]


_versions = {}


def _version(path):
    """`codex --version` as numbers, asked once per file; () when it won't say."""
    try:
        key = (path, os.stat(path).st_mtime)
    except OSError:
        return ()
    if key not in _versions:
        try:
            done = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, env=_with_its_folder(path))
            found = re.search(r"(\d+(?:\.\d+)+)", done.stdout + done.stderr)
            _versions[key] = tuple(int(n) for n in found[1].split(".")) if found else ()
        except (OSError, subprocess.TimeoutExpired):
            _versions[key] = ()
    return _versions[key]


def find_codex():
    """The newest Codex that can run Tako, the first of them on a tie. An old one on the PATH must not hide the one the ChatGPT app
    or an update just put in: the model Codex is set to may need the newer one. Found fresh each time: it may have just been installed."""
    usable = [path for path in _installed() if _can_serve(path)]
    return max(usable, key=_version) if usable else None
