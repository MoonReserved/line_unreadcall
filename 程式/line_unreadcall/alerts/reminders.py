# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Local LINE reminder rules independent of platform-specific notification readers."""
import datetime as dt
import sqlite3
import subprocess
import threading
import time
import urllib.error
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from uuid import uuid4

from . import ai_review, linphone_diagnostics, reminder_config
from .keychain import VaultError
from .keyword_logic import matches_any
from .linphone_adapter import COMMANDS
from .usage import BudgetExceeded, UsageLedger
from ..notifications.notification_source import timestamp
from ..reminder_history import ReminderHistory

BATCH_SUBMIT_GRACE_SECONDS = 6


@dataclass
class Candidate:
    """A captured preview waiting for its own rule's next scan."""
    event: dict
    sent_at: float
    route: tuple[str, str]
    policy: dict
    group_checked: bool = False


@dataclass
class Batch:
    route: tuple[str, str]
    closes_at: float
    poll_seconds: int
    messages: dict = field(default_factory=dict)
    batch_id: str = field(default_factory=lambda: uuid4().hex)

    def expired(self, wall):
        # Allow one scan interval plus I/O grace before dropping a stale batch.
        return wall > self.closes_at + self.poll_seconds + BATCH_SUBMIT_GRACE_SECONDS


@dataclass
class Review:
    future: Future
    expires_at: float
    batch_id: str


def match_route(event, settings):
    if event.get('app_name', 'LINE') != 'LINE':
        return None
    conversation = (event.get('conversation') or '').strip()
    title = (event.get('title') or '').strip()
    sender = (event.get('sender') or '').strip()
    group = conversation or (title if title != sender else '')
    if group in settings['groups']:
        return 'group', group
    person = sender or (title if not conversation else '')
    if person in settings['senders']:
        return 'sender', person
    return None


def may_notify(policy, settings):
    return (policy.get('keywords_enabled', False) or policy['call_mode'] == 'immediate'
            or (policy['call_mode'] == 'ai' and settings['ai_enabled']))


def keyword_match(body, policy):
    return policy.get('keywords_enabled', False) and matches_any(body, policy['keywords'])


def event_policy(route, event, settings, sent_at):
    kind, name = route
    profile = settings[f'{kind}_policies'][name]
    timing = {field: settings[field] for field in reminder_config.TIMING_LIMITS}
    if kind == 'sender':
        return timing | profile
    timing.update({field: profile[field] for field in timing if field in profile})
    schedule = profile.get('schedule')
    if schedule:
        local_time = dt.datetime.fromtimestamp(sent_at).strftime('%H:%M')
        start, end = schedule['start'], schedule['end']
        scheduled = start <= local_time < end if start < end else local_time >= start or local_time < end
        if scheduled:
            profile = schedule
    sender = (event.get('sender') or '').strip()
    if profile['members_enabled'] and sender in profile['members']:
        member = timing | profile['members'][sender] | {'is_member': True}
        # Group keywords also run on the group's own scan, even for a slower or muted member.
        if profile['group_enabled'] and profile.get('keywords_enabled'):
            member['group_filter'] = profile
            member['group_interval'] = timing['poll_seconds']
        return member
    return timing | profile if profile['group_enabled'] else None


def enabled_poll_intervals(settings):
    default = settings['poll_seconds']
    if not settings['enabled']:
        return {default}

    intervals = set()
    for policy in settings['sender_policies'].values():
        if may_notify(policy, settings):
            intervals.add(policy.get('poll_seconds', default))
    for group in settings['group_policies'].values():
        group_interval = group.get('poll_seconds', default)
        for profile in (group, group.get('schedule')):
            if profile is None:
                continue
            if profile['group_enabled'] and may_notify(profile, settings):
                intervals.add(group_interval)
            if profile['members_enabled']:
                group_keywords = profile['group_enabled'] and profile.get('keywords_enabled')
                intervals.update(member.get('poll_seconds', group_interval) for member in profile['members'].values()
                                 if group_keywords or may_notify(member, settings))
    return intervals or {default}


