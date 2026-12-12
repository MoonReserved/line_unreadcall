# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Live notification snapshots from the host or a local read-only feed."""
import datetime as dt
import json
import plistlib
import sqlite3
import time
from contextlib import closing

from .capture_notifications import capture_mirror, capture_snapshot, prepare_archive, store_event
from .iphone_notifications import Mirror
from .line_watch import record_query
from .source_sqlite import snapshot, source_version

# Keep Linphone controls, AI results and settings responsive between LINE scans.
SERVICE_INTERVAL_SECONDS = 5


def timestamp(value):
    try:
        result = dt.datetime.fromisoformat(value)
        return result.timestamp() if result.tzinfo is not None else None
    except (TypeError, ValueError, OSError, OverflowError):
        return None


class MacNotifications:
    def __init__(self, source, mirror_dir, report):
        self.source, self.report = source, report
        self.mirror = Mirror(mirror_dir) if mirror_dir else None
        self.version = None
        self.active = {}

    def poll(self, archive):
        native, detail = 'active', ''
        try:
            current = source_version(self.source)
            if current != self.version:
                active = {}
                with snapshot(self.source, current) as reader:
                    query = record_query(reader, include_uuid=True)
                    capture_snapshot(reader, query, archive, self.report, emit=False, active=active)
                self.active, self.version = active, current
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as error:
            self.active.clear()
            self.version = None
            native, detail = 'unavailable', str(error)

        mirror = capture_mirror(self.mirror, archive)
        mirror_ok = mirror in {'active', 'no_deliveries', 'no_previews'}
        events = self.active.copy() if native == 'active' else {}
        if mirror_ok:
            for items in self.mirror.active.values():
                events.update(items)
        active = native == 'active' or mirror_ok
        return events, {'status': 'active' if active else 'unavailable',
                        'native': native, 'mirror': mirror, 'detail': detail}


class FileNotifications:
    """Portable adapter for an OS integration that reports LINE messages."""
    def __init__(self, path):
        self.path = path

    def poll(self, archive):
        status = {'status': 'unavailable', 'native': 'disabled', 'mirror': 'disabled', 'detail': ''}
        try:
            with self.path.open('rb') as stream:
                payload = stream.read(2_000_001)
            if len(payload) > 2_000_000:
                raise ValueError
            snapshot = json.loads(payload)
            if not isinstance(snapshot, dict):
                raise ValueError
            checked = timestamp(snapshot.get('checked_at'))
            if checked is None or not -2 <= time.time() - checked <= 10:
                raise ValueError
            rows = snapshot.get('line')
            if not isinstance(rows, list) or len(rows) > 2000:
                raise ValueError
            events = {}
            for row in rows:
                if not isinstance(row, dict) or ('unread' in row and type(row['unread']) is not bool):
                    raise ValueError
                ident, sender, when = (row.get(k) for k in ('id', 'sender', 'time'))
                if not (isinstance(ident, str) and 0 < len(ident) <= 200
                        and isinstance(sender, str) and 0 < len(sender) <= 160
                        and timestamp(when) is not None):
                    raise ValueError
                group, body = row.get('conversation'), row.get('body')
                if not all(x is None or isinstance(x, str) for x in (group, body)):
                    raise ValueError
                key = 'feed/' + ident
                if key in events:
                    raise ValueError
                event = {'id': None, 'app': 'jp.naver.line', 'app_name': 'LINE',
                         'registered_app': None, 'payload_app': None, 'time': when,
                         'sender': sender, 'sender_source': 'LINE 唯讀訊息來源',
                         'conversation': group, 'title': sender, 'subtitle': None, 'body': body}
                if 'unread' in row:
                    event['unread'] = row['unread']
                events[key] = event
            with archive:
                for key, event in events.items():
                    store_event(archive, key, event)
        except (OSError, ValueError, TypeError, RecursionError):
            status['detail'] = '唯讀訊息來源尚未更新，或格式無效。'
            return {}, status
        status['status'] = 'active'
        return events, status


def supervise(store, source, stop, monitor, reminders):
    next_checks = {}
    try:
        with closing(prepare_archive(store)) as archive:
            while not stop.is_set():
                now = time.monotonic()
                next_checks = {interval: next_checks.get(interval, now) for interval in reminders.poll_intervals()}
                due = {interval for interval, deadline in next_checks.items() if deadline <= now}
                # A closing AI window gets a final snapshot without shifting regular scan times.
                remaining = min(min(next_checks.values()) - now, reminders.collection_wait())
                if not due and remaining > 0:
                    if remaining <= SERVICE_INTERVAL_SECONDS:
                        stop.wait(remaining)
                    elif not stop.wait(SERVICE_INTERVAL_SECONDS):
                        reminders.tick(None, set())
                    continue
                for interval in due:
                    deadline = next_checks[interval]
                    elapsed_intervals = int((now - deadline) // interval)
                    next_checks[interval] = deadline + (elapsed_intervals + 1) * interval

                try:
                    events, info = source.poll(archive)
                except (OSError, sqlite3.Error, ValueError, plistlib.InvalidFileException):
                    events, info = {}, {'status': 'unavailable', 'detail': '暫時無法讀取通知來源。'}
                monitor.update(info, checked_at=time.time())
                reminders.tick(events, due)
    except (OSError, sqlite3.Error, ValueError) as error:
        monitor.update(status='unavailable', detail=str(error), checked_at=time.time())
