# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import tempfile
import unittest
import sqlite3
import plistlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from line_unreadcall.notifications.line_watch import open_readonly, newest, read_batch, discover, DEFAULT_IDS
from line_unreadcall.notifications.capture_notifications import capture_snapshot, prepare_archive
from contextlib import closing, redirect_stdout
from io import StringIO
from line_unreadcall.notifications.line_watch import decode, record_query

MODULE = 'line_unreadcall.notifications.line_watch'


class TestWatch(unittest.TestCase):
    def test_native_line_title_splits_sender_and_group_without_losing_raw_title(self):
        for title in ('甲 [測試群組]', '甲[測試群組]', ' 甲　[ 測試群組 ]  '):
            with self.subTest(title=title):
                blob = plistlib.dumps({'req': {'titl': title, 'subt': '其他文字'}}, fmt=plistlib.FMT_BINARY)
                event = decode((1, blob, 0, 1, 'jp.naver.line.mac'), DEFAULT_IDS)
                self.assertEqual((event['sender'], event['conversation']), ('甲', '測試群組'))
                self.assertEqual((event['title'], event['subtitle']), (title, '其他文字'))
                self.assertIn('Mac LINE', event['sender_source'])

    def test_native_line_names_prefer_explicit_fields(self):
        for info, expected in [
            ({'senderName': '乙'}, ('乙', '甲組')),
            ({'conversationName': '乙組'}, ('甲', '乙組')),
            ({'senderName': '乙', 'groupName': '乙組'}, ('乙', '乙組')),
        ]:
            blob = plistlib.dumps({'app': 'jp.naver.line.mac', 'req': {'titl': '甲 [甲組]', 'info': info}})
            event = decode((1, blob, 0, 1), DEFAULT_IDS)
            self.assertEqual((event['sender'], event['conversation']), expected)
            if 'senderName' in info:
                self.assertEqual(event['sender_source'], 'req.info.senderName')

    def test_bracket_inference_skips_ambiguous_names_and_other_apps(self):
        titles = ['甲', '[甲組]', '甲 [ ]', '甲 [未完', '甲 [甲組] 附註', '甲 [[甲組]]', '甲\n[甲組]']
        cases = [('jp.naver.line.mac', title) for title in titles]
        cases.extend([('jp.naver.line', '甲 [甲組]'), ('com.apple.MobileSMS', '甲 [甲組]')])
        for app, title in cases:
            with self.subTest(app=app, title=title):
                blob = plistlib.dumps({'app': app, 'req': {'titl': title, 'body': '甲 [甲組]'}})
                event = decode((1, blob, 0, 1), DEFAULT_IDS)
                self.assertIsNone(event['sender'])
                self.assertIsNone(event['conversation'])

    def test_wal_and_filters(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'db'
            writer = sqlite3.connect(path)
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('CREATE TABLE record (rec_id INTEGER PRIMARY KEY, data BLOB, request_date REAL, delivered_date REAL)')
            def add(id, app, body):
                blob = plistlib.dumps({'app': app, 'req': {'titl':'測試群組','subt':'測試者','body':body}}, fmt=plistlib.FMT_BINARY)
                writer.execute('INSERT INTO record VALUES (?, ?, ?, ?)', (id, blob, 800000000, 800000001))
            add(1, 'jp.naver.line.mac', 'old')
            writer.commit()
            reader = open_readonly(path)
            self.assertEqual(newest(reader), 1)
            add(2, 'jp.naver.line.mac', '測試訊息')
            add(3, 'other.app', 'private')
            add(4, 'jp.naver.line', 'mirror test')
            add(5, 'jp.naver.line.fake', 'not allowed')
            writer.execute('INSERT INTO record VALUES (6, ?, NULL, NULL)', (b'bad plist',))
            writer.commit()
            cursor, events = read_batch(reader, 1, DEFAULT_IDS)
            self.assertEqual(cursor, 6)
            self.assertEqual([e['id'] for e in events], [2,4])
            self.assertEqual(events[0]['body'], '測試訊息')
            self.assertEqual(events[0]['subtitle'], '測試者')
            self.assertEqual(read_batch(reader, cursor, DEFAULT_IDS), (6, []))
            self.assertIn('other.app', discover(reader))
            with self.assertRaises(sqlite3.OperationalError):
                reader.execute('DELETE FROM record')
            reader.close(); writer.close()

class TestWatchCLI(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'notifications #1'
        self.writer = sqlite3.connect(self.path)
        self.addCleanup(self.writer.close)
        self.writer.execute('PRAGMA journal_mode=WAL')
        self.writer.execute('CREATE TABLE app (app_id INTEGER PRIMARY KEY, identifier TEXT)')
        self.writer.execute('CREATE TABLE record (rec_id INTEGER PRIMARY KEY, app_id INTEGER, data BLOB)')
        self.writer.executemany('INSERT INTO app VALUES (?, ?)', [
            (1, 'jp.naver.line.mac'), (2, 'com.apple.MobileSMS'), (3, 'other.app')])
        self.writer.commit()

    def insert(self, app_id, payload):
        self.writer.execute('INSERT INTO record (app_id, data) VALUES (?, ?)',
                            (app_id, plistlib.dumps(payload, fmt=plistlib.FMT_BINARY)))
        self.writer.commit()

    def command(self, *args):
        return [sys.executable, '-X', 'utf8', '-B', '-m', MODULE, '--db', str(self.path), *args]

    def test_check_counts_without_disclosing_content(self):
        self.insert(1, {'req': {'body': 'sensitive preview'}})
        self.insert(2, {'req': {'titl': 'private phone number', 'body': '  '}})
        self.insert(3, {'req': {'body': 'other app secret'}})
        result = subprocess.run(self.command('--check'), capture_output=True, encoding='utf-8', check=True)
        self.assertEqual(json.loads(result.stdout), {
            'LINE': {'通知': 1, '有正文欄位文字': 1},
            '訊息': {'通知': 1, '有正文欄位文字': 0}})
        self.assertEqual(result.stderr, '')

    def test_check_uses_only_last_200_records(self):
        self.insert(1, {'req': {'body': 'outside the recent window'}})
        self.writer.executemany('INSERT INTO record (app_id, data) VALUES (3, ?)',
                                [(b'<?xml version="1.0"?><plist>',)] * 200)
        self.writer.commit()
        result = subprocess.run(self.command('--check', '--app-id', 'jp.naver.line.mac'),
                                capture_output=True, encoding='utf-8', check=True)
        self.assertEqual(json.loads(result.stdout), {'LINE': {'通知': 0, '有正文欄位文字': 0}})

    def test_live_counts_ignore_history_and_observe_committed_wal(self):
        self.insert(1, {'req': {'body': 'old'}})
        # Windows select() only supports sockets, not subprocess pipes.
        with ThreadPoolExecutor(max_workers=1) as pool, subprocess.Popen(
                self.command('--counts-only', '--interval', '1'),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8') as process:
            try:
                self.assertIn('Monitoring', pool.submit(process.stderr.readline).result(timeout=5))
                self.insert(2, {'req': {'body': 'new private preview'}})
                self.assertEqual(json.loads(pool.submit(process.stdout.readline).result(timeout=5)), {
                    'LINE': {'通知': 0, '有正文欄位文字': 0},
                    '訊息': {'通知': 1, '有正文欄位文字': 1}})
            finally:
                process.terminate()

    def test_capture_fields_and_updates_without_duplicate_rows(self):
        self.insert(1, {'app': 'relay.example', 'req': {
            'titl': '測試群組', 'subt': '甲', 'body': '第一版',
            'info': {'senderName': '甲', 'groupName': '測試群組'}}})
        self.insert(2, {'req': {'titl': '+886 900-000-000', 'body': '測試來訊'}})
        self.insert(3, {'req': {'body': '其他 App 內容'}})
        output = self.path.parent / 'capture.db'
        report = self.path.parent / 'sources.json'
        with closing(open_readonly(self.path)) as reader, closing(prepare_archive(output)) as archive:
            query = record_query(reader, include_uuid=True)
            with redirect_stdout(StringIO()) as first:
                self.assertEqual(capture_snapshot(reader, query, archive, report), 2)
                self.assertEqual(capture_snapshot(reader, query, archive), 0)
            self.assertNotIn('其他 App 內容', first.getvalue())
            entries = archive.execute('SELECT app_name,sender,conversation,body FROM notifications ORDER BY id').fetchall()
            self.assertEqual(entries, [('LINE', '甲', '測試群組', '第一版'),
                                       ('訊息', '+886 900-000-000', None, '測試來訊')])
            self.writer.execute('UPDATE record SET data=? WHERE rec_id=1', (
                plistlib.dumps({'req': {'titl': '群組名稱', 'body': '更新'}}),))
            self.writer.commit()
            with redirect_stdout(StringIO()):
                self.assertEqual(capture_snapshot(reader, query, archive), 1)
            self.assertEqual(archive.execute('SELECT body,sender FROM notifications WHERE id=1').fetchone(), ('更新', None))
            self.assertEqual(archive.execute('SELECT COUNT(*) FROM notifications').fetchone()[0], 2)
        if os.name == 'posix':
            self.assertEqual(os.stat(output).st_mode & 0o777, 0o600)
        self.assertNotIn('測試來訊', report.read_text(encoding='utf-8'))

if __name__ == '__main__':
    unittest.main()
