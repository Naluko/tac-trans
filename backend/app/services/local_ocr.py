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

# Leading game chat channel tags like [队伍], [全部], [小队], [本地], [Team], [All], or empty [] left by non-CJK OCR
_BRACKET_PREFIX_RE = re.compile(r"^\s*[\[\【][^\]\】]{0,16}[\]\】]")
_KEYWORD_PREFIX_RE = re.compile(r"^\s*(?:队伍|全部|小队|本地|team|all|squad|local)\s*[:：\]]", re.IGNORECASE)
# Speaker prefix like "karma8914: ..." (excludes timestamps like "12:30")
_SPEAKER_COLON_RE = re.compile(
    r"^\s*(?!\d{1,2}\s*[:：]\s*\d{2}\b)"
    r"[A-Za-z0-9_\u0400-\u04ff\u4e00-\u9fff]"
    r"[A-Za-z0-9_.\-\u0400-\u04ff\u4e00-\u9fff ]{0,26}\s*[:：]\s+\S"
)
_EMPTY_BRACKET_PREFIX_RE = re.compile(r"^\s*[\[\【]\s*[\]\】]\s*")


def is_chat_message_start(text: str) -> bool:
    """Return True when an OCR visual row begins a new chat message header."""
    s = (text or "").strip()
    if not s:
        return False
    return bool(
        _BRACKET_PREFIX_RE.match(s)
        or _KEYWORD_PREFIX_RE.match(s)
        or _SPEAKER_COLON_RE.match(s)
    )


def _clean_empty_channel_prefix(text: str) -> str:
    return _EMPTY_BRACKET_PREFIX_RE.sub("", text).strip()


def merge_wrapped_chat_rows(rows: list[tuple[float, float, float, str]]) -> list[str]:
    """Merge wrapped continuation rows into the preceding headered chat message.

    Each input tuple is (y_top, y_bottom, height, text) ordered top-to-bottom.
    """
    if not rows:
        return []

    merged_blocks: list[list[Any]] = []  # [y_bottom, height, has_header, text]
    for y_top, y_bottom, height, raw_text in rows:
        text = re.sub(r"\s{2,}", " ", raw_text).strip()
        if not text:
            continue
        starts_new = is_chat_message_start(text)
        if merged_blocks and not starts_new:
            prev = merged_blocks[-1]
            prev_bottom, prev_height, prev_has_header, prev_text = prev
            gap = y_top - prev_bottom
            max_h = max(prev_height, height, 8.0)
            if prev_has_header and gap <= max_h * 1.6:
                prev[0] = max(prev_bottom, y_bottom)
                prev[1] = height
                prev[3] = f"{prev_text} {text}"
                continue
        merged_blocks.append([y_bottom, height, starts_new, text])

    out: list[str] = []
    for _, _, _, raw_msg in merged_blocks:
        cleaned = _clean_empty_channel_prefix(raw_msg)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        if not cleaned or _ONLY_HUD_NOISE_RE.match(cleaned):
            continue
        if not _FOREIGN_WORD_RE.search(cleaned):
            continue
        out.append(cleaned)
    return out


class LocalOcrEngine:
    """CPU-only local OCR using RapidOCR PP-OCRv5 ESLAV (reads BOTH English & Russian Cyrillic, 0% GPU)."""

    def __init__(self, logger: AppLogger | None = None) -> None:
        self._engine: Any = None
        self.using_eslav = False
        self._lock = threading.Lock()
        self._logger = logger

    def _ensure_loaded(self, *, strict_eslav: bool = False) -> Any:
        with self._lock:
            if self._engine is not None:
                # 运行时可能已降级；不能用默认引擎的缓存通过发布校验。
                if strict_eslav and not self.using_eslav:
                    raise RuntimeError("当前缓存的 OCR 引擎未加载 ESLAV 英俄双语模型")
                return self._engine

            from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

            try:
                engine = RapidOCR(params={
                    "Rec.ocr_version": OCRVersion.PPOCRV5,
                    "Rec.lang_type": LangRec.ESLAV,
                    "Rec.model_type": ModelType.MOBILE,
                })
                # RapidOCR 3.10 延迟加载权重；只构造引擎不能证明识别模型可用。
                engine._load_rec_model()
            except Exception as exc:
                if strict_eslav:
                    raise
                if self._logger is not None:
                    self._logger.warn(
                        "OCR画面",
                        f"ESLAV 英俄双语模型加载失败，已降级为默认 RapidOCR（俄语识别可能不可用）: {exc}",
                    )
                engine = RapidOCR()
            else:
                self.using_eslav = True
            self._engine = engine
            return engine

    def extract_lines(
        self,
        rgb_array: np.ndarray,
        min_score: float = 0.35,
        merge_chat_wraps: bool = True,
    ) -> tuple[list[str], int]:
        """Extract ordered English/Russian chat lines from an RGB numpy image. Returns (lines, elapsed_ms)."""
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
        items: list[tuple[float, float, float, float, float, str]] = []
        for box, txt, score in zip(boxes, txts, scores):
            text = str(txt or "").strip()
            if not text or float(score) < min_score:
                continue
            ys = [float(pt[1]) for pt in box]
            xs = [float(pt[0]) for pt in box]
            y_top = min(ys)
            y_bottom = max(ys)
            y_center = (y_top + y_bottom) / 2.0
            height = max(8.0, y_bottom - y_top)
            x_left = min(xs)
            items.append((y_center, x_left, y_top, y_bottom, height, text))

        items.sort(key=lambda it: (it[0], it[1]))
        grouped: list[list[tuple[float, float, float, float, float, str]]] = []
        for item in items:
            if not grouped:
                grouped.append([item])
                continue
            prev_line = grouped[-1]
            avg_y = sum(x[0] for x in prev_line) / len(prev_line)
            avg_h = sum(x[4] for x in prev_line) / len(prev_line)
            if abs(item[0] - avg_y) <= avg_h * 0.65:
                prev_line.append(item)
            else:
                grouped.append([item])

        visual_rows: list[tuple[float, float, float, str]] = []
        for row in grouped:
            row.sort(key=lambda x: x[1])
            row_text = " ".join(x[5] for x in row).strip()
            row_text = re.sub(r"\s{2,}", " ", row_text)
            if not row_text:
                continue
            row_top = min(x[2] for x in row)
            row_bottom = max(x[3] for x in row)
            row_h = max(8.0, row_bottom - row_top)
            visual_rows.append((row_top, row_bottom, row_h, row_text))

        if merge_chat_wraps:
            lines = merge_wrapped_chat_rows(visual_rows)
        else:
            lines = []
            for _, _, _, raw_row in visual_rows:
                cleaned = _clean_empty_channel_prefix(raw_row)
                cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
                if not cleaned or _ONLY_HUD_NOISE_RE.match(cleaned):
                    continue
                if not _FOREIGN_WORD_RE.search(cleaned):
                    continue
                lines.append(cleaned)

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
