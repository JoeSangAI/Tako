"""First-run login, against a stand-in for `codex login`: no browser, no network, no real account.
Run: python3 tests/test_first_run.py
"""
import asyncio
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "Sources/brain"))
sys.path.insert(0, str(ROOT / "Sources/brain/vendor"))
import brain  # noqa: E402
import first_run  # noqa: E402
import office  # noqa: E402
import provider  # noqa: E402

LINK = "https://auth.openai.com/oauth/authorize?response_type=code&state=abc"
# What the real one prints, to stderr, as seen on 0.163.0: the page first, then it waits.
CODEX = r'''#!/bin/sh
here="$(dirname "$0")"
case "$1 $2" in
  "app-server --help") echo "--listen <URL>"; exit 0 ;;
  "--version ") cat "$here/version" 2>/dev/null || echo "codex-cli 0.163.0"; exit 0 ;;
  "login status")
    [ -f "$here/settings_error" ] && { cat "$here/settings_error" >&2; exit 1; }
    [ -f "$here/logged_in" ] && { echo "Logged in using ChatGPT"; exit 0; }
    echo "Not logged in"; exit 1 ;;
esac
[ -f "$here/settings_error" ] && { cat "$here/settings_error" >&2; exit 1; }
[ -f "$here/fails_with" ] && { cat "$here/fails_with" >&2; exit 1; }
echo "$$" >> "$here/login-starts"
# npm puts a script in front of the real Codex: two processes, like here.
[ ! -p "$here/login-lifetime" ] || exec 9>"$here/login-lifetime"
sleep 60 &
echo $! > "$here/child"
echo $$ > "$here/parent"
printf 'Starting local login server on http://localhost:1455.\nIf your browser did not open, navigate to this URL to authenticate:\n\n%s\n' "$LINK" >&2
while [ ! -f "$here/authorized" ]; do sleep 0.05; done
kill %1 2>/dev/null
touch "$here/logged_in"
echo "Successfully logged in"
exit 0
'''


class Companion:
    def __init__(self):
        self.submitted = []

    def submit(self, coroutine):
        self.submitted.append(coroutine.__name__)
        coroutine.close()

    async def warm(self):
        pass

    async def start_over(self):
        pass


