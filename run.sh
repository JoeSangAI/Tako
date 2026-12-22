#!/bin/bash
# For developing Tako: builds this checkout into /Applications and restarts it. Usage: ./run.sh ["part of a chat name"]
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP="/Applications/Tako.app"
if [ -e "$HOME/Applications/Tako.app" ]; then
  if [ ! -e "$APP" ]; then
    APP="$HOME/Applications/Tako.app"
  elif [ ! "$APP" -ef "$HOME/Applications/Tako.app" ]; then
    echo "系统和个人应用程序目录各有一份 Tako，请先确认保留哪一份。" >&2
    exit 1
  fi
fi
if [ -L "$APP" ] || { [ -e "$APP" ] && [ "$(plutil -extract CFBundleIdentifier raw -o - "$APP/Contents/Info.plist" 2>/dev/null)" != com.joesang.tako ]; }; then
  echo "目标是链接或其他同名应用，未重启。" >&2
  exit 1
fi
BINARY="$APP/Contents/MacOS/Tako"

# A restart kills whatever job the owner has going. Wait for it to end, or say TAKO_FORCE=1.
if [ -z "${TAKO_FORCE:-}" ] && pgrep -x Tako >/dev/null; then
  # Only jobs begun by the Tako running now: one that was killed keeps saying 在做 forever. Its brain rewrites agent.json on every start.
  # working.json lists them (records.py); a Tako from before it kept them in asked.json.
  BUSY="$(/usr/bin/python3 -c 'import json,os,sys,time
home=os.environ.get("TAKO_HOME") or os.path.expanduser("~/Library/Application Support/Tako")
try: began = os.path.getmtime(os.path.join(home,"agent.json"))
except Exception: sys.exit()
ids = []
try: ids += [float(i) for i in json.load(open(os.path.join(home,"working.json")))]
except Exception: pass
try: ids += [float(j.get("at",0)) for j in json.load(open(os.path.join(home,"asked.json"))) if j.get("ended")=="在做"]
except Exception: pass
busy = [i for i in ids if i>began-5 and time.time()-i<1800]
print(f"{len(busy)} 件" if busy else "")' 2>/dev/null || true)"
  if [ -n "$BUSY" ]; then
    echo "Tako 正在做事（${BUSY}），重启会打断它。等它做完再跑，或者 TAKO_FORCE=1 ./run.sh。" >&2
    exit 1
  fi
fi

if pkill -TERM -x Tako; then
  for _ in $(seq 1 25); do pgrep -x Tako >/dev/null || break; sleep 0.2; done
fi

CHANGED="$(find "$HERE/Sources" "$HERE/scripts" "$HERE/icon/TAKO.icns" "$HERE/VERSION" "$HERE/CHANGELOG.md" "$HERE/run.sh" -newer "$BINARY" 2>/dev/null || true)"
if [ ! -x "$BINARY" ] || [ -n "$CHANGED" ]; then
  "$HERE/scripts/build_app.sh" "$APP"
fi

ARGUMENTS=(${TAKO_ARGS:-})
[ -n "${1:-}" ] && ARGUMENTS+=(--chat "$1" "${@:2}")
open "$APP" ${ARGUMENTS[@]+--args "${ARGUMENTS[@]}"}
