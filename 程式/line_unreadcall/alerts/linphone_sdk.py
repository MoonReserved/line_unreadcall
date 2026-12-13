# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Read one desktop account and run Liblinphone in a private worker process."""
import configparser
import ctypes
import hashlib
import io
import locale
import os
import re
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from ctypes import CDLL, c_char_p, c_int, c_ubyte, c_void_p
from dataclasses import dataclass
from pathlib import Path

from .linphone_adapter import canonical_sender
from .linphone_install import windows_sdk_root

MAC_FRAMEWORKS = Path(os.environ.get('LINE_UNREADCALL_SDK_FRAMEWORKS', '/Applications/Linphone.app/Contents/Frameworks'))
SDK_DIR = MAC_FRAMEWORKS / 'linphone.framework'
REGISTERED, REGISTRATION_FAILED = 2, 4


@dataclass(frozen=True)
class DesktopProfile:
    identity: str
    proxy: dict
    credentials: list
    media: dict


def tls_route(value):
    """Accept one secure SIP route, rejecting conflicting transport parameters."""
    uri = value.strip().casefold()
    if uri.startswith('<') and uri.endswith('>'):
        uri = uri[1:-1]
    if not re.fullmatch(r'sips?:[^<>,?\s]+', uri):
        return False
    server, *params = uri.split(';')
    transports = [item for item in params if item.partition('=')[0] == 'transport']
    return transports == ['transport=tls'] if transports else server.startswith('sips:')


def desktop_profile(path, local=None):
    """Read the addressed chat account or the desktop's default voice account."""
    voice = local is None
    source = configparser.ConfigParser(interpolation=None)
    with path.open(encoding='utf-8') as stream:
        source.read_file(stream)
    if voice:
        section = f"proxy_{source.getint('sip', 'default_proxy', fallback=-1)}"
        proxy = source[section] if section in source else None
        local = canonical_sender(proxy.get('reg_identity')) if proxy is not None else None
    else:
        proxy = next((source[name] for name in source.sections() if re.fullmatch(r'proxy_\d+', name)
                      and canonical_sender(source[name].get('reg_identity')) == local), None)
    if proxy is None or not local:
        raise ValueError('找不到對應的桌面 Linphone 帳號')
    user, domain = local.removeprefix('sip:').rsplit('@', 1)
    credentials = []
    for section in source.sections():
        if not re.fullmatch(r'auth_info_\d+', section):
            continue
        auth = source[section]
        if (auth.get('username') == user
                and (auth.get('domain') or auth.get('realm', '')).strip('"').lower() == domain
                and (auth.get('ha1') or auth.get('passwd'))):
            fields = ('username', 'userid', 'ha1', 'passwd', 'realm', 'domain', 'algorithm', 'available_algorithms')
            credentials.append({key: auth[key] for key in fields if key in auth})
    if not credentials:
        raise ValueError('桌面帳號未提供 SDK 可用的認證資料')
    settings = {key: proxy[key] for key in ('reg_proxy', 'reg_route', 'reg_identity', 'realm',
                                           'conference_factory_uri', 'lime_server_url', 'lime_algo')
                if key in proxy}
    if (not tls_route(settings.get('reg_proxy', ''))
            or settings.get('reg_route') and not tls_route(settings['reg_route'])):
        raise ValueError('桌面帳號缺少 TLS 設定')
    if not voice and (not settings.get('lime_server_url', '').lower().startswith('https://')
                      or not settings.get('conference_factory_uri')):
        raise ValueError('帳號缺少會議或 LIME 加密設定')
    media = {}
    if voice:
        settings.update({key: proxy[key] for key in ('nat_policy_ref', 'avpf', 'rtp_bundle') if key in proxy})
        for section, keys in {'net': ('nat_policy_ref',),
                              'sound': ('capture_dev_id', 'playback_dev_id')}.items():
            media[section] = {key: source[section][key] for key in keys if source.has_option(section, key)}
        refs = {settings.get('nat_policy_ref'), media['net'].get('nat_policy_ref')} - {None, ''}
        for name in source.sections():
            if re.fullmatch(r'nat_policy_\d+', name) and source[name].get('ref') in refs:
                media[name] = {key: source[name][key] for key in ('ref', 'protocols', 'stun_server')
                               if key in source[name]}
        for key in ('conference_factory_uri', 'lime_server_url', 'lime_algo'):
            settings.pop(key, None)
    return DesktopProfile(local, settings, credentials, media)


