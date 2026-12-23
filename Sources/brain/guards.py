"""The rules that hold whatever a model or a window says. Plain functions with no state, so each can be tested on its own."""
from __future__ import annotations

import difflib
import hashlib
import os
import re
import shlex
import unicodedata
from pathlib import Path

from settings import OWN_HOSTS, OWNER, WECHAT

# Apps with a real scripting interface, by bundle id. Scripts run inside the app, nowhere else.
SCRIPTABLE = {"com.microsoft.Powerpoint": "Microsoft PowerPoint", "com.microsoft.Excel": "Microsoft Excel",
              "com.microsoft.Word": "Microsoft Word", "com.apple.iWork.Keynote": "Keynote",
              "com.apple.iWork.Numbers": "Numbers", "com.apple.iWork.Pages": "Pages", "com.apple.mail": "Mail",
              "com.apple.Safari": "Safari", "com.google.Chrome": "Google Chrome", "com.apple.Notes": "Notes",
              "com.apple.iCal": "Calendar", "com.apple.reminders": "Reminders", "com.apple.finder": "Finder"}
# What these apps call themselves on a Chinese Mac: the owner's window and the model both use these names.
LOCAL_NAMES = {"访达": "Finder", "备忘录": "Notes", "日历": "Calendar", "提醒事项": "Reminders", "邮件": "Mail", "信息": "Messages", "演示": "Keynote", "表格": "Numbers", "文稿": "Pages"}
# A member count ends the title; anything after it is an icon the OCR took for a letter.
COUNT_SUFFIX = re.compile(r"\s*[(（]\s*\d+\s*[)）].*$")


def normalized(name):
    """What is left of a chat name after OCR: no emoji, spaces or member count."""
    text = COUNT_SUFFIX.sub("", unicodedata.normalize("NFKC", name))
    return "".join(ch for ch in text if ch.isalnum()).lower()


def digits(text):
    return "".join(ch for ch in text if ch.isdigit())


def one_letter_off(a, b):
    """Whether two names differ by exactly one letter misread, dropped or added: what one OCR slip does to a title."""
    if a == b or abs(len(a) - len(b)) > 1 or not a or not b or (a[0] != b[0] and a[-1] != b[-1]):
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long = sorted((a, b), key=len)
    i = 0
    while i < len(short) and short[i] == long[i]:
        i += 1
    return short[i:] == long[i + 1:]


def clipboard_workaround(command):
    """Keep a hand-over on one path. This catches common fallbacks, not every shell program."""
    return bool(re.search(r"(?i)\b(?:pbcopy|pbpaste|NSPasteboard|generalPasteboard|set\s+(?:the\s+)?clipboard|"
                          r"CGEventPost|System\s+Events|pyperclip|pasteboard|clipboard|"
                          r"osascript\s+(?:-l\s+JavaScript\b|[^\n]*\b(?:WeChat|微信)\b))\b", command or ""))


def handover_health(rows, since):
    """Only counts. An attempted write must never be both uncertain and queued for replay."""
    totals = dict(attempts=0, unverified=0, violations=0, followup_actions=0)
    streak = 0
    for row in rows:
        if not isinstance(row, dict) or type(row.get("t")) not in (float, int) or row["t"] < since:
            continue
        if row.get("kind") == "wechat_fill":
            streak = streak + 1 if row.get("stage") == "hand_moving" and row.get("queued") else 0
            if streak == 3:
                totals["repeated_waits"] = totals.get("repeated_waits", 0) + 1
            before = not any(row.get(k) for k in ("attempted", "queued", "verified", "uncertain"))
            if before:
                totals["stopped_before_paste"] = totals.get("stopped_before_paste", 0) + 1
                elapsed = row.get("elapsed_ms")
                if (row.get("stage") == "other" and row.get("proof") and
                        type(elapsed) in (int, float) and elapsed >= 8000):
                    totals["unclassified_waits"] = totals.get("unclassified_waits", 0) + 1
            button = row.get("button") is True
            waits = row.get("waits", 0)
            bad_wait = button and (type(waits) is not int or not 0 <= waits <= 2)
            if button:
                for key, yes in (("panel_requests", True), ("panel_verified", row.get("verified")),
                                 ("panel_prevented", before), ("waits_recovered", waits and row.get("verified"))):
                    if yes:
                        totals[key] = totals.get(key, 0) + 1
            totals["attempts"] += int(bool(row.get("attempted")))
            totals["unverified"] += int(bool(row.get("uncertain")))
            if (bad_wait or (row.get("queued") and (button or row.get("attempted") or row.get("uncertain") or row.get("verified"))) or
                    (row.get("verified") and (row.get("uncertain") or not row.get("proof")))):
                totals["violations"] += 1
        elif row.get("kind") == "scene" and row.get("app") == WECHAT:
            # Legacy builds logged just this trail. A second action after a
            # hand-over is diagnostic context, not proof of a second write.
            trail = row.get("trail")
            if isinstance(trail, list) and "fill_input:ok" in trail and "operate_window:failed" in trail[trail.index("fill_input:ok")+1:]:
                totals["followup_actions"] += 1
    return totals


