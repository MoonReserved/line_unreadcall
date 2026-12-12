# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""SQLite readers for live databases owned by another application."""
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

SIDECARS = ('-wal', '-journal')


def open_readonly(path):
    path = path.expanduser().resolve(strict=True)
    try:
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=3)
    except sqlite3.OperationalError:
        # Show the original permissions error if SQLite reported CANTOPEN.
        with path.open('rb'):
            pass
        raise
    db.execute('PRAGMA query_only=ON')
    db.execute('PRAGMA trusted_schema=OFF')
    return db


def source_version(path):
    def signature(candidate):
        stat = candidate.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    result = {path: signature(path)}
    for suffix in SIDECARS:
        companion = path.with_name(path.name + suffix)
        try:
            result[companion] = signature(companion)
        except FileNotFoundError:
            pass
    return result


@contextmanager
def snapshot(path, expected=None):
    # SQLite creates or updates shared-memory files even on some read-only connections.
    # Open only private copies with SQLite. Open every original file with O_RDONLY.
    version = source_version(path) if expected is None else expected
    with tempfile.TemporaryDirectory(prefix='line_unreadcall_db_') as folder:
        scratch = Path(folder)
        for original in version:
            with original.open('rb') as source, (scratch / original.name).open('wb') as target:
                shutil.copyfileobj(source, target)
        if source_version(path) != version:
            raise RuntimeError('來源資料庫正在更新，將重新讀取')
        with closing(open_readonly(scratch / path.name)) as db:
            yield db
