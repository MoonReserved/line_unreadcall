# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Locate desktop clients and verify the Mac SDK before loading it."""
import os
import plistlib
import re
import subprocess
from pathlib import Path

MAC_BUNDLE_ID = 'com.belledonnecommunications.linphone'
MAC_CONFIG = Path.home() / 'Library/Preferences/linphone/linphonerc'
MAC_ROOTS = (Path('/Applications'), Path.home() / 'Applications')
SIGNATURE = ('anchor apple generic and identifier "com.belledonnecommunications.linphone" '
             'and certificate leaf[subject.OU] = "Z2V957B3D6"')


def windows_executable():
    """Do not search PATH or execute a user-defined URI handler."""
    for variable in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)'):
        root = Path(os.environ.get(variable, ''))
        if not root.is_absolute():
            continue
        binary = root / 'Linphone/bin/linphone.exe'
        try:
            if binary.is_file() and binary.resolve(strict=True) == binary:
                return binary
        except (OSError, RuntimeError):
            continue
    return None


def find_bundle(roots):
    for root in roots:
        for bundle in sorted(root.glob('Linphone*.app')):
            try:
                with (bundle / 'Contents/Info.plist').open('rb') as stream:
                    info = plistlib.load(stream)
            except (OSError, ValueError, plistlib.InvalidFileException):
                continue
            if not isinstance(info, dict) or info.get('CFBundleIdentifier') != MAC_BUNDLE_ID:
                continue
            executable = info.get('CFBundleExecutable')
            if not isinstance(executable, str) or Path(executable).name != executable:
                continue
            binary = bundle / 'Contents/MacOS' / executable
            if binary.is_file() and os.access(binary, os.X_OK):
                version = info.get('CFBundleShortVersionString', '')
                safe_version = version if isinstance(version, str) and re.fullmatch(r'[0-9A-Za-z.+_-]{1,60}', version) else ''
                return bundle, safe_version
    return None, ''


def verified_frameworks():
    bundle, _ = find_bundle(MAC_ROOTS)
    if bundle is None:
        raise FileNotFoundError('找不到 Linphone')
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '-R=' + SIGNATURE, str(bundle)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=15)
    return bundle / 'Contents/Frameworks'