def same_chat(want, line, *, allow_typo=True):
    """Whether a title read off WeChat is the chat asked for. Forgiving of a misread character, not of a sibling chat: 产品讨论组1 is not 产品讨论组2.
    People call a chat by its short name: 小林 is 小林-市场 助理, because the name stops at a break there, but it is not 小林妈妈, and not the group
    nobody named that WeChat titles 小林、老王."""
    key, seen = normalized(want), normalized(line)
    if seen == key or (allow_typo and digits(seen) == digits(key) and difflib.SequenceMatcher(None, seen, key).ratio() >= 0.9):
        return True
    start, whole = (unicodedata.normalize("NFKC", text).strip().lower() for text in (want, line))
    return bool(start) and whole.startswith(start) and len(whole) > len(start) and not whole[len(start)].isalnum() and "、" not in whole


def _shown_in(name, title):
    """Whether a member's name is in a title read off the screen: as it is, or, from three letters on, with one letter misread, dropped or added
    (玫 read as 攻, the bar in "Lily | 莉莉" read as an l), since one slip in reading must not make a known group a stranger."""
    if name in title:
        return True
    if len(name) < 3:
        return False
    return any(one_letter_off(name, title[i:i + size]) for size in (len(name) - 1, len(name), len(name) + 1) for i in range(len(title) - size + 1))


def group_by_members(titles, groups):
    """Which unnamed groups a title made of their members' names is: WeChat shows such a group as the others' names joined, and the head count.
    `groups` is (username, members counted, the other members' names). The best-covered ones, or [] when no group's names make up most of the title."""
    for line in titles:
        want = normalized(line)
        if len(want) < 4:
            continue
        count = re.search(r"[(（]\s*(\d+)\s*[)）]", unicodedata.normalize("NFKC", line))
        hits = []
        for room, counted, people in groups:
            if count and int(count.group(1)) != counted:
                continue
            shown = [key for key in {normalized(person) for person in people} if key and _shown_in(key, want)]
            covered = sum(map(len, shown))
            # Without the head count a few names fit many groups: then every other member has to be there.
            enough = len(shown) >= min(2, len(people)) if count else len(shown) == len({normalized(person) for person in people})
            if enough and covered >= 0.8 * len(want):
                hits.append((covered, room))
        if hits:
            best = max(covered for covered, _ in hits)
            return [room for covered, room in hits if covered == best]
    return []


def full_chat_name(chat, names, asked=None):
    """The chat a short name means, from the names WeChat has: (name, the others it could equally be). The one the owner is talking about right now wins."""
    if any(normalized(name) == normalized(chat) for name in names):
        return chat, []
    fits = list(dict.fromkeys(name for name in names if same_chat(chat, name, allow_typo=False)))
    if asked in fits or len(fits) == 1:
        return (asked if asked in fits else fits[0]), []
    return chat, fits


def last_draft(answer):
    found = re.findall(r"```draft[^\n]*\n(.*?)```", answer or "", re.S)
    return found[-1].strip() if found else ""


def learned_notes(answer, draft, sent):
    """What may be kept from a learning turn: habits only. A line that repeats the chat or carries a figure doesn't survive."""
    if not answer or "【无】" in answer:
        return None
    notes = []
    for line in answer.splitlines():
        line = line.strip().lstrip("-•· ").strip()
        if not line or len(line) > 80 or re.search(r"\d", line):
            continue
        if any(line[at:at + 10] in draft or line[at:at + 10] in sent for at in range(max(1, len(line) - 9))):
            continue
        notes.append(f"- {line}")
    return "\n".join(notes[:15]) or None


def clipped(text, limit=1500):
    """A card never cuts what is being approved without saying so."""
    return text if len(text) <= limit else f"{text[:limit]}\n……（还有 {len(text) - limit} 字没显示）"


