#!/bin/bash
# For a non-installed build use scripts/build_app.sh /path/to/Tako.pending.
# Signed with the same identity every time, so macOS keeps its permissions across versions.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$1"
case "$OUT" in
  /Applications/Tako.app|"$HOME/Applications/Tako.app"|*/Tako.pending|Tako.pending) ;;
  *) echo "请使用 Tako.pending 做本地验收。正式安装请运行 ./run.sh。" >&2; exit 1 ;;
esac
check_destination() {
  [ ! -L "$OUT" ] || return 1
  if [ -e "$OUT" ]; then
    [ "$(plutil -extract CFBundleIdentifier raw -o - "$OUT/Contents/Info.plist" 2>/dev/null)" = com.joesang.tako ] || return 1
    [ -f "$OUT/Contents/MacOS/Tako" ] || return 1
  fi
}
check_destination || { echo "已有同名文件或链接，未修改。" >&2; exit 1; }
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
MINIMUM="14.0"

"$ROOT/scripts/fetch_python.sh"

# Built aside first: a compile error must not break what is already installed.
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
swiftc -O -target "arm64-apple-macos$MINIMUM" -framework AppKit -framework WebKit -framework ApplicationServices -framework QuartzCore -framework CoreImage \
  -framework ScreenCaptureKit -framework AVFoundation -framework CoreMedia -framework CoreAudio -framework CoreMediaIO -framework IOKit -framework Vision -framework Carbon -framework UserNotifications -framework EventKit \
  -o "$WORK/Tako" "$ROOT"/Sources/native/*.swift

APP="$WORK/Tako.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$WORK/Tako" "$APP/Contents/MacOS/Tako"
# Everything the Python side is made of: a new module can't be left out by accident.
cp "$ROOT/icon/TAKO.icns" "$ROOT"/Sources/brain/*.py "$ROOT/Sources/brain/side.html" "$ROOT/Sources/brain/QwenLogin.command" "$ROOT/CHANGELOG.md" "$APP/Contents/Resources/"
cp "$ROOT"/Sources/art/*.png "$APP/Contents/Resources/"   # pieces of outfits cut from drawings (the whale girl's apron, tail, spout)
# Use an explicit manifest: imports during the test suites may leave local bytecode in vendor.
VENDOR="$APP/Contents/Resources/vendor"
mkdir -p "$VENDOR/ontology_engine"
for entry in markdown-it.min.js markdown-it.LICENSE ontology_engine/ontology.py ontology_engine/VERSION; do
  cp "$ROOT/Sources/brain/vendor/$entry" "$VENDOR/$entry"
done
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.joesang.tako</string>
  <key>CFBundleName</key><string>Tako</string>
  <key>CFBundleDisplayName</key><string>Tako</string>
  <key>CFBundleExecutable</key><string>Tako</string>
  <key>CFBundleIconFile</key><string>TAKO</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>$MINIMUM</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
  <key>NSHumanReadableCopyright</key><string>黏在哪里，哪里就有了智能。</string>
  <key>NSMicrophoneUsageDescription</key><string>你开始说话时，Tako 用麦克风听你说话。</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Tako 在本机把你说的话转成文字。</string>
  <key>NSAppleEventsUsageDescription</key><string>Tako 按你的要求操作这个窗口里的文档。</string>
  <key>NSDesktopFolderUsageDescription</key><string>你让 Tako 处理桌面上的文件时要用到，它做好的东西也默认放在桌面。</string>
  <key>NSDocumentsFolderUsageDescription</key><string>你让 Tako 处理文稿里的文件时要用到。</string>
  <key>NSDownloadsFolderUsageDescription</key><string>你让 Tako 处理下载里的文件时要用到。</string>
  <key>NSRemindersFullAccessUsageDescription</key><string>你点了「接上」才会问：提醒事项里写到谁，你打开和TA的聊天时 Tako 提一句。只在本机比对，不记下、不发出去。</string>
  <key>NSCalendarsFullAccessUsageDescription</key><string>你点了「接上」才会问：开会前十分钟，如果你答应过与会的人什么事，Tako 提一句。只在本机比对，不记下、不发出去。</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST

# Inside out: every library the Python carries, then the app that seals them.
# TAKO_SIGN_IDENTITY names another certificate, such as a self-signed one made once in Keychain Access (docs/BUILDING.md):
# any certificate that stays the same keeps the permissions; ad hoc, each build is a new app to the system.
IDENTITY="${TAKO_SIGN_IDENTITY:-$(security find-identity -v -p codesigning | sed -n 's/.*"\(Apple Development[^"]*\)".*/\1/p' | head -1)}"
SIGN="${IDENTITY:--}"
[ "$SIGN" = "-" ] && echo "note: no signing identity on this Mac; ad-hoc build: Screen Recording and Accessibility must be switched on again after every rebuild, and one-click update is off. See docs/BUILDING.md for a free certificate that keeps them." >&2
# A signature differs every time it is made, so the Python is signed once and reused: the same bytes in every
# release are what let an installed Tako keep the Python it has and fetch only the rest.
SIGNED="$ROOT/.build/signed-python/$(printf '%s' "$(ls -A "$ROOT/.build/python" | grep '^\.tako-')$SIGN" | shasum | cut -c1-16)"
if [ ! -f "$SIGNED.id" ]; then
  rm -rf "$ROOT/.build/signed-python"
  mkdir -p "$ROOT/.build/signed-python"
  cp -R "$ROOT/.build/python" "$SIGNED"
  find "$SIGNED" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 |
    while IFS= read -r -d '' file; do
      if file -b "$file" | grep -q 'Mach-O'; then codesign --force --sign "$SIGN" "$file" 2>/dev/null; fi
    done
  (cd "$SIGNED" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256 | shasum -a 256 | cut -d' ' -f1) > "$SIGNED.id"
fi
cp -R "$SIGNED" "$APP/Contents/Resources/python"
cp "$SIGNED.id" "$APP/Contents/Resources/python.id"
codesign --force --sign "$SIGN" --identifier com.joesang.tako "$APP"
codesign --verify --strict "$APP"

# Verify on the destination volume before moving the existing bundle out of service.
mkdir -p "$(dirname "$OUT")"
STAGE="$(mktemp -d "$(dirname "$OUT")/.Tako-build.XXXXXXXX")"
trap 'rm -rf "$WORK"; if [ ! -e "$STAGE/Tako.previous" ]; then rm -rf "$STAGE"; fi' EXIT
ditto "$APP" "$STAGE/Tako.pending"
codesign --verify --strict "$STAGE/Tako.pending"
check_destination || { echo "目标已变化，未替换。" >&2; exit 1; }
if [ -e "$OUT" ]; then mv "$OUT" "$STAGE/Tako.previous"; fi
if ! mv "$STAGE/Tako.pending" "$OUT"; then
  if [ -e "$STAGE/Tako.previous" ]; then
    mv "$STAGE/Tako.previous" "$OUT" || echo "请从 $STAGE/Tako.previous 恢复原版。" >&2
  fi
  exit 1
fi
trap 'rm -rf "$WORK" "$STAGE"' EXIT
