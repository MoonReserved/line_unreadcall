#!/usr/bin/env python3
# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""LINE 與訊息的本機收件匣與電話提醒。"""
import argparse
import errno
import hmac
import json
import os
import secrets
import sqlite3
import sys
import tempfile
import threading
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__, legacy_layout, machine
from . import review_api as review
from .alerts import linphone_diagnostics, reminder_config
from .alerts.keychain import Keychain, VaultError
from .alerts.windows_vault import WindowsVault
from .notifications.capture_notifications import prepare_archive, protect_inputs
from .paths import (ARCHIVE_FILE, DEFAULT_PROMPT_FILE, LOCAL_API_TOKEN, ROOT,
                    SETTINGS_FILE, SOURCE_REPORT, WEB_DIR)
from .notifications.iphone_notifications import DEFAULT_MIRROR
from .notifications.line_watch import DEFAULT_DB
from .alerts.linphone_install import desktop_config
from .alerts.linphone_adapter import Linphone, default_db
from .notifications.notification_source import FileNotifications, MacNotifications, supervise
from .notifications.windows_notifications import WindowsNotifications
from .alerts.reminders import Reminders

STATIC = {'/': (WEB_DIR / 'dashboard.html', 'text/html; charset=utf-8'),
          '/app.js': (WEB_DIR / 'dashboard.js', 'text/javascript; charset=utf-8'),
          '/style.css': (WEB_DIR / 'dashboard.css', 'text/css; charset=utf-8'),
          '/line-windows-notifications.png': (WEB_DIR / 'line-windows-notifications.png', 'image/png'),
          '/openapi.json': (WEB_DIR / 'openapi.json', 'application/json; charset=utf-8'),
          '/LICENSE': (Path('LICENSE'), 'text/plain; charset=utf-8')}


def local_key(path):
    try:
        with path.open('r', encoding='ascii') as f:
            key = f.read().strip()
    except FileNotFoundError:
        key = secrets.token_urlsafe(32)
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
            f.write(key + '\n')
            tmp = Path(f.name)
        try:
            if os.name == 'nt':
                # Windows rename is exclusive and also works on volumes without hard links.
                os.rename(tmp, path)
            else:
                os.link(tmp, path)
        except FileExistsError:
            return local_key(path)
        finally:
            tmp.unlink(missing_ok=True)
    if len(key) < 32:
        raise ValueError('API 金鑰檔格式錯誤')
    return key


