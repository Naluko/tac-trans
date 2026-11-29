from __future__ import annotations

import re
import threading
import time
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from app.logger import AppLogger

# Match English Latin words OR Russian Cyrillic words (2+ letters)
_FOREIGN_WORD_RE = re.compile(r"[A-Za-z\u0400-\u04ff]{2,}")
_ONLY_HUD_NOISE_RE = re.compile(r"^[\d\s:/.\-+%|()\[\]msFPSfps]+$")


class LocalOcrEngine:
    """CPU-only local OCR using RapidOCR PP-OCRv5 ESLAV (reads BOTH English & Russian Cyrillic, 0% GPU)."""

    def __init__(self, logger: AppLogger | None = None) -> None:
        self._engine: Any = None
        self._lock = threading.Lock()
        self._logger = logger

    def _ensure_loaded(self) -> Any:
        if self._engine is None:
            with self._lock:
                if self._engine is None:
                    from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

                    try:
                        self._engine = RapidOCR(
                            params={
                                "Rec.ocr_version": OCRVersion.PPOCRV5,
                                "Rec.lang_type": LangRec.ESLAV,
                                "Rec.model_type": ModelType.MOBILE,
                            }
                        )
                    except Exception as exc:
                        if self._logger is not None:
                            self._logger.warn(
                                "OCR画面",
                                f"ESLAV 英俄双语模型加载失败，已降级为默认 RapidOCR（俄语识别可能不可用）: {exc}",
                            )
                        self._engine = RapidOCR()
        return self._engine

    def extract_lines(self, rgb_array: np.ndarray, min_score: float = 0.35) -> tuple[list[str], int]:
        """Extract ordered English/Russian text lines from an RGB numpy image. Returns (lines, elapsed_ms)."""
        t0 = time.perf_counter()
        engine = self._ensure_loaded()
        ocr_input = rgb_array
        if rgb_array.ndim == 3 and rgb_array.shape[0] < 220 and rgb_array.shape[1] < 700:
            from PIL import Image

            h, w = rgb_array.shape[:2]
            upscaled = Image.fromarray(rgb_array).resize(
                (max(1, int(round(w * 1.5))), max(1, int(round(h * 1.5)))),
                Image.Resampling.BICUBIC,
            )
            ocr_input = np.asarray(upscaled, dtype=np.uint8)
        with self._lock:
            result = engine(ocr_input)

        boxes, txts, scores = self._unpack_result(result)
        items: list[tuple[float, float, float, str]] = []
        for box, txt, score in zip(boxes, txts, scores):
            text = str(txt or "").strip()
            if not text or float(score) < min_score:
                continue
            ys = [float(pt[1]) for pt in box]
            xs = [float(pt[0]) for pt in box]
            y_center = (min(ys) + max(ys)) / 2.0
            height = max(8.0, max(ys) - min(ys))
            x_left = min(xs)
            items.append((y_center, x_left, height, text))

        items.sort(key=lambda it: (it[0], it[1]))
        grouped: list[list[tuple[float, float, float, str]]] = []
        for item in items:
            if not grouped:
                grouped.append([item])
                continue
            prev_line = grouped[-1]
            avg_y = sum(x[0] for x in prev_line) / len(prev_line)
            avg_h = sum(x[2] for x in prev_line) / len(prev_line)
            if abs(item[0] - avg_y) <= avg_h * 0.65:
                prev_line.append(item)
            else:
                grouped.append([item])

        lines: list[str] = []
        for row in grouped:
            row.sort(key=lambda x: x[1])
            merged = " ".join(x[3] for x in row).strip()
            merged = re.sub(r"\s{2,}", " ", merged)
            if not merged or _ONLY_HUD_NOISE_RE.match(merged):
                continue
            if not _FOREIGN_WORD_RE.search(merged):
                continue
            lines.append(merged)

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return lines, elapsed_ms

    @staticmethod
    def _unpack_result(result: Any) -> tuple[list[Any], list[str], list[float]]:
        if result is None:
            return [], [], []
        if hasattr(result, "txts"):
            boxes = result.boxes if result.boxes is not None else []
            txts = result.txts if result.txts is not None else []
            scores = result.scores if result.scores is not None else []
            return list(boxes), list(txts), list(scores)
        if isinstance(result, tuple) and result[0]:
            entries = result[0]
            return (
                [e[0] for e in entries],
                [e[1] for e in entries],
                [float(e[2]) for e in entries],
            )
        return [], [], []
