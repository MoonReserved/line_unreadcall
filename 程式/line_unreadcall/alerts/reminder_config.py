# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Persistent owner preferences, compatibility checks, and named profile storage."""
from decimal import Decimal
import json
import re

from ..paths import DEFAULT_PROMPT_FILE, ROOT
from ..private_files import write_json
from .keyword_logic import validate_expression

FORMAT_VERSION = 2
SIP_ADDRESS = re.compile(r'(?:sip:)?([A-Za-z0-9_.+%-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})', re.I)
DEFAULT_AI_RULE = (ROOT / DEFAULT_PROMPT_FILE).read_text(encoding='utf-8').strip()
DEFAULT_AI_MODEL = 'gpt-6-luna'
DEFAULT_AI_PRICES = {'input_price': 0.10, 'output_price': 0.50}
RETIRED_AI_MODELS = {'gpt-5-mini', 'gpt-5-mini-2025-08-07'}
SCHEDULE_TIME = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')
FORBIDDEN_PROFILE_CHARS = set('/\\:*?"<>|\x00\r\n\t')
MAX_NAMES = 32
MAX_PROMPT = 3000
MAX_KEYWORDS = 100
MAX_KEYWORD_LENGTH = 100
MAX_PROFILES = 50
MAX_PROFILE_NAME = 60
MAX_PROFILE_BYTES = 1_048_576
PROFILES_FOLDER_NAME = '設定檔'
TIMING_LIMITS = {
    'delay_seconds': (5, 300, 'AI 收集時間須為 5 至 300 秒'),
    'poll_seconds': (1, 3600, '掃描間隔須為 1 至 3600 秒的整數'),
}
DEFAULTS = {
    'format_version': FORMAT_VERSION,
    'enabled': False,
    'senders': [],
    'groups': [],
    'sender_prompts': {},
    'group_prompts': {},
    'sender_policies': {},
    'group_policies': {},
    'phone_name': '',
    'phone_sip': '',
    'desktop_sip': '',
    'delay_seconds': 30,
    'cooldown_seconds': 120,
    'poll_seconds': 5,
    'lookback_minutes': 20,
    **DEFAULT_AI_PRICES,
    'monthly_budget': 0,
    'ai_enabled': False,
    'ai_model': DEFAULT_AI_MODEL,
    'ai_rule': '',
    'ai_system_prompt': '',
}


def fresh_defaults():
    return {key: (value.copy() if isinstance(value, (dict, list)) else value)
            for key, value in DEFAULTS.items()}


def sip_address(value):
    match = SIP_ADDRESS.fullmatch(value.strip())
    if match is None:
        raise ValueError('請填寫有效的 Linphone SIP 位址')
    return 'sip:' + match[1] + '@' + match[2].lower()


def policy_mode(policy, extra=()):
    if not isinstance(policy, dict):
        raise ValueError('每條規則都須指定一種撥號方式')
    fields = set(policy) - set(extra)
    if fields == {'call_mode'} and policy['call_mode'] in ('off', 'immediate', 'ai'):
        return policy['call_mode']
    if fields & {'unread', 'ai', 'immediate'}:
        raise ValueError('偵測到舊版撥號規則欄位（unread／ai／immediate），與目前版本不相容')
    raise ValueError('每條規則只能選一種撥號方式')


def timing_overrides(data):
    result = {}
    for field, (minimum, maximum, error) in TIMING_LIMITS.items():
        if field in data:
            value = data[field]
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(error)
            result[field] = value
    return result


def call_policy(policy, extra=()):
    result = {'call_mode': policy_mode(policy, ('keywords_enabled', 'keywords', *extra))}
    if 'keywords_enabled' not in policy and 'keywords' not in policy:
        return result
    enabled = policy.get('keywords_enabled', False)
    words = policy.get('keywords', [])
    if type(enabled) is not bool or not isinstance(words, list) or len(words) > MAX_KEYWORDS:
        raise ValueError('關鍵字設定格式錯誤，或超過 100 組')
    if any(not isinstance(word, str) or not 1 <= len(word.strip()) <= MAX_KEYWORD_LENGTH
           or any(ch in word for ch in '\r\n\x00') for word in words):
        raise ValueError('每行關鍵字條件須為 1 至 100 個字，且不可換行')
    if enabled and not words:
        raise ValueError('開啟關鍵字過濾時，請至少輸入一個關鍵字或布林條件')
    cleaned = list(dict.fromkeys(word.strip() for word in words))
    for expression in cleaned:
        validate_expression(expression)
    return result | {'keywords_enabled': enabled, 'keywords': cleaned}