class LoginStep(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.home = pathlib.Path(tempfile.mkdtemp(prefix="tako-login-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        # This suite covers the offline build, even on a workstation set up for the separate relay tests.
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.codex = self.bin / "codex"
        self.codex.write_text(CODEX)
        self.codex.chmod(self.codex.stat().st_mode | stat.S_IEXEC)
        self.codex_home = self.home / "codex-home"
        self.codex_home.mkdir()
        self.settings = self.codex_home / "config.toml"
        for name, value in (("CODEX_HOME", self.codex_home), ("LINK", LINK)):
            os.environ[name] = str(value)
            self.addCleanup(os.environ.pop, name, None)
        real = first_run._installed
        first_run._installed = lambda: [str(self.codex)]
        self.addCleanup(setattr, first_run, "_installed", real)
        first_run._serves.clear()
        # Never this Mac's own key or settings.
        legacy = (("acp", self.home / "office.json"), ("provider", self.home / "provider.json"))
        for module, name, value in ((brain, "FILE", self.home / "brain.json"), (brain, "LEGACY", legacy), (brain, "CONFIG", {}), (office, "CONFIG", {})):
            self.addCleanup(setattr, module, name, getattr(module, name))
            setattr(module, name, value)
        self.companion = Companion()
        self.setup = first_run.Setup(self.companion)
        self.setup.adopt = False  # never this Mac's own office logins; `OfficeLogin` turns it on with its stand-ins
        self.setup.MIRROR = ""  # never the network; `test_a_blocked_installer_falls_back_to_the_mirror` gives it one of files
        self.addCleanup(self.setup.cancel)

    def press(self):
        self.setup.next_step()

    def until(self, wanted, what):
        deadline = time.time() + 5
        while time.time() < deadline:
            self.setup.checked = 0.0  # The panel asks every two seconds; here there's no need to wait for it.
            seen = self.setup.state()
            if wanted(seen):
                return seen
            time.sleep(0.02)
        self.fail(f"never happened: {what}; last {self.setup.state()}")

    def fails_with(self, words):
        (self.bin / "fails_with").write_text(words + "\n")
        self.press()
        return self.until(lambda s: not s["busy"] and s["error"], "the reason")["error"]

    def test_a_codex_already_logged_in_never_shows_the_step(self):
        (self.bin / "logged_in").write_text("")
        self.assertEqual(self.setup.state()["step"], "ready")

    def test_no_answer_yet_is_not_a_missing_login(self):
        # The panel can ask again while the first check is still out. A logged-in owner must not see the login step flash by.
        (self.bin / "logged_in").write_text("")
        self.setup.checked = time.time()
        self.assertEqual(self.setup.state()["step"], "finding")
        self.assertFalse(brain.selected())
        self.setup.checked = 0
        self.assertEqual(self.setup.state()["step"], "ready")

    def test_the_first_confirmed_chatgpt_login_stays_selected_after_restart(self):
        self.setup.adopt = True
        (self.bin / "logged_in").touch()
        self.assertEqual(self.setup.state()["step"], "ready")
        self.assertTrue(brain.selected())
        (self.bin / "logged_in").unlink()
        fresh = first_run.Setup(self.companion)
        self.assertFalse(fresh.adopt)
        self.assertEqual(fresh.state()["step"], "login")

    def test_a_changed_model_list_keeps_the_same_provider_and_requires_a_choice(self):
        from unittest.mock import patch
        # Exercise a revision of the catalogue using the model ids actually configured in this checkout.
        previous = provider.PRESETS["qwen"]
        old = {**previous, "model": provider.PRESETS["deepseek"]["model"]}
        available = previous["model"]
        with patch.dict(provider.PRESETS, {"qwen": old}), \
             patch.object(provider, "_curl", return_value=(200, json.dumps({"data": [{"id": available}]}))) as probe:
            self.assertFalse(self.setup.use_key("qwen", self.id()))
            self.assertEqual(self.setup.models, [available])
            self.assertFalse(brain.selected())
            self.assertFalse(self.setup.use_key("qwen", self.id(), model=old["model"]))
            self.assertTrue(self.setup.use_key("qwen", self.id(), model=available))
            self.assertEqual(provider.current()["base_url"], previous["base_url"])
            self.assertEqual(provider.model(), available)
            self.assertTrue(all(call.args[0] == previous["base_url"] + "/models" for call in probe.call_args_list))

    def test_zero_exit_is_not_a_chatgpt_login_on_its_own(self):
        from unittest.mock import patch
        for report in ("", "Logged in using an API key", "Not logged in using ChatGPT", "ChatGPT API Key"):
            with self.subTest(report=report), patch.object(first_run, "find_codex", return_value=str(self.codex)), \
                 patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, report, "")):
                self.setup.checked = 0
                self.assertFalse(self.setup._logged_in())
        self.assertFalse(brain.selected())

    def test_logged_out_shows_the_step(self):
        self.assertEqual(self.setup.state()["step"], "login")

    def test_the_page_shows_while_it_waits_and_success_goes_on_by_itself(self):
        self.press()
        seen = self.until(lambda s: s.get("link"), "the page's address")
        self.assertEqual(seen["step"], "login")
        self.assertTrue(seen["busy"])
        self.assertEqual(seen["link"], LINK)
        self.assertEqual(self.companion.submitted, [])
        (self.bin / "authorized").write_text("")
        self.assertEqual(self.until(lambda s: not s["busy"], "the end")["step"], "ready")
        # A server started before the login never heard of it.
        self.until(lambda s: self.companion.submitted, "the server told")
        self.assertEqual(self.companion.submitted, ["start_over"])

    def test_cancel_leaves_nothing_behind_and_it_can_be_tried_again(self):
        # Both the wrapper and its child inherit this pipe. EOF means both
        # closed it, independently of whether either PID has been reaped.
        lifetime = self.bin / "login-lifetime"
        os.mkfifo(lifetime)
        fd = os.open(lifetime, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        def alive():
            try:
                return bool(os.read(fd, 1))
            except BlockingIOError:
                return True
        self.press()
        self.until(lambda s: s.get("link"), "the page's address")
        self.assertTrue(alive())
        self.setup.cancel()
        seen = self.until(lambda s: not s["busy"], "the login gone")
        self.assertEqual((seen["step"], seen["error"]), ("login", ""))
        deadline = time.time() + 3
        while alive() and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(alive(), "the login wrapper or its child still holds the pipe")
        self.press()
        self.assertEqual(self.until(lambda s: s.get("link"), "a second try")["link"], LINK)

    def test_two_presses_start_one_login(self):
        threads = [threading.Thread(target=self.press) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.until(lambda s: s.get("link"), "the page's address")
        self.assertEqual((self.bin / "login-starts").read_text().splitlines(), [(self.bin / "parent").read_text().strip()])

    def test_says_the_real_reason_and_never_the_generic_one(self):
        for said, wanted in (
                ("Error logging in: Port 127.0.0.1:1455 is already in use", "端口"),
                ("Error logging in: Token exchange failed: error sending request for url", "连不上"),
                ("Error logging in: Login was not completed", "没有完成"),
                ("ChatGPT login is disabled. Use API key login instead.", "forced_login_method"),
                ("env: node: No such file or directory", "env: node: No such file or directory")):
            with self.subTest(said=said):
                error = self.fails_with(said)
                self.assertIn(wanted, error)
                self.assertNotIn("再试一次", error)

    def test_the_login_page_address_is_never_repeated_in_a_reason(self):
        error = first_run._why_login_failed(["Something odd", f"navigate to {LINK}"])
        self.assertIn("Something odd", error)
        self.assertNotIn("auth.openai.com", error)

    def test_a_settings_file_codex_cannot_read_is_named_and_set_aside_only_on_the_button(self):
        self.settings.write_text("model = [unterminated\n")
        (self.bin / "settings_error").write_text(f"Error loading configuration: {self.settings}:1:22: unclosed array, expected `]`\n")
        seen = self.setup.state()
        self.assertEqual(seen["step"], "config")
        self.assertIn("第 1 行", seen["error"])
        self.assertTrue(self.settings.exists())
        (self.bin / "settings_error").unlink()
        self.press()
        self.assertFalse(self.settings.exists())
        kept = list(self.codex_home.glob("config.toml.tako-*"))
        self.assertEqual([path.read_text() for path in kept], ["model = [unterminated\n"])
        self.assertEqual(self.companion.submitted, ["start_over"])
        self.assertEqual(self.until(lambda s: True, "")["step"], "login")

    def test_another_settings_file_is_not_offered_to_be_moved(self):
        other = self.home / "project/.codex/config.toml"
        (self.bin / "settings_error").write_text(f"Error loading configuration: {other}:3:1: nope\n")
        self.assertEqual(self.setup.state()["step"], "login")

    def test_a_login_failing_at_the_settings_file_turns_into_that_step(self):
        self.assertEqual(self.setup.state()["step"], "login")
        self.settings.write_text("x")
        (self.bin / "settings_error").write_text(f"Error loading configuration: {self.settings}:2:5: unknown variant\n")
        self.press()
        self.assertEqual(self.until(lambda s: not s["busy"], "the end")["step"], "config")

    def test_a_codex_from_npm_finds_the_node_next_to_it_even_if_installed_since_the_app_started(self):
        env = first_run._with_its_folder(str(self.codex))
        self.assertTrue(env["PATH"].startswith(f"{self.bin}{os.pathsep}"))


class OwnKey(unittest.TestCase):
    """Someone without ChatGPT gives Tako a DeepSeek or Qwen key instead. The service is never called: `check` stands in for it."""

    def setUp(self):
        LoginStep.setUp(self)
        self.checked = []
        real = provider.check
        def check(service, key, base_url="", model=""):
            self.checked.append((service, key))
            if key == "wrong":
                return "这个 key 不对，或者已经停用了。", []
            if service == "custom" and not model:
                return "选一个模型。", ["claude-sonnet-5-5", "gpt-6.1-sol"]
            return "", []
        provider.check = check
        self.addCleanup(setattr, provider, "check", real)

    def test_a_good_key_is_kept_for_the_owner_alone_and_the_server_starts_again(self):
        self.assertEqual(self.setup.state()["step"], "login")
        self.assertTrue(self.setup.use_key("deepseek", "  sk-good  "))
        self.assertEqual(self.checked, [("deepseek", "sk-good")])
        self.assertEqual(oct(brain.FILE.stat().st_mode & 0o777), "0o600")
        self.assertEqual(self.companion.submitted, ["start_over"])
        seen = self.setup.state()
        self.assertEqual((seen["step"], seen["service"]), ("ready", "deepseek"))  # Not logged in to ChatGPT, and no need to be.
        self.assertEqual(provider.model(), "deepseek-flash")

    def test_switching_preserves_the_previous_provider_until_confirmed(self):
        self.assertTrue(self.setup.use_key("deepseek", "sk-good"))
        self.setup.choose()
        self.assertFalse(self.setup.use_key("qwen", "wrong"))
        self.assertEqual(provider.current()["preset"], "deepseek")
        (self.bin / "fails_with").write_text("Token exchange failed")
        self.setup.next_step()
        end = time.monotonic() + 6
        while self.setup.working and time.monotonic() < end:
            time.sleep(0.02)
        self.assertFalse(self.setup.working)
        self.assertTrue(self.setup.state()["choosing"])
        self.assertEqual(provider.current()["preset"], "deepseek")
        (self.bin / "logged_in").write_text("")
        self.setup.next_step()
        self.assertIsNone(provider.current())
        self.assertEqual(self.setup.state()["step"], "ready")

    def test_a_wrong_key_says_so_and_keeps_nothing(self):
        self.assertFalse(self.setup.use_key("qwen", "wrong"))
        self.assertIsNone(provider.current())
        self.assertEqual(self.companion.submitted, [])
        self.assertEqual(self.setup.state()["error"], "这个 key 不对，或者已经停用了。")

    def test_only_the_services_it_knows(self):
        self.assertFalse(self.setup.use_key("somewhere", "sk-good"))
        self.assertFalse(self.setup.use_key("deepseek", ""))
        self.assertEqual(self.checked, [])

    def test_a_key_the_service_stops_taking_asks_for_a_new_one(self):
        self.setup.use_key("qwen", "sk-good")
        self.setup.logged_out()  # What a turn does when the model says unauthorized.
        seen = self.setup.state()
        self.assertEqual((seen["step"], seen["service"]), ("key", "qwen"))
        self.assertTrue(self.setup.use_key("qwen", "sk-new"))
        self.assertEqual(self.setup.state()["step"], "ready")

    def test_the_legacy_chatgpt_route_does_not_discard_a_working_key_on_cancel(self):
        self.setup.use_key("deepseek", "sk-good")
        before = brain.FILE.read_bytes()
        self.setup.use_login()
        LoginStep.until(self, lambda s: s.get("link"), "the ChatGPT authorization page")
        self.setup.cancel()
        LoginStep.until(self, lambda s: not s["busy"], "login cancelled")
        self.assertEqual(brain.FILE.read_bytes(), before)
        self.setup.close()
        self.assertEqual(self.setup.state()["service"], "deepseek")
        (self.bin / "logged_in").touch()
        self.setup.use_login()
        self.assertIsNone(provider.current())
        self.assertEqual(self.setup.state()["step"], "ready")

    def test_a_key_kept_in_the_owners_own_env_file(self):
        env = self.home / "keys.env"
        env.write_text('OTHER=x\nexport DEEPSEEK_API_KEY="sk-from-file"\n')
        brain.CONFIG = {"provider": {"preset": "deepseek", "key_file": f"{env}#DEEPSEEK_API_KEY", "model": "deepseek-v4-pro"}}
        found = provider.current()
        self.assertEqual((found["key"], found["model"], found["base_url"]), ("sk-from-file", "deepseek-v4-pro", "https://api.deepseek.com/v1"))
        self.assertEqual(self.setup.state()["step"], "ready")
        env.write_text("OTHER=x\n")
        self.assertEqual(self.setup.state()["step"], "key")  # The line went away: ask for one rather than start a server that can't answer.

    def test_codex_gets_the_service_but_never_the_key_as_an_argument(self):
        self.setup.use_key("qwen", "sk-secret")
        args = provider.codex_args()
        self.assertNotIn("sk-secret", " ".join(args))
        self.assertIn('model_providers.tako.wire_api="responses"', args)
        self.assertIn('model_providers.tako.base_url="https://dashscope.aliyuncs.com/compatible-mode/v1"', args)
        self.assertEqual(provider.codex_env(), {"TAKO_PROVIDER_KEY": "sk-secret"})

    def test_a_relay_lists_its_models_then_runs_the_one_picked(self):
        self.assertFalse(self.setup.use_key("custom", "sk-relay", "relay.example.com"))
        seen = self.setup.state()
        self.assertEqual((seen["error"], seen["models"]), ("选一个模型。", ["claude-sonnet-5-5", "gpt-6.1-sol"]))
        self.assertTrue(self.setup.use_key("custom", "sk-relay", "relay.example.com", "gpt-6.1-sol"))
        found = provider.current()
        self.assertEqual((found["base_url"], found["model"], found["key"]), ("https://relay.example.com/v1", "gpt-6.1-sol", "sk-relay"))
        self.assertEqual(self.setup.state()["service"], "custom")
        self.assertIn('model_providers.tako.base_url="https://relay.example.com/v1"', provider.codex_args())

    def test_ambiguous_urls_and_stale_relay_destinations_cannot_receive_a_key(self):
        from unittest.mock import patch
        key = self.id()
        for url in ("http://api.deepseek.com/v1", "file:///models", "https://api.deepseek.com@api.moonshot.cn/v1",
                    "https://api.moonshot.cn/v1?key=", "https://api.moonshot.cn:90000", "https://{api.deepseek.com,api.moonshot.cn}"):
            with self.subTest(url=url), patch.object(subprocess, "run", side_effect=AssertionError("unexpected probe")):
                self.assertFalse(provider.address(url))
                self.assertEqual(provider._curl(url, key), (0, ""))
        for name, preset in provider.PRESETS.items():
            bad = provider.PRESETS["kimi" if name != "kimi" else "glm"]["base_url"]
            brain.save({"kind": "provider", "key": key, "preset": name, "base_url": bad})
            self.assertEqual(provider.current()["base_url"], preset["base_url"])
            self.assertNotIn(bad, " ".join(provider.codex_args()))
            self.assertNotIn(key, " ".join(provider.codex_args()))
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "{}\\n200", "")) as invoked:
            provider._curl(provider.PRESETS["qwen"]["base_url"], key, "{}")
            command = invoked.call_args.args[0]
            self.assertEqual(command[1], "-q")
            self.assertNotIn(key, " ".join(command))
            self.assertIn(key, invoked.call_args.kwargs["input"])

    def test_whatever_address_people_paste_becomes_the_api_root(self):
        for pasted, root in (("relay.example.com", "https://relay.example.com/v1"), ("https://relay.example.com/", "https://relay.example.com/v1"),
                             ("https://relay.example.com/v1/chat/completions", "https://relay.example.com/v1"), ("https://x.example.com/api/v3", "https://x.example.com/api/v3"),
                             ("http://127.0.0.1:3000/v1/responses", "http://127.0.0.1:3000/v1")):
            self.assertEqual(provider.address(pasted), root)

    def test_without_a_key_nothing_changes(self):
        self.assertEqual(provider.codex_args(), [])
        self.assertEqual(provider.codex_env(), {})
        self.assertEqual(provider.model(), provider.MODEL)


QODER = r'''#!/bin/sh
here="$(dirname "$0")"
[ "$1" = "status" ] || exit 0
[ -f "$here/qoder_logged_in" ] && { echo "Version: 1.1.71"; echo "Username: someone"; exit 0; }
echo "Account: Not logged in"
'''


class FakeSignIn:
    """What WorkBuddy's own sign-in does for these scenes: shows a page, and either lands a login in Tako's own home or says why not."""
    outcome = True

    def __init__(self, on_url=None):
        self.on_url, self.failed, self.cancelled = on_url, "等了五分钟，浏览器那边没有完成。", False

    def run(self):
        if self.on_url:
            self.on_url("https://example.invalid/login")
        if FakeSignIn.outcome:
            login = office.WORKBUDDY_OWN / office._LOGIN_FILE
            login.parent.mkdir(parents=True, exist_ok=True)
            login.write_text(json.dumps({"auth": {"accessToken": "never read", "expiresAt": (time.time() + 86400) * 1000}}))
        return FakeSignIn.outcome

    def accept(self):
        office._wb_keep(own=True, refused=None)

    def cancel(self):
        self.cancelled = True


class Applications(unittest.TestCase):
    def test_qoder_never_runs_another_products_identically_named_component(self):
        from unittest.mock import patch
        folder = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        own = folder / ".qoder-cn"
        binary = own / "bin/qoderclicn"
        binary.parent.mkdir(parents=True)
        foreign = folder / "QwenWorkCN.app/Contents/Resources/bin/qoderclicn"
        foreign.parent.mkdir(parents=True)
        shutil.copy2(sys.executable, foreign)
        binary.symlink_to(foreign)
        with patch.multiple(office, QODER_HOME=own, QODER_APP=folder / "Qoder CN.app"):
            self.assertIsNone(office._qoder_cli())
            binary.unlink()
            binary.mkdir()
            actual = binary / "qoderclicn-1.1.62"
            shutil.copy2(sys.executable, actual)
            self.assertEqual(office._qoder_cli(), actual)
            with self.assertRaises(office.RuntimeErrorCode):
                office.command({"id": "qwenwork", "cli": str(actual)}, tools=True)


class OfficeSocket(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from unittest.mock import patch
        home = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory(prefix="tako-", dir="/tmp")))
        self.long_path = home / ("长" * 36) / "office-tools.sock"
        self.assertLess(len(str(self.long_path)), 104)
        self.assertGreater(len(os.fsencode(self.long_path)), 103)
        self.enterContext(patch.multiple(office, SOCKET=self.long_path, SESSIONS=home / "sessions",
                                         clear_records=lambda _: None, end_agents=lambda: None,
                                         problem=lambda _: None))

    async def test_long_home_keeps_tool_sockets_private_and_removes_them_at_exit(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        sockets = []
        for _ in range(2):
            runtime = office.AcpRuntime({})
            self.addAsyncCleanup(runtime.close)
            await runtime.start()
            agent = SimpleNamespace(system="", tools=True, request=AsyncMock(return_value={"sessionId": "one"}))
            await runtime._session(agent, [{"name": "test", "description": "list only", "inputSchema": {}}])
            server = agent.request.await_args.args[1]["mcpServers"][0]
            env = {row["name"]: row["value"] for row in server["env"]}
            path = pathlib.Path(env["TAKO_TOOLS_SOCKET"])
            self.assertEqual(path.parent.stat().st_uid, os.getuid())
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            sockets.append((runtime, path, env["TAKO_TOOLS_TOKEN"]))
        self.assertNotEqual(sockets[0][1].parent, sockets[1][1].parent)
        for runtime, path, token in sockets:
            for _, _, key in sockets:
                reader, writer = await asyncio.open_unix_connection(path)
                writer.write(json.dumps({"op": "list", "token": key}).encode() + b"\n")
                answer = json.loads(await asyncio.wait_for(reader.readline(), 2))
                writer.close()
                await writer.wait_closed()
                self.assertEqual("tools" in answer, key == token)
            await runtime.close()
            self.assertFalse(path.parent.exists())

    async def test_failed_socket_start_leaves_no_temporary_directory(self):
        from unittest.mock import patch
        runtime = office.AcpRuntime({})
        with patch("office.asyncio.start_unix_server", side_effect=OSError("cannot listen")) as listen:
            with self.assertRaises(OSError):
                await runtime.start()
        path = pathlib.Path(listen.await_args.kwargs["path"])
        self.assertFalse(path.parent.exists())


class OfficeLogin(unittest.TestCase):
    """Someone with WorkBuddy or Qoder and nothing else uses its login: no Codex, no key. Whether it is logged in is read from disk."""

    def setUp(self):
        LoginStep.setUp(self)
        self.login = self.home / "workbuddy-desktop.info"
        qoder = self.bin / "qoderclicn"
        qoder.write_text(QODER)
        qoder.chmod(qoder.stat().st_mode | stat.S_IEXEC)
        self.own = self.home / "own"
        for name, value in (("installed", lambda: ["workbuddy", "qoder"]), ("WORKBUDDY_LOGIN", self.login), ("_qoder_cli", lambda: qoder),
                            ("WORKBUDDY_OWN", self.own), ("WORKBUDDY_STATE", self.home / "workbuddy-login.json"), ("WorkBuddyLogin", FakeSignIn)):
            self.addCleanup(setattr, office, name, getattr(office, name))
            setattr(office, name, value)
        FakeSignIn.outcome = True

    def settle(self):
        """The sign-in runs on a thread of its own, as the browser does."""
        end = time.time() + 5
        while self.setup.working and time.time() < end:
            time.sleep(0.02)
        self.assertIsNone(self.setup.working)

    def workbuddy_logged_in(self, days=20):
        self.login.write_text(json.dumps({"auth": {"accessToken": "never read", "expiresAt": (time.time() + days * 86400) * 1000, "refreshExpiresAt": (time.time() + days * 86400) * 1000}}))

    def test_the_login_step_offers_what_is_on_this_mac(self):
        seen = self.setup.state()
        self.assertEqual(seen["step"], "login")
        self.assertEqual([o["id"] for o in seen["offices"]], ["workbuddy", "qoder"])

    def test_without_codex_the_first_card_is_still_the_one_question(self):
        first_run._installed = lambda: []
        seen = self.setup.state()
        self.assertEqual(seen["step"], "login", "no card about Codex before the owner has picked a way in")
        self.assertEqual(seen["offices"][0]["name"], "WorkBuddy")

    def test_an_office_agent_that_says_no_names_itself(self):
        self.assertTrue(self.setup.use_office("qoder"))
        self.settle()
        seen = self.setup.state()
        self.assertEqual(seen["error_for"], "qoder", "the error goes on that row")

    def test_a_good_login_is_kept_and_the_brain_starts_again_without_codex(self):
        self.workbuddy_logged_in()
        provider.save("deepseek", "sk-old")
        self.assertTrue(self.setup.use_office("workbuddy"))
        self.assertEqual(self.companion.submitted, ["start_over"])
        self.assertIsNone(provider.current(), "one brain at a time")
        first_run._installed = lambda: []
        seen = self.setup.state()
        self.assertEqual((seen["step"], seen["service"]), ("ready", "workbuddy"))

    def test_an_expired_login_goes_to_the_browser_and_a_sign_in_that_does_not_finish_keeps_nothing(self):
        self.workbuddy_logged_in(days=-1)
        FakeSignIn.outcome = False
        self.assertTrue(self.setup.use_office("workbuddy"), "the browser is the one step: nothing to read or paste first")
        self.settle()
        self.assertEqual(self.setup.link, "", "the page is only kept while the sign-in waits")
        self.assertIn("没有完成", self.setup.state()["error"])
        self.assertEqual(self.setup.state()["error_for"], "workbuddy")
        self.assertIsNone(office.current())
        self.assertNotIn("start_over", self.companion.submitted)

    def test_never_logged_in_goes_to_the_browser_too(self):
        self.assertIn("登录一次", office.problem({"id": "workbuddy"}))
        self.assertTrue(self.setup.use_office("workbuddy"))
        self.settle()
        self.assertEqual(office.current()["id"], "workbuddy")
        self.assertEqual(self.setup.state()["step"], "ready")
        self.assertTrue(office.workbuddy_own())

    def test_a_logged_out_desktop_app_is_not_a_login(self):
        self.workbuddy_logged_in()
        self.login.with_name(self.login.name + ".logged-out").write_text("")
        self.assertIn("登录一次", office.problem({"id": "workbuddy"}))

    def test_a_token_only_the_desktop_app_can_open_is_not_borrowed_whatever_it_is_called_next_time(self):
        for kept in ({"$wbEncrypted": 1, "envelope": "AAAA"}, {"anything": "else"}, ["a", "list"], None):
            self.login.write_text(json.dumps({"auth": {"accessToken": kept, "refreshToken": kept, "expiresAt": (time.time() + 86400) * 1000}}))
            self.assertIn("登录一次", office.problem({"id": "workbuddy"}), repr(kept))
        self.workbuddy_logged_in()
        self.assertEqual(office.problem({"id": "workbuddy"}), "")

    def test_a_login_the_agent_turned_down_is_not_asked_again_until_the_desktop_app_writes_it_anew(self):
        self.workbuddy_logged_in()
        office.refused({"id": "workbuddy"})
        self.assertIn("登录一次", office.problem({"id": "workbuddy"}))
        office._wb_keep(refused=time.time() - 100)
        self.workbuddy_logged_in()  # the desktop app signed in again
        self.assertEqual(office.problem({"id": "workbuddy"}), "")

    def test_its_own_login_is_the_one_in_use_once_it_exists_and_only_signing_in_clears_a_refusal(self):
        argv, env, _ = office.command({"id": "workbuddy"}, tools=False)
        self.assertNotIn("HOME", env, "until then it is on the login its desktop app keeps")
        self.assertTrue(self.setup.use_office("workbuddy"))
        self.settle()
        argv, env, _ = office.command({"id": "workbuddy"}, tools=False)
        self.assertEqual(env["HOME"], str(self.own))
        self.assertEqual(office.problem({"id": "workbuddy"}), "")
        office.refused({"id": "workbuddy"})
        self.assertIn("登录一次", office.problem({"id": "workbuddy"}))
        (self.own / office._LOGIN_FILE).touch()  # the agent refreshing it itself is not a new sign-in
        self.assertIn("登录一次", office.problem({"id": "workbuddy"}))
        self.setup.logged_out()
        self.setup.next_step()
        self.settle()
        self.assertEqual(office.problem({"id": "workbuddy"}), "")

    def test_qoder_asks_its_own_status(self):
        self.assertTrue(self.setup.use_office("qoder"))
        self.settle()
        self.assertIn("Qoder", self.setup.state()["error"])
        self.assertIsNone(office.current())
        (self.bin / "qoder_logged_in").write_text("")
        self.assertTrue(self.setup.use_office("qoder"))
        self.assertEqual(self.setup.state()["step"], "ready")


    def test_two_clients_status_json_is_not_a_search_for_an_english_label(self):
        # Only the status and version from the real CLI responses are kept. Both text and
        # JSON status --output json can exit successfully even when there is no account.
        for version in ("1.1.62", "1.1.71"):
            for signed, expected in ((True, "ready"), (False, "signed_out")):
                body = json.dumps({"logged_in": signed, "version": version})
                self.assertEqual(office._status_result(body, "", 0), expected)
                self.assertEqual(office._status_result("", body, 0), expected)
        self.assertEqual(office._status_result("", "", 0), "unknown")
        self.assertEqual(office._status_result("", "", 1), "failed")
        self.assertEqual(office._status_result("", "Account: Not logged in", 0), "signed_out")
        self.assertEqual(office.failure_info("login: fetch failed: ECONNRESET"), "httpConnectionFailed")

    def test_a_qwenwork_choice_cannot_use_qoder_even_if_qoder_is_ready(self):
        from unittest.mock import patch
        (self.bin / "qoder_logged_in").touch()
        self.assertTrue(self.setup.use_office("qoder"))
        before = brain.FILE.read_bytes()
        self.setup.choose()
        with patch.object(office, "_qoder_cli", side_effect=AssertionError("other client")), \
             patch.object(office, "installed", return_value=["qwenwork"]):
            self.assertFalse(self.setup.use_office("qwenwork"))
            self.assertEqual(self.setup.state()["error_for"], "qwenwork")
            self.assertEqual(brain.FILE.read_bytes(), before)
        self.setup.close()
        self.assertEqual(self.setup.state()["service"], "qoder")

    def test_both_legacy_qwenwork_records_stay_inactive_until_a_real_choice(self):
        from unittest.mock import patch
        for profile in ({}, {"profile": "desktop"}, {"profile": "shared"}):
            with self.subTest(profile=profile):
                brain.save({"kind": "acp", "agent": "qwenwork", **profile})
                before = brain.FILE.read_bytes()
                with patch.object(office, "_qoder_cli", side_effect=AssertionError("crossed accounts")), \
                     patch.object(office, "installed", return_value=["workbuddy"]):
                    fresh = first_run.Setup(self.companion)
                    fresh.adopt = True
                    state = fresh.state()
                    self.assertEqual(state["step"], "login")
                    self.assertIn("千问办公", state["error"])
                    self.assertNotIn("qwenwork", [o["id"] for o in state["offices"]])
                    self.assertNotEqual(office.office_status(office.current())[0], "ready")
                    with self.assertRaises(office.RuntimeErrorCode):
                        office.command(office.current(), tools=True)
                    self.assertEqual(before, brain.FILE.read_bytes())
                    self.assertFalse(fresh.finding)

    def test_only_qoder_binary_is_used_and_never_after_a_timeout(self):
        from unittest.mock import patch
        (self.bin / "qoder_logged_in").touch()
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired(["status"], 6)) as run:
            self.assertFalse(self.setup.use_office("qoder"))
            self.assertEqual(run.call_count, 1)
            self.assertIsNone(self.setup.working)
            self.assertIn("较慢", self.setup.failed)
        self.assertTrue(self.setup.use_office("qoder"))
        argv, env, root = office.command(office.current(), tools=True)
        self.assertEqual(pathlib.Path(argv[0]), self.bin / "qoderclicn")
        self.assertEqual(env["QODERCN_CONFIG_DIR"], env["QODER_CONFIG_DIR"])
        self.assertEqual(root, office.QODER_HOME)

    def test_explicit_codex_cannot_be_replaced_by_office_after_logout(self):
        self.workbuddy_logged_in()
        brain.save({"kind": "codex"})
        self.setup.adopt = True
        self.assertEqual(self.setup.state()["step"], "login")
        self.assertFalse(self.setup.finding)
        self.assertEqual(brain.current()["kind"], "codex")

    def test_inherited_credentials_do_not_override_the_selected_account(self):
        from unittest.mock import patch
        names = ("QODERCN_PERSONAL_ACCESS_TOKEN", "QODER_SERVICE_ACCOUNT_KEY", "CODEBUDDY_API_KEY",
                 "ANTHROPIC_AUTH_TOKEN", "TAKO_PROVIDER_KEY", "OPENAI_API_KEY")
        with patch.dict(os.environ, dict.fromkeys(names, self.id())):
            argv, env, _ = office.command({"id": "qoder"}, tools=False)
            self.assertFalse(set(names).intersection(office._environment(env)))
            self.assertFalse(set(names).intersection(first_run._with_its_folder(self.codex)))
            self.assertNotIn(self.id(), argv)
        self.assertEqual(pathlib.Path(argv[0]), self.bin / "qoderclicn")

    def test_a_damaged_selection_never_activates_a_different_login(self):
        (self.bin / "logged_in").touch()
        for value in ("{", '{"kind":"acp","agent":"qwen"}', '{"kind":"provider","preset":"qwenwork"}'):
            with self.subTest(value=value):
                brain.FILE.write_text(value)
                self.assertEqual(self.setup.state()["step"], "login")
                self.assertEqual(brain.FILE.read_text(), value)
                with self.assertRaises(office.RuntimeErrorCode):
                    asyncio.run(office.brain_runtime(None).start())

    def test_invalid_workbuddy_state_is_not_a_working_login(self):
        for text in ("{", "{}", '{"auth":{}}'):
            self.login.write_text(text)
            self.assertNotEqual(office.office_status({"id": "workbuddy"})[0], "ready")

    def test_a_running_job_keeps_its_account_until_it_finishes(self):
        self.workbuddy_logged_in()
        self.assertTrue(self.setup.use_office("workbuddy"))
        before = brain.FILE.read_bytes()
        self.companion.active = [self.id()]
        self.setup.choose()
        self.assertFalse(self.setup.use_office("qoder"))
        self.assertFalse(self.setup.use_key("qwen", self.id()))
        self.setup.next_step()
        self.assertIn("任务", self.setup.failed)
        self.assertFalse(self.setup.working)
        self.assertEqual(before, brain.FILE.read_bytes())

    def test_a_slow_status_never_holds_the_desktop_loop_or_changes_a_new_choice(self):
        from unittest.mock import patch
        office.save("qoder")
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        def inspect(found):
            started.set()
            release.wait(4)
            finished.set()
            return "signed_out", "Qoder"
        async def on_loop():
            first = self.setup.state()
            self.assertEqual(first["step"], "finding")
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            for _ in range(4):
                self.assertEqual(self.setup.state()["step"], "finding")
            self.assertFalse(finished.is_set())
            self.setup.choose()
            brain.save({"kind": "codex"})
            self.setup.close()
        with patch.object(office, "office_status", side_effect=inspect) as status:
            try:
                asyncio.run(on_loop())
            finally:
                release.set()
                finished.wait(2)
            self.assertEqual(status.call_count, 1)
            self.assertIsNone(self.setup.office_seen[1])
            self.assertEqual(brain.current(), {"kind": "codex"})

    def test_a_late_check_cannot_replace_an_explicit_choice_or_reopen_the_panel(self):
        from unittest.mock import patch
        self.workbuddy_logged_in()
        self.setup.choose()
        checked, release = threading.Event(), threading.Event()
        original = office.for_setup
        def blocked(*args, **kwargs):
            result = original(*args, **kwargs)
            checked.set()
            release.wait(5)
            return result
        with patch.object(office, "for_setup", blocked):
            worker = threading.Thread(target=self.setup.use_office, args=("workbuddy",))
            worker.start()
            try:
                self.assertTrue(checked.wait(3))
                self.setup.close()
            finally:
                release.set()
                worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(office.current())
        self.assertFalse(self.setup.choosing)
        self.assertFalse(self.companion.submitted)

    def test_not_on_this_mac_is_not_offered(self):
        self.assertFalse(self.setup.use_office("qwenwork"))
        self.assertIsNone(office.current())

    def test_a_turn_turned_away_brings_the_step_back_with_one_button_and_it_signs_in(self):
        self.workbuddy_logged_in()
        self.setup.use_office("workbuddy")
        self.setup.logged_out()  # what a turn does when the agent says its login won't do, whatever the file looks like
        seen = self.setup.state()
        self.assertEqual(seen["step"], "office")
        self.assertIn("登录一次", seen["error"])
        self.assertEqual(seen["action"], "登录一次")
        self.setup.next_step()  # 登录一次
        self.settle()
        self.assertEqual(self.setup.state()["step"], "ready")
        self.assertIn("start_over", self.companion.submitted)


