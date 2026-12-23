"""Where Tako's anonymous reports land. Accepts two fixed shapes, keeps no address and no exact time, serves nothing back.

    python3 feedback_receiver.py serve /data/feedback.db
    python3 feedback_receiver.py summary /data/feedback.db [days]
"""
import collections
import datetime as dt
import json
import re
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BODY = 16_000
MAX_ROWS_A_DAY = 20_000
VERSION = re.compile(r"\d+(\.\d+){0,3}")
# Counter names are fixed words from the app, never free text: letters, digits, Chinese, and a few separators.
NAME = re.compile(r"[\w.:|\-一-鿿]{1,120}")
KINDS = {"bug", "rough", "wish", "need"}


STOP_REASONS = {
    "header": "复核聊天对象", "header_missing": "无法确认目标", "header_empty": "标题未读到",
    "header_mismatch": "标题不符", "reader_loading": "系统识别准备中", "window": "窗口变化",
    "editor": "输入框未确认", "focus": "焦点变化", "not_front": "不在前台", "covered": "窗口遮挡",
    "sibling": "同应用其他窗口", "hand_moving": "鼠标在移动", "interrupted": "操作被打断",
    "permission": "缺权限", "clipboard": "剪贴板变化", "selection": "选区保护", "payload": "内容或文件不可用",
    "timeout": "未收到结果", "expired": "排队到期", "uncertain": "未能核实内容", "other": "其他",
}
OUTCOMES = {"verified": "已核实", "stopped": "未填入", "uncertain": "待核对", "duplicate": "防重复",
            "cancelled": "已取消", "queued": "已排队"}
BREAKDOWN = {"text": "文字", "files": "文件", "mixed": "图文或文件配文", "focused": "已有输入焦点",
             "clicked": "单击定位", "v3": "微信 3.x", "v40": "微信 4.0", "v41": "微信 4.1",
             "v42": "微信 4.2", "newer": "微信 4.3 或更高"}
MATCH = {"identified": "已匹配", "visible": "仅按可见标题", "preparing": "识别准备中", "unreadable": "未认出"}
BUCKETS = {
    "wx.delay": ("面板填入耗时", {"lt1": "不足 1 秒", "lt3": "1 至不足 3 秒", "lt8": "3 至不足 8 秒", "ge8": "至少 8 秒"}),
    "ux.first": ("首段回复", {"lt3": "不足 3 秒", "lt10": "3 至不足 10 秒", "lt30": "10 至不足 30 秒",
                           "ge30": "至少 30 秒", "missing": "未观察到文字"}),
    "ux.turn": ("整轮耗时", {"lt10": "不足 10 秒", "lt30": "10 至不足 30 秒", "lt60": "30 至不足 60 秒",
                           "lt180": "1 至不足 3 分钟", "ge180": "至少 3 分钟"}),
}