@contextmanager
def device_state(root, local):
    os.umask(0o077)
    folder = root / hashlib.sha256(local.encode()).hexdigest()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / 'active.lock').open('a+b') as lock:
        if sys.platform == 'win32':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identifier = folder / 'device-id'
        try:
            device_id = str(uuid.UUID(identifier.read_text(encoding='ascii').strip()))
        except FileNotFoundError:
            device_id = str(uuid.uuid4())
            with identifier.open('x', encoding='ascii') as stream:
                stream.write(device_id + '\n')
        yield folder, device_id


def sdk_config(folder, device_id, profile, *, voice=False, root_ca=SDK_DIR / 'Resources/rootca.pem'):
    config = configparser.ConfigParser(interpolation=None)
    config['misc'] = {'uuid': device_id, 'auto_iterate': '0', 'hide_empty_chat_rooms': '0'}
    config['sip'] = {'default_proxy': '0', 'sip_tcp_port': '0', 'sip_udp_port': '0', 'sip_tls_port': '-1',
                     'verify_server_certs': '1', 'verify_server_cn': '1',
                     'linphone_specs': 'conference/2.0,ephemeral/1.1,groupchat/1.2,lime', 'use_cpim': '1',
                     'root_ca': root_ca.as_posix()}
    config['proxy_0'] = profile.proxy | {'reg_sendregister': '1', 'reg_expires': '600', 'unregister_at_stop': '1',
                                        'publish': '0', 'push_notification_allowed': '0',
                                        'remote_push_notification_allowed': '0'}
    if voice:
        for section, values in profile.media.items():
            config[section] = values
        config['sip'].update({'media_encryption': 'srtp', 'media_encryption_mandatory': '1',
                              'linphone_specs': ''})
        config['rtp'] = {'accept_any_encryption': '0', 'audio_rtp_port': '-1'}
        config['video'] = {'capture': '0', 'automatically_initiate': '0', 'automatically_accept': '0'}
    else:
        config['lime'] = {'x3dh_db_path': (folder / 'x3dh.sqlite3').as_posix()}
        config['proxy_0']['im_encryption_mandatory'] = '1'
    for index, auth in enumerate(profile.credentials):
        config[f'auth_info_{index}'] = auth
    serialized = io.StringIO()
    config.write(serialized, space_around_delimiters=False)
    return serialized.getvalue().encode()


class SDK:
    def __init__(self, extra_functions):
        self.windows_root = None
        if sys.platform == 'win32':
            self.windows_root = windows_sdk_root()
            self.root_ca = self.windows_root / 'share/linphone/rootca.pem'
            # Native database paths use the C runtime locale even with Python -X utf8.
            locale.setlocale(locale.LC_CTYPE, '.UTF8')
            # This process is dedicated to one SDK operation. Limit subsequent
            # native plugin dependency searches to System32 and Linphone's bin.
            kernel = ctypes.WinDLL('kernel32.dll', winmode=0x800, use_last_error=True)
            if not kernel.SetDefaultDllDirectories(0xC00):
                raise ctypes.WinError(ctypes.get_last_error())
            self.dll_directory = os.add_dll_directory(str(self.windows_root / 'bin'))
            library = CDLL(str(self.windows_root / 'bin/liblinphone.dll'), winmode=0x900)
        else:
            self.root_ca = SDK_DIR / 'Resources/rootca.pem'
            library = CDLL(str(SDK_DIR / 'Versions/A/linphone'))
        pointer, integer, text, flag = c_void_p, c_int, c_char_p, c_ubyte
        core_functions = {
            'factory_get': (pointer, ()),
            'factory_set_config_dir': (None, (pointer, text)),
            'factory_set_data_dir': (None, (pointer, text)),
            'factory_set_cache_dir': (None, (pointer, text)),
            'factory_create_address': (pointer, (pointer, text)),
            'factory_create_core_with_config_3': (pointer, (pointer, pointer, pointer)),
            'config_new_from_buffer': (pointer, (text,)),
            'config_unref': (None, (pointer,)),
            'core_enable_auto_iterate': (None, (pointer, flag)),
            'core_enable_lime_x3dh': (None, (pointer, flag)),
            'core_is_verify_server_certificates': (flag, (pointer,)),
            'core_is_verify_server_cn': (flag, (pointer,)),
            'core_set_user_agent': (None, (pointer, text, text)),
            'core_set_max_calls': (None, (pointer, integer)),
            'core_start': (integer, (pointer,)),
            'core_iterate': (None, (pointer,)),
            'core_stop': (None, (pointer,)),
            'core_unref': (None, (pointer,)),
            'core_get_default_account': (pointer, (pointer,)),
            'account_get_state': (integer, (pointer,)),
            'account_get_params': (pointer, (pointer,)),
            'account_params_get_identity_address': (pointer, (pointer,)),
            'address_weak_equal': (flag, (pointer, pointer)),
            'address_unref': (None, (pointer,)),
        }
        if self.windows_root:
            core_functions.update({
                'factory_set_top_resources_dir': (None, (pointer, text)),
                'factory_set_msplugins_dir': (None, (pointer, text)),
                'factory_set_liblinphone_plugins_dir': (None, (pointer, text)),
            })
        for name, (result, args) in (core_functions | extra_functions).items():
            self.bind(library, name, 'linphone_' + name, result, args)

    def bind(self, library, name, symbol, result, args):
        function = getattr(library, symbol)
        function.restype, function.argtypes = result, args
        setattr(self, name, function)

    def configure_factory(self, folder):
        factory = self.factory_get()
        if self.windows_root:
            root = self.windows_root
            self.factory_set_top_resources_dir(factory, (root / 'share').as_posix().encode())
            self.factory_set_msplugins_dir(factory, (root / 'lib/mediastreamer/plugins').as_posix().encode())
            self.factory_set_liblinphone_plugins_dir(factory, (root / 'lib/liblinphone/plugins').as_posix().encode())
        location = (folder.as_posix() + '/').encode()
        self.factory_set_config_dir(factory, location)
        self.factory_set_data_dir(factory, location)
        self.factory_set_cache_dir(factory, location)
        return factory


