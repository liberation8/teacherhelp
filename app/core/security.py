"""Windows DPAPI 密钥保护与配置导出加密。"""

from __future__ import annotations

import base64
import ctypes
import os
from functools import lru_cache
from typing import Mapping

from .errors import SecretError

_DPAPI_PREFIX = "dpapi:v1:"
_EXPORT_ITERATIONS = 600000
_EXPORT_ALG = "AES-256-GCM"
_EXPORT_KDF = "PBKDF2-SHA256"


if os.name == "nt":
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]
else:  # pragma: no cover - 非 Windows 仅用于给出可读错误
    _DATA_BLOB = None  # type: ignore[assignment]


@lru_cache(maxsize=1)
def _load_dpapi():
    if os.name != "nt" or _DATA_BLOB is None:
        raise SecretError("当前系统不支持 Windows DPAPI，无法安全保存 API Key。")
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception as exc:  # noqa: BLE001
        raise SecretError("无法加载 Windows 密钥保护组件（DPAPI）。") from exc

    blob_p = ctypes.POINTER(_DATA_BLOB)
    crypt_protect = crypt32.CryptProtectData
    crypt_protect.argtypes = [
        blob_p,
        wintypes.LPCWSTR,
        blob_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        blob_p,
    ]
    crypt_protect.restype = wintypes.BOOL

    crypt_unprotect = crypt32.CryptUnprotectData
    crypt_unprotect.argtypes = [
        blob_p,
        ctypes.POINTER(wintypes.LPWSTR),
        blob_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        blob_p,
    ]
    crypt_unprotect.restype = wintypes.BOOL

    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    return _DATA_BLOB, crypt_protect, crypt_unprotect, local_free


def dpapi_available() -> bool:
    try:
        _load_dpapi()
        return True
    except Exception:  # noqa: BLE001
        return False


def _dpapi_call(data: bytes, *, protect: bool) -> bytes:
    blob_type, crypt_protect, crypt_unprotect, local_free = _load_dpapi()
    input_buffer = ctypes.create_string_buffer(data, len(data))
    blob_in = blob_type(
        len(data),
        ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_char)),
    )
    blob_out = blob_type()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if protect:
        ok = crypt_protect(
            ctypes.byref(blob_in),
            "TeacherHelper",
            None,
            None,
            None,
            flags,
            ctypes.byref(blob_out),
        )
    else:
        ok = crypt_unprotect(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            flags,
            ctypes.byref(blob_out),
        )
    if not ok:
        error_code = ctypes.get_last_error()
        if blob_out.pbData:
            local_free(blob_out.pbData)
        action = "加密" if protect else "解密"
        raise SecretError(
            f"Windows DPAPI {action}失败（错误码 {error_code}）。"
        )
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            local_free(blob_out.pbData)


def protect_secret(plaintext: str) -> str:
    text = "" if plaintext is None else str(plaintext)
    if text == "":
        return ""
    try:
        encrypted = _dpapi_call(text.encode("utf-8"), protect=True)
    except SecretError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SecretError("加密 API Key 失败，无法使用 Windows DPAPI。") from exc
    return _DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")


def unprotect_secret(token: str) -> str:
    if token is None:
        return ""
    value = str(token).strip()
    if value == "":
        return ""
    payload = value[len(_DPAPI_PREFIX):] if value.startswith(_DPAPI_PREFIX) else value
    if not payload:
        raise SecretError("已保存的 API Key 格式无效，请重新填写。")
    try:
        encrypted = base64.b64decode(payload, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise SecretError("已保存的 API Key 格式无效，请重新填写。") from exc
    if not encrypted:
        raise SecretError("已保存的 API Key 格式无效，请重新填写。")
    try:
        plain = _dpapi_call(encrypted, protect=False)
    except SecretError as exc:
        raise SecretError(
            "无法解密已保存的 API Key，可能是在其它电脑或其它 Windows 账户下保存的，请在设置中重新填写。"
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise SecretError(
            "无法解密已保存的 API Key，请在设置中重新填写。"
        ) from exc
    try:
        return plain.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SecretError("已保存的 API Key 数据损坏，请在设置中重新填写。") from exc


def is_protected_secret(value: str) -> bool:
    return (
        isinstance(value, str)
        and value.startswith(_DPAPI_PREFIX)
        and len(value) > len(_DPAPI_PREFIX)
    )


def encrypt_export_secret(plaintext: str, passphrase: str) -> dict:
    text = "" if plaintext is None else str(plaintext)
    password = "" if passphrase is None else str(passphrase)
    if not password:
        raise SecretError("导出密码不能为空。")
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    except Exception as exc:  # noqa: BLE001
        raise SecretError("缺少加密组件 cryptography，无法加密导出配置。") from exc
    salt = os.urandom(16)
    nonce = os.urandom(12)
    try:
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=_EXPORT_ITERATIONS,
        )
        key = kdf.derive(password.encode("utf-8"))
        ciphertext = AESGCM(key).encrypt(nonce, text.encode("utf-8"), None)
    except Exception as exc:  # noqa: BLE001
        raise SecretError("加密导出密钥失败。") from exc
    return {
        "alg": _EXPORT_ALG,
        "kdf": _EXPORT_KDF,
        "iterations": _EXPORT_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }


def decrypt_export_secret(payload: Mapping, passphrase: str) -> str:
    generic = "导出密码错误或文件已损坏"
    if not isinstance(payload, Mapping):
        raise SecretError(generic)
    password = "" if passphrase is None else str(passphrase)
    if not password:
        raise SecretError(generic)
    try:
        if payload.get("alg") != _EXPORT_ALG or payload.get("kdf") != _EXPORT_KDF:
            raise ValueError("unsupported algorithm")
        iterations = payload.get("iterations")
        if isinstance(iterations, bool) or not isinstance(iterations, int):
            raise ValueError("bad iterations")
        if iterations < 1 or iterations > 5_000_000:
            raise ValueError("bad iterations")
        salt = base64.b64decode(str(payload["salt"]), validate=True)
        nonce = base64.b64decode(str(payload["nonce"]), validate=True)
        ciphertext = base64.b64decode(str(payload["ciphertext"]), validate=True)
        if len(salt) < 8 or len(nonce) != 12 or len(ciphertext) < 16:
            raise ValueError("bad fields")
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=iterations,
        )
        key = kdf.derive(password.encode("utf-8"))
        try:
            plain = AESGCM(key).decrypt(nonce, ciphertext, None)
        except InvalidTag:
            raise SecretError(generic) from None
        return plain.decode("utf-8")
    except SecretError:
        raise
    except Exception:  # noqa: BLE001
        raise SecretError(generic) from None
