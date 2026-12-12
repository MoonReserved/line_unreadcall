#!/usr/bin/env python3
# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Local, read-only macOS notification proof of concept. No network access."""
import argparse
import datetime as dt
import json
import plistlib
import re
import sqlite3
import sys
import time
import unicodedata
from contextlib import closing
from pathlib import Path
from xml.parsers.expat import ExpatError

from .source_sqlite import open_readonly, snapshot, source_version

DEFAULT_DB = Path.home() / 'Library/Group Containers/group.com.apple.usernoted/db2/db'
MAC_LINE_ID = 'jp.naver.line.mac'
APP_NAMES = {MAC_LINE_ID: 'LINE', 'jp.naver.line': 'LINE',
             'com.apple.MobileSMS': '訊息'}
DEFAULT_IDS = frozenset(APP_NAMES)
APPLE_EPOCH = dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)


def parse(blob):
    if not isinstance(blob, bytes) or len(blob) > 8 * 1024 * 1024:
        return None
    try:
        value = plistlib.loads(blob)
    except (ValueError, TypeError, OverflowError, RecursionError, ExpatError, plistlib.InvalidFileException):
        return None
    return value if isinstance(value, dict) else None


def sender_info(req, app, title):
    info = req.get('info')
    if not isinstance(info, dict):
        info = {}
    for location, fields in [('req', req), ('req.info', info)]:
        for key in ('senderName', 'senderDisplayName', 'sender'):
            name = fields.get(key)
            if isinstance(name, dict):
                name = name.get('displayName')
            if isinstance(name, str) and name.strip():
                return name, f'{location}.{key}'
    if app == 'com.apple.MobileSMS' and title and re.fullmatch(r'\+?[\d() -]+', title):
        if sum(c.isdigit() for c in title) >= 3:
            return title, '通知標題中的號碼'
    return None, None


def complete_mac_line_names(event):
    """Fill missing fields from the native LINE title on macOS 26.5.2 (25F84)."""
    title = event.get('title')
    if not title or (event.get('sender') and event.get('conversation')):
        return
    match = re.fullmatch(r'([^\[\]\r\n]+)\[([^\[\]\r\n]+)\]', title.strip())
    if not match:
        return
    sender, group = (part.strip() for part in match.groups())
    if not sender or not group:
        return
    if not event.get('sender'):
        event['sender'] = sender
        event['sender_source'] = 'Mac LINE 通知標題（傳訊者 [群組名稱]）'
    if not event.get('conversation'):
        event['conversation'] = group


def app_id(value, registered, allowed):
    primary = value.get('app')
    # Both identifiers are supplied by Notification Center. Match whole IDs only.
    for item in (registered, primary):
        if isinstance(item, str) and item in allowed:
            return item
    # This Mac's app table lowercases com.apple.MobileSMS; plist casing is preserved.
    for item in (registered, primary):
        if isinstance(item, str):
            for known in DEFAULT_IDS & allowed:
                if item.casefold() == known.casefold():
                    return known
    return None


def decode(row, allowed):
    rec_id, blob, requested, delivered, *source = row
    value = parse(blob) or {}
    registered = source[0] if source else None
    app = app_id(value, registered, allowed)
    if app is None:
        return None
    req = value.get('req')
    if not isinstance(req, dict):
        req = {}
    def field(key):
        s = req.get(key)
        return s if isinstance(s, str) else None
    raw_date = delivered if delivered is not None else requested
    if raw_date is None:
        raw_date = value.get('date')
    try:
        stamp = (APPLE_EPOCH + dt.timedelta(seconds=float(raw_date))).astimezone().isoformat()
    except (ValueError, TypeError, OverflowError):
        stamp = None
    title, subtitle = field('titl'), field('subt')
    sender, evidence = sender_info(req, app, title)
    info = req.get('info')
    group = None
    for fields in (req, info):
        if isinstance(fields, dict):
            name = fields.get('groupName') or fields.get('conversationName')
            if isinstance(name, str) and name.strip():
                group = name
                break
    event = {'id': rec_id, 'app': app, 'app_name': APP_NAMES.get(app, app),
             'registered_app': registered, 'payload_app': value.get('app') if isinstance(value.get('app'), str) else None,
             'time': stamp, 'sender': sender, 'sender_source': evidence, 'conversation': group,
             'title': title, 'subtitle': subtitle, 'body': field('body')}
    if app == MAC_LINE_ID:
        complete_mac_line_names(event)
    return event


def newest(db):
    return db.execute('SELECT COALESCE(MAX(rec_id), 0) FROM record').fetchone()[0]