def equals(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


def startup_diagnostics(settings_path, linphone_db):
    legacy = ROOT / SETTINGS_FILE.name
    if (not settings_path.exists() and settings_path.resolve() == (ROOT / SETTINGS_FILE).resolve()
            and legacy.is_file()):
        settings_path = legacy
    settings, destination, _, incompatible = reminder_config.load_for_startup(settings_path)
    return linphone_diagnostics.inspect(destination, bool(settings['senders'] or settings['groups']),
                                        linphone_db) | {'incompatible_warning': incompatible}


class Handler(BaseHTTPRequestHandler):
    server_version = f'line_unreadcall/{__version__}'
    timeout = 10

    def log_message(self, *args):
        pass

    def reply(self, status, body=None, mime='application/json; charset=utf-8'):
        if body is None:
            payload = b''
        elif isinstance(body, bytes):
            payload = body
        else:
            payload = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def handle_route(self):
        host = self.headers.get('Host', '')
        actual_port = self.server.server_address[1]
        if host not in (f'127.0.0.1:{actual_port}', f'localhost:{actual_port}'):
            raise review.APIError(403, '僅允許本機位址')
        if self.headers.get('Origin') not in (None, 'http://' + host):
            raise review.APIError(403, '不接受跨來源請求')
        route = urlsplit(self.path)
        if self.command == 'GET' and route.path in STATIC:
            file, mime = STATIC[route.path]
            return self.reply(200, (ROOT / file).read_bytes(), mime)
        if not route.path.startswith('/api/v1/'):
            raise review.APIError(404, '找不到此路徑')
        auth = self.headers.get('Authorization', '')
        key = auth[7:] if auth.startswith('Bearer ') else ''
        gui = equals(key, self.server.ui_key)
        if not (gui or equals(key, self.server.api_key)):
            raise review.APIError(401, '需要有效的 Bearer 金鑰')
        route_key = self.command, route.path
        if route.path.startswith('/api/v1/reminders/') and not gui:
            raise review.APIError(403, '提醒設定需要從啟動檔開啟的使用者網頁')
        reminders = getattr(self.server, 'reminders', None)
        if route.path.startswith('/api/v1/reminders/') and reminders is None:
            raise review.APIError(403, '唯讀模式無法使用提醒設定')
        settings_routes = (
            '/api/v1/reminders/settings',
            '/api/v1/reminders/settings/preview',
            '/api/v1/reminders/settings/reset',
            '/api/v1/reminders/profiles',
        )
        if self.command == 'POST':
            if route.path not in {*settings_routes, '/api/v1/reminders/key', '/api/v1/local-key'}:
                raise review.APIError(405, '通知和審核資料僅供讀取')
            if not gui:
                raise review.APIError(403, '需要從啟動檔開啟的使用者網頁')
            if self.headers.get_content_type() != 'application/json':
                raise review.APIError(415, '請使用 application/json')
            max_size = 1_048_576 if route.path in settings_routes else 16_384
            size = review.integer(self.headers.get('Content-Length', ''), 'Content-Length', 2, max_size)
            try:
                data = json.loads(self.rfile.read(size))
            except (UnicodeError, ValueError, RecursionError):
                raise review.APIError(400, 'JSON 格式錯誤') from None
            if not isinstance(data, dict):
                raise review.APIError(400, '請傳送 JSON 物件')
            if route_key == ('POST', '/api/v1/local-key'):
                return self.reply(200, {'token': self.server.api_key})
            try:
                if route.path == '/api/v1/reminders/settings/preview':
                    return self.reply(200, reminder_config.validate_file(data))
                if route_key == ('POST', '/api/v1/reminders/settings'):
                    reminders.change(data)
                elif route_key == ('POST', '/api/v1/reminders/settings/reset'):
                    if data:
                        raise ValueError('清空設定不接受額外欄位')
                    reminders.reset()
                elif route_key == ('POST', '/api/v1/reminders/profiles'):
                    action = data.get('action')
                    if action == 'save':
                        if set(data) - {'action', 'name', 'settings', 'overwrite'}:
                            raise ValueError('有無法辨識的設定方案欄位')
                        saved = reminders.save_profile(
                            data.get('name'), data.get('settings'), overwrite=data.get('overwrite', False))
                        return self.reply(200, reminders.owner_settings() | {'saved_profile': saved})
                    if action == 'load':
                        if set(data) != {'action', 'name'}:
                            raise ValueError('載入設定方案請指定名稱')
                        reminders.apply_profile(data.get('name'))
                    elif action == 'delete':
                        if set(data) != {'action', 'name'}:
                            raise ValueError('刪除設定方案請指定名稱')
                        reminders.delete_profile(data.get('name'))
                    else:
                        raise ValueError('未知的設定方案操作')
                else:
                    if set(data) - {'action', 'key'}:
                        raise ValueError('有無法辨識的金鑰操作欄位')
                    reminders.keys(data.get('action'), data.get('key'))
                return self.reply(200, reminders.owner_settings())
            except (ValueError, VaultError) as error:
                raise review.APIError(400, str(error)) from None
        if route_key == ('GET', '/api/v1/reminders/settings'):
            return self.reply(200, reminders.owner_settings())
        if route_key == ('GET', '/api/v1/reminders/diagnostics'):
            return self.reply(200, reminders.diagnostics())
        with review.connect(self.server.store, readonly=True) as db:
            if route_key == ('GET', '/api/v1/status'):
                result = {'capture': dict(self.server.monitor), 'owner': gui and reminders is not None}
                if result['owner']:
                    result['reminders'] = {k: v for k, v in reminders.snapshot().items() if k != 'settings'}
                    result['reminders']['usage'] = reminders.usage_status()
                result.update(review.summary(db, include_reminders=gui))
            elif route_key == ('GET', '/api/v1/notifications'):
                params = parse_qs(route.query, max_num_fields=12)
                if gui and reminders is not None:
                    reminders.finish_dial()
                result = review.inbox(db, {k: v[-1] for k, v in params.items()}, include_reminders=gui)
            else:
                raise review.APIError(404, '找不到此路徑')
        self.reply(204 if result is None else 200, result)

    def dispatch(self):
        try:
            self.handle_route()
        except review.APIError as error:
            self.reply(error.status, {'error': str(error)})
        except ValueError:
            self.reply(400, {'error': '無效的請求'})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, sqlite3.Error):
            self.reply(503, {'error': '本機資料暫時無法使用'})

    do_GET = do_POST = dispatch

    def reject_write(self):
        self.reply(405, {'error': '通知和審核資料僅供讀取'})

    do_PUT = do_PATCH = do_DELETE = reject_write