def timed_policy(policy, extra=()):
    return call_policy(policy, (*TIMING_LIMITS, *extra)) | timing_overrides(policy)


def group_profile(profile, extra=()):
    result = call_policy(profile, ('members', 'group_enabled', 'members_enabled', *extra))
    members = profile.get('members', {})
    if not isinstance(members, dict) or len(members) > MAX_NAMES:
        raise ValueError('每個群組時段最多設定 32 位傳訊者')
    result['group_enabled'] = profile.get('group_enabled', result['call_mode'] != 'off'
                                          or result.get('keywords_enabled', False))
    result['members_enabled'] = profile.get('members_enabled', bool(members))
    if any(type(result[key]) is not bool for key in ('group_enabled', 'members_enabled')):
        raise ValueError('群組通知範圍的開關格式錯誤')
    result['members'] = {}
    for name, rule in members.items():
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 160 or '\x00' in name:
            raise ValueError('請填寫群組傳訊者的完整顯示名稱')
        name = name.strip()
        if name in result['members']:
            raise ValueError('同一時段的群組傳訊者不可重複')
        member = timed_policy(rule, ('prompt',))
        prompt = rule.get('prompt', '')
        if not isinstance(prompt, str) or len(prompt) > MAX_PROMPT or '\x00' in prompt:
            raise ValueError('個別提示詞最多 3000 字')
        result['members'][name] = member | {'prompt': prompt.strip()}
    return result


def group_policy(policy):
    result = group_profile(policy, ('schedule', *TIMING_LIMITS)) | timing_overrides(policy)
    schedule = policy.get('schedule')
    if schedule is not None:
        window = group_profile(schedule, ('start', 'end'))
        start, end = schedule.get('start'), schedule.get('end')
        if (not all(isinstance(value, str) and SCHEDULE_TIME.fullmatch(value) for value in (start, end))
                or start == end):
            raise ValueError('排程時段須填兩個不同的時間，格式為 HH:MM')
        result['schedule'] = window | {'start': start, 'end': end}
    return result


