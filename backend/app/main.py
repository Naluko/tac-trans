from __future__ import annotations

import asyncio
import os
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import pyperclip
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import (
    BUNDLE_DIR,
    COMBO_PRESETS,
    DEEPSEEK_TTS_VOICES,
    DOUBAO_TTS_RESOURCES,
    DOUBAO_TTS_VOICES,
    DOUBAO_TTS_VOICES_V2,
    DOUBAO_TTS_VOICES_V3,
    FISH_TTS_MODELS,
    FISH_TTS_VOICES_EN,
    FISH_TTS_VOICES_RU,
    GAME_PROFILES,
    GAME_QUICK_PHRASES,
    PROVIDER_PRESETS,
    TTS_VOICES,
    TTS_VOICES_RU,
    ConfigManager,
)
from app.logger import AppLogger
from app.providers.http_client import close_http_client
from app.providers.llm import LlmClient
from app.providers.stt import SttClient
from app.providers.tts import TtsClient
from app.security import (
    get_session_token,
    is_desktop_private_auth,
    is_masked_secret,
    is_valid_session_token,
    redact_secrets,
)
from app.services.audio_in import TeammateAudioService
from app.services.audio_probe import probe_audio_endpoints
from app.services.env_check import run_environment_check
from app.services.hotkeys import HotkeyService, validate_hotkey_spec
from app.services.key_sender import release_all_held_keys
from app.services.screen_ocr import ScreenOcrService
from app.services.text_trans import TextTransService
from app.services.voice_out import VoiceOutService
from app.services.window_ctrl import configure_overlay_window, perform_window_action, start_window_resize
from app.ws_hub import WsHub

cfg_mgr = ConfigManager()
hub = WsHub()
app_logger = AppLogger(hub)


def _observe_ws_event(event_type: str, payload: dict[str, Any]) -> None:
    if event_type == "toast":
        lvl = payload.get("level", "info")
        log_lvl = "error" if lvl == "error" else "warn" if lvl == "warn" else "info"
        app_logger.log("提示", str(payload.get("message", "")), level=log_lvl)  # type: ignore[arg-type]
    elif event_type == "ocr_result":
        entries = payload.get("entries") or []
        summary = " | ".join(e.get("zh", "") for e in entries[:2])
        app_logger.info(
            "OCR画面",
            f"[{payload.get('label', '')}] 识别 {len(entries)} 条 ({payload.get('latency_ms', 0)}ms · {payload.get('model', '')})",
            summary,
        )
    elif event_type == "teammate_subtitle":
        app_logger.info(
            "队友字幕",
            f"{payload.get('translated', '')} ({payload.get('latency_ms', 0)}ms)",
            str(payload.get("original", "")),
        )
    elif event_type == "voice_out_result":
        ch = f"[{payload.get('channel')}] " if payload.get("channel") else ""
        app_logger.info(
            "语音报点",
            f"{ch}{payload.get('target_text', '')} ({payload.get('latency_ms', 0)}ms)",
            str(payload.get("zh", "")),
        )
    elif event_type == "quick_text_result":
        app_logger.info(
            "快捷文字",
            f"{payload.get('source', '')} → {payload.get('translated', '')} ({payload.get('latency_ms', 0)}ms)",
        )
    elif event_type == "audio_in_status":
        running = payload.get("running")
        dev = payload.get("device_name", "")
        vad_tag = ""
        if running and payload.get("vad_engine"):
            vad_tag = " [Silero AI防枪声]" if payload["vad_engine"] == "silero" else " [纯音量]"
        if running and payload.get("denoise_active"):
            vad_tag += " [DeepFilterNet3降噪]"
        app_logger.info("队友字幕", f"{'开始监听' if running else '已停止监听'}{vad_tag} {dev}".strip())


hub.set_observer(_observe_ws_event)
llm_client = LlmClient(cfg_mgr)
stt_client = SttClient(cfg_mgr, llm_client)
tts_client = TtsClient(cfg_mgr, app_logger)
ocr_service = ScreenOcrService(cfg_mgr, llm_client, hub, logger=app_logger)
audio_in_service = TeammateAudioService(cfg_mgr, stt_client, hub)
voice_out_service = VoiceOutService(cfg_mgr, stt_client, tts_client, hub)
text_service = TextTransService(llm_client, hub)
hotkey_service = HotkeyService(cfg_mgr, ocr_service, voice_out_service, text_service, hub)