def workbench_packet(args, said, today):
    """Only the owner's own words reach the external task service, under the identity of the message they came from."""
    text, kind = str(args.get("text") or "").strip(), args.get("kind")
    source = next((key for key, words in reversed(said) if text and text in words), None)
    if not source:
        raise ValueError(f"这不是 {OWNER} 的原话。外部事项服务只收 TA 自己说的话，请 TA 说一句，或逐字摘 TA 说过的话。")
    digest = hashlib.sha256("|".join((str(kind), str(args.get("item")), text)).encode()).hexdigest()[:12]
    source_id = f"tako-{source}-{digest}"
    if kind == "capture":
        return {"target": "capture", "source_id": source_id, "date": today, "text": text}
    if kind not in ("supplement", "answer", "complete"):
        raise ValueError("kind 只能是 capture、supplement、answer、complete")
    missing = [key for key in ("item", "action", "revision", "date") if args.get(key) in (None, "")]
    if missing:
        raise ValueError(f"缺 {'、'.join(missing)}，先核对今天事项里的编号、版本和日期")
    return {"target": "action", "source_id": source_id, "id": str(args["item"]), "action_id": str(args["action"]), "revision": args["revision"],
            "date": str(args["date"]), "kind": "text" if kind == "supplement" else kind, "text": text}


PATH_START = re.compile(r"(?<![\w/.:~-])(?:~/|/)[^\n，。；：！？、“”‘’\"'（）()<>《》]+")


def pointable(path):
    """A place the owner can point at to have it worked on: anything but a whole home or disk."""
    home, real = str(Path.home()), os.path.realpath(path)
    return real if os.path.exists(real) and real.count("/") > 1 and not (home == real or home.startswith(real + "/")) else None


def named_paths(words):
    """The files and folders the owner names in their own words: what the model's shell may read for them. Only what exists, and never a whole home or disk."""
    named = set()
    for match in PATH_START.finditer(words or ""):
        candidate = os.path.expanduser(match.group().strip())
        # "/a/发票 填进去": the words after a path belong to the sentence. Only the last part can be cut, so a typo never widens to the folder above it.
        folder, _, name = candidate.rstrip("/").rpartition("/")
        for end in range(len(name), 0, -1):
            path = f"{folder}/{name[:end].rstrip()}"
            if os.path.exists(path):
                if real := pointable(path):
                    named.add(real)
                break
    return named


def plain_command(command):
    """The command itself, without the shell wrapper Codex runs it in."""
    text = str(command or "")
    wrapped = re.match(r"^\S*(?:ba|z)?sh -l?c\s+", text)
    if not wrapped:
        return text  # Nothing wrapped: the command's own quotes are its own, and a command that ends in one stays readable.
    inner = text[wrapped.end():]
    # Only the wrapper's own pair of quotes comes off. Taking every quote at either end left a command that ends in a quote of its own
    # (`ssh build-box "sqlite3 'x' 'select 1'"`) without its closing quote, so it could no longer be read and had to be asked about.
    return inner[1:-1] if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in "'\"" else inner


SCRIPT_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|--[^\n]*|#[^\n]*|\(\*.*?\*\)', re.S)


def script_code(script):
    """The script with comments gone and strings kept aside, so words inside someone's text don't count and quotes can't hide code."""
    strings = []

    def keep(match):
        token = match.group()
        if not token.startswith('"'):
            return " "
        strings.append(token[1:-1])
        return f'"{len(strings) - 1}"'
    return re.sub(r"\s+", " ", SCRIPT_TOKENS.sub(keep, script)).lower(), strings


def unsafe_script(script, app):
    """A script may only talk to the app it was written for, in a form that can be read."""
    code, strings = script_code(script)
    if "«" in code or "¬" in code:
        return "脚本不能用原始事件和续行符"
    for word in ("do shell", "do script", "run script", "load script", "store script", "system events", "osascript",
                 "using terms", "current application", "framework", "open for access"):
        if word in code:
            return f"脚本不能使用 {word}"
    if re.search(r"\bsend\b", code):
        return f"脚本不能发送，发送留给 {OWNER}"
    allowed = {app.lower(), *(bundle.lower() for bundle, name in SCRIPTABLE.items() if name == app)}
    for name in re.finditer(r'\b(?:application|app)\b(?: ?id)? ?(?:"(\d+)")?', code):
        if name.group(1) is None or strings[int(name.group(1))].lower() not in allowed:
            return f"脚本只能操作 {app}，而且要直接写出它的名字"
    return None


