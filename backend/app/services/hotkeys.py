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
        if bare == "control":
            bare = "ctrl"
        if bare in _SPECIAL_KEYS:
            out.append(f"<{bare}>")
        else:
            out.append(bare)
    return "+".join(out)


class HotkeyService:
    """Non-intrusive global hotkeys (works even when the game has focus on the primary display)."""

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
        self._listener: keyboard.GlobalHotKeys | None = None
        self._lock = threading.Lock()
        self._pause_count: int = 0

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

        candidates: list[tuple[str, str, Callable[[], None]]] = [
            ("即时框选翻译", normalize_hotkey(hk.ocr_snip), lambda: self._schedule(self.ocr.snip_and_translate, "即时框选翻译")),
            (
                "单次快捷键翻译",
                normalize_hotkey(hk.ocr_rescan),
                lambda: self._schedule(
                    lambda: self.ocr.scan_active_region(force=True, via_hotkey=True),
                    "单次快捷键翻译",
                ),
            ),
            ("小队开麦热键", normalize_hotkey(hk.ptt), lambda: self._toggle_ptt("channel_1")),
            ("公麦开麦热键", normalize_hotkey(hk.ptt_channel_2), lambda: self._toggle_ptt("channel_2")),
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

        mapping: dict[str, Callable[[], None]] = {}
        for label, key_str, cb in candidates:
            if not key_str:
                continue
            if key_str in mapping:
                self.hub.emit_sync("toast", {"level": "warn", "message": f"热键 {key_str} 冲突，已跳过「{label}」"})
                continue
            try:
                keyboard.HotKey.parse(key_str)
                mapping[key_str] = cb
            except Exception as exc:
                self.hub.emit_sync("toast", {"level": "error", "message": f"热键「{label}」({key_str}) 格式无效，已跳过: {exc}"})

        if not mapping:
            return

        try:
            self._listener = keyboard.GlobalHotKeys(mapping)
            self._listener.start()
        except Exception as exc:
            self.hub.emit_sync("toast", {"level": "error", "message": f"全局热键注册失败，请检查按键格式: {exc}"})

    def _toggle_ptt(self, channel_override: str | None = None) -> None:
        self._schedule(
            lambda: self.voice_out.toggle_recording(channel_override),
            "语音报点",
        )

    def _stop_locked(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()