def validate(data):
    if not isinstance(data, dict) or set(data) - DEFAULTS.keys():
        raise ValueError('有無法辨識或不相容的提醒設定欄位')
    result = fresh_defaults() | data
    version = result['format_version']
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError(f'設定檔版本不相容（需要第 {FORMAT_VERSION} 版，收到 {version!r}）')
    for field in ('enabled', 'ai_enabled'):
        if type(result[field]) is not bool:
            raise ValueError('設定開關格式錯誤')
    for list_field, prompt_field in [('senders', 'sender_prompts'), ('groups', 'group_prompts')]:
        names = result[list_field]
        if (not isinstance(names, list) or len(names) > MAX_NAMES
                or any(not isinstance(n, str) or not 1 <= len(n.strip()) <= 160 or '\x00' in n for n in names)):
            raise ValueError('請填寫完整 LINE 顯示名稱，人員和群組各最多 32 個')
        result[list_field] = list(dict.fromkeys(name.strip() for name in names))
        prompts = result[prompt_field]
        if not isinstance(prompts, dict) or set(prompts) - set(result[list_field]):
            raise ValueError('個別提示詞必須對應已設定的 LINE 人員或群組')
        if any(not isinstance(p, str) or len(p) > MAX_PROMPT or '\x00' in p for p in prompts.values()):
            raise ValueError('個別提示詞最多 3000 字')
        result[prompt_field] = {name: prompt.strip() for name, prompt in prompts.items() if prompt.strip()}
    for field, names, parse in [('sender_policies', result['senders'], timed_policy),
                                ('group_policies', result['groups'], group_policy)]:
        policies = result[field]
        if not isinstance(policies, dict) or set(policies) - set(names):
            raise ValueError('提醒規則必須對應已設定的 LINE 人員或群組')
        fallback = {'call_mode': 'ai' if result['ai_enabled'] else 'immediate'}
        result[field] = {name: parse(policies.get(name, fallback)) for name in names}
    for field, limit in [('phone_name', 120), ('phone_sip', 240), ('desktop_sip', 240),
                         ('ai_model', 80), ('ai_rule', MAX_PROMPT), ('ai_system_prompt', MAX_PROMPT)]:
        value = result[field]
        if not isinstance(value, str) or len(value) > limit or '\x00' in value:
            raise ValueError('提醒設定內容過長或格式錯誤')
        result[field] = value.strip()
    if result['ai_model'] in RETIRED_AI_MODELS:
        raise ValueError(f'模型「{result["ai_model"]}」為舊版退役設定，與目前版本不相容')
    if result['ai_model'] != DEFAULT_AI_MODEL:
        for field in DEFAULT_AI_PRICES:
            result[field] = data.get(field, 0)
    if result['phone_sip']:
        result['phone_sip'] = sip_address(result['phone_sip'])
    if result['desktop_sip']:
        result['desktop_sip'] = sip_address(result['desktop_sip'])
        if result['desktop_sip'] == result['phone_sip']:
            raise ValueError('手機和桌面請填寫兩個不同的 SIP 帳號')
    timing_overrides(result)
    for field in ('input_price', 'output_price', 'monthly_budget'):
        value = result[field]
        if (type(value) not in (float, int) or not 0 <= value <= 100000
                or Decimal(str(value)).normalize().as_tuple().exponent < -6):
            raise ValueError('金額請填 0 至 100000 美元，最多六位小數')
    if result['ai_model'] == DEFAULT_AI_MODEL and all(result[field] == 0 for field in DEFAULT_AI_PRICES):
        result.update(DEFAULT_AI_PRICES)
    if result['monthly_budget'] and not (result['input_price'] and result['output_price']):
        raise ValueError('啟用預算前請填寫輸入與輸出 token 單價')
    cooldown = result['cooldown_seconds']
    if type(cooldown) is not int or not 5 <= cooldown <= 3600:
        raise ValueError('撥號冷靜期須為 5 至 3600 秒')
    lookback = result['lookback_minutes']
    if type(lookback) is not int or not 1 <= lookback <= 60:
        raise ValueError('訊息回溯時間須為 1 至 60 分鐘的整數')
    if result['enabled'] and not ((result['senders'] or result['groups']) and result['phone_sip']):
        raise ValueError('開啟前請至少指定一位 LINE 人員或一個群組，並填寫手機 SIP 位址')
    if result['ai_enabled'] and not result['ai_model']:
        raise ValueError('啟用 AI 時請填寫模型')
    return result


def validate_file(data):
    if not isinstance(data, dict):
        raise ValueError('設定檔格式不相容（內容須為 JSON 物件）')
    if 'format_version' not in data:
        raise ValueError(f'此為舊版設定檔（缺少版本標記 format_version={FORMAT_VERSION}，舊版關鍵字與規則已不相容）')
    version = data['format_version']
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError(f'設定檔版本不相容（檔案版本為 {version!r}，目前程式需要第 {FORMAT_VERSION} 版）')
    return validate(data)


def read_default_rule(path, fallback=DEFAULT_AI_RULE):
    try:
        return path.read_text(encoding='utf-8').strip() or fallback
    except FileNotFoundError:
        return fallback


def read_json_file(path):
    if path.is_symlink():
        raise ValueError('設定檔不可為符號連結')
    size = path.stat().st_size
    if size > MAX_PROFILE_BYTES:
        raise ValueError('設定檔超過 1 MiB 上限')
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('設定檔 JSON 損毀或格式錯誤') from None


def load(path):
    try:
        data = read_json_file(path)
    except FileNotFoundError:
        return fresh_defaults()
    return validate_file(data)


def destination_status(value):
    if isinstance(value, str) and not value.strip():
        return 'missing'
    try:
        sip_address(value)
    except (ValueError, AttributeError, TypeError):
        return 'invalid'
    return 'configured'


