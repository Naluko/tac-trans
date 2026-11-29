from __future__ import annotations

import asyncio
import base64
import difflib
import io
import json
import re
import threading
import uuid
from collections import deque
from datetime import datetime
from typing import TYPE_CHECKING, Any

import mss
import numpy as np
from PIL import Image, ImageGrab

from app.config import ConfigManager, ScreenRegion
from app.providers.llm import LlmClient
from app.services.local_ocr import LocalOcrEngine
from app.ws_hub import WsHub

if TYPE_CHECKING:
    from app.logger import AppLogger

_NORM_RE = re.compile(r"[^a-z0-9\u0400-\u04ff\u4e00-\u9fff]+")
_PLAIN_SPEAKER_RE = re.compile(r"^[A-Za-z0-9_\u0400-\u04ff]{1,24}:\s+")
_HOMOGLYPH_MAP = str.maketrans("аеорсхук", "aeopcxyk")
_THREAD_LOCAL = threading.local()


def _get_thread_mss() -> Any:
    sct = getattr(_THREAD_LOCAL, "sct", None)
    if sct is None:
        sct = mss.MSS()
        _THREAD_LOCAL.sct = sct
    return sct


def _close_thread_mss() -> None:
    sct = getattr(_THREAD_LOCAL, "sct", None)
    _THREAD_LOCAL.sct = None
    if sct is not None:
        try:
            sct.close()
        except Exception:
            pass


def normalize_ocr_text(text: str) -> str:
    """Normalize OCR text for resilient fuzzy deduplication across slight punctuation/case jitter."""
    if not text:
        return ""
    # Strip optional leading speaker prefix like "[Player]: "
    cleaned = re.sub(r"^\[[^\]]{1,30}\]\s*:?\s*", "", text.strip())
    return _NORM_RE.sub("", cleaned.lower())


def dedup_norm_text(text: str) -> str:
    """Normalize text for internal deduplication, stripping plain speaker prefixes & folding EN/RU homoglyphs."""
    if not text:
        return ""
    cleaned = re.sub(r"^\[[^\]]{1,30}\]\s*:?\s*", "", text.strip())
    cleaned = _PLAIN_SPEAKER_RE.sub("", cleaned)
    return _NORM_RE.sub("", cleaned.lower()).translate(_HOMOGLYPH_MAP)


def is_similar_text(a: str, b: str, threshold: float = 0.78) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) >= 10 and shorter in longer and (len(shorter) / float(len(longer))) >= 0.78:
        return True
    if abs(len(a) - len(b)) > max(8, int(len(longer) * 0.45)):
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= threshold


def compute_image_change_score(prev_gray: np.ndarray, curr_gray: np.ndarray) -> float:
    """Estimate text-region change percentage (0..100), resistant to moving 3D game backgrounds."""
    if prev_gray.shape != curr_gray.shape:
        return 100.0
    # Focus on bright / high-contrast HUD text pixels to reduce false triggers from 3D camera motion
    p_hi = prev_gray > 170
    c_hi = curr_gray > 170
    hi_union = np.count_nonzero(p_hi | c_hi)
    if hi_union >= 25:
        hi_xor = np.count_nonzero(p_hi ^ c_hi)
        hi_score = float(hi_xor) * 100.0 / float(curr_gray.size)
        # Also blend a small portion of strong luminance jumps (> 35) for dark-text-on-light UI
        strong_diff = np.count_nonzero(
            np.abs(curr_gray.astype(np.int16) - prev_gray.astype(np.int16)) > 35
        )
        strong_score = float(strong_diff) * 100.0 / float(curr_gray.size)
        return max(hi_score * 2.2, strong_score * 0.55)

    diff = np.abs(curr_gray.astype(np.int16) - prev_gray.astype(np.int16))
    changed = np.count_nonzero(diff > 24)
    return float(changed) * 100.0 / float(diff.size)


