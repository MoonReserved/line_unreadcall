# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import datetime as dt
import io
import json
import tempfile
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from line_unreadcall import machine
from line_unreadcall.alerts import ai_review, reminder_config
from line_unreadcall.alerts.usage import BudgetExceeded, UsageLedger
from line_unreadcall.notifications.capture_notifications import protect_inputs
from line_unreadcall.notifications.iphone_notifications import DEFAULT_MIRROR


class TestLocalBudget(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / 'usage.sqlite3'
        self.ledger = UsageLedger(self.path, lambda: dt.date(2026, 12, 31))
        self.settings = reminder_config.DEFAULTS | {'input_price': 1, 'output_price': 2, 'monthly_budget': 0.001}

    def test_atomic_reservations_under_concurrency(self):
        def attempt(_):
            try:
                return self.ledger.reserve(200, 200, self.settings)
            except BudgetExceeded:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            accepted = [r for r in pool.map(attempt, range(12)) if r]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(self.ledger.summary(0.001)['reserved'], 0.0006)
        self.ledger.settle(accepted[0], {'input_tokens': 50, 'output_tokens': 10}, self.settings)
        self.assertEqual(self.ledger.summary(0.001)['spent'], 0.00007)
        reopened = UsageLedger(self.path, self.ledger.today)
        self.assertEqual(reopened.summary(0.001)['outstanding'], 0)
        self.assertEqual(reopened.summary(0.001)['inputs'], 50)
        reopened.today = lambda: dt.date(2027, 1, 1)
        self.assertEqual(reopened.summary(0.001)['inputs'], 0)

    def test_cap_rejects_before_network_and_usage_counts_even_incomplete(self):
        with patch.object(ai_review.urllib.request, 'build_opener') as builder:
            client = builder.return_value
            with self.assertRaises(BudgetExceeded):
                ai_review.approves([], self.settings, 'synthetic', ledger=self.ledger)
            client.open.assert_not_called()
            self.assertEqual(self.ledger.summary(1)['reserved'], 0)
            self.settings['monthly_budget'] = 1
            response = {'status': 'incomplete', 'usage': {'input_tokens': 123, 'output_tokens': 35}}
            client.open.return_value = io.BytesIO(json.dumps(response).encode())
            with self.assertRaisesRegex(ValueError, '未完成'):
                ai_review.approves([], self.settings, 'synthetic', ledger=self.ledger)
            self.assertEqual(self.ledger.summary(1)['spent'], 0.000193)
            client.open.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                ai_review.approves([], self.settings, 'synthetic', ledger=self.ledger)
            before = self.ledger.summary(1)
            self.assertGreater(before['reserved'], 0)
            client.open.side_effect = urllib.error.HTTPError('https://example.org', 401, 'denied', {}, io.BytesIO())
            with self.assertRaises(urllib.error.HTTPError):
                ai_review.approves([], self.settings, 'synthetic', ledger=self.ledger)
            self.assertEqual(self.ledger.summary(1), before)

    def test_machine_profile_only_accepts_read_paths(self):
        profile = self.root / 'machine.local.json'
        self.assertEqual(machine.read_sources(profile), {})
        profile.write_text(json.dumps({'notification_feed': 'inbox/feed.json', 'db': ''}))
        self.assertEqual(machine.read_sources(profile), {'notification_feed': self.root / 'inbox/feed.json'})
        for invalid in ({'output': 'private.db'}, {'db': 42}, {'db': str(self.root / 'feed.db')},
                        {'db': '~/feed.db'}, {'db': r'C:\feeds\feed.db'}):
            profile.write_text(json.dumps(invalid))
            with self.assertRaises(ValueError):
                machine.read_sources(profile)
        with self.assertRaises(ValueError):
            protect_inputs([], [DEFAULT_MIRROR / 'accidental-output'])

    def test_validate_settings_and_example(self):
        example = Path(__file__).resolve().parents[1] / '設定/reminder_settings.example.json'
        self.assertEqual(json.loads(example.read_text(encoding='utf-8')), reminder_config.DEFAULTS)
        self.assertEqual(reminder_config.validate({})['poll_seconds'], 5)
        self.assertEqual(reminder_config.validate({})['lookback_minutes'], 20)
        for minutes in (1, 20, 60):
            self.assertEqual(reminder_config.validate({'lookback_minutes': minutes})['lookback_minutes'], minutes)
        for invalid in (0, 61, 0.5, True, None, '20'):
            with self.assertRaises(ValueError):
                reminder_config.validate({'lookback_minutes': invalid})
        for seconds in (1, 5, 6, 3600):
            self.assertEqual(reminder_config.validate({'poll_seconds': seconds})['poll_seconds'], seconds)
        for bad in ({'input_price': True}, {'output_price': -1}, {'input_price': float('nan')},
                    {'monthly_budget': 1, 'ai_model': 'custom-model'}, {'poll_seconds': 0}, {'poll_seconds': 3601},
                    {'poll_seconds': 1.5}, {'poll_seconds': False},
                    {'notification_proxy': True}):
            with self.assertRaises(ValueError):
                reminder_config.validate(bad)

    def test_default_rates_replace_unset_prices_without_overwriting_custom_rates(self):
        path = self.root / 'settings.json'
        for saved, expected, migrate in (
            ({'format_version': 2, 'input_price': 0, 'output_price': 0}, (0.10, 0.50), True),
            ({'format_version': 2, 'input_price': 0.30, 'output_price': 1.25}, (0.30, 1.25), False),
            ({'format_version': 2, 'ai_model': 'custom-model', 'input_price': 0, 'output_price': 0}, (0, 0), False),
            ({'format_version': 2, 'ai_model': 'custom-model'}, (0, 0), False),
        ):
            with self.subTest(saved=saved):
                path.write_text(json.dumps(saved))
                settings, _, needs_save, incompatible = reminder_config.load_for_startup(path)
                self.assertIsNone(incompatible)
                self.assertEqual((settings['input_price'], settings['output_price']), expected)
                self.assertEqual(needs_save, migrate)
        settings = reminder_config.validate({'monthly_budget': 1})
        self.assertEqual((settings['input_price'], settings['output_price']), (0.10, 0.50))

    def test_retired_models_and_unversioned_files_are_flagged_as_incompatible(self):
        path = self.root / 'settings.json'
        for bad in (
            {'format_version': 2, 'ai_enabled': True, 'ai_model': 'gpt-5-mini'},
            {'format_version': 2, 'ai_enabled': True, 'ai_model': 'gpt-5-mini-2025-08-07'},
            {'ai_enabled': True, 'ai_model': 'gpt-6-luna'},
        ):
            with self.subTest(bad=bad):
                path.write_text(json.dumps(bad))
                settings, _, needs_save, incompatible = reminder_config.load_for_startup(path)
                self.assertIsNotNone(incompatible)
                self.assertTrue(needs_save)
                self.assertFalse(settings['enabled'])
        path.write_text(json.dumps({'format_version': 2, 'ai_enabled': True, 'ai_model': 'gpt-6.1-terra'}))
        settings, _, needs_save, incompatible = reminder_config.load_for_startup(path)
        self.assertIsNone(incompatible)
        self.assertFalse(needs_save)
        self.assertEqual(settings['ai_model'], 'gpt-6.1-terra')

    def test_keychain_service_and_account_are_single_named_constants(self):
        from unittest.mock import Mock
        from line_unreadcall.alerts import keychain

        self.assertEqual(keychain.SERVICE, b'line_unreadcall - OpenAI API key')
        self.assertEqual(keychain.ACCOUNT, b'openai')
        vault = keychain.Keychain.__new__(keychain.Keychain)
        vault.available = True
        vault.cf = Mock(CFStringCreateWithCString=Mock(return_value=1), CFArrayCreate=Mock(return_value=2))
        vault.security = Mock(
            SecKeychainCopyDefault=Mock(return_value=0),
            SecKeychainFindGenericPassword=Mock(return_value=keychain.NOT_FOUND),
            SecAccessCreate=Mock(return_value=0),
            SecKeychainItemCreateFromContent=Mock(return_value=0),
        )
        self.assertFalse(vault.has_key())
        vault.store('sk-testKey1234567890')
        find_args = vault.security.SecKeychainFindGenericPassword.call_args.args
        self.assertEqual(find_args[1:5], (len(keychain.SERVICE), keychain.SERVICE, len(keychain.ACCOUNT), keychain.ACCOUNT))
        create_args = vault.security.SecKeychainItemCreateFromContent.call_args.args
        attrs = create_args[1]._obj.attr
        self.assertEqual((attrs[0].data, attrs[1].data), (keychain.SERVICE, keychain.ACCOUNT))