def record_query(db, include_uuid=False):
    columns = {r[1] for r in db.execute('PRAGMA table_info(record)')}
    if not {'rec_id', 'data'} <= columns:
        raise RuntimeError('通知資料庫缺少 record.rec_id 或 record.data')
    requested = 'r.request_date' if 'request_date' in columns else 'NULL'
    delivered = 'r.delivered_date' if 'delivered_date' in columns else 'NULL'
    app_columns = {r[1] for r in db.execute('PRAGMA table_info(app)')}
    source = 'NULL'
    tables = 'record AS r'
    if 'app_id' in columns and {'app_id', 'identifier'} <= app_columns:
        source = 'a.identifier'
        tables += ' LEFT JOIN app AS a ON a.app_id = r.app_id'
    uuid = ''
    if include_uuid:
        uuid = ', r.uuid' if 'uuid' in columns else ', NULL'
    return f'SELECT r.rec_id, r.data, {requested}, {delivered}, {source}{uuid} FROM {tables}'


def read_batch(db, cursor, allowed, query=None):
    rows = db.execute((query or record_query(db)) +
                      ' WHERE r.rec_id > ? ORDER BY r.rec_id LIMIT 256', (cursor,)).fetchall()
    events = [event for row in rows if (event := decode(row, allowed)) is not None]
    return (rows[-1][0] if rows else cursor), events


def discover(db):
    # Diagnostic only: identifiers, never titles or message content.
    ids = set()
    for _, blob, _, _, source in db.execute(record_query(db) + ' ORDER BY r.rec_id DESC LIMIT 200'):
        value = parse(blob)
        app = (value or {}).get('app') or source
        if isinstance(app, str) and app:
            ids.add(app)
    return sorted(ids)


def counts(events, allowed):
    result = {name: {'通知': 0, '有正文欄位文字': 0}
              for name in sorted({APP_NAMES.get(app, app) for app in allowed})}
    for event in events:
        group = result[APP_NAMES.get(event['app'], event['app'])]
        group['通知'] += 1
        if event['body'] and event['body'].strip():
            group['有正文欄位文字'] += 1
    return result


def recent_counts(db, query, allowed):
    rows = db.execute(query + ' ORDER BY r.rec_id DESC LIMIT 200')
    events = (event for row in rows if (event := decode(row, allowed)) is not None)
    return counts(events, allowed)


def json_line(value):
    text = json.dumps(value, ensure_ascii=False)
    # Keep Chinese readable, but escape terminal control and formatting characters.
    return "".join(f"\\u{ord(c):04x}" if ord(c) <= 0xffff and unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} else c for c in text)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--db', type=Path, default=DEFAULT_DB)
    cli.add_argument('--interval', type=float, default=2.0, help='polling seconds (1–60)')
    cli.add_argument('--app-id', action='append', help='exact allowlisted ID; repeat to allow more than one')
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--list-ids', action='store_true', help='list recent app identifiers only, then exit')
    mode.add_argument('--check', action='store_true', help='count target apps in the last 200 records and exit')
    mode.add_argument('--counts-only', action='store_true', help='only print counts per batch of new target notifications')
    args = cli.parse_args()
    if not 1 <= args.interval <= 60:
        cli.error('--interval must be between 1 and 60 seconds')
    allowed = frozenset(args.app_id) if args.app_id else DEFAULT_IDS
    if not all(s.strip() for s in allowed):
        cli.error('empty app ID is not permitted')
    try:
        args.db = args.db.expanduser()
        with snapshot(args.db) as db:
            if args.list_ids:
                print(json_line(discover(db)))
                return 0
            if args.check:
                print(json_line(recent_counts(db, record_query(db), allowed)))
                return 0
            cursor = newest(db)
        identity = args.db.stat().st_dev, args.db.stat().st_ino
        version = None
        print('Monitoring new records only. Ctrl+C to stop. No network or log file.', file=sys.stderr, flush=True)
        while True:
            current = source_version(args.db)
            if current[args.db][:2] != identity:
                raise RuntimeError('Database changed/reset; stop and verify before restarting.')
            if version != current:
                try:
                    with snapshot(args.db, current) as db:
                        if newest(db) < cursor:
                            raise ValueError('Latest rows disappeared; restart after verifying the source.')
                        query = record_query(db)
                        while True:
                            next_cursor, events = read_batch(db, cursor, allowed, query)
                            if args.counts_only and events:
                                print(json_line(counts(events, allowed)), flush=True)
                            elif not args.counts_only:
                                for event in events:
                                    print(json_line(event), flush=True)
                            if next_cursor == cursor:
                                break
                            cursor = next_cursor
                    version = current
                except (FileNotFoundError, RuntimeError):
                    pass
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print('Stopped.', file=sys.stderr)
        return 0
    except PermissionError as error:
        print(f'讀取權限不足（{error.strerror}），本次未產生通知筆數。', file=sys.stderr)
        if args.db == DEFAULT_DB and sys.platform == 'darwin':
            print('若使用「終端機」，請到「系統設定 → 隱私權與安全性 → 完全取用磁碟」開啟「終端機」。'
                  '\n找不到時，按「＋」，再按 ⇧⌘G，輸入 /System/Applications/Utilities/Terminal.app 加入。'
                  '\n此授權涵蓋其他受保護資料。授權後按 ⌘Q 完全結束終端機，再雙擊「工具／診斷／檢查通知筆數.command」。',
                  file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as error:
        print(f'Read failed: {error}. Check path, macOS permissions and database schema.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