class ScreenOcrService:
    def __init__(
        self,
        cfg_mgr: ConfigManager,
        llm: LlmClient,
        hub: WsHub,
        logger: AppLogger | None = None,
    ) -> None:
        self.cfg_mgr = cfg_mgr
        self.llm = llm
        self.hub = hub
        self.logger = logger
        self.local_ocr = LocalOcrEngine(logger=logger)
        self._monitor_task: asyncio.Task[None] | None = None
        self._monitoring: bool = False
        self._selecting: bool = False
        self._prev_gray: np.ndarray | None = None
        # Rolling memory of (norm_en, norm_zh, raw_en) to eliminate repeated chat-line translations
        self._recent_entries: deque[tuple[str, str, str]] = deque(maxlen=120)
        self._scan_lock = asyncio.Lock()

    @property
    def is_monitoring(self) -> bool:
        return self._monitoring

    def clear_dedup_cache(self) -> None:
        self._recent_entries.clear()

    def _is_duplicate(self, entry: dict[str, str]) -> bool:
        norm_orig = dedup_norm_text(entry.get("orig") or entry.get("en") or "")
        norm_zh = dedup_norm_text(entry.get("zh", ""))
        for prev_en, prev_zh, _ in self._recent_entries:
            if norm_orig and prev_en and is_similar_text(norm_orig, prev_en, threshold=0.78):
                return True
            if not norm_orig and norm_zh and prev_zh and is_similar_text(norm_zh, prev_zh, threshold=0.80):
                return True
        return False

    def _remember_entries(self, entries: list[dict[str, str]]) -> None:
        for e in entries:
            raw_orig = (e.get("orig") or e.get("en") or "").strip()
            norm_orig = dedup_norm_text(raw_orig)
            norm_zh = dedup_norm_text(e.get("zh", ""))
            if norm_orig or norm_zh:
                self._recent_entries.append((norm_orig, norm_zh, raw_orig))

    def _recent_raw_english(self) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for _, _, raw_en in reversed(self._recent_entries):
            if raw_en and raw_en not in seen:
                seen.add(raw_en)
                out.append(raw_en)
                if len(out) >= 12:
                    break
        out.reverse()
        return out

    def list_monitors(self) -> list[dict[str, Any]]:
        with mss.MSS() as sct:
            out: list[dict[str, Any]] = []
            for idx, m in enumerate(sct.monitors):
                out.append(
                    {
                        "index": idx,
                        "label": "虚拟全桌面" if idx == 0 else f"显示器 {idx}",
                        "left": int(m["left"]),
                        "top": int(m["top"]),
                        "width": int(m["width"]),
                        "height": int(m["height"]),
                    }
                )
            return out

    def _is_text_seen(self, text: str) -> bool:
        norm = dedup_norm_text(text)
        if not norm:
            return True
        for prev_en, _, _ in self._recent_entries:
            if prev_en and is_similar_text(norm, prev_en, threshold=0.78):
                return True
        return False

    def _remember_raw_lines(self, lines: list[str]) -> None:
        for line in lines:
            raw = line.strip()
            norm = dedup_norm_text(raw)
            if norm:
                self._recent_entries.append((norm, "", raw))

    def _grab_pil_region(self, region: dict[str, int]) -> Image.Image:
        bbox = {
            "left": int(region["left"]),
            "top": int(region["top"]),
            "width": max(16, int(region["width"])),
            "height": max(12, int(region["height"])),
        }
        try:
            sct = _get_thread_mss()
            raw = sct.grab(bbox)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            # Close and reset thread-local mss handle before falling back to Pillow ImageGrab
            _close_thread_mss()
            img = ImageGrab.grab(
                bbox=(
                    bbox["left"],
                    bbox["top"],
                    bbox["left"] + bbox["width"],
                    bbox["top"] + bbox["height"],
                ),
                all_screens=True,
            ).convert("RGB")

        # Keep chat text razor sharp while avoiding unnecessary vision token bloat
        if img.width > 1280:
            ratio = 1280 / img.width
            img = img.resize((1280, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)
        return img

    def grab_region_arrays(self, region: dict[str, int]) -> tuple[np.ndarray, np.ndarray]:
        """Lightweight capture returning (rgb_array, grayscale_array) without JPEG/base64 overhead."""
        img = self._grab_pil_region(region)
        rgb_arr = np.asarray(img, dtype=np.uint8)
        gray = np.asarray(img.convert("L"), dtype=np.uint8)
        return rgb_arr, gray

    @staticmethod
    def encode_jpeg(rgb_arr: np.ndarray, quality: int = 82) -> bytes:
        img = Image.fromarray(rgb_arr)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()

    @staticmethod
    def encode_preview(rgb_arr: np.ndarray) -> str:
        thumb = Image.fromarray(rgb_arr)
        thumb.thumbnail((420, 220))
        tbuf = io.BytesIO()
        thumb.save(tbuf, format="JPEG", quality=75)
        return "data:image/jpeg;base64," + base64.b64encode(tbuf.getvalue()).decode("ascii")

    def capture_region(self, region: dict[str, int]) -> tuple[bytes, np.ndarray, np.ndarray, str]:
        """Captures region and returns (jpeg_bytes, rgb_array, grayscale_array, preview_data_url)."""
        rgb_arr, gray = self.grab_region_arrays(region)
        jpeg_bytes = self.encode_jpeg(rgb_arr)
        preview = self.encode_preview(rgb_arr)
        return jpeg_bytes, rgb_arr, gray, preview

    async def launch_selector(self) -> dict[str, int] | None:
        if self._selecting:
            return None
        self._selecting = True
        proc: asyncio.subprocess.Process | None = None
        try:
            import sys

            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "app.services.screen_selector",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
            stdout = stdout_bytes.decode("utf-8", errors="ignore").strip().splitlines()
            if not stdout:
                return None
            try:
                parsed = json.loads(stdout[-1])
            except json.JSONDecodeError:
                return None
            if isinstance(parsed, dict) and parsed.get("width", 0) >= 16:
                return parsed
            return None
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            if isinstance(sys.exc_info()[1], asyncio.CancelledError):
                raise
            return None
        finally:
            self._selecting = False

    async def select_and_save_region(self, name: str = "游戏聊天框") -> dict[str, Any]:
        rect = await self.launch_selector()
        if not rect:
            return {"cancelled": True}

        region = ScreenRegion(
            id=uuid.uuid4().hex[:8],
            name=name.strip() or "游戏聊天框",
            left=rect["left"],
            top=rect["top"],
            width=rect["width"],
            height=rect["height"],
        )
        await asyncio.to_thread(self.cfg_mgr.add_ocr_region, region)
        self._prev_gray = None
        await asyncio.sleep(0.14)
        rgb_arr, _ = await asyncio.to_thread(self.grab_region_arrays, region.model_dump())
        preview = await asyncio.to_thread(self.encode_preview, rgb_arr)
        await self.hub.broadcast(
            "ocr_region_updated",
            {"region": region.model_dump(), "preview": preview},
        )
        return {
            "cancelled": False,
            "region": region.model_dump(),
            "preview": preview,
            "config": self.cfg_mgr.public_dump(),
        }

    async def snip_and_translate(self) -> dict[str, Any]:
        """Interactive snip -> immediate VLM OCR + translation."""
        rect = await self.launch_selector()
        if not rect:
            return {"cancelled": True}
        # Brief delay so Windows DWM fully clears the translucent selector overlay before grabbing
        await asyncio.sleep(0.14)
        return await self.translate_region(
            rect, mode="snip", label="即时框选", deduplicate=False, wait_if_busy=True
        )

    def get_active_region(self) -> ScreenRegion | None:
        aid = self.cfg_mgr.config.screen_ocr.active_region_id
        for r in self.cfg_mgr.config.screen_ocr.regions:
            if r.id == aid:
                return r
        return self.cfg_mgr.config.screen_ocr.regions[0] if self.cfg_mgr.config.screen_ocr.regions else None

    async def scan_active_region(self, force: bool = True, via_hotkey: bool = False) -> dict[str, Any]:
        region = self.get_active_region()
        if not region:
            raise ValueError("尚未框选聊天框区域，请先点击「框选聊天框」选定区域。")
        label = f"单次快捷键 · {region.name}" if via_hotkey else f"单次翻译 · {region.name}"
        res = await self.translate_region(
            region.model_dump(),
            mode="chat",
            label=label,
            deduplicate=not force,
            remember_for_dedup=True,
            wait_if_busy=True,
        )
        if via_hotkey and res.get("empty"):
            await self.hub.broadcast("toast", {"level": "info", "message": "单次翻译：当前选区未检测到外语文字（英/俄）"})
        return res

    async def translate_region(
        self,
        rect: dict[str, int],
        mode: str = "chat",
        label: str = "屏幕区域",
        deduplicate: bool = False,
        remember_for_dedup: bool = False,
        wait_if_busy: bool = False,
        pre_captured: tuple[np.ndarray, np.ndarray] | None = None,
    ) -> dict[str, Any]:
        acquired = False
        if self._scan_lock.locked():
            if not wait_if_busy:
                return {"skipped": True, "reason": "busy"}
            try:
                await asyncio.wait_for(self._scan_lock.acquire(), timeout=3.0)
                acquired = True
            except asyncio.TimeoutError:
                await self.hub.broadcast(
                    "toast", {"level": "info", "message": "上一次画面识别进行中，请稍候再试"}
                )
                return {"skipped": True, "reason": "busy"}
        else:
            await self._scan_lock.acquire()
            acquired = True

        await self.hub.broadcast("ocr_status", {"monitoring": self._monitoring, "scanning": True})
        try:
            if pre_captured is not None:
                rgb_arr, gray = pre_captured
            else:
                rgb_arr, gray = await asyncio.to_thread(self.grab_region_arrays, rect)
            self._prev_gray = gray

            use_local_ocr = self.cfg_mgr.config.screen_ocr.ocr_engine == "local_ocr"
            if use_local_ocr:
                raw_lines, ocr_ms = await asyncio.to_thread(self.local_ocr.extract_lines, rgb_arr)
                if not raw_lines:
                    return {"empty": True, "latency_ms": ocr_ms, "saved_api_call": True}

                target_lines = raw_lines
                if deduplicate:
                    fresh_lines: list[str] = []
                    batch_norms: list[str] = []
                    for ln in raw_lines:
                        if self._is_text_seen(ln):
                            continue
                        norm = dedup_norm_text(ln)
                        if norm and any(is_similar_text(norm, b, 0.80) for b in batch_norms):
                            continue
                        if norm:
                            batch_norms.append(norm)
                        fresh_lines.append(ln)
                    target_lines = fresh_lines
                    if not target_lines:
                        # True pre-LLM deduplication: ZERO cloud API call made!
                        return {"empty": True, "latency_ms": ocr_ms, "saved_api_call": True}

                res = await self.llm.translate_chat_lines(target_lines)
                entries = res["entries"]
                total_ms = ocr_ms + res["latency_ms"]
                model_label = res["model"]

                if deduplicate or remember_for_dedup:
                    self._remember_raw_lines(target_lines)
                    if entries:
                        self._remember_entries(entries)
            else:
                jpeg_bytes = await asyncio.to_thread(self.encode_jpeg, rgb_arr)
                seen_hint = self._recent_raw_english() if deduplicate else None
                res = await self.llm.translate_screenshot(jpeg_bytes, mode=mode, seen_texts=seen_hint)
                entries = res["entries"]
                total_ms = res["latency_ms"]
                model_label = res["model"]

                if deduplicate:
                    fresh: list[dict[str, str]] = []
                    batch_seen_en: list[str] = []
                    for e in entries:
                        if self._is_duplicate(e):
                            continue
                        norm_en = dedup_norm_text(e.get("orig") or e.get("en") or "")
                        if norm_en and any(is_similar_text(norm_en, b, 0.80) for b in batch_seen_en):
                            continue
                        if norm_en:
                            batch_seen_en.append(norm_en)
                        fresh.append(e)
                    self._remember_entries(fresh)
                    entries = fresh
                elif remember_for_dedup and entries:
                    self._remember_entries(entries)

            if not entries:
                return {"empty": True, "latency_ms": total_ms}

            preview = await asyncio.to_thread(self.encode_preview, rgb_arr)
            item = {
                "id": uuid.uuid4().hex[:10],
                "ts": datetime.now().strftime("%H:%M:%S"),
                "mode": mode,
                "label": label,
                "entries": entries,
                "latency_ms": total_ms,
                "model": model_label,
                "preview": preview,
            }
            self.hub.record_history("ocr", item)
            await self.hub.broadcast("ocr_result", item)
            return item
        except Exception as exc:
            await self.hub.broadcast("toast", {"level": "error", "message": f"画面翻译失败: {exc}"})
            raise
        finally:
            if acquired:
                self._scan_lock.release()
            await self.hub.broadcast("ocr_status", {"monitoring": self._monitoring, "scanning": False})

    async def start_monitor(self) -> dict[str, Any]:
        region = self.get_active_region()
        if not region:
            raise ValueError("请先框选至少一个游戏聊天框区域，再开启自动监控。")
        if self._monitoring:
            return {"monitoring": True, "region": region.model_dump()}

        self._monitoring = True
        self._prev_gray = None
        self._monitor_task = asyncio.create_task(self._monitor_loop())
        await self.hub.broadcast("ocr_status", {"monitoring": True, "scanning": False})
        return {"monitoring": True, "region": region.model_dump()}

    async def stop_monitor(self) -> dict[str, Any]:
        self._monitoring = False
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
            self._monitor_task = None
        await self.hub.broadcast("ocr_status", {"monitoring": False, "scanning": False})
        return {"monitoring": False}

    async def _monitor_loop(self) -> None:
        first_run = True
        empty_streak = 0
        consecutive_errors = 0
        while self._monitoring:
            cfg = self.cfg_mgr.config.screen_ocr
            base_interval = max(0.8, cfg.monitor_interval_ms / 1000.0)
            region = self.get_active_region()
            if not region:
                self._monitoring = False
                await self.hub.broadcast("ocr_status", {"monitoring": False, "scanning": False})
                break

            try:
                if first_run:
                    first_run = False
                    res = await self.translate_region(
                        region.model_dump(),
                        mode="chat",
                        label=region.name,
                        deduplicate=True,
                    )
                    empty_streak = 0 if not res.get("empty") else 1
                else:
                    rgb_arr, curr_gray = await asyncio.to_thread(self.grab_region_arrays, region.model_dump())
                    score = (
                        100.0
                        if self._prev_gray is None
                        else compute_image_change_score(self._prev_gray, curr_gray)
                    )
                    if score >= cfg.diff_threshold:
                        self._prev_gray = curr_gray
                        res = await self.translate_region(
                            region.model_dump(),
                            mode="chat",
                            label=region.name,
                            deduplicate=True,
                            pre_captured=(rgb_arr, curr_gray),
                        )
                        if res.get("empty"):
                            empty_streak = min(empty_streak + 1, 4)
                        else:
                            empty_streak = 0
                consecutive_errors = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                consecutive_errors += 1
                if consecutive_errors >= 5:
                    self._monitoring = False
                    await self.hub.broadcast(
                        "toast",
                        {"level": "error", "message": f"聊天框自动监控连续失败已自动停止: {exc}"},
                    )
                    await self.hub.broadcast("ocr_status", {"monitoring": False, "scanning": False})
                    break
                await asyncio.sleep(min(30.0, 1.5 * (2 ** (consecutive_errors - 1))))
                continue

            # Adaptive gentle cooldown when background moves without any new chat lines
            sleep_sec = base_interval + min(empty_streak * 0.4, 1.6)
            await asyncio.sleep(sleep_sec)
