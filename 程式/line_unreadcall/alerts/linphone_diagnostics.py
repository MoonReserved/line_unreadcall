# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Local Linphone checks that do not open the app or place a call."""
import os
import sys

from ..machine import windows_local
from .linphone_install import MAC_BUNDLE_ID, MAC_CONFIG, MAC_ROOTS, find_bundle, windows_executable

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
    if sys.platform == 'darwin':
        app = mac_application(MAC_ROOTS)
        media = desktop_media(MAC_CONFIG)
    elif sys.platform == 'win32':
        app = {'status': 'installed' if windows_executable() else 'missing', 'version': ''}
        media = desktop_media(windows_local() / 'linphone/linphonerc')
    else:
        app = {'status': 'unverified', 'version': ''}
        media = {'encryption': 'unknown', 'mandatory': None}
    if control == 'starting':
        try:
            control = 'found' if db_path.is_file() and os.access(db_path, os.R_OK) else 'unavailable'
        except OSError:
            control = 'unavailable'
    return {'app': app, 'destination': destination, 'has_rules': has_rules,
            'automatic_dial': 'srtp' if sys.platform == 'darwin' else 'uri',
            'database': control, 'media': media}


def startup_lines(report):
    if report.get('incompatible_warning'):
        yield f'提醒設定檔：不相容，已先暫停電話提醒（{report["incompatible_warning"]}）'
    app = report['app']
    version = f' {app["version"]}' if app['version'] else ''
    yield f'Linphone 桌面版：{APP_LABELS[app["status"]]}{version}'
    yield f'撥打對象：{DESTINATION_LABELS[report["destination"]]}'
    yield '通知條件：' + ('已指定 LINE 人員或群組' if report['has_rules'] else '尚未指定 LINE 人員或群組')
    yield f'Linphone 訊息庫：{DATABASE_LABELS[report["database"]]}'
    if report['automatic_dial'] == 'srtp':
        yield 'Mac 自動撥號：使用 Linphone SDK，強制 SRTP'
    elif sys.platform == 'win32':
        if app['status'] == 'missing':
            yield '電話提醒無法撥號。請將官方 Linphone 安裝在 Program Files 並登入，收件匣仍可使用。'
        else:
            yield 'Windows 撥號：交給桌面 Linphone。請確認已登入，並在桌面版設定通話加密。'
