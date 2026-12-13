# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from line_unreadcall import dashboard, machine, review_api
from line_unreadcall.alerts import linphone_adapter, linphone_diagnostics, linphone_install
from line_unreadcall.alerts.keychain import VaultError
from line_unreadcall.alerts.linphone_call import parent_disconnected
from line_unreadcall.alerts.linphone_sdk import device_state
from line_unreadcall.alerts.reminders import Reminders, match_route
from line_unreadcall.alerts.windows_vault import WindowsVault
from line_unreadcall.notifications import windows_notifications as win
from line_unreadcall.notifications.capture_notifications import prepare_archive, protect_inputs, store_event
from line_unreadcall.notifications.notification_source import timestamp

TOAST = ('<toast><visual><binding template="ToastGeneric"><text>測試員 [甲組]</text>'
         '<text>第一行 &amp; 第二行</text><text>🟢</text><text placement="attribution">來源</text>'
         '</binding></visual><actions><action content="略過"/></actions></toast>')
ARRIVAL = win.FILETIME_EPOCH + 1001 * win.TICKS
RC_ID = 'LINE.RC_x486b4ff3yryg!LINE.RC'
DESKTOP_ID = 'NAVER.WIN32_LINEwin8_8ptj331gd3tyt!LINE'
COMMUNITY = '[測試地區]A1.A2-討論社群'


class WindowsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        env = patch.dict(os.environ, {name: str(self.root) for name in (
            'LOCALAPPDATA', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432')})
        env.start()
        self.addCleanup(env.stop)
        program_files = patch.object(linphone_install, 'windows_program_files', return_value=self.root)
        program_files.start()
        self.addCleanup(program_files.stop)
        self.source = machine.windows_notifications_db()
        self.source.parent.mkdir(parents=True)
        self.db = sqlite3.connect(self.source)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE NotificationHandler(RecordId INTEGER PRIMARY KEY, PrimaryId TEXT);
            CREATE TABLE Notification(Id INTEGER PRIMARY KEY, HandlerId, Type, ArrivalTime, ExpiryTime, Payload);
        """)
        self.db.executemany('INSERT INTO NotificationHandler VALUES (?, ?)',
                            [(1, RC_ID.lower()), (2, RC_ID + '.fake')])
        self.db.commit()
        self.reader = win.WindowsNotifications(self.source)
        self.archive = prepare_archive(None)
        self.addCleanup(self.archive.close)

    def insert(self, payload=TOAST, handler=1, kind='toast', arrival=ARRIVAL, expiry=0):
        with self.db:
            self.db.execute('INSERT INTO Notification VALUES (NULL, ?, ?, ?, ?, ?)',
                            (handler, kind, arrival, expiry, payload))

    def test_wal_only_line_toasts_and_inbox_source(self):
        self.insert(TOAST.encode('utf-16'))
        self.insert(handler=2)
        self.insert(kind='tile')
        self.insert(expiry=ARRIVAL + 1)
        self.insert(arrival=None)
        self.insert(b'<toast>')
        self.insert(TOAST + ' ' * win.MAX_PAYLOAD)
        self.insert('<!DOCTYPE toast [<!ENTITY x "bad">]>' + TOAST)
        path = self.root / 'archive.sqlite3'
        review_api.initialize(path)
        with closing(prepare_archive(path)) as archive:
            events, info = self.reader.poll(archive)
            self.assertEqual(info['status'], 'active')
            self.assertEqual(len(events), 1)
            event, = events.values()
            self.assertEqual(timestamp(event['time']), 1001)
            self.assertEqual((event['sender'], event['conversation'], event['body']),
                             ('測試員', '甲組', '第一行 & 第二行\n🟢'))
            self.assertEqual(self.reader.poll(archive)[0], events)
            self.db.execute('DELETE FROM Notification')
            self.db.commit()
            self.assertEqual(self.reader.poll(archive)[0], {})
        with review_api.connect(path, readonly=True) as db:
            saved, = review_api.inbox(db, {})['notifications']
            self.assertEqual(saved['source'], 'windows_notification_center')
            self.assertEqual(saved['app_id'], RC_ID.lower())

    def test_openchat_sender_and_full_group_name(self):
        title = f'測試員 [{COMMUNITY}]'
        with self.db:
            self.db.execute('INSERT INTO NotificationHandler VALUES (3, ?)', (DESKTOP_ID,))
        self.insert(TOAST.replace('測試員 [甲組]', title), handler=3)
        event, = self.reader.poll(self.archive)[0].values()
        self.assertEqual((event['sender'], event['conversation']), ('測試員', COMMUNITY))
        self.assertEqual((event['title'], event['body'], event['app']), (title, '第一行 & 第二行\n🟢', DESKTOP_ID))
        self.assertEqual(self.archive.execute('SELECT sender, conversation, title FROM notifications').fetchone(),
                         ('測試員', COMMUNITY, title))
        settings = {'groups': [COMMUNITY], 'senders': ['測試員']}
        self.assertEqual(match_route(event, settings), ('group', COMMUNITY))
        self.assertEqual(match_route(event, settings | {'groups': []}), ('sender', '測試員'))

    def test_windows_title_boundaries(self):
        for title, expected in (
            ('測試員[群組]', ('測試員', '群組')),
            ('測試員　[ [地區]討論[公告] ]', ('測試員', '[地區]討論[公告]')),
            ('測試員 [甲[乙[丙]]]', ('測試員', '甲[乙[丙]]')),
            ('測試員', ('測試員', None)),
            ('LINE', (None, None)),
        ):
            with self.subTest(title=title):
                self.assertEqual(win.windows_line_names(title), expected)
        for title in ('[社群]', '甲 []', '甲 [  ]', '甲 [[分類]社群', '甲 [社群]]',
                      '甲 [社群] [其他]', '甲 [群]尾註', '甲 [社\n群]', '甲] [群]'):
            with self.subTest(title=title):
                self.assertEqual(win.windows_line_names(title), (title, None))

    def test_openchat_archive_and_rescan_preserve_review_until_content_changes(self):
        title = f'測試員 [{COMMUNITY}]'
        payload = TOAST.replace('測試員 [甲組]', title)
        self.insert(payload)
        path = self.root / 'legacy.sqlite3'
        review_api.initialize(path)
        legacy = win.decode_toast(1, ARRIVAL, payload, RC_ID.lower())
        legacy.update(sender=title, conversation=None)
        with review_api.connect(path) as db:
            store_event(db, f'windows/1/{ARRIVAL}', legacy)
            db.execute("UPDATE review_queue SET state='reviewed', decision='skip'")
        with review_api.connect(path, readonly=True) as db:
            saved, = review_api.inbox(db, {'search': COMMUNITY})['notifications']
            self.assertEqual((saved['sender'], saved['conversation'], saved['title']), ('測試員', COMMUNITY, title))
            self.assertEqual(db.execute('SELECT sender FROM notifications').fetchone()[0], title)
        with review_api.connect(path) as db:
            event, = self.reader.poll(db)[0].values()
            self.assertEqual((event['sender'], event['conversation']), ('測試員', COMMUNITY))
            saved, = review_api.inbox(db, {})['notifications']
            self.assertEqual((saved['state'], saved['decision'], saved['revision']), ('reviewed', 'skip', 1))
            with self.db:
                self.db.execute('UPDATE Notification SET Payload=?', (payload.replace('第一行', '新內容'),))
            self.reader.poll(db)
            changed, = review_api.inbox(db, {})['notifications']
            self.assertEqual((changed['state'], changed['decision'], changed['revision']), ('pending', None, 2))
            self.assertIn('新內容', changed['body'])

    def test_archived_names_and_other_sources_are_left_alone(self):
        title = f'測試員 [{COMMUNITY}]'
        path = self.root / 'inbox.sqlite3'
        review_api.initialize(path)
        cases = [
            ('windows/1', DESKTOP_ID, '已知來訊者', None),
            ('windows/2', DESKTOP_ID, title, '已知群組'),
            ('windows/3', RC_ID + '.fake', title, None),
            ('feed/4', RC_ID, title, None),
        ]
        with review_api.connect(path) as db:
            for key, app, sender, group in cases:
                event = win.decode_toast(1, ARRIVAL, TOAST, app)
                event.update(title=title, sender=sender, conversation=group)
                store_event(db, key, event)
            rows = review_api.inbox(db, {})['notifications']
            self.assertCountEqual([(r['notification_id'], r['app_id'], r['sender'], r['conversation'])
                                   for r in rows], cases)

    def test_openchat_member_rule_only_calls_for_selected_member(self):
        phone = Mock()
        phone.controls.return_value = []
        now = 1000
        reminders = Reminders(self.root / 'test.json', phone, Mock(), wall=lambda: now, clock=lambda: now)
        self.addCleanup(reminders.close)
        reminders.change({'enabled': True, 'phone_sip': 'sip:test@example.org', 'groups': [COMMUNITY],
                          'group_policies': {COMMUNITY: {'call_mode': 'off', 'members_enabled': True,
                              'members': {'測試員': {'call_mode': 'immediate'}}}}})
        now = 1002
        self.insert(TOAST.replace('測試員 [甲組]', f'其他人 [{COMMUNITY}]'))
        reminders.tick(self.reader.poll(self.archive)[0])
        phone.call.assert_not_called()
        self.insert(TOAST.replace('測試員 [甲組]', f'測試員 [{COMMUNITY}]'))
        reminders.tick(self.reader.poll(self.archive)[0])
        phone.call.assert_called_once_with('sip:test@example.org')

    def test_desktop_only_registration_and_lookalikes(self):
        with self.db:
            self.db.execute('DELETE FROM NotificationHandler WHERE RecordId=1')
            self.db.executemany('INSERT INTO NotificationHandler VALUES (?, ?)',
                                [(3, DESKTOP_ID + '.fake'), (4, 'other.' + DESKTOP_ID)])
        for handler in (2, 3, 4):
            self.insert(handler=handler)
        events, info = self.reader.poll(self.archive)
        self.assertEqual((events, info['native']), ({}, 'line_unregistered'))
        with self.db:
            self.db.execute('INSERT INTO NotificationHandler VALUES (5, ?)', (DESKTOP_ID,))
        self.insert(handler=5)
        events, info = self.reader.poll(self.archive)
        self.assertEqual(info['native'], 'active')
        event, = events.values()
        self.assertEqual((event['app'], event['registered_app']), (DESKTOP_ID, DESKTOP_ID))

    def test_both_sources_preserve_actual_ids_in_storage_and_api(self):
        with self.db:
            self.db.execute('INSERT INTO NotificationHandler VALUES (3, ?)', (DESKTOP_ID,))
        self.insert(handler=1)
        self.insert(handler=2)
        self.insert(handler=3)
        path = self.root / 'both.sqlite3'
        review_api.initialize(path)
        with closing(prepare_archive(path)) as archive:
            for _ in range(2):
                events, _ = self.reader.poll(archive)
                self.assertEqual(len(events), 2)
            self.assertCountEqual(archive.execute('SELECT app, registered_app FROM notifications'),
                                  [(RC_ID.lower(), RC_ID.lower()), (DESKTOP_ID, DESKTOP_ID)])
        with review_api.connect(path, readonly=True) as db:
            rows = review_api.inbox(db, {'app': 'LINE'})['notifications']
            self.assertCountEqual([row['app_id'] for row in rows], [RC_ID.lower(), DESKTOP_ID])

    def test_expiry_even_if_database_is_unchanged(self):
        self.insert(expiry=ARRIVAL + 2 * win.TICKS)
        with patch.object(win.time, 'time_ns', return_value=1002 * 10**9):
            self.assertEqual(len(self.reader.poll(self.archive)[0]), 1)
        with patch.object(win.time, 'time_ns', return_value=1003 * 10**9):
            self.assertEqual(self.reader.poll(self.archive)[0], {})

    def test_line_unregistered_unavailable_and_empty_are_distinct(self):
        events, info = self.reader.poll(self.archive)
        self.assertEqual((events, info['status']), ({}, 'active'))
        self.db.execute('DELETE FROM NotificationHandler')
        self.db.commit()
        self.assertEqual(self.reader.poll(self.archive)[1]['native'], 'line_unregistered')
        self.db.execute('DROP TABLE Notification')
        self.db.commit()
        self.assertEqual(self.reader.poll(self.archive)[1]['native'], 'unavailable')
        with patch.object(sys, 'platform', 'win32'):
            for folder in (self.source.parent, self.root / 'linphone', self.root / 'LINE'):
                with self.assertRaises(ValueError):
                    protect_inputs([], [folder / 'archive.db'])

    def test_new_preview_triggers_exactly_one_mock_call(self):
        phone = Mock()
        phone.controls.return_value = []
        now = 1000
        reminders = Reminders(self.root / 'test.json', phone, Mock(), wall=lambda: now, clock=lambda: now)
        self.addCleanup(reminders.close)
        reminders.change({'enabled': True, 'phone_sip': 'sip:test@example.org', 'senders': ['甲'],
                          'sender_policies': {'甲': {'call_mode': 'immediate'}}})
        direct = TOAST.replace('測試員 [甲組]', '甲').encode('utf-8')
        self.insert(direct, arrival=ARRIVAL - 2 * win.TICKS)
        now = 1002
        reminders.tick(self.reader.poll(self.archive)[0])
        phone.call.assert_not_called()
        self.insert(direct)
        for _ in range(2):
            reminders.tick(self.reader.poll(self.archive)[0])
        phone.call.assert_called_once_with('sip:test@example.org')

    def test_late_toast_behind_newer_arrival_is_compared_once(self):
        phone = Mock()
        phone.controls.return_value = []
        now = 1000
        worker = Reminders(self.root / 'late.json', phone, Mock(), wall=lambda: now, clock=lambda: now)
        self.addCleanup(worker.close)
        worker.change({'enabled': True, 'phone_sip': 'sip:test@example.org', 'groups': ['甲組'],
                       'group_policies': {'甲組': {'call_mode': 'off', 'keywords_enabled': True,
                                                 'keywords': ['回電']}}})
        now = 1600
        self.insert(arrival=ARRIVAL + 598 * win.TICKS)
        worker.tick(self.reader.poll(self.archive)[0], {5})
        phone.call.assert_not_called()
        self.insert(TOAST.replace('第一行', '請回電'), arrival=ARRIVAL)
        for now in (1605, 1610, 1900):
            worker.tick(self.reader.poll(self.archive)[0], {5})
        phone.call.assert_called_once_with('sip:test@example.org')
        self.assertEqual(self.archive.execute('SELECT count(*) FROM notifications').fetchone()[0], 2)

    def test_check_autoselects_windows_and_respects_configured_feed(self):
        self.insert()
        profile = self.root / 'machine.json'
        profile.write_text('{}', encoding='utf-8')
        def check(*extra):
            args = ['app', '--check', '--settings', str(self.root / 'missing.json'),
                    '--machine-config', str(profile), '--output', str(self.root / 'out.sqlite3'), *extra]
            with patch.object(sys, 'argv', args), patch.object(sys, 'platform', 'win32'), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(dashboard.main(), 1)  # No phone, destination or rules.
            self.assertNotIn('測試員', output.getvalue())
            return json.loads(output.getvalue())
        self.assertEqual(check()['line_previews'], 1)
        profile.write_text('{"notification_feed":"absent-feed.json"}', encoding='utf-8')
        self.assertEqual(check()['native'], 'disabled')
        self.assertEqual(check('--db', str(self.source))['line_previews'], 1)
        self.assertFalse((self.root / 'out.sqlite3').exists())
        self.assertFalse((self.root / 'local-api.token').exists())

    def test_missing_sdk_never_falls_back_to_the_desktop_uri(self):
        with patch.object(sys, 'platform', 'win32'), patch.object(linphone_adapter.subprocess, 'Popen') as launch:
            phone = linphone_adapter.Linphone(self.root / 'missing')
            self.addCleanup(phone.close)
            self.assertEqual(linphone_diagnostics.inspect('missing', False, phone.db)['app']['status'], 'missing')
            with self.assertRaises(FileNotFoundError):
                phone.call('sip:test@example.org')
            binary = self.root / 'Linphone/bin/linphone.exe'
            binary.parent.mkdir(parents=True)
            binary.touch()
            self.assertEqual(linphone_install.windows_executable(), binary)
            with self.assertRaises(ValueError):
                phone.call('sip:test@example.org?linphone-action=show')
            with self.assertRaises(FileNotFoundError):
                phone.call('sip:test@example.org')
            message = linphone_adapter.ControlMessage('sip:test@example.org', 'sip:desk@example.org', '提醒關閉')
            phone._send_reply(message, '【LINE 提醒】電話提醒已關閉。')
            self.assertEqual(phone.reply_status, 'failed')
            launch.assert_not_called()
            report = linphone_diagnostics.inspect('missing', False, phone.db)
            self.assertEqual(report['windows_sdk'], 'missing')
            self.assertIn('找不到完整', list(linphone_diagnostics.startup_lines(report))[-1])

    def sdk_files(self):
        for name in ('bin/linphone.exe', 'bin/liblinphone.dll', 'bin/bctoolbox.dll',
                     'share/linphone/rootca.pem', 'lib/mediastreamer/plugins/libmswasapi.dll'):
            path = self.root / 'Linphone' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def test_windows_sdk_worker_driven_by_line_preview_reports_call_result(self):
        self.sdk_files()
        with (patch.object(sys, 'platform', 'win32'),
              patch.object(linphone_adapter.subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True),
              patch.object(linphone_adapter.subprocess, 'Popen') as launch):
            phone = linphone_adapter.Linphone(self.root / 'missing', call_dir=self.root / '撥號')
            self.addCleanup(phone.close)
            report = linphone_diagnostics.inspect('configured', True, phone.db)
            self.assertEqual((report['automatic_dial'], report['windows_sdk']), ('srtp', 'missing_profile'))
            profile = linphone_install.desktop_config()
            profile.parent.mkdir(parents=True, exist_ok=True)
            profile.touch()
            report = linphone_diagnostics.inspect('configured', True, phone.db)
            self.assertEqual(report['windows_sdk'], 'found')
            self.assertIn('強制 SRTP', list(linphone_diagnostics.startup_lines(report))[-1])
            now = 1000
            path = self.root / 'inbox.sqlite3'
            review_api.initialize(path)
            reminders = Reminders(self.root / 'test.json', phone, Mock(), wall=lambda: now, clock=lambda: now,
                                  archive=path)
            self.addCleanup(reminders.close)
            reminders.change({'enabled': True, 'phone_sip': 'sip:test@example.org', 'groups': ['甲組'],
                              'group_policies': {'甲組': {'call_mode': 'immediate'}}})
            self.insert()
            now = 1002
            with closing(prepare_archive(path)) as archive:
                reminders.tick(self.reader.poll(archive)[0])
            with review_api.connect(path, readonly=True) as db:
                saved, = review_api.inbox(db, {'reminder':'group'})['notifications']
                self.assertEqual((saved['source'], saved['reminder_state']), ('windows_notification_center', 'dialing'))
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0][-1], 'line_unreadcall.alerts.linphone_call')
            self.assertNotIn('sip:test@example.org', ' '.join(launch.call_args.args[0]))
            worker = launch.return_value
            self.assertEqual(json.loads(worker.stdin.write.call_args.args[0]),
                             {'peer': 'sip:test@example.org', 'state': str(phone.call_dir)})
            with self.assertRaises(BlockingIOError):
                phone.call('sip:test@example.org')
            worker.poll.return_value = None
            self.assertEqual(reminders.snapshot()['last_dial']['result'], 'dialing')
            worker.poll.return_value = linphone_adapter.CallExit.REJECTED
            self.assertEqual(reminders.snapshot()['last_dial']['result'], 'rejected')
            with review_api.connect(path, readonly=True) as db:
                saved, = review_api.inbox(db, {'reminder':'call_error'})['notifications']
                self.assertEqual((saved['reminder_trigger'], saved['reminder_state']), ('group', 'rejected'))
                self.assertEqual(review_api.summary(db)['dialed'], 0)
            worker.stdin.close.assert_called_once()

    def test_windows_reply_uses_receiving_account_and_private_worker(self):
        self.sdk_files()
        with (patch.object(sys, 'platform', 'win32'),
              patch.object(linphone_adapter.subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True),
              patch.object(linphone_adapter.subprocess, 'run') as run):
            phone = linphone_adapter.Linphone(self.root / 'missing', reply_dir=self.root / '回覆')
            self.addCleanup(phone.close)
            self.assertEqual(phone.reply_status, 'waiting')
            message = linphone_adapter.ControlMessage('sip:phone@example.org', 'sip:desk@example.org', '提醒關閉')
            reminders = Reminders(self.root / 'test.json', phone, Mock())
            self.addCleanup(reminders.close)
            reminders.change({'phone_sip': message.peer, 'desktop_sip': message.local})
            with patch.object(phone, 'controls', return_value=[message]):
                reminders.tick({})
            phone.replies.shutdown(wait=True)
            self.assertEqual(phone.reply_status, 'accepted')
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1], 'line_unreadcall.alerts.linphone_reply')
            self.assertEqual(json.loads(run.call_args.kwargs['input']),
                             {'peer': message.peer, 'local': message.local,
                              'text': '【LINE 提醒】電話提醒已關閉。', 'state': str(phone.reply_dir)})

    @unittest.skipUnless(os.name == 'nt', 'Requires Windows pipe and file locking')
    def test_worker_device_lock_and_parent_shutdown(self):
        import time
        root, local = self.root / '資料' / '憑證', 'sip:test@example.org'
        with device_state(root, local) as first:
            with self.assertRaises(OSError), device_state(root, local):
                self.fail('another worker acquired the same device')
        with device_state(root, local) as second:
            self.assertEqual(first, second)
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, 'rb') as reader:
            with os.fdopen(write_fd, 'wb'):
                closed = parent_disconnected(reader)
                self.assertFalse(closed())
            for _ in range(100):
                if closed():
                    break
                time.sleep(0.01)
            self.assertTrue(closed())

    @unittest.skipUnless(os.name == 'nt', 'Requires Windows DPAPI')
    def test_windows_vault_synthetic_key_only(self):
        path = self.root / 'synthetic.dpapi'
        vault = WindowsVault(path)
        with self.assertRaises(VaultError):
            vault.store('invalid')
        secret = 'sk-test-' + os.urandom(12).hex()
        vault.store(secret)
        self.assertTrue(vault.has_key())
        self.assertNotIn(secret.encode(), bytes.fromhex(json.loads(path.read_bytes())))
        self.assertEqual(vault.read(), secret)
        path.write_bytes(b'"00"')
        with self.assertRaises(VaultError):
            vault.read()
        vault.delete()
        self.assertFalse(vault.has_key())