class OfficeSignIn(unittest.TestCase):
    """WorkBuddy's own sign-in, run for real against a stand-in for its agent: the page it opens, where the login lands, and what it says when it doesn't."""
    AGENT = '''#!/usr/bin/env python3
import json, os, sys, pathlib
for line in sys.stdin:
    m = json.loads(line)
    if m["method"] == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"authMethods": [{"id": "external"}]}}), flush=True)
    elif m["method"] == "authenticate":
        print(json.dumps({"jsonrpc": "2.0", "method": "_codebuddy.ai/authUrl", "params": {"authUrl": "https://example.invalid/login?state=1"}}), flush=True)
        if os.environ.get("FAKE_SIGN_IN") == "exit":
            sys.exit(1)
        if os.environ.get("FAKE_SIGN_IN") == "fails":
            print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32000, "message": "TimeoutError"}}), flush=True)
        else:
            where = pathlib.Path(os.environ["HOME"]) / %r
            where.parent.mkdir(parents=True, exist_ok=True)
            where.write_text("{}")
            print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {}}), flush=True)
'''

    def setUp(self):
        self.home = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        app = self.home / "WorkBuddy.app"
        (app / "Contents/MacOS").mkdir(parents=True)
        (app / "Contents/MacOS/Electron").write_text(self.AGENT % str(office._LOGIN_FILE))
        (app / "Contents/MacOS/Electron").chmod(0o755)
        cli = app / "Contents/Resources/app.asar.unpacked/cli/bin/codebuddy"
        cli.parent.mkdir(parents=True)
        cli.write_text("")
        for name, value in (("WORKBUDDY_APP", app), ("WORKBUDDY_CLI", cli), ("WORKBUDDY_OWN", self.home / "own"), ("WORKBUDDY_STATE", self.home / "state.json"),
                            ("RUNNING", self.home / "running.json"), ("RUNTIME", self.home)):
            self.addCleanup(setattr, office, name, getattr(office, name))
            setattr(office, name, value)
        self.addCleanup(os.environ.pop, "FAKE_SIGN_IN", None)

    def test_the_agent_opens_the_page_and_the_login_it_makes_in_tako_s_home_becomes_the_one_in_use(self):
        pages = []
        signing = office.WorkBuddyLogin(on_url=pages.append)
        self.assertTrue(signing.run())
        self.assertFalse(office.workbuddy_own())
        signing.accept()
        self.assertEqual(pages, ["https://example.invalid/login?state=1"])
        self.assertTrue((self.home / "own" / office._LOGIN_FILE).exists(), "in Tako's home, not the one its desktop app keeps")
        self.assertTrue(office.workbuddy_own())

    def test_a_sign_in_that_times_out_says_so_and_changes_nothing(self):
        os.environ["FAKE_SIGN_IN"] = "fails"
        signing = office.WorkBuddyLogin()
        self.assertFalse(signing.run())
        self.assertIn("没能完成登录", signing.failed)
        self.assertFalse(office.workbuddy_own())

    def test_agent_exit_after_initialize_reports_failure_and_closes_pipes(self):
        os.environ["FAKE_SIGN_IN"] = "exit"
        signing = office.WorkBuddyLogin()
        signing.PATIENCE = 3
        self.assertFalse(signing.run())
        self.assertFalse(signing.cancelled)
        self.assertIn("没能完成登录", signing.failed)
        self.assertIsNotNone(signing.process.returncode)
        self.assertTrue(signing.process.stdin.closed and signing.process.stdout.closed)


if __name__ == "__main__":
    unittest.main(verbosity=1)
