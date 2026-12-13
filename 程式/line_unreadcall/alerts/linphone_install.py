# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Locate installed desktop SDKs without searching the working directory or PATH."""
import ctypes
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

from ..machine import windows_local

MAC_BUNDLE_ID = 'com.belledonnecommunications.linphone'
MAC_CONFIG = Path.home() / 'Library/Preferences/linphone/linphonerc'
MAC_ROOTS = (Path('/Applications'), Path.home() / 'Applications')
SIGNATURE = ('anchor apple generic and identifier "com.belledonnecommunications.linphone" '
             'and certificate leaf[subject.OU] = "Z2V957B3D6"')


def desktop_config():
    return windows_local() / 'linphone/linphonerc' if sys.platform == 'win32' else MAC_CONFIG


def windows_program_files():
    # Ask Windows for the native Program Files folder. Environment variables
    # must not redirect a worker handling SIP credentials to arbitrary DLLs.
    shell = ctypes.WinDLL('shell32.dll', winmode=0x800)
    get_folder = shell.SHGetFolderPathW
    get_folder.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p]
    get_folder.restype = ctypes.c_long
    path = ctypes.create_unicode_buffer(260)
    if get_folder(None, 0x0026, None, 0, path) == 0:  # CSIDL_PROGRAM_FILES
        return Path(path.value)
    raise FileNotFoundError('找不到 Windows Program Files')


def windows_executable():
    try:
        root = windows_program_files()
        binary = root / 'Linphone/bin/linphone.exe'
        if root.is_absolute() and binary.is_file() and binary.resolve(strict=True) == binary:
            return binary
    except (OSError, RuntimeError):
        pass
    return None


def windows_sdk_root():
    executable = windows_executable()
    if not executable:
        raise FileNotFoundError('請在 Program Files 安裝與 Python 位元相符的 Linphone 桌面版')
    root = executable.parents[1]
    for name in ('bin/liblinphone.dll', 'bin/bctoolbox.dll', 'share/linphone/rootca.pem',
                 'lib/mediastreamer/plugins/libmswasapi.dll'):
        path = root / name
        if not path.is_file() or path.resolve(strict=True) != path:
            raise FileNotFoundError('Linphone SDK 檔案不完整或路徑無效')
    return root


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
