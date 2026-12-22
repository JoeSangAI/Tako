#!/bin/bash
# Installs the latest Tako. curl -fsSL https://raw.githubusercontent.com/JoeSangAI/Tako/main/install.sh | bash
# Where GitHub doesn't open (mainland China), the same script from the mirror: curl -fsSL https://8.140.200.18/tako-update/install.sh | bash
set -euo pipefail

# The website links to the GitHub installer. Prefer the official release; a mirror can lag behind.
FEEDS=("https://github.com/JoeSangAI/Tako/releases/latest/download/latest.json" "https://8.140.200.18/tako-update/latest.json")
TEAM="3BVM9N9HS4"
DEST="${TAKO_INSTALL_DIR:-/Applications}"

say() { printf '\033[1m%s\033[0m\n' "$1"; }
stop() { printf '没有装好：%s\n' "$1" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || stop "Tako 只支持 Mac。"
[ "$(uname -m)" = "arm64" ] || stop "目前只支持 Apple 芯片的 Mac（M1 及以后）。"
major="$(sw_vers -productVersion | cut -d. -f1)"
[ "$major" -ge 14 ] || stop "需要 macOS 14 或更新，这台是 $(sw_vers -productVersion)。"
if [ "${1:-}" = --check ]; then
  say "这台 Mac 支持 Tako，已内置 Python。体验示例无需模型和窗口权限。"
  if pgrep -x Tako >/dev/null; then say "Tako 正在运行，建议在应用内检查更新。"; fi
  exit 0
fi
pgrep -x Tako >/dev/null && stop "Tako 正在运行。请右键小章鱼检查更新，或等任务完成后退出再安装。"
# Prefer the existing install, even when permissions have changed since the first install.
if [ -z "${TAKO_INSTALL_DIR:-}" ]; then
  if [ -e "$HOME/Applications/Tako.app" ]; then
    if [ -e /Applications/Tako.app ] && [ ! "$HOME/Applications/Tako.app" -ef /Applications/Tako.app ]; then
      stop "系统和个人应用程序目录各有一份 Tako，请先确认保留哪一份。"
    fi
    if [ ! -e /Applications/Tako.app ]; then DEST="$HOME/Applications"; fi
  elif [ ! -e /Applications/Tako.app ] && [ ! -w /Applications ]; then
    DEST="$HOME/Applications"
    mkdir -p "$DEST"
  fi
fi
[ -w "$DEST" ] || stop "无法写入 ${DEST}，请检查原安装位置的权限。"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

say "正在查找最新版本…"
found=""
for feed in "${FEEDS[@]}"; do
  curl -fsSL --connect-timeout 5 --max-time 12 "$feed" -o "$WORK/latest.json" 2>/dev/null || continue
  candidate=$(plutil -extract version raw -o - "$WORK/latest.json" 2>/dev/null) || continue
  [[ "$candidate" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || continue
  plutil -extract zip raw -o - "$WORK/latest.json" >/dev/null 2>&1 || continue
  plutil -extract sha256 raw -o - "$WORK/latest.json" >/dev/null 2>&1 || continue
  if [ "$feed" != "${FEEDS[0]}" ]; then
    say "暂时无法读取 GitHub 正式版。镜像提供 $candidate。"
    [ "$(printf '%s\n' 0.3.22 "$candidate" | sort -V | head -n 1)" = 0.3.22 ] || stop "镜像还没同步 0.3.22，请稍后重试。"
  fi
  found=1; break
done
[ -n "$found" ] || stop "连不上下载服务器，检查网络后再试一次。"
field() { plutil -extract "$1" raw -o - "$WORK/latest.json"; }
VERSION="$(field version)"; ZIP="$(field zip)"; SHA="$(field sha256)"

say "正在下载 Tako ${VERSION}…"
curl -fL --retry 3 --progress-bar "$ZIP" -o "$WORK/Tako.zip" || stop "下载没有完成，检查网络后再试一次。"
echo "$SHA  $WORK/Tako.zip" | shasum -a 256 -c - >/dev/null 2>&1 || stop "下载的文件不完整，再试一次。"

ditto -x -k "$WORK/Tako.zip" "$WORK/unpacked"
xattr -dr com.apple.quarantine "$WORK/unpacked/Tako.app" 2>/dev/null || true
codesign --verify --strict '-R=identifier "com.joesang.tako"' "$WORK/unpacked/Tako.app" 2>/dev/null || stop "这份安装包的签名不对，没有安装。"
signed="$(codesign -dv "$WORK/unpacked/Tako.app" 2>&1 || true)"
[[ $'\n'"$signed"$'\n' == *$'\n'"TeamIdentifier=$TEAM"$'\n'* ]] || stop "这份安装包不是 Tako 作者签的，没有安装。"

pgrep -x Tako >/dev/null && stop "Tako 正在运行，请等任务完成后退出，再重新安装。"
APP="$DEST/Tako.app"
[ ! -L "$APP" ] || stop "目标是快捷链接，请先确认安装位置。"
if [ -e "$APP" ]; then
  [ -f "$APP/Contents/MacOS/Tako" ] || stop "目标位置有同名文件，未作改动。"
  [ "$(plutil -extract CFBundleIdentifier raw -o - "$APP/Contents/Info.plist" 2>/dev/null)" = com.joesang.tako ] || stop "同名应用标识不符，未作改动。"
  mv "$APP" "$WORK/Tako.previous" || stop "无法保留原版，请检查安装目录权限。"
fi
if ! mv "$WORK/unpacked/Tako.app" "$APP"; then
  if [ -d "$WORK/Tako.previous" ]; then
    mv "$WORK/Tako.previous" "$APP" || { trap - EXIT; stop "请从 $WORK/Tako.previous 恢复旧版。"; }
  fi
  stop "安装没有完成，原版本已保留。"
fi

if [ -n "${TAKO_NO_OPEN:-}" ]; then
  say "Tako $VERSION 装好了，在“${DEST}”里，打开它就能开始。"
else
  open "$DEST/Tako.app"
  say "Tako $VERSION 装好了，已经打开。"
fi
echo "可以先点「看个示例」，体验本地示例。"
echo "1. 优先使用已登录的账号，也可点「用自己的密钥」选择服务商并验证。"
echo "2. 系统问“辅助功能”和“屏幕录制”时，打开 Tako 的开关。"
echo "之后双击小章鱼，说一句要它做什么；想换个窗口，把它拖过去，或者按 ⌃⌥T。"
echo "测试版会回传匿名统计（只有数字和固定词表，没有你说的话），不想要就右键小章鱼，在“设置”里去掉“发送匿名使用数据”的勾。"
