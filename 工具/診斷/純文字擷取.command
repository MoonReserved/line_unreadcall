#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
umask 077
export PYTHONPATH='程式'
exec python3 -B -m line_unreadcall.notifications.capture_notifications "$@"
