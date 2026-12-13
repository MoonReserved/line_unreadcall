# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import concurrent.futures
import http.client
import json
import os
import plistlib
from pathlib import Path
import socket
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from line_unreadcall import __version__, review_api as review
from line_unreadcall.alerts import ai_review, reminder_config
from line_unreadcall.alerts.reminders import Reminders
from line_unreadcall.dashboard import Handler, local_key
from line_unreadcall.notifications.capture_notifications import prepare_archive, store_event
from line_unreadcall.notifications.line_watch import APPLE_EPOCH, DEFAULT_IDS, decode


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

    def test_reminder_results_are_scoped_to_the_dashboard(self):
        with review.connect(self.db) as db:
            db.execute("UPDATE review_queue SET reminder_state='answered', reminder_trigger='keyword', reminder_id='abc'")
        route = '/api/v1/notifications'
        public, = json.loads(self.request(route)[1])['notifications']
        self.assertNotIn('reminder_state', public)
        self.assertNotIn('reminder_trigger', public)
        self.assertNotIn('dialed', json.loads(self.request('/api/v1/status')[1]))
        self.assertEqual(self.request(route + '?reminder=keyword')[0], 403)
        self.assertEqual(self.request(route + '?reminder=invalid', token='gui-test')[0], 400)
        query = urlencode({'reminder':'keyword', 'search':'測試'})
        status, data = self.request(route + '?' + query, token='gui-test')
        self.assertEqual(status, 200)
        item, = json.loads(data)['notifications']
        self.assertEqual((item['reminder_trigger'], item['reminder_state']), ('keyword', 'answered'))
        self.assertNotIn('reminder_id', item)
        self.assertEqual(json.loads(self.request('/api/v1/status', token='gui-test')[1])['dialed'], 1)
        html = self.request('/')[1].decode()
        self.assertNotIn('待審核', html)
        self.assertIn('<select id="state" aria-label="命中原因或提醒結果" hidden>', html)
        spec = json.loads(self.request('/openapi.json')[1])
        filters = next(p for p in spec['paths']['/notifications']['get']['parameters'] if p['name'] == 'reminder')
        self.assertEqual(set(filters['schema']['enum']), set(review.TRIGGER_FILTERS) | set(review.OUTCOME_FILTERS))
        for name in filters['schema']['enum']:
            self.assertIn(f'value="{name}"', html)

    def test_previous_archive_before_and_after_upgrade(self):
        path = self.db.with_name('old.sqlite3')
        db = prepare_archive(path)
        try:
            db.executescript("""
                CREATE TABLE review_queue(event_key TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 1,
                  state TEXT NOT NULL DEFAULT 'pending', claim_token TEXT, lease_until REAL, decision TEXT,
                  reason TEXT, reviewed_at TEXT);
                INSERT INTO notifications(event_key,app_name) VALUES ('old','LINE');
                INSERT INTO review_queue(event_key,state,decision) VALUES ('old','reviewed','skip');
            """)
        finally:
            db.close()
        for migrate in (False, True, True):
            if migrate:
                review.initialize(path)
            with review.connect(path, readonly=True) as db:
                old, = review.inbox(db, {})['notifications']
                self.assertEqual((old['decision'], old['reminder_state']), ('skip', None))
                self.assertFalse(review.inbox(db, {'reminder':'dialed'})['notifications'])
                self.assertEqual(review.summary(db)['ai_active'], 0)
                self.assertEqual(review.reminder_history.available(db), migrate)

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
                'lookback_minutes': 15, 'senders': ['假設個人'], 'groups': ['假設群組'],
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
        older = {k: v for k, v in data.items() if k != 'lookback_minutes'}
        status, older_preview = self.request(route + '/preview', 'POST', token='gui-test', data=older, reminders=reminders)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(older_preview)['lookback_minutes'], 20)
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


