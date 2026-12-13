# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Send an encrypted reply on the receiving desktop account from an isolated device."""
import configparser
import json
import sys
from contextlib import ExitStack
from ctypes import CDLL, c_char_p, c_int, c_ubyte, c_uint, c_void_p
from pathlib import Path

from .linphone_adapter import ONE_TO_ONE, REPLY_PREFIX, canonical_sender
from .linphone_install import desktop_config
from .linphone_sdk import MAC_FRAMEWORKS, SDK, desktop_profile, registered_core, wait_for

CONFERENCE_BACKEND = 2
END_TO_END_ENCRYPTED = 2
END_TO_END_VERIFIED = 3
ENCRYPTED_ROOM = 1 << 6
ROOM_CREATED, ROOM_FAILED = 3, 4
MESSAGE_ACCEPTED, MESSAGE_FAILED = {2, 6, 7}, 3


class ReplySDK(SDK):
    def __init__(self):
        pointer, integer, text, flag = c_void_p, c_int, c_char_p, c_ubyte
        super().__init__({
            'core_lime_x3dh_available': (flag, (pointer,)),
            'core_lime_x3dh_enabled': (flag, (pointer,)),
            'account_params_get_instant_messaging_encryption_mandatory': (flag, (pointer,)),
            'core_find_one_to_one_chat_room_2': (pointer, (pointer, pointer, pointer, flag)),
            'core_create_conference_params_2': (pointer, (pointer, pointer)),
            'conference_params_unref': (None, (pointer,)),
            'conference_params_set_account': (None, (pointer, pointer)),
            'conference_params_enable_chat': (None, (pointer, flag)),
            'conference_params_enable_group': (None, (pointer, flag)),
            'conference_params_set_security_level': (None, (pointer, integer)),
            'conference_params_get_chat_params': (pointer, (pointer,)),
            'chat_params_set_backend': (None, (pointer, integer)),
            'core_create_chat_room_7': (pointer, (pointer, pointer, pointer)),
            'chat_room_get_state': (integer, (pointer,)),
            'chat_room_get_capabilities': (c_uint, (pointer,)),
            'chat_room_get_security_level': (integer, (pointer,)),
            'chat_room_find_participant': (pointer, (pointer, pointer)),
            'chat_room_get_nb_participants': (integer, (pointer,)),
            'chat_room_create_message_from_utf8': (pointer, (pointer, text)),
            'chat_message_send': (None, (pointer,)),
            'chat_message_get_state': (integer, (pointer,)),
            'chat_message_is_secured': (flag, (pointer,)),
            'chat_message_unref': (None, (pointer,)),
        })
        if self.windows_root:
            toolbox = CDLL(str(self.windows_root / 'bin/bctoolbox.dll'), winmode=0x900)
        else:
            toolbox = CDLL(str(MAC_FRAMEWORKS / 'bctoolbox.framework/Versions/A/bctoolbox'))
        self.bind(toolbox, 'list_append', 'bctbx_list_append', pointer, (pointer, pointer))
        self.bind(toolbox, 'list_free', 'bctbx_list_free', None, (pointer,))


def encrypted_room(sdk, core, account, local, peer, cleanup):
    find = lambda: sdk.core_find_one_to_one_chat_room_2(core, local, peer, True)
    # Allow the server to synchronize the existing chat with this device.
    try:
        room = wait_for(sdk, core, find, 2, '尚未同步私訊')
    except RuntimeError:
        params = sdk.core_create_conference_params_2(core, None)
        if not params:
            raise RuntimeError('Linphone 無法建立私訊設定')
        cleanup.callback(sdk.conference_params_unref, params)
        sdk.conference_params_set_account(params, account)
        sdk.conference_params_enable_chat(params, True)
        sdk.conference_params_enable_group(params, False)
        sdk.conference_params_set_security_level(params, END_TO_END_ENCRYPTED)
        chat = sdk.conference_params_get_chat_params(params)
        if not chat:
            raise RuntimeError('Linphone 無法啟用加密私訊')
        sdk.chat_params_set_backend(chat, CONFERENCE_BACKEND)
        participants = sdk.list_append(None, peer)
        if not participants:
            raise RuntimeError('Linphone 無法指定私訊對象')
        cleanup.callback(sdk.list_free, participants)
        room = sdk.core_create_chat_room_7(core, params, participants)
    if not room:
        raise RuntimeError('Linphone 找不到對應的加密私訊')
    wait_for(sdk, core, lambda: sdk.chat_room_get_state(room) == ROOM_CREATED, 8,
             'Linphone 加密私訊尚未建立', lambda: sdk.chat_room_get_state(room) == ROOM_FAILED)
    required = ONE_TO_ONE | ENCRYPTED_ROOM
    if (sdk.chat_room_get_capabilities(room) & required != required
            or sdk.chat_room_get_nb_participants(room) != 1
            or not sdk.chat_room_find_participant(room, peer)
            or sdk.chat_room_get_security_level(room) not in (END_TO_END_ENCRYPTED, END_TO_END_VERIFIED)):
        raise RuntimeError('Linphone 無法驗證對應的加密私訊')
    return room


def send(peer, local, text, state):
    if (not peer or not local or canonical_sender(peer) != peer or canonical_sender(local) != local
            or peer == local or not text.startswith(REPLY_PREFIX)):
        raise ValueError('Linphone 回覆來源或對象不符')
    profile = desktop_profile(desktop_config(), local)
    sdk = ReplySDK()
    with registered_core(sdk, profile, peer, state) as (core, account, local_address, peer_address), ExitStack() as cleanup:
        if (not sdk.core_lime_x3dh_available(core) or not sdk.core_lime_x3dh_enabled(core)
                or not sdk.account_params_get_instant_messaging_encryption_mandatory(sdk.account_get_params(account))):
            raise RuntimeError('Linphone 無法強制加密私訊')
        room = encrypted_room(sdk, core, account, local_address, peer_address, cleanup)
        message = sdk.chat_room_create_message_from_utf8(room, text.encode())
        if not message:
            raise RuntimeError('Linphone 無法建立回覆')
        cleanup.callback(sdk.chat_message_unref, message)
        sdk.chat_message_send(message)
        wait_for(sdk, core, lambda: sdk.chat_message_get_state(message) in MESSAGE_ACCEPTED, 10,
                 'Linphone 尚未確認收件', lambda: sdk.chat_message_get_state(message) == MESSAGE_FAILED)
        if not sdk.chat_message_is_secured(message):
            raise RuntimeError('Linphone 無法確認回覆已加密')


if __name__ == '__main__':
    try:
        data = json.load(sys.stdin)
        send(data['peer'], data['local'], data['text'], Path(data['state']))
    except (OSError, AttributeError, KeyError, ValueError, RuntimeError, configparser.Error) as error:
        # Keep account, protocol, and credential details out of the dashboard.
        print(type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from None
