from __future__ import annotations

import ctypes
import sys
import threading
import time
from pathlib import Path
from typing import Any

from app.config import BUNDLE_DIR
from app.services.key_sender import release_all_held_keys


def _resolve_app_icon_path() -> Path:
    if getattr(sys, "frozen", False):
        bundled = BUNDLE_DIR / "app" / "assets" / "tactrans.ico"
        if bundled.is_file():
            return bundled
    return Path(__file__).resolve().parent.parent / "assets" / "tactrans.ico"


APP_ICON_PATH = _resolve_app_icon_path()

_WEBVIEW_WINDOW: Any = None
_UVICORN_SERVER: Any = None
_IS_MAXIMIZED: bool = False
_RESIZE_LOCK = threading.Lock()
_RESIZE_ACTIVE: bool = False
_WINDOW_HICONS: list[int] = []

_VALID_RESIZE_EDGES = {"n", "s", "e", "w", "ne", "nw", "se", "sw"}


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


if sys.platform == "win32":
    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _USER32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _USER32.GetWindowLongW.restype = ctypes.c_long
    _USER32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
    _USER32.SetWindowLongW.restype = ctypes.c_long
    _USER32.SetLayeredWindowAttributes.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_ubyte,
        ctypes.c_uint32,
    ]
    _USER32.SetLayeredWindowAttributes.restype = ctypes.c_bool
    _USER32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    _USER32.GetWindowRect.restype = ctypes.c_bool
    _USER32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    _USER32.GetCursorPos.restype = ctypes.c_bool
    _USER32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _USER32.GetAsyncKeyState.restype = ctypes.c_short
    _USER32.SetWindowPos.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    _USER32.SetWindowPos.restype = ctypes.c_bool
    _USER32.IsZoomed.argtypes = [ctypes.c_void_p]
    _USER32.IsZoomed.restype = ctypes.c_bool
    _USER32.LoadImageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_uint,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    _USER32.LoadImageW.restype = ctypes.c_void_p
    _USER32.SendMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    _USER32.SendMessageW.restype = ctypes.c_ssize_t
    _USER32.DestroyIcon.argtypes = [ctypes.c_void_p]
    _USER32.DestroyIcon.restype = ctypes.c_bool
    _USER32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _USER32.GetSystemMetrics.restype = ctypes.c_int
    _SHELL32 = ctypes.WinDLL("shell32", use_last_error=True)
    _SHELL32.SetCurrentProcessExplicitAppUserModelID.argtypes = [ctypes.c_wchar_p]
    _SHELL32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
    try:
        _USER32.GetDpiForWindow.argtypes = [ctypes.c_void_p]
        _USER32.GetDpiForWindow.restype = ctypes.c_uint
    except AttributeError:
        pass
else:
    _USER32 = None
    _SHELL32 = None


def enable_per_monitor_dpi_awareness() -> None:
    """Enable Per-Monitor v2 DPI awareness before WebView2/mss initialization so physical coords align across monitors."""
    if sys.platform != "win32":
        return
    if _USER32 is not None and hasattr(_USER32, "SetProcessDpiAwarenessContext"):
        try:
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (HANDLE)-4
            if _USER32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        except Exception:
            pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    if _USER32 is not None:
        try:
            _USER32.SetProcessDPIAware()
        except Exception:
            pass


def compute_resized_rect(
    start_rect: tuple[int, int, int, int],
    dx: int,
    dy: int,
    edge: str,
    min_w: int,
    min_h: int,
) -> tuple[int, int, int, int]:
    """Compute (left, top, width, height) from initial (left, top, right, bottom) and cursor delta."""
    left, top, right, bottom = start_rect
    if "w" in edge:
        left = min(left + dx, right - min_w)
    if "e" in edge:
        right = max(right + dx, left + min_w)
    if "n" in edge:
        top = min(top + dy, bottom - min_h)
    if "s" in edge:
        bottom = max(bottom + dy, top + min_h)
    return left, top, right - left, bottom - top


def _is_window_maximized(hwnd: int | None) -> bool:
    if sys.platform == "win32" and _USER32 is not None and hwnd:
        try:
            return bool(_USER32.IsZoomed(hwnd))
        except Exception:
            pass
    return _IS_MAXIMIZED


def register_webview_window(win: Any, server: Any = None) -> None:
    global _WEBVIEW_WINDOW, _UVICORN_SERVER
    _WEBVIEW_WINDOW = win
    _UVICORN_SERVER = server


def _get_webview_hwnd() -> int | None:
    if _WEBVIEW_WINDOW is None:
        return None
    try:
        native = getattr(_WEBVIEW_WINDOW, "native", None)
        if native is not None and hasattr(native, "Handle"):
            return int(native.Handle.ToInt64())
    except Exception:
        pass
    return None


