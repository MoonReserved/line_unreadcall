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
from line_unreadcall.alerts.reminders import Reminders
from line_unreadcall.alerts.windows_vault import WindowsVault
from line_unreadcall.notifications import windows_notifications as win
from line_unreadcall.notifications.capture_notifications import prepare_archive, protect_inputs
from line_unreadcall.notifications.notification_source import timestamp

TOAST = ('<toast><visual><binding template="ToastGeneric"><text>測試員 [甲組]</text>'
         '<text>第一行 &amp; 第二行</text><text>🟢</text><text placement="attribution">來源</text>'
         '</binding></visual><actions><action content="略過"/></actions></toast>')
ARRIVAL = win.FILETIME_EPOCH + 1001 * win.TICKS


class WindowsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        env = patch.dict(os.environ, {name: str(self.root) for name in (
            'LOCALAPPDATA', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432')})
        env.start()
        self.addCleanup(env.stop)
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
                            [(1, win.LINE_ID.lower()), (2, win.LINE_ID + '.fake')])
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

    def test_dial_only_targets_installed_desktop_without_shell(self):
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
            launch.assert_not_called()
            self.assertEqual(phone.call('sip:test@example.org'), 'handed_off')
            self.assertEqual(launch.call_args.args[0],
                             [str(binary), 'sip-linphone:test@example.org?linphone-action=call'])
            self.assertFalse(launch.call_args.kwargs.get('shell'))

    @unittest.skipUnless(os.name == 'nt', 'Requires Windows DPAPI')
    def test_windows_vault_synthetic_key_only(self):
        path = self.root / 'synthetic.dpapi'
        vault = WindowsVault(path)
        with self.assertRaises(VaultError):
            vault.store('invalid')
        secret = 'sk-testOnlySynthetic'
        vault.store(secret)
        self.assertTrue(vault.has_key())
        self.assertNotIn(secret.encode(), bytes.fromhex(json.loads(path.read_bytes())))
        self.assertEqual(vault.read(), secret)
        path.write_bytes(b'"00"')
        with self.assertRaises(VaultError):
            vault.read()
        vault.delete()
        self.assertFalse(vault.has_key())
