from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import Future
from datetime import datetime
from typing import Any, Callable
from fastapi import WebSocket


def _consume_future_exception(fut: Future[Any]) -> None:
    try:
        fut.exception()
    except Exception:
        pass


class WsHub:
    """Thread-safe WebSocket broadcaster with recent history replay."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._observer: Callable[[str, dict[str, Any]], None] | None = None
        self.history: dict[str, deque[dict[str, Any]]] = {
            "ocr": deque(maxlen=40),
            "teammate": deque(maxlen=80),
            "voice_out": deque(maxlen=40),
            "quick_text": deque(maxlen=40),
        }

    def set_observer(self, fn: Callable[[str, dict[str, Any]], None]) -> None:
        self._observer = fn

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, ws: WebSocket, subprotocol: str | None = None) -> None:
        await ws.accept(subprotocol=subprotocol)
        self._clients.add(ws)
        await ws.send_json(
            {
                "type": "history_sync",
                "payload": {k: list(v) for k, v in self.history.items()},
            }
        )

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    def record_history(self, bucket: str, item: dict[str, Any]) -> None:
        if bucket in self.history:
            self.history[bucket].append(item)

    def clear_history(self, bucket: str | None = None) -> None:
        if bucket and bucket in self.history:
            self.history[bucket].clear()
        elif bucket is None:
            for q in self.history.values():
                q.clear()

    async def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._observer and event_type not in ("log_entry", "logs_cleared", "audio_in_level", "voice_out_level"):
            try:
                self._observer(event_type, payload)
            except Exception:
                pass
        targets = list(self._clients)
        if not targets:
            return
        msg = {
            "type": event_type,
            "ts": datetime.now().strftime("%H:%M:%S"),
            "payload": payload,
        }
        results = await asyncio.gather(
            *(asyncio.wait_for(ws.send_json(msg), timeout=2.0) for ws in targets),
            return_exceptions=True,
        )
        for ws, res in zip(targets, results):
            if isinstance(res, BaseException):
                self._clients.discard(ws)

    def emit_sync(self, event_type: str, payload: dict[str, Any]) -> None:
        """Safe to call from worker threads (mss, audio callbacks, hotkeys)."""
        if self._loop and self._loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(
                self.broadcast(event_type, payload),
                self._loop,
            )
            fut.add_done_callback(_consume_future_exception)