def _prewarm_local_ocr() -> None:
    try:
        ocr_service.local_ocr._ensure_loaded()
        app_logger.info("OCR画面", "本地多语种 OCR 引擎预热完成 (EN + RU)")
    except Exception as exc:
        app_logger.warn("OCR画面", f"本地 OCR 预热跳过: {exc}")


def _prewarm_silero_vad() -> None:
    try:
        ok, err = audio_in_service.prewarm_vad()
        if ok:
            app_logger.info("队友字幕", "Silero AI 人声检测 (VAD) 预热完成")
        else:
            app_logger.warn("队友字幕", f"Silero VAD 加载失败，将使用纯音量门限: {err}")
    except Exception as exc:
        app_logger.warn("队友字幕", f"Silero VAD 预热跳过: {exc}")


def _prewarm_denoiser() -> None:
    try:
        ok, err = audio_in_service.prewarm_denoiser()
        if ok:
            app_logger.info("队友字幕", "DeepFilterNet3 旁路人声降噪预热完成")
        else:
            app_logger.warn("队友字幕", f"DeepFilterNet3 降噪加载失败，将使用直通音频: {err}")
    except Exception as exc:
        app_logger.warn("队友字幕", f"DeepFilterNet3 降噪预热跳过: {exc}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    app_logger.reopen()
    loop = asyncio.get_running_loop()
    hub.bind_loop(loop)
    audio_in_service.bind_loop(loop)
    voice_out_service.bind_loop(loop)
    hotkey_service.bind_loop(loop)
    hotkey_service.start()
    if os.environ.get("TACTRANS_DISABLE_AUTH") == "1":
        app_logger.warn("安全", "当前已开启 TACTRANS_DISABLE_AUTH=1（仅限本地开发调试使用）")
    for warning in cfg_mgr.load_warnings:
        app_logger.warn("系统", warning)
    app_logger.info("系统", f"TacTrans 引擎已启动 (游戏: {cfg_mgr.config.game_profile}, 输出语言: {cfg_mgr.config.target_language.upper()})")
    prewarm_tasks: list[asyncio.Task[None]] = []
    if os.environ.get("TACTRANS_SKIP_PREWARM") != "1":
        if cfg_mgr.config.screen_ocr.ocr_engine == "local_ocr":
            prewarm_tasks.append(asyncio.create_task(asyncio.to_thread(_prewarm_local_ocr)))
        if cfg_mgr.config.audio_in.vad_mode == "silero":
            prewarm_tasks.append(asyncio.create_task(asyncio.to_thread(_prewarm_silero_vad)))
        if cfg_mgr.config.audio_in.denoise_enabled:
            prewarm_tasks.append(asyncio.create_task(asyncio.to_thread(_prewarm_denoiser)))
    yield
    pending_prewarm = [t for t in prewarm_tasks if not t.done()]
    for t in pending_prewarm:
        t.cancel()
    if pending_prewarm:
        await asyncio.gather(*pending_prewarm, return_exceptions=True)
    hub.unbind_loop()
    for step in (
        lambda: hotkey_service.stop(),
        lambda: asyncio.to_thread(audio_in_service.close),
        lambda: voice_out_service.shutdown(),
        lambda: release_all_held_keys(),
        lambda: ocr_service.close(),
        lambda: close_http_client(),
        lambda: app_logger.close(),
    ):
        try:
            res = step()
            if asyncio.iscoroutine(res):
                await res
        except Exception:
            pass


app = FastAPI(title="TacTrans Local Engine", version="0.1.0", lifespan=lifespan)

_LOCAL_ORIGIN_RE = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", re.IGNORECASE)


def _allowed_cors_origins() -> list[str]:
    extra = [item.strip() for item in os.environ.get("TACTRANS_CORS_ORIGINS", "").split(",") if item.strip()]
    if os.environ.get("TACTRANS_DISABLE_AUTH") == "1":
        defaults = ["http://127.0.0.1:5173", "http://localhost:5173"]
        return list(dict.fromkeys(defaults + extra))
    return extra


# 中间件按 LIFO（后注册先执行）包裹：最外层 TrustedHost -> CORSMiddleware -> 最内层 Token 鉴权。
@app.middleware("http")
async def verify_local_session_token(request: Request, call_next: Any) -> Response:
    if (
        request.url.path.startswith("/api/")
        and request.method != "OPTIONS"
        and os.environ.get("TACTRANS_DISABLE_AUTH") != "1"
    ):
        token = request.headers.get("X-TacTrans-Token")
        if not is_valid_session_token(token):
            return JSONResponse(status_code=401, content={"detail": "Unauthorized local session token"})
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_cors_origins(),
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-TacTrans-Token"],
)

