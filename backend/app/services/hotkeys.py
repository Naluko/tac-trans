from __future__ import annotations

import asyncio
import ctypes
import inspect
import sys
import threading
from typing import Any, Awaitable, Callable

from pynput import keyboard

from app.config import ConfigManager
from app.services.key_sender import TACTRANS_INJECTED_EXTRA_INFO
from app.services.screen_ocr import ScreenOcrService
from app.services.text_trans import TextTransService
from app.services.voice_out import VoiceOutService
from app.ws_hub import WsHub

_SPECIAL_KEYS = {
    "alt", "alt_l", "alt_r", "ctrl", "ctrl_l", "ctrl_r", "shift", "shift_l", "shift_r",
    "cmd", "win", "tab", "space", "enter", "esc", "backspace", "delete", "insert",
    "home", "end", "page_up", "page_down", "up", "down", "left", "right",
    "caps_lock", "num_lock", "scroll_lock", "pause", "print_screen", "menu",
    *{f"f{i}" for i in range(1, 25)},
}

_MOD_FOLD = {
    "alt_l": "alt",
    "alt_r": "alt",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "shift_l": "shift",
    "shift_r": "shift",
}

if sys.platform == "win32":
    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _USER32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _USER32.GetAsyncKeyState.restype = ctypes.c_short
else:
    _USER32 = None

_MOD_VK_CHECKS = (
    (keyboard.Key.alt, (0x12, 0xA4, 0xA5)),
    (keyboard.Key.ctrl, (0x11, 0xA2, 0xA3)),
    (keyboard.Key.shift, (0x10, 0xA0, 0xA1)),
)


def normalize_hotkey(raw: str) -> str:
    """Accept friendly formats like 'F8', 'Alt+W', '<alt>+w', 'Ctrl+Shift+T' -> pynput format."""
    text = raw.strip().lower()
    if not text:
        return ""
    parts = [p.strip() for p in text.split("+") if p.strip()]
    out: list[str] = []
    for p in parts:
        bare = p.strip("<>")
        bare = {'capslock': 'caps_lock', 'control': 'ctrl', 'escape': 'esc',
                'return': 'enter', 'win': 'cmd'}.get(bare, bare)
        bare = _MOD_FOLD.get(bare, bare)
        if bare in _SPECIAL_KEYS:
            out.append(f"<{bare}>")
        else:
            out.append(bare)
    return "+".join(out)


def validate_hotkey_spec(raw: str) -> str:
    # 空配置表示禁用；不允许无效配置落盘后才发现监听无法注册。
    if not raw.strip():
        return ''
    normalized = normalize_hotkey(raw)
    try:
        if not all(part.strip() for part in raw.split('+')) or not keyboard.HotKey.parse(normalized):
            raise ValueError(raw)
    except ValueError as exc:
        raise ValueError(f'无法识别全局热键：{raw}') from exc
    return normalized


