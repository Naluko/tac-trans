from __future__ import annotations

import asyncio
import importlib.util
import ipaddress
import os
import platform
import socket
import ssl
import sys
import time
import urllib.request
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from app.config import DATA_DIR, PROVIDER_PRESETS, ConfigManager
from app.logger import AppLogger
from app.security import redact_secrets
from app.services.audio_in import TeammateAudioService
from app.services.hotkeys import HotkeyService
from app.services.screen_ocr import ScreenOcrService
from app.services.voice_out import VoiceOutService

# 国内常用语音与模型域名后缀：命中 TUN Fake-IP 或异常高延迟时提示设为直连。
_DOMESTIC_HOST_SUFFIXES = (
    "deepseek.com",
    "volces.com",
    "bytedance.com",
    "siliconflow.cn",
    "aliyuncs.com",
    "bigmodel.cn",
    "minimaxi.com",
)
_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
_DOMESTIC_HIGH_LATENCY_MS = 450


def _is_domestic_host(host: str) -> bool:
    low = (host or "").strip().lower()
    return any(low == suffix or low.endswith(f".{suffix}") for suffix in _DOMESTIC_HOST_SUFFIXES)


def _is_fake_ip(ip_text: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text)
        return isinstance(addr, ipaddress.IPv4Address) and addr in _FAKE_IP_NET
    except ValueError:
        return False


def _detect_proxy_summary() -> tuple[str, bool]:
    """检测当前进程环境变量与 Windows 系统代理设置。"""
    env_proxies = {
        k: v.strip()
        for k, v in os.environ.items()
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy") and v.strip()
    }
    sys_proxies: dict[str, str] = {}
    try:
        sys_proxies = {k: v for k, v in urllib.request.getproxies().items() if v}
    except Exception:
        sys_proxies = {}

    parts: list[str] = []
    if env_proxies:
        parts.append("环境变量代理: " + ", ".join(f"{k}={redact_secrets(v)}" for k, v in env_proxies.items()))
    if sys_proxies:
        parts.append("系统代理: " + ", ".join(f"{k}={redact_secrets(v)}" for k, v in sys_proxies.items()))
    if not parts:
        return "未检测到 HTTP/系统代理（若开启 TUN/虚拟网卡代理将在下方端点检测中体现）", False
    return "；".join(parts), True


def _probe_tcp_tls_endpoint(host: str, port: int, *, use_tls: bool, timeout: float = 3.5) -> dict[str, Any]:
    """执行纯 DNS + TCP (+ TLS) 握手探测，不发送业务数据或 API Key。"""
    t0 = time.perf_counter()
    resolved_ips: list[str] = []
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        for info in infos:
            ip = str(info[4][0])
            if ip not in resolved_ips:
                resolved_ips.append(ip)
    except OSError as exc:
        return {
            "ok": False,
            "error": f"DNS 解析失败: {exc}",
            "ips": [],
            "fake_ip": False,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }

    fake_ip = any(_is_fake_ip(ip) for ip in resolved_ips)
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            if use_tls:
                ctx = ssl.create_default_context()
                with ctx.wrap_socket(sock, server_hostname=host):
                    pass
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": True,
            "error": "",
            "ips": resolved_ips[:3],
            "fake_ip": fake_ip,
            "latency_ms": latency_ms,
        }
    except Exception as exc:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        detail = redact_secrets(str(exc)).strip() or type(exc).__name__
        return {
            "ok": False,
            "error": detail,
            "ips": resolved_ips[:3],
            "fake_ip": fake_ip,
            "latency_ms": latency_ms,
        }