def notification_reader(args, mirror, report):
    if args.notification_feed:
        return FileNotifications(args.notification_feed)
    if sys.platform == 'win32':
        return WindowsNotifications(args.db)
    return MacNotifications(args.db, mirror, report)


def main():
    archive_file = ROOT / ARCHIVE_FILE
    settings_file = ROOT / SETTINGS_FILE
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--version', action='version', version=Handler.server_version)
    cli.add_argument('--db', type=Path)
    cli.add_argument('--output', type=Path, default=archive_file)
    cli.add_argument('--port', type=int, default=8765)
    cli.add_argument('--no-browser', action='store_true')
    cli.add_argument('--view-only', action='store_true', help='serve the archive while another process captures')
    cli.add_argument('--check', action='store_true', help='check input sources without starting or writing files')
    cli.add_argument('--mirror-dir', type=Path)
    cli.add_argument('--notification-feed', type=Path, help='portable read-only JSON snapshot')
    cli.add_argument('--linphone-db', type=Path)
    cli.add_argument('--machine-config', type=Path, help='本機來源路徑 JSON')
    cli.add_argument('--settings', type=Path, default=settings_file)
    args = cli.parse_args()
    profile = (args.machine_config or settings_file.with_name('machine.local.json')).expanduser()
    try:
        if args.machine_config and not profile.is_file():
            cli.error('找不到指定的本機來源路徑檔')
        sources = machine.read_sources(profile)
    except (OSError, ValueError, RuntimeError, RecursionError):
        cli.error('無法讀取本機來源路徑，請檢查 machine.local.json')
    if args.db is not None:
        sources.pop('notification_feed', None)
    for name in machine.SOURCE_FIELDS:
        if getattr(args, name) is None:
            setattr(args, name, sources.get(name))
    windows = sys.platform == 'win32'
    args.db = args.db or (machine.windows_notifications_db() if windows else DEFAULT_DB)
    args.linphone_db = args.linphone_db or default_db()
    for field in ('db', 'output', 'mirror_dir', 'notification_feed', 'linphone_db', 'settings'):
        path = getattr(args, field)
        if path:
            setattr(args, field, path.expanduser())
    if (not args.view_only or args.check) and sys.platform not in ('darwin', 'win32') and not args.notification_feed:
        cli.error('此作業系統請指定 --notification-feed，或使用 --view-only')
    mirror = args.mirror_dir
    if mirror is None and args.db == DEFAULT_DB:
        mirror = DEFAULT_MIRROR
    default_archive = args.output.resolve() == archive_file.resolve()
    if default_archive:
        report, token = ROOT / SOURCE_REPORT, ROOT / LOCAL_API_TOKEN
    else:
        report = args.output.parent / 'notification_sources.json'
        token = args.output.parent / 'local-api.token'
    usage_file = args.output.parent / 'ai_usage.sqlite3'
    outputs = [args.output, report, token, args.settings, usage_file]
    if windows:
        vault_path = token.with_name('openai.dpapi')
        outputs.append(vault_path)
    sources = [args.db, args.linphone_db, profile, desktop_config(), default_db(), DEFAULT_DB]
    if args.notification_feed:
        sources.append(args.notification_feed)
    stop = threading.Event()
    worker = reminders = None
    try:
        protect_inputs(sources, outputs, mirror)
        if not args.view_only or args.check:
            diagnostics = startup_diagnostics(args.settings, args.linphone_db)
        if args.check:
            with closing(Linphone(args.linphone_db)) as phone:
                phone.controls('')
            reader = notification_reader(args, mirror, None)
            with closing(prepare_archive(None)) as memory:
                events, report_state = reader.poll(memory)
            diagnostics['database'] = phone.status
            print(json.dumps({**report_state, 'line_previews': len(events),
                              'linphone': phone.status, 'dial_checks': diagnostics},
                             ensure_ascii=False))
            ready = (report_state['status'] == 'active' and phone.status == 'ready'
                     and diagnostics['app']['status'] != 'missing' and diagnostics['destination'] == 'configured'
                     and diagnostics['has_rules'] and not diagnostics.get('incompatible_warning')
                     and diagnostics.get('windows_sdk', 'found') == 'found')
            return 0 if ready else 1
        if not args.view_only:
            print('啟動檢查（在網頁的「撥號診斷」可重新檢查）', flush=True)
            if args.notification_feed:
                print('  通知來源：自訂唯讀 JSON', flush=True)
            elif windows:
                print('  通知來源：Windows 通知中心。請登入 LINE，開啟 Windows 通知與訊息預覽。', flush=True)
                if not (machine.windows_local() / 'LINE/bin/current/LINE.exe').is_file():
                    print('  預設位置找不到 LINE。請確認已安裝 Windows 版 LINE，並能在通知中心看到預覽。', flush=True)
                if not args.db.is_file():
                    print('  找不到 Windows 通知庫。請確認帳號與通知設定，或指定 --notification-feed。', flush=True)
            else:
                print('  通知來源：Mac 通知中心' + ('及 iPhone 轉送' if mirror else ''), flush=True)
            for line in linphone_diagnostics.startup_lines(diagnostics):
                print('  ' + line, flush=True)
        with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as server:
            if default_archive and legacy_layout.needs_migration():
                if args.view_only or args.settings.resolve() != settings_file.resolve():
                    raise RuntimeError('請先用預設方式啟動一次，將舊版資料搬到新位置。')
                legacy_layout.migrate()
                protect_inputs(sources, outputs, mirror)
            server.store = args.output
            token.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            server.api_key = local_key(token)
            server.ui_key = secrets.token_urlsafe(32)
            server.monitor = {'status': 'external' if args.view_only else 'starting',
                              'checked_at': None, 'detail': '', 'mirror': 'starting'}
            server.reminders = None
            if not args.view_only:
                for directory in (args.output.parent, report.parent, args.settings.parent):
                    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
                review.initialize(server.store)
                reader = notification_reader(args, mirror, report)
                vault = WindowsVault(vault_path) if windows else Keychain()
                reminders = server.reminders = Reminders(args.settings, Linphone(args.linphone_db), vault,
                                                         default_prompt_file=ROOT / DEFAULT_PROMPT_FILE,
                                                         usage_file=usage_file, archive=server.store)
                worker = threading.Thread(target=supervise, daemon=True,
                                          args=(server.store, reader, stop, server.monitor, reminders))
                worker.start()
            url = f'http://127.0.0.1:{server.server_address[1]}/'
            print('本機通知收件匣 ' + url + '　按 Control-C 關閉。', flush=True)
            if not args.no_browser:
                webbrowser.open(url + '#session=' + server.ui_key)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        if isinstance(error, OSError) and error.errno == errno.EADDRINUSE:
            print('收件匣連接埠已在使用中。如果舊版仍在執行，請在原本的終端機按 Control-C 後再啟動。',
                  file=sys.stderr)
        else:
            print(f'無法啟動收件匣：{error}', file=sys.stderr)
        return 1
    finally:
        stop.set()
        if worker is not None:
            worker.join(timeout=12)
        if reminders is not None:
            reminders.close()


if __name__ == '__main__':
    raise SystemExit(main())
