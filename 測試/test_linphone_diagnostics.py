# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import json
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from line_unreadcall import dashboard
from line_unreadcall.alerts import linphone_diagnostics, reminder_config


class TestLinphoneDiagnostics(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_mac_application_checks_bundle_and_executable(self):
        self.assertEqual(linphone_diagnostics.mac_application((self.root,))['status'], 'missing')
        app = self.root / 'Linphone.app' / 'Contents'
        (app / 'MacOS').mkdir(parents=True)
        executable = app / 'MacOS' / 'linphone'
        executable.touch()
        executable.chmod(0o700)
        plist = app / 'Info.plist'
        info = {'CFBundleIdentifier': linphone_diagnostics.MAC_BUNDLE_ID, 'CFBundleExecutable': 'linphone',
                'CFBundleShortVersionString': '6.2.5'}
        plist.write_bytes(plistlib.dumps(info | {'CFBundleIdentifier': 'org.example.unrelated'}))
        self.assertEqual(linphone_diagnostics.mac_application((self.root,))['status'], 'missing')
        plist.write_bytes(plistlib.dumps(info))
        self.assertEqual(linphone_diagnostics.mac_application((self.root,)),
                         {'status': 'installed', 'version': '6.2.5'})

    def test_media_check_only_uses_saved_sip_fields(self):
        config = self.root / 'linphonerc'
        config.write_text('[sip]\nmedia_encryption=SRTP\nmedia_encryption_mandatory=1\n'
                          '[auth_info_0]\nmedia_encryption=none\npasswd=private', encoding='utf-8')
        self.assertEqual(linphone_diagnostics.desktop_media(config), {'encryption': 'srtp', 'mandatory': True})
        self.assertEqual(linphone_diagnostics.desktop_media(self.root / 'missing'),
                         {'encryption': 'unknown', 'mandatory': None})

    def test_startup_recovers_missing_or_invalid_target_without_writing(self):
        path = self.root / 'settings.json'
        for value, expected in [('', 'missing'), ('0912345678', 'invalid')]:
            with self.subTest(value=value):
                raw = json.dumps({'format_version': 2, 'enabled': True, 'phone_sip': value, 'groups': ['測試群組']})
                path.write_text(raw, encoding='utf-8')
                settings, target, needs_save, incompatible = reminder_config.load_for_startup(path)
                self.assertIsNone(incompatible)
                self.assertEqual(target, expected)
                self.assertEqual(settings['phone_sip'], '')
                self.assertEqual(settings['groups'], ['測試群組'])
                self.assertFalse(settings['enabled'])
                self.assertTrue(needs_save)
                self.assertEqual(path.read_text(encoding='utf-8'), raw)

    def test_startup_checks_legacy_destination_before_migration_and_flags_incompatible_version(self):
        old = self.root / 'reminder_settings.json'
        new = self.root / '設定' / old.name
        old.write_text(json.dumps({'format_version': 2, 'phone_sip': 'sip:phone@example.org', 'senders': ['測試']}),
                       encoding='utf-8')
        with (patch.object(dashboard, 'ROOT', self.root), patch.object(dashboard, 'SETTINGS_FILE', new),
              patch.object(dashboard, 'DEFAULT_PROMPT_FILE', self.root / 'default.txt'),
              patch.object(linphone_diagnostics.sys, 'platform', 'linux')):
            report = dashboard.startup_diagnostics(new, self.root / 'missing-linphone.db')
        self.assertIsNone(report['incompatible_warning'])
        self.assertEqual(report['destination'], 'configured')
        self.assertEqual(report['database'], 'unavailable')
        self.assertTrue(report['has_rules'])
        self.assertFalse(new.exists())

        old.write_text(json.dumps({'phone_sip': 'sip:phone@example.org', 'senders': ['舊版無版本標記']}),
                       encoding='utf-8')
        with (patch.object(dashboard, 'ROOT', self.root), patch.object(dashboard, 'SETTINGS_FILE', new),
              patch.object(dashboard, 'DEFAULT_PROMPT_FILE', self.root / 'default.txt'),
              patch.object(linphone_diagnostics.sys, 'platform', 'linux')):
            legacy_report = dashboard.startup_diagnostics(new, self.root / 'missing-linphone.db')
        self.assertIn('舊版設定檔', legacy_report['incompatible_warning'])
        self.assertEqual(legacy_report['destination'], 'missing')
        self.assertFalse(legacy_report['has_rules'])
        self.assertTrue(any('不相容' in line for line in linphone_diagnostics.startup_lines(legacy_report)))