def _collect_network_targets(cfg_mgr: ConfigManager) -> list[dict[str, Any]]:
    """收集当前配置涉及的云端端点与常用核心语音端点（去重）。"""
    cfg = cfg_mgr.config
    candidates: list[tuple[str, str, bool]] = []

    def _add_url(label: str, raw_url: str, active: bool) -> None:
        cleaned = (raw_url or "").strip()
        if not cleaned:
            return
        parsed = urlparse(cleaned)
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return
        scheme = (parsed.scheme or "https").lower()
        port = parsed.port or (443 if scheme == "https" else 80)
        key = f"{scheme}://{host}:{port}"
        for idx, (existing_label, existing_key, existing_active) in enumerate(candidates):
            if existing_key == key:
                if active and not existing_active:
                    candidates[idx] = (f"{existing_label} / {label}" if label not in existing_label else existing_label, key, True)
                elif label not in existing_label:
                    candidates[idx] = (f"{existing_label} / {label}", key, existing_active)
                return
        candidates.append((label, key, active))

    llm_url, _, _ = cfg_mgr.resolve_llm()
    _add_url("文本模型 (LLM)", llm_url, True)

    if cfg.screen_ocr.ocr_engine == "vlm":
        vlm_url, _, _ = cfg_mgr.resolve_vlm()
        _add_url("视觉模型 (VLM)", vlm_url, True)

    stt_url, _, _, _ = cfg_mgr.resolve_stt()
    _add_url("语音识别 (STT)", stt_url, True)

    tts_engine = cfg.voice_out.tts_engine
    if tts_engine == "deepseek_tts":
        ds_url, _ = cfg_mgr.resolve_deepseek_tts()
        _add_url("DeepSeek TTS", ds_url, True)
    elif tts_engine == "doubao_tts":
        if cfg.voice_out.doubao_tts_resource_id == "seed-tts-3.0":
            _add_url("豆包 TTS 3.0", "https://voice.cn-beijing.volces.com", True)
        else:
            db_url, _ = cfg_mgr.resolve_doubao_speech()
            _add_url("豆包 TTS 2.0", db_url, True)
    elif tts_engine == "fish_tts":
        fish_url, _ = cfg_mgr.resolve_fish_tts()
        _add_url("Fish Audio TTS", fish_url, True)
    else:
        _add_url("Edge-TTS", "https://speech.platform.bing.com", True)

    # 补充常用官方语音/模型端点，便于排查切换引擎时的网络问题。
    _add_url("DeepSeek 官方", str(PROVIDER_PRESETS["deepseek"]["base_url"]), False)
    _add_url("豆包语音 OpenSpeech", str(PROVIDER_PRESETS["doubao_speech"]["base_url"]), False)
    _add_url("豆包 TTS 3.0", "https://voice.cn-beijing.volces.com", False)
    _add_url("Fish Audio", "https://api.fish.audio", False)
    _add_url("微软 Edge-TTS", "https://speech.platform.bing.com", False)

    out: list[dict[str, Any]] = []
    for label, key, active in candidates:
        parsed = urlparse(key)
        out.append(
            {
                "label": label,
                "host": parsed.hostname or "",
                "port": parsed.port or (443 if parsed.scheme == "https" else 80),
                "use_tls": parsed.scheme == "https",
                "active": active,
            }
        )
    return out