def wait_for(sdk, core, check, seconds, failure, failed=lambda: False):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not failed():
        sdk.core_iterate(core)
        if result := check():
            return result
        time.sleep(0.05)
    raise RuntimeError(failure)


@contextmanager
def registered_core(sdk, profile, peer, state, *, voice=False, cancelled=lambda: False):
    if profile.identity == peer:
        raise ValueError('Linphone 手機與桌面帳號須不同')
    with device_state(state.resolve(), profile.identity) as (folder, device_id), ExitStack() as cleanup:
        factory = sdk.configure_factory(folder)
        config = sdk.config_new_from_buffer(sdk_config(folder, device_id, profile, voice=voice, root_ca=sdk.root_ca))
        if not config:
            raise RuntimeError('Linphone 無法載入 SDK 設定')
        cleanup.callback(sdk.config_unref, config)
        core = sdk.factory_create_core_with_config_3(factory, config, None)
        if not core:
            raise RuntimeError('Linphone 無法初始化 SDK')
        cleanup.callback(sdk.core_unref, core)
        if not sdk.core_is_verify_server_certificates(core) or not sdk.core_is_verify_server_cn(core):
            raise RuntimeError('Linphone 無法啟用 TLS 憑證驗證')
        sdk.core_enable_auto_iterate(core, False)
        sdk.core_set_user_agent(core, b'line_unreadcall_call' if voice else b'line_unreadcall_reply', b'1.0')
        sdk.core_set_max_calls(core, 1 if voice else 0)
        sdk.core_enable_lime_x3dh(core, not voice)
        if cancelled() or sdk.core_start(core) != 0:
            raise RuntimeError('Linphone SDK 無法啟動')
        cleanup.callback(sdk.core_stop, core)
        account = sdk.core_get_default_account(core)
        local_address = sdk.factory_create_address(factory, profile.identity.encode())
        peer_address = sdk.factory_create_address(factory, peer.encode())
        for address in (local_address, peer_address):
            if address:
                cleanup.callback(sdk.address_unref, address)
        if not account or not local_address or not peer_address:
            raise RuntimeError('Linphone 找不到對應帳號或對象')
        account_address = sdk.account_params_get_identity_address(sdk.account_get_params(account))
        if not account_address or not sdk.address_weak_equal(account_address, local_address):
            raise RuntimeError('Linphone SDK 未載入對應帳號')
        wait_for(sdk, core, lambda: sdk.account_get_state(account) == REGISTERED, 12,
                 'Linphone SDK 未完成註冊',
                 lambda: cancelled() or sdk.account_get_state(account) == REGISTRATION_FAILED)
        yield core, account, local_address, peer_address
