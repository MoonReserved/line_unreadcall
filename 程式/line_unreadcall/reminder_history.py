# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Persist per-notification reminder outcomes separately from review leases."""
import sqlite3
from contextlib import closing


def initialize(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(review_queue)')}
    for name in ('reminder_state', 'reminder_trigger', 'reminder_id'):
        if name not in columns:
            db.execute(f'ALTER TABLE review_queue ADD COLUMN {name} TEXT')
    db.execute("""CREATE INDEX IF NOT EXISTS reminder_work ON review_queue(reminder_id)
                  WHERE reminder_id IS NOT NULL""")
    # The previous process cannot finish an in-flight review or report a call result.
    db.execute("""UPDATE review_queue SET reminder_state='interrupted'
                  WHERE reminder_state IN ('ai_collecting','ai_reviewing','dialing')""")


def available(db):
    # --view-only may be reading a pre-upgrade archive that we must not migrate.
    return any(row[1] == 'reminder_state' for row in db.execute('PRAGMA table_info(review_queue)'))


class ReminderHistory:
    """Called under the reminder lock. Commit one ordered set of changes per scan."""
    def __init__(self, path):
        self.path = path
        self.changes = []
        self.new_starts = []
        self.failed = False
        self.skipped = {}

    def retain_skips(self, events):
        self.skipped = {key: stamp for key, stamp in self.skipped.items() if key in events}

    def skip(self, key, event, state):
        # Do not write the same miss every second. Never suppress rule evaluation:
        # a richer preview or a different scan interval may still produce a hit.
        if self.path is not None:
            stamp = hash((state, event.get('time'), event.get('sender'), event.get('sender_source'),
                          event.get('conversation'), event.get('title'), event.get('subtitle'), event.get('body')))
            if self.skipped.get(key) != stamp:
                self.start(key, state)
                self.skipped[key] = stamp

    def start(self, key, state, trigger=None, work_id=None):
        if self.path is not None:
            params = dict(key=key, state=state, trigger=trigger, work_id=work_id, revision=None)
            self.new_starts.append(params)
            self.changes.append((
                """UPDATE review_queue SET reminder_state=:state, reminder_trigger=:trigger, reminder_id=:work_id
                   WHERE event_key=:key AND revision=:revision AND reminder_state IS NULL""", params))

    def advance(self, work_id, state, trigger=None, next_id=None):
        # An edit clears the work ID. A late result cannot label a different revision.
        if self.path is not None and work_id:
            self.changes.append((
                """UPDATE review_queue SET reminder_state=?, reminder_trigger=coalesce(?,reminder_trigger),
                          reminder_id=coalesce(?,reminder_id)
                   WHERE reminder_id=? AND reminder_state IN ('ai_collecting','ai_reviewing','dialing')""",
                (state, trigger, next_id, work_id)))

    def flush(self):
        if not self.changes:
            return
        try:
            with closing(sqlite3.connect(self.path, timeout=0.2)) as db, db:
                # Pin every initial write before attempting the first one. A retry
                # after a lock must still target the original notification revision.
                db.execute('BEGIN')
                for params in self.new_starts:
                    row = db.execute('SELECT revision FROM review_queue WHERE event_key=?',
                                     (params['key'],)).fetchone()
                    if row:
                        params['revision'] = row[0]
                for sql, args in self.changes:
                    db.execute(sql, args)
        except sqlite3.Error:
            # A locked archive must not stop calls. Retry on the next tick, with bounded memory.
            self.failed = True
            del self.changes[:-8192]
        else:
            self.failed = False
            self.changes.clear()
        finally:
            # If the revision could not be read, NULL cannot match a later edit.
            self.new_starts.clear()
