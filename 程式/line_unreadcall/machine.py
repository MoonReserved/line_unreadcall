# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Resolve machine-specific, read-only input paths independently of reminder rules."""
import json
import os
from pathlib import Path, PureWindowsPath

SOURCE_FIELDS = ('db', 'mirror_dir', 'notification_feed', 'linphone_db')


def windows_local():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local')


def windows_notifications_db():
    return windows_local() / 'Microsoft/Windows/Notifications/wpndatabase.db'


def read_sources(path):
    try:
        content = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return {}
    data = json.loads(content)
    if not isinstance(data, dict) or set(data) - set(SOURCE_FIELDS):
        raise ValueError('本機路徑設定含未知欄位')
    sources = {}
    for field, raw in data.items():
        if not isinstance(raw, str) or '\x00' in raw:
            raise ValueError('通知來源路徑必須是文字')
        raw = raw.strip()
        if raw:
            source = Path(raw).expanduser()
            if source.anchor or PureWindowsPath(raw).anchor:
                raise ValueError('通知來源請使用相對於本機設定檔的路徑')
            sources[field] = (path.parent / source).resolve()
    return sources
