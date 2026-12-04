from __future__ import annotations

import asyncio
import base64
import difflib
import io
import json
import re
import sys
import threading
import time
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
_BRACKET_TAG_RE = re.compile(r"^\s*[\[\【][^\]\】]{0,16}[\]\】]\s*")
_CHANNEL_WORD_RE = re.compile(r"^\s*(?:队伍|全部|小队|本地|team|all|squad|local)\s*[:：\]]\s*", re.IGNORECASE)
_PLAIN_SPEAKER_RE = re.compile(r"^[A-Za-z0-9_\u0400-\u04ff]{1,24}:\s+")
_SPEAKER_BODY_RE = re.compile(
    r"^\s*(?!\d{1,2}\s*[:：]\s*\d{2}\b)"
    r"([A-Za-z0-9_\u0400-\u04ff\u4e00-\u9fff]"
    r"[A-Za-z0-9_.\-\u0400-\u04ff\u4e00-\u9fff ]{0,26})\s*[:：;]\s+(.+)$"
)
_HOMOGLYPH_MAP = str.maketrans("аеорсхук", "aeopcxyk")
_THREAD_LOCAL = threading.local()

DEDUP_TTL_SEC = 60.0
_SELECTOR_ERROR_MAX_CHARS = 240


def _build_selector_command() -> list[str]:
    """冻结版通过桌面入口分发，源码版仍以模块启动。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--screen-selector"]
    return [sys.executable, "-m", "app.services.screen_selector"]


def _parse_selector_output(
    returncode: int | None, stdout_bytes: bytes, stderr_bytes: bytes,
) -> dict[str, int] | None:
    # 仅正常输出 null 表示取消；进程失败和协议损坏必须反馈给调用方。
    stderr_lines = stderr_bytes.decode("utf-8", errors="replace").strip().splitlines()
    err_detail = stderr_lines[-1][:_SELECTOR_ERROR_MAX_CHARS] if stderr_lines else "无错误详情"
    if returncode not in (0, None):
        raise RuntimeError(f"屏幕框选器启动失败（退出码 {returncode}）: {err_detail}")
    stdout_lines = stdout_bytes.decode("utf-8", errors="replace").strip().splitlines()
    if not stdout_lines:
        raise RuntimeError(f"屏幕框选器未返回结果: {err_detail}")
    try:
        parsed = json.loads(stdout_lines[-1])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"屏幕框选器返回格式异常（非 JSON）: {err_detail}") from exc
    if isinstance(parsed, dict):
        width, height = parsed.get("width", 0), parsed.get("height", 0)
        if isinstance(width, int) and isinstance(height, int) and width >= 16 and height >= 12:
            return parsed
    return None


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
    cleaned = _BRACKET_TAG_RE.sub("", text.strip())
    return _NORM_RE.sub("", cleaned.lower())


def dedup_norm_text(text: str) -> str:
    """Normalize text for deduplication, stripping channel/speaker prefixes & folding EN/RU homoglyphs."""
    if not text:
        return ""
    cleaned = _BRACKET_TAG_RE.sub("", text.strip())
    cleaned = _PLAIN_SPEAKER_RE.sub("", cleaned)
    return _NORM_RE.sub("", cleaned.lower()).translate(_HOMOGLYPH_MAP)


def extract_speaker_and_body(text: str) -> tuple[str, str]:
    """Extract normalized (speaker, body) after stripping leading channel tags like [队伍]/[全部]."""
    if not text:
        return "", ""
    cleaned = _BRACKET_TAG_RE.sub("", text.strip())
    cleaned = _CHANNEL_WORD_RE.sub("", cleaned).strip()
    m = _SPEAKER_BODY_RE.match(cleaned)
    if m:
        sp = _NORM_RE.sub("", m.group(1).lower()).translate(_HOMOGLYPH_MAP)
        body = _NORM_RE.sub("", m.group(2).lower()).translate(_HOMOGLYPH_MAP)
        return sp, body
    return "", _NORM_RE.sub("", cleaned.lower()).translate(_HOMOGLYPH_MAP)


def _ngram_containment(a: str, b: str, n: int = 3) -> float:
    """Compute max character n-gram containment overlap between two normalized strings."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    min_len = min(len(a), len(b))
    eff_n = 1 if min_len < 2 else min(n, min_len)
    grams_a = {a[i : i + eff_n] for i in range(len(a) - eff_n + 1)}
    grams_b = {b[i : i + eff_n] for i in range(len(b) - eff_n + 1)}
    denom = min(len(grams_a), len(grams_b))
    if denom <= 0:
        return 0.0
    return len(grams_a & grams_b) / float(denom)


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


