# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from line_unreadcall.alerts import linphone_reply
from line_unreadcall.alerts.linphone_reply import (
    ENCRYPTED_ROOM, ONE_TO_ONE, ROOM_CREATED, desktop_profile, encrypted_room,
)
from line_unreadcall.alerts.linphone_adapter import CallExit
from line_unreadcall.alerts.linphone_call import SRTP, place_call, track_call
from line_unreadcall.alerts.linphone_sdk import sdk_config, tls_route


class TestLinphoneReply(unittest.TestCase):
    def test_tls_proxy_and_route_do_not_accept_conflicting_transports(self):
        for uri in ('sips:example.org', '<sip:example.org;lr;transport=TLS>'):
            self.assertTrue(tls_route(uri))
        for uri in ('sip:example.org', 'sips:example.org;transport=udp',
                    'sip:example.org;transport=udp;transport=tls', 'sip:example.org;tag=sips:other',
                    '<sip:one;transport=tls>,<sip:two>'):
            self.assertFalse(tls_route(uri))

    def test_encrypted_reply_requires_lime_and_mandatory_account_encryption(self):
        for available, enabled, mandatory in [(False, True, True), (True, False, True),
                                               (True, True, False), (True, True, True)]:
            with self.subTest(available=available, enabled=enabled, mandatory=mandatory), ExitStack() as stack:
                sdk = Mock()
                sdk.core_lime_x3dh_available.return_value = available
                sdk.core_lime_x3dh_enabled.return_value = enabled
                sdk.account_params_get_instant_messaging_encryption_mandatory.return_value = mandatory
                sdk.chat_message_get_state.return_value = 2
                sdk.chat_message_is_secured.return_value = True
                stack.enter_context(patch.object(linphone_reply, 'desktop_profile'))
                stack.enter_context(patch.object(linphone_reply, 'ReplySDK', return_value=sdk))
                stack.enter_context(patch.object(linphone_reply, 'registered_core',
                                                return_value=nullcontext((1, 2, 3, 4))))
                room = stack.enter_context(patch.object(linphone_reply, 'encrypted_room', return_value=5))
                args = ('sip:test@example.org', 'sip:desk@example.org', '【LINE 提醒】電話提醒已開啟。', Path('.'))
                if available and enabled and mandatory:
                    linphone_reply.send(*args)
                    sdk.chat_room_create_message_from_utf8.assert_called_once_with(5, args[2].encode())
                    sdk.chat_message_send.assert_called_once()
                else:
                    with self.assertRaisesRegex(RuntimeError, '加密私訊'):
                        linphone_reply.send(*args)
                    room.assert_not_called()
                    sdk.chat_message_send.assert_not_called()

    def test_profile_matches_only_receiving_account_and_requires_tls(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'linphonerc'
            content = '''
[proxy_0]
reg_identity=Other <sip:other@example.org>
reg_proxy=<sip:proxy.example.org;transport=tls>
[proxy_1]
reg_identity=Desktop <sip:desktop@example.org>
reg_proxy=<sip:proxy.example.org;transport=tls>
conference_factory_uri=sip:factory@example.org
lime_server_url=https://example.org/lime
[auth_info_0]
username=other
domain=example.org
ha1=another-account
[auth_info_1]
username=desktop
domain=example.org
ha1=fixture-only
'''
            config.write_text(content, encoding='utf-8')
            profile = desktop_profile(config, 'sip:desktop@example.org')
            self.assertEqual(profile.proxy['reg_identity'], 'Desktop <sip:desktop@example.org>')
            self.assertEqual([entry['username'] for entry in profile.credentials], ['desktop'])
            self.assertEqual(config.read_text(encoding='utf-8'), content)
            config.write_text(content.replace('transport=tls', 'transport=udp'), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'TLS'):
                desktop_profile(config, 'sip:desktop@example.org')

    def test_refuses_rooms_without_encryption_or_exactly_one_matching_peer(self):
        for caps, count, participant, accepted in (
            (ONE_TO_ONE | ENCRYPTED_ROOM, 1, 42, True),
            (ONE_TO_ONE, 1, 42, False),
            (ONE_TO_ONE | ENCRYPTED_ROOM, 2, 42, False),
            (ONE_TO_ONE | ENCRYPTED_ROOM, 1, None, False),
        ):
            with self.subTest(caps=caps, count=count, participant=participant), ExitStack() as cleanup:
                sdk = Mock()
                sdk.core_find_one_to_one_chat_room_2.return_value = 15
                sdk.chat_room_get_state.return_value = ROOM_CREATED
                sdk.chat_room_get_capabilities.return_value = caps
                sdk.chat_room_get_nb_participants.return_value = count
                sdk.chat_room_find_participant.return_value = participant
                sdk.chat_room_get_security_level.return_value = 2
                if accepted:
                    self.assertEqual(encrypted_room(sdk, 1, 2, 3, 4, cleanup), 15)
                else:
                    with self.assertRaisesRegex(RuntimeError, '加密私訊'):
                        encrypted_room(sdk, 1, 2, 3, 4, cleanup)
                sdk.core_find_one_to_one_chat_room_2.assert_called_once_with(1, 3, 4, True)


class TestLinphoneCall(unittest.TestCase):
    def test_default_voice_account_requires_srtp_without_reusing_chat_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'linphonerc'
            path.write_text(
                '[sip]\ndefault_proxy=1\nmedia_encryption=none\n'
                '[proxy_0]\nreg_identity=sip:other@example.org\n'
                '[proxy_1]\nreg_identity=sip:desktop@example.org\n'
                'reg_proxy=sips:example.org\nnat_policy_ref=ice-profile\n'
                '[nat_policy_0]\nref=ice-profile\nprotocols=ice,stun\nstun_server=stun.example.org\n'
                '[auth_info_1]\nusername=desktop\ndomain=example.org\nha1=fixture-only\n',
                encoding='utf-8',
            )
            profile = desktop_profile(path)
            self.assertEqual(profile.identity, 'sip:desktop@example.org')
            self.assertIn('nat_policy_0', profile.media)
            config = sdk_config(path.parent, 'test-device', profile, voice=True)
            self.assertIn(b'media_encryption=srtp\nmedia_encryption_mandatory=1', config)
            self.assertIn(b'accept_any_encryption=0', config)
            self.assertNotIn(b'[lime]', config)

    def test_invite_uses_srtp_and_reports_answered_after_media_started(self):
        sdk = Mock()
        sdk.core_set_media_encryption.return_value = 0
        sdk.core_is_media_encryption_mandatory.return_value = True
        sdk.call_params_mandatory_media_encryption_enabled.return_value = True
        sdk.call_params_get_media_encryption.return_value = SRTP
        sdk.core_create_call_params.return_value = 4
        sdk.core_invite_address_with_params.return_value = 5
        sdk.call_get_current_params.return_value = 6
        sdk.call_get_state.side_effect = [5, 8, 14, 14]
        self.assertEqual(place_call(sdk, 1, 2, 3, lambda: False), CallExit.ANSWERED)
        sdk.call_params_set_media_encryption.assert_called_once_with(4, SRTP)
        sdk.call_params_enable_mandatory_media_encryption.assert_called_once_with(4, True)
        sdk.core_set_media_encryption_mandatory.assert_called_once_with(1, True)
        sdk.core_invite_address_with_params.assert_called_once_with(1, 3, 4)
        sdk.call_terminate.assert_not_called()
        sdk.call_unref.assert_called_once_with(5)

    def test_never_invites_if_the_sdk_cannot_enforce_srtp(self):
        for mode, core_required, call_required in [(0, True, True), (SRTP, False, True), (SRTP, True, False)]:
            sdk = Mock()
            sdk.core_set_media_encryption.return_value = 0
            sdk.call_params_get_media_encryption.return_value = mode
            sdk.core_is_media_encryption_mandatory.return_value = core_required
            sdk.call_params_mandatory_media_encryption_enabled.return_value = call_required
            with self.assertRaisesRegex(RuntimeError, 'SRTP'):
                place_call(sdk, 1, 2, 3, lambda: False)
            sdk.core_invite_address_with_params.assert_not_called()

    def test_terminate_if_negotiated_media_does_not_use_srtp(self):
        sdk = Mock()
        sdk.core_set_media_encryption.return_value = 0
        sdk.call_params_get_media_encryption.side_effect = [SRTP, 0]
        sdk.call_get_state.return_value = 8
        self.assertEqual(place_call(sdk, 1, 2, 3, lambda: False), CallExit.FAILED)
        sdk.call_terminate.assert_called_once_with(sdk.core_invite_address_with_params.return_value)

    def test_sip_488_is_reported_as_rejected(self):
        sdk = Mock()
        sdk.call_get_state.return_value = 13
        sdk.error_info_get_protocol_code.return_value = 488
        self.assertEqual(track_call(sdk, 1, 2, lambda: False), CallExit.REJECTED)
