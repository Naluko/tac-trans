from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from fastapi import WebSocket

_LOW_PRIORITY_EVENTS = frozenset({"audio_in_level", "voice_out_level"})


def _consume_future_exception(fut: Future[Any]) -> None:
    try:
        fut.exception()
    except Exception:
        pass


@dataclass
class _ClientState:
    ws: WebSocket
    queue: asyncio.Queue[dict[str, Any]]
    writer_task: asyncio.Task[None] | None = None


class WsHub:
    """Thread-safe WebSocket broadcaster with per-client bounded queues and recent history replay."""

    def __init__(self, max_queue: int = 128) -> None:
        self._clients: dict[WebSocket, _ClientState] = {}
        self._max_queue = max(16, int(max_queue))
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

    def unbind_loop(self) -> None:
        self._loop = None

    async def _close_ws_quietly(self, ws: WebSocket) -> None:
        try:
            await ws.close(code=1001)
        except Exception:
            pass

    async def _writer_loop(self, state: _ClientState) -> None:
        ws = state.ws
        try:
            while True:
                msg = await state.queue.get()
                try:
                    await asyncio.wait_for(ws.send_json(msg), timeout=2.0)
                finally:
                    state.queue.task_done()
        except asyncio.CancelledError:
            raise
        except Exception:
            self._clients.pop(ws, None)
            await self._close_ws_quietly(ws)

    async def connect(self, ws: WebSocket, subprotocol: str | None = None) -> None:
        await ws.accept(subprotocol=subprotocol)
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue)
        q.put_nowait(
            {
                "type": "history_sync",
                "payload": {k: list(v) for k, v in self.history.items()},
            }
        )
        state = _ClientState(ws=ws, queue=q)
        self._clients[ws] = state
        state.writer_task = asyncio.create_task(self._writer_loop(state))

    def disconnect(self, ws: WebSocket) -> None:
        state = self._clients.pop(ws, None)
        if state is not None and state.writer_task is not None and not state.writer_task.done():
            state.writer_task.cancel()

    def record_history(self, bucket: str, item: dict[str, Any]) -> None:
        if bucket in self.history:
            self.history[bucket].append(item)

    def clear_history(self, bucket: str | None = None) -> None:
        if bucket and bucket in self.history:
            self.history[bucket].clear()
        elif bucket is None:
            for q in self.history.values():
                q.clear()

    def _enqueue_or_evict(self, state: _ClientState, event_type: str, msg: dict[str, Any]) -> None:
        try:
            state.queue.put_nowait(msg)
            return
        except asyncio.QueueFull:
            # 高频电平帧允许在慢客户端队列满时直接丢弃；普通业务消息满队则踢除慢客户端防止内存与延迟堆积。
            if event_type in _LOW_PRIORITY_EVENTS:
                return
            self.disconnect(state.ws)
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._close_ws_quietly(state.ws))
            except RuntimeError:
                pass

    async def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._observer and event_type not in ("log_entry", "logs_cleared", "audio_in_level", "voice_out_level"):
            try:
                self._observer(event_type, payload)
            except Exception:
                pass
        targets = list(self._clients.values())
        if not targets:
            return
        msg = {
            "type": event_type,
            "ts": datetime.now().strftime("%H:%M:%S"),
            "payload": payload,
        }
        for state in targets:
            if state.ws in self._clients:
                self._enqueue_or_evict(state, event_type, msg)

    def emit_sync(self, event_type: str, payload: dict[str, Any]) -> None:
        """Safe to call from worker threads (mss, audio callbacks, hotkeys)."""
        loop = self._loop
        if loop and loop.is_running():
            coro = self.broadcast(event_type, payload)
            try:
                fut = asyncio.run_coroutine_threadsafe(coro, loop)
                fut.add_done_callback(_consume_future_exception)
            except RuntimeError:
                coro.close()
