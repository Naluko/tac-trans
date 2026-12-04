from __future__ import annotations

import argparse
import ctypes
import multiprocessing
import os
import socket
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from app.security import get_session_token, set_desktop_private_auth


def _ensure_stdio_streams() -> None:
    """Ensure stdout/stderr are non-None under windowless PyInstaller (console=False)."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _show_startup_error(msg: str) -> None:
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        try:
            ctypes.WinDLL("user32", use_last_error=True).MessageBoxW(
                None, msg, "TacTrans 启动失败", 0x10
            )
            return
        except Exception:
            pass
    print(f"[错误] {msg}", file=sys.stderr)


class _DesktopBridge:
    """Private pywebview JS API bridge exposing only the local session token to the embedded WebView2."""

    def __init__(self, window: Any = None, allowed_origin: str | None = None) -> None:
        self._window = window
        self._allowed_origin = allowed_origin

    def _attach(self, window: Any, allowed_origin: str) -> None:
        # pywebview 跳过私有方法；只有 Python 启动代码可以绑定受信窗口。
        self._window = window
        self._allowed_origin = allowed_origin

    def get_session_token(self) -> str:
        if self._window is None or not self._allowed_origin:
            return ""
        try:
            current = urlsplit(self._window.get_current_url() or "")
            expected = urlsplit(self._allowed_origin)
            if (current.scheme, current.hostname, current.port) != (
                expected.scheme, expected.hostname, expected.port
            ):
                return ""
        except Exception:
            # 窗口可能已销毁，URL 也可能含无效端口；无法核实来源时拒绝发放令牌。
            return ""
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
    multiprocessing.freeze_support()

    parser = argparse.ArgumentParser(description="TacTrans Native Desktop App")
    parser.add_argument("--screen-selector", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--width", type=int, default=920)
    parser.add_argument("--height", type=int, default=720)
    args = parser.parse_args()

    # 框选子进程保留原始管道，并在导入主服务、音频及窗口依赖前退出。
    if args.screen_selector:
        from app.services.screen_selector import main as selector_main

        raise SystemExit(selector_main())

    host_clean = (args.host or "").strip().lower()
    if host_clean not in ("127.0.0.1", "localhost"):
        _show_startup_error(f"安全限制：桌面端仅允许绑定本机回环地址 (127.0.0.1 / localhost)，拒绝 --host {args.host}")
        sys.exit(1)
    args.host = host_clean

    import uvicorn
    import webview

    from app.main import app as fastapi_app
    from app.services.key_sender import release_all_held_keys
    from app.services.window_ctrl import (
        APP_ICON_PATH,
        apply_window_icon,
        enable_per_monitor_dpi_awareness,
        register_webview_window,
        set_process_app_user_model_id,
    )

    had_no_stderr = sys.stderr is None
    _ensure_stdio_streams()
    enable_per_monitor_dpi_awareness()
    set_process_app_user_model_id("TacTrans.Desktop.App")

    if _is_port_open(args.host, args.port):
        _show_startup_error(
            f"端口 {args.host}:{args.port} 已被占用，请先关闭旧的 TacTrans 进程或改用其他端口。"
        )
        sys.exit(1)

    set_desktop_private_auth(True)

    uvicorn_kwargs: dict[str, object] = {
        "host": args.host,
        "port": args.port,
        "log_level": "warning",
    }
    if getattr(sys, "frozen", False) or had_no_stderr:
        uvicorn_kwargs["log_config"] = None

    config = uvicorn.Config(fastapi_app, **uvicorn_kwargs)  # type: ignore[arg-type]
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    try:
        _wait_port(args.host, args.port, server_thread)
    except RuntimeError as exc:
        _show_startup_error(str(exc))
        server.should_exit = True
        sys.exit(1)

    url = f"http://{args.host}:{args.port}"
    bridge = _DesktopBridge()

    win = webview.create_window(
        title="TacTrans — 游戏实时战术翻译控制台",
        url=url,
        js_api=bridge,
        width=args.width,
        height=args.height,
        min_size=(360, 260),
        frameless=True,
        easy_drag=False,
        resizable=True,
        background_color="#020617",
    )
    bridge._attach(win, url)
    register_webview_window(win, server)

    icon_arg = str(APP_ICON_PATH) if APP_ICON_PATH.is_file() else None
    if icon_arg is not None:
        try:
            win.events.shown += lambda: apply_window_icon(APP_ICON_PATH)
        except Exception:
            pass

    try:
        webview.start(gui="edgechromium", debug=False, icon=icon_arg)
    finally:
        try:
            release_all_held_keys()
        except Exception:
            pass
        server.should_exit = True
        server_thread.join(timeout=3.0)
        try:
            release_all_held_keys()
        except Exception:
            pass
        if server_thread.is_alive():
            os._exit(0)


if __name__ == "__main__":
    main()