def is_same_chat_message(
    sp_a: str,
    body_a: str,
    sp_b: str,
    body_b: str,
    *,
    in_screen: bool = False,
) -> bool:
    """Speaker-aware chat message matching tuned separately for live screen lines vs TTL history."""
    if not body_a or not body_b:
        return False

    # Different speakers saying the same short callout (e.g. Alice: need ammo vs Bob: need ammo) must NOT collide
    if sp_a and sp_b and sp_a != sp_b:
        if difflib.SequenceMatcher(None, sp_a, sp_b).ratio() < 0.75:
            return False

    # Partial scrolled-off tail fragment (only for live screen top-edge match, strict suffix)
    if in_screen and not sp_a and 5 <= len(body_a) < len(body_b):
        if body_b.endswith(body_a):
            return True

    min_len = min(len(body_a), len(body_b))
    if min_len <= 10:
        return is_similar_text(body_a, body_b, threshold=0.85 if in_screen else 0.92)

    if in_screen:
        if is_similar_text(body_a, body_b, threshold=0.70):
            return True
        return _ngram_containment(body_a, body_b) >= 0.65

    if is_similar_text(body_a, body_b, threshold=0.78):
        return True
    if min_len >= 12 and _ngram_containment(body_a, body_b) >= 0.78:
        return True
    return False


