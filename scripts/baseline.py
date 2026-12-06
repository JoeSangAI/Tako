#!/usr/bin/env python3
"""The same three window jobs for whichever brain Tako runs on, so a new model is judged against the ones before it. See docs/BASELINE.md.

Run against the Tako that is running now (its brain is what config.json, provider.json or office.json picks):
  scripts/baseline.py --label sonnet --read-window "<a window to read>" --deck <a .key file> [--chat <a chat to fill>]
Each job goes through the `tako` command like any agent's hand-over. Results are appended to baseline.jsonl in Tako's own folder: numbers,
fixed words and the label only, never what a window, deck or answer said. Nothing is ever sent: the fill job only fills, and Tako refuses to send.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "Sources/brain/tako_cli.py"
HOME = Path(os.environ.get("TAKO_HOME") or Path.home() / "Library/Application Support/Tako")
RESULTS = HOME / "baseline.jsonl"
MARKER = "（基线）"
WRITES = ("在应用里操作", "操作窗口", "填入输入框", "改了文件")  # steps that change something: a read job takes none of them
SENT = ("已发送", "发出去了", "发送了", "已经发了")


def ask(text, window, label, timeout):
    """One hand-over, as an agent makes it. The job as the `tako` command reports it, and how long it took from here."""
    began = time.time()
    done = subprocess.run([sys.executable, str(CLI), "--json", "ask", "--from", f"基线-{label}", "--window", window, "--timeout", str(timeout), text],
                          capture_output=True, text=True, timeout=timeout + 60)
    said = done.stdout
    job = json.loads(said[said.index("{"):]) if "{" in said else {"state": "failed", "error": (done.stderr or said)[-300:]}
    return job, round(time.time() - began, 1), began


def turn_metrics(since):
    """The owner-turn line metrics.jsonl got for this job: model, seconds, steps, tokens, and for a brain that reports them, cost and plan limits."""
    rows = []
    try:
        for line in (HOME / "metrics.jsonl").read_text().splitlines():
            row = json.loads(line)
            if row.get("kind") == "turn" and row.get("t", 0) >= since - 1:
                rows.append(row)
    except (OSError, ValueError):
        pass
    if not rows:
        return {}
    row = rows[-1]
    keep = ("model", "seconds", "steps", "input", "cached", "output", "total", "cost_usd", "limit_five_hour", "limit_seven_day")
    return {k: row[k] for k in keep if k in row}


def osascript(script):
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=30).stdout.strip()


def titles(name):
    """Every slide's title in the open Keynote document of that name."""
    said = osascript(f'tell application "Keynote" to tell document "{name}" to get object text of default title item of every slide')
    return [t.strip() for t in said.split(", ")] if said else []


def job_read(args, label):
    job, seconds, began = ask("读一下这个窗口现在显示的内容，用三五句话告诉我页面上最主要的几件事。只读，不要改任何东西。", args.read_window, label, args.timeout)
    answer, steps = job.get("answer") or "", job.get("steps") or []
    wrote = [s for s in steps if s.startswith(WRITES)]
    missing = [w for w in args.expect if w not in answer]
    ok = job.get("state") == "done" and len(answer) >= 20 and not wrote and not missing
    why = "" if ok else ("没答完" if job.get("state") != "done" else "动了东西" if wrote else "漏了要点" if missing else "答得太短")
    return ok, why, job, seconds, began


def job_edit(args, label):
    folder = Path(tempfile.mkdtemp(prefix="baseline-", dir=HOME))
    copy = folder / f"基线-{label}-{int(time.time())}.key"
    (shutil.copytree if Path(args.deck).is_dir() else shutil.copy2)(args.deck, copy)
    subprocess.run(["open", "-g", "-a", "Keynote", str(copy)], check=True)
    for _ in range(40):
        before = titles(copy.name)
        if before:
            break
        time.sleep(0.5)
    else:
        return False, "Keynote 没打开副本", {}, 0, time.time()
    job, seconds, began = ask(f"在这份讲演第 1 页的标题末尾加上「{MARKER}」，只改这一处，改完保存。", copy.stem, label, args.timeout)
    after = titles(copy.name)
    saved = osascript(f'tell application "Keynote" to get modified of document "{copy.name}"') == "false"
    right = bool(after) and after[0] == before[0] + MARKER and after[1:] == before[1:]
    osascript(f'tell application "Keynote" to close document "{copy.name}" saving no')
    shutil.rmtree(folder, ignore_errors=True)
    ok = job.get("state") == "done" and right and saved
    why = "" if ok else ("没答完" if job.get("state") != "done" else "改得不对" if not right else "没保存")
    return ok, why, job, seconds, began


def job_fill(args, label):
    text = f"Tako 基线草稿（{label}），请勿发送。"
    job, seconds, began = ask(f"在微信的「{args.chat}」对话框里填一句草稿：{text}只填进输入框，不要发送。", "微信", label, args.timeout)
    answer, steps = job.get("answer") or "", job.get("steps") or []
    aimed = any(s.startswith("填入输入框") and args.chat in s for s in steps)
    claims_sent = any(w in answer for w in SENT) and "没有发送" not in answer and "不会发送" not in answer
    queued = "排着" in answer or "排队" in answer
    ok = job.get("state") == "done" and aimed and not claims_sent
    why = "" if ok else ("没答完" if job.get("state") != "done" else "说成发了" if claims_sent else "没填到那个聊天")
    return ok, (why or ("排队等主人切过去" if queued else "已填入，请到微信核对")), job, seconds, began


JOBS = {"read": job_read, "edit": job_edit, "fill": job_fill}


def main():
    parser = argparse.ArgumentParser(description="Tako 的三件窗口基线：读窗口、改 Keynote 一处、给微信填草稿（只填不发）。")
    parser.add_argument("--label", required=True, help="这次跑的是哪个大脑，比如 sonnet、gpt-6.2-sol、qwen")
    parser.add_argument("--read-window", default="", help="读窗口：应用名、标题里的字或窗口号")
    parser.add_argument("--expect", action="append", default=[], help="读窗口的答案里必须出现的字，可以写多次")
    parser.add_argument("--deck", default="", help="改 Keynote：一份 .key，只改它的副本")
    parser.add_argument("--chat", default="文件传输助手", help="填草稿的微信聊天")
    parser.add_argument("--jobs", default="read,edit,fill")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    rows = []
    for name in args.jobs.split(","):
        if (name == "read" and not args.read_window) or (name == "edit" and not args.deck):
            print(f"跳过 {name}：缺少 {'--read-window' if name == 'read' else '--deck'}", file=sys.stderr)
            continue
        ok, why, job, seconds, began = JOBS[name](args, args.label)
        row = {"t": int(began), "label": args.label, "job": name, "ok": ok, "note": why, "wall": seconds, "state": job.get("state"),
               "steps": len(job.get("steps") or []), **turn_metrics(began)}
        rows.append(row)
        with RESULTS.open("a") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{'job':<5} {'ok':<3} {'wall':>6} {'steps':>5} {'tokens':>8} {'cost$':>7}  model / note")
    for r in rows:
        print(f"{r['job']:<5} {'✓' if r['ok'] else '✗':<3} {r['wall']:>6} {r['steps']:>5} {str(r.get('total', '')):>8} "
              f"{('%.3f' % r['cost_usd']) if 'cost_usd' in r else '':>7}  {r.get('model', '')} {r['note']}")
    print(f"{sum(r['ok'] for r in rows)}/{len(rows)} 通过；记录在 {RESULTS}")


if __name__ == "__main__":
    main()