def _check_ai_vision(cfg_mgr: ConfigManager, ocr_service: ScreenOcrService, audio_in_service: TeammateAudioService) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    # 1. 本地 OCR（RapidOCR ESLAV）
    local_ocr = ocr_service.local_ocr
    if getattr(local_ocr, "_engine", None) is not None:
        if getattr(local_ocr, "using_eslav", False):
            items.append(
                {
                    "id": "local_ocr",
                    "name": "本地 OCR（RapidOCR 英俄双语）",
                    "status": "ok",
                    "summary": "ESLAV 英俄双语模型已就绪",
                    "detail": "PP-OCRv5 ESLAV 识别模型已加载，本地去重支持英文与俄文西里尔字母。",
                }
            )
        else:
            items.append(
                {
                    "id": "local_ocr",
                    "name": "本地 OCR（RapidOCR 英俄双语）",
                    "status": "warn",
                    "summary": "已降级为默认 OCR 模型",
                    "detail": "ESLAV 英俄双语模型未能加载，当前使用默认 RapidOCR，俄语识别准确率可能下降。",
                    "action_hint": "请检查网络能否下载 RapidOCR 模型或重新运行依赖同步，也可切换为云端 VLM 识图。",
                }
            )
    elif importlib.util.find_spec("rapidocr") is not None:
        items.append(
            {
                "id": "local_ocr",
                "name": "本地 OCR（RapidOCR 英俄双语）",
                "status": "ok",
                "summary": "依赖已安装（尚未预热加载）",
                "detail": "rapidocr 已安装，首次截屏或开启本地 OCR 时会自动加载 ESLAV 模型。",
            }
        )
    else:
        items.append(
            {
                "id": "local_ocr",
                "name": "本地 OCR（RapidOCR 英俄双语）",
                "status": "error",
                "summary": "未安装 rapidocr",
                "detail": "缺少本地 OCR 依赖包，P1 本地去重模式将无法使用。",
                "action_hint": "请在 backend 目录执行 uv sync 安装依赖，或切至「云端视觉识图」模式。",
                "action_tab": "api",
                "action_subtab": "vlm",
            }
        )

    # 2. Silero VAD
    vad = getattr(audio_in_service, "_vad", None)
    if vad is not None:
        if vad.available:
            items.append(
                {
                    "id": "silero_vad",
                    "name": "Silero AI 人声检测 (VAD)",
                    "status": "ok",
                    "summary": "已加载并可用",
                    "detail": "可在队友语音监听中过滤枪声与爆炸噪声。",
                }
            )
        else:
            items.append(
                {
                    "id": "silero_vad",
                    "name": "Silero AI 人声检测 (VAD)",
                    "status": "warn",
                    "summary": "加载失败，已降级为纯音量门限",
                    "detail": redact_secrets(vad.error or "Silero VAD 初始化失败"),
                    "action_hint": "检查 onnxruntime / pysilero_vad 安装状态，或在音频设置中改用纯音量门限。",
                    "action_tab": "audio",
                }
            )
    elif importlib.util.find_spec("pysilero_vad") is not None:
        items.append(
            {
                "id": "silero_vad",
                "name": "Silero AI 人声检测 (VAD)",
                "status": "ok",
                "summary": "依赖已安装（尚未预热加载）",
                "detail": "pysilero_vad 已就绪，开启 P2 字幕时会自动加载。",
            }
        )
    else:
        items.append(
            {
                "id": "silero_vad",
                "name": "Silero AI 人声检测 (VAD)",
                "status": "warn",
                "summary": "未安装 pysilero_vad",
                "detail": "缺失 AI 人声检测组件，将只能使用纯音量门限模式。",
                "action_hint": "请在 backend 目录执行 uv sync 补齐依赖。",
            }
        )

    # 3. DeepFilterNet3 旁路降噪
    denoiser = getattr(audio_in_service, "_denoiser", None)
    if denoiser is not None:
        if denoiser.available:
            items.append(
                {
                    "id": "deepfilternet",
                    "name": "DeepFilterNet3 旁路人声降噪",
                    "status": "ok",
                    "summary": "已加载并可用",
                    "detail": "48kHz 旁路降噪引擎就绪，仅作用于识别流不影响耳机原声。",
                }
            )
        else:
            items.append(
                {
                    "id": "deepfilternet",
                    "name": "DeepFilterNet3 旁路人声降噪",
                    "status": "warn",
                    "summary": "不可用（将使用直通音频）",
                    "detail": redact_secrets(denoiser.error or "DeepFilterNet3 初始化失败"),
                    "action_hint": "检查 deepfilternet-slim 及其模型资源是否完整。",
                    "action_tab": "audio",
                }
            )
    elif importlib.util.find_spec("deepfilternet_slim") is not None:
        items.append(
            {
                "id": "deepfilternet",
                "name": "DeepFilterNet3 旁路人声降噪",
                "status": "ok",
                "summary": "依赖已安装（尚未预热加载）",
                "detail": "deepfilternet_slim 已安装，开启降噪时会自动加载。",
            }
        )
    else:
        items.append(
            {
                "id": "deepfilternet",
                "name": "DeepFilterNet3 旁路人声降噪",
                "status": "warn",
                "summary": "未安装 deepfilternet-slim",
                "detail": "缺失旁路降噪组件，队友语音将直通识别。",
                "action_hint": "请在 backend 目录执行 uv sync 补齐依赖。",
            }
        )

    # 4. 显示器与屏幕捕获
    try:
        monitors = ocr_service.list_monitors()
        phys_count = max(0, len(monitors) - 1) if monitors else 0
        virt = monitors[0] if monitors else None
        virt_desc = f"{virt['width']}×{virt['height']}" if virt else "未知"
        regions = cfg_mgr.config.screen_ocr.regions
        items.append(
            {
                "id": "screen_capture",
                "name": "屏幕捕获 (mss) 与聊天框选区",
                "status": "ok" if phys_count > 0 else "error",
                "summary": (
                    f"检测到 {phys_count} 台显示器（虚拟桌面 {virt_desc}），已保存 {len(regions)} 个选区"
                    if phys_count > 0
                    else "未检测到可用显示器"
                ),
                "detail": (
                    "屏幕捕获正常，可直接进行聊天框自动监控或即时框选。"
                    if regions
                    else "屏幕捕获可用，但尚未在 P1 面板保存游戏聊天框坐标。"
                ),
                "action_hint": None if regions else "回到主界面 P1 面板点击「框选聊天框」锁定游戏聊天区域。",
            }
        )
    except Exception as exc:
        items.append(
            {
                "id": "screen_capture",
                "name": "屏幕捕获 (mss) 与聊天框选区",
                "status": "error",
                "summary": "屏幕捕获初始化失败",
                "detail": redact_secrets(str(exc)),
            }
        )

    return items


