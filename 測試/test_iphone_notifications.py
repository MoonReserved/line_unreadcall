# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import plistlib
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from line_unreadcall.notifications.capture_notifications import capture_mirror, prepare_archive
from line_unreadcall.notifications.iphone_notifications import Mirror, line_directories, make_event

GUID = '91DE0541-0F08-433E-A3FD-1C13C2DD1A12'
OTHER = '6F1FF86D-8CD7-4D6D-A8DE-B59EF7432934'


def archived(root):
    objects = ['$null']
    def add(value):
        index = len(objects)
        objects.append(None)
        if isinstance(value, dict):
            stored = {'NS.keys': [add(k) for k in value], 'NS.objects': [add(v) for v in value.values()]}
        elif isinstance(value, list):
            stored = {'NS.objects': [add(v) for v in value]}
        else:
            stored = value
        objects[index] = stored
        return plistlib.UID(index)
    ref = add(root)
    return plistlib.dumps({'$archiver':'NSKeyedArchiver', '$top':{'root':ref}, '$objects':objects}, fmt=plistlib.FMT_BINARY)


class TestMirror(unittest.TestCase):
    def test_mirror_title_brackets_are_part_of_the_name(self):
        fields = {'AppNotificationTitle': '測試員 [甲]', 'AppNotificationSubTitle': '測試群組'}
        _, event = make_event(fields)
        self.assertEqual((event['sender'], event['conversation']), ('測試員 [甲]', '測試群組'))
        self.assertIn('iPhone', event['sender_source'])
        _, event = make_event({'AppNotificationTitle': '測試員 [甲]'})
        self.assertIsNone(event['sender'])
        self.assertIsNone(event['conversation'])
        _, event = make_event(fields | {'senderDisplayName': '乙', 'AppNotificationConversationName': '乙組'})
        self.assertEqual((event['sender'], event['conversation']), ('乙', '乙組'))

    def test_archived_mapping_records_and_live_updates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'Library.plist').write_bytes(archived({'jp.naver.line':GUID,'example.other':OTHER}))
            (root/GUID).mkdir()
            (root/OTHER).mkdir()
            file = root/GUID/'DeliveredNotifications.plist'
            other_file = root/OTHER/'DeliveredNotifications.plist'
            other_file.write_bytes(b'other app must not be parsed')
            notice = {'AppNotificationCreationDate':800000001,'AppNotificationIdentifier':'item-one',
                      'AppNotificationTitle':'測試同事','AppNotificationSubtitle':'測試群組','AppNotificationMessage':'請確認'}
            file.write_bytes(archived([notice]))
            mirror = Mirror(root)
            with closing(prepare_archive(root/'store')) as archive:
                self.assertEqual(capture_mirror(mirror, archive),'active')
                got = archive.execute('SELECT app,sender,conversation,body FROM notifications').fetchall()
                self.assertEqual(got,[('jp.naver.line','測試同事','測試群組','請確認')])
                self.assertEqual(mirror.read(), ([], 'active'))
                notice['AppNotificationMessage']='更新內容'
                file.write_bytes(archived([notice]))
                self.assertEqual(capture_mirror(mirror, archive),'active')
                self.assertEqual(capture_mirror(Mirror(root), archive),'active')
                self.assertEqual(archive.execute('SELECT body FROM notifications').fetchall(),[('更新內容',)])
                file.unlink()
                self.assertEqual(mirror.read(),([], 'no_deliveries'))

    def test_lost_index_releases_cache_and_restores_same_notification_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/GUID).mkdir()
            index = root / 'Library.plist'
            mapping = archived({'jp.naver.line': GUID})
            index.write_bytes(mapping)
            (root/GUID/'DeliveredNotifications.plist').write_bytes(archived([
                {'AppNotificationTitle': '測試', 'AppNotificationMessage': '測試通知'}]))
            mirror = Mirror(root)
            self.assertTrue(mirror.read()[0])
            index.unlink()
            self.assertEqual(mirror.read(), ([], 'missing'))
            self.assertFalse(mirror.active or mirror.files or mirror.counts)
            index.write_bytes(mapping)
            self.assertTrue(mirror.read()[0])

    def test_unambiguous_mapping_only(self):
        self.assertEqual(line_directories({GUID:'jp.naver.line', OTHER:'other'}),{GUID.lower()})
        self.assertFalse(line_directories({'other':'jp.naver.line','else':GUID}))

    def test_dashboard_can_collect_iphone_when_mac_db_is_unavailable(self):
        import threading
        import time
        from types import SimpleNamespace
        from line_unreadcall.notifications.notification_source import MacNotifications, supervise
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'Library.plist').write_bytes(archived({'jp.naver.line':GUID}))
            (root/GUID).mkdir()
            (root/GUID/'DeliveredNotifications.plist').write_bytes(archived([
                {'AppNotificationTitle':'單一標題', 'AppNotificationMessage':'無副標題'}]))
            state, stop = {}, threading.Event()
            path = root/'archive.sqlite3'
            source = MacNotifications(root/'missing-db', root, root/'sources.json')
            worker = SimpleNamespace(tick=lambda events, due: None, poll_intervals=lambda: {1},
                                     collection_wait=lambda: float('inf'))
            thread = threading.Thread(target=supervise, args=(path, source, stop, state, worker))
            thread.start()
            try:
                until = time.monotonic()+3
                while 'mirror' not in state and time.monotonic()<until:
                    time.sleep(.02)
                self.assertEqual(state['mirror'],'active')
                self.assertEqual(state['native'],'unavailable')
                with closing(prepare_archive(path)) as db:
                    self.assertEqual(db.execute('SELECT app_name,sender,title,body FROM notifications').fetchone(),
                                     ('LINE',None,'單一標題','無副標題'))
            finally:
                stop.set()
                thread.join(3)

    def test_shared_capture_polls_only_at_rule_check_times(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from line_unreadcall.notifications import notification_source

        now = 100
        scanned = []

        def wait(seconds):
            nonlocal now
            now += seconds

        stop = SimpleNamespace(is_set=lambda: len(scanned) >= 5, wait=wait)
        source = SimpleNamespace(poll=Mock(return_value=({}, {'status': 'active'})))
        worker = SimpleNamespace(tick=lambda events, due: scanned.append((now, due)),
                                 poll_intervals=lambda: {2, 3}, collection_wait=lambda: float('inf'))
        with tempfile.TemporaryDirectory() as folder, patch.object(notification_source.time, 'monotonic', lambda: now):
            notification_source.supervise(Path(folder) / 'test.sqlite3', source, stop, {}, worker)

        self.assertEqual(scanned, [(100, {2, 3}), (102, {2}), (103, {3}), (104, {2}), (106, {2, 3})])
        self.assertEqual(source.poll.call_count, len(scanned))

    def test_hourly_capture_services_reminders_without_extra_source_reads(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from line_unreadcall.notifications import notification_source

        now = 0
        scans = []
        services = []

        def wait(seconds):
            nonlocal now
            now += seconds

        def tick(events, due):
            if due:
                scans.append((now, due))
            else:
                services.append(now)

        stop = SimpleNamespace(is_set=lambda: now > 3605, wait=wait)
        source = SimpleNamespace(poll=Mock(return_value=({}, {'status': 'active'})))
        worker = SimpleNamespace(tick=tick, poll_intervals=lambda: {3600} if now < 3605 else {1},
                                 collection_wait=lambda: float('inf'))
        with tempfile.TemporaryDirectory() as folder, patch.object(notification_source.time, 'monotonic', lambda: now):
            notification_source.supervise(Path(folder) / 'test.sqlite3', source, stop, {}, worker)

        self.assertEqual(scans, [(0, {3600}), (3600, {3600}), (3605, {1})])
        self.assertIn(5, services)
        self.assertEqual(source.poll.call_count, len(scans))
