# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Local notification inbox and a leased review queue for an AI client."""
import contextlib
import datetime as dt
import secrets
import sqlite3
import time

from . import reminder_history
from .notifications.capture_notifications import prepare_archive
from .notifications.line_watch import MAC_LINE_ID, complete_mac_line_names
from .notifications.source_sqlite import open_readonly
from .notifications.windows_notifications import complete_windows_line_names

DECISIONS = ('call', 'skip', 'manual')
REVIEW_FIELDS = ('app', 'time', 'sender', 'sender_source', 'conversation', 'title', 'subtitle', 'body')
SELECT_EVENT = """
SELECT n.event_key AS notification_id, n.app_name, n.app AS app_id, n.time,
       CASE WHEN n.event_key LIKE 'iphone/%' THEN 'iphone_mirror'
            WHEN n.event_key LIKE 'windows/%' THEN 'windows_notification_center'
            WHEN n.event_key LIKE 'feed/%' THEN 'read_only_feed' ELSE 'mac_notification_center' END AS source,
       n.sender, n.sender_source, n.conversation, n.title, n.subtitle, n.body,
       q.revision, q.state, q.decision, q.reason, q.reviewed_at
FROM notifications n JOIN review_queue q USING(event_key)
"""
READ_STATE = "CASE WHEN q.state='claimed' AND q.lease_until<=? THEN 'pending' ELSE q.state END"
SELECT_INBOX = SELECT_EVENT.replace('q.revision, q.state,', f'q.revision, {READ_STATE} AS state,')
TRIGGER_FILTERS = {
    'keyword': ('keyword',), 'sender': ('sender', 'member'), 'group': ('group',),
    'ai_approved': ('ai_approved',),
}
OUTCOME_FILTERS = {
    'ai_collecting': ('ai_collecting',), 'ai_reviewing': ('ai_reviewing',),
    'ai_declined': ('ai_declined',), 'dialing': ('dialing',),
    'dialed': ('answered', 'no_answer'), 'cooldown': ('cooldown',),
    'call_busy': ('call_busy',), 'call_error': ('failed', 'rejected', 'cancelled'),
    'ai_error': ('key_locked', 'budget_exceeded', 'ai_busy', 'ai_error', 'batch_expired'),
    'skipped': ('off', 'no_match', 'rule_off', 'ai_off', 'expired', 'ai_cancelled', 'interrupted'),
}


