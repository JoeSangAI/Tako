"""Run with the packaged Windows interpreter in a new, private temporary home."""
import json
import os
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
import sysconfig
import tempfile
import threading

if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("Use python/python.exe from the unpacked Windows build.")
    with tempfile.TemporaryDirectory() as d:
        os.environ.update(TAKO_HOME=d, CODEX_HOME=str(Path(d) / "codex"), TAKO_FEEDBACK_URL="",
                          OPENAI_API_KEY="", CODEX_API_KEY="", PYTHONDONTWRITEBYTECODE="1")
        import feedback
        import provider
        from prompts import TOOLS, BRAIN_CONFIG, PROMPT
        from settings import RUNTIME
        import windows_install

        assert RUNTIME == Path(d)
        assert not BRAIN_CONFIG["features.shell_tool"] and not BRAIN_CONFIG["features.plugins"]
        tools = {entry["name"]: entry for entry in TOOLS}
        assert set(tools) == {"look_at_window", "list_windows", "look_at_file", "operate_window", "fill_input"}
        assert all(term not in PROMPT for term in ("point_at", "mdfind", "run_in_app", "Finder", "AppleScript", "@@"))
        schema = tools["operate_window"]["inputSchema"]["properties"]["steps"]["items"]["properties"]
        assert set(schema["action"]["enum"]) == {"click", "choose", "type", "wait"}
        assert "keys" not in schema and "files" not in tools["fill_input"]["inputSchema"]["properties"]

        # Exercise both system-curl request shapes against loopback. No key,
        # vendor, user profile or model access is required.
        requests = []

        class Listener(BaseHTTPRequestHandler):
            def record(self):
                content = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                requests.append((self.command, self.path, content, "Authorization" in self.headers))
                self.send_response(204)
                self.end_headers()
            do_GET = do_POST = record

            def log_message(self, *args):
                pass

        timing = feedback.TurnTiming("provider")
        timing.change("queue", -1)
        with HTTPServer(("127.0.0.1", 0), Listener) as http:
            thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                origin = "http://127.0.0.1:%d" % http.server_port
                timing.change("prepare", -1)
                timing.change("tool", 1)
                assert provider._curl(origin + "/models", "")[0] == 0
                assert not requests
                local_key = secrets.token_urlsafe(32)
                assert provider._curl(origin + "/models", local_key)[0] == 204
                timing.change("tool", 1)
                timing.change("tool", -1)
                assert provider._curl(origin + "/responses", local_key, "{}")[0] == 204
                timing.change("tool", -1)
            finally:
                http.shutdown()
                thread.join(2)
        assert requests == [("GET", "/models", b"", True), ("POST", "/responses", b"{}", True)]
        fields = dict(timing.fields())
        assert abs(fields.pop("elapsed") - sum(fields.values())) < 0.00001
        assert set(fields) <= {"queue", "prepare", "tool", "runtime"}
        if len(sys.argv) > 1:
            release = json.loads(Path(sys.argv[1]).read_text("utf-8"))
            for target in ("win-amd64", "win-arm64"):
                asset = windows_install.release_asset(release, target)
                assert asset["digest"].startswith("sha256:")
        print(json.dumps({"ok": True, "python": sys.version.split()[0], "platform": sysconfig.get_platform(),
                          "tools": len(tools), "loopback": len(requests), "external": 0}))
