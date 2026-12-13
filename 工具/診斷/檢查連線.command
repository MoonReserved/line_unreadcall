#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
exec "./一鍵啟動_for_MAC.command" --check "$@"
