from __future__ import annotations

import asyncio
import threading
from typing import Any, Awaitable, Callable

from pynput import keyboard

from app.config import ConfigManager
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

    def _on_press(self, key: Any) -> None:
        canon = self._canonical(key)
        start_channel: str | None = None
        with self._state_lock:
            self._pressed.add(canon)
            hotkeys = list(self._hotkeys)
            if self._active_ptt is None:
                for channel, target_keys in self._ptt_bindings:
                    if target_keys.issubset(self._pressed):
                        self._active_ptt = (channel, target_keys)
                        start_channel = channel
                        break
        for hk in hotkeys:
            try:
                hk.press(canon)
            except Exception:
                pass
        if start_channel is not None:
            self._start_ptt(start_channel)

    def _on_release(self, key: Any) -> None:
        canon = self._canonical(key)
        should_stop_ptt = False
        with self._state_lock:
            self._pressed.discard(canon)
            hotkeys = list(self._hotkeys)
            if self._active_ptt is not None:
                _, target_keys = self._active_ptt
                if canon in target_keys:
                    self._active_ptt = None
                    should_stop_ptt = True
        for hk in hotkeys:
            try:
                hk.release(canon)
            except Exception:
                pass
        if should_stop_ptt:
            self._stop_ptt()

    def pause(self) -> None:
        with self._lock:
            self._pause_count += 1
            self._stop_locked()

    def resume(self) -> None:
        with self._lock:
            if self._pause_count > 0:
                self._pause_count -= 1
            if self._pause_count == 0:
                self._start_locked()

    def start(self) -> None:
        with self._lock:
            self._pause_count = 0
            self._start_locked()

    def _start_locked(self) -> None:
        self._stop_locked()
        hk = self.cfg_mgr.config.hotkeys
        if not hk.enabled:
            return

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

        seen_keys: set[str] = set()
        hotkeys: list[keyboard.HotKey] = []
        ptt_bindings: list[tuple[str, frozenset[Any]]] = []

        for label, key_str, channel in ptt_candidates:
            if not key_str:
                continue
            if key_str in seen_keys:
                self.hub.emit_sync("toast", {"level": "warn", "message": f"热键 {key_str} 冲突，已跳过「{label}」"})
                continue
            try:
                parsed = keyboard.HotKey.parse(key_str)
                seen_keys.add(key_str)
                ptt_bindings.append((channel, frozenset(parsed)))
            except Exception as exc:
                self.hub.emit_sync("toast", {"level": "error", "message": f"热键「{label}」({key_str}) 格式无效，已跳过: {exc}"})

        for label, key_str, cb in tap_candidates:
            if not key_str:
                continue
            if key_str in seen_keys:
                self.hub.emit_sync("toast", {"level": "warn", "message": f"热键 {key_str} 冲突，已跳过「{label}」"})
                continue
            try:
                parsed = keyboard.HotKey.parse(key_str)
                seen_keys.add(key_str)
                hotkeys.append(keyboard.HotKey(parsed, cb))
            except Exception as exc:
                self.hub.emit_sync("toast", {"level": "error", "message": f"热键「{label}」({key_str}) 格式无效，已跳过: {exc}"})

        if not hotkeys and not ptt_bindings:
            return

        # Match more specific multi-key combos before shorter subsets
        ptt_bindings.sort(key=lambda item: len(item[1]), reverse=True)

        with self._state_lock:
            self._pressed.clear()
            self._active_ptt = None
            self._hotkeys = hotkeys
            self._ptt_bindings = ptt_bindings

        try:
            self._listener = keyboard.Listener(on_press=self._on_press, on_release=self._on_release)
            self._listener.start()
        except Exception as exc:
            with self._state_lock:
                self._hotkeys = []
                self._ptt_bindings = []
            self._listener = None
            self.hub.emit_sync("toast", {"level": "error", "message": f"全局热键注册失败，请检查按键格式: {exc}"})

    def _stop_locked(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
        should_stop_ptt = False
        with self._state_lock:
            self._pressed.clear()
            self._hotkeys = []
            self._ptt_bindings = []
            if self._active_ptt is not None:
                self._active_ptt = None
                should_stop_ptt = True
        if should_stop_ptt:
            self._stop_ptt()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()