def set_process_app_user_model_id(app_id: str = "TacTrans.Desktop.App") -> bool:
    """Set explicit Windows AppUserModelID so the taskbar uses TacTrans's icon instead of python.exe."""
    if sys.platform != "win32" or _SHELL32 is None:
        return False
    try:
        return _SHELL32.SetCurrentProcessExplicitAppUserModelID(app_id) == 0
    except Exception:
        return False


def apply_window_icon(icon_path: Path | str | None = None) -> bool:
    """Apply multi-size .ico to the active Win32 window via WM_SETICON (small & big)."""
    global _WINDOW_HICONS
    if sys.platform != "win32" or _USER32 is None:
        return False

    path = Path(icon_path) if icon_path is not None else APP_ICON_PATH
    if not path.is_file():
        return False

    hwnd = _get_webview_hwnd()
    if not hwnd:
        return False

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    WM_SETICON = 0x0080
    ICON_SMALL = 0
    ICON_BIG = 1
    SM_CXICON, SM_CYICON = 11, 12
    SM_CXSMICON, SM_CYSMICON = 49, 50

    sm_w = max(16, int(_USER32.GetSystemMetrics(SM_CXSMICON) or 16))
    sm_h = max(16, int(_USER32.GetSystemMetrics(SM_CYSMICON) or 16))
    lg_w = max(32, int(_USER32.GetSystemMetrics(SM_CXICON) or 32))
    lg_h = max(32, int(_USER32.GetSystemMetrics(SM_CYICON) or 32))

    h_small = _USER32.LoadImageW(None, str(path), IMAGE_ICON, sm_w, sm_h, LR_LOADFROMFILE)
    h_big = _USER32.LoadImageW(None, str(path), IMAGE_ICON, lg_w, lg_h, LR_LOADFROMFILE)

    new_icons: list[int] = []
    if h_small:
        _USER32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, int(h_small))
        new_icons.append(int(h_small))
    if h_big:
        _USER32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, int(h_big))
        new_icons.append(int(h_big))

    if not new_icons:
        return False

    old_icons = _WINDOW_HICONS
    _WINDOW_HICONS = new_icons
    for old_h in old_icons:
        try:
            _USER32.DestroyIcon(old_h)
        except Exception:
            pass
    return True


def _apply_opacity(hwnd: int, opacity: float) -> float:
    if sys.platform != "win32" or _USER32 is None or not hwnd:
        return 1.0

    GWL_EXSTYLE = -20
    WS_EX_LAYERED = 0x00080000
    LWA_ALPHA = 0x00000002
    ctypes.set_last_error(0)
    ex_style = _USER32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if ex_style == 0 and ctypes.get_last_error() != 0:
        return 1.0
    if not (ex_style & WS_EX_LAYERED):
        ctypes.set_last_error(0)
        if _USER32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_LAYERED) == 0 and ctypes.get_last_error() != 0:
            return 1.0
    alpha = max(110, min(255, int(round(opacity * 255))))
    if not _USER32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA):
        return 1.0
    return round(alpha / 255.0, 2)


def configure_overlay_window(
    overlay: bool,
    topmost: bool = True,
    opacity: float = 0.92,
    width: int | None = None,
    height: int | None = None,
    chrome_top: int | None = None,
) -> dict[str, Any]:
    """Configure native frameless pywebview window for floating overlay or normal 4-panel mode."""
    global _IS_MAXIMIZED
    del chrome_top  # No browser chrome exists in native frameless WebView2!

    if _WEBVIEW_WINDOW is None:
        return {"ok": False, "reason": "not_desktop_mode"}

    hwnd = _get_webview_hwnd()
    if overlay and _is_window_maximized(hwnd):
        try:
            _WEBVIEW_WINDOW.restore()
        except Exception:
            pass
        _IS_MAXIMIZED = False

    target_w = width if width is not None else (520 if overlay else 920)
    target_h = height if height is not None else (390 if overlay else 720)
    want_topmost = bool(overlay and topmost)
    errors: list[str] = []

    if target_w > 0 and target_h > 0:
        try:
            _WEBVIEW_WINDOW.resize(int(target_w), int(target_h))
        except Exception as exc:
            errors.append(f"resize: {exc}")

    # 先 resize 后置顶，并在 Win32 上用 SetWindowPos(SWP_NOACTIVATE) 保证不丢 Z-order 且不抢夺游戏焦点。
    hwnd = hwnd or _get_webview_hwnd()
    if sys.platform == "win32" and _USER32 is not None and hwnd:
        HWND_TOPMOST = ctypes.c_void_p(-1)
        HWND_NOTOPMOST = ctypes.c_void_p(-2)
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        z_after = HWND_TOPMOST if want_topmost else HWND_NOTOPMOST
        if not _USER32.SetWindowPos(hwnd, z_after, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE):
            errors.append("SetWindowPos_topmost_failed")
    else:
        try:
            _WEBVIEW_WINDOW.on_top = want_topmost
        except Exception as exc:
            errors.append(f"on_top: {exc}")

    applied_opacity = _apply_opacity(hwnd, opacity if overlay else 1.0) if hwnd else 1.0
    result: dict[str, Any] = {
        "ok": len(errors) == 0,
        "overlay": overlay,
        "topmost": want_topmost,
        "opacity": applied_opacity,
        "width": target_w,
        "height": target_h,
    }
    if errors:
        result["error"] = "; ".join(errors)
    return result


