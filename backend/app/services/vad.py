from __future__ import annotations

import threading
import numpy as np


class SileroVadEngine:
    """Thread-safe streaming Silero VAD wrapper for 16kHz mono float32 audio."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._detector = None
        self._chunk_samples = 512
        self._available = False
        self._error = ""
        self._buf = np.zeros(0, dtype=np.float32)
        self._last_prob = 0.0

        try:
            from pysilero_vad import SileroVoiceActivityDetector

            det = SileroVoiceActivityDetector()
            if hasattr(det, "chunk_samples"):
                self._chunk_samples = int(det.chunk_samples())
            self._detector = det
            self._available = True
        except Exception as exc:
            self._available = False
            self._error = str(exc)

    @property
    def available(self) -> bool:
        return self._available

    @property
    def error(self) -> str:
        return self._error

    @property
    def chunk_samples(self) -> int:
        return self._chunk_samples

    def reset(self) -> None:
        with self._lock:
            self._buf = np.zeros(0, dtype=np.float32)
            self._last_prob = 0.0
            if self._detector is not None and hasattr(self._detector, "reset"):
                try:
                    self._detector.reset()
                except Exception:
                    pass

    def process_16k(self, mono_16k: np.ndarray) -> float:
        """Feed arbitrary-length 16kHz mono float32 audio and return max speech probability [0, 1]."""
        if not self._available or self._detector is None or mono_16k.size == 0:
            return 0.0

        samples = mono_16k.astype(np.float32, copy=False).reshape(-1)
        with self._lock:
            self._buf = np.concatenate([self._buf, samples]) if self._buf.size else samples
            chunk_n = self._chunk_samples
            total = self._buf.size
            if total < chunk_n:
                return self._last_prob

            pos = 0
            max_prob = 0.0
            processed = False
            while pos + chunk_n <= total:
                frame = np.clip(self._buf[pos : pos + chunk_n], -1.0, 1.0)
                if hasattr(self._detector, "process_chunk"):
                    pcm_bytes = (frame * 32767.0).astype(np.int16).tobytes()
                    prob = float(self._detector.process_chunk(pcm_bytes))
                elif hasattr(self._detector, "process_samples"):
                    prob = float(self._detector.process_samples(frame.tolist()))
                else:
                    pcm_bytes = (frame * 32767.0).astype(np.int16).tobytes()
                    prob = float(self._detector(pcm_bytes))
                if prob > max_prob:
                    max_prob = prob
                processed = True
                pos += chunk_n

            self._buf = self._buf[pos:].copy() if pos < total else np.zeros(0, dtype=np.float32)
            if processed:
                self._last_prob = max_prob
            return self._last_prob
