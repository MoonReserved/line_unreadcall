# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Place one SRTP-only reminder call in an isolated desktop Linphone SDK process."""
import configparser
import json
import os
import select
import sys
import threading
import time
from contextlib import ExitStack
from ctypes import c_int, c_ubyte, c_void_p
from pathlib import Path

from .linphone_adapter import CallExit
from .linphone_install import desktop_config
from .linphone_sdk import SDK, desktop_profile, registered_core
from .reminder_config import sip_address

SRTP = 1
OUTGOING_RINGING, CONNECTED, STREAMS_RUNNING = 5, 7, 8
CALL_TERMINAL = {13, 14, 19}
RING_TIMEOUT = 40
MEDIA_TIMEOUT = 12


class CallSDK(SDK):
    def __init__(self):
        pointer, integer, flag = c_void_p, c_int, c_ubyte
        super().__init__({
            'core_set_media_encryption': (integer, (pointer, integer)),
            'core_set_media_encryption_mandatory': (None, (pointer, flag)),
            'core_is_media_encryption_mandatory': (flag, (pointer,)),
            'core_create_call_params': (pointer, (pointer, pointer)),
            'call_params_set_account': (None, (pointer, pointer)),
            'call_params_set_media_encryption': (None, (pointer, integer)),
            'call_params_get_media_encryption': (integer, (pointer,)),
            'call_params_enable_mandatory_media_encryption': (None, (pointer, flag)),
            'call_params_mandatory_media_encryption_enabled': (flag, (pointer,)),
            'call_params_enable_video': (None, (pointer, flag)),
            'call_params_unref': (None, (pointer,)),
            'core_invite_address_with_params': (pointer, (pointer, pointer, pointer)),
            'call_ref': (pointer, (pointer,)),
            'call_unref': (None, (pointer,)),
            'call_get_state': (integer, (pointer,)),
            'call_get_current_params': (pointer, (pointer,)),
            'call_get_error_info': (pointer, (pointer,)),
            'error_info_get_protocol_code': (integer, (pointer,)),
            'call_terminate': (integer, (pointer,)),
        })


def place_call(sdk, core, account, peer, cancelled):
    if sdk.core_set_media_encryption(core, SRTP) != 0:
        raise RuntimeError('Linphone SDK 無法啟用 SRTP')
    sdk.core_set_media_encryption_mandatory(core, True)
    with ExitStack() as cleanup:
        params = sdk.core_create_call_params(core, None)
        if not params:
            raise RuntimeError('Linphone SDK 無法建立通話設定')
        cleanup.callback(sdk.call_params_unref, params)
        sdk.call_params_set_account(params, account)
        sdk.call_params_set_media_encryption(params, SRTP)
        sdk.call_params_enable_mandatory_media_encryption(params, True)
        sdk.call_params_enable_video(params, False)
        if (sdk.call_params_get_media_encryption(params) != SRTP
                or not sdk.call_params_mandatory_media_encryption_enabled(params)
                or not sdk.core_is_media_encryption_mandatory(core)):
            raise RuntimeError('Linphone SDK 無法強制使用 SRTP')
        if cancelled():
            return CallExit.CANCELLED
        call = sdk.core_invite_address_with_params(core, peer, params)
        if not call:
            raise RuntimeError('Linphone SDK 無法撥號')
        sdk.call_ref(call)
        cleanup.callback(sdk.call_unref, call)
        try:
            return track_call(sdk, core, call, cancelled)
        finally:
            if sdk.call_get_state(call) not in CALL_TERMINAL:
                sdk.call_terminate(call)


def track_call(sdk, core, call, cancelled):
    deadline = time.monotonic() + RING_TIMEOUT
    ringing = connected = answered = False
    while not cancelled():
        sdk.core_iterate(core)
        state = sdk.call_get_state(call)
        if state == STREAMS_RUNNING:
            params = sdk.call_get_current_params(call)
            if not params or sdk.call_params_get_media_encryption(params) != SRTP:
                return CallExit.FAILED
            answered = True
        elif state == OUTGOING_RINGING:
            ringing = True
        elif state == CONNECTED and not connected:
            connected = True
            deadline = time.monotonic() + MEDIA_TIMEOUT
        elif state in CALL_TERMINAL:
            if answered:
                return CallExit.ANSWERED
            error = sdk.call_get_error_info(call)
            if error and sdk.error_info_get_protocol_code(error) == 488:
                return CallExit.REJECTED
            return CallExit.NO_ANSWER if ringing and not connected else CallExit.FAILED
        if not answered and time.monotonic() >= deadline:
            return CallExit.NO_ANSWER if ringing and not connected else CallExit.FAILED
        time.sleep(0.05)
    return CallExit.CANCELLED


def dial(peer, state, cancelled):
    if sip_address(peer) != peer:
        raise ValueError('Linphone 撥打對象不符')
    profile = desktop_profile(desktop_config())
    sdk = CallSDK()
    with registered_core(sdk, profile, peer, state, voice=True, cancelled=cancelled) as (core, account, _, remote):
        return place_call(sdk, core, account, remote, cancelled)


def parent_disconnected(stream):
    if sys.platform != 'win32':
        return lambda: bool(select.select([stream], [], [], 0)[0])
    # Windows select() only accepts sockets. After the one-line request, the
    # parent keeps the pipe open until shutdown. EOF also covers a lost parent.
    closed = threading.Event()
    fd = stream.fileno()

    def watch():
        try:
            os.read(fd, 1)
        except OSError:
            pass
        finally:
            closed.set()

    threading.Thread(target=watch, daemon=True).start()
    return closed.is_set


if __name__ == '__main__':
    cancelled = lambda: False
    try:
        data = json.loads(sys.stdin.readline())
        cancelled = parent_disconnected(sys.stdin)
        result = dial(data['peer'], Path(data['state']), cancelled)
    except (OSError, AttributeError, KeyError, ValueError, RuntimeError, configparser.Error):
        result = CallExit.CANCELLED if cancelled() else CallExit.FAILED
    raise SystemExit(result)
