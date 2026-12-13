# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Read LINE toast previews from a private snapshot of the Windows notification store."""
import datetime as dt
import sqlite3
import time
from xml.etree import ElementTree

from .capture_notifications import store_event
from .source_sqlite import snapshot, source_version

LINE_IDS = (
    'LINE.RC_x486b4ff3yryg!LINE.RC',
    'NAVER.WIN32_LINEwin8_8ptj331gd3tyt!LINE',
)
# Both registration checks and toast queries must match the same complete IDs.
LINE_FILTER = 'h.PrimaryId COLLATE NOCASE IN (' + ', '.join('?' for _ in LINE_IDS) + ')'
MAX_PAYLOAD = 65536
FILETIME_EPOCH = 116444736000000000
TICKS = 10_000_000


def toast_text(payload):
    if not isinstance(payload, (bytes, str)) or len(payload) > MAX_PAYLOAD:
        return []
    if isinstance(payload, bytes):
        if payload.startswith((b'\xff\xfe', b'\xfe\xff')):
            encoding = 'utf-16'
        elif payload.startswith(b'<\0'):
            encoding = 'utf-16-le'
        else:
            encoding = 'utf-8-sig'
        payload = payload.decode(encoding)
    payload = payload.rstrip('\0')
    # LINE previews need neither DTDs nor custom entities. Parse decoded text only.
    if '<!' in payload or '\0' in payload:
        return []
    root = ElementTree.fromstring(payload)
    if root.tag != 'toast':
        return []
    binding = root.find('visual/binding')
    if binding is None:
        return []
    return [node.text.strip() for node in binding.findall('text')
            if node.get('placement') != 'attribution' and node.text and node.text.strip()]


def windows_line_names(title):
    """Split one outer [conversation], preserving balanced brackets in OpenChat names."""
    fallback = (title if title.casefold() != 'line' else None, None)
    sender, opening, rest = title.partition('[')
    sender = sender.strip()
    if (not opening or not sender or ']' in sender or not rest.endswith(']')
            or '\r' in title or '\n' in title):
        return fallback
    group = rest[:-1].strip()
    if not group:
        return fallback
    depth = 0
    for char in group:
        if char == '[':
            depth += 1
        elif char == ']':
            if not depth:  # Two separate suffixes such as [one][two] are ambiguous.
                return fallback
            depth -= 1
    return (sender, group) if depth == 0 else fallback


def complete_windows_line_names(event):
    """Fix the old whole-title fallback in an inbox result, leaving explicit names alone."""
    title = event['title']
    if not title or event['sender'] != title or event['conversation']:
        return
    app_id = (event['app_id'] or '').casefold()
    if any(app_id == known.casefold() for known in LINE_IDS):
        sender, group = windows_line_names(title)
        if group:
            event['sender'], event['conversation'] = sender, group


def decode_toast(ident, arrival, payload, app_id):
    if not isinstance(ident, int) or not isinstance(arrival, int) or arrival <= FILETIME_EPOCH:
        return None
    try:
        stamp = dt.datetime.fromtimestamp((arrival - FILETIME_EPOCH) / TICKS, dt.timezone.utc).astimezone()
        lines = toast_text(payload)
    except (ElementTree.ParseError, ValueError, OSError, OverflowError):
        return None
    if not lines:
        return None
    title = lines[0]
    sender, group = windows_line_names(title)
    return {'id': ident, 'app': app_id, 'app_name': 'LINE', 'registered_app': app_id,
            'payload_app': None, 'time': stamp.isoformat(),
            'sender': sender, 'sender_source': 'Windows LINE 通知標題' if sender else None,
            'conversation': group, 'title': title, 'subtitle': None, 'body': '\n'.join(lines[1:]) or None}


def read_previews(db, now):
    registered = db.execute(f'SELECT 1 FROM NotificationHandler h WHERE {LINE_FILTER}', LINE_IDS).fetchone()
    rows = db.execute(f"""
        SELECT n.Id, n.ArrivalTime, n.ExpiryTime, n.Payload, h.PrimaryId
        FROM Notification n JOIN NotificationHandler h ON n.HandlerId = h.RecordId
        WHERE {LINE_FILTER} AND n.Type = 'toast'
          AND (n.ExpiryTime IS NULL OR n.ExpiryTime <= 0 OR n.ExpiryTime > ?)
          AND length(CAST(n.Payload AS BLOB)) BETWEEN 1 AND ?
        ORDER BY n.ArrivalTime DESC LIMIT 2000
    """, (*LINE_IDS, now, MAX_PAYLOAD))
    active, expiry, found = {}, None, False
    for ident, arrival, expires, payload, app_id in rows:
        found = True
        event = decode_toast(ident, arrival, payload, app_id)
        if event:
            active[f'windows/{ident}/{arrival}'] = event
            if isinstance(expires, int) and expires > now:
                expiry = min(expiry or expires, expires)
    detail = ''
    if not registered:
        detail = 'Windows 通知中心尚未偵測到 LINE。請登入電腦版 LINE，將「提醒樣式」設為「Windows」。'
    elif not active:
        detail = ('LINE 通知沒有可解析的文字，請開啟訊息預覽。' if found else
                  'Windows 通知中心目前沒有 LINE 通知。請確認 LINE 的「提醒樣式」已選擇「Windows」。')
    return active, expiry, detail, bool(registered)


def unchanged_legacy_preview(archive, key, event):
    # The inbox splits old titles on read. Rewriting only the parsed names on a
    # rescan would return an already reviewed notification to the pending queue.
    if '[' not in (event['conversation'] or ''):
        return False
    return archive.execute("""
        SELECT 1 FROM notifications WHERE event_key=? AND app=? AND time=?
          AND title=? AND body IS ? AND subtitle IS NULL
          AND sender=title AND conversation IS NULL
    """, (key, event['app'], event['time'], event['title'], event['body'])).fetchone() is not None


class WindowsNotifications:
    def __init__(self, source):
        self.source = source
        self.version = self.expiry = None
        self.active = {}

    def poll(self, archive):
        info = {'status': 'unavailable', 'native': 'unavailable', 'mirror': 'disabled',
                'detail': '', 'source': 'windows_notification_center'}
        try:
            now = time.time_ns() // 100 + FILETIME_EPOCH
            version = source_version(self.source)
            if version != self.version or (self.expiry and now >= self.expiry):
                with snapshot(self.source, version) as reader:
                    events, expiry, detail, registered = read_previews(reader, now)
                with archive:
                    for key, event in events.items():
                        if not unchanged_legacy_preview(archive, key, event):
                            store_event(archive, key, event)
                self.active, self.expiry, self.version = events, expiry, version
                self.detail, self.registered = detail, registered
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            self.version = None
            self.active.clear()
            info['detail'] = '無法讀取 Windows 通知中心。請確認本機帳號與通知設定，或指定 --notification-feed。'
            return {}, info
        info.update(status='active' if self.registered else 'unavailable',
                    native='active' if self.registered else 'line_unregistered', detail=self.detail)
        return self.active.copy(), info
