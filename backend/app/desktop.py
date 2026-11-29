from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time

import uvicorn
import webview

from app.main import app as fastapi_app
from app.security import get_session_token, set_desktop_private_auth
from app.services.key_sender import release_all_held_keys
from app.services.window_ctrl import register_webview_window


class _DesktopBridge:
    """Private pywebview JS API bridge exposing only the local session token to the embedded WebView2."""

    def get_session_token(self) -> str:
        return get_session_token()


def _is_port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def _wait_port(host: str, port: int, server_thread: threading.Thread, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_port_open(host, port):
            return
        if not server_thread.is_alive():
            raise RuntimeError(f"本地引擎未能启动，端口 {port} 可能已被占用")
        time.sleep(0.08)
    raise RuntimeError(f"等待本地引擎端口 {port} 启动超时")


def main() -> None:
    parser = argparse.ArgumentParser(description="TacTrans Native Desktop App")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--width", type=int, default=920)
    parser.add_argument("--height", type=int, default=720)
    args = parser.parse_args()

    if _is_port_open(args.host, args.port):
        print(f"[错误] 端口 {args.host}:{args.port} 已被占用，请先关闭旧的 TacTrans 进程或改用其他端口。", file=sys.stderr)
        sys.exit(1)

    set_desktop_private_auth(True)

    config = uvicorn.Config(
        fastapi_app,
        host=args.host,
        port=args.port,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    try:
        _wait_port(args.host, args.port, server_thread)
    except RuntimeError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        server.should_exit = True
        sys.exit(1)

    url = f"http://{args.host}:{args.port}"

    win = webview.create_window(
        title="TacTrans — 游戏实时战术翻译控制台",
        url=url,
        js_api=_DesktopBridge(),
        width=args.width,
        height=args.height,
        min_size=(360, 260),
        frameless=True,
        easy_drag=False,
        resizable=True,
        background_color="#020617",
    )
    register_webview_window(win, server)

    try:
        webview.start(gui="edgechromium", debug=False)
    finally:
        try:
            release_all_held_keys()
        except Exception:
            pass
        server.should_exit = True
        server_thread.join(timeout=3.0)
        if server_thread.is_alive():
            os._exit(0)


if __name__ == "__main__":
    main()
