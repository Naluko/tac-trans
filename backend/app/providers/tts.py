from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any
from urllib.parse import quote

import edge_tts
import httpx
import numpy as np
import soundfile as sf

from app.config import ConfigManager, is_deepseek_base_url
from app.logger import AppLogger
from app.providers.http_client import get_http_client
from app.security import is_masked_secret, redact_secrets

_FEMALE_HINTS = ("aria", "ava", "emma", "jenny", "sonia", "natasha", "svetlana", "stella", "michelle", "libby")
_DEFAULT_MAX_CACHE_BYTES = 24 * 1024 * 1024
_MAX_SINGLE_CACHE_BYTES = 2 * 1024 * 1024
_DOUBAO_TTS3_BASE = "https://voice.cn-beijing.volces.com"
_DOUBAO_TTS2_PATH = "/api/v3/tts/unidirectional"

_DOUBAO_V3_LANG_MAP = {
    "auto": "auto",
    "en": "en-US",
    "ru": "ru-RU",
    "zh-cn": "zh-CN",
}


def _format_doubao_error(status: int, code: Any, message: str, raw_preview: str = "") -> str:
    detail = redact_secrets(message or raw_preview or "合成失败")
    code_str = str(code or status or "")
    low = f"{code_str} {detail}".lower()
    hint = ""
    if "45000010" in low or "load grant" in low or status == 401 or "unauthorized" in low or "api_key" in low:
        hint = "（鉴权失败：请确认填写的是火山「豆包语音」新版控制台 API Key 而非火山方舟 Key，并已开通 TTS 3.0/2.0 服务；若用旧版 AppID+Token 请切换鉴权模式）"
    elif "55000000" in low or "mismatch" in low or "voice_id" in low or "not found" in low:
        hint = "（请确认模型版本 TTS 3.0 / 2.0 与当前音色 ID 版本匹配：3.0 音色不可用于 2.0，反之亦然）"
    return f"豆包语音 TTS 失败 ({code_str}): {detail}{hint}"


def _decode_audio_bytes(raw_bytes: bytes, source_label: str) -> tuple[np.ndarray, int]:
    """Decode WAV/MP3/OGG bytes into contiguous float32 (N, C) audio."""
    try:
        audio, sr = sf.read(io.BytesIO(raw_bytes), dtype="float32")
    except Exception as exc:
        raise RuntimeError(f"{source_label} 音频解码失败: {exc}") from exc
    if audio.ndim == 1:
        audio = audio.reshape(-1, 1)
    return audio, int(sr)


