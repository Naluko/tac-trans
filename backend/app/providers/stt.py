from __future__ import annotations

import asyncio
import base64
import gzip
import io
import json
import math
import struct
import time
import uuid
import wave
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import (
    PROVIDER_PRESETS,
    ConfigManager,
    infer_override_stt_mode,
    infer_stt_mode,
    is_deepseek_base_url,
    validate_api_base_url,
)
from app.providers.doubao_auth import doubao_auth_headers
from app.providers.http_client import get_http_client
from app.providers.llm import LlmClient
from app.security import redact_secrets, validate_header_secret

_RETRYABLE_STATUS = {429, 502, 503, 504}
_DOUBAO_ASR_NOSTREAM_PATH = "/api/v3/sauc/bigmodel_nostream"
_DOUBAO_ASR_FLASH_PATH = "/api/v3/auc/bigmodel/recognize/flash"
_DOUBAO_SAUC_DEFAULT = "volc.seedasr.sauc.duration"
_DOUBAO_SAUC_CONCURRENT = "volc.seedasr.sauc.concurrent"
_DOUBAO_FLASH_MODEL = "volc.bigasr.auc_turbo"

# Binary frame constants from Volcengine SAUC protocol (sauc_python/protocol.py)
_PROTO_V1 = 0b0001
_MSG_FULL_CLIENT_REQ = 0b0001
_MSG_AUDIO_ONLY_REQ = 0b0010
_MSG_SERVER_FULL_RESP = 0b1001
_MSG_SERVER_ERROR_RESP = 0b1111
_FLAG_POS_SEQ = 0b0001
_FLAG_NEG_WITH_SEQ = 0b0011
_SERIAL_JSON = 0b0001
_COMPRESS_GZIP = 0b0001


class _DoubaoAsrError(RuntimeError):
    """Internal Doubao ASR error carrying authorization grant failure signal for auto-fallback."""

    def __init__(self, message: str, *, is_not_granted: bool = False) -> None:
        super().__init__(message)
        self.is_not_granted = is_not_granted


def _is_not_granted_signal(code: str | int, detail: str, http_status: int = 0) -> bool:
    low = f"{code} {detail}".lower()
    return (
        http_status == 403
        or "45000030" in low
        or "requested resource not granted" in low
        or "authorization_error" in low
    )


def _format_doubao_asr_error(code: str | int, message: str, model_label: str, http_status: int = 0) -> str:
    detail = redact_secrets(message or "识别失败")
    code_str = str(code or http_status or "")
    low = f"{code_str} {detail}".lower()
    hint = ""
    if http_status != 401 and _is_not_granted_signal(code_str, detail, http_status=http_status):
        hint = (
            f"（当前凭证未开通或资源 ID 不匹配「{model_label}」：请核对新版 X-Api-Key，并检查「语音识别模型 / 资源 ID」是否与火山「豆包语音」控制台已开通的流式识别服务一致—"
            "如 2.0 小时版 volc.seedasr.sauc.duration / 并发版 volc.seedasr.sauc.concurrent 或 1.0 volc.bigasr.sauc.duration）"
        )
    elif (
        "45000010" in low
        or "authentication_error" in low
        or http_status == 401
        or "load grant" in low
    ):
        hint = (
            "（鉴权失败：请确认填写的是火山「豆包语音」新版控制台 X-Api-Key 而非火山方舟 Key）"
        )
    return f"豆包语音识别失败 ({code_str}): {detail}{hint}"


