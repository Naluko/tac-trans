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
    DEEPSEEK_TTS_VOICES,
    GAME_PROFILES,
    GAME_QUICK_PHRASES,
    PROVIDER_PRESETS,
    ROOT_DIR,
    TTS_VOICES,
    TTS_VOICES_RU,
    ConfigManager,
)
from app.logger import AppLogger
from app.providers.http_client import close_http_client
from app.providers.llm import LlmClient
from app.providers.stt import SttClient
from app.providers.tts import TtsClient
from app.security import get_session_token, is_desktop_private_auth, is_masked_secret, is_valid_session_token
from app.services.audio_in import TeammateAudioService
from app.services.audio_probe import probe_audio_endpoints
from app.services.hotkeys import HotkeyService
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
    hotkey_service.stop()
    await asyncio.to_thread(audio_in_service.close)
    await asyncio.to_thread(voice_out_service.stop_recording_sync)
    release_all_held_keys()
    await ocr_service.stop_monitor()
    await close_http_client()
    app_logger.close()


app = FastAPI(title="TacTrans Local Engine", version="0.1.0", lifespan=lifespan)

_LOCAL_ORIGIN_RE = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", re.IGNORECASE)

app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "[::1]"],
)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^http://(127\.0\.0\.1|localhost|\[::1\]):\d+$",
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-TacTrans-Token"],
)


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
    base_url: str | None = None
    api_key: str | None = None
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
        "has_api_key": bool(cfg_mgr.config.api.api_key.strip()),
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
        "game_profiles": GAME_PROFILES,
        "game_quick_phrases": GAME_QUICK_PHRASES,
        "tts_voices": TTS_VOICES,
        "tts_voices_ru": TTS_VOICES_RU,
        "deepseek_tts_voices": DEEPSEEK_TTS_VOICES,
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


@app.put("/api/config")
async def update_config(patch: dict[str, Any]) -> dict[str, Any]:
    try:
        await asyncio.to_thread(cfg_mgr.update, patch)
        if "hotkeys" in patch:
            await asyncio.to_thread(hotkey_service.start)
        data = cfg_mgr.public_dump()
        await hub.broadcast("config_updated", {"config": data, "status": _current_status()})
        return {"config": data, "status": _current_status()}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/test-api")
async def test_api(req: TestApiReq | None = None) -> dict[str, Any]:
    try:
        raw_key = req.api_key if req else None
        if raw_key and is_masked_secret(raw_key):
            raw_key = None
        return await llm_client.test_connection(
            base_url=req.base_url if req else None,
            api_key=raw_key,
            model=req.model if req else None,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------- P1: Screen OCR & Chat Monitor ----------
@app.post("/api/ocr/select-region")
async def ocr_select_region(req: RegionCreateReq) -> dict[str, Any]:
    try:
        return await ocr_service.select_and_save_region(req.name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/ocr/regions/{region_id}")
async def ocr_delete_region(region_id: str) -> dict[str, Any]:
    await asyncio.to_thread(cfg_mgr.delete_ocr_region, region_id)
    data = cfg_mgr.public_dump()
    await hub.broadcast("config_updated", {"config": data, "status": _current_status()})
    return {"config": data}


@app.post("/api/ocr/snip")
async def ocr_snip() -> dict[str, Any]:
    try:
        return await ocr_service.snip_and_translate()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ocr/scan")
async def ocr_scan() -> dict[str, Any]:
    try:
        return await ocr_service.scan_active_region(force=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ocr/monitor/start")
async def ocr_monitor_start() -> dict[str, Any]:
    try:
        return await ocr_service.start_monitor()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
        return await asyncio.to_thread(voice_out_service.start_recording, ch)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/voice-out/stop")
async def voice_out_stop() -> dict[str, Any]:
    try:
        return await voice_out_service.stop_and_broadcast()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/text/clipboard")
async def text_clipboard() -> dict[str, Any]:
    try:
        return await text_service.translate_clipboard(cfg_mgr.config.voice_out.speech_style)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/clipboard/copy")
async def copy_text(req: CopyReq) -> dict[str, bool]:
    try:
        await asyncio.to_thread(pyperclip.copy, req.text)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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

    await hub.connect(ws, subprotocol=selected_proto)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception:
        hub.disconnect(ws)


# Serve built React frontend in single-process production mode
FRONTEND_DIST: Path = ROOT_DIR / "frontend" / "dist"
_FRONTEND_DIST_RESOLVED: Path = FRONTEND_DIST.resolve()
_INDEX_HTML_CACHE: tuple[str, int, str] | None = None

if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")


@app.get("/{full_path:path}")
async def serve_spa(full_path: str) -> Response:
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
    else:
        token_meta = f'<meta name="tactrans-token" content="{get_session_token()}" />'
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
