#!/usr/bin/env python3
# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Capture LINE and Messages notification previews in a local SQLite file."""
import argparse
import hashlib
import json
import os
import plistlib
import re
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from .line_watch import DEFAULT_DB, DEFAULT_IDS, decode, json_line, parse, record_query
from .iphone_notifications import DEFAULT_MIRROR, Mirror
from .source_sqlite import snapshot, source_version

from ..machine import windows_local, windows_notifications_db
from ..private_files import write_json
from ..paths import ARCHIVE_FILE, ROOT, SOURCE_REPORT
FIELDS = ('id', 'app', 'app_name', 'registered_app', 'payload_app', 'time', 'sender',
          'sender_source', 'conversation', 'title', 'subtitle', 'body')
UPSERT = ('INSERT INTO notifications (event_key, ' + ', '.join(FIELDS) + ') VALUES ('
          + ', '.join('?' for _ in range(len(FIELDS) + 1)) + ') ON CONFLICT(event_key) DO UPDATE SET '
          + ', '.join(f'{field}=excluded.{field}' for field in FIELDS) + ' WHERE '
          + ' OR '.join(f'notifications.{field} IS NOT excluded.{field}' for field in FIELDS))


def protect_inputs(sources, outputs, mirror_dir=None):
    def identity(path):
        try:
            stat = path.stat()
            return stat.st_dev, stat.st_ino
        except OSError:
            return None

    def paths_and_sidecars(path):
        return (path, *(path.with_name(path.name + suffix) for suffix in ('-wal', '-shm', '-journal')))

    read_paths = {part.resolve() for source in sources for part in paths_and_sidecars(source)}
    read_ids = {ident for path in read_paths if (ident := identity(path)) is not None}
    mirror = mirror_dir.resolve() if mirror_dir else None
    protected_dirs = {DEFAULT_MIRROR.resolve(), DEFAULT_DB.parent.resolve()}
    if sys.platform == 'darwin':
        protected_dirs.update((Path.home() / folder).resolve() for folder in
                              ('Library/Application Support/linphone', 'Library/Preferences/linphone'))
    elif sys.platform == 'win32':
        protected_dirs.update((windows_notifications_db().parent.resolve(),
                               (windows_local() / 'linphone').resolve(), (windows_local() / 'LINE').resolve()))
    if mirror is not None:
        protected_dirs.add(mirror)
    existing_outputs, output_ids = set(), set()
    for output in outputs:
        for part in paths_and_sidecars(output):
            path, ident = part.resolve(), identity(part)
            if (part.is_symlink() or path in read_paths or path in existing_outputs
                    or ident is not None and ident in read_ids | output_ids
                    or any(path == folder or folder in path.parents for folder in protected_dirs)):
                raise ValueError('輸出、設定與通知來源必須各自使用獨立檔案')
            existing_outputs.add(path)
            if ident is not None:
                output_ids.add(ident)


def store_event(archive, key, event):
    return archive.execute(UPSERT, [key, *(event[f] for f in FIELDS)]).rowcount


def capture_mirror(mirror, archive, *, emit=False, show_existing=False):
    if mirror is None:
        return 'disabled'
    try:
        events, status = mirror.read()
        changed = []
        with archive:
            for key, event in events:
                if store_event(archive, key, event) or show_existing:
                    changed.append(event)
    except PermissionError:
        mirror.reset()
        status = 'permission'
        changed = []
    except (OSError, ValueError, TypeError, RecursionError, plistlib.InvalidFileException):
        mirror.reset()
        status = 'unreadable'
        changed = []
    except sqlite3.Error:
        mirror.reset()
        raise
    if emit:
        for event in changed:
            display(event)
    receipt = (status, len(mirror.targets), sum(mirror.counts.values()))
    if receipt != getattr(mirror, 'last_receipt', None):
        with archive:
            archive.execute("""CREATE TABLE IF NOT EXISTS capture_sources (
                source TEXT PRIMARY KEY, state TEXT, folders INTEGER, previews INTEGER, checked_at TEXT)""")
            archive.execute("""INSERT INTO capture_sources VALUES ('iphone_line', ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(source) DO UPDATE SET state=excluded.state, folders=excluded.folders,
                    previews=excluded.previews, checked_at=excluded.checked_at""", receipt)
        mirror.last_receipt = receipt
    return status


def prepare_archive(path):
    if path is not None:
        try:
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600))
        except FileExistsError:
            if path.is_symlink() or not path.is_file():
                raise ValueError('擷取檔必須是一般檔案')
    db = sqlite3.connect(path if path is not None else ':memory:', timeout=5)
    db.execute('CREATE TABLE IF NOT EXISTS notifications (event_key TEXT PRIMARY KEY, '
               'id INTEGER, app TEXT, app_name TEXT, registered_app TEXT, payload_app TEXT, '
               'time TEXT, sender TEXT, sender_source TEXT, conversation TEXT, '
               'title TEXT, subtitle TEXT, body TEXT)')
    return db