def load_for_startup(path):
    try:
        data = read_json_file(path)
    except FileNotFoundError:
        return fresh_defaults(), 'missing', False, None
    except (OSError, ValueError) as error:
        return fresh_defaults(), 'missing', True, str(error)
    if not isinstance(data, dict):
        return fresh_defaults(), 'missing', True, '設定檔格式不相容（內容須為 JSON 物件）'
    if 'format_version' not in data or type(data['format_version']) is not int or data['format_version'] != FORMAT_VERSION:
        try:
            validate_file(data)
        except ValueError as error:
            return fresh_defaults(), 'missing', True, str(error)
    candidate = data.copy()
    destination = destination_status(candidate.get('phone_sip', ''))
    needs_save = destination == 'invalid'
    if needs_save:
        candidate['phone_sip'] = ''
    if candidate.get('enabled') is True and (destination != 'configured'
                                             or not (candidate.get('senders') or candidate.get('groups'))):
        candidate['enabled'] = False
        needs_save = True
    try:
        settings = validate_file(candidate)
    except ValueError as error:
        return fresh_defaults(), 'missing', True, str(error)
    prices_changed = any(field in candidate and candidate[field] != settings[field] for field in DEFAULT_AI_PRICES)
    rules_changed = any(
        candidate.get(field, {}) != settings[field] for field in ('sender_policies', 'group_policies'))
    return settings, destination, needs_save or prices_changed or rules_changed, None


def save(path, settings):
    result = validate(settings)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    write_json(path, result)
    return result


def profiles_directory(settings_path):
    directory = settings_path.parent / PROFILES_FOLDER_NAME
    if directory.is_symlink():
        raise ValueError('設定方案資料夾不可為符號連結')
    return directory


def validate_profile_name(name):
    if not isinstance(name, str):
        raise ValueError('請輸入設定方案名稱')
    cleaned = name.strip()
    if cleaned.lower().endswith('.json'):
        cleaned = cleaned[:-5].strip()
    if not 1 <= len(cleaned) <= MAX_PROFILE_NAME:
        raise ValueError(f'設定方案名稱須為 1 至 {MAX_PROFILE_NAME} 個字')
    if cleaned.startswith('.') or '..' in cleaned or any(ch in FORBIDDEN_PROFILE_CHARS for ch in cleaned):
        raise ValueError('設定方案名稱不可包含路徑斜線、控制字元或以點開頭')
    return cleaned


def _profile_path(settings_path, name):
    directory = profiles_directory(settings_path)
    cleaned = validate_profile_name(name)
    target = directory / f'{cleaned}.json'
    if target.is_symlink():
        raise ValueError('設定方案檔案不可為符號連結')
    base = directory.resolve()
    if target.resolve().parent != base:
        raise ValueError('設定方案路徑無效')
    return directory, cleaned, target


def inspect_profile_file(path):
    try:
        data = read_json_file(path)
        validate_file(data)
        return True, ''
    except (OSError, ValueError) as error:
        return False, str(error)


def list_profiles(settings_path):
    directory = profiles_directory(settings_path)
    if not directory.is_dir():
        return []
    entries = []
    for item in sorted(directory.iterdir(), key=lambda p: p.name.casefold()):
        if item.name.startswith('.') or item.suffix.lower() != '.json':
            continue
        if item.is_symlink() or not item.is_file():
            continue
        name = item.stem
        compatible, reason = inspect_profile_file(item)
        entries.append({'name': name, 'compatible': compatible, 'reason': reason})
    return entries


def save_profile(settings_path, name, settings, *, overwrite=False):
    directory, cleaned, target = _profile_path(settings_path, name)
    validated = validate(settings)
    exists = target.exists()
    if exists and not overwrite:
        raise ValueError(f'設定方案「{cleaned}」已存在')
    if not exists and directory.is_dir():
        existing = [p for p in directory.iterdir() if not p.name.startswith('.') and p.suffix.lower() == '.json']
        if len(existing) >= MAX_PROFILES:
            raise ValueError(f'最多只能儲存 {MAX_PROFILES} 組設定方案，請先刪除不用的方案')
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    write_json(target, validated)
    return cleaned, validated


def load_profile(settings_path, name):
    _, cleaned, target = _profile_path(settings_path, name)
    if not target.is_file():
        raise ValueError(f'找不到設定方案「{cleaned}」')
    try:
        data = read_json_file(target)
        return validate_file(data)
    except ValueError as error:
        raise ValueError(f'設定方案「{cleaned}」與目前版本不相容：{error}') from None


def delete_profile(settings_path, name):
    _, cleaned, target = _profile_path(settings_path, name)
    if not target.is_file():
        raise ValueError(f'找不到設定方案「{cleaned}」')
    target.unlink()
    return cleaned
