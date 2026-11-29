from __future__ import annotations

import ctypes
import threading
from pathlib import Path
from typing import Any

import numpy as np


class DeepFilterDenoiser:
    """Thread-safe streaming DeepFilterNet3 denoiser for 48kHz mono float32 audio.

    Operates strictly on the internal loopback tap copy and never affects user playback.
    """

    sample_rate: int = 48000

    def __init__(self, atten_lim_db: float = 18.0) -> None:
        self._lock = threading.Lock()
        self._lib: Any = None
        self._model_path_bytes: bytes = b""
        self._atten_lim_db = float(atten_lim_db)
        self._state: int | None = None
        self._frame_length: int = 480
        self._available = False
        self._error = ""
        self._buf = np.zeros(0, dtype=np.float32)

        try:
            from deepfilternet_slim import load_library, runtime_assets

            assets = runtime_assets()
            model_path = Path(assets.model_path)
            if not model_path.is_file():
                raise FileNotFoundError(f"DeepFilterNet model not found: {model_path}")

            lib = load_library()
            lib.df_create.argtypes = [ctypes.c_char_p, ctypes.c_float, ctypes.c_char_p]
            lib.df_create.restype = ctypes.c_void_p

            lib.df_get_frame_length.argtypes = [ctypes.c_void_p]
            lib.df_get_frame_length.restype = ctypes.c_size_t

            lib.df_process_frame.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_float),
                ctypes.POINTER(ctypes.c_float),
            ]
            lib.df_process_frame.restype = ctypes.c_float

            lib.df_free.argtypes = [ctypes.c_void_p]
            lib.df_free.restype = None

            self._lib = lib
            self._model_path_bytes = str(model_path).encode("utf-8")
            state = lib.df_create(self._model_path_bytes, ctypes.c_float(self._atten_lim_db), b"warn")
            if not state:
                raise RuntimeError("df_create returned NULL")

            self._state = int(state)
            self._frame_length = max(1, int(lib.df_get_frame_length(self._state)))
            self._available = True
        except Exception as exc:
            self._available = False
            self._error = str(exc)
            self._state = None

    @property
    def available(self) -> bool:
        return self._available

    @property
    def error(self) -> str:
        return self._error

    @property
    def frame_length(self) -> int:
        return self._frame_length

    def reset(self) -> None:
        """Clear residual buffer and recreate native DeepFilterNet state."""
        with self._lock:
            self._buf = np.zeros(0, dtype=np.float32)
            if not self._available or self._lib is None:
                return
            if self._state:
                try:
                    self._lib.df_free(ctypes.c_void_p(self._state))
                except Exception:
                    pass
                self._state = None
            try:
                state = self._lib.df_create(
                    self._model_path_bytes,
                    ctypes.c_float(self._atten_lim_db),
                    b"warn",
                )
                self._state = int(state) if state else None
                if not self._state:
                    self._available = False
                    self._error = "df_create returned NULL during reset"
            except Exception as exc:
                self._available = False
                self._error = str(exc)
                self._state = None

    def process_48k(self, mono_48k: np.ndarray) -> np.ndarray:
        """Process arbitrary-length 48kHz mono float32 audio, returning enhanced 48kHz frames."""
        if not self._available or self._lib is None or mono_48k.size == 0:
            return mono_48k.astype(np.float32, copy=False)

        samples = mono_48k.astype(np.float32, copy=False).reshape(-1)
        with self._lock:
            if not self._available or not self._state or self._lib is None:
                return samples

            buf = np.concatenate([self._buf, samples]) if self._buf.size else samples
            flen = self._frame_length
            total = buf.size
            if total < flen:
                self._buf = buf.copy()
                return np.zeros(0, dtype=np.float32)

            num_frames = total // flen
            usable = num_frames * flen
            out = np.empty(usable, dtype=np.float32)
            float_ptr = ctypes.POINTER(ctypes.c_float)

            out_frame = np.empty(flen, dtype=np.float32)
            out_ptr = out_frame.ctypes.data_as(float_ptr)
            state_ptr = ctypes.c_void_p(self._state)

            pos = 0
            for _ in range(num_frames):
                in_frame = np.ascontiguousarray(buf[pos : pos + flen], dtype=np.float32)
                self._lib.df_process_frame(
                    state_ptr,
                    in_frame.ctypes.data_as(float_ptr),
                    out_ptr,
                )
                out[pos : pos + flen] = out_frame
                pos += flen

            self._buf = buf[usable:].copy() if usable < total else np.zeros(0, dtype=np.float32)
            out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
            return np.clip(out, -1.0, 1.0).astype(np.float32, copy=False)

    def close(self) -> None:
        """Release native DeepFilterNet state."""
        with self._lock:
            self._buf = np.zeros(0, dtype=np.float32)
            if self._lib is not None and self._state:
                try:
                    self._lib.df_free(ctypes.c_void_p(self._state))
                except Exception:
                    pass
            self._state = None
            self._available = False

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