def experience_lines(counts, seconds, timed):
    """One version and system. Each denominator belongs to a single measured family."""
    rows = []

    def group(prefix, labels, heading, *, total=False, duration=False, ranked=False):
        items = []
        for name, label in labels.items():
            key = f"{prefix}.{name}"
            n = counts.get(key, 0)
            if not n:
                continue
            note = ""
            if duration and timed.get(key):
                note = f"（{timed[key]} 次计时，平均 {seconds[key] / timed[key]:.2f} 秒）"
            items.append((n, f"{label} {n} 次{note}"))
        if items:
            if ranked:
                items.sort(key=lambda item: -item[0])
            size = f"共 {sum(n for n, _ in items)} 次，" if total else ""
            rows.append(heading + "　" + size + "、".join(text for _, text in items))

    for source, heading in (("panel", "微信面板填入"), ("task", "任务首次填入"), ("queue", "微信排队结束")):
        group("wx." + source, OUTCOMES, heading, total=True, duration=True)
    group("wx.wait", {"recovered": "已核实", "stopped": "未填入", "other": "其他结果"}, "面板发生等待的请求", total=True)
    group("wx.stop", STOP_REASONS, "微信未填入原因", ranked=True)
    group("wx.check", STOP_REASONS, "微信待核对原因", ranked=True)
    group("wx.phase", {"before": "准备与确认对象", "native": "定位输入框及填写"}, "面板进入填写阶段的请求", duration=True)
    group("wx.match", MATCH, "微信切换后识别", duration=True)
    for label, name in BREAKDOWN.items():
        group("wx." + label, OUTCOMES, "微信填入按" + ("版本" if label.startswith("v") or label == "newer" else "方式") + "分组 · " + name)
    for prefix, (heading, labels) in BUCKETS.items():
        group(prefix, labels, heading, total=True)
    endings = {"answered": "已有回答", "pending": "待处理", "empty": "无回答", "failed": "出错", "stopped": "主动停止"}
    for size, name in (("slow", "至少 60 秒"), ("normal", "不足 60 秒")):
        group(f"perf.{size}", endings, name + "的对话结果")
    group("draft", {"sent_as_is": "原样使用", "sent_changed": "修改后使用", "sent_other": "另写",
                    "unsent": "一天内未观察到发送"}, "能在本机核对去向的草稿")
    group("setup.saw", {"login": "选择连接", "office": "办公智能体", "key": "密钥", "install": "安装", "update": "更新",
                        "config": "配置", "ready": "可用", "settings": "主动设置"}, "连接界面出现")
    group("setup.ok", {"chatgpt": "ChatGPT", "office": "办公智能体", "office_sign_in": "办公登录",
                       "key": "密钥", "install_mirror": "备用下载"}, "连接步骤完成")
    group("setup.failed", {"login.network": "登录网络", "login.browser": "浏览器确认", "login.timeout": "登录超时",
                           "login.port": "端口占用", "login.disabled": "登录不可用", "login.silent": "无响应",
                           "login.other": "其他登录问题", "install": "安装", "update": "更新", "office": "办公连接",
                           "office_sign_in": "办公登录", "key": "密钥"}, "连接步骤未完成", ranked=True)
    return rows


# Closed sets for the new fields. Legacy installs keep their existing contract.
TIMED = ({f"wx.{s}.{o}" for s in ("panel", "task", "queue") for o in OUTCOMES if o != "queued" or s == "task"}
         | {"wx.phase.before", "wx.phase.native"} | {"wx.match." + k for k in MATCH})
MEASURES = (TIMED | {f"wx.{s}.{o}" for s in BREAKDOWN for o in ("verified", "uncertain", "stopped")}
            | {f"wx.{s}.{k}" for s in ("stop", "check") for k in STOP_REASONS}
            | {f"{prefix}.{k}" for prefix, (_, names) in BUCKETS.items() for k in names}
            | {"wx.wait.recovered", "wx.wait.stopped", "wx.wait.other"})


def valid(packet):
    """The whole of what this service will ever store. Anything with an extra key is refused, not trimmed."""
    if not isinstance(packet, dict) or not VERSION.fullmatch(str(packet.get("version"))) or not VERSION.fullmatch(str(packet.get("macos"))):
        return False
    if packet.get("type") == "say":
        return (set(packet) == {"type", "kind", "text", "version", "macos"} and isinstance(packet["kind"], str) and packet["kind"] in KINDS
                and isinstance(packet["text"], str) and 0 < len(packet["text"]) <= 1000)
    if packet.get("type") == "stats" and set(packet) == {"type", "version", "macos", "counts", "seconds", "errors", "tags"}:
        for key in ("counts", "seconds", "errors", "tags"):
            table = packet[key]
            if not isinstance(table, dict) or len(table) > 200:
                return False
            if not all(isinstance(name, str) and NAME.fullmatch(name) and type(value) in (int, float) and 0 <= value < 1e7 for name, value in table.items()):
                return False
            for name, value in table.items():
                if name.startswith(("wx.", "ux.")):
                    if key == "counts" and name in MEASURES and type(value) is int and value > 0:
                        continue
                    if key == "seconds" and name in TIMED and packet["counts"].get(name, 0):
                        continue
                    return False
        return True
    return False


def opened(path):
    db = sqlite3.connect(path, timeout=5)
    db.execute("create table if not exists reports (day text not null, type text not null, version text not null, macos text not null, body text not null)")
    db.execute("create index if not exists reports_day on reports (day)")
    return db