# JavaScript that does more than read the page: it could click, type, submit or send on the owner's behalf.
PAGE_CHANGING = re.compile(r"\.click\(|submit\(|dispatchEvent|\.value\s*=|innerHTML\s*=|innerText\s*=|textContent\s*=|execCommand|\.remove\("
                           r"|fetch\(|XMLHttpRequest|sendBeacon|WebSocket|location\s*=|location\.(?:assign|replace|href\s*=)|\.focus\(|keydown|keypress|\.send\(", re.I)


def risky_script(script):
    """What a script would do that can't be taken back: deleting, closing without saving, or JavaScript that changes a page. Reading a page, closing or quitting with nothing lost goes ahead."""
    code, strings = script_code(script)
    found = re.search(r"\b(delete|erase|remove|empty)\b", code)
    if found:
        return found.group(1)
    if re.search(r"\bsaving no\b", code):
        return "saving no"
    # Each piece of page code is the string right after the word; JavaScript kept anywhere else can't be read here, so it asks.
    for found in re.finditer(r"\bjavascript\b(?:\s+\"(\d+)\")?", code):
        if found.group(1) is None or PAGE_CHANGING.search(strings[int(found.group(1))]):
            return "javascript"
    return None


# A command at the start of a line or after a pipe, ;, &&, $( or a wrapper like sudo, xargs, env: the word itself as an argument doesn't count.
AT_COMMAND = r"(?:^|[;&|(`\n]\s*|\s-\w*c\s+['\"]\s*|\b(?:sudo|xargs|exec|env|time|nohup|command)\s+(?:-\S+\s+|\S+=\S*\s+)*|\s-exec(?:dir)?\s+)"
DELETING = r"(?:rm|rmdir|unlink)\b"  # except what only clears the turn's own scratch (scratch_only_deletes)
SSH = r"ssh\b"  # except to a machine the owner declared their own (own_host_ssh)
LASTING = [
    (DELETING, "删除文件"),
    (r"(?:srm|shred|trash)\b", "删除文件"),
    (r"git\s+(?:\S+\s+)*?(?:push|reset\s+--hard|clean\s+-\w*f|branch\s+-D|filter-branch|checkout\s+--\s)", "推送或改写 git"),
    (r"(?:sudo|su|doas)\b", "管理员权限"),
    (r"(?:kill|pkill|killall)\b", "结束进程"),
    (r"(?:launchctl|crontab|systemsetup|networksetup|scutil|pfctl|tccutil|csrutil|spctl|nvram|pmset|diskutil|dd|mkfs\S*|security|profiles)\b", "改这台 Mac 的设置"),
    (r"defaults\s+(?:-\S+\s+)*(?:write|delete|import)\b", "改这台 Mac 的设置"),
    (r"(?:shutdown|reboot|halt)\b", "关机或重启"),
    (r"(?:scp|sftp|rsync|ftp|mail|sendmail|mutt|gh|lark-cli)\b", "发到别处"),
    (SSH, "发到别处"),
    (r"(?:osascript|automator|shortcuts\s+run)\b", "操作别的应用"),
]
UPLOADING = re.compile(r"\b(?:curl|wget)\b[^\n|;]*?\s(?:-d\b|--data\S*|-F\b|--form\b|-T\b|--upload-file|-X\s*['\"]?(?:POST|PUT|PATCH|DELETE)|--request\s+['\"]?(?:POST|PUT|PATCH|DELETE)|--json\b)", re.I)


TARGET = r"(?:\"([^\"]+)\"|'([^']+)'|([^\s'\";|&()<>-][^\s'\";|&()<>]*))"


def overwritten_paths(command, cwd=""):
    """Files a command writes over in one go (`>` and `tee` without -a): the ones that already exist get backed up before it runs. Appending loses nothing."""
    text = "\n".join(map(str, command)) if isinstance(command, (list, tuple)) else str(command or "")  # whole: unwrapping loses a closing quote
    names = ["".join(found) for found in re.findall(r"(?<![0-9&>])>\|?\s*" + TARGET, text)]
    names += ["".join(found[1:]) for found in re.findall(r"\btee\s+((?:-\w+\s+)*)" + TARGET, text) if "a" not in found[0]]
    paths = []
    for name in names:
        if name.startswith("/dev/"):
            continue
        path = Path(os.path.expandvars(os.path.expanduser(name)))
        paths.append(str(path if path.is_absolute() else Path(cwd or ".") / path))
    return paths