class APIError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def initialize(path):
    with contextlib.closing(prepare_archive(path)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""CREATE TABLE IF NOT EXISTS review_queue (
                event_key TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 1,
                state TEXT NOT NULL DEFAULT 'pending', claim_token TEXT, lease_until REAL,
                decision TEXT, reason TEXT, reviewed_at TEXT)""")
            reminder_history.initialize(db)
            db.execute("""CREATE TRIGGER IF NOT EXISTS enqueue_notification AFTER INSERT ON notifications
                BEGIN INSERT OR IGNORE INTO review_queue(event_key) VALUES (NEW.event_key); END""")
            changed = ' OR '.join('OLD.' + f + ' IS NOT NEW.' + f for f in REVIEW_FIELDS)
            db.execute('DROP TRIGGER IF EXISTS recheck_notification')
            db.execute("""CREATE TRIGGER recheck_notification AFTER UPDATE ON notifications
                WHEN """ + changed + """ BEGIN UPDATE review_queue SET revision=revision+1, state='pending',
                    claim_token=NULL, lease_until=NULL, decision=NULL, reason=NULL, reviewed_at=NULL,
                    reminder_state=NULL, reminder_trigger=NULL, reminder_id=NULL
                    WHERE event_key=NEW.event_key; END""")
            db.execute('INSERT OR IGNORE INTO review_queue(event_key) SELECT event_key FROM notifications')


@contextlib.contextmanager
def connect(path, *, readonly=False):
    connection = open_readonly(path) if readonly else sqlite3.connect(path, timeout=5)
    with contextlib.closing(connection) as db:
        db.row_factory = sqlite3.Row
        with db:
            yield db


def integer(value, name, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise APIError(400, name + ' 格式錯誤')
    try:
        value = int(value)
    except ValueError:
        raise APIError(400, name + ' 格式錯誤') from None
    if not minimum <= value <= maximum:
        raise APIError(400, name + ' 超出範圍')
    return value


def app_filter(app):
    if app not in (None, '', 'LINE', '訊息'):
        raise APIError(400, 'app 可選 LINE 或訊息')
    return app


def expire(db, now):
    db.execute("""UPDATE review_queue SET state='pending', claim_token=NULL, lease_until=NULL
                  WHERE state='claimed' AND lease_until<=?""", (now,))


def inbox(db, params, *, include_reminders=True):
    if set(params) - {'limit', 'offset', 'app', 'state', 'search', 'reminder'}:
        raise APIError(400, '未知的查詢欄位')
    app = app_filter(params.get('app'))
    state = params.get('state')
    if state not in (None, '', 'pending', 'claimed', 'reviewed'):
        raise APIError(400, 'state 無效')
    limit = integer(params.get('limit', 50), 'limit', 1, 200)
    offset = integer(params.get('offset', 0), 'offset', 0, 2147483647)
    now = time.time()
    clauses, args = [], [now]
    has_history = include_reminders and reminder_history.available(db)
    query = SELECT_INBOX
    if include_reminders:
        fields = ('q.reminder_state, q.reminder_trigger' if has_history else
                  'NULL AS reminder_state, NULL AS reminder_trigger')
        query = SELECT_INBOX.replace('q.reviewed_at', 'q.reviewed_at, ' + fields)
    reminder = params.get('reminder')
    if reminder:
        if not include_reminders:
            raise APIError(403, '提醒結果限本機管理頁查閱')
        values = TRIGGER_FILTERS.get(reminder) or OUTCOME_FILTERS.get(reminder)
        if not values:
            raise APIError(400, 'reminder 無效')
        column = 'q.reminder_trigger' if reminder in TRIGGER_FILTERS else 'q.reminder_state'
        if has_history:
            clauses.append(column + ' IN (' + ','.join('?' for _ in values) + ')')
            args.extend(values)
        else:
            clauses.append('0')
    if app:
        clauses.append('n.app_name=?')
        args.append(app)
    if state:
        clauses.append('(' + READ_STATE + ')=?')
        args.extend([now, state])
    term = params.get('search', '').strip()
    if term:
        clauses.append('(' + ' OR '.join('instr(coalesce(n.' + col + ",''),?)>0"
                       for col in ('sender', 'conversation', 'title', 'subtitle', 'body')) + ')')
        args.extend([term] * 5)
    where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
    rows = db.execute(query + where + ' ORDER BY n.time DESC, n.event_key LIMIT ? OFFSET ?',
                      [*args, limit + 1, offset]).fetchall()
    notifications = [dict(row) for row in rows[:limit]]
    # Enrich previously captured titles at read time without resetting review_queue.
    for event in notifications:
        if event['source'] == 'mac_notification_center' and event['app_id'] == MAC_LINE_ID:
            complete_mac_line_names(event)
        elif event['source'] == 'windows_notification_center' and event['app_name'] == 'LINE':
            complete_windows_line_names(event)
    return {'notifications': notifications, 'has_more': len(rows) > limit}


def summary(db, *, include_reminders=True):
    stats = ''
    if include_reminders:
        stats = (""", count(CASE WHEN q.reminder_state IN ('ai_collecting','ai_reviewing') THEN 1 END) AS ai_active,
            count(DISTINCT CASE WHEN q.reminder_state IN ('answered','no_answer') THEN q.reminder_id END) AS dialed"""
                 if reminder_history.available(db) else ', 0 AS ai_active, 0 AS dialed')
    row = db.execute(f"""SELECT count(*) AS total, count(CASE WHEN n.app_name='LINE' THEN 1 END) AS line,
        count(CASE WHEN n.app_name='訊息' THEN 1 END) AS messages,
        count(CASE WHEN ({READ_STATE})='pending' THEN 1 END) AS pending,
        count(CASE WHEN q.decision='call' THEN 1 END) AS calls{stats}
        FROM notifications n JOIN review_queue q USING(event_key)""", (time.time(),)).fetchone()
    return dict(row)


def claim(db, data):
    if set(data) - {'app', 'lease_seconds', 'sender', 'conversation', 'max_age_seconds'}:
        raise APIError(400, '未知的領取欄位')
    app = app_filter(data.get('app'))
    seconds = integer(data.get('lease_seconds', 120), 'lease_seconds', 15, 900)
    now = time.time()
    db.execute('BEGIN IMMEDIATE')
    expire(db, now)
    filters, values = ["q.state='pending'"], []
    for column, value in [('n.app_name', app), ('n.sender', data.get('sender')),
                          ('n.conversation', data.get('conversation'))]:
        if value is not None:
            if not isinstance(value, str) or not value.strip() or len(value)>255:
                raise APIError(400, '篩選名稱需要 1 到 255 字')
            filters.append(column + '=?')
            values.append(value)
    if 'max_age_seconds' in data:
        age = integer(data['max_age_seconds'], 'max_age_seconds', 1, 604800)
        filters.append("CAST(strftime('%s', n.time) AS INTEGER) BETWEEN ? AND ?")
        values.extend([int(now)-age, int(now)])
    row = db.execute(SELECT_EVENT + ' WHERE ' + ' AND '.join(filters)
                     + ' ORDER BY n.time, n.event_key LIMIT 1', values).fetchone()
    if row is None:
        return None
    token = secrets.token_urlsafe(32)
    db.execute("UPDATE review_queue SET state='claimed', claim_token=?, lease_until=? WHERE event_key=?",
               (token, now + seconds, row['notification_id']))
    event = dict(row)
    event['state'] = 'claimed'
    return {'notification': event, 'claim_token': token, 'lease_seconds': seconds}


def finish(db, data):
    if set(data) != {'notification_id', 'revision', 'claim_token', 'decision', 'reason'}:
        raise APIError(400, '請提供 notification_id、revision、claim_token、decision 和 reason')
    key, token, decision, reason = (data[k] for k in ('notification_id', 'claim_token', 'decision', 'reason'))
    if not isinstance(key, str) or not isinstance(token, str) or not token or decision not in DECISIONS:
        raise APIError(400, '審核欄位格式錯誤')
    revision = integer(data['revision'], 'revision', 1, 2147483647)
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2000:
        raise APIError(400, 'reason 需要 1 到 2000 字')
    reason = reason.strip()
    db.execute('BEGIN IMMEDIATE')
    row = db.execute('SELECT * FROM review_queue WHERE event_key=?', (key,)).fetchone()
    if row is None:
        raise APIError(404, '找不到通知')
    if row['revision'] != revision or row['claim_token'] != token:
        raise APIError(409, '資料已更新或此通知的領取憑證無效')
    if row['state'] == 'reviewed':
        if row['decision'] == decision and row['reason'] == reason:
            return {'state': 'reviewed', 'decision': decision}
        raise APIError(409, '這次審核已完成')
    if row['state'] != 'claimed' or row['lease_until'] <= time.time():
        raise APIError(409, '領取已過期，請重新領取')
    reviewed = dt.datetime.now(dt.timezone.utc).isoformat()
    db.execute("""UPDATE review_queue SET state='reviewed', decision=?, reason=?, reviewed_at=?, lease_until=NULL
                  WHERE event_key=?""", (decision, reason, reviewed, key))
    return {'state': 'reviewed', 'decision': decision}