app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "[::1]"],
)


class RegionCreateReq(BaseModel):
    name: str = "游戏聊天框"


class AudioStartReq(BaseModel):
    device_index: int | None = None


class SpeakReq(BaseModel):
    text: str
    zh_text: str = ""
    source: str = "quick"
    tts_overrides: dict[str, Any] | None = None


class TextTranslateReq(BaseModel):
    text: str
    style: str = "callout"
    copy_to_clipboard: bool = True


class CopyReq(BaseModel):
    text: str


class ClearHistoryReq(BaseModel):
    bucket: str | None = None


class TestApiReq(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    capability: Literal["llm", "vlm"] = "llm"


class TestSttReq(BaseModel):
    override_draft: dict[str, Any] | None = None
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    stt_mode: Literal["deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"] | None = None
    model: str | None = None


class OverlayReq(BaseModel):
    overlay: bool
    topmost: bool = True
    opacity: float = Field(default=0.92, ge=0.2, le=1.0)
    width: int | None = None
    height: int | None = None
    chrome_top: int | None = None


def _current_status() -> dict[str, Any]:
    return {
        "ocr_monitoring": ocr_service.is_monitoring,
        "audio_in_running": audio_in_service.is_running,
        "voice_out_recording": voice_out_service.is_recording,
        "voice_out": voice_out_service.status(),
        "has_api_key": cfg_mgr.has_any_api_key(),
    }


@app.get("/api/bootstrap")
async def bootstrap() -> dict[str, Any]:
    monitors, loopback_devices, io_devices = await asyncio.gather(
        asyncio.to_thread(ocr_service.list_monitors),
        asyncio.to_thread(audio_in_service.list_loopback_devices),
        asyncio.to_thread(voice_out_service.list_io_devices),
    )
    return {
        "config": cfg_mgr.public_dump(),
        "presets": PROVIDER_PRESETS,
        "combo_presets": COMBO_PRESETS,
        "game_profiles": GAME_PROFILES,
        "game_quick_phrases": GAME_QUICK_PHRASES,
        "tts_voices": TTS_VOICES,
        "tts_voices_ru": TTS_VOICES_RU,
        "deepseek_tts_voices": DEEPSEEK_TTS_VOICES,
        "doubao_tts_voices": DOUBAO_TTS_VOICES,
        "doubao_tts_voices_v3": DOUBAO_TTS_VOICES_V3,
        "doubao_tts_voices_v2": DOUBAO_TTS_VOICES_V2,
        "doubao_tts_resources": DOUBAO_TTS_RESOURCES,
        "fish_tts_models": FISH_TTS_MODELS,
        "fish_tts_voices_en": FISH_TTS_VOICES_EN,
        "fish_tts_voices_ru": FISH_TTS_VOICES_RU,
        "logs": app_logger.list_entries(),
        "status": _current_status(),
        "monitors": monitors,
        "loopback_devices": loopback_devices,
        "io_devices": io_devices,
    }


@app.get("/api/devices")
async def list_devices() -> dict[str, Any]:
    monitors, loopback_devices, io_devices = await asyncio.gather(
        asyncio.to_thread(ocr_service.list_monitors),
        asyncio.to_thread(audio_in_service.list_loopback_devices),
        asyncio.to_thread(voice_out_service.list_io_devices),
    )
    return {
        "monitors": monitors,
        "loopback_devices": loopback_devices,
        "io_devices": io_devices,
    }


@app.get("/api/env-check")
async def env_check(network: bool = True) -> dict[str, Any]:
    return await run_environment_check(
        cfg_mgr,
        ocr_service,
        audio_in_service,
        voice_out_service,
        hotkey_service,
        app_logger,
        check_network=network,
    )


@app.put("/api/config")
async def update_config(patch: dict[str, Any]) -> dict[str, Any]:
    try:
        hotkeys_patch = patch.get("hotkeys")
        if hotkeys_patch is not None:
            if not isinstance(hotkeys_patch, dict):
                raise ValueError("hotkeys 配置必须是对象")
            for name, value in hotkeys_patch.items():
                if name != "enabled":
                    validate_hotkey_spec(value)
        prev_region_id = cfg_mgr.config.screen_ocr.active_region_id
        await asyncio.to_thread(cfg_mgr.update, patch)
        if cfg_mgr.config.screen_ocr.active_region_id != prev_region_id:
            ocr_service.reset_region_state()
        if "hotkeys" in patch:
            await asyncio.to_thread(hotkey_service.reload)
        data = cfg_mgr.public_dump()
        await hub.broadcast("config_updated", {"config": data, "status": _current_status()})
        return {"config": data, "status": _current_status()}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


def _resolve_provider_req_inputs(req: TestApiReq | None) -> tuple[str | None, str | None, str | None]:
    req = req or TestApiReq()
    use_url, raw_key = cfg_mgr.probe_target(req.capability, req.provider, base_url=req.base_url, api_key=req.api_key)
    meta = PROVIDER_PRESETS.get((req.provider or '').strip(), {})
    use_model = req.model or meta.get(f'{req.capability}_model')
    return use_url, raw_key, use_model


@app.post("/api/test-api")
async def test_api(req: TestApiReq | None = None) -> dict[str, Any]:
    try:
        use_url, raw_key, use_model = _resolve_provider_req_inputs(req)
        cap = req.capability if req else "llm"
        if cap == "llm":
            return await llm_client.test_connection(
                base_url=use_url,
                api_key=raw_key,
                model=use_model,
            )
        return await llm_client.test_connection(
            base_url=use_url,
            api_key=raw_key,
            model=use_model,
            capability=cap,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/test-stt")
async def test_stt(req: TestSttReq | None = None) -> dict[str, Any]:
    try:
        if req and req.override_draft is not None:
            # 不改全局配置或客户端。让实际识别和测试从同一份已解析的配置取得凭证。
            view = cfg_mgr.preview(req.override_draft)
            return await SttClient(view, LlmClient(view)).test_connection()
        raw_key = req.api_key if req else None
        if raw_key and is_masked_secret(raw_key):
            raw_key = None
        return await stt_client.test_connection(
            provider=req.provider if req else None,
            base_url=req.base_url if req else None,
            api_key=raw_key,
            stt_mode=req.stt_mode if req else None,
            model=req.model if req else None,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/provider-models")
async def list_provider_models(req: TestApiReq | None = None) -> dict[str, Any]:
    try:
        # 豆包模型来自内置列表，不需要访问网络或读取密钥。
        if req and req.provider == 'doubao_speech':
            return await llm_client.list_models(provider=req.provider)
        use_url, raw_key, _ = _resolve_provider_req_inputs(req)
        return await llm_client.list_models(
            provider=req.provider if req else None,
            base_url=use_url,
            api_key=raw_key,
            capability=req.capability if req else "llm",
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


# ---------- P1: Screen OCR & Chat Monitor ----------
@app.post("/api/ocr/select-region")
async def ocr_select_region(req: RegionCreateReq) -> dict[str, Any]:
    try:
        return await ocr_service.select_and_save_region(req.name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.delete("/api/ocr/regions/{region_id}")
async def ocr_delete_region(region_id: str) -> dict[str, Any]:
    prev_region_id = cfg_mgr.config.screen_ocr.active_region_id
    await asyncio.to_thread(cfg_mgr.delete_ocr_region, region_id)
    if cfg_mgr.config.screen_ocr.active_region_id != prev_region_id or region_id == prev_region_id:
        ocr_service.reset_region_state()
    data = cfg_mgr.public_dump()
    await hub.broadcast("config_updated", {"config": data, "status": _current_status()})
    return {"config": data}


@app.post("/api/ocr/snip")
async def ocr_snip() -> dict[str, Any]:
    try:
        return await ocr_service.snip_and_translate()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/ocr/scan")
async def ocr_scan() -> dict[str, Any]:
    try:
        return await ocr_service.scan_active_region(force=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/ocr/monitor/start")
async def ocr_monitor_start() -> dict[str, Any]:
    try:
        return await ocr_service.start_monitor()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/ocr/monitor/stop")
async def ocr_monitor_stop() -> dict[str, Any]:
    return await ocr_service.stop_monitor()


# ---------- P2: Teammate Voice Subtitles ----------
@app.get("/api/audio-in/probe")
async def audio_in_probe() -> dict[str, Any]:
    loopback_devices = await asyncio.to_thread(audio_in_service.list_loopback_devices)
    return await asyncio.to_thread(probe_audio_endpoints, loopback_devices)


@app.post("/api/audio-in/start")
async def audio_in_start(req: AudioStartReq | None = None) -> dict[str, Any]:
    try:
        dev_idx = req.device_index if req else None
        return await asyncio.to_thread(audio_in_service.start, dev_idx)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/audio-in/stop")
async def audio_in_stop() -> dict[str, Any]:
    return await asyncio.to_thread(audio_in_service.stop)


class VoiceStartReq(BaseModel):
    channel_override: str | None = None


# ---------- P3: Speak Chinese -> Target Voice Out ----------
@app.post("/api/voice-out/start")
async def voice_out_start(req: VoiceStartReq | None = None) -> dict[str, Any]:
    try:
        ch = req.channel_override if req else None
        return await voice_out_service.start_recording_ptt(ch)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/voice-out/stop")
async def voice_out_stop() -> dict[str, Any]:
    try:
        return await voice_out_service.stop_recording_ptt()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/voice-out/speak")
async def voice_out_speak(req: SpeakReq) -> dict[str, Any]:
    try:
        return await voice_out_service.speak_target_direct(
            target_text=req.text,
            zh_text=req.zh_text,
            source=req.source,
            tts_overrides=req.tts_overrides,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


# ---------- P4: Quick Text Translation ----------
@app.post("/api/text/translate")
async def text_translate(req: TextTranslateReq) -> dict[str, Any]:
    try:
        return await text_service.translate_zh_to_target(
            text=req.text,
            style=req.style,
            copy_to_clipboard=req.copy_to_clipboard,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/text/clipboard")
async def text_clipboard() -> dict[str, Any]:
    try:
        return await text_service.translate_clipboard(cfg_mgr.config.voice_out.speech_style)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/clipboard/copy")
async def copy_text(req: CopyReq) -> dict[str, bool]:
    try:
        await asyncio.to_thread(pyperclip.copy, req.text)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=redact_secrets(str(exc))) from exc


@app.post("/api/hotkeys/pause")
async def pause_hotkeys() -> dict[str, bool]:
    await asyncio.to_thread(hotkey_service.pause)
    return {"paused": True}


@app.post("/api/hotkeys/resume")
async def resume_hotkeys() -> dict[str, bool]:
    await asyncio.to_thread(hotkey_service.resume)
    return {"resumed": True}


@app.get("/api/logs")
async def get_logs() -> dict[str, Any]:
    return {"logs": app_logger.list_entries()}


@app.post("/api/logs/clear")
async def clear_logs() -> dict[str, bool]:
    app_logger.clear()
    return {"ok": True}


@app.post("/api/logs/open-folder")
async def open_logs_folder() -> dict[str, Any]:
    log_dir = app_logger.log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(log_dir))  # type: ignore[attr-defined]
    return {"ok": True, "path": str(log_dir)}


@app.post("/api/window/overlay")
async def set_overlay(req: OverlayReq) -> dict[str, Any]:
    res = await asyncio.to_thread(
        configure_overlay_window,
        req.overlay,
        req.topmost,
        req.opacity,
        req.width,
        req.height,
        req.chrome_top,
    )
    app_logger.info(
        "悬浮窗",
        f"{'进入' if req.overlay else '退出'}悬浮窗模式 (置顶={req.topmost}, 透明度={int(req.opacity * 100)}%)",
    )
    return res


class WindowActionReq(BaseModel):
    action: str


class WindowResizeReq(BaseModel):
    edge: Literal["n", "s", "e", "w", "ne", "nw", "se", "sw"]


@app.post("/api/window/action")
async def window_action(req: WindowActionReq) -> dict[str, Any]:
    return await asyncio.to_thread(perform_window_action, req.action)


@app.post("/api/window/resize-start")
async def window_resize_start(req: WindowResizeReq) -> dict[str, Any]:
    return await asyncio.to_thread(start_window_resize, req.edge)


@app.post("/api/history/clear")
async def clear_history(req: ClearHistoryReq) -> dict[str, bool]:
    hub.clear_history(req.bucket)
    if req.bucket in (None, "ocr"):
        ocr_service.clear_dedup_cache()
    await hub.broadcast("history_cleared", {"bucket": req.bucket})
    return {"ok": True}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    origin = ws.headers.get("origin")
    if origin and not _LOCAL_ORIGIN_RE.match(origin.strip()):
        await ws.close(code=4403)
        return

    raw_protos = ws.headers.get("sec-websocket-protocol", "")
    protos = [p.strip() for p in raw_protos.split(",") if p.strip()]
    proto_token: str | None = None
    selected_proto: str | None = None
    for p in protos:
        if p.startswith("tactrans.") and len(p) > len("tactrans."):
            proto_token = p[len("tactrans.") :]
            selected_proto = p
            break

    if os.environ.get("TACTRANS_DISABLE_AUTH") != "1":
        token = proto_token or ws.query_params.get("token")
        if not is_valid_session_token(token):
            await ws.close(code=4401)
            return

    try:
        await hub.connect(ws, subprotocol=selected_proto)
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hub.disconnect(ws)


# Serve built React frontend in single-process production mode
FRONTEND_DIST: Path = BUNDLE_DIR / "frontend" / "dist"
_FRONTEND_DIST_RESOLVED: Path = FRONTEND_DIST.resolve()
_INDEX_HTML_CACHE: tuple[str, int, str] | None = None

if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")


def _should_inject_spa_token(request: Request) -> bool:
    """非桌面模式仅向同源页面导航响应注入令牌，防止同机跨端口脚本拉取。"""
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        from urllib.parse import urlparse

        parsed = urlparse(origin)
        req_scheme = request.url.scheme.lower()
        req_netloc = (request.headers.get("host") or request.url.netloc).lower()
        if (parsed.scheme or "").lower() != req_scheme or (parsed.netloc or "").lower() != req_netloc:
            return False
    fetch_mode = (request.headers.get("sec-fetch-mode") or "").strip().lower()
    if fetch_mode and fetch_mode != "navigate":
        return False
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site == "cross-site":
        return False
    return True


@app.get("/{full_path:path}")
async def serve_spa(full_path: str, request: Request) -> Response:
    global _INDEX_HTML_CACHE
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not Found")

    dist_root = _FRONTEND_DIST_RESOLVED
    if (
        dist_root.is_dir()
        and full_path
        and "\\" not in full_path
        and ":" not in full_path
        and not full_path.startswith("/")
    ):
        try:
            candidate = (dist_root / full_path).resolve()
            if (
                candidate.is_relative_to(dist_root)
                and candidate.is_file()
                and candidate.name != "index.html"
            ):
                return FileResponse(candidate)
        except OSError:
            pass

    index_path = dist_root / "index.html"
    if not index_path.is_file():
        raise HTTPException(status_code=404, detail="Frontend not built")
    mtime_ns = index_path.stat().st_mtime_ns
    index_key = str(index_path)
    if _INDEX_HTML_CACHE is None or _INDEX_HTML_CACHE[0] != index_key or _INDEX_HTML_CACHE[1] != mtime_ns:
        _INDEX_HTML_CACHE = (index_key, mtime_ns, index_path.read_text(encoding="utf-8"))
    html = _INDEX_HTML_CACHE[2]
    if is_desktop_private_auth():
        token_meta = '<meta name="tactrans-auth-mode" content="desktop-bridge" />'
    elif _should_inject_spa_token(request):
        token_meta = f'<meta name="tactrans-token" content="{get_session_token()}" />'
    else:
        token_meta = '<meta name="tactrans-auth-mode" content="origin-blocked" />'
    if "</head>" in html:
        html = html.replace("</head>", f"  {token_meta}\n  </head>", 1)
    else:
        html = token_meta + html
    return HTMLResponse(
        content=html,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )
