# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Local Linphone checks that do not open the app or place a call."""
import os
import sys

from .linphone_install import (MAC_BUNDLE_ID, MAC_ROOTS, desktop_config, find_bundle,
                               windows_executable, windows_sdk_root)

APP_LABELS = {'installed': '已安裝', 'missing': '找不到 Linphone', 'unverified': '請在電腦上確認 Linphone 是否安裝'}
DESTINATION_LABELS = {'configured': '已設定手機 SIP 位址', 'missing': '尚未設定手機 SIP 位址',
                      'invalid': '已存的手機 SIP 位址格式有誤'}
DATABASE_LABELS = {'ready': '可讀取', 'found': '已找到，等候讀取', 'unavailable': '找不到或無法讀取'}
MEDIA_LABELS = {'none': '未加密', 'srtp': 'SRTP', 'zrtp': 'ZRTP', 'dtls': 'DTLS-SRTP'}


def mac_application(roots):
    bundle, version = find_bundle(roots)
    return {'status': 'installed' if bundle else 'missing', 'version': version}


def desktop_media(path):
    values = {}
    in_sip = False
    try:
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                line = line.strip()
                if line.startswith('['):
                    if in_sip:
                        break
                    in_sip = line.casefold() == '[sip]'
                elif in_sip:
                    key, _, value = line.partition('=')
                    if key.strip() in ('media_encryption', 'media_encryption_mandatory'):
                        values[key.strip()] = value.strip().strip('"').lower()
    except (OSError, ValueError):
        values.clear()
    encryption = values.get('media_encryption')
    return {'encryption': encryption if encryption in MEDIA_LABELS else 'unknown',
            'mandatory': {'1': True, '0': False}.get(values.get('media_encryption_mandatory'))}


def inspect(destination, has_rules, db_path, control='starting'):
    sdk = {}
    if sys.platform == 'darwin':
        app = mac_application(MAC_ROOTS)
        media = desktop_media(desktop_config())
    elif sys.platform == 'win32':
        app = {'status': 'installed' if windows_executable() else 'missing', 'version': ''}
        config = desktop_config()
        media = desktop_media(config)
        try:
            windows_sdk_root()
            sdk['windows_sdk'] = 'found' if config.is_file() else 'missing_profile'
        except (OSError, RuntimeError):
            sdk['windows_sdk'] = 'missing'
    else:
        app = {'status': 'unverified', 'version': ''}
        media = {'encryption': 'unknown', 'mandatory': None}
    if control == 'starting':
        try:
            control = 'found' if db_path.is_file() and os.access(db_path, os.R_OK) else 'unavailable'
        except OSError:
            control = 'unavailable'
    return {'app': app, 'destination': destination, 'has_rules': has_rules,
            'automatic_dial': 'srtp' if sys.platform in ('darwin', 'win32') else 'uri',
            'database': control, 'media': media, **sdk}


def startup_lines(report):
    if report.get('incompatible_warning'):
        yield f'提醒設定檔：不相容，已先暫停電話提醒（{report["incompatible_warning"]}）'
    app = report['app']
    version = f' {app["version"]}' if app['version'] else ''
    yield f'Linphone 桌面版：{APP_LABELS[app["status"]]}{version}'
    yield f'撥打對象：{DESTINATION_LABELS[report["destination"]]}'
    yield '通知條件：' + ('已指定 LINE 人員或群組' if report['has_rules'] else '尚未指定 LINE 人員或群組')
    yield f'Linphone 訊息庫：{DATABASE_LABELS[report["database"]]}'
    if report.get('windows_sdk') == 'missing':
        yield '找不到完整的 Linphone SDK。請在 Program Files 安裝與 Python 位元相符的官方桌面版。收件匣仍可使用。'
    elif report.get('windows_sdk') == 'missing_profile':
        yield '找不到 Linphone 帳號設定，請先登入桌面版才能自動撥號及回覆指令。'
    elif report['automatic_dial'] == 'srtp':
        yield '自動撥號使用 Linphone SDK，強制 SRTP。手機遙控僅回覆一對一加密私訊。'
