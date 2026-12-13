# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Owner-approved macOS Keychain access for the OpenAI credential."""
import ctypes as c
import re
import sys
from contextlib import contextmanager

NOT_FOUND = -25300
SERVICE = b'line_unreadcall - OpenAI API key'
ACCOUNT = b'openai'


class VaultError(Exception):
    pass


def validate_secret(secret):
    if not isinstance(secret, str) or not re.fullmatch(r'sk-[a-zA-Z0-9_-]{12,500}', secret):
        raise VaultError('請輸入有效的 OpenAI API 金鑰')
    return secret


def fourcc(value):
    return int.from_bytes(value, 'big')


class Attribute(c.Structure):
    _fields_ = [('tag', c.c_uint32), ('length', c.c_uint32), ('data', c.c_char_p)]


class AttributeList(c.Structure):
    _fields_ = [('count', c.c_uint32), ('attr', c.POINTER(Attribute))]


class Keychain:
    available = sys.platform == 'darwin'

    def __init__(self):
        if not self.available:
            return
        self.security = c.CDLL('/System/Library/Frameworks/Security.framework/Security')
        self.cf = c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        pointer, uint, string = c.c_void_p, c.c_uint32, c.c_char_p
        for lib, name, result, parameters in (
            (self.cf, 'CFArrayCreate', pointer, [pointer, pointer, c.c_long, pointer]),
            (self.cf, 'CFStringCreateWithCString', pointer, [pointer, string, uint]),
            (self.cf, 'CFRelease', None, [pointer]),
            (self.security, 'SecAccessCreate', c.c_int, [pointer, pointer, pointer]),
            (self.security, 'SecKeychainCopyDefault', c.c_int, [pointer]),
            (self.security, 'SecKeychainFindGenericPassword', c.c_int,
             [pointer, uint, string, uint, string, pointer, pointer, pointer]),
            (self.security, 'SecKeychainItemCreateFromContent', c.c_int,
             [uint, pointer, uint, string, pointer, pointer, pointer]),
            (self.security, 'SecKeychainItemModifyAttributesAndData', c.c_int, [pointer, pointer, uint, string]),
            (self.security, 'SecKeychainItemDelete', c.c_int, [pointer]),
            (self.security, 'SecKeychainItemFreeContent', c.c_int, [pointer, pointer]),
        ):
            method = getattr(lib, name)
            method.restype, method.argtypes = result, parameters

    @staticmethod
    def check(status):
        if status:
            raise VaultError(f'macOS 鑰匙圈未完成操作（{status}）')

    @contextmanager
    def keychain(self):
        if not self.available:
            raise VaultError('目前的金鑰儲存支援 macOS 鑰匙圈')
        keychain = c.c_void_p()
        self.check(self.security.SecKeychainCopyDefault(c.byref(keychain)))
        try:
            yield keychain
        finally:
            self.cf.CFRelease(keychain)

    @contextmanager
    def item(self, read=False):
        item, length, data = c.c_void_p(), c.c_uint32(), c.c_void_p()
        try:
            with self.keychain() as keychain:
                code = self.security.SecKeychainFindGenericPassword(
                    keychain, len(SERVICE), SERVICE, len(ACCOUNT), ACCOUNT,
                    c.byref(length) if read else None, c.byref(data) if read else None, c.byref(item))
            if code == NOT_FOUND:
                yield None, None
            else:
                self.check(code)
                yield item, c.string_at(data, length.value) if read else None
        finally:
            if data:
                self.security.SecKeychainItemFreeContent(None, data)
            if item:
                self.cf.CFRelease(item)

    def has_key(self):
        if not self.available:
            return False
        with self.item() as (item, _):
            return bool(item)

    def read(self):
        with self.item(read=True) as (_, value):
            if not value:
                raise VaultError('請先新增 OpenAI 金鑰')
            return value.decode('ascii')

    def store(self, secret):
        data = validate_secret(secret).encode('ascii')
        with self.item() as (item, _):
            if item:
                self.check(self.security.SecKeychainItemModifyAttributesAndData(item, None, len(data), data))
                return
        attributes = (Attribute * 2)(Attribute(fourcc(b'svce'), len(SERVICE), SERVICE),
                                     Attribute(fourcc(b'acct'), len(ACCOUNT), ACCOUNT))
        description = self.cf.CFStringCreateWithCString(None, SERVICE, 0x08000100)
        trusted = self.cf.CFArrayCreate(None, None, 0, None)
        access = c.c_void_p()
        try:
            if not (description and trusted):
                raise VaultError('無法建立金鑰存取控制')
            self.check(self.security.SecAccessCreate(description, trusted, c.byref(access)))
            with self.keychain() as keychain:
                self.check(self.security.SecKeychainItemCreateFromContent(
                    fourcc(b'genp'), c.byref(AttributeList(2, attributes)), len(data), data,
                    keychain, access, None))
        finally:
            if access:
                self.cf.CFRelease(access)
            if trusted:
                self.cf.CFRelease(trusted)
            if description:
                self.cf.CFRelease(description)

    def delete(self):
        with self.item() as (item, _):
            if item:
                self.check(self.security.SecKeychainItemDelete(item))
