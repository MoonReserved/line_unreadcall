# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Project-relative defaults and the root used to locate them at runtime."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM_DIR = Path('程式')
SETTINGS_FILE = Path('設定') / 'reminder_settings.json'
DEFAULT_PROMPT_FILE = SETTINGS_FILE.with_name('共用預設審核提示詞.txt')
LEGACY_PROMPT_FILE = SETTINGS_FILE.with_name('預設審核提示詞.txt')
DATA_DIR = Path('資料')
ARCHIVE_FILE = DATA_DIR / '收件匣' / 'notification_messages.sqlite3'
DIAGNOSTICS_DIR = DATA_DIR / '診斷'
SOURCE_REPORT = DIAGNOSTICS_DIR / 'notification_sources.json'
LOCAL_API_TOKEN = DATA_DIR / '憑證' / 'local-api.token'
WEB_DIR = PROGRAM_DIR / 'line_unreadcall' / 'web'
