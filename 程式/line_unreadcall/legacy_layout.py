# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Move files still used by the flat-layout version after it has stopped."""
import subprocess
import sys

from .paths import ARCHIVE_FILE, DATA_DIR, DIAGNOSTICS_DIR, LOCAL_API_TOKEN, ROOT, SETTINGS_FILE

DATABASE_NAMES = tuple(
    'notification_messages.sqlite3' + suffix for suffix in ('', '-wal', '-shm', '-journal')
)
LEGACY_FILES = {
    **{name: ARCHIVE_FILE.parent / name for name in DATABASE_NAMES},
    'reminder_settings.json': SETTINGS_FILE,
    'local-api.token': LOCAL_API_TOKEN,
    'notification_sources.json': DIAGNOSTICS_DIR / 'notification_sources.json',
    'notification_counts.json': DIAGNOSTICS_DIR / 'notification_counts.json',
    **{name: DATA_DIR / '舊版備份' / name
       for name in ('dashboard.html', 'dashboard.js', 'dashboard.css', 'openapi.json')},
}


def exists(path):
    return path.exists() or path.is_symlink()


def needs_migration():
    return any(exists(ROOT / name) for name in LEGACY_FILES)


def ensure_database_closed(files):
    if not files:
        return
    if sys.platform != 'darwin':
        raise RuntimeError('請先在舊 Mac 關閉舊版收件匣並完成搬移，再使用這份資料。')
    try:
        result = subprocess.run(['/usr/sbin/lsof', '-t', *(str(path) for path in files)],
                                capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError('暫時無法確認舊版資料庫已關閉。') from None
    if result.stdout.strip():
        raise RuntimeError('舊版仍在使用通知資料庫。請在原本的終端機按 Control-C，再重新啟動。')
    if result.returncode not in (0, 1) or result.stderr.strip():
        raise RuntimeError('暫時無法確認舊版資料庫已關閉。')


def migrate():
    pairs = [(ROOT / name, ROOT / target) for name, target in LEGACY_FILES.items() if exists(ROOT / name)]
    if not pairs:
        return
    ensure_database_closed([source for source, _ in pairs if source.name in DATABASE_NAMES])
    for source, target in pairs:
        if source.is_symlink() or not source.is_file() or exists(target):
            raise RuntimeError(f'整理舊版時發現檔案衝突：{source.name}。請先確認兩份檔案。')
    for source, target in pairs:
        target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        source.rename(target)
    print('舊版設定、通知與診斷已搬到新資料夾。', flush=True)