class Reminders:
    def __init__(self, config, phone, vault, *, default_prompt_file=None, wall=time.time,
                 clock=time.monotonic, judge=None, usage_file=None, archive=None):
        self.config, self.phone, self.vault = config, phone, vault
        self.wall, self.clock = wall, clock
        self.ledger = UsageLedger(usage_file or config.with_name('ai_usage.sqlite3'))
        self.judge = judge or partial(ai_review.approves, ledger=self.ledger)
        self.review_slots = threading.BoundedSemaphore(16)
        self.default_rule = (reminder_config.read_default_rule(default_prompt_file)
                             if default_prompt_file else reminder_config.DEFAULT_AI_RULE)
        (self.settings, self.destination, self.settings_needs_save,
         self.incompatible_warning) = reminder_config.load_for_startup(config)
        self.lock = threading.RLock()
        self.key_lock = threading.Lock()
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='AI 審核')
        self.secret = None
        self.pending, self.seen = {}, {}
        self.previews, self.waiting = {}, {}
        self.history = ReminderHistory(archive)
        self.dial_id = None
        self.reviews = []
        self.review_generation = 0
        self.last_verdict = None
        self.last_ai_error = None
        self.arm()
        self.last_call = float('-inf')
        self.cooldowns = deque()
        self.last_dial = None
        if self.incompatible_warning:
            self.status = 'incompatible_settings'
        else:
            self.status = 'waiting' if self.settings['enabled'] else 'off'

    def arm(self):
        # A slow rule must cover the full interval between its scheduled scans.
        self.armed_at = self.wall()
        self.lookback = self.settings['lookback_minutes'] * 60
        self.max_age = max(self.lookback, max(enabled_poll_intervals(self.settings)))
        self.previews.clear()
        self.waiting.clear()
        self.seen.clear()

    def close(self):
        with self.lock:
            self.secret = None
            self.cancel_reviews(clear_pending=True)
            self.finish_dial()
            if self.dial_id:
                self.history.advance(self.dial_id, 'interrupted')
                self.history.flush()
                self.dial_id = None
            self.seen.clear()
            self.previews.clear()
            self.waiting.clear()
        self.executor.shutdown(wait=True, cancel_futures=True)
        with self.lock:
            self.phone.close()

    def snapshot(self):
        with self.lock:
            self.finish_dial()
            return {'settings': self.settings.copy(), 'pending': len(self.pending) + len(self.reviews),
                    'result': self.status, 'last_verdict': self.last_verdict, 'last_ai_error': self.last_ai_error,
                    'last_dial': self.last_dial, 'history_error': self.history.failed,
                    'control': self.phone.status, 'control_reply': self.phone.reply_status,
                    'key_supported': self.vault.available,
                    'key_unlocked': self.secret is not None, 'ai_enabled': self.settings['ai_enabled'],
                    'enabled': self.settings['enabled'],
                    'incompatible_warning': self.incompatible_warning}

    def owner_settings(self):
        result = self.snapshot()
        result['usage'] = self.usage_status()
        result['default_rule'] = self.default_rule
        result['default_system_prompt'] = ai_review.SYSTEM_INSTRUCTIONS
        result['profiles'] = self.list_profiles()
        try:
            result['key_saved'] = self.vault.has_key()
        except VaultError:
            result['key_saved'] = None
        return result

    def usage_status(self):
        try:
            return self.ledger.summary(self.settings['monthly_budget'])
        except (OSError, sqlite3.Error):
            return {'error': True}

    def diagnostics(self):
        with self.lock:
            self.finish_dial()
            destination = self.destination
            has_rules = bool(self.settings['senders'] or self.settings['groups'])
            last_dial = self.last_dial
            incompatible = self.incompatible_warning
        return linphone_diagnostics.inspect(destination, has_rules, self.phone.db, self.phone.status) | {
            'last_dial': last_dial,
            'incompatible_warning': incompatible,
        }

    def change(self, settings):
        with self.lock:
            updated = reminder_config.validate(settings)
            if updated == self.settings and not self.settings_needs_save and not self.incompatible_warning:
                return
            updated = reminder_config.save(self.config, updated)
            self.cancel_reviews(clear_pending=True)
            self.last_verdict = None
            self.last_ai_error = None
            self.settings = updated
            self.arm()
            self.destination = reminder_config.destination_status(updated['phone_sip'])
            self.settings_needs_save = False
            self.incompatible_warning = None
            if not updated['ai_enabled']:
                self.secret = None
            self.status = 'waiting' if updated['enabled'] else 'off'

    def reset(self):
        with self.lock:
            cleaned = reminder_config.save(self.config, reminder_config.fresh_defaults())
            self.cancel_reviews(clear_pending=True)
            self.last_verdict = None
            self.last_ai_error = None
            self.settings = cleaned
            self.arm()
            self.destination = 'missing'
            self.settings_needs_save = False
            self.incompatible_warning = None
            self.secret = None
            self.status = 'off'

    def list_profiles(self):
        with self.lock:
            return reminder_config.list_profiles(self.config)

    def save_profile(self, name, settings, *, overwrite=False):
        with self.lock:
            if type(overwrite) is not bool:
                raise ValueError('覆蓋選項格式錯誤')
            saved_name, _ = reminder_config.save_profile(self.config, name, settings, overwrite=overwrite)
            return saved_name

    def apply_profile(self, name):
        with self.lock:
            loaded = reminder_config.load_profile(self.config, name)
            self.change(loaded)

    def delete_profile(self, name):
        with self.lock:
            return reminder_config.delete_profile(self.config, name)

    def keys(self, action, secret=None):
        with self.key_lock:
            if action == 'save':
                self.vault.store(secret)
            elif action == 'delete':
                self.vault.delete()
            elif action == 'unlock':
                with self.lock:
                    if not self.settings['ai_enabled']:
                        raise VaultError('請先儲存 AI 審核開關，再解鎖金鑰')
                value = self.vault.read()
                with self.lock:
                    if self.settings['ai_enabled']:
                        self.secret = value
                        return
                raise VaultError('請先儲存 AI 審核開關，再解鎖金鑰')
            elif action != 'lock':
                raise ValueError('未知的金鑰操作')
            with self.lock:
                self.secret = None
                self.cancel_reviews()

    def cancel_reviews(self, *, clear_pending=False):
        self.review_generation += 1
        for job in self.reviews:
            job.future.cancel()
            self.history.advance(job.batch_id, 'ai_cancelled')
        self.reviews.clear()
        if clear_pending:
            for batch in self.pending.values():
                self.history.advance(batch.batch_id, 'ai_cancelled')
            self.pending.clear()
        self.history.flush()

    def poll_intervals(self):
        with self.lock:
            return enabled_poll_intervals(self.settings)

    def collection_wait(self):
        with self.lock:
            if not self.pending:
                return float('inf')
            return min(batch.closes_at for batch in self.pending.values()) - self.wall()

    def tick(self, events, due_intervals=None):
        # Read Linphone's database outside the configuration lock.
        with self.lock:
            trusted = self.settings['phone_sip']
        controls = self.phone.controls(trusted)
        with self.lock:
            self.finish_dial()
            if self.settings['phone_sip'] == trusted:
                local = self.settings['desktop_sip']
                for message in controls:
                    if not local or message.local == local:
                        self.apply_control(message)
            if self.settings['enabled']:
                self.process_events(events, due_intervals)
            elif events is not None:
                for key, event, _ in self.new_events(events, self.wall()):
                    self.history.start(key, 'off')
            self.history.flush()

    def new_events(self, events, wall):
        earliest = wall - self.max_age
        # Keep results across temporary source failures. A notification already
        # sent for review or used for a call must not trigger again on an edit.
        self.seen = {k: t for k, t in self.seen.items() if t >= earliest}
        self.previews = {k: item for k, item in self.previews.items()
                         if item[0] >= earliest or k in events}
        for key, event in events.items():
            if key in self.seen:
                continue
            # Ignore metadata such as read status. Remember misses too, but let
            # a more complete preview replace an unfinished copy.
            stamp = hash((event.get('time'), event.get('app'), event.get('app_name'),
                          event.get('sender'), event.get('sender_source'), event.get('conversation'),
                          event.get('title'), event.get('subtitle'), event.get('body')))
            previous = self.previews.get(key)
            if previous is not None:
                if previous[1] == stamp:
                    continue
                del self.previews[key]
                self.waiting.pop(key, None)
                for batch in self.pending.values():
                    if batch.messages.pop(key, None) is not None:
                        break
            sent_at = timestamp(event.get('time'))
            if sent_at is None or not self.armed_at <= sent_at <= wall:
                continue
            self.previews[key] = (sent_at, stamp)
            if sent_at < earliest:
                self.history.start(key, 'expired')
            else:
                yield key, event, sent_at

    def apply_control(self, message):
        enabled = COMMANDS.get(message.text)
        if enabled is None:
            current = '開啟' if self.settings['enabled'] else '關閉'
            self.phone.reply(message, f'未識別指令。請傳送「提醒開啟」或「提醒關閉」。目前電話提醒已{current}。')
            return
        state = '開啟' if enabled else '關閉'
        try:
            self.change(self.settings | {'enabled': enabled})
        except (OSError, ValueError):
            self.status = 'control_error'
            self.phone.reply(message, f'未能{state}電話提醒，請在電腦的收件匣確認設定。')
        else:
            self.status = 'remote_on' if enabled else 'remote_off'
            self.phone.reply(message, f'電話提醒已{state}。')

    def process_events(self, events, due_intervals):
        now, wall = self.clock(), self.wall()
        approved = self.finish_reviews(wall)
        batches, immediate = self.ready_batches(events, wall, due_intervals)
        for batch in batches:
            for key, event in batch.messages.items():
                self.seen[key] = timestamp(event['time'])
            if batch.expired(wall):
                self.status = 'batch_expired'
                self.history.advance(batch.batch_id, self.status)
            else:
                self.submit_review(batch)
        if immediate or approved:
            self.call(now, immediate, approved)

    def collect_candidates(self, events, wall):
        settings = self.settings
        for key, event, sent_at in self.new_events(events, wall):
            route = match_route(event, settings)
            policy = event_policy(route, event, settings, sent_at) if route else None
            if policy is None:
                self.history.start(key, 'no_match')
                continue
            if 'group_filter' not in policy and not may_notify(policy, settings):
                self.history.start(key, 'ai_off' if policy['call_mode'] == 'ai' else 'rule_off')
                continue
            self.waiting[key] = Candidate(event.copy(), sent_at, route, policy)

    def ready_batches(self, events, wall, due_intervals):
        # A control-only tick has no snapshot. An empty snapshot can still close a batch.
        if events is None:
            return [], {}
        ready = []
        immediate = {}
        settings = self.settings
        # A slow rule can first see an event after several other calls have ended.
        while self.cooldowns and self.cooldowns[0][1] < wall - self.max_age:
            self.cooldowns.popleft()
        arrivals = []
        self.collect_candidates(events, wall)
        for key, candidate in list(self.waiting.items()):
            event, sent_at = candidate.event, candidate.sent_at
            route, policy = candidate.route, candidate.policy
            delay, interval = policy['delay_seconds'], policy['poll_seconds']
            bucket = (route, delay, interval)
            ai = policy['call_mode'] == 'ai' and settings['ai_enabled']
            # Apply the window per rule. An hourly rule elsewhere must not
            # extend a five-second rule's lookback to an hour.
            age = wall - sent_at
            group_interval = policy.get('group_interval')
            eligible = may_notify(policy, settings) and age <= max(self.lookback, interval)
            group_eligible = (group_interval is not None and not candidate.group_checked
                              and age <= max(self.lookback, group_interval))
            if not eligible and not group_eligible:
                self.history.start(key, 'expired')
                del self.waiting[key]
                continue
            # Supplemental scans only extend collection for already open conversations.
            scan_due = due_intervals is None or interval in due_intervals or (ai and bucket in self.pending)
            due = eligible and scan_due
            group_due = group_eligible and (scan_due or group_interval in due_intervals)
            if not group_due and not due:
                continue
            if any(start <= sent_at < end for start, end in self.cooldowns):
                del self.waiting[key]
                self.seen[key] = sent_at
                self.status = 'cooldown'
                self.history.start(key, 'cooldown')
                continue
            body = (event.get('body') or '').casefold()
            group_hit = group_due and keyword_match(body, policy['group_filter'])
            # A fast group miss leaves one outstanding check for the member.
            if not group_hit and not due and eligible:
                candidate.group_checked = True
                continue
            del self.waiting[key]
            keyword_hit = group_hit or (due and keyword_match(body, policy))
            call_now = keyword_hit or (due and policy['call_mode'] == 'immediate')
            if not call_now and not (due and ai):
                self.history.start(key, 'ai_off' if policy['call_mode'] == 'ai' and not ai else 'no_match')
                continue
            if call_now:
                self.seen[key] = sent_at
                scope = 'member' if policy.get('is_member') else route[0]
                immediate[key] = 'keyword' if keyword_hit else scope
            else:
                arrivals.append((sent_at, key, bucket, policy.get('prompt', ''), event))

        for sent_at, key, bucket, prompt, event in sorted(arrivals):
            route, delay, interval = bucket
            batch = self.pending.get(bucket)
            # Never attach a newly recovered notification to a batch that
            # timed out during sleep, even if its timestamp fits that batch.
            if batch is None or sent_at >= batch.closes_at or batch.expired(wall):
                if batch is not None and batch.messages:
                    ready.append(batch)
                # Start once, when first observed, regardless of how old this snapshot is.
                batch = self.pending[bucket] = Batch(route, wall + delay, interval)
            batch.messages[key] = event | {'criteria_override': prompt, 'pending': True}
            self.history.start(key, 'ai_collecting', work_id=batch.batch_id)
            self.status = 'countdown'
        for bucket, batch in list(self.pending.items()):
            if not batch.messages:
                del self.pending[bucket]
            elif wall >= batch.closes_at:
                ready.append(self.pending.pop(bucket))
        return sorted(ready, key=lambda batch: batch.closes_at), immediate

    def submit_review(self, batch):
        if self.secret is None:
            self.status = 'key_locked'
            self.history.advance(batch.batch_id, self.status)
            return
        kind, name = batch.route
        settings = self.settings
        prompt = settings[f'{kind}_prompts'].get(name) or settings['ai_rule'] or self.default_rule
        messages = sorted(batch.messages.values(), key=lambda event: timestamp(event['time']))
        if not self.review_slots.acquire(blocking=False):
            self.status = 'ai_busy'
            self.history.advance(batch.batch_id, self.status)
            return
        review_settings = {k: settings[k] for k in ('ai_model', 'ai_system_prompt', 'input_price',
                                                     'output_price', 'monthly_budget')}
        review_settings['ai_rule'] = prompt
        try:
            future = self.executor.submit(self.judge_batch, messages, review_settings, self.review_generation)
        except RuntimeError:
            self.review_slots.release()
            raise
        future.add_done_callback(lambda _: self.review_slots.release())
        self.reviews.append(Review(future, self.wall() + 20, batch.batch_id))
        self.status = 'ai_reviewing'
        self.history.advance(batch.batch_id, self.status)

    def judge_batch(self, messages, settings, generation):
        with self.lock:
            if self.secret is None or generation != self.review_generation:
                raise RuntimeError('此批審核已取消')
            key = self.secret
        return self.judge(messages, settings, key)

    def finish_reviews(self, wall):
        unfinished = []
        approved = []
        for job in self.reviews:
            if wall > job.expires_at:
                job.future.cancel()
                self.record_review_error('AI 審核逾時。')
                self.history.advance(job.batch_id, self.status)
            elif job.future.done():
                if self.handle_verdict(job.future):
                    approved.append(job.batch_id)
                else:
                    self.history.advance(job.batch_id, self.status)
            else:
                unfinished.append(job)
        self.reviews = unfinished
        return approved

    def record_review_error(self, message):
        self.status = 'ai_error'
        self.last_verdict = None
        self.last_ai_error = {'at': self.wall(), 'message': message}
        return False

    def handle_verdict(self, future):
        try:
            verdict = future.result()
            if type(verdict) is not bool:
                raise ValueError('AI 判定格式無效')
        except BudgetExceeded:
            self.status = 'budget_exceeded'
            self.last_verdict = self.last_ai_error = None
            return False
        except urllib.error.HTTPError as error:
            return self.record_review_error(getattr(error, 'review_hint', f'OpenAI HTTP {error.code}。'))
        except (urllib.error.URLError, TimeoutError):
            return self.record_review_error('連線到 OpenAI 失敗或逾時。')
        except ai_review.ReviewResponseError as error:
            return self.record_review_error(str(error))
        except Exception:
            return self.record_review_error('程式未取得可用的 AI 審核結果。')
        self.last_verdict = verdict
        self.last_ai_error = None
        if not verdict:
            self.status = 'ai_declined'
        return verdict

    def call(self, now, immediate=None, approved=()):
        in_cooldown = now - self.last_call < self.settings['cooldown_seconds']
        if self.last_dial and self.last_dial['result'] == 'dialing':
            self.status = 'dialing'
            outcome = 'cooldown' if in_cooldown else 'call_busy'
        elif in_cooldown:
            self.status = 'cooldown'
            outcome = 'cooldown'
        else:
            self.start_dial(now)
            outcome = self.last_dial['result']
        # All direct hits and approved batches in this scan share at most one call.
        dial_id = None if outcome in ('cooldown', 'call_busy') else uuid4().hex
        if outcome == 'dialing':
            self.dial_id = dial_id
        for key, trigger in (immediate or {}).items():
            self.history.start(key, outcome, trigger, dial_id)
        for batch_id in approved:
            self.history.advance(batch_id, outcome, 'ai_approved', dial_id)

    def start_dial(self, now):
        self.last_call = now
        attempt = self.wall()
        self.cooldowns.append((attempt, attempt + self.settings['cooldown_seconds']))
        try:
            result = self.phone.call(self.settings['phone_sip'])
            self.status = 'dialing' if result == 'dialing' else 'dialed'
            self.last_dial = {'at': attempt, 'result': 'dialing' if result == 'dialing' else 'handed_off'}
        except (OSError, ValueError, subprocess.SubprocessError):
            self.status = 'call_error'
            self.last_dial = {'at': attempt, 'result': 'failed'}

    def finish_dial(self):
        with self.lock:
            if not self.last_dial or self.last_dial['result'] != 'dialing':
                return
            result = self.phone.call_result()
            if not result:
                return
            self.last_dial = self.last_dial | {'result': result}
            self.history.advance(self.dial_id, result)
            self.history.flush()
            self.dial_id = None
            if self.status == 'dialing':
                self.status = 'call_' + result