def _inspect_wav_meta(wav_bytes: bytes) -> tuple[int, int, int]:
    """Read (channels, sample_width_bytes, sample_rate) from WAV bytes, defaulting to 16k mono 16-bit."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            ch = int(wf.getnchannels() or 1)
            sw = int(wf.getsampwidth() or 2)
            sr = int(wf.getframerate() or 16000)
            return ch, sw, sr
    except Exception:
        return 1, 2, 16000


def _build_sauc_full_request(seq: int, payload: dict[str, Any]) -> bytes:
    header = bytes(
        [
            (_PROTO_V1 << 4) | 1,
            (_MSG_FULL_CLIENT_REQ << 4) | _FLAG_POS_SEQ,
            (_SERIAL_JSON << 4) | _COMPRESS_GZIP,
            0x00,
        ]
    )
    compressed = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return header + struct.pack(">i", seq) + struct.pack(">I", len(compressed)) + compressed


def _build_sauc_audio_request(seq: int, segment: bytes, *, is_last: bool) -> bytes:
    flags = _FLAG_NEG_WITH_SEQ if is_last else _FLAG_POS_SEQ
    send_seq = -seq if is_last else seq
    header = bytes(
        [
            (_PROTO_V1 << 4) | 1,
            (_MSG_AUDIO_ONLY_REQ << 4) | flags,
            (_SERIAL_JSON << 4) | _COMPRESS_GZIP,
            0x00,
        ]
    )
    compressed = gzip.compress(segment)
    return header + struct.pack(">i", send_seq) + struct.pack(">I", len(compressed)) + compressed


def _parse_sauc_response(msg: bytes) -> dict[str, Any]:
    if len(msg) < 4:
        return {"code": 0, "is_last_package": False, "payload_msg": None, "raw_text": ""}
    header_size = msg[0] & 0x0F
    msg_type = msg[1] >> 4
    flags = msg[1] & 0x0F
    serial = msg[2] >> 4
    comp = msg[2] & 0x0F

    payload = msg[header_size * 4 :]
    payload_sequence = 0
    is_last = False
    code = 0

    if flags & 0x01 and len(payload) >= 4:
        payload_sequence = struct.unpack(">i", payload[:4])[0]
        payload = payload[4:]
    if flags & 0x02:
        is_last = True
    if flags & 0x04 and len(payload) >= 4:
        payload = payload[4:]  # event int

    if msg_type == _MSG_SERVER_FULL_RESP and len(payload) >= 4:
        payload_size = struct.unpack(">I", payload[:4])[0]
        body_slice = payload[4:]
        payload = body_slice[:payload_size] if len(body_slice) >= payload_size else body_slice
    elif msg_type == _MSG_SERVER_ERROR_RESP and len(payload) >= 8:
        code = struct.unpack(">i", payload[:4])[0]
        payload_size = struct.unpack(">I", payload[4:8])[0]
        body_slice = payload[8:]
        payload = body_slice[:payload_size] if len(body_slice) >= payload_size else body_slice

    if not payload:
        return {
            "code": code,
            "is_last_package": is_last,
            "payload_sequence": payload_sequence,
            "payload_msg": None,
            "raw_text": "",
        }

    if comp == _COMPRESS_GZIP:
        try:
            payload = gzip.decompress(payload)
        except Exception:
            pass

    raw_text = payload.decode("utf-8", errors="replace")
    payload_msg: Any = None
    if serial == _SERIAL_JSON:
        try:
            payload_msg = json.loads(raw_text)
        except Exception:
            payload_msg = None

    return {
        "code": code,
        "is_last_package": is_last,
        "payload_sequence": payload_sequence,
        "payload_msg": payload_msg,
        "raw_text": raw_text,
    }


def _extract_sauc_text(payload_msg: Any) -> str:
    if not isinstance(payload_msg, dict):
        return ""
    res = payload_msg.get("result")
    if isinstance(res, list):
        res = res[0] if res and isinstance(res[0], dict) else None
    if isinstance(res, dict):
        utterances = res.get("utterances")
        if isinstance(utterances, list) and utterances:
            utt_items: list[tuple[str, str]] = []
            speaker_order: dict[str, int] = {}
            for u in utterances:
                if not isinstance(u, dict):
                    continue
                u_text = str(u.get("text") or "").strip()
                if not u_text:
                    continue
                adds = u.get("additions")
                spk = str(
                    (adds.get("speaker_id") if isinstance(adds, dict) else None)
                    or u.get("speaker_id")
                    or ""
                ).strip()
                if spk and spk not in speaker_order:
                    speaker_order[spk] = len(speaker_order) + 1
                utt_items.append((spk, u_text))

            if len(speaker_order) >= 2:
                grouped: list[tuple[str, str]] = []
                for spk, u_text in utt_items:
                    tag = f"说话人{speaker_order[spk]}" if spk else "说话人"
                    if grouped and grouped[-1][0] == tag:
                        prev_tag, prev_txt = grouped[-1]
                        grouped[-1] = (prev_tag, f"{prev_txt} {u_text}".strip())
                    else:
                        grouped.append((tag, u_text))
                return "\n".join(f"[{tag}] {txt}" for tag, txt in grouped)

            full_text = str(res.get("text") or "").strip()
            if full_text:
                return full_text
            return " ".join(txt for _, txt in utt_items).strip()
        return str(res.get("text") or "").strip()
    return str(payload_msg.get("text") or "").strip()


def _make_test_wav_bytes(duration_sec: float = 0.5, sample_rate: int = 16000) -> bytes:
    """Generate a valid 16-bit mono WAV test clip (soft 440Hz sine) for ASR connectivity checks."""
    num_frames = max(1600, int(duration_sec * sample_rate))
    samples = bytearray(num_frames * 2)
    step = 2.0 * math.pi * 440.0 / float(sample_rate)
    for i in range(num_frames):
        val = int(800.0 * math.sin(step * i))
        struct.pack_into("<h", samples, i * 2, val)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(samples))
    return buf.getvalue()


def _http_to_ws_url(base_url: str, path: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.startswith("https://"):
        ws_base = "wss://" + cleaned[len("https://") :]
    elif cleaned.startswith("http://"):
        ws_base = "ws://" + cleaned[len("http://") :]
    elif cleaned.startswith(("wss://", "ws://")):
        ws_base = cleaned
    else:
        ws_base = "wss://" + cleaned
    return f"{ws_base}{path}"


_DIRECT_WS_DOMAINS = ("bytedance.com", "volces.com", "volcengine.com")


def _prefer_direct_ws(url: str) -> bool:
    """国内火山豆包域名优先直连，避免 Windows SelectorEventLoop 经 HTTP 代理 start_tls 复位。"""
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return any(host == dom or host.endswith(f".{dom}") for dom in _DIRECT_WS_DOMAINS)


def _ws_connect(url: str, headers: dict[str, str], *, proxy: str | bool | None = None, _explicit_proxy: bool = False):
    import websockets

    eff_proxy = proxy if _explicit_proxy else (None if _prefer_direct_ws(url) else True)
    return websockets.connect(
        url,
        additional_headers=headers,
        open_timeout=10.0,
        close_timeout=5.0,
        proxy=eff_proxy,
    )


def _infer_draft_stt_mode(model: str, *, base_url: str, fallback_mode: str) -> str:
    """自定义目标只按实际地址和模型推断，不携带旧厂商的协议优先级。"""
    if is_deepseek_base_url(base_url):
        return "deepseek_asr"
    if any(hint in model.lower() for hint in ("omni", "gemini-", "gpt-4o-audio")):
        return "chat_audio"
    return fallback_mode


class SttClient:
    """Unified Speech-to-Text + Translation pipeline supporting DeepSeek, Doubao OpenSpeech, Whisper/SenseVoice, and Qwen-Omni."""

    def __init__(self, cfg_mgr: ConfigManager, llm: LlmClient) -> None:
        self.cfg_mgr = cfg_mgr
        self.llm = llm

    async def _transcribe_doubao_flash(
        self,
        wav_bytes: bytes,
        resource_id: str,
        language: str | None = None,
        *,
        base_url: str,
        token: str,
    ) -> tuple[str, int, str]:
        t0 = time.perf_counter()
        res_id = (resource_id or _DOUBAO_FLASH_MODEL).strip()
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "X-Api-Resource-Id": res_id,
            "X-Api-Request-Id": str(uuid.uuid4()),
            "X-Api-Sequence": "-1",
        }
        headers.update(doubao_auth_headers(token))

        audio_obj: dict[str, Any] = {
            "data": base64.b64encode(wav_bytes).decode("ascii"),
            "format": "wav",
        }
        if language == "zh":
            audio_obj["language"] = "zh-CN"

        payload = {
            "user": {"uid": "tactrans"},
            "audio": audio_obj,
            "request": {
                "model_name": "bigmodel",
                "enable_itn": True,
                "enable_punc": True,
            },
        }
        url = f"{base_url.rstrip('/')}{_DOUBAO_ASR_FLASH_PATH}"
        client = get_http_client()
        try:
            resp = await client.post(url, headers=headers, json=payload, timeout=25.0)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"豆包语音识别网络请求失败: {redact_secrets(str(exc))}") from exc

        status_code = str(resp.headers.get("X-Api-Status-Code") or "").strip()
        status_msg = str(resp.headers.get("X-Api-Message") or "").strip()
        if status_code == "20000003" and resp.status_code < 400:
            return "", int((time.perf_counter() - t0) * 1000), res_id
        if resp.status_code >= 400 or (status_code and status_code != "20000000"):
            err_detail = redact_secrets(status_msg or resp.text[:240])
            code_val = status_code or resp.status_code
            raise _DoubaoAsrError(
                _format_doubao_asr_error(code_val, err_detail, res_id, http_status=resp.status_code),
                is_not_granted=_is_not_granted_signal(code_val, err_detail, http_status=resp.status_code),
            )

        try:
            body = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"豆包语音识别返回非 JSON 响应: {redact_secrets(resp.text[:200])}") from exc
        if not isinstance(body, dict):
            raise RuntimeError("豆包语音识别返回格式异常")
        res_obj = body.get("result")
        raw_text = (res_obj.get("text") if isinstance(res_obj, dict) else _extract_sauc_text(res_obj)) or body.get("text") or ""
        text = str(raw_text).strip()
        return text, int((time.perf_counter() - t0) * 1000), res_id

    async def _transcribe_doubao_sauc_nostream(
        self,
        wav_bytes: bytes,
        resource_id: str,
        language: str | None = None,
        *,
        base_url: str,
        token: str,
    ) -> tuple[str, int, str]:
        t0 = time.perf_counter()
        res_id = (resource_id or _DOUBAO_SAUC_DEFAULT).strip() or _DOUBAO_SAUC_DEFAULT
        ws_url = _http_to_ws_url(base_url, _DOUBAO_ASR_NOSTREAM_PATH)

        base_headers: dict[str, str] = {
            "X-Api-Resource-Id": res_id,
        }
        base_headers.update(doubao_auth_headers(token))

        channels, samp_width, sr = _inspect_wav_meta(wav_bytes)
        segment_size = max(3200, channels * samp_width * sr * 200 // 1000)

        audio_cfg: dict[str, Any] = {
            "format": "wav",
            "codec": "raw",
            "rate": sr,
            "bits": samp_width * 8,
            "channel": channels,
        }
        if language == "zh":
            audio_cfg["language"] = "zh-CN"

        request_cfg: dict[str, Any] = {
            "model_name": "bigmodel",
            "enable_itn": True,
            "enable_punc": True,
            "enable_ddc": True,
            "show_utterances": True,
            "enable_speaker_info": True,
        }
        if not language:
            request_cfg["enable_auto_lang"] = True

        payload = {
            "user": {"uid": "tactrans"},
            "audio": audio_cfg,
            "request": request_cfg,
        }

        if not wav_bytes:
            return "", 0, res_id
        segments = [wav_bytes[i : i + segment_size] for i in range(0, len(wav_bytes), segment_size)]

        def _extract_err_detail(parsed: dict[str, Any]) -> str:
            pmsg = parsed.get("payload_msg")
            if isinstance(pmsg, dict):
                return str(pmsg.get("message") or pmsg.get("error") or parsed.get("raw_text") or "")
            return str(parsed.get("raw_text") or "")

        def _open_ws(attempt: int):
            req_headers = {**base_headers, "X-Api-Request-Id": str(uuid.uuid4())}
            if attempt == 0:
                # 首次保持 2 参调用，兼顾单测 monkeypatch 与国内域名默认直连策略。
                return _ws_connect(ws_url, req_headers)
            try:
                # 首次直连失败后，尝试回退系统代理（兼容必须经代理出网的企业网络）。
                fallback_proxy = True if _prefer_direct_ws(ws_url) else None
                return _ws_connect(ws_url, req_headers, proxy=fallback_proxy, _explicit_proxy=True)
            except TypeError:
                return _ws_connect(ws_url, req_headers)

        final_text = ""
        for attempt in range(2):
            final_text = ""
            received_final = False
            try:
                async with asyncio.timeout(25.0):
                    async with _open_ws(attempt) as ws:
                        await ws.send(_build_sauc_full_request(1, payload))

                        # Server responds with ack / initial state after full client request
                        first_raw = await ws.recv()
                        if isinstance(first_raw, bytes):
                            first_parsed = _parse_sauc_response(first_raw)
                            if first_parsed["code"] == 20000003:
                                return "", int((time.perf_counter() - t0) * 1000), res_id
                            if first_parsed["code"] != 0:
                                detail = _extract_err_detail(first_parsed)
                                raise _DoubaoAsrError(
                                    _format_doubao_asr_error(first_parsed["code"], detail, res_id),
                                    is_not_granted=_is_not_granted_signal(first_parsed["code"], detail),
                                )
                            extracted = _extract_sauc_text(first_parsed.get("payload_msg"))
                            if extracted:
                                final_text = extracted
                            received_final = first_parsed["is_last_package"]
                            if received_final:
                                return final_text, int((time.perf_counter() - t0) * 1000), res_id

                        async def _sender() -> None:
                            seq = 2
                            total = len(segments)
                            for idx, seg in enumerate(segments):
                                is_last = idx == total - 1
                                await ws.send(_build_sauc_audio_request(seq, seg, is_last=is_last))
                                if not is_last:
                                    seq += 1
                                    await asyncio.sleep(0.01)

                        sender_task = asyncio.create_task(_sender())
                        recv_task: asyncio.Task[Any] | None = None
                        try:
                            # 仅终帧代表识别完成，同时并行监控 sender_task 异常避免空等超时。
                            while not received_final:
                                recv_task = asyncio.create_task(ws.recv())
                                watch = {recv_task} if sender_task.done() else {recv_task, sender_task}
                                done, _ = await asyncio.wait(watch, return_when=asyncio.FIRST_COMPLETED)
                                if sender_task in done:
                                    sender_exc = sender_task.exception()
                                    if sender_exc is not None:
                                        raise sender_exc
                                if recv_task not in done:
                                    raw_msg = await recv_task
                                else:
                                    raw_msg = recv_task.result()
                                if isinstance(raw_msg, bytes):
                                    parsed = _parse_sauc_response(raw_msg)
                                    if parsed["code"] == 20000003:
                                        return "", int((time.perf_counter() - t0) * 1000), res_id
                                    if parsed["code"] != 0:
                                        detail = _extract_err_detail(parsed)
                                        raise _DoubaoAsrError(
                                            _format_doubao_asr_error(parsed["code"], detail, res_id),
                                            is_not_granted=_is_not_granted_signal(parsed["code"], detail),
                                        )
                                    extracted = _extract_sauc_text(parsed.get("payload_msg"))
                                    if extracted:
                                        final_text = extracted
                                    received_final = parsed["is_last_package"]
                                elif isinstance(raw_msg, str):
                                    try:
                                        txt_obj = json.loads(raw_msg)
                                    except Exception:
                                        txt_obj = {}
                                    if isinstance(txt_obj, dict):
                                        t_val = _extract_sauc_text(txt_obj)
                                        if t_val:
                                            final_text = t_val
                        finally:
                            # 外层取消/超时也须等收发任务退出；gather 同时取回已完成任务的异常。
                            tasks = [sender_task] if recv_task is None else [sender_task, recv_task]
                            for task in tasks:
                                if not task.done():
                                    task.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
                break
            except _DoubaoAsrError:
                raise
            except TimeoutError as exc:
                if attempt == 0:
                    await asyncio.sleep(0.2)
                    continue
                raise RuntimeError("豆包流式语音识别超时，请检查网络连接。") from exc
            except Exception as exc:
                resp = getattr(exc, "response", None)
                http_status = int(getattr(resp, "status_code", 0) or getattr(exc, "status_code", 0) or 0)
                if http_status == 0 and attempt == 0:
                    # 瞬态建连/复位错误自动重试一次，避免单次网络抖动直接失败。
                    await asyncio.sleep(0.2)
                    continue
                resp_body = getattr(resp, "body", b"")
                if isinstance(resp_body, (bytes, bytearray)):
                    resp_body = bytes(resp_body).decode("utf-8", errors="replace")
                api_msg = ""
                resp_headers = getattr(resp, "headers", None)
                if resp_headers is not None:
                    try:
                        api_msg = str(resp_headers.get("X-Api-Message") or "").strip()
                    except Exception:
                        api_msg = ""
                detail = str(api_msg or resp_body or exc).strip() or type(exc).__name__
                if http_status:
                    raise _DoubaoAsrError(
                        _format_doubao_asr_error(http_status, detail, res_id, http_status=http_status),
                        is_not_granted=_is_not_granted_signal(http_status, detail, http_status=http_status),
                    ) from exc
                raise RuntimeError(f"豆包流式语音识别连接失败: {redact_secrets(detail)}") from exc

        return final_text, int((time.perf_counter() - t0) * 1000), res_id

    async def _transcribe_doubao_asr(
        self,
        wav_bytes: bytes,
        resource_id: str,
        language: str | None = None,
        *,
        cred_override: tuple[str, str] | None = None,
    ) -> tuple[str, int, str]:
        base_url, access_key = (
            cred_override if cred_override is not None else self.cfg_mgr.resolve_doubao_speech()
        )
        token = validate_header_secret(access_key)
        if not token:
            raise ValueError("尚未配置「火山豆包语音 (OpenSpeech)」API Key，请先在「设置 → API Key 管理」中填写。")

        req_model = (resource_id or _DOUBAO_SAUC_DEFAULT).strip() or _DOUBAO_SAUC_DEFAULT
        if req_model in ("seed-asr-realtime-2.0", "volc.seedasr.auc_turbo"):
            req_model = _DOUBAO_SAUC_DEFAULT

        if req_model == _DOUBAO_FLASH_MODEL:
            try:
                return await self._transcribe_doubao_flash(
                    wav_bytes,
                    req_model,
                    language=language,
                    base_url=base_url,
                    token=token,
                )
            except _DoubaoAsrError as primary_err:
                if not primary_err.is_not_granted:
                    raise
                errs: list[tuple[str, Exception]] = [(req_model, primary_err)]
                for fallback_id in (_DOUBAO_SAUC_DEFAULT, _DOUBAO_SAUC_CONCURRENT):
                    try:
                        return await self._transcribe_doubao_sauc_nostream(
                            wav_bytes,
                            fallback_id,
                            language=language,
                            base_url=base_url,
                            token=token,
                        )
                    except _DoubaoAsrError as fb_err:
                        errs.append((fallback_id, fb_err))
                        if not fb_err.is_not_granted:
                            raise
                summary = "\n".join(f"· {mid}: {err}" for mid, err in errs)
                raise _DoubaoAsrError(
                    "豆包极速版与流式一句识别 (2.0 小时版/并发版) 均返回未授权，请核对火山引擎「豆包语音」控制台已开通的流式识别服务：\n"
                    f"{summary}",
                    is_not_granted=True,
                ) from errs[-1][1]

        try:
            return await self._transcribe_doubao_sauc_nostream(
                wav_bytes,
                req_model,
                language=language,
                base_url=base_url,
                token=token,
            )
        except _DoubaoAsrError as primary_err:
            if not (primary_err.is_not_granted and req_model == _DOUBAO_SAUC_DEFAULT):
                raise
            try:
                return await self._transcribe_doubao_sauc_nostream(
                    wav_bytes,
                    _DOUBAO_SAUC_CONCURRENT,
                    language=language,
                    base_url=base_url,
                    token=token,
                )
            except _DoubaoAsrError as fallback_err:
                # 服务故障保留原错误；只有两个资源均未授权才合并提示。
                if not fallback_err.is_not_granted:
                    raise
                raise _DoubaoAsrError(
                    f"豆包流式识别 2.0 小时版 ({_DOUBAO_SAUC_DEFAULT}) 与并发版 ({_DOUBAO_SAUC_CONCURRENT}) 均未开通或资源 ID 不匹配：\n"
                    f"· {_DOUBAO_SAUC_DEFAULT}: {primary_err}\n· {_DOUBAO_SAUC_CONCURRENT}: {fallback_err}",
                    is_not_granted=True,
                ) from fallback_err

    async def _transcribe_http_asr(
        self,
        wav_bytes: bytes,
        *,
        base_url: str,
        api_key: str,
        model: str,
        stt_mode: str,
        language: str | None = None,
    ) -> tuple[str, int, str]:
        t0 = time.perf_counter()
        api_key = validate_header_secret(api_key)
        if not api_key:
            raise ValueError("尚未配置 API Key，请先在「设置」中填写。")

        headers = {"Authorization": f"Bearer {api_key}"}
        use_deepseek_asr = stt_mode == "deepseek_asr" or is_deepseek_base_url(base_url)
        client = get_http_client()

        url = f"{base_url.rstrip('/')}/tools/asr" if use_deepseek_asr else f"{base_url.rstrip('/')}/audio/transcriptions"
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
                raise RuntimeError(f"语音识别网络请求失败: {redact_secrets(str(exc))}") from exc
        raise RuntimeError(f"语音识别请求失败: {redact_secrets(str(last_err))}")

    async def transcribe_only(
        self,
        wav_bytes: bytes,
        language: str | None = None,
    ) -> tuple[str, int, str]:
        base_url, api_key, model, stt_mode = self.cfg_mgr.resolve_stt()
        if stt_mode == "doubao_asr":
            if self.cfg_mgr.config.api.stt_override.enabled:
                return await self._transcribe_doubao_asr(
                    wav_bytes, model, language=language, cred_override=(base_url, api_key)
                )
            return await self._transcribe_doubao_asr(wav_bytes, model, language=language)
        return await self._transcribe_http_asr(
            wav_bytes,
            base_url=base_url,
            api_key=api_key,
            model=model,
            stt_mode=stt_mode,
            language=language,
        )

    def _current_test_settings(
        self, *, base_url: str | None, model: str | None, stt_mode: str | None,
    ) -> tuple[str, str]:
        def_url, _, def_model, def_mode = self.cfg_mgr.resolve_stt()
        use_model = (model or "").strip() or def_model
        eff_base = validate_api_base_url(base_url).rstrip("/") if base_url and base_url.strip() else def_url.rstrip("/")
        if (stt_mode or "").strip():
            eff_mode = stt_mode.strip()
            if eff_mode == "doubao_asr" and not (model and model.strip()) and not use_model.startswith("volc."):
                use_model = _DOUBAO_SAUC_DEFAULT
            return use_model, eff_mode
        # 仅改密钥等凭证时，完整沿用正式请求解析的协议。
        if eff_base == def_url.rstrip("/") and use_model == def_model:
            return use_model, def_mode
        if eff_base != def_url.rstrip("/"):
            return use_model, infer_override_stt_mode(
                use_model,
                eff_base,
                default_mode=def_mode,
                url_changed=True,
            )
        api = self.cfg_mgr.config.api
        if api.stt_override.enabled:
            return use_model, infer_override_stt_mode(use_model, eff_base, default_mode=def_mode, url_changed=False)
        saved_pid = (api.stt_provider or api.preset or "").strip()
        return use_model, infer_stt_mode(saved_pid, use_model, eff_base, def_mode)

    def _provider_test_settings(
        self, provider: str, *, base_url: str | None, model: str | None, stt_mode: str | None,
    ) -> tuple[str, str]:
        def_url, _, def_model, _ = self.cfg_mgr.resolve_stt()
        preset_meta = PROVIDER_PRESETS.get(provider, {})
        if preset_meta.get("supports_stt") is False and not (model and model.strip()):
            raise ValueError(f"厂商 {preset_meta.get('name') or provider} 不支持语音识别，请切换其他 STT 厂商或显式指定模型")
        prov_cred = self.cfg_mgr.config.api.providers.get(provider)
        use_model = (model or "").strip() or str(preset_meta.get("stt_model") or "") or def_model
        eff_base = (
            validate_api_base_url(base_url) if base_url and base_url.strip() else
            (prov_cred.base_url.strip() if prov_cred and prov_cred.base_url else "")
            or str(preset_meta.get("base_url") or "") or def_url
        ).rstrip("/")
        explicit_mode = (stt_mode or "").strip()
        if explicit_mode:
            # 显式厂商和豆包协议必须双向匹配，不能被自动推断吞掉校验。
            if (explicit_mode == "doubao_asr") != (provider == "doubao_speech"):
                raise ValueError("豆包识别模式与所选厂商不匹配")
            return use_model, explicit_mode
        if provider == "deepseek" and not is_deepseek_base_url(eff_base):
            return use_model, _infer_draft_stt_mode(use_model, base_url=eff_base, fallback_mode="transcriptions")
        return use_model, infer_stt_mode(provider, use_model, eff_base, str(preset_meta.get("stt_mode") or ""))

    async def _test_doubao_connection(
        self, test_wav: bytes, *, model: str, base_url: str | None, api_key: str | None,
        provider: str | None = None,
    ) -> tuple[str, int, str]:
        # 显式厂商测试使用豆包凭证，当前配置测试跟随已启用的 STT 覆盖。
        capability = "stt" if not provider and self.cfg_mgr.config.api.stt_override.enabled else "doubao"
        url, key = self.cfg_mgr.probe_target(capability, base_url=base_url, api_key=api_key)
        return await self._transcribe_doubao_asr(test_wav, model, language="zh", cred_override=(url, key))

    async def test_connection(
        self,
        *,
        provider: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        stt_mode: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """按当前生效配置或显式厂商草稿测试，不修改已保存配置。"""
        if api_key is not None:
            api_key = validate_header_secret(api_key)
        pid = (provider or "").strip()
        settings = {"base_url": base_url, "model": model, "stt_mode": stt_mode}
        use_model, use_mode = (
            self._provider_test_settings(pid, **settings) if pid else self._current_test_settings(**settings)
        )
        test_wav = _make_test_wav_bytes()
        if use_mode == "doubao_asr" or pid == "doubao_speech":
            if pid and pid != "doubao_speech":
                raise ValueError("豆包识别模式与所选厂商不匹配")
            text, ms, used_model = await self._test_doubao_connection(
                test_wav, model=use_model, base_url=base_url, api_key=api_key,
                provider=pid or None,
            )
        else:
            u_url, u_key = self.cfg_mgr.probe_target("stt", pid or None, base_url=base_url, api_key=api_key)
            if use_mode == "chat_audio":
                res = await self.llm.audio_chat_translate(
                    test_wav, direction="zh_to_en", base_url_override=u_url,
                    api_key_override=u_key, model_override=use_model,
                )
                text = str(res.get("translated") or res.get("original") or "")
                ms, used_model = int(res.get("latency_ms", 0)), str(res.get("model") or use_model)
            else:
                text, ms, used_model = await self._transcribe_http_asr(
                    test_wav, base_url=u_url, api_key=u_key, model=use_model, stt_mode=use_mode, language="zh",
                )
        return {"ok": True, "model": used_model, "stt_mode": use_mode, "latency_ms": ms, "transcript": text[:60]}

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
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in cleaned)
        if not cleaned or (len(cleaned) < 2 and not has_cjk):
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
