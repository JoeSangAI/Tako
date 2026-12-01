#!/bin/bash
# Installs the latest Tako. curl -fsSL https://raw.githubusercontent.com/JoeSangAI/Tako/main/install.sh | bash
# Where GitHub doesn't open (mainland China), the same script from the mirror: curl -fsSL https://8.140.200.18/tako-update/install.sh | bash
set -euo pipefail

# The mirror first, GitHub when it doesn't answer. Either only says what to fetch: what is installed must carry Tako's own signature.
FEEDS=("https://8.140.200.18/tako-update/latest.json" "https://github.com/JoeSangAI/Tako/releases/latest/download/latest.json")
TEAM="3BVM9N9HS4"
DEST="${TAKO_INSTALL_DIR:-/Applications}"

say() { printf '\033[1m%s\033[0m\n' "$1"; }
stop() { printf '没有装好：%s\n' "$1" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || stop "Tako 只支持 Mac。"
[ "$(uname -m)" = "arm64" ] || stop "目前只支持 Apple 芯片的 Mac（M1 及以后）。"
major="$(sw_vers -productVersion | cut -d. -f1)"
[ "$major" -ge 14 ] || stop "需要 macOS 14 或更新，这台是 $(sw_vers -productVersion)。"
[ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

say "正在查找最新版本…"
found=""
for feed in "${FEEDS[@]}"; do
  curl -fsSL --retry 2 --max-time 30 "$feed" -o "$WORK/latest.json" 2>/dev/null && { found=1; break; }
done
[ -n "$found" ] || stop "连不上下载服务器，检查网络后再试一次。"
field() { plutil -extract "$1" raw -o - "$WORK/latest.json"; }
VERSION="$(field version)"; ZIP="$(field zip)"; SHA="$(field sha256)"

say "正在下载 Tako $VERSION…"
curl -fL --retry 3 --progress-bar "$ZIP" -o "$WORK/Tako.zip" || stop "下载没有完成，检查网络后再试一次。"
echo "$SHA  $WORK/Tako.zip" | shasum -a 256 -c - >/dev/null 2>&1 || stop "下载的文件不完整，再试一次。"

ditto -x -k "$WORK/Tako.zip" "$WORK/unpacked"
xattr -dr com.apple.quarantine "$WORK/unpacked/Tako.app" 2>/dev/null || true
codesign --verify --strict "$WORK/unpacked/Tako.app" 2>/dev/null || stop "这份安装包的签名不对，没有安装。"
signed="$(codesign -dv "$WORK/unpacked/Tako.app" 2>&1 || true)"
[[ $'\n'"$signed"$'\n' == *$'\n'"TeamIdentifier=$TEAM"$'\n'* ]] || stop "这份安装包不是 Tako 作者签的，没有安装。"

if pgrep -x Tako >/dev/null; then
  say "先关掉正在运行的 Tako…"
  pkill -TERM -x Tako || true
  for _ in $(seq 1 25); do pgrep -x Tako >/dev/null || break; sleep 0.2; done
fi
rm -rf "$DEST/Tako.app"
mv "$WORK/unpacked/Tako.app" "$DEST/Tako.app"

if [ -n "${TAKO_NO_OPEN:-}" ]; then
  say "Tako $VERSION 装好了，在“$DEST”里，打开它就能开始。"
else
  open "$DEST/Tako.app"
  say "Tako $VERSION 装好了，已经打开。"
fi
echo "还剩两步要你自己点："
echo "1. Tako 的面板会自己打开，问接哪个模型，点一行。"
echo "2. 系统问“辅助功能”和“屏幕录制”时，打开 Tako 的开关。"
echo "之后点一下小章鱼，说一句要它做什么；想换个窗口，把它拖过去，或者按 ⌃⌥T。"
echo "测试版会回传匿名统计（只有数字和固定词表，没有你说的话），不想要就右键小章鱼，在“设置”里去掉“发送匿名使用数据”的勾。"