def _check_audio(
    cfg_mgr: ConfigManager,
    audio_in_service: TeammateAudioService,
    voice_out_service: VoiceOutService,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cfg = cfg_mgr.config

    # 1. P2 WASAPI Loopback
    try:
        loopbacks = audio_in_service.list_loopback_devices()
        if not loopbacks:
            items.append(
                {
                    "id": "loopback",
                    "name": "P2 队友语音环回 (WASAPI Loopback)",
                    "status": "error",
                    "summary": "未检测到可用扬声器环回设备",
                    "detail": "请确认已安装 pyaudiowpatch 且系统存在已启用的播放设备。",
                    "action_tab": "audio",
                }
            )
        else:
            saved_idx = cfg.audio_in.loopback_device_index
            saved_name = cfg.audio_in.loopback_device_name.strip()
            matched = None
            if saved_idx is not None:
                matched = next((d for d in loopbacks if d["index"] == saved_idx), None)
            if matched is None and saved_name:
                matched = next((d for d in loopbacks if saved_name.lower() in d["name"].lower()), None)

            if saved_idx is None and not saved_name:
                items.append(
                    {
                        "id": "loopback",
                        "name": "P2 队友语音环回 (WASAPI Loopback)",
                        "status": "ok",
                        "summary": f"检测到 {len(loopbacks)} 路环回设备（自动跟随默认播放设备）",
                        "detail": "WASAPI 环回捕获就绪。",
                    }
                )
            elif matched is not None:
                items.append(
                    {
                        "id": "loopback",
                        "name": "P2 队友语音环回 (WASAPI Loopback)",
                        "status": "ok",
                        "summary": f"已绑定：{matched['name']}",
                        "detail": f"共检测到 {len(loopbacks)} 路环回设备，当前绑定设备在线（{matched['channels']}ch · {matched['sample_rate']}Hz）。",
                    }
                )
            else:
                items.append(
                    {
                        "id": "loopback",
                        "name": "P2 队友语音环回 (WASAPI Loopback)",
                        "status": "warn",
                        "summary": f"原绑定设备未在线（{saved_name or f'#{saved_idx}'}）",
                        "detail": f"当前系统有 {len(loopbacks)} 路其他环回设备，开启字幕时会回退默认播放设备。",
                        "action_hint": "建议在「音频与虚拟麦克风」或 P2 面板重新选择监听设备。",
                        "action_tab": "audio",
                    }
                )
    except Exception as exc:
        items.append(
            {
                "id": "loopback",
                "name": "P2 队友语音环回 (WASAPI Loopback)",
                "status": "error",
                "summary": "枚举环回设备失败",
                "detail": redact_secrets(str(exc)),
                "action_tab": "audio",
            }
        )

    # 2. P2 pycaw 通道探测
    has_pycaw = importlib.util.find_spec("pycaw") is not None and importlib.util.find_spec("comtypes") is not None
    items.append(
        {
            "id": "audio_probe",
            "name": "P2 进程音频通道探测 (pycaw)",
            "status": "ok" if has_pycaw else "warn",
            "summary": "可用（可识别游戏与语音软件所在通道）" if has_pycaw else "缺少 pycaw / comtypes",
            "detail": (
                "支持在 P2 面板点击「探测」实时查看各进程发声路由。"
                if has_pycaw
                else "缺失该依赖不影响基础字幕，但无法自动探测游戏进程所在音频通道。"
            ),
        }
    )

    # 3. P3 真实麦克风 & 虚拟麦克风
    try:
        io_devs = voice_out_service.list_io_devices()
        inputs = io_devs.get("inputs") or []
        outputs = io_devs.get("outputs") or []
        virtual_outs = [d for d in outputs if d.get("is_virtual_mic")]

        mic_idx = cfg.voice_out.mic_device_index
        mic_name = cfg.voice_out.mic_device_name.strip()
        if not inputs:
            items.append(
                {
                    "id": "mic_in",
                    "name": "P3 我的真实麦克风",
                    "status": "error",
                    "summary": "未检测到可用麦克风输入设备",
                    "detail": "请检查麦克风连接及 Windows 隐私权限（允许桌面应用访问麦克风）。",
                    "action_tab": "audio",
                }
            )
        else:
            resolved_mic = voice_out_service._resolve_device(
                mic_idx, mic_name, kind="input", allow_default_fallback=(mic_idx is None and not mic_name)
            )
            if resolved_mic is not None:
                items.append(
                    {
                        "id": "mic_in",
                        "name": "P3 我的真实麦克风",
                        "status": "ok",
                        "summary": f"已就绪（{mic_name or '系统默认麦克风'}）",
                        "detail": f"共检测到 {len(inputs)} 个可用麦克风输入设备。",
                    }
                )
            else:
                items.append(
                    {
                        "id": "mic_in",
                        "name": "P3 我的真实麦克风",
                        "status": "warn",
                        "summary": f"已选麦克风未在线（{mic_name or f'#{mic_idx}'}）",
                        "detail": f"当前系统有 {len(inputs)} 个其他麦克风设备。",
                        "action_hint": "请前往「音频与虚拟麦克风」重新选择你的麦克风。",
                        "action_tab": "audio",
                    }
                )

        # 虚拟麦克风
        vmic_idx_cfg = cfg.voice_out.virtual_mic_device_index
        vmic_name_cfg = cfg.voice_out.virtual_mic_device_name.strip()
        if vmic_idx_cfg is not None or vmic_name_cfg:
            resolved_vmic = voice_out_service._resolve_device(
                vmic_idx_cfg, vmic_name_cfg, kind="output", allow_default_fallback=False
            )
            if resolved_vmic is None:
                items.append(
                    {
                        "id": "virtual_mic",
                        "name": "P3 虚拟麦克风输出 (VB-Cable)",
                        "status": "error",
                        "summary": f"已绑定虚拟麦已断开（{vmic_name_cfg or f'#{vmic_idx_cfg}'}）",
                        "detail": "播放时会拒绝回退扬声器并拦截游戏 PTT，防止外放。",
                        "action_hint": "请检查 Windows 声音设置中 VB-Cable 是否启用，或前往「音频与虚拟麦克风」重新绑定。",
                        "action_tab": "audio",
                    }
                )
            else:
                try:
                    voice_out_service._preflight_virtual_mic(resolved_vmic)
                    items.append(
                        {
                            "id": "virtual_mic",
                            "name": "P3 虚拟麦克风输出 (VB-Cable)",
                            "status": "ok",
                            "summary": f"已绑定且可用：{vmic_name_cfg or f'设备 #{resolved_vmic}'}",
                            "detail": f"虚拟声卡流设置校验通过（共检测到 {len(virtual_outs)} 个虚拟输出设备）。",
                        }
                    )
                except Exception as preflight_exc:
                    items.append(
                        {
                            "id": "virtual_mic",
                            "name": "P3 虚拟麦克风输出 (VB-Cable)",
                            "status": "error",
                            "summary": f"已绑定虚拟麦打开校验失败（{vmic_name_cfg or f'#{resolved_vmic}'}）",
                            "detail": redact_secrets(str(preflight_exc)),
                            "action_hint": "请检查 Windows 声音设置中该设备是否被禁用或独占占用。",
                            "action_tab": "audio",
                        }
                    )
        elif virtual_outs:
            names = "、".join(d["raw_name"] for d in virtual_outs[:2])
            items.append(
                {
                    "id": "virtual_mic",
                    "name": "P3 虚拟麦克风输出 (VB-Cable)",
                    "status": "warn",
                    "summary": f"已检测到虚拟声卡但尚未绑定（{names}）",
                    "detail": "未绑定虚拟麦时，P3/P4 语音只会在本地耳机播放，队友听不到。",
                    "action_hint": "请前往「音频与虚拟麦克风」将虚拟麦克风输出设为 CABLE Input。",
                    "action_tab": "audio",
                }
            )
        else:
            items.append(
                {
                    "id": "virtual_mic",
                    "name": "P3 虚拟麦克风输出 (VB-Cable)",
                    "status": "warn",
                    "summary": "未检测到 VB-Cable 等虚拟声卡",
                    "detail": "仅使用 P1 画面翻译与 P2 队友字幕无需虚拟声卡；如需 P3/P4 向游戏内发语音需安装 VB-Cable。",
                    "action_hint": "下载并管理员安装 VB-Cable 后刷新设备列表并绑定 CABLE Input。",
                    "action_url": "https://vb-audio.com/Cable/",
                    "action_tab": "audio",
                }
            )
    except Exception as exc:
        items.append(
            {
                "id": "audio_io",
                "name": "P3 麦克风与虚拟声卡",
                "status": "error",
                "summary": "音频设备枚举失败",
                "detail": redact_secrets(str(exc)),
                "action_tab": "audio",
            }
        )

    return items


def _check_api_and_keys(cfg_mgr: ConfigManager) -> list[dict[str, Any]]:
    cfg = cfg_mgr.config
    items: list[dict[str, Any]] = []
    missing: list[str] = []

    _, llm_key, llm_model = cfg_mgr.resolve_llm()
    if not llm_key.strip():
        missing.append(f"文本模型 LLM ({cfg.api.llm_provider or cfg.api.preset})")

    if cfg.screen_ocr.ocr_engine == "vlm":
        _, vlm_key, _ = cfg_mgr.resolve_vlm()
        if not vlm_key.strip():
            missing.append(f"视觉模型 VLM ({cfg.api.vlm_provider or cfg.api.preset})")

    _, stt_key, _, _ = cfg_mgr.resolve_stt()
    if not stt_key.strip():
        missing.append(f"语音识别 STT ({cfg.api.stt_provider or cfg.api.preset})")

    tts_engine = cfg.voice_out.tts_engine
    if tts_engine == "deepseek_tts":
        _, ds_key = cfg_mgr.resolve_deepseek_tts()
        if not ds_key.strip():
            missing.append("DeepSeek TTS")
    elif tts_engine == "doubao_tts":
        _, db_key = cfg_mgr.resolve_doubao_speech()
        if not db_key.strip():
            missing.append("火山豆包语音 TTS")
    elif tts_engine == "fish_tts":
        _, fish_key = cfg_mgr.resolve_fish_tts()
        if not fish_key.strip():
            missing.append("Fish Audio TTS")

    preserved = list(getattr(cfg_mgr, "_preserved_ciphertexts", {}).keys())
    load_warnings = list(getattr(cfg_mgr, "load_warnings", []) or [])

    if preserved:
        items.append(
            {
                "id": "dpapi_vault",
                "name": "DPAPI 加密密钥库",
                "status": "error",
                "summary": f"{len(preserved)} 个槽位密文解密失败（已受保护未覆盖）",
                "detail": f"受影响槽位：{', '.join(preserved)}。常见于更换 Windows 用户或迁移配置文件到其他电脑。",
                "action_hint": "请前往「模型设置 → API Key 管理」重新填入对应厂商密钥并保存。",
                "action_tab": "api",
                "action_subtab": "keys",
            }
        )
    elif load_warnings:
        items.append(
            {
                "id": "dpapi_vault",
                "name": "配置加载与迁移告警",
                "status": "warn",
                "summary": f"检测到 {len(load_warnings)} 条配置告警",
                "detail": "；".join(load_warnings[:3]),
                "action_hint": "请根据提示核对对应厂商的 API Key 配置。",
                "action_tab": "api",
                "action_subtab": "keys",
            }
        )

    if not missing:
        items.append(
            {
                "id": "api_keys",
                "name": "当前启用的模型 API Key",
                "status": "ok",
                "summary": f"全部已配置（LLM: {llm_model} · TTS: {tts_engine}）",
                "detail": "当前路由涉及的 LLM / STT / TTS（及 VLM）均已有可用密钥。",
            }
        )
    else:
        items.append(
            {
                "id": "api_keys",
                "name": "当前启用的模型 API Key",
                "status": "error",
                "summary": f"缺少 {len(missing)} 项必填密钥",
                "detail": "未配置：" + "、".join(missing),
                "action_hint": "请前往「模型设置 → API Key 管理」填写对应密钥（Fish TTS 在语音合成设置页填写）。",
                "action_tab": "api",
                "action_subtab": "tts" if len(missing) == 1 and "Fish" in missing[0] else "keys",
            }
        )

    return items


async def _check_network_endpoints(cfg_mgr: ConfigManager) -> list[dict[str, Any]]:
    targets = _collect_network_targets(cfg_mgr)
    probes = await asyncio.gather(
        *(
            asyncio.to_thread(
                _probe_tcp_tls_endpoint,
                t["host"],
                t["port"],
                use_tls=t["use_tls"],
                timeout=3.5,
            )
            for t in targets
        )
    )

    items: list[dict[str, Any]] = []
    for target, res in zip(targets, probes):
        host = target["host"]
        label = target["label"]
        active = bool(target["active"])
        domestic = _is_domestic_host(host)
        ip_str = ", ".join(res["ips"]) if res["ips"] else "无解析结果"
        latency = res["latency_ms"]
        tag = "当前使用" if active else "备用端点"

        if not res["ok"]:
            status = "error" if active else "warn"
            hint = (
                f"检测到国内域名 {host} 解析为 TUN Fake-IP（{ip_str}）并连接失败，建议在代理软件中将该域名设为 DIRECT 直连。"
                if domestic and res["fake_ip"]
                else (
                    f"若启用了代理软件，建议将国内域名 {host} 设为 DIRECT 直连后重试。"
                    if domestic
                    else f"无法直连海外端点 {host}，请检查网络连接或代理分流规则。"
                )
            )
            items.append(
                {
                    "id": f"net:{host}:{target['port']}",
                    "name": f"{label} ({host})",
                    "status": status,
                    "summary": f"连接失败 · {tag}",
                    "detail": f"目标 IP: {ip_str} · 错误: {res['error']}",
                    "action_hint": hint,
                    "latency_ms": latency,
                }
            )
        elif domestic and (res["fake_ip"] or latency >= _DOMESTIC_HIGH_LATENCY_MS):
            reason = (
                f"命中代理 Fake-IP ({ip_str})，耗时 {latency}ms"
                if res["fake_ip"]
                else f"国内端点延迟偏高 ({latency}ms)"
            )
            items.append(
                {
                    "id": f"net:{host}:{target['port']}",
                    "name": f"{label} ({host})",
                    "status": "warn",
                    "summary": f"已连通但疑似绕行代理 · {latency}ms",
                    "detail": f"{tag} · {reason}，国内语音/模型走代理容易引发 TLS 握手断开（ConnectError）。",
                    "action_hint": f"建议在代理规则中将 {host} 设为 DIRECT（直连），通常可降至 30–80ms 且更稳定。",
                    "latency_ms": latency,
                }
            )
        else:
            items.append(
                {
                    "id": f"net:{host}:{target['port']}",
                    "name": f"{label} ({host})",
                    "status": "ok",
                    "summary": f"连通正常 · {latency}ms（{tag}）",
                    "detail": f"TLS/TCP 握手成功 · 解析 IP: {ip_str}",
                    "latency_ms": latency,
                }
            )
    return items


def _check_system_security(cfg_mgr: ConfigManager, hotkey_service: HotkeyService, app_logger: AppLogger) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    proxy_summary, _ = _detect_proxy_summary()
    is_frozen = bool(getattr(sys, "frozen", False))
    auth_disabled = os.environ.get("TACTRANS_DISABLE_AUTH") == "1"

    system_info = {
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "python": platform.python_version(),
        "runtime_mode": "绿色打包版 (EXE)" if is_frozen else "源码运行模式",
        "auth_mode": "免鉴权开发模式 (-Dev)" if auth_disabled else "本机会话令牌鉴权",
        "data_dir": str(DATA_DIR),
        "log_dir": str(app_logger.log_dir),
        "proxy_summary": proxy_summary,
    }

    items: list[dict[str, Any]] = []

    # 1. 全局热键监听状态
    hk_enabled = cfg_mgr.config.hotkeys.enabled
    listener = getattr(hotkey_service, "_listener", None)
    listener_alive = bool(listener is not None and (not hasattr(listener, "is_alive") or listener.is_alive()))
    if not hk_enabled:
        items.append(
            {
                "id": "hotkeys",
                "name": "全局快捷键监听",
                "status": "warn",
                "summary": "已关闭全局热键",
                "detail": "当前设置中未启用全局热键，游戏内无法通过快捷键触发框选或开麦报点。",
                "action_tab": "game",
            }
        )
    elif listener_alive:
        items.append(
            {
                "id": "hotkeys",
                "name": "全局快捷键监听",
                "status": "ok",
                "summary": "监听运行中",
                "detail": "全局键盘钩子已就绪，并已启用自身 SendInput 注入过滤防回环。",
            }
        )
    else:
        items.append(
            {
                "id": "hotkeys",
                "name": "全局快捷键监听",
                "status": "warn",
                "summary": "当前未处于监听状态（可能暂停中或未绑定有效按键）",
                "detail": "若正在录制热键则属正常现象；否则请检查热键配置格式是否有效。",
                "action_tab": "game",
            }
        )

    # 2. 本地安全鉴权
    items.append(
        {
            "id": "local_auth",
            "name": "本地接口安全鉴权",
            "status": "warn" if auth_disabled else "ok",
            "summary": "当前为开发免鉴权模式 (TACTRANS_DISABLE_AUTH=1)" if auth_disabled else "已开启本机会话令牌校验",
            "detail": (
                "仅限本机开发调试使用；日常游戏请用 start.ps1 默认桌面模式启动。"
                if auth_disabled
                else "所有本地 REST / WebSocket 接口均受随机令牌与本机回环校验保护。"
            ),
        }
    )

    return system_info, items


async def run_environment_check(
    cfg_mgr: ConfigManager,
    ocr_service: ScreenOcrService,
    audio_in_service: TeammateAudioService,
    voice_out_service: VoiceOutService,
    hotkey_service: HotkeyService,
    app_logger: AppLogger,
    *,
    check_network: bool = True,
) -> dict[str, Any]:
    """执行全量环境自检（只读、零费用、不发送密钥），返回结构化报告。"""
    ai_items, audio_items = await asyncio.gather(
        asyncio.to_thread(_check_ai_vision, cfg_mgr, ocr_service, audio_in_service),
        asyncio.to_thread(_check_audio, cfg_mgr, audio_in_service, voice_out_service),
    )
    api_items = _check_api_and_keys(cfg_mgr)
    net_items = await _check_network_endpoints(cfg_mgr) if check_network else []
    system_info, sys_items = _check_system_security(cfg_mgr, hotkey_service, app_logger)

    groups: list[dict[str, Any]] = [
        {"id": "ai_vision", "title": "本地 AI 与画面组件", "items": ai_items},
        {"id": "audio", "title": "音频与虚拟麦克风", "items": audio_items},
        {
            "id": "network",
            "title": "API 密钥与云端连通性" if check_network else "API 密钥配置（已跳过网络探测）",
            "items": [*api_items, *net_items],
        },
        {"id": "system", "title": "热键与本地安全", "items": sys_items},
    ]

    ok_cnt = 0
    warn_cnt = 0
    err_cnt = 0
    for grp in groups:
        for item in grp["items"]:
            st = item.get("status")
            if st == "ok":
                ok_cnt += 1
            elif st == "warn":
                warn_cnt += 1
            elif st == "error":
                err_cnt += 1

    return {
        "checked_at": datetime.now().strftime("%H:%M:%S"),
        "network_checked": bool(check_network),
        "summary": {
            "ok": ok_cnt,
            "warn": warn_cnt,
            "error": err_cnt,
            "total": ok_cnt + warn_cnt + err_cnt,
        },
        "system": system_info,
        "groups": groups,
    }
