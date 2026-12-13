# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Read Linphone controls and dispatch calls and encrypted text replies."""
import json
import os
import sqlite3
import subprocess
import threading
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path

from ..notifications.source_sqlite import snapshot, source_version
from ..machine import windows_local
from ..paths import LOCAL_API_TOKEN, PROGRAM_DIR, ROOT
from .reminder_config import sip_address
from .linphone_install import verified_frameworks, windows_sdk_root

COMMANDS = {'提醒開啟': True, '提醒關閉': False}
REPLY_PREFIX = '【LINE 提醒】'
INCOMING = 0
ONE_TO_ONE = 1 << 5
WORKER_DIR = ROOT / PROGRAM_DIR
WORKER_STATE_DIR = Path('..') / LOCAL_API_TOKEN.parent


class CallExit(IntEnum):
    ANSWERED = 0
    FAILED = 1
    NO_ANSWER = 2
    CANCELLED = 3
    REJECTED = 4


def sdk_environment():
    if sys.platform == 'win32':
        windows_sdk_root()  # Fail before spawning. The worker verifies its own paths again.
        return os.environ.copy()
    frameworks = str(verified_frameworks())
    return os.environ | {'DYLD_FRAMEWORK_PATH': frameworks, 'DYLD_LIBRARY_PATH': frameworks,
                         'LINE_UNREADCALL_SDK_FRAMEWORKS': frameworks}


def worker_command(module):
    return [sys.executable, '-E', '-S', '-B', '-X', 'utf8', '-m', 'line_unreadcall.alerts.' + module]


def worker_options():
    if sys.platform == 'win32':
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {'start_new_session': True}


@dataclass(frozen=True)
class ControlMessage:
    peer: str
    local: str
    text: str


def default_db():
    if sys.platform == 'darwin':
        root = Path.home() / 'Library/Application Support'
    elif sys.platform == 'win32':
        root = windows_local()
    else:
        root = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    return root / 'linphone/linphone.db'


def canonical_sender(value):
    try:
        value = value.split('<', 1)[-1].split('>', 1)[0].split(';', 1)[0]
        return sip_address(value)
    except (ValueError, AttributeError):
        return None


class Linphone:
    def __init__(self, db, *, reply_dir=WORKER_STATE_DIR / 'linphone-reply',
                 call_dir=WORKER_STATE_DIR / 'linphone-call'):
        self.db = db
        self.identity = None
        self.version = None
        self.cursor = 0
        self.status = 'starting'
        self.reply_dir = reply_dir
        self.call_dir = call_dir
        self.call_process = None
        self.reply_status = 'waiting' if sys.platform in ('darwin', 'win32') else 'unsupported'
        self.reply_slots = threading.BoundedSemaphore(16)
        self.replies = ThreadPoolExecutor(max_workers=1, thread_name_prefix='Linphone 回覆')

    def close(self):
        self.replies.shutdown(wait=False, cancel_futures=True)
        self.end_call()

    def end_call(self):
        process, self.call_process = self.call_process, None
        if process is None:
            return
        with suppress(BrokenPipeError):
            process.stdin.close()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def controls(self, trusted_sip):
        try:
            current = source_version(self.db)
            if current == self.version:
                self.status = 'ready'
                return []
            identity = current[self.db][:2]
            with snapshot(self.db, current) as db:
                # A new run or replaced database starts at the current end of history.
                high = db.execute('SELECT coalesce(max(event_id), 0) FROM conference_chat_message_event').fetchone()[0]
                if self.identity != identity or high < self.cursor:
                    self.identity, self.cursor = identity, high
                rows = db.execute("""
                    SELECT m.event_id, a.value, local.value, c.body
                    FROM conference_chat_message_event m
                    JOIN sip_address a ON a.id = m.from_sip_address_id
                    JOIN conference_event e ON e.event_id = m.event_id
                    JOIN chat_room r ON r.id = e.chat_room_id
                    JOIN sip_address local ON local.id = r.local_sip_address_id
                    JOIN chat_message_content c ON c.event_id = m.event_id
                    JOIN content_type t ON t.id = c.content_type_id
                    WHERE m.event_id > ? AND m.event_id <= ? AND m.direction = ?
                      AND m.is_secured = 1 AND m.edited = 0 AND m.retracted = 0
                      AND r.capabilities & ? AND t.value = 'text/plain'
                    ORDER BY m.event_id, c.id
                """, (self.cursor, high, INCOMING, ONE_TO_ONE)).fetchall()
                self.cursor = high
            self.version = current
            self.status = 'ready'
        except (OSError, sqlite3.Error, RuntimeError):
            self.status = 'unavailable'
            return []
        if not trusted_sip:
            return []
        messages = {}
        for event_id, sender, local, body in rows:
            if canonical_sender(sender) != trusted_sip or not isinstance(body, str):
                continue
            address = canonical_sender(local)
            text = body.strip()
            if address and not text.startswith(REPLY_PREFIX):
                messages.setdefault(event_id, ControlMessage(trusted_sip, address, text))
        return list(messages.values())

    def reply(self, message, text):
        if sys.platform not in ('darwin', 'win32'):
            self.reply_status = 'unsupported'
            return
        if not self.reply_slots.acquire(blocking=False):
            self.reply_status = 'busy'
            return
        self.reply_status = 'sending'
        try:
            future = self.replies.submit(self._send_reply, message, REPLY_PREFIX + text)
        except RuntimeError:
            self.reply_slots.release()
            raise
        future.add_done_callback(lambda _: self.reply_slots.release())

    def _send_reply(self, message, text):
        payload = json.dumps({'peer': message.peer, 'local': message.local,
                              'text': text, 'state': str(self.reply_dir)})
        try:
            subprocess.run(worker_command('linphone_reply'),
                           cwd=WORKER_DIR, env=sdk_environment(), input=payload, text=True,
                           timeout=40, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           **worker_options())
        except (OSError, subprocess.SubprocessError):
            self.reply_status = 'failed'
        else:
            self.reply_status = 'accepted'

    def call(self, destination):
        address = sip_address(destination)
        if sys.platform in ('darwin', 'win32'):
            if self.call_process is not None:
                raise BlockingIOError('已有一通 Linphone 自動通話')
            env = sdk_environment()
            payload = json.dumps({'peer': address, 'state': str(self.call_dir)}) + '\n'
            self.call_process = subprocess.Popen(
                worker_command('linphone_call'), cwd=WORKER_DIR, env=env, stdin=subprocess.PIPE,
                text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **worker_options(),
            )
            try:
                # Keep stdin open so the isolated worker can detect shutdown or a lost parent.
                self.call_process.stdin.write(payload)
                self.call_process.stdin.flush()
            except OSError:
                self.end_call()
                raise
            return 'dialing'
        uri = 'sip-linphone:' + address.removeprefix('sip:') + '?linphone-action=call'
        subprocess.run(['xdg-open', uri], check=True, timeout=8, capture_output=True)
        return 'handed_off'

    def call_result(self):
        if self.call_process is None:
            return None
        code = self.call_process.poll()
        if code is None:
            return None
        self.end_call()
        try:
            return CallExit(code).name.lower()
        except ValueError:
            return 'failed'