class TestReminderHistory(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / 'inbox.sqlite3'
        review.initialize(self.db)
        self.now = 1800000000
        self.phone = Mock(status='ready', reply_status='waiting')
        self.phone.controls.return_value = []
        self.phone.call.return_value = 'dialing'
        self.phone.call_result.return_value = None
        self.judge = Mock(return_value=True)
        self.worker = Reminders(self.db.with_name('settings.json'), self.phone, Mock(), archive=self.db,
                                judge=self.judge, wall=lambda: self.now, clock=lambda: self.now)
        self.addCleanup(self.worker.close)
        self.worker.change({
            'enabled': True, 'phone_sip': 'sip:mobile@example.org', 'cooldown_seconds': 10,
            'ai_enabled': True, 'delay_seconds': 5, 'senders': ['甲', '乙', '丙'],
            'sender_policies': {'甲': {'call_mode':'immediate', 'keywords_enabled':True, 'keywords':['回電']},
                                '乙': {'call_mode':'ai'}, '丙': {'call_mode':'ai'}},
            'groups': ['甲組'], 'group_policies': {'甲組': {'call_mode':'immediate',
                'members': {'指定': {'call_mode':'immediate'}}}},
        })
        self.worker.keys('unlock')

    def capture(self, key, title, body='測試'):
        stamp = self.now - APPLE_EPOCH.timestamp()
        payload = plistlib.dumps({'app':'jp.naver.line.mac', 'req':{'titl':title, 'body':body}})
        event = decode((1, payload, stamp, stamp), DEFAULT_IDS)
        with review.connect(self.db) as db:
            store_event(db, key, event)
        return {key:event}

    def results(self, **filters):
        with review.connect(self.db, readonly=True) as db:
            return {n['notification_id']:(n['reminder_trigger'], n['reminder_state'])
                    for n in review.inbox(db, filters)['notifications']}

    def count(self, name):
        with review.connect(self.db, readonly=True) as db:
            return review.summary(db)[name]

    def submit(self):
        self.now += 5
        self.worker.tick({})
        for job in self.worker.reviews:
            job.future.result(timeout=2)

    def test_direct_hits_share_one_call_and_later_notifications_never_inherit_it(self):
        events = (self.capture('word','甲','請回電') | self.capture('person','甲')
                  | self.capture('group','一般 [甲組]') | self.capture('member','指定 [甲組]')
                  | self.capture('other','陌生人'))
        self.worker.tick(events)
        self.assertEqual(self.results(), {'word':('keyword','dialing'), 'person':('sender','dialing'),
                         'group':('group','dialing'), 'member':('member','dialing'), 'other':(None,'no_match')})
        self.now += 2
        self.worker.tick(self.capture('during','乙') | self.capture('cool','甲','回電'))
        self.assertEqual(set(self.results(reminder='cooldown')), {'during','cool'})
        self.assertFalse(self.worker.pending)
        self.now += 11
        self.worker.tick(self.capture('busy','甲'))
        self.assertEqual(self.results()['busy'], ('sender','call_busy'))
        self.phone.call_result.return_value = 'no_answer'
        self.worker.snapshot()
        self.assertEqual(self.count('dialed'), 1)
        self.assertEqual(set(self.results(reminder='dialed')), {'word','person','group','member'})
        self.assertEqual(self.results(reminder='keyword'), {'word':('keyword','no_answer')})
        self.assertEqual(set(self.results(reminder='sender')), {'member','person','busy'})
        self.worker.tick(events)
        self.phone.call.assert_called_once()
        self.judge.assert_not_called()
        review.initialize(self.db)
        self.assertEqual(self.results()['member'], ('member','no_answer'))
        self.assertEqual(self.results()['during'], (None,'cooldown'))

    def test_parallel_ai_batches_and_direct_hit_have_independent_outcomes(self):
        self.judge.side_effect = lambda messages, *_: messages[0]['title'] == '乙'
        self.worker.tick(self.capture('a','乙') | self.capture('b','乙') | self.capture('c','丙'))
        self.assertEqual(self.count('ai_active'), 3)
        self.assertEqual(len(self.results(reminder='ai_collecting')), 3)
        self.submit()
        self.assertEqual(len(self.results(reminder='ai_reviewing')), 3)
        self.worker.tick(self.capture('d','甲'))
        self.assertEqual(self.count('ai_active'), 0)
        self.assertEqual(self.results()['c'], (None,'ai_declined'))
        self.assertEqual(set(self.results(reminder='ai_approved')), {'a','b'})
        self.phone.call_result.return_value = 'answered'
        self.worker.tick(None, set())
        self.assertEqual(self.results(), {'a':('ai_approved','answered'), 'b':('ai_approved','answered'),
                                         'c':(None,'ai_declined'), 'd':('sender','answered')})
        self.assertEqual(self.count('dialed'), 1)
        self.phone.call.assert_called_once()

    def test_approved_batch_blocked_by_another_call_retains_verdict(self):
        self.worker.tick(self.capture('ai','乙'))
        self.now += 1
        self.worker.tick(self.capture('word','甲','回電'))
        self.submit()
        self.worker.tick(None)
        self.assertEqual(self.results()['ai'], ('ai_approved','cooldown'))
        self.assertEqual(self.results()['word'], ('keyword','dialing'))
        self.phone.call.assert_called_once()

    def test_failed_or_cancelled_reviews_are_not_negative_verdicts(self):
        self.worker.keys('lock')
        self.worker.tick(self.capture('locked','乙'))
        self.submit()
        self.worker.keys('unlock')
        self.judge.return_value = 'invalid'
        self.worker.tick(self.capture('error','乙'))
        self.submit()
        self.worker.tick(None)
        self.worker.tick(self.capture('pending','乙'))
        self.worker.change(self.worker.settings | {'enabled':False})
        self.now += 1
        self.worker.tick(self.capture('disabled','甲'))
        self.assertEqual(self.results(), {'locked':(None,'key_locked'), 'error':(None,'ai_error'),
                         'pending':(None,'ai_cancelled'), 'disabled':(None,'off')})
        self.assertEqual(self.count('ai_active'), 0)
        self.phone.call.assert_not_called()

    def test_late_completion_cannot_label_edited_content(self):
        self.worker.tick(self.capture('edited','甲') | self.capture('original','甲'))
        self.capture('edited','甲','通知內容已更新')
        self.phone.call_result.return_value = 'answered'
        self.worker.snapshot()
        self.assertEqual(self.results(), {'edited':(None,None), 'original':('sender','answered')})

    def test_fast_group_scan_does_not_mark_slow_member_as_missed(self):
        self.worker.change(self.worker.settings | {'group_policies': {'甲組': {
            'call_mode':'off', 'keywords_enabled':True, 'keywords':['緊急'], 'poll_seconds':5,
            'members':{'指定':{'call_mode':'immediate', 'poll_seconds':60}}}}})
        event = self.capture('slow','指定 [甲組]')
        self.worker.tick(event, {5})
        self.assertEqual(self.results()['slow'], (None,None))
        self.now += 55
        self.worker.tick(event, {60})
        self.assertEqual(self.results()['slow'], ('member','dialing'))
        self.phone.call.assert_called_once()

    def test_backfill_inbox_records_expiry_keyword_revision_and_original_cooldown(self):
        self.worker.change(self.worker.settings | {'sender_policies': {
            '甲': {'call_mode': 'off', 'keywords_enabled': True, 'keywords': ['回電']},
            '乙': {'call_mode': 'immediate'}}})
        expired = self.capture('old', '甲', '回電')
        self.now += 5
        partial = self.capture('updated', '甲', '')
        self.worker.tick(partial)
        self.assertEqual(self.results()['updated'], (None, 'no_match'))
        self.now += 100
        self.worker.tick(self.capture('call', '乙'))
        self.now += 1
        cooldown = self.capture('during', '甲', '回電')
        self.phone.call_result.return_value = 'answered'
        self.worker.tick(None)
        self.phone.call_result.return_value = None
        event = partial['updated'] | {'body': '請回電'}
        with review.connect(self.db) as db:
            store_event(db, 'updated', event)
        self.now += 1095
        restored = expired | cooldown | {'updated': event}
        self.worker.tick(restored, {5})
        self.worker.tick(restored, {5})
        self.assertEqual(self.results(), {'old': (None, 'expired'), 'updated': ('keyword', 'dialing'),
                                         'during': (None, 'cooldown'), 'call': ('sender', 'answered')})
        self.assertEqual(self.phone.call.call_count, 2)
        self.judge.assert_not_called()

    def test_temporary_database_lock_retries_status_only(self):
        event = self.capture('one','甲')
        with review.connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            self.worker.tick(event)
            self.assertTrue(self.worker.snapshot()['history_error'])
        self.phone.call_result.return_value = 'answered'
        self.worker.tick(event)
        self.assertFalse(self.worker.snapshot()['history_error'])
        self.assertEqual(self.results()['one'], ('sender','answered'))
        self.phone.call.assert_called_once()

    def test_locked_first_write_does_not_attach_a_call_to_an_edited_notification(self):
        events = self.capture('unchanged','甲') | self.capture('edited','甲','請回電')
        with review.connect(self.db) as db:
            db.execute('BEGIN IMMEDIATE')
            self.worker.tick(events)
            self.assertTrue(self.worker.snapshot()['history_error'])
        events.update(self.capture('edited','陌生人','其他內容'))
        self.phone.call_result.return_value = 'answered'
        self.worker.tick(events)
        self.assertEqual(self.results(), {'unchanged':('sender','answered'), 'edited':(None,None)})
        self.assertFalse(self.worker.snapshot()['history_error'])
        self.phone.call.assert_called_once()

    def test_failed_dial_and_interrupted_work_never_count_as_answered(self):
        self.phone.call.side_effect = OSError
        self.worker.tick(self.capture('failed','甲'))
        self.now += 12
        self.phone.call.side_effect = None
        self.worker.tick(self.capture('ongoing','甲') | self.capture('collecting','乙'))
        review.initialize(self.db)
        self.assertEqual(self.results(), {'failed':('sender','failed'), 'ongoing':('sender','interrupted'),
                                         'collecting':(None,'interrupted')})
        self.assertEqual(self.count('dialed'), 0)
        self.assertEqual(self.count('ai_active'), 0)
