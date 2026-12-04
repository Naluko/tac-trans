from __future__ import annotations

import asyncio
import base64
import hashlib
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

from app.config import PROVIDER_PRESETS, ConfigManager, is_deepseek_base_url, validate_api_base_url
from app.logger import AppLogger
from app.providers.doubao_auth import doubao_auth_headers
from app.providers.http_client import get_http_client
from app.security import is_masked_secret, redact_secrets, validate_header_secret

_FEMALE_HINTS = ("aria", "ava", "emma", "jenny", "sonia", "natasha", "svetlana", "stella", "michelle", "libby")
_DEFAULT_MAX_CACHE_BYTES = 24 * 1024 * 1024
_MAX_SINGLE_CACHE_BYTES = 2 * 1024 * 1024
_DOUBAO_DEFAULT_BASE = str(PROVIDER_PRESETS["doubao_speech"]["base_url"])
_DOUBAO_TTS3_BASE = "https://voice.cn-beijing.volces.com"
_DOUBAO_TTS2_PATH = "/api/v3/tts/unidirectional"
_FISH_DEFAULT_BASE = "https://api.fish.audio"
_FISH_DEFAULT_MODEL = "s3-pro-free"

_DOUBAO_V3_LANG_MAP = {
    "auto": "auto",
    "en": "en-US",
    "ru": "ru-RU",
    "zh-cn": "zh-CN",
}


def _format_http_error(exc: httpx.HTTPError) -> str:
    """格式化 httpx 异常，避免 ReadTimeout 等空消息异常出现空白报错。"""
    detail = redact_secrets(str(exc)).strip()
    if detail:
        return detail
    return type(exc).__name__


def _format_doubao_error(status: int, code: Any, message: str, raw_preview: str = "") -> str:
    detail = redact_secrets(message or raw_preview or "合成失败")
    code_str = str(code or status or "")
    low = f"{code_str} {detail}".lower()
    hint = ""
    if status == 403:
        hint = "（请核对新版豆包语音 X-Api-Key，并确认控制台已为该账号开通对应 TTS 资源 ID 的授权）"
    elif "45000010" in low or "load grant" in low or status == 401 or "unauthorized" in low or "api_key" in low:
        hint = "（鉴权失败：请确认填写的是火山「豆包语音」新版控制台 X-Api-Key 而非火山方舟 Key）"
    elif "55000000" in low or "mismatch" in low or "voice_id" in low or "not found" in low:
        hint = "（请确认模型版本 TTS 3.0 / 2.0 与当前音色 ID 版本匹配：3.0 音色不可用于 2.0，反之亦然）"
    return f"豆包语音 TTS 失败 ({code_str}): {detail}{hint}"


def _cache_account(base_url: str, api_key: str) -> tuple[str, str]:
    # 端点和账户均决定语音资源归属，缓存中只保留不可逆的密钥指纹。
    return base_url.strip().rstrip("/"), hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def _doubao_v3_endpoint(base_url: str) -> str:
    # 两个官方配置地址最终访问同一端点，查缓存之前也必须校验凭证归属。
    if base_url.strip().rstrip("/") not in ("", _DOUBAO_DEFAULT_BASE, _DOUBAO_TTS3_BASE):
        raise ValueError("豆包语音 TTS 3.0 仅支持官方端点，不支持自定义 Base URL；如需自定义网关请切换为 TTS 2.0 或恢复默认地址")
    return _DOUBAO_TTS3_BASE


