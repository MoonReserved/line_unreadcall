# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Build the portable archive from the reviewed list of public files."""
import argparse
import os
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
FILES = {
    '': ['.gitattributes', '.gitignore', 'LICENSE', 'README.md', 'agent.md', '一鍵啟動_for_MAC.command', '一鍵啟動_for_WINDOWS.cmd'],
    '設定': ['README.md', 'reminder_settings.example.json', 'machine.example.json', '共用預設審核提示詞.txt'],
    '工具': ['執行測試.command', 'Windows啟動.cmd'],
    '工具/移機': ['建立移機包.py'],
    '工具/診斷': ['檢查通知筆數.command', '檢查連線.command', '純文字擷取.command'],
    '程式': ['啟動.py'],
    '程式/line_unreadcall': ['__init__.py', 'dashboard.py', 'legacy_layout.py', 'machine.py', 'paths.py',
                      'private_files.py', 'reminder_history.py', 'review_api.py'],
    '程式/line_unreadcall/alerts': ['__init__.py', 'ai_review.py', 'keychain.py', 'keyword_logic.py', 'usage.py',
                             'linphone_adapter.py', 'linphone_call.py', 'linphone_diagnostics.py',
                             'linphone_install.py', 'linphone_reply.py', 'linphone_sdk.py', 'reminder_config.py',
                             'reminders.py', 'windows_vault.py'],
    '程式/line_unreadcall/notifications': ['__init__.py', 'capture_notifications.py', 'iphone_notifications.py',
                                    'line_watch.py', 'notification_source.py', 'source_sqlite.py',
                                    'windows_notifications.py'],
    '程式/line_unreadcall/web': ['dashboard.html', 'dashboard.css', 'dashboard.js', 'openapi.json',
                              'line-windows-notifications.png'],
    '測試': ['test_iphone_notifications.py', 'test_legacy_layout.py', 'test_line_watch.py',
             'test_linphone_diagnostics.py', 'test_linphone_reply.py', 'test_reminders.py',
             'test_review_api.py', 'test_usage_portability.py', 'test_windows.py'],
}


def build(destination):
    destination = destination.resolve()
    if destination.suffix.lower() != '.zip':
        raise ValueError('移機包檔名須以 .zip 結尾')
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        with ZipFile(temp, 'w', compression=ZIP_DEFLATED) as archive:
            for directory, names in FILES.items():
                for name in names:
                    relative = Path(directory) / name
                    source = ROOT / relative
                    if source.resolve() != source or not source.is_file():
                        raise ValueError(f'封裝來源必須是專案內的一般檔案：{relative}')
                    entry = Path(ROOT.name) / relative
                    if source.suffix == '.command':
                        # Preserve executable Mac launchers even when building from Windows.
                        info = ZipInfo.from_file(source, entry)
                        info.create_system = 3
                        info.external_attr = 0o100755 << 16
                        archive.writestr(info, source.read_bytes().replace(b'\r\n', b'\n'), ZIP_DEFLATED)
                    else:
                        archive.write(source, entry)
        with ZipFile(temp) as archive:
            if archive.testzip() is not None:
                raise ValueError('移機包完整性檢查失敗')
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path(__file__).with_name('line_unreadcall_portable.zip'))
    build(parser.parse_args().output)