class HotkeyService:
    """Non-intrusive global hotkeys with Hold-to-Talk (PTT) and regular tap hotkeys."""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        ocr: ScreenOcrService,
        voice_out: VoiceOutService,
        text_trans: TextTransService,
        hub: WsHub,
    ) -> None:
        self.cfg_mgr = cfg_mgr
        self.ocr = ocr
        self.voice_out = voice_out
        self.text_trans = text_trans
        self.hub = hub
        self._loop: asyncio.AbstractEventLoop | None = None
        self._listener: keyboard.Listener | None = None
        self._is_real_listener: bool = False
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._pause_count: int = 0
        self._pressed: set[Any] = set()
        self._hotkeys: list[keyboard.HotKey] = []
        self._ptt_bindings: list[tuple[str, frozenset[Any]]] = []
        self._active_ptt: tuple[str, frozenset[Any]] | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _schedule(self, coro_factory: Callable[[], Awaitable[Any]], label: str) -> None:
        if not (self._loop and self._loop.is_running()):
            return

        async def _runner() -> None:
            try:
                await coro_factory()
            except Exception as exc:
                await self.hub.broadcast("toast", {"level": "error", "message": f"{label}失败: {exc}"})

        fut = asyncio.run_coroutine_threadsafe(_runner(), self._loop)
        fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)

    def _start_ptt(self, channel_override: str | None = None) -> None:
        self._schedule(
            lambda: self.voice_out.start_recording_ptt(channel_override),
            "开始录音报点",
        )

    def _stop_ptt(self) -> None:
        self._schedule(
            lambda: self.voice_out.stop_recording_ptt(),
            "发送语音报点",
        )

    def _canonical(self, key: Any) -> Any:
        listener = self._listener
        if listener is not None and hasattr(listener, "canonical"):
            try:
                return listener.canonical(key)
            except Exception:
                return key
        return key

    def _prune_stale_modifiers_locked(self, hotkeys: list[keyboard.HotKey]) -> None:
        """Clear modifier keys in _pressed/HotKey._state if OS reports them no longer held (e.g. Alt+Tab/UAC)."""
        if sys.platform != "win32" or _USER32 is None or not self._is_real_listener:
            return
        for mod_key, vks in _MOD_VK_CHECKS:
            if mod_key in self._pressed:
                if not any(_USER32.GetAsyncKeyState(vk) & 0x8000 for vk in vks):
                    self._pressed.discard(mod_key)
                    for hk in hotkeys:
                        try:
                            hk.release(mod_key)
                        except Exception:
                            pass

    def _on_press(self, key: Any, *_extra: Any, listener_ref: Any = None) -> None:
        with self._state_lock:
            # 验证来源、修改按键状态和投递 PTT 指令必须属于同一次监听会话。
            if listener_ref is not None and listener_ref is not self._listener:
                return
            canon = self._canonical(key)
            self._prune_stale_modifiers_locked(self._hotkeys)
            self._pressed.add(canon)
            if self._active_ptt is None:
                for channel, target_keys in self._ptt_bindings:
                    if target_keys.issubset(self._pressed):
                        self._active_ptt = (channel, target_keys)
                        self._start_ptt(channel)
                        break
            for hk in self._hotkeys:
                try:
                    hk.press(canon)
                except Exception:
                    pass

    def _on_release(self, key: Any, *_extra: Any, listener_ref: Any = None) -> None:
        with self._state_lock:
            if listener_ref is not None and listener_ref is not self._listener:
                return
            canon = self._canonical(key)
            self._pressed.discard(canon)
            if self._active_ptt is not None:
                _, target_keys = self._active_ptt
                if canon in target_keys:
                    self._active_ptt = None
                    self._stop_ptt()
            for hk in self._hotkeys:
                try:
                    hk.release(canon)
                except Exception:
                    pass

    def pause(self) -> None:
        with self._lock:
            self._pause_count += 1
            old = self._stop_locked()
        self._join_listener(old)

    def resume(self) -> None:
        with self._lock:
            if self._pause_count > 0:
                self._pause_count -= 1
            old = self._start_locked() if self._pause_count == 0 else None
        self._join_listener(old)

    def reload(self) -> None:
        """Reload hotkey bindings from config without clearing an active pause refcount."""
        with self._lock:
            old = self._start_locked() if self._pause_count == 0 else None
        self._join_listener(old)

    def start(self) -> None:
        with self._lock:
            self._pause_count = 0
            old = self._start_locked()
        self._join_listener(old)

    @staticmethod
    def _join_listener(old: Any) -> None:
        if old is not None and hasattr(old, "join"):
            try:
                old.join(timeout=1.0)
            except Exception:
                pass

    def _start_locked(self) -> Any:
        old = self._stop_locked()
        # 旧线程由调用者在释放生命周期锁后等待，不阻塞并发启停。
        hk = self.cfg_mgr.config.hotkeys
        if not hk.enabled:
            return old

        tap_candidates: list[tuple[str, str, Callable[[], None]]] = [
            ("即时框选翻译", normalize_hotkey(hk.ocr_snip), lambda: self._schedule(self.ocr.snip_and_translate, "即时框选翻译")),
            (
                "单次快捷键翻译",
                normalize_hotkey(hk.ocr_rescan),
                lambda: self._schedule(
                    lambda: self.ocr.scan_active_region(force=True, via_hotkey=True),
                    "单次快捷键翻译",
                ),
            ),
            (
                "剪贴板互译",
                normalize_hotkey(hk.clip_translate),
                lambda: self._schedule(
                    lambda: self.text_trans.translate_clipboard(self.cfg_mgr.config.voice_out.speech_style),
                    "剪贴板互译",
                ),
            ),
            ("悬浮窗切页", normalize_hotkey(hk.overlay_cycle), lambda: self.hub.emit_sync("overlay_cycle_panel", {})),
        ]
        ptt_candidates: list[tuple[str, str, str]] = [
            ("小队开麦热键", normalize_hotkey(hk.ptt), "channel_1"),
            ("公麦开麦热键", normalize_hotkey(hk.ptt_channel_2), "channel_2"),
        ]

        seen_keys: set[frozenset[Any]] = set()
        hotkeys: list[keyboard.HotKey] = []
        ptt_bindings: list[tuple[str, frozenset[Any]]] = []

        for label, key_str, channel in ptt_candidates:
            if not key_str:
                continue
            try:
                parsed = keyboard.HotKey.parse(key_str)
            except Exception as exc:
                self.hub.emit_sync("toast", {"level": "error", "message": f"热键「{label}」({key_str}) 格式无效，已跳过: {exc}"})
                continue
            combo_set = frozenset(parsed)
            if combo_set in seen_keys:
                self.hub.emit_sync("toast", {"level": "warn", "message": f"热键 {key_str} 冲突，已跳过「{label}」"})
                continue
            seen_keys.add(combo_set)
            ptt_bindings.append((channel, combo_set))

        for label, key_str, cb in tap_candidates:
            if not key_str:
                continue
            try:
                parsed = keyboard.HotKey.parse(key_str)
            except Exception as exc:
                self.hub.emit_sync("toast", {"level": "error", "message": f"热键「{label}」({key_str}) 格式无效，已跳过: {exc}"})
                continue
            combo_set = frozenset(parsed)
            if combo_set in seen_keys:
                self.hub.emit_sync("toast", {"level": "warn", "message": f"热键 {key_str} 冲突，已跳过「{label}」"})
                continue
            seen_keys.add(combo_set)
            hotkeys.append(keyboard.HotKey(parsed, cb))

        if not hotkeys and not ptt_bindings:
            return old

        # Match more specific multi-key combos before shorter subsets
        ptt_bindings.sort(key=lambda item: len(item[1]), reverse=True)

        try:
            listener_cls = keyboard.Listener
            kwargs: dict[str, Any] = {}
            try:
                sig = inspect.signature(listener_cls)
                supports_filter = "win32_event_filter" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                supports_filter = False

            if sys.platform == "win32" and supports_filter:
                def _win32_filter(_msg: int, data: Any) -> bool:
                    # 过滤软件自身 SendInput 注入的按键，防止游戏自动开麦反过来误触发全局热键。
                    return getattr(data, "dwExtraInfo", 0) != TACTRANS_INJECTED_EXTRA_INFO

                kwargs["win32_event_filter"] = _win32_filter

            # 每个闭包只引用本次创建的实例，而不是回调到达时的 self._listener。
            listener = listener_cls(
                on_press=lambda key, *args: self._on_press(key, *args, listener_ref=listener),
                on_release=lambda key, *args: self._on_release(key, *args, listener_ref=listener),
                **kwargs,
            )
            with self._state_lock:
                self._hotkeys = hotkeys
                self._ptt_bindings = ptt_bindings
                self._is_real_listener = supports_filter
                self._listener = listener
            listener.start()
        except Exception as exc:
            self._stop_locked()
            self.hub.emit_sync("toast", {"level": "error", "message": f"全局热键注册失败，请检查按键格式: {exc}"})

        return old

    def _stop_locked(self) -> Any:
        should_stop_ptt = False
        with self._state_lock:
            old = self._listener
            self._listener = None
            self._is_real_listener = False
            self._pressed.clear()
            self._hotkeys = []
            self._ptt_bindings = []
            if self._active_ptt is not None:
                self._active_ptt = None
                should_stop_ptt = True
        if old is not None:
            try:
                old.stop()
            except Exception:
                pass
        if should_stop_ptt:
            self._stop_ptt()
        return old

    def stop(self) -> None:
        with self._lock:
            old = self._stop_locked()
        self._join_listener(old)