def _normalize_fish_tts_endpoint(base_url: str) -> str:
    clean = (base_url or _FISH_DEFAULT_BASE).strip().rstrip("/")
    if not clean:
        clean = _FISH_DEFAULT_BASE
    if clean.endswith("/v1/tts"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/tts"
    return f"{clean}/v1/tts"


def _format_fish_error(status: int, raw_preview: str = "") -> str:
    detail = redact_secrets(raw_preview or "合成失败")
    hint = ""
    if status in (401, 403):
        hint = "（鉴权失败：请检查 Fish Audio API Key 是否正确且有效）"
    elif status == 402:
        hint = "（额度不足或当前模型未开放免费额度：请确认模型 ID 为 s3-pro-free 或检查账户余额）"
    elif status == 404:
        hint = "（未找到指定资源或音色 reference_id 不存在，请检查音色 ID 是否正确或留空使用默认音色）"
    elif status == 422:
        hint = "（参数校验失败：请检查模型 ID 与音色参数范围）"
    elif status == 429:
        hint = "（请求过于频繁，触发 Fish Audio 限流，请稍后再试）"
    return f"Fish Audio TTS 失败 ({status}): {detail}{hint}"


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
        self._cache: OrderedDict[tuple[str, ...], tuple[np.ndarray, int]] = OrderedDict()
        self._cache_max = max(0, cache_size)
        self._max_cache_bytes = max(0, max_cache_bytes)
        self._cache_bytes = 0

    def _cache_get(self, key: tuple[str, ...]) -> tuple[np.ndarray, int] | None:
        with self._cache_lock:
            hit = self._cache.get(key)
            if hit is None:
                return None
            self._cache.move_to_end(key)
            audio, sr = hit
            return audio.copy(), sr

    def _cache_put(self, key: tuple[str, ...], audio: np.ndarray, sr: int) -> None:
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

    async def _synthesize_deepseek(
        self,
        text: str,
        voice_id: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> tuple[np.ndarray, int]:
        if base_url is None or api_key is None:
            def_url, def_key = self.cfg_mgr.resolve_deepseek_tts()
        use_url = (base_url if base_url is not None else def_url).strip().rstrip("/")
        use_key = validate_header_secret(api_key if api_key is not None else def_key)
        if not use_key or not is_deepseek_base_url(use_url):
            raise RuntimeError("DeepSeek TTS 需要配置 DeepSeek 官方 API Key")
        url = f"{use_url}/tools/tts"
        client = get_http_client()
        try:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {use_key}"},
                json={"text": text, "voice_id": voice_id, "format": "wav"},
                timeout=20.0,
            )
        except httpx.HTTPError as exc:
            raise RuntimeError(f"DeepSeek TTS 网络请求失败: {_format_http_error(exc)}") from exc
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
            "X-Request-Id": str(uuid.uuid4()),
        }
        headers.update(doubao_auth_headers(token))
        endpoint = f"{_DOUBAO_TTS3_BASE}/api/v3/text-to-speech/{quote(voice, safe='')}/streaming"
        audio_buf = bytearray()
        raw_preview_parts: list[str] = []
        preview_chars = 0
        status_code = 200

        def _consume_line(raw_line: str, cur_status: int) -> bool:
            nonlocal preview_chars
            line = raw_line.strip()
            if not line or line.startswith(":"):
                return False
            if line.startswith("data:"):
                line = line[5:].strip()
                if not line or line == "[DONE]":
                    return False
            if preview_chars < 260 and '"event": "audio"' not in line and '"event":"audio"' not in line:
                raw_preview_parts.append(line[: 260 - preview_chars])
                preview_chars += len(raw_preview_parts[-1])
            try:
                chunk = json.loads(line)
            except ValueError:
                return False
            if not isinstance(chunk, dict):
                return False
            ev = chunk.get("event")
            if ev == "audio" and isinstance(chunk.get("audio"), str) and chunk["audio"]:
                try:
                    audio_buf.extend(base64.b64decode(chunk["audio"]))
                except (ValueError, TypeError) as exc:
                    raise RuntimeError(f"豆包语音 TTS 3.0 音频解码失败: {exc}") from exc
                return False
            if ev == "final":
                return True
            if ev == "error" or isinstance(chunk.get("error"), dict):
                err = chunk.get("error") if isinstance(chunk.get("error"), dict) else chunk
                preview_text = "\n".join(raw_preview_parts)[:220]
                raise RuntimeError(
                    _format_doubao_error(
                        cur_status,
                        err.get("code") or chunk.get("code"),
                        str(err.get("message") or chunk.get("message") or ""),
                        preview_text,
                    )
                )
            return False

        # 真实 httpx 客户端使用流式读取，收到 final 事件即结束，避免代理或服务端延迟关流触发读超时。
        use_stream = isinstance(client, httpx.AsyncClient) or getattr(client, "_supports_stream", False) is True
        try:
            if use_stream:
                async with client.stream("POST", endpoint, headers=headers, json=payload, timeout=25.0) as resp:
                    status_code = resp.status_code
                    async for raw_line in resp.aiter_lines():
                        if _consume_line(raw_line, status_code):
                            break
            else:
                resp = await client.post(endpoint, headers=headers, json=payload, timeout=25.0)
                status_code = resp.status_code
                for raw_line in resp.text.splitlines():
                    if _consume_line(raw_line, status_code):
                        break
        except httpx.HTTPError as exc:
            raise RuntimeError(f"豆包语音 TTS 3.0 网络请求失败: {_format_http_error(exc)}") from exc

        raw_preview = "\n".join(raw_preview_parts)
        if status_code >= 400 and not audio_buf:
            raise RuntimeError(_format_doubao_error(status_code, status_code, "", raw_preview[:220]))
        if not audio_buf:
            raise RuntimeError(f"豆包语音 TTS 3.0 返回空音频: {redact_secrets(raw_preview[:200])}")
        return _decode_audio_bytes(bytes(audio_buf), "豆包语音 TTS 3.0")

    async def _synthesize_doubao_v2(
        self,
        text: str,
        token: str,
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
        is_cloned_voice = bool(voice) and not voice.endswith("_bigtts")
        effective_res_id = "seed-icl-2.0" if is_cloned_voice else "seed-tts-2.0"

        rate_int = max(-50, min(100, int(speech_rate)))
        loudness_int = max(-50, min(100, int(loudness_rate)))
        pitch_int = max(-12, min(12, int(pitch)))
        sample_rate = 48000 if similarity == "high_fidelity" else 24000
        lang_tag = (language or "auto").strip()

        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "X-Api-Resource-Id": effective_res_id,
            "X-Api-Request-Id": str(uuid.uuid4()),
        }
        headers.update(doubao_auth_headers(token))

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
            "user": {"uid": "tactrans"},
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
        client = get_http_client()
        try:
            resp = await client.post(endpoint, headers=headers, json=payload_v2, timeout=25.0)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"豆包语音 TTS 2.0 网络请求失败: {_format_http_error(exc)}") from exc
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
                    try:
                        audio_buf.extend(base64.b64decode(data_b64))
                    except (ValueError, TypeError) as exc:
                        raise RuntimeError(f"豆包语音 TTS 2.0 音频解码失败: {exc}") from exc
            elif str(code) == "20000000":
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
        access_key: str,
        resource_id: str,
        speaker: str,
        *,
        base_url: str = "https://openspeech.bytedance.com",
        language: str = "auto",
        similarity: str = "high_fidelity",
        speech_rate: int = 0,
        loudness_rate: int = 0,
        pitch: int = 0,
    ) -> tuple[np.ndarray, int]:
        token = validate_header_secret(access_key)
        if not token:
            raise RuntimeError("尚未配置「火山豆包语音 (OpenSpeech)」API Key，请先在「设置 → API Key 管理」中填写")
        res_id = (resource_id or "seed-tts-2.0").strip()
        if res_id == "seed-tts-3.0":
            # 3.0 始终请求固定的官方域名，只接受归属于官方端点的凭证。
            _doubao_v3_endpoint(base_url)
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
            token,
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
        deadline = time.monotonic() + 20.0
        for attempt in range(4):
            remaining = deadline - time.monotonic()
            if remaining <= 0.2:
                break
            try:
                async with asyncio.timeout(min(10.0, remaining)):
                    comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
                    mp3_buf = bytearray()
                    async for chunk in comm.stream():
                        if chunk["type"] == "audio":
                            mp3_buf.extend(chunk["data"])
                    if mp3_buf:
                        return _decode_audio_bytes(bytes(mp3_buf), "Edge-TTS")
                    last_err = RuntimeError("Edge-TTS 返回空音频流")
            except TimeoutError as exc:
                last_err = TimeoutError("Edge-TTS 合成超时") if not str(exc) else exc
            except Exception as exc:
                last_err = exc
            if attempt < 3 and (deadline - time.monotonic()) > 0.5:
                await asyncio.sleep(0.18 * (attempt + 1))
        raise RuntimeError(f"Edge-TTS 连接失败: {redact_secrets(str(last_err))}")

    def _doubao_credentials(self, overrides: dict[str, Any], strict: bool) -> tuple[str, str]:
        saved_url, key = self.cfg_mgr.resolve_doubao_speech()
        raw_url = overrides.get("doubao_tts_base_url")
        url = saved_url
        if raw_url is not None:
            # 显式清空与保存配置一致，恢复官方地址，再按最终地址判断凭证归属。
            url = validate_api_base_url(str(raw_url).strip() or _DOUBAO_DEFAULT_BASE).rstrip("/")
        if url.rstrip("/") != saved_url.rstrip("/"):
            # 更换目标地址后，脱敏或缺省字段都不能引用旧地址的凭证。
            key = ""
        raw_key = overrides.get("doubao_tts_api_key")
        if raw_key is None:
            raw_key = overrides.get("doubao_tts_access_key")
        if isinstance(raw_key, str) and not is_masked_secret(raw_key):
            draft_key = validate_header_secret(raw_key)
            if draft_key or strict:
                key = draft_key
        return url, validate_header_secret(key)

    def _fish_credentials(self, overrides: dict[str, Any], strict: bool) -> tuple[str, str]:
        saved_url, key = self.cfg_mgr.resolve_fish_tts()
        raw_url = overrides.get("fish_tts_base_url")
        url = saved_url
        if raw_url is not None:
            # 显式清空时恢复官方默认地址，再按最终目标地址判定是否能复用已保存密钥。
            url = validate_api_base_url(str(raw_url).strip() or _FISH_DEFAULT_BASE).rstrip("/")
        if url.rstrip("/") != saved_url.rstrip("/"):
            key = ""
        raw_key = overrides.get("fish_tts_api_key")
        if isinstance(raw_key, str) and not is_masked_secret(raw_key):
            draft_key = validate_header_secret(raw_key)
            if draft_key or strict:
                key = draft_key
        return url, validate_header_secret(key)

    async def _synthesize_fish(
        self,
        text: str,
        *,
        api_key: str,
        base_url: str = _FISH_DEFAULT_BASE,
        model: str = _FISH_DEFAULT_MODEL,
        reference_id: str = "",
        emotion: str = "",
        speed: float = 1.0,
        volume: int = 0,
        temperature: float = 0.7,
        top_p: float = 0.7,
        latency: str = "balanced",
        chunk_length: int = 200,
        normalize: bool = True,
        mp3_bitrate: int = 128,
    ) -> tuple[np.ndarray, int]:
        token = validate_header_secret(api_key)
        if not token:
            raise RuntimeError("Fish Audio TTS 需要先填写 API Key")
        use_model = (model or _FISH_DEFAULT_MODEL).strip() or _FISH_DEFAULT_MODEL
        emo = emotion.strip()
        synth_text = f"{emo} {text.strip()}" if emo else text.strip()
        ref_id = reference_id.strip()

        speed_val = round(max(0.5, min(2.0, float(speed))), 2)
        volume_int = max(-20, min(20, int(volume)))
        temp_val = round(max(0.0, min(1.0, float(temperature))), 2)
        top_p_val = round(max(0.0, min(1.0, float(top_p))), 2)
        chunk_len_int = max(100, min(300, int(chunk_length)))
        latency_mode = "normal" if str(latency or "").strip().lower() == "normal" else "balanced"
        try:
            bitrate_raw = int(mp3_bitrate)
        except (TypeError, ValueError):
            bitrate_raw = 128
        bitrate_int = bitrate_raw if bitrate_raw in (64, 128, 192) else 128

        payload: dict[str, Any] = {
            "text": synth_text,
            "format": "mp3",
            "mp3_bitrate": bitrate_int,
            "normalize": bool(normalize),
            "chunk_length": chunk_len_int,
            "latency": latency_mode,
            "temperature": temp_val,
            "top_p": top_p_val,
            "prosody": {
                "speed": speed_val,
                "volume": volume_int,
            },
        }
        if ref_id:
            payload["reference_id"] = ref_id

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "model": use_model,
        }
        endpoint = _normalize_fish_tts_endpoint(base_url)
        client = get_http_client()
        try:
            resp = await client.post(endpoint, headers=headers, json=payload, timeout=25.0)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Fish Audio TTS 网络请求失败: {_format_http_error(exc)}") from exc
        if resp.status_code >= 400:
            raise RuntimeError(_format_fish_error(resp.status_code, resp.text[:220]))
        if not resp.content:
            raise RuntimeError("Fish Audio TTS 返回空音频")
        return _decode_audio_bytes(resp.content, "Fish Audio TTS")

    def _deepseek_tts_credentials(self, overrides: dict[str, Any], strict: bool) -> tuple[str, str]:
        saved_url, key = self.cfg_mgr.resolve_deepseek_tts()
        raw_url = overrides.get("deepseek_tts_base_url")
        url = saved_url
        if raw_url is not None:
            default_ds = str(PROVIDER_PRESETS["deepseek"]["base_url"]).rstrip("/")
            url = validate_api_base_url(str(raw_url).strip() or default_ds).rstrip("/")
        if url.rstrip("/") != saved_url.rstrip("/"):
            key = ""
        raw_key = overrides.get("deepseek_tts_api_key")
        if isinstance(raw_key, str) and not is_masked_secret(raw_key):
            draft_key = validate_header_secret(raw_key)
            if draft_key or strict:
                key = draft_key
        return url, validate_header_secret(key)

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
        fish_overrides: dict[str, Any] | None = None,
        deepseek_overrides: dict[str, Any] | None = None,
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
        ds_ov = deepseek_overrides or {}

        # 每次只解析实际调用的引擎；未选中引擎的草稿可能仍是无效输入。
        if engine == "fish_tts":
            try:
                f_ov = fish_overrides or {}
                fish_model = str(f_ov.get("fish_tts_model") or vo.fish_tts_model or _FISH_DEFAULT_MODEL).strip() or _FISH_DEFAULT_MODEL
                fish_ref_en = str(
                    f_ov["fish_tts_reference_id"]
                    if f_ov.get("fish_tts_reference_id") is not None
                    else vo.fish_tts_reference_id
                ).strip()
                fish_ref_ru = str(
                    f_ov["fish_tts_reference_id_ru"]
                    if f_ov.get("fish_tts_reference_id_ru") is not None
                    else vo.fish_tts_reference_id_ru
                ).strip()
                # 俄语专用音色留空时自动回退到通用参考音色 ID。
                fish_ref = (fish_ref_ru or fish_ref_en) if target_lang == "ru" else fish_ref_en
                fish_emotion = str(
                    f_ov["fish_tts_emotion"] if f_ov.get("fish_tts_emotion") is not None else vo.fish_tts_emotion
                ).strip()
                fish_speed = float(f_ov["fish_tts_speed"] if f_ov.get("fish_tts_speed") is not None else vo.fish_tts_speed)
                fish_volume = int(f_ov["fish_tts_volume"] if f_ov.get("fish_tts_volume") is not None else vo.fish_tts_volume)
                fish_temp = float(
                    f_ov["fish_tts_temperature"] if f_ov.get("fish_tts_temperature") is not None else vo.fish_tts_temperature
                )
                fish_top_p = float(f_ov["fish_tts_top_p"] if f_ov.get("fish_tts_top_p") is not None else vo.fish_tts_top_p)
                fish_latency = str(f_ov.get("fish_tts_latency") or vo.fish_tts_latency or "balanced").strip().lower()
                fish_chunk_len = int(
                    f_ov["fish_tts_chunk_length"] if f_ov.get("fish_tts_chunk_length") is not None else vo.fish_tts_chunk_length
                )
                fish_normalize = bool(
                    f_ov["fish_tts_normalize"] if f_ov.get("fish_tts_normalize") is not None else vo.fish_tts_normalize
                )
                fish_bitrate = int(
                    f_ov["fish_tts_mp3_bitrate"] if f_ov.get("fish_tts_mp3_bitrate") is not None else vo.fish_tts_mp3_bitrate
                )
                fish_base_url, fish_api_key = self._fish_credentials(f_ov, strict_engine)
                fish_cache_key = (
                    text.strip(),
                    "fish_tts",
                    f"{fish_model}|{fish_ref}|{fish_emotion}",
                    f"{fish_speed:.2f}|{fish_volume}|{fish_temp:.2f}|{fish_top_p:.2f}",
                    f"{fish_latency}|{fish_chunk_len}|{int(fish_normalize)}|{fish_bitrate}",
                    target_lang,
                    *_cache_account(_normalize_fish_tts_endpoint(fish_base_url), fish_api_key),
                )
                if allow_cache and (cached := self._cache_get(fish_cache_key)) is not None:
                    self._log("info", f"TTS 命中本地缓存 ({fish_model}, 0ms)", text)
                    return *cached, 0
                audio, sr = await self._synthesize_fish(
                    text,
                    api_key=fish_api_key,
                    base_url=fish_base_url,
                    model=fish_model,
                    reference_id=fish_ref,
                    emotion=fish_emotion,
                    speed=fish_speed,
                    volume=fish_volume,
                    temperature=fish_temp,
                    top_p=fish_top_p,
                    latency=fish_latency,
                    chunk_length=fish_chunk_len,
                    normalize=fish_normalize,
                    mp3_bitrate=fish_bitrate,
                )
                if allow_cache:
                    self._cache_put(fish_cache_key, audio, sr)
                ms = int((time.perf_counter() - t0) * 1000)
                self._log("info", f"Fish Audio TTS 合成完成 ({fish_model}, {target_lang.upper()}, {ms}ms)", text)
                return audio, sr, ms
            except Exception as exc:
                if strict_engine:
                    raise
                self._log("warn", f"Fish Audio TTS 异常，切换 Edge-TTS: {exc}")

        if engine == "doubao_tts":
            try:
                db_ov = doubao_overrides or {}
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
                db_base_url, db_access_key = self._doubao_credentials(db_ov, strict_engine)
                endpoint = _doubao_v3_endpoint(db_base_url) if db_resource_id.strip() == "seed-tts-3.0" else db_base_url
                db_cache_key = (
                    text.strip(),
                    "doubao_tts",
                    f"{db_voice}|{db_lang}|{db_similarity}",
                    f"{db_rate}|{db_loudness}",
                    f"{db_resource_id}|{db_pitch}",
                    target_lang,
                    *_cache_account(endpoint, db_access_key),
                )
                if allow_cache and (cached := self._cache_get(db_cache_key)) is not None:
                    self._log("info", f"TTS 命中本地缓存 ({db_voice}, 0ms)", text)
                    return *cached, 0
                audio, sr = await self._synthesize_doubao(
                    text,
                    access_key=db_access_key,
                    resource_id=db_resource_id,
                    speaker=db_voice,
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

        if engine == "deepseek_tts":
            try:
                ds_base_url, ds_api_key = self._deepseek_tts_credentials(ds_ov, strict_engine)
                if not ds_api_key or not is_deepseek_base_url(ds_base_url):
                    raise RuntimeError("DeepSeek 官方 TTS 需要先在「API Key 管理」中填写 DeepSeek API Key")
                ds_voice = deepseek_tts_voice or vo.deepseek_tts_voice
                ds_cache_key = (text.strip(), engine, ds_voice, target_lang, *_cache_account(ds_base_url, ds_api_key))
                if allow_cache and (cached := self._cache_get(ds_cache_key)) is not None:
                    self._log("info", f"TTS 命中本地缓存 ({ds_voice}, 0ms)", text)
                    return *cached, 0
                audio, sr = await self._synthesize_deepseek(
                    text,
                    ds_voice,
                    base_url=ds_base_url,
                    api_key=ds_api_key,
                )
                if allow_cache:
                    self._cache_put(ds_cache_key, audio, sr)
                ms = int((time.perf_counter() - t0) * 1000)
                self._log("info", f"DeepSeek TTS 合成完成 ({ds_voice}, {target_lang.upper()}, {ms}ms)", text)
                return audio, sr, ms
            except Exception as exc:
                if strict_engine:
                    raise
                self._log("warn", f"DeepSeek TTS 异常，切换 Edge-TTS: {exc}")

        # 首选 Edge 或上游失败后才查 Edge 缓存，不覆盖已恢复的首选引擎。
        edge_voice = voice or (vo.tts_voice_ru if target_lang == "ru" else vo.tts_voice)
        r = rate or vo.tts_rate
        p = pitch or vo.tts_pitch
        edge_cache_key = (text.strip(), "edge_tts", edge_voice, r, p, target_lang)
        if allow_cache and (cached := self._cache_get(edge_cache_key)) is not None:
            self._log("info", f"TTS 命中 Edge-TTS 缓存 ({edge_voice}, 0ms)", text)
            return *cached, 0

        # 2. Edge-TTS (with 4 retries so Bing TLS resets don't randomly drop to SAPI5 female Zira!)
        try:
            audio, sr = await self._synthesize_edge(text, edge_voice, r, p)
            if allow_cache:
                self._cache_put(edge_cache_key, audio, sr)
            ms = int((time.perf_counter() - t0) * 1000)
            self._log("info", f"Edge-TTS 合成完成 ({edge_voice}, {ms}ms)", text)
            return audio, sr, ms
        except Exception as edge_err:
            # 严格试听必须报告所选引擎的实际错误。
            if strict_engine:
                raise
            # 凭证解析也可能失败；坏草稿不得阻断最终的离线降级。
            try:
                ds_base_url, ds_api_key = self._deepseek_tts_credentials(ds_ov, False)
                if ds_api_key and is_deepseek_base_url(ds_base_url):
                    is_female = any(h in edge_voice.lower() for h in _FEMALE_HINTS)
                    ds_voice = "stella" if is_female else "tide"
                    audio, sr = await self._synthesize_deepseek(
                        text, ds_voice, base_url=ds_base_url, api_key=ds_api_key,
                    )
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
