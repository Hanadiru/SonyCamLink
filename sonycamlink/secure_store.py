"""パスワードの暗号化保存（Windows DPAPI: 現在のユーザーでのみ復号可能）"""
from __future__ import annotations

import base64
import sys

IS_WINDOWS = sys.platform == "win32"


def _blob_api():
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    for fn in (crypt32.CryptProtectData, crypt32.CryptUnprotectData):
        fn.argtypes = [ctypes.POINTER(DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(DATA_BLOB),
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
        fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    return ctypes, DATA_BLOB, crypt32, kernel32


def _call(encrypt: bool, data: bytes) -> bytes | None:
    ctypes, DATA_BLOB, crypt32, kernel32 = _blob_api()
    buf = ctypes.create_string_buffer(data, len(data))
    inp = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = DATA_BLOB()
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    # 0x1 = CRYPTPROTECT_UI_FORBIDDEN
    if not fn(ctypes.byref(inp), "SonyCamLink" if encrypt else None, None, None, None, 0x1, ctypes.byref(out)):
        return None
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(text: str) -> str | None:
    """暗号化して base64 を返す。Windows 以外や失敗時は None"""
    if not IS_WINDOWS or not text:
        return None
    try:
        enc = _call(True, text.encode("utf-8"))
        return base64.b64encode(enc).decode("ascii") if enc else None
    except Exception:  # noqa: BLE001
        return None


def unprotect(b64: str) -> str | None:
    if not IS_WINDOWS or not b64:
        return None
    try:
        dec = _call(False, base64.b64decode(b64))
        return dec.decode("utf-8") if dec is not None else None
    except Exception:  # noqa: BLE001
        return None


def protect_bytes(data: bytes) -> bytes | None:
    """バイト列を DPAPI で暗号化（Windows 以外・失敗時は None）"""
    if not IS_WINDOWS:
        return None
    try:
        return _call(True, data)
    except Exception:  # noqa: BLE001
        return None


def unprotect_bytes(data: bytes) -> bytes | None:
    if not IS_WINDOWS:
        return None
    try:
        return _call(False, data)
    except Exception:  # noqa: BLE001
        return None
