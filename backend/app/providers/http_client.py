from __future__ import annotations

import asyncio

import httpx

_shared_client: httpx.AsyncClient | None = None
_shared_loop: asyncio.AbstractEventLoop | None = None
_stale_clients: list[httpx.AsyncClient] = []


def get_http_client() -> httpx.AsyncClient:
    """Return a lazily initialized shared keep-alive httpx.AsyncClient bound to the current event loop."""
    global _shared_client, _shared_loop
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    loop_changed = (
        current_loop is not None
        and (
            _shared_loop is None
            or _shared_loop is not current_loop
            or _shared_loop.is_closed()
        )
    )
    if _shared_client is None or _shared_client.is_closed or loop_changed:
        old_client = _shared_client
        old_loop = _shared_loop
        if old_client is not None and not old_client.is_closed:
            if old_loop is not None and old_loop is current_loop and not old_loop.is_closed():
                old_loop.create_task(old_client.aclose())
            elif old_loop is not None and old_loop.is_running() and not old_loop.is_closed():
                try:
                    asyncio.run_coroutine_threadsafe(old_client.aclose(), old_loop)
                except RuntimeError:
                    _stale_clients.append(old_client)
            else:
                _stale_clients.append(old_client)
        _shared_client = httpx.AsyncClient(
            limits=httpx.Limits(
                max_keepalive_connections=10,
                max_connections=20,
                keepalive_expiry=45.0,
            ),
            timeout=httpx.Timeout(30.0, connect=10.0),
        )
        _shared_loop = current_loop
    return _shared_client


async def close_http_client() -> None:
    """Close and reset the shared httpx.AsyncClient on application shutdown."""
    global _shared_client, _shared_loop
    client = _shared_client
    _shared_client = None
    _shared_loop = None
    if client is not None and not client.is_closed:
        try:
            await client.aclose()
        except Exception:
            pass
    while _stale_clients:
        stale = _stale_clients.pop()
        if not stale.is_closed:
            try:
                await stale.aclose()
            except Exception:
                pass
