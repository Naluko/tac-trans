from __future__ import annotations

import asyncio
import io
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict

import edge_tts
import httpx
import numpy as np
import soundfile as sf

from app.config import ConfigManager, is_deepseek_base_url
from app.logger import AppLogger
from app.providers.http_client import get_http_client
from app.security import redact_secrets

_FEMALE_HINTS = ("aria", "ava", "emma", "jenny", "sonia", "natasha", "svetlana", "stella", "michelle", "libby")
_DEFAULT_MAX_CACHE_BYTES = 24 * 1024 * 1024
_MAX_SINGLE_CACHE_BYTES = 2 * 1024 * 1024


class TtsClient:
    """Consistent multi-language (EN/RU) TTS supporting DeepSeek /tools/tts (domestic, 100% consistent) & Edge-TTS."""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        logger: AppLogger | None = None,
        cache_size: int = 64,
        max_cache_bytes: int = _DEFAULT_MAX_CACHE_BYTES,
    ) -> None:
        self.cfg_mgr = cfg_mgr
        self.logger = logger
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str, str, str, str, str], tuple[np.ndarray, int]] = OrderedDict()
        self._cache_max = max(0, cache_size)
        self._max_cache_bytes = max(0, max_cache_bytes)
        self._cache_bytes = 0

    def _cache_get(self, key: tuple[str, str, str, str, str, str]) -> tuple[np.ndarray, int] | None:
        with self._cache_lock:
            hit = self._cache.get(key)
            if hit is None:
                return None
            self._cache.move_to_end(key)
            audio, sr = hit
            return audio.copy(), sr

    def _cache_put(self, key: tuple[str, str, str, str, str, str], audio: np.ndarray, sr: int) -> None:
        if self._cache_max <= 0 or self._max_cache_bytes <= 0:
            return
        arr_copy = audio.copy()
        nbytes = int(arr_copy.nbytes)
        if nbytes <= 0 or nbytes > min(_MAX_SINGLE_CACHE_BYTES, self._max_cache_bytes):
            return
        with self._cache_lock:
            old = self._cache.pop(key, None)
            if old is not None:
                self._cache_bytes -= int(old[0].nbytes)
            self._cache[key] = (arr_copy, sr)
            self._cache.move_to_end(key)
            self._cache_bytes += nbytes
            while len(self._cache) > self._cache_max or self._cache_bytes > self._max_cache_bytes:
                _, (evicted_arr, _) = self._cache.popitem(last=False)
                self._cache_bytes -= int(evicted_arr.nbytes)

    def _log(self, level: str, msg: str, detail: str = "") -> None:
        if self.logger:
            self.logger.log("TTS语音", msg, level=level, detail=detail)  # type: ignore[arg-type]

    async def _synthesize_deepseek(self, text: str, voice_id: str) -> tuple[np.ndarray, int]:
        base_url, api_key, _ = self.cfg_mgr.resolve_llm()
        if not api_key.strip() or not is_deepseek_base_url(base_url):
            raise RuntimeError("DeepSeek TTS 需要配置 DeepSeek 官方 API Key")
        url = f"{base_url}/tools/tts"
        client = get_http_client()
        try:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key.strip()}"},
                json={"text": text, "voice_id": voice_id, "format": "wav"},
                timeout=20.0,
            )
        except httpx.HTTPError as exc:
            raise RuntimeError(f"DeepSeek TTS 网络请求失败: {exc}") from exc
        if resp.status_code >= 400:
            raise RuntimeError(f"DeepSeek TTS 失败 ({resp.status_code}): {redact_secrets(resp.text[:200])}")
        try:
            audio, sr = sf.read(io.BytesIO(resp.content), dtype="float32")
        except Exception as exc:
            raise RuntimeError(f"DeepSeek TTS 音频解码失败: {exc}") from exc
        if audio.ndim == 1:
            audio = audio.reshape(-1, 1)
        return audio, int(sr)

    async def _synthesize_edge(self, text: str, voice: str, rate: str, pitch: str) -> tuple[np.ndarray, int]:
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
                mp3_buf = bytearray()
                async for chunk in comm.stream():
                    if chunk["type"] == "audio":
                        mp3_buf.extend(chunk["data"])
                if mp3_buf:
                    audio, sr = sf.read(io.BytesIO(bytes(mp3_buf)), dtype="float32")
                    if audio.ndim == 1:
                        audio = audio.reshape(-1, 1)
                    return audio, int(sr)
                last_err = RuntimeError("Edge-TTS 返回空音频流")
            except Exception as exc:
                last_err = exc
            if attempt < 3:
                await asyncio.sleep(0.18 * (attempt + 1))
        raise RuntimeError(f"Edge-TTS 连接失败: {last_err}")

    async def synthesize_pcm(
        self,
        text: str,
        voice: str | None = None,
        rate: str | None = None,
        pitch: str | None = None,
        lang: str | None = None,
        tts_engine: str | None = None,
        deepseek_tts_voice: str | None = None,
    ) -> tuple[np.ndarray, int, int]:
        """Returns (float32_audio_array, sample_rate, latency_ms)."""
        t0 = time.perf_counter()
        vo = self.cfg_mgr.config.voice_out
        target_lang = lang or self.cfg_mgr.config.target_language
        engine = tts_engine or vo.tts_engine
        ds_selected_voice = deepseek_tts_voice or vo.deepseek_tts_voice

        # Choose Edge voice matching language
        edge_voice = voice or (vo.tts_voice_ru if target_lang == "ru" else vo.tts_voice)
        r = rate or vo.tts_rate
        p = pitch or vo.tts_pitch

        base_url, api_key, _ = self.cfg_mgr.resolve_llm()
        has_deepseek = bool(api_key.strip() and is_deepseek_base_url(base_url))

        ds_cache_key = (text.strip(), "deepseek_tts", ds_selected_voice, "", "", target_lang)
        edge_cache_key = (text.strip(), "edge_tts", edge_voice, r, p, target_lang)

        if engine == "deepseek_tts" and has_deepseek:
            cached = self._cache_get(ds_cache_key)
            if cached is not None:
                audio, sr = cached
                self._log("info", f"TTS 命中本地缓存 ({ds_selected_voice}, 0ms)", text)
                return audio, sr, 0
        else:
            cached = self._cache_get(edge_cache_key)
            if cached is not None:
                audio, sr = cached
                self._log("info", f"TTS 命中本地缓存 ({edge_voice}, 0ms)", text)
                return audio, sr, 0

        # 1. Preferred engine: DeepSeek official domestic TTS (zero TLS resets, 100% identical voice across Squad & Public mic!)
        if engine == "deepseek_tts" and has_deepseek:
            ds_voice = ds_selected_voice
            try:
                audio, sr = await self._synthesize_deepseek(text, ds_voice)
                self._cache_put(ds_cache_key, audio, sr)
                ms = int((time.perf_counter() - t0) * 1000)
                self._log("info", f"DeepSeek TTS 合成完成 ({ds_voice}, {target_lang.upper()}, {ms}ms)", text)
                return audio, sr, ms
            except Exception as exc:
                self._log("warn", f"DeepSeek TTS 异常，切换 Edge-TTS: {exc}")

        # 2. Edge-TTS (with 4 retries so Bing TLS resets don't randomly drop to SAPI5 female Zira!)
        try:
            audio, sr = await self._synthesize_edge(text, edge_voice, r, p)
            self._cache_put(edge_cache_key, audio, sr)
            ms = int((time.perf_counter() - t0) * 1000)
            self._log("info", f"Edge-TTS 合成完成 ({edge_voice}, {ms}ms)", text)
            return audio, sr, ms
        except Exception as edge_err:
            # Fallback to DeepSeek TTS matching the selected voice's gender BEFORE SAPI5!
            if has_deepseek:
                is_female = any(h in edge_voice.lower() for h in _FEMALE_HINTS)
                ds_voice = "stella" if is_female else "tide"
                try:
                    audio, sr = await self._synthesize_deepseek(text, ds_voice)
                    ms = int((time.perf_counter() - t0) * 1000)
                    self._log(
                        "warn",
                        f"Edge-TTS 网络抖动，已自动用同性别 DeepSeek TTS ({ds_voice}) 兜底 ({ms}ms)",
                        str(edge_err),
                    )
                    return audio, sr, ms
                except Exception:
                    pass

            # Last-resort offline Windows SAPI5 fallback
            if sys.platform == "win32":
                self._log("warn", "在线 TTS 均不可用，回退 Windows 本地语音", str(edge_err))
                audio, sr = await asyncio.to_thread(self._windows_sapi_fallback, text)
                return audio, sr, int((time.perf_counter() - t0) * 1000)

            raise RuntimeError(f"TTS 合成失败: {edge_err}") from edge_err

    def _windows_sapi_fallback(self, text: str) -> tuple[np.ndarray, int]:
        fd, wav_path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            ps_script = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                "$en = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'en-*' } | Select-Object -First 1; "
                "if ($en) { $s.SelectVoice($en.VoiceInfo.Name) }; "
                "$s.Rate = 2; "
                "$s.SetOutputToWaveFile($env:TACTRANS_TTS_WAV); "
                "$s.Speak($env:TACTRANS_TTS_TEXT); "
                "$s.Dispose();"
            )
            env = dict(os.environ)
            env["TACTRANS_TTS_TEXT"] = text
            env["TACTRANS_TTS_WAV"] = wav_path
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                env=env,
                capture_output=True,
                timeout=12,
                check=True,
            )
            audio, sr = sf.read(wav_path, dtype="float32")
            if audio.ndim == 1:
                audio = audio.reshape(-1, 1)
            return audio, int(sr)
        finally:
            try:
                os.remove(wav_path)
            except OSError:
                pass
