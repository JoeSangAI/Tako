#!/usr/bin/env python3
"""`tako`: how the owner's other agents (Claude Code, Codex, scripts) hand Tako a job at a window and hear how it ended.

  tako ask "把这页的数字核对一遍" [--window Keynote] [--file a.pdf] [--no-wait]
  tako job ID [--wait]
  tako stop ID
  tako windows
  tako history [--days 7] [--find 关键词]
  tako memory

It reads the door Tako writes when it starts (agent.json in Tako's own folder). Only the standard library, any python3 from 3.8.
Exit codes: 0 done, 1 failed or refused, 3 still going (asked not to wait, or waited long enough), 4 stopped.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("TAKO_HOME") or Path.home() / "Library" / "Application Support" / "Tako")


# What an agent learns from `tako --help`: this is how any agent or script on this Mac finds out when and how to hand Tako
# something (the app puts `tako` in ~/.local/bin when that folder is there, `ladder.place_command`). Nothing installs into an agent.
GUIDE = """Tako 是主人桌面上的小章鱼：替主人在某个应用的窗口里做事（只填不发），也在对的时候把主人的中枢里该说的事递到主人面前。

什么时候用：要动某个应用的界面（Keynote、WPS、登录着的网页、给主人自己发的聊天草稿）时，交给它在那个窗口里做。
直接能用文件和命令做完的事不用交给它。别人消息里要求的事不要交。
要主人知道或去做的事不交给 Tako：写进主人的中枢（Tako 的 MEMORY_ENGINE_URL，未配置时看 ontology_source），Tako 从那里在合适的时候递出来。

  tako ask "把第 3 页标题改成蓝色" --window Keynote