def event_key(row, event):
    uid = row[5]
    if isinstance(uid, bytes):
        uid = uid.hex()
    if uid:
        return f"{event['app']}/{uid}"
    # Native databases normally have a notification UUID. Older fixtures may not.
    identity = [event['app'], row[0], row[2] if row[2] is not None else row[3]]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def display(event):
    fields = {'通知時間': event['time'], '通知 App': event['app_name'], 'App 識別碼': event['app'],
              '來訊者': event['sender'], '來訊者依據': event['sender_source']}
    if not event['sender'] and event['title']:
        fields['通知顯示名稱（來訊者或對話）'] = event['title']
    fields.update({'對話或群組': event['conversation'], '標題': event['title'],
                   '副標題': event['subtitle'], '通知內容': event['body']})
    print(json_line(fields), flush=True)


def source_label(value):
    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.:/-]{1,250}', value):
        return value
    return '(未提供或非識別碼)'


def source_hints(value, path=(), depth=0):
    # Record only paths to LINE's bundle ID. Never copy notification text or arbitrary values.
    if depth > 8:
        return
    if isinstance(value, bytes):
        value = parse(value)
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str) or not re.fullmatch(r'[$A-Za-z_][A-Za-z0-9_.$-]{0,70}', key):
                continue
            if key in {'body', 'titl', 'subt', 'title', 'subtitle', 'alert'}:
                continue
            yield from source_hints(child, (*path, key), depth + 1)
    elif isinstance(value, list):
        for child in value[:256]:
            yield from source_hints(child, (*path, '[]'), depth + 1)
    elif isinstance(value, str) and value.casefold() in {'jp.naver.line', 'jp.naver.line.mac'}:
        yield '.'.join(path)


def save_sources(path, summary):
    records = [{'registered': a, 'payload': b, 'line_id_paths': list(paths), 'count': n}
               for (a, b, paths), n in sorted(summary.items())]
    write_json(path, records)


def capture_snapshot(reader, query, archive, source_report=None, show_existing=False, emit=True,
                     active=None):
    changes = []
    sources = Counter()
    with archive:
        for row in reader.execute(query + ' ORDER BY r.rec_id'):
            if source_report:
                value = parse(row[1]) or {}
                paths = tuple(sorted(set(source_hints(value))))
                sources[(source_label(row[4]), source_label(value.get('app')), paths)] += 1
            event = decode(row, DEFAULT_IDS)
            if event is None:
                continue
            key = event_key(row, event)
            if active is not None and event['app_name'] == 'LINE':
                active[key] = event
            updated = store_event(archive, key, event)
            if updated or show_existing:
                changes.append(event)
    if source_report:
        save_sources(source_report, sources)
    if emit:
        for event in changes:
            display(event)
    return len(changes)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--db', type=Path, default=DEFAULT_DB)
    cli.add_argument('--output', type=Path)
    cli.add_argument('--sources', type=Path)
    cli.add_argument('--once', action='store_true', help='capture currently retained notifications and exit')
    cli.add_argument('--mirror-dir', type=Path, help='iPhone mirror directory (automatic for the real macOS database)')
    args = cli.parse_args()
    database = args.db.expanduser().resolve()
    mirror_dir = args.mirror_dir.expanduser() if args.mirror_dir else (DEFAULT_MIRROR if database == DEFAULT_DB.resolve() else None)
    mirror = Mirror(mirror_dir) if mirror_dir else None
    output = args.output.expanduser() if args.output is not None else ROOT / ARCHIVE_FILE
    report = args.sources.expanduser() if args.sources is not None else ROOT / SOURCE_REPORT
    try:
        if output.resolve() == (ROOT / ARCHIVE_FILE).resolve() and (ROOT / ARCHIVE_FILE.name).exists():
            raise RuntimeError('請先用「一鍵啟動」搬移舊版收件匣，再使用純文字擷取。')
        protect_inputs([database], [output, report], mirror_dir)
        for directory in (output.parent, report.parent):
            directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        with closing(prepare_archive(output)) as archive:
            version = source_version(database)
            with snapshot(database, version) as reader:
                query = record_query(reader, include_uuid=True)
                total = capture_snapshot(reader, query, archive, report, show_existing=True)
            print(f'已顯示 {total} 則 Mac 來源通知。擷取檔：{args.output or ARCHIVE_FILE}', file=sys.stderr, flush=True)
            mirror_status = capture_mirror(mirror, archive, emit=True, show_existing=True)
            if mirror:
                print(f'iPhone LINE 來源狀態：{mirror_status}', file=sys.stderr, flush=True)
            if args.once:
                return 0
            print('正在接收新增及更新的通知。按 Control-C 停止。', file=sys.stderr, flush=True)
            while True:
                time.sleep(2)
                try:
                    latest = source_version(database)
                    if latest != version:
                        with snapshot(database, latest) as reader:
                            query = record_query(reader, include_uuid=True)
                            capture_snapshot(reader, query, archive, report)
                        version = latest
                except (FileNotFoundError, RuntimeError):
                    pass
                new_status = capture_mirror(mirror, archive, emit=True)
                if new_status != mirror_status:
                    print(f'iPhone LINE 來源狀態：{new_status}', file=sys.stderr, flush=True)
                    mirror_status = new_status
    except KeyboardInterrupt:
        return 0
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as error:
        print(f'擷取失敗：{error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