def today():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def store(path, packet):
    """False when today is already implausibly full: a public write-only door shouldn't be able to fill the disk."""
    db = opened(path)
    try:
        with db:
            if db.execute("select count(*) from reports where day = ?", (today(),)).fetchone()[0] >= MAX_ROWS_A_DAY:
                return False
            db.execute("insert into reports values (?, ?, ?, ?, ?)", (today(), packet["type"], packet["version"], packet["macos"], json.dumps(packet, ensure_ascii=False)))
        return True
    finally:
        db.close()


def serve(path, port=8000):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # No addresses, no times.

        def answer(self, code):
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            self.answer(204 if self.path == "/health" else 404)

        def do_POST(self):
            length = self.headers.get("Content-Length", "")
            if self.path != "/v1/report" or not length.isdigit() or int(length) > MAX_BODY:
                return self.answer(400)
            try:
                packet = json.loads(self.rfile.read(int(length)))
            except ValueError:
                return self.answer(400)
            if not valid(packet):
                return self.answer(400)
            self.answer(204 if store(path, packet) else 503)

    opened(path).close()
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


def summary(path, days=30):
    days = max(1, int(days))
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days - 1)).strftime("%Y-%m-%d")
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        rows = db.execute("select type, version, macos, body from reports where day between ? and ?", (since, today())).fetchall()
    finally:
        db.close()
    totals = {key: collections.Counter() for key in ("counts", "errors", "tags")}
    seconds, said, versions = collections.Counter(), collections.defaultdict(list), collections.Counter()
    groups = collections.defaultdict(lambda: (collections.Counter(), collections.Counter(), collections.Counter()))
    for kind, version, macos, body in rows:
        packet = json.loads(body)
        versions[f"Tako {version} / macOS {macos}"] += 1
        if kind == "say":
            said[packet["kind"]].append(packet["text"])
            continue
        for key, total in totals.items():
            total.update(packet[key])
        seconds.update(packet["seconds"])
        c, sec, timed = groups[(version, macos)]
        c.update(packet["counts"])
        for k, value in packet["seconds"].items():
            if samples := packet["counts"].get(k):
                sec[k] += value
                timed[k] += samples
    print(f"最近 {days} 个 UTC 日期，{len(rows)} 条上报")
    for (version, system), data in sorted(groups.items()):
        if lines := experience_lines(*data):
            print(f"\n## Tako {version} · macOS {system}")
            print("仅列已上报样本。排队结束和首次请求分开计算，各维度有重叠，次数不能换算为人数。")
            for line in lines:
                print("- " + line)
    for group, label in (("slow", "至少 60 秒"), ("normal", "不足 60 秒")):
        prefix = f"perf.{group}."
        counts = totals["counts"]
        n = counts[prefix + "elapsed"]
        if not n:
            continue
        print(f"\n## {label}，{n} 轮")
        for key, name in (("elapsed", "总耗时"), ("prepare", "准备"), ("window", "读窗口"),
                          ("tool", "其他工具"), ("approval", "等确认"), ("runtime", "其余运行（含网络、模型及内置命令）")):
            print(f"每轮平均 {name} {seconds[prefix + key] / n:.1f} 秒")
        for key, name in (("first_text", "首段文字"), ("read", "单次读窗口")):
            if samples := counts[prefix + key]:
                print(f"{name} {samples} 次，平均 {seconds[prefix + key] / samples:.1f} 秒")
        for key, name in (("answered", "已答"), ("pending", "待处理"), ("empty", "无回答"),
                          ("failed", "出错"), ("stopped", "已停止")):
            print(f"{name} {counts[prefix + key]} 轮")
    for title, table in (("版本", versions), ("任务（应用｜任务｜结果）", totals["tags"]), ("错误", totals["errors"]), ("用量", totals["counts"])):
        print(f"\n## {title}")
        for name, count in table.most_common(40):
            spent = f"，平均 {seconds[name] / count:.1f} 秒" if seconds.get(name) else ""
            print(f"{count:>5}  {name}{spent}")
    for kind, title in (("need", "想用 Tako 解决的事"), ("wish", "想用的场景"), ("rough", "不好用"), ("bug", "出了问题")):
        if said[kind]:
            print(f"\n## {title}")
            for text in said[kind]:
                print(f"- {text}")


if __name__ == "__main__":
    command, database = sys.argv[1], sys.argv[2]
    if command == "serve":
        serve(database)
    elif command == "summary":
        summary(database, int(sys.argv[3]) if len(sys.argv) > 3 else 30)
