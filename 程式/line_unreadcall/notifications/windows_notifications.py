# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Read LINE toast previews from a private snapshot of the Windows notification store."""
import datetime as dt
import re
import sqlite3
import time
from xml.etree import ElementTree

from .capture_notifications import store_event
from .source_sqlite import snapshot, source_version

LINE_ID = 'LINE.RC_x486b4ff3yryg!LINE.RC'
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


def decode_toast(ident, arrival, payload):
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
    sender = title if title.casefold() != 'line' else None
    group = None
    names = re.fullmatch(r'([^\[\]\r\n]+)\[([^\[\]\r\n]+)\]', title)
    if names and all(part.strip() for part in names.groups()):
        sender, group = (part.strip() for part in names.groups())
    return {'id': ident, 'app': LINE_ID, 'app_name': 'LINE', 'registered_app': LINE_ID,
            'payload_app': None, 'time': stamp.isoformat(),
            'sender': sender, 'sender_source': 'Windows LINE 通知標題' if sender else None,
            'conversation': group, 'title': title, 'subtitle': None, 'body': '\n'.join(lines[1:]) or None}


def read_previews(db, now):
    registered = db.execute('SELECT 1 FROM NotificationHandler WHERE PrimaryId = ? COLLATE NOCASE',
                            (LINE_ID,)).fetchone()
    rows = db.execute("""
        SELECT n.Id, n.ArrivalTime, n.ExpiryTime, n.Payload
        FROM Notification n JOIN NotificationHandler h ON n.HandlerId = h.RecordId
        WHERE h.PrimaryId = ? COLLATE NOCASE AND n.Type = 'toast'
          AND (n.ExpiryTime IS NULL OR n.ExpiryTime <= 0 OR n.ExpiryTime > ?)
          AND length(CAST(n.Payload AS BLOB)) BETWEEN 1 AND ?
        ORDER BY n.ArrivalTime DESC LIMIT 2000
    """, (LINE_ID, now, MAX_PAYLOAD))
    active, expiry, found = {}, None, False
    for ident, arrival, expires, payload in rows:
        found = True
        event = decode_toast(ident, arrival, payload)
        if event:
            active[f'windows/{ident}/{arrival}'] = event
            if isinstance(expires, int) and expires > now:
                expiry = min(expiry or expires, expires)
    detail = ''
    if not registered:
        detail = '尚未偵測到 LINE。請安裝或登入 Windows 版 LINE，開啟系統通知並接收一則新訊息。'
    elif not active:
        detail = ('LINE 通知沒有可解析的文字，請開啟訊息預覽。' if found else
                  '目前沒有 LINE 通知。請確認 LINE 已登入並允許 Windows 通知，等候新訊息。')
    return active, expiry, detail, bool(registered)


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
