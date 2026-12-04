from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from contextlib import contextmanager
from typing import Iterator

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0
TACTRANS_INJECTED_EXTRA_INFO = 0x54414354  # "TACT"
_LOGGER = logging.getLogger(__name__)

_SPECIAL_VK: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "caps_lock": 0x14,
    "capslock": 0x14,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "insert": 0x2D,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "page_up": 0x21,
    "page_down": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "`": 0xC0,
    "~": 0xC0,
    "-": 0xBD,
    "_": 0xBD,
    "=": 0xBB,
    "+": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}

_EXTENDED_VKS: set[int] = {
    0x2D,  # insert
    0x2E,  # delete
    0x24,  # home
    0x23,  # end
    0x21,  # page_up
    0x22,  # page_down
    0x26,  # up
    0x28,  # down
    0x25,  # left
    0x27,  # right
}


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", _KEYBDINPUT),
        ("mi", _MOUSEINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("ii", _INPUT_UNION),
    ]


if sys.platform == "win32":
    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _USER32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(_INPUT), ctypes.c_int]
    _USER32.SendInput.restype = ctypes.c_uint
    _USER32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
    _USER32.MapVirtualKeyW.restype = ctypes.c_uint
    _USER32.VkKeyScanW.argtypes = [ctypes.c_wchar]
    _USER32.VkKeyScanW.restype = ctypes.c_short
else:
    _USER32 = None

_HELD_LOCK = threading.Lock()
_HELD_KEYS: dict[tuple[int, int], int] = {}


def resolve_vk_and_scan(key_name: str) -> tuple[int, int] | None:
    """Resolve key name like 'k', 'l', 'F8', '<space>' to (vk_code, hardware_scancode)."""
    if sys.platform != "win32" or _USER32 is None:
        return None
    k = key_name.strip().lower().strip("<>")
    if not k:
        return None

    vk: int | None = None
    if k in _SPECIAL_VK:
        vk = _SPECIAL_VK[k]
    elif len(k) == 1 and "a" <= k <= "z":
        vk = ord(k.upper())
    elif len(k) == 1 and "0" <= k <= "9":
        vk = ord(k)
    elif len(k) == 1:
        try:
            res = _USER32.VkKeyScanW(ctypes.c_wchar(k))
            if res != -1:
                vk = int(res) & 0xFF
        except Exception:
            vk = None
    if not vk:
        _LOGGER.warning("无法解析游戏按键名: %r", key_name)
        return None

    scan = int(_USER32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC))
    return vk, scan


def _build_key_flags(vk: int, scan: int, key_up: bool = False) -> int:
    flags = KEYEVENTF_SCANCODE if scan else 0
    if vk in _EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP
    return flags


def _send_key_event(vk: int, scan: int, key_up: bool = False) -> bool:
    if sys.platform != "win32" or _USER32 is None:
        return False

    flags = _build_key_flags(vk, scan, key_up=key_up)
    inp = _INPUT(
        type=INPUT_KEYBOARD,
        ii=_INPUT_UNION(
            ki=_KEYBDINPUT(
                wVk=0 if scan else vk,
                wScan=scan,
                dwFlags=flags,
                time=0,
                dwExtraInfo=TACTRANS_INJECTED_EXTRA_INFO,
            )
        ),
    )
    sent = _USER32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
    if sent != 1:
        _LOGGER.warning("SendInput 发送按键失败 (vk=0x%X, key_up=%s)", vk, key_up)
        return False
    return True


def release_all_held_keys() -> None:
    """Ensure any PTT key currently held down is released before shutdown."""
    with _HELD_LOCK:
        items = list(_HELD_KEYS.items())
        _HELD_KEYS.clear()
        for (vk, scan), count in items:
            if count > 0:
                try:
                    _send_key_event(vk, scan, key_up=True)
                except Exception:
                    pass


@contextmanager
def hold_game_ptt_key(
    key_name: str | None,
    lead_ms: int = 130,
    tail_ms: int = 180,
    stop_event: threading.Event | None = None,
) -> Iterator[bool]:
    """Holds a hardware-scancode key during TTS playback and guarantees release on exit."""
    if not key_name or sys.platform != "win32":
        yield False
        return

    resolved = resolve_vk_and_scan(key_name)
    if not resolved:
        yield False
        return

    vk, scan = resolved
    with _HELD_LOCK:
        cur = _HELD_KEYS.get((vk, scan), 0)
        if cur == 0:
            pressed = _send_key_event(vk, scan, key_up=False)
            if pressed:
                _HELD_KEYS[(vk, scan)] = 1
        else:
            _HELD_KEYS[(vk, scan)] = cur + 1
            pressed = True
    try:
        if pressed and lead_ms > 0:
            if stop_event is not None:
                stop_event.wait(lead_ms / 1000.0)
            else:
                time.sleep(lead_ms / 1000.0)
        yield pressed
    finally:
        if pressed:
            if tail_ms > 0 and (stop_event is None or not stop_event.is_set()):
                if stop_event is not None:
                    stop_event.wait(tail_ms / 1000.0)
                else:
                    time.sleep(tail_ms / 1000.0)
            with _HELD_LOCK:
                cur = _HELD_KEYS.get((vk, scan), 0)
                if cur <= 1:
                    _HELD_KEYS.pop((vk, scan), None)
                    if cur == 1:
                        _send_key_event(vk, scan, key_up=True)
                else:
                    _HELD_KEYS[(vk, scan)] = cur - 1
