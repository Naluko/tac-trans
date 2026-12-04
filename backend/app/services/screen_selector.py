from __future__ import annotations

import ctypes
import json
import sys
import tkinter as tk

import mss


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


if sys.platform == "win32":
    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _USER32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    _USER32.GetAncestor.restype = ctypes.c_void_p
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
    _USER32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    _USER32.GetCursorPos.restype = ctypes.c_bool
    _USER32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _USER32.GetAsyncKeyState.restype = ctypes.c_short
else:
    _USER32 = None


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    if _USER32 is not None and hasattr(_USER32, "SetProcessDpiAwarenessContext"):
        try:
            if _USER32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        except Exception:
            pass
    try:
        # Per-Monitor DPI Aware v2 so Win32 & mss share exact 1:1 physical coordinates
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            if _USER32 is not None:
                _USER32.SetProcessDPIAware()
        except Exception:
            pass


def _get_cursor_pos() -> tuple[int, int]:
    pt = _POINT()
    if _USER32 is not None:
        _USER32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def _force_win32_bounds(root: tk.Tk, left: int, top: int, width: int, height: int) -> None:
    """Use 64-bit Win32 SetWindowPos on GA_ROOT HWND so negative virtual-desktop coords (e.g. top=-953) are exact."""
    if sys.platform != "win32" or _USER32 is None:
        root.geometry(f"{width}x{height}+{left}+{top}")
        return

    root.update()
    GA_ROOT = 2
    top_hwnd = _USER32.GetAncestor(root.winfo_id(), GA_ROOT) or root.winfo_id()
    HWND_TOPMOST = ctypes.c_void_p(-1)
    SWP_SHOWWINDOW = 0x0040
    _USER32.SetWindowPos(
        top_hwnd,
        HWND_TOPMOST,
        int(left),
        int(top),
        int(width),
        int(height),
        SWP_SHOWWINDOW,
    )
    root.update()


def run_selector() -> dict[str, int] | None:
    _enable_dpi_awareness()
    with mss.MSS() as sct:
        virt = sct.monitors[0]
        v_left = int(virt["left"])
        v_top = int(virt["top"])
        v_width = int(virt["width"])
        v_height = int(virt["height"])
        monitors = list(sct.monitors[1:])

    result: dict[str, int] | None = None

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.30)
    root.configure(bg="#020617")
    # Set rough initial size then enforce exact Win32 virtual desktop rect (handles negative coords!)
    root.geometry(f"{v_width}x{v_height}+0+0")
    _force_win32_bounds(root, v_left, v_top, v_width, v_height)
    root.lift()
    root.focus_force()

    canvas = tk.Canvas(
        root,
        bg="#020617",
        highlightthickness=0,
        cursor="crosshair",
    )
    canvas.pack(fill=tk.BOTH, expand=True)

    # Draw instruction banner on every monitor so it's visible on both primary and secondary displays
    for mon in monitors:
        bx = int(mon["left"] - v_left + mon["width"] // 2)
        by = int(mon["top"] - v_top + 60)
        canvas.create_rectangle(
            bx - 290,
            by - 24,
            bx + 290,
            by + 24,
            fill="#0f172a",
            outline="#22d3ee",
            width=2,
        )
        canvas.create_text(
            bx,
            by,
            text="按住左键拖动框选英文区域 · 按 ESC 或右键取消",
            fill="#e2e8f0",
            font=("Microsoft YaHei UI", 13, "bold"),
        )

    state: dict[str, int | object | None] = {
        "cx0": None,
        "cy0": None,
        "sx0": None,
        "sy0": None,
        "rect": None,
        "label": None,
    }

    def on_press(event: tk.Event) -> None:
        sx, sy = _get_cursor_pos() if sys.platform == "win32" else (event.x_root, event.y_root)
        state["cx0"] = event.x
        state["cy0"] = event.y
        state["sx0"] = sx
        state["sy0"] = sy
        if state["rect"]:
            canvas.delete(state["rect"])
        if state["label"]:
            canvas.delete(state["label"])
        state["rect"] = canvas.create_rectangle(
            event.x,
            event.y,
            event.x,
            event.y,
            outline="#22d3ee",
            fill="#0ea5e9",
            stipple="gray25",
            width=2,
        )
        state["label"] = canvas.create_text(
            event.x + 8,
            max(16, event.y - 16),
            text="",
            anchor="w",
            fill="#67e8f9",
            font=("Consolas", 12, "bold"),
        )

    def on_drag(event: tk.Event) -> None:
        if not state["rect"] or state["cx0"] is None or state["cy0"] is None:
            return
        x0 = int(state["cx0"])  # type: ignore[arg-type]
        y0 = int(state["cy0"])  # type: ignore[arg-type]
        x1, y1 = event.x, event.y
        canvas.coords(state["rect"], x0, y0, x1, y1)
        w = abs(x1 - x0)
        h = abs(y1 - y0)
        canvas.coords(state["label"], min(x0, x1) + 4, max(20, min(y0, y1) - 16))
        canvas.itemconfigure(state["label"], text=f"{w} × {h} px")

    def on_release(event: tk.Event) -> None:
        nonlocal result
        sx1, sy1 = _get_cursor_pos() if sys.platform == "win32" else (event.x_root, event.y_root)
        sx0 = sx1 if state["sx0"] is None else int(state["sx0"])  # type: ignore[arg-type]
        sy0 = sy1 if state["sy0"] is None else int(state["sy0"])  # type: ignore[arg-type]
        left = min(sx0, sx1)
        top = min(sy0, sy1)
        width = abs(sx1 - sx0)
        height = abs(sy1 - sy0)
        if width >= 16 and height >= 12:
            result = {
                "left": int(left),
                "top": int(top),
                "width": int(width),
                "height": int(height),
            }
        on_cancel()

    closed = {"done": False}

    def on_cancel(_event: tk.Event | None = None) -> None:
        if closed["done"]:
            return
        closed["done"] = True
        try:
            root.quit()
        except tk.TclError:
            pass
        try:
            root.destroy()
        except tk.TclError:
            pass

    def _poll_escape() -> None:
        if closed["done"]:
            return
        if sys.platform == "win32" and _USER32 is not None:
            try:
                if _USER32.GetAsyncKeyState(0x1B) & 0x8000:
                    on_cancel()
                    return
            except Exception:
                pass
        try:
            root.after(60, _poll_escape)
        except tk.TclError:
            pass

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    canvas.bind("<ButtonPress-3>", on_cancel)
    root.bind("<Escape>", on_cancel)
    if sys.platform == "win32":
        root.after(60, _poll_escape)

    root.mainloop()
    return result


def main() -> int:
    """共用源码与冻结版入口，及时向父进程管道输出选择结果。"""
    sel = run_selector()
    print(json.dumps(sel), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
