#!/usr/bin/env python3
# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Start the local dashboard from any working directory."""
import sys

if sys.version_info < (3, 9):
    raise SystemExit('需要 Python 3.9 或更新版本。請更新後再啟動。')

from line_unreadcall.dashboard import main

if __name__ == '__main__':
    raise SystemExit(main())