def start_window_resize(edge: str) -> dict[str, Any]:
    """Track mouse drag on a frameless edge/corner and resize the native Win32 window smoothly."""
    global _RESIZE_ACTIVE
    if edge not in _VALID_RESIZE_EDGES:
        return {"ok": False, "reason": f"invalid edge: {edge}"}
    if _WEBVIEW_WINDOW is None:
        return {"ok": False, "reason": "not_desktop_mode"}
    if sys.platform != "win32" or _USER32 is None:
        return {"ok": False, "reason": "unsupported_platform"}

    hwnd = _get_webview_hwnd()
    if not hwnd:
        return {"ok": False, "reason": "no_hwnd"}
    if _is_window_maximized(hwnd):
        return {"ok": False, "reason": "maximized"}

    with _RESIZE_LOCK:
        if _RESIZE_ACTIVE:
            return {"ok": False, "reason": "resize_in_progress"}
        _RESIZE_ACTIVE = True

    try:
        rect = _RECT()
        pt0 = _POINT()
        if not _USER32.GetWindowRect(hwnd, ctypes.byref(rect)) or not _USER32.GetCursorPos(ctypes.byref(pt0)):
            with _RESIZE_LOCK:
                _RESIZE_ACTIVE = False
            return {"ok": False, "reason": "win32_query_failed"}

        start_rect = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        start_x, start_y = int(pt0.x), int(pt0.y)
        try:
            dpi = int(_USER32.GetDpiForWindow(hwnd)) if hasattr(_USER32, "GetDpiForWindow") else 96
            scale = max(1.0, dpi / 96.0)
        except Exception:
            scale = 1.0
        min_w = int(round(360 * scale))
        min_h = int(round(260 * scale))
        SM_SWAPBUTTON = 23
        primary_vk = 0x02 if _USER32.GetSystemMetrics(SM_SWAPBUTTON) else 0x01

        def _worker() -> None:
            global _RESIZE_ACTIVE
            assert _USER32 is not None
            SWP_NOZORDER = 0x0004
            SWP_NOACTIVATE = 0x0010
            flags = SWP_NOZORDER | SWP_NOACTIVATE
            prev = (
                start_rect[0],
                start_rect[1],
                start_rect[2] - start_rect[0],
                start_rect[3] - start_rect[1],
            )
            deadline = time.monotonic() + 60.0
            pt = _POINT()
            try:
                while time.monotonic() < deadline:
                    if not (_USER32.GetAsyncKeyState(primary_vk) & 0x8000):
                        break
                    if not _USER32.GetCursorPos(ctypes.byref(pt)):
                        break
                    nxt = compute_resized_rect(
                        start_rect,
                        int(pt.x) - start_x,
                        int(pt.y) - start_y,
                        edge,
                        min_w,
                        min_h,
                    )
                    if nxt != prev:
                        if not _USER32.SetWindowPos(hwnd, None, nxt[0], nxt[1], nxt[2], nxt[3], flags):
                            break
                        prev = nxt
                    time.sleep(0.008)
            except Exception:
                pass
            finally:
                with _RESIZE_LOCK:
                    _RESIZE_ACTIVE = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "edge": edge}
    except Exception as exc:
        with _RESIZE_LOCK:
            _RESIZE_ACTIVE = False
        return {"ok": False, "reason": f"resize_start_failed: {exc}"}


def perform_window_action(action: str) -> dict[str, Any]:
    global _IS_MAXIMIZED
    if _WEBVIEW_WINDOW is None:
        return {"ok": False, "reason": "not_desktop_mode"}

    if action == "minimize":
        _WEBVIEW_WINDOW.minimize()
        return {"ok": True, "action": "minimize"}
    if action == "toggle_maximize":
        hwnd = _get_webview_hwnd()
        if _is_window_maximized(hwnd):
            _WEBVIEW_WINDOW.restore()
            _IS_MAXIMIZED = False
        else:
            _WEBVIEW_WINDOW.maximize()
            _IS_MAXIMIZED = True
        return {"ok": True, "maximized": _IS_MAXIMIZED}
    if action == "close":
        try:
            release_all_held_keys()
        except Exception:
            pass
        if _UVICORN_SERVER is not None:
            _UVICORN_SERVER.should_exit = True
        _WEBVIEW_WINDOW.destroy()
        return {"ok": True, "action": "close"}
    return {"ok": False, "reason": f"unknown action: {action}"}
