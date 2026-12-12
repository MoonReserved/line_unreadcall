#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
umask 077
export PYTHONPATH='程式'
report_dir='資料/診斷'
mkdir -p "$report_dir"
result=$(mktemp "$report_dir/.notification-counts.XXXXXXXX")
trap 'rm -f "$result"' EXIT
python3 -B -m line_unreadcall.notifications.line_watch --check "$@" > "$result"
mv -f "$result" "$report_dir/notification_counts.json"
cat "$report_dir/notification_counts.json"
echo "筆數已存入 $report_dir/notification_counts.json。"