SEPARATORS = {";", "&", "&&", "|", "||", "|&"}
# What is left of a redirection once the words are cut: >, >>, <, >|, &> and >& (after an optional file number).
REDIRECT = re.compile(r"^[<>&|]+$")
# A here-document's body is text for the command that reads it; these run what they are given to read.
RUNS_WHAT_IT_READS = {"sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "eval", "source", ".", "xargs", "ssh"}
HERE = re.compile(r"(?<!<)<<(?!<)(-?)\s*(?:'([^']*)'|\"([^\"]*)\"|([A-Za-z_][A-Za-z0-9_]*))")


def _quoted_out(text):
    """The command as the shell sees it outside quotes, same length as the command: what single quotes protect becomes spaces, and so
    does what double quotes protect, except a backtick or $( in them, which still runs."""
    seen, quote, at = [], "", 0
    while at < len(text):
        ch = text[at]
        if quote:
            if ch == "\\" and quote == '"' and at + 1 < len(text):
                seen.append("  ")
                at += 2
                continue
            if ch == quote:
                quote = ""
                seen.append(ch)
            elif quote == "'" or not (ch == "`" or text.startswith("$(", at)):
                seen.append(" ")
            else:
                seen.append(ch)
        elif ch in "'\"":
            quote = ch
            seen.append(ch)
        else:
            seen.append(ch)
        at += 1
    return "".join(seen)


def _without_here_documents(text):
    """The command with the body of every here-document taken away: it is text for the command that reads it, never a command of this
    shell. None when what reads it runs it (a shell, xargs, ssh), or when a body never ends."""
    if "<<" not in text:
        return text
    lines, kept, at = text.split("\n"), [], 0
    while at < len(lines):
        line = lines[at]
        bodies = []
        for found in HERE.finditer(_quoted_out(line)):  # a << inside quotes is somebody's text
            real = HERE.match(line, found.start())
            reader = re.split(r"[;&|`]", _quoted_out(line[:found.start()]))[-1].split()
            if real is None or (reader and reader[0] in RUNS_WHAT_IT_READS):
                return None
            bodies.append((real.group(2) or real.group(3) or real.group(4), bool(real.group(1))))
        kept.append(line)
        at += 1
        for delimiter, tabs in bodies:
            while at < len(lines) and (lines[at].lstrip("\t") if tabs else lines[at]) != delimiter:
                at += 1
            if at == len(lines):
                return None  # the body never ends: nothing here can be read for sure
            at += 1
    return "\n".join(kept)


def _without_redirects(args):
    """A command's arguments without where it sends its output or reads its input: those are writes the backup already covers, not
    things it deletes (`rm -rf r 2>/dev/null` deletes r and nothing else)."""
    kept, at = [], 0
    while at < len(args):
        word = args[at]
        if REDIRECT.match(word):
            at += 2  # the redirection and the file it names
        elif word.isdigit() and at + 1 < len(args) and REDIRECT.match(args[at + 1]):
            at += 3  # 2> file
        else:
            kept.append(word)
            at += 1
    return kept


def _segments(text):
    """A command cut into its simple commands: (name, arguments, the separator before, the one after). None when it can't be read for sure:
    substitutions and subshells run what the words don't show, and so does a here-document that a shell reads."""
    text = _without_here_documents(text)
    if text is None or re.search(r"[`()]", _quoted_out(text)):
        return None
    try:
        lexer = shlex.shlex(text.replace("\n", ";"), posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    found, segment, before = [], [], ";"
    for token in [*tokens, ";"]:
        if token not in SEPARATORS:
            segment.append(token)
            continue
        found.append((segment[0] if segment else "", _without_redirects(segment[1:]), before, token))
        segment, before = [], token
    return found


def _run_further_in(args, names):
    """Whether one of these commands sits among another's arguments: something else runs it (xargs rm, -exec rm, zsh -c 'ssh …'), which isn't read here."""
    return any(re.search(rf"(?:^|[\s/])(?:{names})(?:$|\s)", arg, re.I) for arg in args)


def _in_scratch(word, here, scratch):
    """Whether a path in a command provably stays inside the scratch folder. A wildcard may only be in its last part, which counts by what comes before it."""
    if not word or any(mark in word for mark in r"~$`\;&|<>") or ".." in word.split("/") or not (here or word.startswith("/")):
        return False
    fixed, *wild = re.split(r"[*?\[{]", word, maxsplit=1)
    if wild and "/" in wild[0]:
        return False
    path = os.path.join(here or "/", fixed + ("x" if wild else ""))
    # A link counts as where it points, so one leading out of the folder still asks.
    real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path)) if wild else os.path.realpath(path)
    return real == scratch or real.startswith(scratch + "/")


