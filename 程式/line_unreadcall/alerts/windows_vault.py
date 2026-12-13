# Copyright (C) 2026 黃郁翔
# SPDX-License-Identifier: AGPL-3.0-or-later (see LICENSE in the project root)
"""Protect only this application's optional OpenAI credential with current-user DPAPI."""
import ctypes as c
import json

from ..private_files import write_json
from .keychain import SERVICE, VaultError, validate_secret


class Blob(c.Structure):
    _fields_ = [('size', c.c_uint32), ('data', c.c_void_p)]


def crypt(data, *, decrypt=False):
    # Restrict DLL lookup to System32. Do not use CRYPTPROTECT_LOCAL_MACHINE.
    api = c.WinDLL('crypt32.dll', winmode=0x800)
    free = c.WinDLL('kernel32.dll', winmode=0x800).LocalFree
    free.argtypes, free.restype = [c.c_void_p], c.c_void_p
    operation = api.CryptUnprotectData if decrypt else api.CryptProtectData
    pointer = c.POINTER(Blob)
    operation.argtypes = [pointer, c.c_void_p, pointer, c.c_void_p, c.c_void_p, c.c_uint32, pointer]
    operation.restype = c.c_int
    buffer = c.create_string_buffer(data)
    label = c.create_string_buffer(SERVICE)
    source = Blob(len(data), c.addressof(buffer))
    entropy = Blob(len(SERVICE), c.addressof(label))
    output = Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN. Unlock is an explicit action in the owner UI.
        if not operation(c.byref(source), None, c.byref(entropy), None, None, 1, c.byref(output)):
            raise VaultError('Windows 無法處理金鑰。請確認使用原本的 Windows 帳號，或重新儲存。')
        return c.string_at(output.data, output.size)
    finally:
        c.memset(source.data, 0, source.size)
        if output.data:
            c.memset(output.data, 0, output.size)
            free(output.data)


class WindowsVault:
    available = True

    def __init__(self, path):
        self.path = path

    def has_key(self):
        return not self.path.is_symlink() and self.path.is_file()

    def store(self, secret):
        encrypted = crypt(validate_secret(secret).encode('ascii'))
        write_json(self.path, encrypted.hex())

    def read(self):
        if not self.has_key():
            raise VaultError('請先新增 OpenAI 金鑰')
        try:
            with self.path.open('rb') as stream:
                raw = stream.read(16385)
            if len(raw) > 16384:
                raise ValueError
            encrypted = bytes.fromhex(json.loads(raw))
            return validate_secret(crypt(encrypted, decrypt=True).decode('ascii'))
        except (ValueError, TypeError, RecursionError):
            raise VaultError('金鑰檔格式錯誤，請重新儲存。') from None

    def delete(self):
        self.path.unlink(missing_ok=True)
