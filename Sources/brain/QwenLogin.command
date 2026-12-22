#!/bin/bash
# Only the separate login button opens this file. Terminal talks directly to the official client.
set -eu
export QODER_CONFIG_DIR="$HOME/.qoder-cn" QODERCN_CONFIG_DIR="$HOME/.qoder-cn"
for apps in /Applications "$HOME/Applications"; do
  client="$apps/QwenWorkCN.app/Contents/Resources/bin/qoderclicn"
  [ -f "$client" ] && [ -x "$client" ] || continue
  if [ "$#" -gt 0 ]; then
    [ "$1" = --check ] || exit 2
    exec "$client" login --help
  fi
  cd "$HOME"
  echo '请在官方登录页确认 Qoder 账号。完成后回到 Tako，再点一次「用千问办公」。'
  exec "$client" login
done
echo '没有找到千问办公自带的连接组件，请先更新桌面版。' >&2
exit 1
