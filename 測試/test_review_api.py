# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from line_unreadcall import __version__, review_api as review
from line_unreadcall.alerts import ai_review, reminder_config
from line_unreadcall.alerts.reminders import Reminders
from line_unreadcall.dashboard import Handler, local_key


class TestReview(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / 'events.sqlite3'
        review.initialize(self.db)
        with review.connect(self.db) as db:
            db.execute("""INSERT INTO notifications(event_key,app,app_name,title,body)
                          VALUES ('one','jp.naver.line.mac','LINE','測試者','測試預覽')""")

    def job(self):
        with review.connect(self.db) as db:
            return review.claim(db, {'app': 'LINE', 'lease_seconds': 15})

    def submission(self, job):
        return {'claim_token': job['claim_token'], 'notification_id': job['notification']['notification_id'],
                'revision': job['notification']['revision'], 'decision': 'manual', 'reason': '需人工確認'}

    def test_one_worker_and_idempotent_completion(self):
        with concurrent.futures.ThreadPoolExecutor(2) as workers:
            jobs = list(workers.map(lambda _: self.job(), range(2)))
        self.assertEqual(sum(j is not None for j in jobs), 1)
        data = self.submission(next(j for j in jobs if j))
        for _ in range(2):
            with review.connect(self.db) as db:
                self.assertEqual(review.finish(db, data)['state'], 'reviewed')
        self.assertIsNone(self.job())
        with review.connect(self.db) as db:
            self.assertEqual(review.inbox(db, {'search': '預覽'})['notifications'][0]['reason'], '需人工確認')

    def test_edit_and_expired_lease(self):
        with patch('line_unreadcall.review_api.time.time', return_value=100):
            old = self.submission(self.job())
        with patch('line_unreadcall.review_api.time.time', return_value=200):
            new = self.submission(self.job())
            self.assertNotEqual(new['claim_token'], old['claim_token'])
            with review.connect(self.db) as db, self.assertRaises(review.APIError):
                review.finish(db, old)
        with review.connect(self.db) as db:
            db.execute("UPDATE notifications SET body='已改' WHERE event_key='one'")
        fresh = self.job()
        self.assertEqual(fresh['notification']['revision'], 2)
        with review.connect(self.db) as db, self.assertRaises(review.APIError):
            review.finish(db, new)

    def test_old_mac_title_is_parsed_for_display_without_changing_saved_review(self):
        with review.connect(self.db) as db:
            db.execute("UPDATE notifications SET title='甲 [測試組]' WHERE event_key='one'")
        job = self.job()
        with review.connect(self.db) as db:
            review.finish(db, self.submission(job))
        with review.connect(self.db, readonly=True) as db:
            event, = review.inbox(db, {'search': '測試組'})['notifications']
            self.assertEqual((event['sender'], event['conversation'], event['title']), ('甲', '測試組', '甲 [測試組]'))
            self.assertEqual(event['state'], 'reviewed')
            self.assertEqual(event['revision'], job['notification']['revision'])
            row = db.execute("SELECT sender, conversation FROM notifications WHERE event_key='one'").fetchone()
            self.assertEqual(tuple(row), (None, None))

    def request(self, path, method='GET', token='test-external', data=None, host='127.0.0.1:8765',
                origin=None, reminders=None):
        left, right = socket.socketpair()
        server = SimpleNamespace(server_address=('127.0.0.1', 8765), api_key='test-external',
                                 ui_key='gui-test', store=self.db, reminders=reminders,
                                 monitor={'status': 'external', 'checked_at':None, 'detail':''})
        def serve():
            with right:
                Handler(right, ('127.0.0.1', 0), server)
        thread = threading.Thread(target=serve)
        thread.start()
        with left:
            body = b'' if data is None else json.dumps(data, ensure_ascii=False).encode()
            headers = [f'{method} {path} HTTP/1.0', 'Host: '+host, 'Authorization: Bearer '+token,
                       'Content-Type: application/json', f'Content-Length: {len(body)}']
            if origin:
                headers.append('Origin: '+origin)
            left.sendall(('\r\n'.join(headers)+'\r\n\r\n').encode()+body)
            res = http.client.HTTPResponse(left)
            res.begin()
            status, payload = res.status, res.read()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        return status, payload

    def test_http_session_routes_and_auth(self):
        self.assertEqual(self.request('/api/v1/notifications', token='')[0], 401)
        self.assertEqual(self.request('/api/v1/notifications', host='external.test')[0], 403)
        self.assertEqual(self.request('/api/v1/notifications', origin='https://external.test')[0], 403)
        for path in ('/', '/openapi.json', '/app.js', '/style.css', '/LICENSE'):
            self.assertEqual(self.request(path)[0], 200)
        status, body = self.request('/api/v1/notifications?app=LINE')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['notifications'][0]['body'], '測試預覽')
        for token in ('test-external', 'gui-test'):
            self.assertEqual(self.request('/api/v1/reviews/claim','POST',token=token,data={})[0], 405)
            self.assertEqual(self.request('/api/v1/reviews/complete','POST',token=token,data={})[0], 405)
            for method in ('POST', 'PUT', 'PATCH', 'DELETE'):
                self.assertEqual(self.request('/api/v1/notifications',method,token=token,data={})[0], 405)
        self.assertEqual(self.request('/api/v1/reminders/settings','POST',data={})[0], 403)
        self.assertEqual(self.request('/api/v1/reminders/key','POST',data={})[0], 403)
        self.assertEqual(self.request('/api/v1/local-key','POST',data={})[0], 403)
        self.assertEqual(self.request('/api/v1/local-key','POST',token='gui-test',data={})[0], 200)
        self.assertEqual(self.request('/api/v1/status')[0], 200)

    def test_release_and_notification_layout_are_documented(self):
        self.assertEqual(Handler.server_version, 'line_unreadcall/' + __version__)
        self.assertEqual(json.loads(self.request('/openapi.json')[1])['info']['version'], __version__)
        html = self.request('/')[1].decode()
        self.assertIn('v' + __version__, html)
        self.assertIn('macOS 26.5.2（25F84）', html)

    def test_windows_notification_help_uses_a_collapsed_local_guide(self):
        html = self.request('/')[1].decode()
        self.assertIn('href="#windowsLineHelp">解決方式</a>', html)
        self.assertIn('<details id="windowsLineHelp">', html)
        guide = html.split('<details id="windowsLineHelp">', 1)[1].split('</details>', 1)[0]
        self.assertIn('設定 → 提醒 → 提醒樣式', guide)
        self.assertIn('Win + N', guide)
        self.assertIn('src="line-windows-notifications.png"', guide)
        status, image = self.request('/line-windows-notifications.png', token='')
        self.assertEqual(status, 200)
        self.assertTrue(image.startswith(b'\x89PNG\r\n\x1a\n'))

    def test_status_shows_key_state_only_to_owner(self):
        phone = SimpleNamespace(status='ready', reply_status='waiting', close=lambda: None)
        vault = SimpleNamespace(available=True, has_key=lambda: True, read=lambda: 'synthetic-key')
        reminders = Reminders(self.db.parent / 'settings.json', phone, vault)
        self.addCleanup(reminders.close)
        reminders.change(reminders.settings | {'ai_enabled': True})
        route = '/api/v1/status'
        status, payload = self.request(route, reminders=reminders)
        self.assertEqual(status, 200)
        self.assertNotIn('reminders', json.loads(payload))
        for unlocked in (False, True):
            with self.subTest(unlocked=unlocked):
                if unlocked:
                    reminders.keys('unlock')
                status, payload = self.request(route, token='gui-test', reminders=reminders)
                self.assertEqual(status, 200)
                state = json.loads(payload)['reminders']
                self.assertTrue(state['ai_enabled'])
                self.assertIs(state['key_unlocked'], unlocked)
                self.assertNotIn(b'synthetic-key', payload)

    def test_owner_saves_person_group_and_member_rules_via_http(self):
        path = self.db.parent / 'settings.json'
        default = self.db.parent / 'default.txt'
        default.write_text('本機共用提示詞', encoding='utf-8')
        vault = SimpleNamespace(available=True, has_key=lambda: False)
        reminders = Reminders(path, SimpleNamespace(status='ready', reply_status='waiting', close=lambda: None),
                              vault, default_prompt_file=default)
        self.addCleanup(reminders.close)
        route = '/api/v1/reminders/settings'
        data = {'format_version': 2, 'ai_enabled': False, 'delay_seconds': 45, 'cooldown_seconds': 90, 'poll_seconds': 3600,
                'senders': ['假設個人'], 'groups': ['假設群組'],
                'sender_prompts': {'假設個人': '個' * 3000}, 'group_prompts': {'假設群組': '群' * 3000},
                'sender_policies': {'假設個人': {'call_mode': 'immediate',
                                           'keywords_enabled': False, 'keywords': ['保留關鍵字'],
                                           'delay_seconds': 15, 'poll_seconds': 1}},
                'group_policies': {'假設群組': {
                    'group_enabled': False, 'members_enabled': True,
                    'call_mode': 'immediate',
                    'keywords_enabled': True, 'keywords': ['(全組 OR 緊急) AND 請回電', '請支援'],
                    'delay_seconds': 20, 'poll_seconds': 60,
                    'members': {'假設個人': {'call_mode': 'ai', 'prompt': '個別群內提示詞', 'poll_seconds': 3600,
                                         'keywords_enabled': True, 'keywords': ['個別 AND NOT 測試']}},
                    'schedule': {'group_enabled': True, 'members_enabled': False, 'call_mode': 'off',
                                 'keywords_enabled': True, 'keywords': ['夜間'],
                                 'start': '23:00', 'end': '07:00', 'members': {}},
                }}}
        self.assertEqual(self.request(route, reminders=reminders)[0], 403)
        self.assertEqual(self.request(route + '/preview', 'POST', data={}, reminders=reminders)[0], 403)
        self.assertEqual(self.request(route + '/reset', 'POST', data={}, reminders=reminders)[0], 403)
        self.assertEqual(self.request('/api/v1/reminders/profiles', 'POST', data={}, reminders=reminders)[0], 403)
        unversioned = {k: v for k, v in data.items() if k != 'format_version'}
        bad_status, bad_preview = self.request(route + '/preview', 'POST', token='gui-test', data=unversioned,
                                               reminders=reminders)
        self.assertEqual(bad_status, 400)
        self.assertIn('舊版設定檔', json.loads(bad_preview)['error'])
        status, preview = self.request(route + '/preview', 'POST', token='gui-test', data=data, reminders=reminders)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(preview)['groups'], data['groups'])
        self.assertFalse(path.exists())
        status, body = self.request(route, 'POST', token='gui-test', data=data, reminders=reminders)
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertTrue(all(result['settings'][field] == value for field, value in data.items()))
        self.assertEqual(result['default_rule'], '本機共用提示詞')
        self.assertEqual(result['default_system_prompt'], ai_review.SYSTEM_INSTRUCTIONS)
        self.assertEqual(result['settings']['ai_system_prompt'], '')
        self.assertEqual(result['settings'], reminder_config.load(path))
        self.assertEqual(json.loads(preview), result['settings'])
        for invalid_words in ([], ['  '], [False], ['a\nb'], '緊急', ['x' * 101], ['x'] * 101,
                              ['(緊急 OR 急件'], ['緊急 AND'], ['緊急 NOT 測試'], ['（緊急 OR 急件） AND 回電']):
            rule = {'call_mode': 'ai', 'keywords_enabled': True, 'keywords': invalid_words}
            invalid = data | {'sender_policies': {'假設個人': rule}}
            self.assertEqual(self.request(route, 'POST', token='gui-test', data=invalid, reminders=reminders)[0], 400)
        for conflict in ({'call_mode': ['immediate', 'ai']}, {'call_mode': 'immediate', 'ai': True}):
            invalid = data | {'sender_policies': {'假設個人': conflict}}
            self.assertEqual(self.request(route, 'POST', token='gui-test', data=invalid, reminders=reminders)[0], 400)
        self.assertEqual(self.request(route, 'POST', token='gui-test', data=data | {'cooldown_seconds': 0},
                                      reminders=reminders)[0], 400)
        self.assertEqual(reminder_config.validate({})['cooldown_seconds'], 120)
        member = data['group_policies']['假設群組']['members']['假設個人']
        member['poll_seconds'] = 3601
        self.assertEqual(self.request(route, 'POST', token='gui-test', data=data, reminders=reminders)[0], 400)
        member['poll_seconds'] = 3600
        data['group_policies']['假設群組']['schedule']['start'] = '24:00'
        self.assertEqual(self.request(route, 'POST', token='gui-test', data=data, reminders=reminders)[0], 400)
        self.assertEqual(reminder_config.load(path), result['settings'])

        profiles_route = '/api/v1/reminders/profiles'
        save_status, save_body = self.request(
            profiles_route, 'POST', token='gui-test',
            data={'action': 'save', 'name': '平日方案', 'settings': result['settings']}, reminders=reminders)
        self.assertEqual(save_status, 200)
        saved_payload = json.loads(save_body)
        self.assertEqual(saved_payload['saved_profile'], '平日方案')
        self.assertEqual(saved_payload['profiles'], [{'name': '平日方案', 'compatible': True, 'reason': ''}])

        reset_status, reset_body = self.request(route + '/reset', 'POST', token='gui-test', data={}, reminders=reminders)
        self.assertEqual(reset_status, 200)
        self.assertEqual(json.loads(reset_body)['settings'], reminder_config.DEFAULTS)
        self.assertEqual(reminder_config.load(path), reminder_config.DEFAULTS)

        load_status, load_body = self.request(
            profiles_route, 'POST', token='gui-test', data={'action': 'load', 'name': '平日方案'}, reminders=reminders)
        self.assertEqual(load_status, 200)
        self.assertEqual(json.loads(load_body)['settings'], result['settings'])

        del_status, del_body = self.request(
            profiles_route, 'POST', token='gui-test', data={'action': 'delete', 'name': '平日方案'}, reminders=reminders)
        self.assertEqual(del_status, 200)
        self.assertEqual(json.loads(del_body)['profiles'], [])

    def test_dial_diagnostics_requires_owner_token(self):
        phone = SimpleNamespace(status='starting', db=self.db.parent / 'missing.db', close=lambda: None)
        reminders = Reminders(self.db.parent / 'settings.json', phone, SimpleNamespace())
        self.addCleanup(reminders.close)
        route = '/api/v1/reminders/diagnostics'
        self.assertEqual(self.request(route, reminders=reminders)[0], 403)
        status, payload = self.request(route, token='gui-test', reminders=reminders)
        self.assertEqual(status, 200)
        result = json.loads(payload)
        self.assertEqual(result['destination'], 'missing')
        self.assertEqual(result['database'], 'unavailable')
        self.assertIsNone(result['last_dial'])

    def test_partial_setup_saves_sip_before_diagnostics_and_keeps_it_on_validation_error(self):
        path = self.db.parent / 'settings.json'
        phone = SimpleNamespace(status='starting', reply_status=None, db=self.db.parent / 'missing.db', close=lambda: None)
        vault = SimpleNamespace(available=False, has_key=lambda: False)
        reminders = Reminders(path, phone, vault)
        self.addCleanup(reminders.close)
        route = '/api/v1/reminders/settings'
        data = {'format_version': 2, 'phone_sip': 'sip:mobile@example.org', 'ai_system_prompt': '測試系統提示詞'}
        status, payload = self.request(route, 'POST', token='gui-test', data=data, reminders=reminders)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)['settings']['ai_system_prompt'], data['ai_system_prompt'])
        status, payload = self.request('/api/v1/reminders/diagnostics', token='gui-test', reminders=reminders)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)['destination'], 'configured')
        self.assertFalse(json.loads(payload)['has_rules'])
        invalid = data | {'phone_sip': 'not-an-address'}
        self.assertEqual(self.request(route, 'POST', token='gui-test', data=invalid, reminders=reminders)[0], 400)
        self.assertEqual(reminder_config.load(path)['phone_sip'], data['phone_sip'])
        self.assertFalse(reminders.settings['enabled'])

    def test_expired_leases_are_displayed_without_writes(self):
        with patch('line_unreadcall.review_api.time.time', return_value=100):
            job = self.job()
        with patch('line_unreadcall.review_api.time.time', return_value=200), review.connect(self.db, readonly=True) as db:
            self.assertEqual(review.summary(db)['pending'], 1)
            self.assertEqual(review.inbox(db, {'state':'pending'})['notifications'][0]['state'], 'pending')
            stored = db.execute('SELECT state, claim_token FROM review_queue').fetchone()
            self.assertEqual(tuple(stored), ('claimed', job['claim_token']))

    def test_private_stable_key(self):
        path = self.db.parent / 'token'
        self.assertEqual(local_key(path), local_key(path))
        if os.name == 'posix':
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_review_filters_exclude_old_and_unrelated_messages(self):
        with review.connect(self.db) as db:
            db.execute("UPDATE notifications SET sender='測試者',conversation='測試組',time='2001-01-01T00:00:00Z'")
        with review.connect(self.db) as db:
            self.assertIsNone(review.claim(db, {'app':'LINE','max_age_seconds':900}))
        with review.connect(self.db) as db:
            self.assertIsNone(review.claim(db, {'app':'LINE','conversation':'其他組'}))
        with review.connect(self.db) as db:
            self.assertIsNotNone(review.claim(db, {'app':'LINE','sender':'測試者','conversation':'測試組'}))
