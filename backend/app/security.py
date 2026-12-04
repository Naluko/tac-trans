from __future__ import annotations

import base64
import ctypes
import hmac
import re
import secrets
import sys

DPAPI_PREFIX = "dpapi:"
MASK_TOKEN = "****"
SESSION_TOKEN: str = secrets.token_urlsafe(24)
_DESKTOP_PRIVATE_AUTH: bool = False


def set_desktop_private_auth(enabled: bool) -> None:
    """Enable desktop-only token injection via pywebview private JS bridge."""
    global _DESKTOP_PRIVATE_AUTH
    _DESKTOP_PRIVATE_AUTH = bool(enabled)


def is_desktop_private_auth() -> bool:
    return _DESKTOP_PRIVATE_AUTH

# 无引号时空白、逗号甚至换行都可能属于坏凭证，不能据此恢复明文输出。
_BEARER_SECRET_RE = re.compile(r"(\bBearer\s+).*", re.IGNORECASE | re.DOTALL)
_SK_SECRET_RE = re.compile(r"\b(sk-[A-Za-z0-9_\-]{8,})\b")
_GEMINI_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b")
_API_KEY_KV_RE = re.compile(r"((?:api[_-]?key|access[_-]?key)[\"']?\s*[=:]\s*[\"']?)([^\s\"'`,;&}]+)", re.IGNORECASE)
_X_API_HEADER_RE = re.compile(r"(x-api-(?:access-)?key[\"']?\s*[:=]\s*[\"']?)([^\s\"'`,;&}]+)", re.IGNORECASE)


# HTTP 库使用 repr 输出坏头值；转义引号不结束字面量，截断时遮盖到末尾。
_ILLEGAL_HEADER_RE = re.compile(
    r"Illegal header value\s+b?(?:'(?:\\.|[^'\\])*(?:'|\\?\Z)|\"(?:\\.|[^\"\\])*(?:\"|\\?\Z))",
    re.IGNORECASE | re.DOTALL,
)


def validate_header_secret(secret: str) -> str:
    """校验请求头密钥；空值由调用方按草稿或必填语义处理。"""
    # 只裁掉普通首尾空格，不允许 strip 吞掉换行；拒绝不可编码为 ASCII 的头值。
    clean = secret.strip(" ")
    if any(not (33 <= ord(char) <= 126) or char == "," for char in clean):
        raise ValueError("API Key 含非法请求头字符")
    return clean


def redact_secrets(text: str) -> str:
    """Mask potential API keys or Bearer tokens before logging or returning error strings."""
    if not text:
        return ""
    masked = _ILLEGAL_HEADER_RE.sub("Illegal header value <redacted>", text)
    masked = _BEARER_SECRET_RE.sub(r"\1****", masked)
    masked = _SK_SECRET_RE.sub("sk-****", masked)
    masked = _GEMINI_KEY_RE.sub("AIza****", masked)
    masked = _X_API_HEADER_RE.sub(r"\1****", masked)
    masked = _API_KEY_KV_RE.sub(r"\1****", masked)
    return masked


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


if sys.platform == "win32":
    _CRYPT32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CRYPT32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _CRYPT32.CryptProtectData.restype = ctypes.c_bool
    _CRYPT32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _CRYPT32.CryptUnprotectData.restype = ctypes.c_bool
    _KERNEL32.LocalFree.argtypes = [ctypes.c_void_p]
    _KERNEL32.LocalFree.restype = ctypes.c_void_p
else:
    _CRYPT32 = None
    _KERNEL32 = None


def get_session_token() -> str:
    return SESSION_TOKEN


def is_valid_session_token(candidate: str | None) -> bool:
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), SESSION_TOKEN.encode("utf-8"))


def mask_secret(plain: str) -> str:
    """Return a safe masked representation of an API key for UI/API responses."""
    s = (plain or "").strip()
    if not s:
        return ""
    if MASK_TOKEN in s:
        return s
    if len(s) <= 8:
        return MASK_TOKEN
    return f"{s[:4]}{MASK_TOKEN}{s[-4:]}"


def is_masked_secret(value: str | None) -> bool:
    return bool(value and MASK_TOKEN in value)


def is_encrypted(value: str) -> bool:
    return bool(value and value.startswith(DPAPI_PREFIX))


def encrypt_secret(plain: str) -> str:
    """Encrypt secret locally using Windows DPAPI (bound to current Windows user account)."""
    if not plain:
        return ""
    if is_encrypted(plain):
        return plain
    if sys.platform != "win32" or _CRYPT32 is None or _KERNEL32 is None:
        return plain

    raw = plain.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    CRYPTPROTECT_UI_FORBIDDEN = 0x01
    ok = _CRYPT32.CryptProtectData(
        ctypes.byref(in_blob),
        "TacTrans API Key",
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise RuntimeError("Windows DPAPI 加密 API Key 失败")

    try:
        cipher = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return DPAPI_PREFIX + base64.b64encode(cipher).decode("ascii")
    finally:
        _KERNEL32.LocalFree(out_blob.pbData)


def decrypt_secret_checked(stored: str) -> tuple[str, bool]:
    """Decrypt Windows DPAPI secret and report whether decryption succeeded.

    Returns ``(plaintext, ok)``. For empty strings or legacy plaintext, ``ok`` is True.
    If ``stored`` is DPAPI-encrypted and cannot be decrypted (e.g. different Windows user
    or corrupted ciphertext), returns ``("", False)`` so callers can preserve the original
    ciphertext on disk instead of overwriting it.
    """
    if not stored:
        return "", True
    if not is_encrypted(stored):
        return stored, True
    if sys.platform != "win32" or _CRYPT32 is None or _KERNEL32 is None:
        return "", False

    try:
        cipher = base64.b64decode(stored[len(DPAPI_PREFIX) :])
    except Exception:
        return "", False

    buf = ctypes.create_string_buffer(cipher, len(cipher))
    in_blob = _DATA_BLOB(len(cipher), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()

    CRYPTPROTECT_UI_FORBIDDEN = 0x01
    ok = _CRYPT32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        return "", False

    try:
        plain = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return plain.decode("utf-8"), True
    except Exception:
        return "", False
    finally:
        _KERNEL32.LocalFree(out_blob.pbData)


def decrypt_secret(stored: str) -> str:
    """Decrypt Windows DPAPI secret; transparently returns legacy plaintext if not yet migrated."""
    plain, _ = decrypt_secret_checked(stored)
    return plain
