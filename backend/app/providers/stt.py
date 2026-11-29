from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from app.config import ConfigManager, is_deepseek_base_url
from app.providers.http_client import get_http_client
from app.providers.llm import LlmClient
from app.security import redact_secrets

_RETRYABLE_STATUS = {429, 502, 503, 504}


class SttClient:
    """Unified Speech-to-Text + Translation pipeline supporting DeepSeek /tools/asr, Whisper/SenseVoice, and Qwen-Omni."""

    def __init__(self, cfg_mgr: ConfigManager, llm: LlmClient) -> None:
        self.cfg_mgr = cfg_mgr
        self.llm = llm

    async def transcribe_only(
        self,
        wav_bytes: bytes,
        language: str | None = None,
    ) -> tuple[str, int, str]:
        t0 = time.perf_counter()
        base_url, api_key, model, stt_mode = self.cfg_mgr.resolve_stt()
        if not api_key.strip():
            raise ValueError("尚未配置 API Key，请先在「设置」中填写。")

        headers = {"Authorization": f"Bearer {api_key.strip()}"}
        use_deepseek_asr = stt_mode == "deepseek_asr" or is_deepseek_base_url(base_url)
        client = get_http_client()

        url = f"{base_url}/tools/asr" if use_deepseek_asr else f"{base_url}/audio/transcriptions"
        data: dict[str, str] | None = None
        if not use_deepseek_asr:
            data = {"model": model}
            if language:
                data["language"] = language

        last_err: Exception | None = None
        for attempt in range(2):
            files = {"file": ("audio.wav", wav_bytes, "audio/wav")}
            try:
                if use_deepseek_asr:
                    resp = await client.post(url, headers=headers, files=files, timeout=25.0)
                else:
                    resp = await client.post(url, headers=headers, data=data, files=files, timeout=25.0)
                if resp.status_code in _RETRYABLE_STATUS and attempt == 0:
                    await asyncio.sleep(0.2)
                    continue
                if resp.status_code >= 400:
                    prefix = "DeepSeek 语音识别失败" if use_deepseek_asr else "语音识别失败"
                    raise RuntimeError(f"{prefix} ({resp.status_code}): {redact_secrets(resp.text[:260])}")
                try:
                    body = resp.json()
                except ValueError as exc:
                    raise RuntimeError(f"语音识别返回非 JSON 响应: {redact_secrets(resp.text[:200])}") from exc
                if not isinstance(body, dict):
                    raise RuntimeError("语音识别返回格式异常")
                text = str(body.get("text") or "").strip()
                out_model = "deepseek-asr" if use_deepseek_asr else model
                return text, int((time.perf_counter() - t0) * 1000), out_model
            except httpx.HTTPError as exc:
                last_err = exc
                if attempt == 0:
                    await asyncio.sleep(0.2)
                    continue
                raise RuntimeError(f"语音识别网络请求失败: {exc}") from exc
        raise RuntimeError(f"语音识别请求失败: {last_err}")

    async def speech_to_translated(
        self,
        wav_bytes: bytes,
        direction: str = "en_to_zh",
        style: str = "callout",
    ) -> dict[str, Any]:
        _, _, _, stt_mode = self.cfg_mgr.resolve_stt()

        if stt_mode == "chat_audio":
            return await self.llm.audio_chat_translate(
                wav_bytes, direction=direction, style=style
            )

        # DeepSeek /tools/asr or standard OpenAI/SiliconFlow /audio/transcriptions + LLM translate
        # Do NOT force language="en" on teammate speech so BOTH English & Russian are auto-detected!
        lang = None if direction == "en_to_zh" else "zh"
        transcript, stt_ms, stt_model = await self.transcribe_only(wav_bytes, language=lang)
        cleaned = transcript.strip()
        if not cleaned or len(cleaned) < 2:
            return {
                "empty": True,
                "original": "",
                "translated": "",
                "latency_ms": stt_ms,
                "model": stt_model,
            }

        if direction == "en_to_zh":
            res = await self.llm.translate_en_to_zh(cleaned)
            return {
                "empty": False,
                "original": cleaned,
                "translated": res["zh"],
                "latency_ms": stt_ms + res["latency_ms"],
                "model": f"{stt_model} + {res['model']}",
            }
        else:
            res = await self.llm.translate_zh_to_target(cleaned, style=style)
            return {
                "empty": False,
                "original": cleaned,
                "translated": res["target_text"],
                "latency_ms": stt_ms + res["latency_ms"],
                "model": f"{stt_model} + {res['model']}",
            }