def compute_image_change_score(prev_gray: np.ndarray, curr_gray: np.ndarray) -> float:
    """Estimate text-region change percentage (0..100), resistant to moving 3D game backgrounds."""
    if prev_gray.shape != curr_gray.shape:
        return 100.0
    p_hi = prev_gray > 170
    c_hi = curr_gray > 170
    hi_union = np.count_nonzero(p_hi | c_hi)
    if hi_union >= 25:
        hi_xor = np.count_nonzero(p_hi ^ c_hi)
        hi_score = float(hi_xor) * 100.0 / float(curr_gray.size)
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
        # (norm_speaker, norm_body, norm_zh, raw_orig, monotonic_ts)
        self._recent_entries: deque[tuple[str, str, str, str, float]] = deque(maxlen=120)
        self._raw_screen: list[tuple[str, str, str]] = []
        self._confirmed_screen: list[tuple[str, str]] = []
        self._retry: deque[tuple[str, str, float, int]] = deque(maxlen=60)
        # 由任务拥有登记项；旧任务完成时不能按文本删除新选区的同文请求。
        self._in_flight_lines: dict[asyncio.Task[Any], list[tuple[str, str]]] = {}
        self._empty_ocr_streak: int = 0
        self._region_gen: int = 0
        self._selector_proc: asyncio.subprocess.Process | None = None
        self._active_scans: int = 0
        self._scan_lock = asyncio.Lock()
        self._llm_sem = asyncio.Semaphore(2)
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    @property
    def is_monitoring(self) -> bool:
        return self._monitoring

    def clear_dedup_cache(self) -> None:
        self._recent_entries.clear()
        self._raw_screen.clear()
        self._confirmed_screen.clear()
        self._retry.clear()
        self._in_flight_lines.clear()
        self._empty_ocr_streak = 0

    def reset_region_state(self) -> None:
        """Invalidate in-flight region baselines and clear dedup caches on region switch/delete."""
        self._region_gen += 1
        self._prev_gray = None
        self.clear_dedup_cache()

    def _is_duplicate(self, entry: dict[str, str], now: float | None = None) -> bool:
        cur = time.monotonic() if now is None else now
        raw_orig = (entry.get("orig") or entry.get("en") or "").strip()
        sp_e = _NORM_RE.sub("", (entry.get("speaker") or "").lower()).translate(_HOMOGLYPH_MAP)
        parsed_sp, body_e = extract_speaker_and_body(raw_orig)
        eff_sp = sp_e or parsed_sp
        norm_zh = dedup_norm_text(entry.get("zh", ""))

        for prev_sp, prev_body in self._confirmed_screen:
            if body_e and prev_body and is_same_chat_message(eff_sp, body_e, prev_sp, prev_body, in_screen=True):
                return True

        for prev_sp, prev_body, prev_zh, _, ts in self._recent_entries:
            if cur - ts > DEDUP_TTL_SEC:
                continue
            if body_e and prev_body and is_same_chat_message(eff_sp, body_e, prev_sp, prev_body, in_screen=False):
                return True
            if not body_e and norm_zh and prev_zh and is_similar_text(norm_zh, prev_zh, threshold=0.80):
                return True
        return False

    def _remember_entries(self, entries: list[dict[str, str]], now: float | None = None) -> None:
        cur = time.monotonic() if now is None else now
        for e in entries:
            raw_orig = (e.get("orig") or e.get("en") or "").strip()
            sp_explicit = _NORM_RE.sub("", (e.get("speaker") or "").lower()).translate(_HOMOGLYPH_MAP)
            parsed_sp, body = extract_speaker_and_body(raw_orig)
            eff_sp = sp_explicit or parsed_sp
            norm_zh = dedup_norm_text(e.get("zh", ""))
            if body or norm_zh:
                self._recent_entries.append((eff_sp, body, norm_zh, raw_orig, cur))

    def _recent_raw_english(self, now: float | None = None) -> list[str]:
        cur = time.monotonic() if now is None else now
        out: list[str] = []
        seen: set[str] = set()
        for _, _, _, raw_en, ts in reversed(self._recent_entries):
            if cur - ts > DEDUP_TTL_SEC:
                continue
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

    def _is_text_seen(self, text: str, now: float | None = None) -> bool:
        sp, body = extract_speaker_and_body(text)
        if not body:
            return True
        cur = time.monotonic() if now is None else now

        # 1. Anything still visible on the screen never gets re-translated regardless of TTL
        for prev_sp, prev_body in self._confirmed_screen:
            if is_same_chat_message(sp, body, prev_sp, prev_body, in_screen=True):
                return True

        # 2. Anything currently queued/in-flight to cloud LLM
        for pairs in self._in_flight_lines.values():
            if any(is_same_chat_message(sp, body, s, b, in_screen=True) for s, b in pairs):
                return True

        # 云端异常只在退避窗口内跳过，过期后允许静态画面重试。
        if any(cur < due and is_same_chat_message(sp, body, s, b, in_screen=True)
               for s, b, due, _ in self._retry):
            return True

        # 3. Recently translated history within TTL
        for prev_sp, prev_body, _, _, ts in self._recent_entries:
            if cur - ts > DEDUP_TTL_SEC:
                continue
            if prev_body and is_same_chat_message(sp, body, prev_sp, prev_body, in_screen=False):
                return True
        return False

    def _has_suspected_jitter(self, text: str) -> bool:
        """Return True if a candidate new line partially resembles an on-screen line (3D background shimmer)."""
        sp, body = extract_speaker_and_body(text)
        if len(body) < 8:
            return False
        for prev_sp, prev_body, _ in self._raw_screen:
            if not prev_body:
                continue
            if sp and prev_sp and difflib.SequenceMatcher(None, sp, prev_sp).ratio() < 0.75:
                continue
            if _ngram_containment(body, prev_body) >= 0.38:
                return True
        return False

    def _remember_raw_lines(self, lines: list[str], now: float | None = None) -> None:
        cur = time.monotonic() if now is None else now
        for line in lines:
            raw = line.strip()
            sp, body = extract_speaker_and_body(raw)
            if body:
                self._recent_entries.append((sp, body, "", raw, cur))

    def _update_screen_snapshot(self, lines: list[str]) -> None:
        if not lines:
            self._empty_ocr_streak += 1
            if self._empty_ocr_streak >= 2:
                self._raw_screen.clear()
                self._confirmed_screen.clear()
                self._retry.clear()
            return
        self._empty_ocr_streak = 0
        snap: list[tuple[str, str, str]] = []
        for ln in lines:
            raw = ln.strip()
            sp, body = extract_speaker_and_body(raw)
            if body:
                snap.append((sp, body, raw))
        self._raw_screen = snap
        self._confirmed_screen = [pair for pair in self._confirmed_screen if self._visible(*pair)]
        self._retry = deque((r for r in self._retry if self._visible(*r[:2])), maxlen=60)

    def _visible(self, sp: str, body: str) -> bool:
        return any(is_same_chat_message(sp, body, s, b, in_screen=True) for s, b, _ in self._raw_screen)

    def _translation_outcome(self, lines: list[str], *, success: bool) -> None:
        for line in lines:
            sp, body = extract_speaker_and_body(line)
            matches = [r for r in self._retry if is_same_chat_message(sp, body, *r[:2], in_screen=True)]
            for record in matches:
                self._retry.remove(record)
            # 请求返回时文字可能已经滚出屏幕，不要重新引入旧画面的状态。
            if not self._visible(sp, body):
                continue
            if success:
                if (sp, body) not in self._confirmed_screen:
                    self._confirmed_screen.append((sp, body))
            else:
                count = max((r[3] for r in matches), default=0)
                delay = min(30, 3 * 2 ** min(count, 4))
                self._retry.append((sp, body, time.monotonic() + delay, count + 1))

    def _filter_fresh_local_lines(self, raw_lines: list[str]) -> list[str]:
        now = time.monotonic()
        fresh_lines: list[str] = []
        batch_pairs: list[tuple[str, str]] = []
        for ln in raw_lines:
            if self._is_text_seen(ln, now=now):
                continue
            sp, body = extract_speaker_and_body(ln)
            if any(is_same_chat_message(sp, body, bs, bb, in_screen=True) for bs, bb in batch_pairs):
                continue
            batch_pairs.append((sp, body))
            fresh_lines.append(ln)
        return fresh_lines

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
            proc = await asyncio.create_subprocess_exec(
                *_build_selector_command(),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._selector_proc = proc
            if sys.platform == "win32":
                try:
                    import ctypes
                    ctypes.windll.user32.AllowSetForegroundWindow(proc.pid)
                except Exception:
                    pass
            stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=120)
            return _parse_selector_output(proc.returncode, stdout_bytes, stderr_bytes)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if isinstance(sys.exc_info()[1], asyncio.CancelledError):
                raise
            return None
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            if self._selector_proc is proc:
                self._selector_proc = None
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
        self.reset_region_state()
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
        """Interactive snip -> immediate VLM/Local OCR + translation."""
        rect = await self.launch_selector()
        if not rect:
            return {"cancelled": True}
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

    async def _local_ocr_and_filter(
        self,
        rect: dict[str, int],
        *,
        mode: str,
        deduplicate: bool,
        pre_captured: tuple[np.ndarray, np.ndarray] | None = None,
        allow_jitter_recheck: bool = False,
        region_gen: int | None = None,
    ) -> tuple[list[str], np.ndarray, int]:
        gen = self._region_gen if region_gen is None else region_gen
        if pre_captured is not None:
            rgb_arr, gray = pre_captured
        else:
            rgb_arr, gray = await asyncio.to_thread(self.grab_region_arrays, rect)
        if mode == "chat" and self._region_gen == gen:
            self._prev_gray = gray

        merge_wraps = mode == "chat"
        raw_lines, ocr_ms = await asyncio.to_thread(
            self.local_ocr.extract_lines, rgb_arr, 0.35, merge_wraps
        )
        if mode == "chat" and self._region_gen != gen:
            return [], rgb_arr, ocr_ms
        if not raw_lines:
            if deduplicate and mode == "chat":
                self._update_screen_snapshot([])
            return [], rgb_arr, ocr_ms

        if not deduplicate:
            return raw_lines, rgb_arr, ocr_ms

        fresh_lines = self._filter_fresh_local_lines(raw_lines)

        # Two-frame confirmation when a candidate looks like partial 3D-background shimmer of an on-screen line
        if (
            allow_jitter_recheck
            and fresh_lines
            and any(self._has_suspected_jitter(ln) for ln in fresh_lines)
        ):
            await asyncio.sleep(0.22)
            if self._region_gen != gen:
                return [], rgb_arr, ocr_ms
            rgb2, gray2 = await asyncio.to_thread(self.grab_region_arrays, rect)
            lines2, ocr_ms2 = await asyncio.to_thread(
                self.local_ocr.extract_lines, rgb2, 0.35, merge_wraps
            )
            if mode == "chat" and self._region_gen == gen:
                self._prev_gray = gray2
            ocr_ms += ocr_ms2
            if lines2:
                raw_lines = lines2
                rgb_arr = rgb2
                fresh_lines = self._filter_fresh_local_lines(raw_lines)

        if mode == "chat" and self._region_gen == gen:
            self._update_screen_snapshot(raw_lines)
        return fresh_lines, rgb_arr, ocr_ms

    async def _translate_and_broadcast_lines(
        self,
        target_lines: list[str],
        rgb_arr: np.ndarray,
        *,
        mode: str,
        label: str,
        ocr_ms: int,
        remember_for_dedup: bool,
        region_gen: int | None = None,
    ) -> dict[str, Any]:
        gen = self._region_gen if region_gen is None else region_gen
        def stale() -> bool:
            # 即时截图不属于聊天框，切换聊天选区不应丢弃截图结果。
            return mode == 'chat' and self._region_gen != gen

        skipped = {'skipped': True, 'reason': 'region_changed'}
        try:
            async with self._llm_sem:
                if stale():
                    return skipped
                res = await self.llm.translate_chat_lines(target_lines)
            if stale():
                return skipped
            entries = res['entries']
            preview = await asyncio.to_thread(self.encode_preview, rgb_arr) if entries else None
        except Exception:
            if stale():
                return skipped
            if remember_for_dedup:
                self._translation_outcome(target_lines, success=False)
            raise

        # 翻译与预览均可能跨区；最后一次等待结束后才提交去重和历史。
        if stale():
            return skipped
        total_ms = ocr_ms + res['latency_ms']
        if remember_for_dedup:
            self._translation_outcome(target_lines, success=True)
            if entries:
                self._remember_raw_lines(target_lines)
                self._remember_entries(entries)
        if not entries:
            return {'empty': True, 'latency_ms': total_ms}
        item = {
            'id': uuid.uuid4().hex[:10], 'ts': datetime.now().strftime('%H:%M:%S'),
            'mode': mode, 'label': label, 'entries': entries, 'latency_ms': total_ms,
            'model': res['model'], 'preview': preview,
        }
        self.hub.record_history('ocr', item)
        await self.hub.broadcast('ocr_result', item)
        return item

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
        # 世代属于入队时的截图/选区，不能在等锁之后重新领取。
        gen = self._region_gen
        def stale() -> bool:
            return mode == 'chat' and gen != self._region_gen

        acquire_timeout = 0.001 if not wait_if_busy else 3.0
        try:
            await asyncio.wait_for(self._scan_lock.acquire(), timeout=acquire_timeout)
        except asyncio.TimeoutError:
            if stale():
                return {'skipped': True, 'reason': 'region_changed'}
            if wait_if_busy:
                await self.hub.broadcast(
                    "toast", {"level": "info", "message": "上一次画面识别进行中，请稍候再试"}
                )
            return {"skipped": True, "reason": "busy"}

        self._active_scans += 1
        # 取得锁后立即保护所有可取消的等待，首次状态广播也不例外。
        try:
            if stale():
                return {'skipped': True, 'reason': 'region_changed'}
            await self.hub.broadcast("ocr_status", {"monitoring": self._monitoring, "scanning": True})
            use_local_ocr = self.cfg_mgr.config.screen_ocr.ocr_engine == "local_ocr"
            if use_local_ocr:
                target_lines, rgb_arr, ocr_ms = await self._local_ocr_and_filter(
                    rect,
                    mode=mode,
                    deduplicate=deduplicate,
                    pre_captured=pre_captured,
                    allow_jitter_recheck=False,
                    region_gen=gen,
                )
                if stale():
                    return {'skipped': True, 'reason': 'region_changed'}
                if not target_lines:
                    return {"empty": True, "latency_ms": ocr_ms, "saved_api_call": True}
                return await self._translate_and_broadcast_lines(
                    target_lines,
                    rgb_arr,
                    mode=mode,
                    label=label,
                    ocr_ms=ocr_ms,
                    remember_for_dedup=(deduplicate or remember_for_dedup),
                    region_gen=gen,
                )

            if pre_captured is not None:
                rgb_arr, gray = pre_captured
            else:
                rgb_arr, gray = await asyncio.to_thread(self.grab_region_arrays, rect)

            jpeg_bytes = await asyncio.to_thread(self.encode_jpeg, rgb_arr)
            if stale():
                return {'skipped': True, 'reason': 'region_changed'}
            seen_hint = self._recent_raw_english() if deduplicate else None
            res = await self.llm.translate_screenshot(jpeg_bytes, mode=mode, seen_texts=seen_hint)
            # 云端迟到的结果不能更新新选区基线、去重缓存或历史。
            if stale():
                return {'skipped': True, 'reason': 'region_changed'}
            entries = res["entries"]
            total_ms = res["latency_ms"]
            model_label = res["model"]
            # 仅聊天框成功响应且未切区时推进画面基线；snip 或失败时不覆盖监控基线。
            if mode == "chat" and self._region_gen == gen:
                self._prev_gray = gray

            if deduplicate:
                fresh: list[dict[str, str]] = []
                batch_seen: list[tuple[str, str]] = []
                for e in entries:
                    if self._is_duplicate(e):
                        continue
                    sp_explicit = _NORM_RE.sub("", (e.get("speaker") or "").lower()).translate(_HOMOGLYPH_MAP)
                    parsed_sp, body_e = extract_speaker_and_body((e.get("orig") or e.get("en") or "").strip())
                    eff_sp = sp_explicit or parsed_sp
                    if body_e and any(is_same_chat_message(eff_sp, body_e, bs, bb, in_screen=True) for bs, bb in batch_seen):
                        continue
                    if body_e:
                        batch_seen.append((eff_sp, body_e))
                    fresh.append(e)
                if fresh:
                    self._remember_entries(fresh)
                entries = fresh
            elif remember_for_dedup and entries:
                self._remember_entries(entries)

            if not entries:
                return {"empty": True, "latency_ms": total_ms}

            preview = await asyncio.to_thread(self.encode_preview, rgb_arr)
            if stale():
                return {'skipped': True, 'reason': 'region_changed'}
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
            if stale():
                return {'skipped': True, 'reason': 'region_changed'}
            await self.hub.broadcast("toast", {"level": "error", "message": f"画面翻译失败: {exc}"})
            raise
        finally:
            self._scan_lock.release()
            self._active_scans = max(0, self._active_scans - 1)
            if self._active_scans == 0:
                # 结束广播被取消或失败时，后续扫描仍能取得锁。
                await self.hub.broadcast("ocr_status", {"monitoring": self._monitoring, "scanning": False})

    def _spawn_bg_translation(
        self,
        target_lines: list[str],
        rgb_arr: np.ndarray,
        *,
        label: str,
        ocr_ms: int,
        region_gen: int | None = None,
    ) -> None:
        gen = self._region_gen if region_gen is None else region_gen
        inflight_pairs = [extract_speaker_and_body(ln) for ln in target_lines]
        inflight_pairs = [(sp, bd) for sp, bd in inflight_pairs if bd]
        if gen != self._region_gen:
            return

        async def _runner() -> None:
            if gen != self._region_gen:
                return
            self._active_scans += 1
            try:
                await self.hub.broadcast("ocr_status", {"monitoring": self._monitoring, "scanning": True})
                await self._translate_and_broadcast_lines(
                    target_lines,
                    rgb_arr,
                    mode="chat",
                    label=label,
                    ocr_ms=ocr_ms,
                    remember_for_dedup=True,
                    region_gen=gen,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if gen == self._region_gen:
                    await self.hub.broadcast("toast", {"level": "error", "message": f"画面翻译失败: {exc}"})
            finally:
                self._active_scans = max(0, self._active_scans - 1)
                if self._active_scans == 0:
                    await self.hub.broadcast("ocr_status", {"monitoring": self._monitoring, "scanning": False})

        task = asyncio.create_task(_runner())
        self._in_flight_lines[task] = inflight_pairs
        self._bg_tasks.add(task)

        def release(done: asyncio.Task[Any]) -> None:
            # 即使任务首次调度前已取消，也只清理它自己的登记。
            self._in_flight_lines.pop(done, None)
            self._bg_tasks.discard(done)

        task.add_done_callback(release)

    async def start_monitor(self) -> dict[str, Any]:
        region = self.get_active_region()
        if not region:
            raise ValueError("请先框选至少一个游戏聊天框区域，再开启自动监控。")
        if self._monitoring:
            return {"monitoring": True, "region": region.model_dump()}

        self._monitoring = True
        self._prev_gray = None
        self._empty_ocr_streak = 0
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
        bg = list(self._bg_tasks)
        for t in bg:
            t.cancel()
        if bg:
            await asyncio.gather(*bg, return_exceptions=True)
        self._bg_tasks.clear()
        self.clear_dedup_cache()
        self._active_scans = 0
        await self.hub.broadcast("ocr_status", {"monitoring": False, "scanning": False})
        return {"monitoring": False}

    async def close(self) -> None:
        """Stop monitor, kill any lingering screen selector overlay, and free thread mss handles."""
        await self.stop_monitor()
        proc = self._selector_proc
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        self._selector_proc = None
        _close_thread_mss()

    async def _monitor_loop(self) -> None:
        first_run = True
        empty_streak = 0
        idle_polls = 0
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
                use_local_ocr = cfg.ocr_engine == "local_ocr"
                if use_local_ocr:
                    if self._scan_lock.locked():
                        await asyncio.sleep(0.25)
                        continue
                    gen = self._region_gen
                    rect = region.model_dump()
                    rgb_arr, curr_gray = await asyncio.to_thread(self.grab_region_arrays, rect)
                    if gen != self._region_gen:
                        continue
                    score = (
                        100.0
                        if first_run or self._prev_gray is None
                        else compute_image_change_score(self._prev_gray, curr_gray)
                    )
                    # Local OCR is free on CPU: trigger sensitively on >= 0.55% diff or every 3rd poll
                    effective_diff = min(cfg.diff_threshold, 0.55)
                    retry_due = any(due <= time.monotonic() for _, _, due, _ in self._retry)
                    should_scan = first_run or score >= effective_diff or idle_polls >= 2 or retry_due
                    if should_scan:
                        async with self._scan_lock:
                            if gen != self._region_gen:
                                continue
                            first_run = False
                            idle_polls = 0
                            target_lines, stable_rgb, ocr_ms = await self._local_ocr_and_filter(
                                rect,
                                mode="chat",
                                deduplicate=True,
                                pre_captured=(rgb_arr, curr_gray),
                                allow_jitter_recheck=True,
                                region_gen=gen,
                            )
                            if target_lines and gen == self._region_gen:
                                empty_streak = 0
                                self._spawn_bg_translation(
                                    target_lines,
                                    stable_rgb,
                                    label=region.name,
                                    ocr_ms=ocr_ms,
                                    region_gen=gen,
                                )
                            else:
                                empty_streak = min(empty_streak + 1, 4)
                    else:
                        idle_polls += 1
                else:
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
                        gen = self._region_gen
                        rgb_arr, curr_gray = await asyncio.to_thread(self.grab_region_arrays, region.model_dump())
                        if gen != self._region_gen:
                            continue
                        score = (
                            100.0
                            if self._prev_gray is None
                            else compute_image_change_score(self._prev_gray, curr_gray)
                        )
                        if score >= cfg.diff_threshold:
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

            sleep_sec = base_interval + min(empty_streak * 0.4, 1.6)
            await asyncio.sleep(sleep_sec)
