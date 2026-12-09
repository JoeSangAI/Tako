#!/usr/bin/env python3
"""A real turn on the WorkBuddy installed on this Mac, started exactly the way Tako starts it (`office.command`), before every release.

WorkBuddy updates itself, and a new version has twice changed what Tako depended on (how its agent is started, what its login file holds).
Nothing here knows either: it asks whether the agent starts, takes the login Tako would use, and answers one short question.
No WorkBuddy on this Mac: skipped (exit 0). Anything else that doesn't answer: exit 1, and the release stops.

    python3 scripts/check_workbuddy.py              the check
    python3 scripts/check_workbuddy.py --sign-in    first signs WorkBuddy in for Tako (the panel's "登录一次", by the same code) if it isn't, then the check

The check needs a login Tako can use, as any owner does; on a new Mac, or after WorkBuddy changed how it keeps its own, `--sign-in` is the one step.
"""
from __future__ import annotations

import json
import os
import plistlib
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources" / "brain"))
import office  # noqa: E402

FOUND = {"id": "workbuddy", **office.AGENTS["workbuddy"]}
QUESTION = "只回复两个字：你好"


def version():
    with open(office.WORKBUDDY_APP / "Contents/Info.plist", "rb") as handle:
        return str(plistlib.load(handle).get("CFBundleShortVersionString") or "?")


def fail(why):
    print(f"WorkBuddy check FAILED: {why}", file=sys.stderr)
    sys.exit(1)


def main():
    if "workbuddy" not in office.installed():
        print("WorkBuddy is not installed on this Mac: check skipped.")
        return
    seen = f"WorkBuddy {version()}, {'its own login in Tako' if office.workbuddy_own() else 'the login its desktop app keeps'}"
    problem = office.problem(FOUND)
    if problem and "--sign-in" in sys.argv:
        print("Signing WorkBuddy in for Tako: the browser opens on its own page (if it doesn't, use the link below); five minutes.", flush=True)
        signing = office.WorkBuddyLogin(on_url=lambda url: print(f"  {url}", flush=True))
        if not signing.run():
            fail(f"{seen}: the sign-in did not finish: {signing.failed}")
        seen = f"WorkBuddy {version()}, its own login in Tako"
        problem = office.problem(FOUND)
    if problem:
        fail(f"{seen}: Tako cannot use the login: {problem}  (run: python3 scripts/check_workbuddy.py --sign-in)")
    argv, env, _ = office.command(FOUND, tools=False)
    sessions = Path(os.environ.get("TMPDIR") or "/tmp") / "tako-workbuddy-check"
    sessions.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                               env=office._environment(env), cwd=str(sessions), start_new_session=True)
    lines = queue.Queue()
    threading.Thread(target=lambda: [lines.put(line) for line in process.stdout] or lines.put(None), daemon=True).start()
    said = []

    def ask(number, method, params, patience):
        process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}) + "\n")
        process.stdin.flush()
        end = time.time() + patience
        while time.time() < end:
            try:
                line = lines.get(timeout=1)
            except queue.Empty:
                continue
            if line is None:
                fail(f"{seen}: the agent went away while it was being asked ({method})")
            try:
                message = json.loads(line)
            except ValueError:
                continue
            update = (message.get("params") or {}).get("update") or {}
            if update.get("sessionUpdate") == "agent_message_chunk" and isinstance(update.get("content"), dict):
                said.append(str(update["content"].get("text") or ""))
            if message.get("id") == number:
                return message
        fail(f"{seen}: no answer to {method} in {patience} seconds")

    try:
        answer = ask(1, "initialize", {"protocolVersion": 1}, 90)
        if "error" in answer:
            fail(f"{seen}: initialize refused: {answer['error'].get('message')}")
        answer = ask(2, "session/new", {"cwd": str(sessions), "mcpServers": []}, 120)
        if "error" in answer:
            fail(f"{seen}: no session: {answer['error'].get('message')}")
        answer = ask(3, "session/prompt", {"sessionId": answer["result"]["sessionId"], "prompt": [{"type": "text", "text": QUESTION}]}, 180)
        if "error" in answer:
            kind = (answer["error"].get("data") or {}).get("category")
            fail(f"{seen}: the question was turned away ({kind or answer['error'].get('code')}): {answer['error'].get('message')}")
        if (answer.get("result") or {}).get("stopReason") != "end_turn" or not "".join(said).strip():
            fail(f"{seen}: the question ended as {(answer.get('result') or {}).get('stopReason')} with {len(''.join(said))} characters of answer")
    finally:
        try:
            os.killpg(process.pid, 9)
        except OSError:
            pass
    print(f"WorkBuddy check ok: {seen} answered a real question.")


if __name__ == "__main__":
    main()