class TtsClient:
    """Consistent multi-language (EN/RU) TTS supporting DeepSeek, Volcengine Doubao TTS & Edge-TTS."""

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
        base_url, api_key = self.cfg_mgr.resolve_deepseek_tts()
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
        return _decode_audio_bytes(resp.content, "DeepSeek TTS")

    async def _synthesize_doubao_v3(
        self,
        text: str,
        token: str,
        voice: str,
        *,
        language: str = "auto",
        similarity: str = "high_fidelity",
        speech_rate: int = 0,
        loudness_rate: int = 0,
        pitch: int = 0,
    ) -> tuple[np.ndarray, int]:
        """Doubao Seed-TTS 3.0 HTTP JSONL streaming endpoint (voice.cn-beijing.volces.com)."""
        client = get_http_client()
        rate_int = max(-50, min(100, int(speech_rate)))
        loudness_int = max(-50, min(100, int(loudness_rate)))
        pitch_int = max(-12, min(12, int(pitch)))

        speed = round(max(0.5, min(2.0, 1.0 + rate_int / 100.0)), 2)
        volume = round(max(0.5, min(2.0, 1.0 + loudness_int / 100.0)), 2)
        is_hi_fi = similarity == "high_fidelity"
        is_cloned_voice = bool(voice) and not voice.endswith("_bigtts")

        voice_settings: dict[str, Any] = {
            "speed": speed,
            "volume": volume,
            "pitch": pitch_int,
        }
        if is_cloned_voice:
            voice_settings["similarity_boost"] = is_hi_fi

        payload = {
            "text": text,
            "model_id": "doubao-seed-tts-3.0",
            "language_code": _DOUBAO_V3_LANG_MAP.get(language, "auto"),
            "output_format": {
                "format": "mp3",
                "sample_rate": 48000 if is_hi_fi else 24000,
                "bit_rate": 160000 if is_hi_fi else 64000,
            },
            "voice_settings": voice_settings,
            "enable_subtitle": False,
            "enable_markdown_filter": True,
        }
        headers = {
            "Content-Type": "application/json",
            "X-Api-Key": token,
            "X-Request-Id": str(uuid.uuid4()),
        }
        endpoint = f"{_DOUBAO_TTS3_BASE}/api/v3/text-to-speech/{quote(voice, safe='')}/streaming"
        try:
            resp = await client.post(endpoint, headers=headers, json=payload, timeout=25.0)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"豆包语音 TTS 3.0 网络请求失败: {exc}") from exc

        audio_buf = bytearray()
        for raw_line in resp.text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
                if not line or line == "[DONE]":
                    continue
            try:
                chunk = json.loads(line)
            except ValueError:
                continue
            if not isinstance(chunk, dict):
                continue
            ev = chunk.get("event")
            if ev == "audio" and isinstance(chunk.get("audio"), str) and chunk["audio"]:
                audio_buf.extend(base64.b64decode(chunk["audio"]))
            elif ev == "final":
                break
            elif ev == "error" or isinstance(chunk.get("error"), dict):
                err = chunk.get("error") if isinstance(chunk.get("error"), dict) else chunk
                raise RuntimeError(
                    _format_doubao_error(
                        resp.status_code,
                        err.get("code") or chunk.get("code"),
                        str(err.get("message") or chunk.get("message") or ""),
                        resp.text[:220],
                    )
                )

        if resp.status_code >= 400 and not audio_buf:
            raise RuntimeError(_format_doubao_error(resp.status_code, resp.status_code, "", resp.text[:220]))
        if not audio_buf:
            raise RuntimeError(f"豆包语音 TTS 3.0 返回空音频: {redact_secrets(resp.text[:200])}")
        return _decode_audio_bytes(bytes(audio_buf), "豆包语音 TTS 3.0")

    async def _synthesize_doubao_v2(
        self,
        text: str,
        app_id: str,
        token: str,
        auth_mode: str,
        voice: str,
        *,
        base_url: str = "https://openspeech.bytedance.com",
        language: str = "auto",
        similarity: str = "high_fidelity",
        speech_rate: int = 0,
        loudness_rate: int = 0,
        pitch: int = 0,
    ) -> tuple[np.ndarray, int]:
        """Doubao Seed-TTS 2.0 HTTP unidirectional streaming endpoint (openspeech.bytedance.com)."""
        aid = app_id.strip()
        is_cloned_voice = bool(voice) and not voice.endswith("_bigtts")
        effective_res_id = "seed-icl-2.0" if is_cloned_voice else "seed-tts-2.0"

        rate_int = max(-50, min(100, int(speech_rate)))
        loudness_int = max(-50, min(100, int(loudness_rate)))
        pitch_int = max(-12, min(12, int(pitch)))
        sample_rate = 48000 if similarity == "high_fidelity" else 24000
        lang_tag = (language or "auto").strip()
        client = get_http_client()

        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "X-Api-Resource-Id": effective_res_id,
            "X-Api-Request-Id": str(uuid.uuid4()),
        }
        if auth_mode == "legacy_app" and aid:
            headers["X-Api-App-Id"] = aid
            headers["X-Api-Access-Key"] = token
        else:
            headers["X-Api-Key"] = token

        additions_obj: dict[str, Any] = {"disable_markdown_filter": True}
        if pitch_int != 0:
            additions_obj["post_process"] = {"pitch": pitch_int}
        if lang_tag and lang_tag != "auto":
            additions_obj["explicit_language"] = lang_tag
        else:
            additions_obj["enable_auto_language_recognition"] = True
            if is_cloned_voice and similarity == "high_fidelity":
                additions_obj["tone_fidelity"] = True

        payload_v2 = {
            "user": {"uid": aid or "tactrans"},
            "req_params": {
                "text": text,
                "speaker": voice,
                "audio_params": {
                    "format": "mp3",
                    "sample_rate": sample_rate,
                    "speech_rate": rate_int,
                    "loudness_rate": loudness_int,
                },
                "additions": json.dumps(additions_obj, ensure_ascii=False),
            },
        }
        endpoint = f"{base_url.rstrip('/')}{_DOUBAO_TTS2_PATH}"
        try:
            resp = await client.post(endpoint, headers=headers, json=payload_v2, timeout=25.0)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"豆包语音 TTS 2.0 网络请求失败: {exc}") from exc
        if resp.status_code >= 400:
            err_msg = ""
            err_code: Any = resp.status_code
            try:
                body = resp.json()
                hdr = body.get("header") if isinstance(body.get("header"), dict) else body
                err_code = hdr.get("code") or err_code
                err_msg = str(hdr.get("message") or body.get("message") or "")
            except Exception:
                pass
            raise RuntimeError(_format_doubao_error(resp.status_code, err_code, err_msg, resp.text[:220]))

        ctype = (resp.headers.get("content-type") or "").lower()
        if ctype.startswith("audio/") or resp.content[:3] == b"ID3" or resp.content[:4] == b"RIFF":
            return _decode_audio_bytes(resp.content, "豆包语音 TTS 2.0")

        audio_buf = bytearray()
        for raw_line in resp.text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
                if not line or line == "[DONE]":
                    continue
            try:
                chunk = json.loads(line)
            except ValueError:
                continue
            if not isinstance(chunk, dict):
                continue
            code = chunk.get("code")
            if code in (0, None):
                data_b64 = chunk.get("data")
                if isinstance(data_b64, str) and data_b64:
                    audio_buf.extend(base64.b64decode(data_b64))
            elif int(code) == 20000000:
                break
            else:
                raise RuntimeError(
                    _format_doubao_error(
                        resp.status_code,
                        code,
                        str(chunk.get("message") or chunk.get("msg") or ""),
                        resp.text[:220],
                    )
                )

        if not audio_buf:
            raise RuntimeError(f"豆包语音 TTS 2.0 返回空音频: {redact_secrets(resp.text[:200])}")
        return _decode_audio_bytes(bytes(audio_buf), "豆包语音 TTS 2.0")

    async def _synthesize_doubao(
        self,
        text: str,
        app_id: str,
        access_key: str,
        resource_id: str,
        speaker: str,
        *,
        auth_mode: str = "api_key",
        base_url: str = "https://openspeech.bytedance.com",
        language: str = "auto",
        similarity: str = "high_fidelity",
        speech_rate: int = 0,
        loudness_rate: int = 0,
        pitch: int = 0,
    ) -> tuple[np.ndarray, int]:
        token = access_key.strip()
        if not token:
            raise RuntimeError("火山豆包语音 TTS 需要填写 API Key / Access Token")
        res_id = (resource_id or "seed-tts-2.0").strip()
        if res_id == "seed-tts-3.0":
            voice = (speaker or "multi_male_jamie_v3_uranus_bigtts").strip()
            return await self._synthesize_doubao_v3(
                text,
                token,
                voice,
                language=language,
                similarity=similarity,
                speech_rate=speech_rate,
                loudness_rate=loudness_rate,
                pitch=pitch,
            )
        voice = (speaker or "en_male_tim_uranus_bigtts").strip()
        return await self._synthesize_doubao_v2(
            text,
            app_id,
            token,
            auth_mode,
            voice,
            base_url=base_url,
            language=language,
            similarity=similarity,
            speech_rate=speech_rate,
            loudness_rate=loudness_rate,
            pitch=pitch,
        )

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
                    return _decode_audio_bytes(bytes(mp3_buf), "Edge-TTS")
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
        doubao_overrides: dict[str, Any] | None = None,
        strict_engine: bool = False,
        use_cache: bool | None = None,
    ) -> tuple[np.ndarray, int, int]:
        """Returns (float32_audio_array, sample_rate, latency_ms)."""
        t0 = time.perf_counter()
        # 严格试听默认重新合成，读写均绕过普通播报缓存。
        allow_cache = (not strict_engine) if use_cache is None else bool(use_cache)
        vo = self.cfg_mgr.config.voice_out
        target_lang = lang or self.cfg_mgr.config.target_language
        engine = tts_engine or vo.tts_engine
        ds_selected_voice = deepseek_tts_voice or vo.deepseek_tts_voice

        # Resolve Doubao settings (unified OpenSpeech vault + live unsaved preview overrides)
        db_base_url, vault_app_id, vault_access_key, vault_auth_mode = self.cfg_mgr.resolve_doubao_speech()
        db_ov = doubao_overrides or {}
        db_auth_mode = str(db_ov.get("doubao_tts_auth_mode") or vault_auth_mode or "api_key")
        raw_ov_aid = db_ov.get("doubao_tts_app_id")
        db_app_id = str(raw_ov_aid).strip() if raw_ov_aid is not None and str(raw_ov_aid).strip() else vault_app_id
        if strict_engine and raw_ov_aid == "":
            db_app_id = ""
        raw_ov_key = db_ov.get("doubao_tts_access_key")
        if isinstance(raw_ov_key, str) and raw_ov_key.strip() and not is_masked_secret(raw_ov_key):
            db_access_key = raw_ov_key.strip()
        elif strict_engine and raw_ov_key == "":
            # 显式清空代表验证空凭证；None 和脱敏占位符仍可使用已保存密钥。
            db_access_key = ""
        else:
            db_access_key = vault_access_key
        db_resource_id = str(db_ov.get("doubao_tts_resource_id") or vo.doubao_tts_resource_id or "seed-tts-2.0")
        db_voice = str(
            db_ov.get("doubao_tts_voice_ru" if target_lang == "ru" else "doubao_tts_voice")
            or (vo.doubao_tts_voice_ru if target_lang == "ru" else vo.doubao_tts_voice)
        )
        db_lang = str(db_ov.get("doubao_tts_language") or vo.doubao_tts_language or "auto")
        db_similarity = str(db_ov.get("doubao_tts_similarity") or vo.doubao_tts_similarity or "high_fidelity")
        db_rate = int(
            db_ov.get("doubao_tts_speech_rate")
            if db_ov.get("doubao_tts_speech_rate") is not None
            else vo.doubao_tts_speech_rate
        )
        db_loudness = int(
            db_ov.get("doubao_tts_loudness_rate")
            if db_ov.get("doubao_tts_loudness_rate") is not None
            else vo.doubao_tts_loudness_rate
        )
        db_pitch = int(
            db_ov.get("doubao_tts_pitch")
            if db_ov.get("doubao_tts_pitch") is not None
            else vo.doubao_tts_pitch
        )

        # Choose Edge voice matching language
        edge_voice = voice or (vo.tts_voice_ru if target_lang == "ru" else vo.tts_voice)
        r = rate or vo.tts_rate
        p = pitch or vo.tts_pitch

        base_url, api_key = self.cfg_mgr.resolve_deepseek_tts()
        has_deepseek = bool(api_key.strip() and is_deepseek_base_url(base_url))

        ds_cache_key = (text.strip(), "deepseek_tts", ds_selected_voice, "", "", target_lang)
        db_cache_key = (
            text.strip(),
            "doubao_tts",
            f"{db_voice}|{db_lang}|{db_similarity}",
            f"{db_rate}|{db_loudness}",
            f"{db_resource_id}|{db_pitch}",
            target_lang,
        )
        edge_cache_key = (text.strip(), "edge_tts", edge_voice, r, p, target_lang)

        if allow_cache and engine == "deepseek_tts" and has_deepseek:
            cached = self._cache_get(ds_cache_key)
            if cached is not None:
                audio, sr = cached
                self._log("info", f"TTS 命中本地缓存 ({ds_selected_voice}, 0ms)", text)
                return audio, sr, 0
        elif allow_cache and engine == "doubao_tts":
            cached = self._cache_get(db_cache_key)
            if cached is not None:
                audio, sr = cached
                self._log("info", f"TTS 命中本地缓存 ({db_voice}, 0ms)", text)
                return audio, sr, 0
        elif allow_cache:
            cached = self._cache_get(edge_cache_key)
            if cached is not None:
                audio, sr = cached
                self._log("info", f"TTS 命中本地缓存 ({edge_voice}, 0ms)", text)
                return audio, sr, 0

        # 1a. Volcengine Doubao TTS
        if engine == "doubao_tts":
            try:
                audio, sr = await self._synthesize_doubao(
                    text,
                    app_id=db_app_id,
                    access_key=db_access_key,
                    resource_id=db_resource_id,
                    speaker=db_voice,
                    auth_mode=db_auth_mode,
                    base_url=db_base_url,
                    language=db_lang,
                    similarity=db_similarity,
                    speech_rate=db_rate,
                    loudness_rate=db_loudness,
                    pitch=db_pitch,
                )
                if allow_cache:
                    self._cache_put(db_cache_key, audio, sr)
                ms = int((time.perf_counter() - t0) * 1000)
                self._log("info", f"豆包语音 TTS 合成完成 ({db_voice}, {target_lang.upper()}, {ms}ms)", text)
                return audio, sr, ms
            except Exception as exc:
                if strict_engine:
                    raise
                self._log("warn", f"豆包语音 TTS 异常，切换 Edge-TTS: {exc}")

        # 1b. Preferred engine: DeepSeek official domestic TTS (zero TLS resets, 100% identical voice across Squad & Public mic!)
        if engine == "deepseek_tts":
            if has_deepseek:
                ds_voice = ds_selected_voice
                try:
                    audio, sr = await self._synthesize_deepseek(text, ds_voice)
                    if allow_cache:
                        self._cache_put(ds_cache_key, audio, sr)
                    ms = int((time.perf_counter() - t0) * 1000)
                    self._log("info", f"DeepSeek TTS 合成完成 ({ds_voice}, {target_lang.upper()}, {ms}ms)", text)
                    return audio, sr, ms
                except Exception as exc:
                    if strict_engine:
                        raise
                    self._log("warn", f"DeepSeek TTS 异常，切换 Edge-TTS: {exc}")
            elif strict_engine:
                raise RuntimeError("DeepSeek 官方 TTS 需要先在「API Key 管理」中填写 DeepSeek API Key")

        # 2. Edge-TTS (with 4 retries so Bing TLS resets don't randomly drop to SAPI5 female Zira!)
        try:
            audio, sr = await self._synthesize_edge(text, edge_voice, r, p)
            if allow_cache:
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
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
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