def scratch_only_deletes(text, scratch, cwd=None):
    """Whether every rm, rmdir or unlink in a command only clears the turn's own scratch folder: run in it, or after a `cd` into it, on paths that
    stay inside. Rebuilding a deck deletes last round's renders each time, and that is no more lasting than writing them was. Anything that can't
    be read for sure (substitutions, subshells, a wrapper in front, a `cd` that leaves or may not run) doesn't count, so it still asks."""
    segments = _segments(text) if scratch else None
    if segments is None:
        return False
    scratch = os.path.realpath(scratch)
    here = os.path.realpath(cwd) if cwd and _in_scratch(os.path.realpath(cwd), None, scratch) else None
    deleted = False
    for name, args, before, after in segments:
        if _run_further_in(args, "rm|rmdir|unlink"):
            return False
        if name == "cd":
            # Only a cd that surely runs, in this shell, moves: after && or || it may not, before &, | or || the next step may run where it was.
            target = args[0] if len(args) == 1 and before == ";" and after in (";", "&&") else ""
            moved = os.path.realpath(os.path.join(here or "/", target)) if _in_scratch(target, here, scratch) else None
            here = moved if moved and os.path.isdir(moved) else None
        elif name in ("pushd", "popd"):
            here = None
        elif name.lower() in ("rm", "rmdir", "unlink"):  # this Mac's disk ignores case: RM runs rm too
            targets = [arg for arg in args if not arg.startswith("-")]
            if "--" in args or not targets or not all(_in_scratch(target, here, scratch) for target in targets):
                return False
            deleted = True
    return deleted


# ssh options that take a value. Jumps, proxies, other config files and forwarded ports (-J -W -F -L -R -D) reach further than the host: they ask.
SSH_VALUED, SSH_FURTHER = set("BbcEeIilmOopQSw"), set("JWFLRD")


def own_host_ssh(text, own_hosts):
    """Whether every ssh in a command only goes to a machine the owner declared their own (`own_hosts` in config.json): running a job on their
    own box hands nothing to anyone else. Only the host named as it is matches; a host from a variable, a proxy, or a remote command that would
    itself wait for the owner still asks, and so do scp, rsync and the rest."""
    segments = _segments(text) if own_hosts else None
    if segments is None:
        return False
    sent = False
    for name, args, _, _ in segments:
        if _run_further_in(args, "ssh"):
            return False
        if name.lower() != "ssh":
            continue
        host, remote, value_next = None, [], False
        for arg in args:
            if value_next:
                value_next = False
                if re.search(r"proxy|localcommand", arg, re.I):
                    return False
            elif host is None and arg.startswith("-") and len(arg) > 1:
                if set(arg[1:]) & SSH_FURTHER or re.search(r"proxy|localcommand", arg, re.I):
                    return False
                valued = next((at for at, letter in enumerate(arg[1:]) if letter in SSH_VALUED), None)
                value_next = valued == len(arg) - 2  # -p22 carries its value, -p 22 takes the next word
            elif host is None:
                host = arg.rpartition("@")[2]
            else:
                remote.append(arg)
        if host not in own_hosts or lasting_command(" ".join(remote), own_hosts=own_hosts):
            return False
        sent = True
    return sent


def lasting_command(command, scratch=None, cwd=None, own_hosts=OWN_HOSTS):
    """Why a command that left the sandbox has to wait for the owner: it deletes, sends something off this Mac, or changes the Mac itself. None: they would have said yes, so it just runs.
    `scratch` is the turn's own scratch folder and `cwd` where the command runs: deleting only in there is the turn tidying its own work.
    `own_hosts` are the machines the owner declared their own: ssh to one of them is working on their own box."""
    # Codex may hand the command over as its argument list: each argument is read as its own line, so none hides behind a quote.
    text = "\n".join(map(str, command)) if isinstance(command, (list, tuple)) else plain_command(command)
    excused = {DELETING: lambda: scratch_only_deletes(text, scratch, cwd), SSH: lambda: own_host_ssh(text, own_hosts)}
    for pattern, why in LASTING:
        if re.search(AT_COMMAND + pattern, text, re.I) and not (pattern in excused and excused[pattern]()):
            return why
    if re.search(r"\bfind\b[^\n|;]*\s-delete\b", text):
        return "删除文件"
    if UPLOADING.search(text):
        return "往网上发送"
    return None
