#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
if ! command -v python3 >/dev/null 2>&1; then
  printf '%s\n' '找不到 Python 3。請先安裝 Python 3.9 或更新版本，再雙擊「一鍵啟動_for_MAC.command」。' >&2
  exit 1
fi
exec python3 -B "程式/啟動.py" "$@"
