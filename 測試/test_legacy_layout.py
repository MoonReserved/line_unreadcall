# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from line_unreadcall import legacy_layout


class TestLegacyLayout(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        files = {
            'notification_messages.sqlite3': 'archive',
            'notification_messages.sqlite3-wal': 'journal',
            'reminder_settings.json': 'settings',
            'local-api.token': 'token',
            'dashboard.html': 'dashboard',
        }
        self.targets = {name: self.root / 'new' / target.name
                        for name, target in legacy_layout.LEGACY_FILES.items()}
        self.start = {name: data.encode() for name, data in files.items()}
        for name, data in self.start.items():
            (self.root / name).write_bytes(data)

    def migrate(self, lsof_result):
        with (patch.object(legacy_layout, 'ROOT', self.root),
              patch.object(legacy_layout, 'LEGACY_FILES', self.targets),
              patch.object(legacy_layout.sys, 'platform', 'darwin'),
              patch.object(legacy_layout.subprocess, 'run', return_value=lsof_result)):
            legacy_layout.migrate()

    def test_waits_for_database_to_close(self):
        running = subprocess.CompletedProcess([], 0, b'1234\n', b'')
        with self.assertRaisesRegex(RuntimeError, '舊版仍在使用'):
            self.migrate(running)
        self.assertFalse((self.root / 'new').exists())
        self.assertTrue(all((self.root / name).exists() for name in self.start))

    def test_moves_existing_files_and_can_be_repeated(self):
        closed = subprocess.CompletedProcess([], 1, b'', b'')
        self.migrate(closed)
        self.migrate(closed)
        for name, data in self.start.items():
            self.assertFalse((self.root / name).exists())
            self.assertEqual(self.targets[name].read_bytes(), data)
