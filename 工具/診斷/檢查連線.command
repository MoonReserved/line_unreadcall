#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
exec "./一鍵啟動.command" --check "$@"