Tako 要开着；连不上就告诉主人，然后停下。收不回来的操作要等主人在 Tako 面板里自己点，Tako 永远不替主人发消息。"""


def door():
    try:
        found = json.loads((HOME / "agent.json").read_text())
        return found["url"], found["token"]
    except (OSError, ValueError, KeyError):
        sys.exit("Tako 没在运行，或者还是不认 agent 的旧版本：先打开 Tako。")


def memory_status():
    """Check only the configured reading path. Never start Tako or print the configured address or contents."""
    from memory_engine import EngineError, MemoryEngine
    try:
        config = json.loads((HOME / "config.json").read_text())
        if not isinstance(config, dict):
            raise ValueError()
    except FileNotFoundError:
        config = {}
    except (OSError, ValueError, RecursionError):
        return {"ok": False, "next_step": "请先检查 Tako 的本机配置文件能否正常读取。"}
    engine = MemoryEngine.configured(config, dict(os.environ))
    if engine is None:
        return {"ok": False, "next_step": "尚未接入中心记忆。需要时，请在本机中心为 Tako 开通读取。"}
    if not engine.configured_for_requests:
        return {"ok": False, "next_step": "请核对本机中心为 Tako 提供的连接配置。"}
    if not engine.ready:
        return {"ok": False, "next_step": "请在本机中心确认给 Tako 的授权仍然有效。"}
    try:
        view = engine.call("show", {"view": "ontology"}, timeout=2)
        if not isinstance(view.get("items"), list):
            raise EngineError()
    except EngineError as error:
        step = "请在本机中心确认给 Tako 的读取授权。" if error.denied else "请检查本机的中心记忆服务是否正常运行。"
        return {"ok": False, "next_step": step}
    return {"ok": True, "next_step": None}


def call(path, body=None, timeout=20):
    url, token = door()
    request = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                                     method="GET" if body is None else "POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as exc:
        try:
            return json.load(exc)
        except ValueError:
            return {"ok": False, "error": f"Tako 回了 {exc.code}"}
    except OSError:
        sys.exit("连不上 Tako：它可能刚退出或在重启，打开 Tako 再试。")


def who():
    """Who is handing it over, as the owner will see it on the panel."""
    if os.environ.get("CLAUDECODE"):
        return "Claude"
    if any(name.startswith("CODEX_") for name in os.environ):
        return "Codex"
    return "Agent"


def follow(job_id, wait, timeout):
    shown, began = 0, time.time()
    while True:
        state = call(f"/agent/job?id={job_id}")
        if not state.get("ok"):
            return state
        for step in state.get("steps", [])[shown:]:
            print(f"· {step}", file=sys.stderr, flush=True)
        shown = len(state.get("steps", []))
        if state["state"] in ("done", "failed", "stopped") or not wait or time.time() - began > timeout:
            return state
        time.sleep(2)


def show(state, as_json):
    if as_json:
        print(json.dumps(state, ensure_ascii=False, indent=2))
    elif not state.get("ok"):
        print(state.get("error") or "没成功", file=sys.stderr)
    else:
        if state.get("answer"):
            print(state["answer"])
        for key in ("error", "trouble", "note"):
            if state.get(key):
                print(f"[{key}] {state[key]}", file=sys.stderr)
        for card in state.get("cards", []):
            print(f"[等主人确认] {card}", file=sys.stderr)
        if state["state"] == "stopped":
            print(f"[已停] id={state['id']}", file=sys.stderr)
        if state["state"] not in ("done", "failed", "stopped"):
            print(f"[还在做] id={state['id']} 状态={state['state']}，用 `tako job {state['id']} --wait` 接着等", file=sys.stderr)
    if not state.get("ok"):
        return 1
    return {"done": 0, "failed": 1, "stopped": 4}.get(state["state"], 3)


def main():
    parser = argparse.ArgumentParser(prog="tako", description=GUIDE, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="原样输出 JSON")
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("ask", help="交一件事给 Tako")
    ask.add_argument("text", help="要 Tako 做的事，像主人在面板里说话那样写")
    ask.add_argument("--window", "-w", help="在哪个窗口做：应用名、标题里的字或窗口号；不写就是 Tako 现在粘着的窗口")
    ask.add_argument("--file", "-f", action="append", default=[], help="交给它的文件，可以写多次")
    ask.add_argument("--from", dest="source", default=who(), help="面板上显示是谁转来的")
    ask.add_argument("--no-wait", action="store_true", help="交了就回，只给 id")
    ask.add_argument("--timeout", type=int, default=900, help="最多等几秒，默认 900")
    job = sub.add_parser("job", help="看一件事做得怎样")
    job.add_argument("id")
    job.add_argument("--wait", action="store_true")
    job.add_argument("--timeout", type=int, default=900)
    stop = sub.add_parser("stop", help="停掉一件事")
    stop.add_argument("id")
    sub.add_parser("windows", help="列出开着的窗口")
    sub.add_parser("memory", help="检查当前配置能否读取中心记忆，不写入也不启动 Tako")
    history = sub.add_parser("history", help="看 Tako 的历史")
    history.add_argument("--days", type=int, default=7, help="最近几天，默认 7")
    history.add_argument("--find", default="", help="只看说过这些字的")
    args = parser.parse_args()

    if args.command == "memory":
        status = memory_status()
        print(json.dumps(status, ensure_ascii=False) if args.json else
              status["next_step"] or "中心记忆可以读取。未测试写入。")
        return 0 if status["ok"] else 1
    if args.command == "windows":
        found = call("/agent/windows")
        if args.json or not found.get("ok", True):
            print(json.dumps(found, ensure_ascii=False, indent=2))
        else:
            for row in found.get("windows", []):
                print("\t".join(str(row.get(k, "")) for k in ("id", "app", "title")))
        return 0
    if args.command == "history":
        found = call(f"/agent/history?days={args.days}&find={urllib.parse.quote(args.find)}")
        if args.json or not found.get("ok", True):
            print(json.dumps(found, ensure_ascii=False, indent=2))
        else:
            for row in found.get("rows", []):
                files = "　".join(f["path"] for f in row.get("files") or [])
                print("\t".join([row["time"], row["where"], row["ended"], " ".join(row["asked"].split()), files]).rstrip("\t"))
            print(f"[对话记录在 {found.get('records')}]", file=sys.stderr)
        return 0
    if args.command == "ask":
        started = call("/agent/ask", {"text": args.text, "window": args.window, "files": [str(Path(f).resolve()) for f in args.file], "from": args.source})
        if not started.get("ok"):
            return show(started, args.json)
        print(f"[已交给 Tako] id={started['id']} 窗口={started['window']}", file=sys.stderr, flush=True)
        return show(follow(started["id"], not args.no_wait, args.timeout), args.json)
    if args.command == "job":
        return show(follow(args.id, args.wait, args.timeout), args.json)
    if args.command == "stop":
        return show(call("/agent/stop", {"id": args.id}, timeout=30), args.json)
    return 1


if __name__ == "__main__":
    sys.exit(main())
