from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Literal
from urllib.parse import urlparse
from pydantic import BaseModel, Field, field_validator

from app.security import (
    decrypt_secret_checked,
    encrypt_secret,
    is_encrypted,
    is_masked_secret,
    mask_secret,
    validate_header_secret,
)


def _resolve_runtime_dirs() -> tuple[Path, Path, Path]:
    """Resolve (root_dir, bundle_dir, data_dir) for source dev vs PyInstaller frozen bundle."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        bundle_dir = Path(getattr(sys, "_MEIPASS", exe_dir)).resolve()
        return exe_dir, bundle_dir, exe_dir / "data"
    root_dir = Path(__file__).resolve().parents[2]
    return root_dir, root_dir, root_dir / "data"


ROOT_DIR, BUNDLE_DIR, DATA_DIR = _resolve_runtime_dirs()
CONFIG_PATH = DATA_DIR / "config.json"

_LOCAL_HTTP_HOSTS = {"127.0.0.1", "localhost", "::1"}


def is_deepseek_base_url(url: str) -> bool:
    """Return True only when url's hostname is api.deepseek.com or a *.deepseek.com subdomain."""
    try:
        host = (urlparse((url or "").strip()).hostname or "").lower()
    except Exception:
        return False
    return host == "deepseek.com" or host.endswith(".deepseek.com")


def validate_api_base_url(url: str) -> str:
    """Validate API base URL scheme: allow empty string, HTTPS, or HTTP for localhost only."""
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    if "\\" in cleaned or any(ord(c) <= 32 or ord(c) == 127 for c in cleaned):
        raise ValueError("API Base URL 不能包含空白、控制字符或反斜杠")
    parsed = urlparse(cleaned)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("API Base URL 不能包含用户名密码、查询参数或片段")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("API Base URL 端口号不合法") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("API Base URL 端口号超出范围")
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https" and host:
        return cleaned
    if scheme == "http" and host in _LOCAL_HTTP_HOSTS:
        return cleaned
    raise ValueError("API Base URL 必须使用 https://（仅本地 127.0.0.1/localhost 允许 http://）")


PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "name": "DeepSeek (高性价比一站式)",
        "badge": "识图/语音/翻译全通",
        "description": "一个 Key 通吃全部四大功能！deepseek-flash 负责看图 OCR 与地道翻译（空闲时段 5 折），官方 /tools/asr 与 /tools/tts 稳定直连",
        "base_url": "https://api.deepseek.com/v1",
        "llm_model": "deepseek-flash",
        "vlm_model": "deepseek-flash",
        "stt_mode": "deepseek_asr",
        "stt_model": "deepseek-asr",
        "recommended_llm": ["deepseek-flash", "deepseek-pro"],
        "recommended_vlm": ["deepseek-flash"],
        "recommended_stt": [
            {"model": "deepseek-asr", "mode": "deepseek_asr", "note": "官方 /tools/asr（中英极稳 · ¥0.39/h）"},
        ],
        "docs_url": "https://platform.deepseek.com/",
    },
    "siliconflow": {
        "name": "硅基流动 (SiliconFlow)",
        "badge": "免费语音/文本强推",
        "description": "内置免费 FunAudioLLM/SenseVoiceSmall 多语种语音识别（英/俄极强）与 Qwen2.5-7B-Instruct 免费文本模型",
        "base_url": "https://api.siliconflow.cn/v1",
        "llm_model": "Qwen/Qwen2.5-7B-Instruct",
        "vlm_model": "Qwen/Qwen2.5-VL-7B-Instruct",
        "stt_mode": "transcriptions",
        "stt_model": "FunAudioLLM/SenseVoiceSmall",
        "recommended_llm": ["Qwen/Qwen2.5-7B-Instruct", "Qwen/Qwen2.5-14B-Instruct", "deepseek-ai/DeepSeek-V3"],
        "recommended_vlm": ["Qwen/Qwen2.5-VL-7B-Instruct", "Qwen/Qwen2-VL-72B-Instruct"],
        "recommended_stt": [
            {"model": "FunAudioLLM/SenseVoiceSmall", "mode": "transcriptions", "note": "免费多语种 ASR（英/俄强烈推荐）"},
            {"model": "TeleAI/TeleSpeechASR", "mode": "transcriptions", "note": "中文方言与口音增强"},
        ],
        "docs_url": "https://cloud.siliconflow.cn/",
    },
    "dashscope": {
        "name": "阿里云百炼 (DashScope)",
        "badge": "全模态听译天花板",
        "description": "国内直连极快，qwen-flash 极致低价，qwen-omni-turbo 支持直接听原始音频一步输出中文（抗枪声/重口音最强）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "llm_model": "qwen-flash",
        "vlm_model": "qwen-vl-flash",
        "stt_mode": "chat_audio",
        "stt_model": "qwen-omni-turbo",
        "recommended_llm": ["qwen-flash", "qwen-turbo-latest", "qwen-plus"],
        "recommended_vlm": ["qwen-vl-flash", "qwen-vl-plus"],
        "recommended_stt": [
            {"model": "qwen-omni-turbo", "mode": "chat_audio", "note": "全模态一步听译（抗噪/重口音/英俄混说最强）"},
        ],
        "docs_url": "https://bailian.console.aliyun.com/",
    },
    "volcengine": {
        "name": "火山方舟 (豆包 Ark)",
        "badge": "字节文本/视觉",
        "description": "国内极速响应，专注文本翻译与视觉识图（豆包语音 ASR/TTS 请使用下方独立的「火山豆包语音 (OpenSpeech)」）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "llm_model": "doubao-1-5-lite-32k-250115",
        "vlm_model": "doubao-1-5-vision-lite-250115",
        "stt_mode": "transcriptions",
        "stt_model": "",
        "supports_llm": True,
        "supports_vlm": True,
        "supports_stt": False,
        "recommended_llm": ["doubao-1-5-lite-32k-250115", "doubao-1-5-pro-32k-250115"],
        "recommended_vlm": ["doubao-1-5-vision-lite-250115"],
        "recommended_stt": [],
        "docs_url": "https://console.volcengine.com/ark",
    },
    "doubao_speech": {
        "name": "火山豆包语音 (OpenSpeech)",
        "badge": "豆包 ASR / TTS 专用",
        "description": "火山引擎「豆包语音」独立控制台（非火山方舟）：填写新版 API Key (X-Api-Key)，统一驱动豆包流式语音识别 2.0（一句话识别）与豆包 TTS 3.0/2.0",
        "base_url": "https://openspeech.bytedance.com",
        "llm_model": "",
        "vlm_model": "",
        "stt_mode": "doubao_asr",
        "stt_model": "volc.seedasr.sauc.duration",
        "supports_llm": False,
        "supports_vlm": False,
        "supports_stt": True,
        "supports_tts": True,
        "recommended_llm": [],
        "recommended_vlm": [],
        "recommended_stt": [
            {"model": "volc.seedasr.sauc.duration", "mode": "doubao_asr", "note": "豆包流式语音识别 2.0 一句话识别（小时版 · 推荐）"},
            {"model": "volc.seedasr.sauc.concurrent", "mode": "doubao_asr", "note": "豆包流式语音识别 2.0 一句话识别（并发版）"},
            {"model": "volc.bigasr.sauc.duration", "mode": "doubao_asr", "note": "豆包流式语音识别 1.0 一句话识别（小时版）"},
            {"model": "volc.bigasr.sauc.concurrent", "mode": "doubao_asr", "note": "豆包流式语音识别 1.0 一句话识别（并发版）"},
        ],
        "docs_url": "https://console.volcengine.com/speech/app",
    },
    "minimax": {
        "name": "MiniMax (海螺开放平台)",
        "badge": "长文本/多语种对话",
        "description": "国内直连 api.minimaxi.com/v1，适合高速文本翻译；海外账号可在 Key 管理页改 Base URL 为 api.minimax.io/v1",
        "base_url": "https://api.minimaxi.com/v1",
        "llm_model": "MiniMax-Text-01",
        "vlm_model": "MiniMax-Text-01",
        "stt_mode": "transcriptions",
        "stt_model": "whisper-1",
        "recommended_llm": ["MiniMax-Text-01", "abab6.5s-chat"],
        "recommended_vlm": ["MiniMax-Text-01"],
        "recommended_stt": [],
        "docs_url": "https://platform.minimaxi.com/",
    },
    "zhipu": {
        "name": "智谱 BigModel (GLM)",
        "badge": "免费 Flash/视觉",
        "description": "提供免费 glm-4.7-flash / glm-4-flash 文本模型与免费 glm-4.6v-flash / glm-4v-flash 视觉看图模型，以及 glm-asr 语音识别，适合零成本识图/翻译",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "llm_model": "glm-4.7-flash",
        "vlm_model": "glm-4.6v-flash",
        "stt_mode": "transcriptions",
        "stt_model": "glm-asr",
        "recommended_llm": ["glm-4.7-flash", "glm-4-flash-250414", "glm-4-air-250414"],
        "recommended_vlm": ["glm-4.6v-flash", "glm-4v-flash", "glm-4v-plus"],
        "model_notes": {
            "glm-4.7-flash": "免费",
            "glm-4-flash-250414": "免费",
            "glm-4.6v-flash": "免费",
            "glm-4v-flash": "免费",
        },
        "recommended_stt": [
            {"model": "glm-asr", "mode": "transcriptions", "note": "智谱官方语音识别"},
        ],
        "docs_url": "https://open.bigmodel.cn/",
    },
    "gemini": {
        "name": "Google Gemini (OpenAI 兼容)",
        "badge": "多模态直译强",
        "description": "原生支持 OpenAI 兼容文本、视觉与音频对话（chat_audio），中英俄混杂和画面理解极强（需网络可达 Google API）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "llm_model": "gemini-2.5-flash",
        "vlm_model": "gemini-2.5-flash",
        "stt_mode": "chat_audio",
        "stt_model": "gemini-2.5-flash",
        "recommended_llm": ["gemini-2.5-flash", "gemini-2.0-flash"],
        "recommended_vlm": ["gemini-2.5-flash", "gemini-2.0-flash"],
        "recommended_stt": [
            {"model": "gemini-2.5-flash", "mode": "chat_audio", "note": "Gemini 原生多模态音频一步听译"},
        ],
        "docs_url": "https://aistudio.google.com/",
    },
    "custom": {
        "name": "自定义 OpenAI 兼容接口",
        "badge": "灵活中转",
        "description": "兼容 OpenAI 官方及各类 OpenAI 格式中转接口（内置 gpt-4o-mini / gpt-4.1-mini / whisper-1 等常用模型）",
        "base_url": "https://api.openai.com/v1",
        "llm_model": "gpt-4o-mini",
        "vlm_model": "gpt-4o-mini",
        "stt_mode": "transcriptions",
        "stt_model": "whisper-1",
        "recommended_llm": ["gpt-4o-mini", "gpt-4.1-mini"],
        "recommended_vlm": ["gpt-4o-mini"],
        "recommended_stt": [
            {"model": "whisper-1", "mode": "transcriptions", "note": "标准 Whisper /audio/transcriptions"},
            {"model": "gpt-4o-mini-transcribe", "mode": "transcriptions", "note": "OpenAI 新一代转写"},
        ],
        "docs_url": "",
    },
}


def infer_stt_mode(
    provider_id: str,
    model: str = "",
    base_url: str = "",
    fallback_mode: str = "",
) -> Literal["deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"]:
    """Infer exact ASR protocol mode from provider ID, model name, and base URL."""
    pid = (provider_id or "").strip()
    low_model = (model or "").strip().lower()
    if pid == "doubao_speech":
        return "doubao_asr"
    if (pid == "deepseek" and (not base_url.strip() or is_deepseek_base_url(base_url))) or is_deepseek_base_url(base_url):
        return "deepseek_asr"
    for item in PROVIDER_PRESETS.get(pid, {}).get("recommended_stt") or []:
        if isinstance(item, dict) and str(item.get("model") or "").strip().lower() == low_model:
            mode = str(item.get("mode") or "").strip()
            if mode in ("deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"):
                return mode  # type: ignore[return-value]
    if any(k in low_model for k in ("omni", "gemini-", "gpt-4o-audio")):
        return "chat_audio"
    if pid in ("dashscope", "gemini"):
        return "chat_audio"
    if pid == "custom" and fallback_mode in ("chat_audio", "transcriptions"):
        return fallback_mode  # type: ignore[return-value]
    return "transcriptions"


def infer_override_stt_mode(
    model: str,
    base_url: str,
    *,
    explicit_mode: str = "",
    default_mode: str = "",
    url_changed: bool = False,
) -> Literal["deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"]:
    """Infer ASR protocol for override/draft targets; URL changes never inherit old provider protocols."""
    exp = (explicit_mode or "").strip()
    if exp in ("deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"):
        return exp  # type: ignore[return-value]
    if is_deepseek_base_url(base_url):
        return "deepseek_asr"
    low = (model or "").strip().lower()
    if any(k in low for k in ("omni", "gemini-", "gpt-4o-audio")):
        return "chat_audio"
    if url_changed:
        return "transcriptions"
    if default_mode in ("deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"):
        return default_mode  # type: ignore[return-value]
    return "transcriptions"


COMBO_PRESETS: list[dict[str, Any]] = [
    {
        "id": "best_value",
        "name": "性价比最高（黄金混搭推荐）",
        "badge": "¥0.10–0.25/小时",
        "description": "DeepSeek 负责地道翻译与稳定 TTS + 硅基流动免费 SenseVoiceSmall 识别英/俄队友语音，兼顾低价与高精度",
        "llm_provider": "deepseek",
        "llm_model": "deepseek-flash",
        "vlm_provider": "deepseek",
        "vlm_model": "deepseek-flash",
        "stt_provider": "siliconflow",
        "stt_mode": "transcriptions",
        "stt_model": "FunAudioLLM/SenseVoiceSmall",
        "tts_engine": "deepseek_tts",
        "ocr_engine": "local_ocr",
    },
    {
        "id": "free_budget",
        "name": "花费最少（零成本白嫖档）",
        "badge": "≈ ¥0 / 小时",
        "description": "智谱免费 glm-4.7-flash 文本 + 智谱免费 glm-4.6v-flash 视觉 + 硅基流动免费 SenseVoiceSmall 语音 + 本地 RapidOCR + 免费 Edge-TTS",
        "llm_provider": "zhipu",
        "llm_model": "glm-4.7-flash",
        "vlm_provider": "zhipu",
        "vlm_model": "glm-4.6v-flash",
        "stt_provider": "siliconflow",
        "stt_mode": "transcriptions",
        "stt_model": "FunAudioLLM/SenseVoiceSmall",
        "tts_engine": "edge_tts",
        "ocr_engine": "local_ocr",
    },
    {
        "id": "all_in_deepseek",
        "name": "省心一站式（单 Key 不折腾）",
        "badge": "¥0.20–0.45/小时",
        "description": "只需填一个 DeepSeek Key 跑通全部 4 项功能，国内直连低延迟，空闲时段 5 折",
        "llm_provider": "deepseek",
        "llm_model": "deepseek-flash",
        "vlm_provider": "deepseek",
        "vlm_model": "deepseek-flash",
        "stt_provider": "deepseek",
        "stt_mode": "deepseek_asr",
        "stt_model": "deepseek-asr",
        "tts_engine": "deepseek_tts",
        "ocr_engine": "local_ocr",
    },
    {
        "id": "best_quality",
        "name": "性能最好（强抗噪 / 重口音顶配）",
        "badge": "¥0.60–1.30/小时",
        "description": "DeepSeek 文本与稳定 TTS + 阿里云百炼 qwen-omni-turbo 全模态一步听译 + qwen-vl-flash 极速看图",
        "llm_provider": "deepseek",
        "llm_model": "deepseek-flash",
        "vlm_provider": "dashscope",
        "vlm_model": "qwen-vl-flash",
        "stt_provider": "dashscope",
        "stt_mode": "chat_audio",
        "stt_model": "qwen-omni-turbo",
        "tts_engine": "deepseek_tts",
        "ocr_engine": "local_ocr",
    },
]


GAME_PROFILES: dict[str, dict[str, str]] = {
    "wardogs": {
        "name": "WARDOGS (战争之犬)",
        "glossary": (
            "Control Zone/Golden Circle=控制区/金圈(核心占点区), Hot Zone=热点区(双倍占点分和双倍现金), "
            "FOB=前线基地/自建复活点, Tower=哨塔/制高点, Vendor=基地商店/军需官, Cash=现金/资金, "
            "Loadout=配装, Loose ammo=散装弹药, Resuscitator=电击器/复活器, Revive/Rez=拉人/救人, "
            "Wrench=扳手/修车, Logistics/Logi=后勤运兵补给, Pickup/Taxi=载具接人/顺风车, "
            "L2A6/MBT=主战坦克, Gepard/AA=猎豹防空车/防空, SPH-2/Arty=自行火炮, URAL=乌拉尔运输卡车, "
            "Humvee=悍马, Little Bird/MH-6=小鸟轻型直升机, Lakota/Z20/UH-1Y=运输直升机, Havoc=浩劫武装直升机, "
            "Proximity chat/Prox=近距离公麦(敌人能听到), Squad chat=小队语音, Third team/Sandwich=第三阵营劝架/前后夹击, "
            "Ping=标点, Recon/Spot=侦察标人, Resupply=补给油料弹药, AT=反坦克火箭筒; "
            "俄语常用: танк=坦克, верт/вертушка=直升机, ресни/подними=拉我/救我, зона/точка=控制区, "
            "горячая зона=热点区, фоб=前线基地, башня=哨塔, сзади/фланг=绕后, снайпер=狙击手, пво=防空, "
            "спс/спасибо=谢谢, пуш/го=冲, патроны=弹药, почини=修车, подбери/забери=来接我"
        ),
    },
    "fps_general": {
        "name": "通用 FPS 战术射击",
        "glossary": (
            "nt=打得好/差一点(Nice try), ns=好枪(Nice shot), glhf=祝好运玩的开心, gg=打得好, "
            "lit/tagged/dinked/cracked=打残/破甲/爆头没死, 1hp/one shot=一丝血/大残, "
            "rotate=转点, eco=经济局/手枪局, save=保枪, force=强起, drop=发枪/扔枪, "
            "flank/lurk=绕后/老六, rat=蹲点老六, bait=卖队友, push=冲/前压, hold=架点/守住, "
            "peek=对枪/拉出去看, swing=大拉, smoke/flash/molly=封烟/闪光/火, defuse/plant=拆包/下包, "
            "clutch=残局, whiff=马枪, diff=差距, comms=报点/语音, trade=补枪, stack=重防/赌点"
        ),
    },
    "cs2": {
        "name": "CS2 (反恐精英2)",
        "glossary": (
            "AWP=大狙, eco=经济局, force buy=强起, full buy=全起, drop me=发把枪, "
            "cat/short=小道, long=A大, mid=中路, banana=香蕉道, apps/palace=二楼/A二楼, "
            "connector=连接, jungle=跳台/VIP附近, stairs=阶梯, CT/T spawn=警家/匪家, "
            "dinked=爆头残血, lit 80=打掉80血, fake=假打, lurk=断后/老六, trade=补枪, "
            "boost=双架, pop flash=瞬爆闪, one-way=单向烟, ninja defuse=偷包, save=保枪"
        ),
    },
    "valorant": {
        "name": "Valorant (无畏契约)",
        "glossary": (
            "ult=大招, spike=爆能器/包, heaven=二楼/高台, hell=二楼下, elbow=弯道, "
            "lamps/U-hall=浴室/U型, hookah=水烟/窗房, screens=屏幕/警家, garage=车库, "
            "cracked/lit=打残, 1hp=丝血, play time=拖时间, tap the spike=假拆/点包, "
            "stick it=强拆, swing=拉出去对枪, entry=突破/进点, lurk=单摸/绕后, "
            "flashed=吃闪了, detained=被控了, heal=奶一口, res/revive=复活, smoke=封烟"
        ),
    },
    "apex": {
        "name": "Apex Legends",
        "glossary": (
            "cracked=破甲了, flesh=打肉了, one shot/1hp=丝血/大残, knocked/downed=击倒一个, "
            "finished/thirsted=补掉了, third party=劝架/黄雀来了, rotate=转移/进圈, "
            "ring=毒圈, high ground=高点, batt/cell=大电/小电, medkit/syringe=大药/小药, "
            "rez/res=拉人/复活, banner=牌子, push=压过去, reset=拉状态/打药, "
            "armor swap=换甲, portal=传送门, ult=大招, ratting=苟分/当老六"
        ),
    },
    "tarkov": {
        "name": "逃离塔科夫 (Escape from Tarkov)",
        "glossary": (
            "PMC=真人玩家, Scav=AI游荡者/玩家Scav, PScav=玩家Scav, Chad=全装猛男, Rat=鼠鼠/老六, "
            "extract=撤离点, wiggle=左右摇摆示好, friendly=友善别开枪, questing=做任务呢, "
            "blacked limb=黑腿/黑手, heavy bleed=大出血, CMS/Surv=手术包, loot=舔包/物资, "
            "marked room=黑室/钥匙房, dorms=宿舍楼, resort=疗养院, MIA=超时迷失, "
            "head-eyes=头眼秒杀, push=冲楼, hold angle=架死"
        ),
    },
}


TTS_VOICES: list[dict[str, str]] = [
    {"id": "en-US-AndrewNeural", "name": "Andrew (美式男声 · 最自然推荐)"},
    {"id": "en-US-BrianNeural", "name": "Brian (美式男声 · 自然沉稳)"},
    {"id": "en-US-GuyNeural", "name": "Guy (美式男声 · 干练报点)"},
    {"id": "en-US-SteffanNeural", "name": "Steffan (美式男声 · 硬核战术)"},
    {"id": "en-US-ChristopherNeural", "name": "Christopher (美式男声 · 低沉稳重)"},
    {"id": "en-US-EricNeural", "name": "Eric (美式男声 · 磁性自然)"},
    {"id": "en-US-RogerNeural", "name": "Roger (美式男声 · 成熟大叔)"},
    {"id": "en-GB-RyanNeural", "name": "Ryan (英式男声 · 清晰)"},
    {"id": "en-GB-ThomasNeural", "name": "Thomas (英式男声 · 青年)"},
    {"id": "en-CA-LiamNeural", "name": "Liam (加拿大男声 · 柔和)"},
    {"id": "en-US-AvaNeural", "name": "Ava (美式女声 · 超自然)"},
    {"id": "en-US-EmmaNeural", "name": "Emma (美式女声 · 亲和)"},
    {"id": "en-US-AriaNeural", "name": "Aria (美式女声 · 清晰干脆)"},
    {"id": "en-US-JennyNeural", "name": "Jenny (美式女声 · 轻快)"},
    {"id": "en-GB-SoniaNeural", "name": "Sonia (英式女声)"},
    {"id": "en-AU-NatashaNeural", "name": "Natasha (澳式女声)"},
]

TTS_VOICES_RU: list[dict[str, str]] = [
    {"id": "ru-RU-DmitryNeural", "name": "Dmitry (俄语男声 · 沉稳推荐)"},
    {"id": "ru-RU-SvetlanaNeural", "name": "Svetlana (俄语女声 · 清晰)"},
]

DEEPSEEK_TTS_VOICES: list[dict[str, str]] = [
    {"id": "tide", "name": "Tide (DeepSeek 男声 · 国内直连 100% 稳定一致)"},
    {"id": "stella", "name": "Stella (DeepSeek 女声 · 国内直连 100% 稳定一致)"},
]

DOUBAO_TTS_RESOURCES: list[dict[str, str]] = [
    {"id": "seed-tts-3.0", "name": "TTS 3.0 (doubao-seed-tts-3.0 · 推荐)"},
    {"id": "seed-tts-2.0", "name": "TTS 2.0 (seed-tts-2.0)"},
]

DOUBAO_TTS_VOICES_V3: list[dict[str, str]] = [
    {"id": "multi_male_jamie_v3_uranus_bigtts", "name": "Jamie 3.0 (英语美式男声 · TTS 3.0 推荐)"},
    {"id": "multi_female_sarah_v3_uranus_bigtts", "name": "Sarah 3.0 (英语美式女声 · TTS 3.0 推荐)"},
    {"id": "multi_female_jenny_v3_uranus_bigtts", "name": "Jenny 3.0 (英语女声 · TTS 3.0)"},
    {"id": "multi_male_m191_v3_uranus_bigtts", "name": "云舟 3.0 (多语种男声 · 支持中/英/俄)"},
    {"id": "multi_male_taocheng_v3_uranus_bigtts", "name": "小天 3.0 (多语种男声 · 支持中/英/俄)"},
    {"id": "multi_female_tuanzi_v3_uranus_bigtts", "name": "团子 3.0 (多语种女声 · 支持中/英/俄)"},
    {"id": "multi_male_yangguangqingnian_v3_uranus_bigtts", "name": "阳光青年 3.0 (多语种男声 · 支持中/英/俄)"},
]

DOUBAO_TTS_VOICES_V2: list[dict[str, str]] = [
    {"id": "en_male_tim_uranus_bigtts", "name": "Tim 2.0 (EN 男声 · seed-tts-2.0 推荐)"},
    {"id": "en_female_dacey_uranus_bigtts", "name": "Dacey 2.0 (EN 女声 · seed-tts-2.0 推荐)"},
    {"id": "en_female_stokie_uranus_bigtts", "name": "Stokie 2.0 (EN 女声 · seed-tts-2.0)"},
    {"id": "zh_male_m191_uranus_bigtts", "name": "云舟 2.0 (多语种男声 · seed-tts-2.0)"},
    {"id": "zh_male_taocheng_uranus_bigtts", "name": "小天 2.0 (多语种男声 · seed-tts-2.0)"},
    {"id": "zh_female_vv_uranus_bigtts", "name": "Vivi 2.0 (多语种女声 · seed-tts-2.0)"},
    {"id": "zh_female_xiaohe_uranus_bigtts", "name": "小何 2.0 (多语种女声 · seed-tts-2.0)"},
]

DOUBAO_TTS_VOICES: list[dict[str, str]] = DOUBAO_TTS_VOICES_V2

FISH_TTS_MODELS: list[dict[str, str]] = [
    {"id": "s3-pro-free", "name": "s3-pro-free（S3 Pro 活动限时免费一个月）"},
]

FISH_TTS_VOICES_EN: list[dict[str, str]] = [
    {"id": "", "name": "模型默认音色（不指定 reference_id）"},
    {"id": "bf322df2096a46f18c579d0baa36f41d", "name": "Adrian（官方英语男声 · 沉稳可靠推荐）"},
    {"id": "536d3a5e000945adb7038665781a4aca", "name": "Ethan（官方英语男声 · 清晰自然）"},
    {"id": "79d0bd3e4e5444b18f7b6d89b5927bf1", "name": "Jordan（官方英语男声 · 有力干脆）"},
    {"id": "933563129e564b19a115bedd57b7406a", "name": "Sarah（官方英语女声 · 最热门自然）"},
    {"id": "9a9cf47702da476aa4629e2506d4a857", "name": "Hannah（官方英语女声 · 对话流畅）"},
    {"id": "e3cd384158934cc9a01029cd7d278634", "name": "Laura（官方英语女声 · 自信清晰）"},
]

FISH_TTS_VOICES_RU: list[dict[str, str]] = [
    {"id": "", "name": "复用英语音色 / 模型默认"},
    {"id": "b871e425b6c0442baa5cf73f6c336bbe", "name": "Artyom / Артём（官方俄语男声 · 清晰自信推荐）"},
    {"id": "de9a2c99fcee4dfbbaec90327eab36d8", "name": "Egor / Егор（官方俄语男声 · 冷静沉稳）"},
    {"id": "2911dfe1c9d54419b24ed8c4a1489355", "name": "Dmitri / Дмитрий（官方俄语男声 · 干脆利落）"},
    {"id": "bf75c2e80b0e441485eeec20330a75fa", "name": "Polina / Полина（官方俄语女声 · 清晰自信）"},
    {"id": "911cdc7841634850ba72d88f5ed8c576", "name": "Kira / Кира（官方俄语女声 · 明亮自然）"},
    {"id": "7adab54c80d34cba8c11463ab1502c9a", "name": "Maria / Мария（官方俄语女声 · 标准清晰）"},
]


class QuickPhrase(BaseModel):
    id: str
    category: str
    zh: str
    en: str
    ru: str = ""


DEFAULT_QUICK_PHRASES: list[dict[str, str]] = [
    {"id": "drop", "category": "经济", "zh": "给把枪谢谢", "en": "Can someone drop me a gun? Thanks!", "ru": "Дропни пушку, пожалуйста! Спасибо!"},
    {"id": "eco", "category": "经济", "zh": "这把经济局", "en": "Eco round, save money.", "ru": "Эко раунд, копим деньги."},
    {"id": "save", "category": "经济", "zh": "保枪别打", "en": "Just save, don't fight.", "ru": "Сейви, не файтись."},
    {"id": "rot_a", "category": "报点", "zh": "快转 A 点", "en": "Rotate A!", "ru": "Перетяжка на А!"},
    {"id": "rot_b", "category": "报点", "zh": "快转 B 点", "en": "Rotate B!", "ru": "Перетяжка на Б!"},
    {"id": "one_lit", "category": "报点", "zh": "打残一个", "en": "One's lit, low HP!", "ru": "Один лоу ХП, покоцан!"},
    {"id": "flank", "category": "报点", "zh": "小心绕后", "en": "Watch flank, behind us!", "ru": "Осторожно, заходят в спину!"},
    {"id": "push", "category": "战术", "zh": "一起冲", "en": "Let's push together!", "ru": "Го пушить вместе!"},
    {"id": "trade", "category": "战术", "zh": "我帮你补枪", "en": "Go ahead, I'll trade you!", "ru": "Выходи, я разменяю!"},
    {"id": "smoke", "category": "战术", "zh": "帮我封颗烟", "en": "Need a smoke please.", "ru": "Кинь дым, пожалуйста."},
    {"id": "wait", "category": "配合", "zh": "等我一下", "en": "Wait for me, coming!", "ru": "Подожди меня, иду!"},
    {"id": "nice_play", "category": "鼓励", "zh": "打得好", "en": "Nice shot, well played!", "ru": "Хорош, отлично сыграно!"},
    {"id": "nt", "category": "鼓励", "zh": "差一点可惜", "en": "Nice try, so close!", "ru": "Найс трай, чуть-чуть не хватило!"},
    {"id": "sorry", "category": "鼓励", "zh": "我的锅抱歉", "en": "My bad, sorry!", "ru": "Мой косяк, сорян!"},
    {"id": "eng_weak", "category": "社交", "zh": "外语不好请见谅", "en": "Sorry, my English isn't great, using a translator.", "ru": "Извини, я плохо говорю по-русски, использую переводчик."},
]


WARDOGS_QUICK_PHRASES: list[dict[str, str]] = [
    {"id": "wd_pickup", "category": "载具", "zh": "求载具顺风车", "en": "Need a pickup! Anyone got a ride?", "ru": "Подберите меня! Кто-нибудь на технике?"},
    {"id": "wd_heli", "category": "载具", "zh": "求直升机来接", "en": "Need heli pickup at my ping!", "ru": "Нужна эвакуация вертушкой по моей метке!"},
    {"id": "wd_hopin", "category": "载具", "zh": "上车进控制区", "en": "Hop in! Heading to the Control Zone!", "ru": "Залезай! Едем в зону контроля!"},
    {"id": "wd_drop_hot", "category": "载具", "zh": "送我们去热点区", "en": "Drop us near the Hot Zone!", "ru": "Высади нас возле горячей зоны!"},
    {"id": "wd_repair", "category": "载具", "zh": "帮修一下车", "en": "Need a wrench, repairs on this vehicle!", "ru": "Нужен ремонт, почините технику!"},
    {"id": "wd_resupply_veh", "category": "载具", "zh": "回基地加油补弹", "en": "Low on fuel and ammo, RTB to resupply.", "ru": "Мало топлива и БК, возвращаюсь на базу."},
    {"id": "wd_tank", "category": "敌情", "zh": "敌方坦克需要AT", "en": "Enemy tank spotted! Need AT!", "ru": "Вражеский танк! Нужен РПГ!"},
    {"id": "wd_chopper", "category": "敌情", "zh": "敌方直升机求AA", "en": "Enemy chopper overhead! Need AA!", "ru": "Вражеская вертушка над нами! Нужна ПВО!"},
    {"id": "wd_aa_enemy", "category": "敌情", "zh": "发现敌方防空车", "en": "Enemy AA spotted, marked on map!", "ru": "Замечена вражеская ПВО, метка на карте!"},
    {"id": "wd_arty", "category": "敌情", "zh": "发现敌方火炮", "en": "Enemy artillery spotted, marked on map!", "ru": "Замечена вражеская арта, метка на карте!"},
    {"id": "wd_fob_enemy", "category": "敌情", "zh": "发现敌方FOB复活点", "en": "Found an enemy FOB! Let's blow it up!", "ru": "Нашёл вражеский ФОБ! Давайте снесём!"},
    {"id": "wd_third_team", "category": "敌情", "zh": "第三队绕后夹击", "en": "Third team flanking us, watch our back!", "ru": "Третья команда заходит с фланга, береги спину!"},
    {"id": "wd_sniper_tower", "category": "敌情", "zh": "哨塔有狙击手", "en": "Enemy sniper on the tower!", "ru": "Вражеский снайпер на башне!"},
    {"id": "wd_sniper_high", "category": "敌情", "zh": "高处有狙击手", "en": "Enemy sniper on high ground!", "ru": "Вражеский снайпер на высоте!"},
    {"id": "wd_down", "category": "医疗", "zh": "倒了求拉(我撑着)", "en": "I'm down, need a revive! Holding on!", "ru": "Я упал, ресни пожалуйста! Жду!"},
    {"id": "wd_safe_rev", "category": "医疗", "zh": "周围安全可以拉", "en": "Area is clear, safe to revive me!", "ru": "Вокруг чисто, можно поднимать!"},
    {"id": "wd_no_rev", "category": "医疗", "zh": "别拉有人架着我", "en": "Don't revive yet, enemy watching my body!", "ru": "Не ресай пока, враг палит труп!"},
    {"id": "wd_omw_rev", "category": "医疗", "zh": "别放手我来拉你", "en": "Don't give up, coming to revive you!", "ru": "Не сдавайся, бегу тебя поднимать!"},
    {"id": "wd_hotzone", "category": "据点", "zh": "冲热点区吃双倍", "en": "Push the Hot Zone for double points and cash!", "ru": "Пушим горячую зону за двойные очки и кэш!"},
    {"id": "wd_build_fob", "category": "据点", "zh": "这里建个FOB复活点", "en": "Let's build a FOB here for spawn!", "ru": "Давайте поставим ФОБ здесь для спавна!"},
    {"id": "wd_tower", "category": "据点", "zh": "抢制高点哨塔", "en": "Let's take the tower for recon!", "ru": "Берём башню для разведки!"},
    {"id": "wd_ammo", "category": "后勤", "zh": "需要弹药补给", "en": "Need ammo resupply!", "ru": "Нужны патроны!"},
    {"id": "wd_prox", "category": "社交", "zh": "切小队麦(防偷听)", "en": "Use squad chat, enemies nearby can hear proximity!", "ru": "Говори в сквад-чат, враги рядом слышат локал!"},
    {"id": "wd_thx_rev", "category": "社交", "zh": "多谢拉我", "en": "Thanks for the revive!", "ru": "Спасибо за рес!"},
    {"id": "wd_thx_ride", "category": "社交", "zh": "多谢载我", "en": "Thanks for the ride!", "ru": "Спасибо за подвоз!"},
    {"id": "wd_eng", "category": "社交", "zh": "外语不好请见谅", "en": "Sorry, my English isn't great, using a translator.", "ru": "Извини, я плохо знаю русский, говорю через переводчик."},
]

GAME_QUICK_PHRASES: dict[str, list[dict[str, str]]] = {
    "default": DEFAULT_QUICK_PHRASES,
    "wardogs": WARDOGS_QUICK_PHRASES,
}


class ScreenRegion(BaseModel):
    id: str
    name: str
    left: int
    top: int
    width: int = Field(ge=1, le=16384)
    height: int = Field(ge=1, le=16384)


class ProviderCredential(BaseModel):
    base_url: str = ""
    api_key: str = ""

    @field_validator("base_url")
    @classmethod
    def _validate_provider_base_url(cls, val: str) -> str:
        return validate_api_base_url(val)


def _default_providers() -> dict[str, ProviderCredential]:
    return {
        pid: ProviderCredential(
            base_url=str(meta.get("base_url", "")),
            api_key="",
        )
        for pid, meta in PROVIDER_PRESETS.items()
    }


class ModuleApiOverride(BaseModel):
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    stt_mode: Literal["", "deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"] = ""

    @field_validator("base_url")
    @classmethod
    def _validate_override_base_url(cls, val: str) -> str:
        return validate_api_base_url(val)


class ApiConfig(BaseModel):
    preset: str = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    llm_provider: str = ""
    vlm_provider: str = ""
    stt_provider: str = ""
    llm_model: str = "deepseek-flash"
    vlm_model: str = "deepseek-flash"
    stt_mode: Literal["deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"] = "deepseek_asr"
    stt_model: str = "deepseek-asr"
    providers: dict[str, ProviderCredential] = Field(default_factory=_default_providers)
    vlm_override: ModuleApiOverride = Field(default_factory=ModuleApiOverride)
    stt_override: ModuleApiOverride = Field(default_factory=ModuleApiOverride)
    llm_override: ModuleApiOverride = Field(default_factory=ModuleApiOverride)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, val: str) -> str:
        return validate_api_base_url(val)

    @field_validator("providers")
    @classmethod
    def _ensure_all_preset_providers(cls, val: dict[str, ProviderCredential]) -> dict[str, ProviderCredential]:
        out = dict(val or {})
        for pid, meta in PROVIDER_PRESETS.items():
            if pid not in out:
                out[pid] = ProviderCredential(base_url=str(meta.get("base_url", "")), api_key="")
            elif not out[pid].base_url:
                out[pid].base_url = str(meta.get("base_url", ""))
        return out


class ScreenOcrConfig(BaseModel):
    ocr_engine: Literal["local_ocr", "vlm"] = "local_ocr"
    monitor_interval_ms: int = Field(default=1200, ge=300, le=60000)
    diff_threshold: float = Field(default=2.8, ge=0.0, le=100.0)
    active_region_id: str | None = None
    regions: list[ScreenRegion] = Field(default_factory=list)


class AudioInConfig(BaseModel):
    loopback_device_index: int | None = None
    loopback_device_name: str = ""
    vad_mode: Literal["silero", "rms"] = "silero"
    denoise_enabled: bool = True
    agc_enabled: bool = True
    silero_threshold: float = Field(default=0.35, ge=0.05, le=0.95)
    vad_threshold: float = Field(default=0.012, ge=0.001, le=1.0)
    silence_ms: int = Field(default=450, ge=100, le=10000)
    min_chunk_sec: float = Field(default=0.30, ge=0.1, le=30.0)
    max_chunk_sec: float = Field(default=7.0, ge=1.0, le=30.0)


class VoiceOutConfig(BaseModel):
    mic_device_index: int | None = None
    mic_device_name: str = ""
    virtual_mic_device_index: int | None = None
    virtual_mic_device_name: str = ""
    monitor_device_index: int | None = None
    monitor_device_name: str = ""
    enable_local_monitor: bool = True
    tts_engine: Literal["deepseek_tts", "doubao_tts", "fish_tts", "edge_tts"] = "deepseek_tts"
    deepseek_tts_voice: Literal["tide", "stella"] = "tide"
    doubao_tts_resource_id: Literal["seed-tts-3.0", "seed-tts-2.0"] = "seed-tts-2.0"
    doubao_tts_voice: str = "en_male_tim_uranus_bigtts"
    doubao_tts_voice_ru: str = "zh_male_m191_uranus_bigtts"
    doubao_tts_language: Literal["auto", "en", "ru", "zh-cn"] = "auto"
    doubao_tts_similarity: Literal["natural", "high_fidelity"] = "high_fidelity"
    doubao_tts_speech_rate: int = Field(default=0, ge=-50, le=100)
    doubao_tts_loudness_rate: int = Field(default=0, ge=-50, le=100)
    doubao_tts_pitch: int = Field(default=0, ge=-12, le=12)
    fish_tts_base_url: str = "https://api.fish.audio"
    fish_tts_api_key: str = ""
    fish_tts_model: str = "s3-pro-free"
    fish_tts_reference_id: str = ""
    fish_tts_reference_id_ru: str = ""
    fish_tts_emotion: str = ""
    fish_tts_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    fish_tts_volume: int = Field(default=0, ge=-20, le=20)
    fish_tts_temperature: float = Field(default=0.7, ge=0.0, le=1.0)
    fish_tts_top_p: float = Field(default=0.7, ge=0.0, le=1.0)
    fish_tts_latency: Literal["balanced", "normal"] = "balanced"
    fish_tts_chunk_length: int = Field(default=200, ge=100, le=300)
    fish_tts_normalize: bool = True
    fish_tts_mp3_bitrate: Literal[64, 128, 192] = 128
    tts_voice: str = "en-US-AndrewNeural"

    @field_validator("fish_tts_base_url", mode="before")
    @classmethod
    def _validate_fish_tts_base_url(cls, val: Any) -> str:
        cleaned = str(val or "").strip()
        if not cleaned:
            return "https://api.fish.audio"
        return validate_api_base_url(cleaned).rstrip("/")

    @field_validator("fish_tts_model", mode="before")
    @classmethod
    def _normalize_fish_tts_model(cls, val: Any) -> str:
        return str(val or "").strip() or "s3-pro-free"

    @field_validator("fish_tts_latency", mode="before")
    @classmethod
    def _normalize_fish_tts_latency(cls, val: Any) -> str:
        s = str(val or "").strip().lower()
        return s if s in ("balanced", "normal") else "balanced"

    @field_validator("fish_tts_mp3_bitrate", mode="before")
    @classmethod
    def _normalize_fish_tts_bitrate(cls, val: Any) -> int:
        try:
            n = int(val)
        except (TypeError, ValueError):
            return 128
        return n if n in (64, 128, 192) else 128

    @field_validator("doubao_tts_resource_id", mode="before")
    @classmethod
    def _normalize_doubao_tts_resource_id(cls, val: Any) -> str:
        s = str(val or "").strip()
        if s in ("seed-tts-3.0", "seed-tts-2.0"):
            return s
        return "seed-tts-2.0"

    @field_validator("doubao_tts_language", mode="before")
    @classmethod
    def _normalize_doubao_tts_language(cls, val: Any) -> str:
        s = str(val or "").strip()
        if s in ("auto", "en", "ru", "zh-cn"):
            return s
        return "auto"
    tts_voice_ru: str = "ru-RU-DmitryNeural"
    tts_rate: str = "+15%"
    tts_pitch: str = "+0Hz"
    speech_style: Literal["callout", "casual", "friendly"] = "callout"
    game_ptt_mode: Literal["off", "channel_1", "channel_2"] = "off"
    game_ptt_key_1: str = "k"
    game_ptt_label_1: str = "小队麦"
    game_ptt_key_2: str = "l"
    game_ptt_label_2: str = "公麦"
    game_ptt_lead_ms: int = Field(default=130, ge=0, le=3000)
    game_ptt_tail_ms: int = Field(default=180, ge=0, le=3000)


class HotkeyConfig(BaseModel):
    enabled: bool = True
    ocr_snip: str = "<alt>+q"
    ocr_rescan: str = "<alt>+w"
    ptt: str = "<alt>+v"
    ptt_channel_2: str = ""
    clip_translate: str = "<alt>+t"
    overlay_cycle: str = "<alt>+`"


class AppConfig(BaseModel):
    game_profile: str = "wardogs"
    target_language: Literal["en", "ru"] = "en"
    api: ApiConfig = Field(default_factory=ApiConfig)
    screen_ocr: ScreenOcrConfig = Field(default_factory=ScreenOcrConfig)
    audio_in: AudioInConfig = Field(default_factory=AudioInConfig)
    voice_out: VoiceOutConfig = Field(default_factory=VoiceOutConfig)
    hotkeys: HotkeyConfig = Field(default_factory=HotkeyConfig)


class ConfigManager:
    def __init__(self, path: Path | None = None) -> None:
        self.path = CONFIG_PATH if path is None else path
        self._lock = threading.RLock()
        self.load_warnings: list[str] = []
        self._preserved_ciphertexts: dict[str, str] = {}
        self.config = self._load()

    def _decrypt_raw_keys(self, raw: dict[str, Any]) -> bool:
        """Decrypt DPAPI API keys in-place; returns True if any plaintext key needs encryption migration."""
        needs_migration = False

        def _handle(container: dict[str, Any], slot: str, field: str = "api_key") -> None:
            nonlocal needs_migration
            val = container.get(field)
            if isinstance(val, str) and val.strip():
                if not is_encrypted(val):
                    needs_migration = True
                plain, ok = decrypt_secret_checked(val)
                if not ok:
                    self._preserved_ciphertexts[slot] = val
                    container[field] = ""
                    self.load_warnings.append(
                        f"配置项 [{slot}] 的 API Key 密文解密失败（可能更换了 Windows 用户或重装系统），"
                        "已保留原密文未覆盖，请在「设置 → 模型设置」中重新填写。"
                    )
                else:
                    self._preserved_ciphertexts.pop(slot, None)
                    container[field] = plain

        api_sec = raw.get("api")
        vo_sec = raw.get("voice_out")
        providers = api_sec.get("providers") if isinstance(api_sec, dict) else None
        ds = providers.get("doubao_speech") if isinstance(providers, dict) else None
        provider_legacy = isinstance(ds, dict) and ds.get("auth_mode") == "legacy_app"
        voice_legacy = isinstance(vo_sec, dict) and vo_sec.get("doubao_tts_auth_mode") == "legacy_app"
        if provider_legacy or voice_legacy:
            # 先处置旧鉴权，再做解密保护或顶层镜像迁移，否则旧 Token 可能作为新 Key 复活。
            needs_migration = True
            self.load_warnings.append("旧版 AppID+Access Token 模式已移除，请前往「设置 → API Key 管理 → 火山豆包语音」填写新版 X-Api-Key。")
            # 两个旧槽位可能保存同一 Token（含分别加密的镜像）。只保留独立的新凭证。
            voice_key = vo_sec.get("doubao_tts_access_key") if isinstance(vo_sec, dict) else None
            provider_key = ds.get("api_key") if isinstance(ds, dict) else None
            same_token = False
            if isinstance(voice_key, str) and voice_key and isinstance(provider_key, str) and provider_key:
                voice_plain, voice_ok = decrypt_secret_checked(voice_key)
                provider_plain, provider_ok = decrypt_secret_checked(provider_key)
                same_token = voice_key == provider_key or (voice_ok and provider_ok and voice_plain == provider_plain)
            if provider_legacy or same_token:
                ds.pop("api_key", None)
            if voice_legacy or same_token:
                vo_sec.pop("doubao_tts_access_key", None)
            if isinstance(api_sec, dict) and api_sec.get("preset") == "doubao_speech":
                # 顶层是当前厂商的兼容镜像，不是独立的新凭证。
                api_sec["api_key"] = ds.get("api_key", "") if isinstance(ds, dict) else ""
        if isinstance(api_sec, dict):
            _handle(api_sec, "api")
            providers = api_sec.get("providers")
            if isinstance(providers, dict):
                for pid, cred in providers.items():
                    if isinstance(cred, dict):
                        _handle(cred, f"provider:{pid}")
            for ov_name in ("vlm_override", "stt_override", "llm_override"):
                ov = api_sec.get(ov_name)
                if isinstance(ov, dict):
                    _handle(ov, ov_name)

        if isinstance(vo_sec, dict):
            _handle(vo_sec, "voice_out:fish_tts", "fish_tts_api_key")
            # 一次性迁移旧版 voice_out.doubao_tts_access_key 至 api.providers.doubao_speech。
            legacy_ds_key = vo_sec.get("doubao_tts_access_key")
            if isinstance(legacy_ds_key, str) and legacy_ds_key.strip():
                provs_raw = raw.setdefault("api", {}).setdefault("providers", {})
                ds_raw = provs_raw.setdefault("doubao_speech", {})
                has_new_key = isinstance(ds_raw, dict) and isinstance(ds_raw.get("api_key"), str) and bool(ds_raw["api_key"].strip())
                if not has_new_key and "provider:doubao_speech" not in self._preserved_ciphertexts:
                    plain, ok = decrypt_secret_checked(legacy_ds_key)
                    if not ok:
                        self._preserved_ciphertexts["provider:doubao_speech"] = legacy_ds_key
                        self.load_warnings.append(
                            "配置项 [provider:doubao_speech] 的 API Key 密文解密失败（可能更换了 Windows 用户或重装系统），"
                            "已保留原密文未覆盖，请在「设置 → 模型设置」中重新填写。"
                        )
                    elif plain.strip():
                        self._preserved_ciphertexts.pop("provider:doubao_speech", None)
                        if isinstance(ds_raw, dict):
                            ds_raw["api_key"] = plain
                    needs_migration = True
        return needs_migration

    def _encrypt_dump_keys(self, data: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
        replaced_slots: set[str] = set()

        def _handle(container: dict[str, Any], slot: str, field: str = "api_key") -> None:
            val = container.get(field)
            if isinstance(val, str) and val.strip():
                container[field] = encrypt_secret(val)
                replaced_slots.add(slot)
            elif slot in self._preserved_ciphertexts:
                container[field] = self._preserved_ciphertexts[slot]

        api_sec = data.get("api")
        if isinstance(api_sec, dict):
            _handle(api_sec, "api")
            providers = api_sec.get("providers")
            if isinstance(providers, dict):
                for pid, cred in providers.items():
                    if isinstance(cred, dict):
                        _handle(cred, f"provider:{pid}")
            for ov_name in ("vlm_override", "stt_override", "llm_override"):
                ov = api_sec.get(ov_name)
                if isinstance(ov, dict):
                    _handle(ov, ov_name)

        vo_sec = data.get("voice_out")
        if isinstance(vo_sec, dict):
            _handle(vo_sec, "voice_out:fish_tts", "fish_tts_api_key")
        return data, replaced_slots

    def _backup_corrupted_file(self, exc: Exception) -> None:
        try:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = self.path.with_name(f"{self.path.stem}.broken-{ts}{self.path.suffix}")
            shutil.copy2(self.path, backup_path)
            self.load_warnings.append(
                f"配置文件 {self.path.name} 解析失败（{exc}），已备份为 {backup_path.name} 并恢复默认配置。"
            )
        except Exception as bk_exc:
            self.load_warnings.append(
                f"配置文件 {self.path.name} 解析失败（{exc}），且备份失败（{bk_exc}），已恢复默认配置。"
            )

    def _migrate_legacy_api_into_providers(self, cfg: AppConfig) -> bool:
        """Populate per-provider vault & module routes seamlessly when upgrading from legacy config."""
        changed = False
        pid = cfg.api.preset if cfg.api.preset in PROVIDER_PRESETS else "custom"
        cred = cfg.api.providers.get(pid)
        if (cfg.api.api_key.strip() and cred is not None and not cred.api_key.strip()
                and f"provider:{pid}" not in self._preserved_ciphertexts):
            cred.api_key = cfg.api.api_key
            if cfg.api.base_url.strip():
                cred.base_url = cfg.api.base_url
            changed = True
        if not cfg.api.llm_provider:
            cfg.api.llm_provider = pid
            changed = True
        if not cfg.api.vlm_provider:
            cfg.api.vlm_provider = pid
            changed = True
        if not cfg.api.stt_provider:
            cfg.api.stt_provider = pid
            changed = True
        return changed

    def _load(self) -> AppConfig:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    needs_migration = self._decrypt_raw_keys(raw)
                    cfg = AppConfig.model_validate(raw)
                    if self._migrate_legacy_api_into_providers(cfg):
                        needs_migration = True
                    if needs_migration:
                        self.save(cfg)
                    else:
                        self.config = cfg
                    return cfg
                except Exception as exc:
                    self._backup_corrupted_file(exc)
            cfg = AppConfig()
            self._migrate_legacy_api_into_providers(cfg)
            self.save(cfg)
            return cfg

    def save(
        self,
        cfg: AppConfig | None = None,
        *,
        clear_preserved_slots: Iterable[str] = (),
    ) -> AppConfig:
        with self._lock:
            target_cfg = cfg if cfg is not None else self.config
            self.path.parent.mkdir(parents=True, exist_ok=True)
            disk_payload, replaced_slots = self._encrypt_dump_keys(target_cfg.model_dump())
            # 对显式清空的槽位，本次序列化不应写回旧的坏密文。
            clear_set = set(clear_preserved_slots)
            for slot in clear_set - replaced_slots:
                if slot == "api" and isinstance(disk_payload.get("api"), dict):
                    disk_payload["api"]["api_key"] = ""
                elif slot.startswith("provider:") and isinstance(disk_payload.get("api"), dict):
                    pid = slot.split(":", 1)[1]
                    provs = disk_payload["api"].get("providers")
                    if isinstance(provs, dict) and isinstance(provs.get(pid), dict):
                        provs[pid]["api_key"] = ""
                elif slot in ("vlm_override", "stt_override", "llm_override") and isinstance(disk_payload.get("api"), dict):
                    ov = disk_payload["api"].get(slot)
                    if isinstance(ov, dict):
                        ov["api_key"] = ""
                elif slot == "voice_out:fish_tts" and isinstance(disk_payload.get("voice_out"), dict):
                    disk_payload["voice_out"]["fish_tts_api_key"] = ""
            serialized = json.dumps(disk_payload, ensure_ascii=False, indent=2)

            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{self.path.stem}-",
                suffix=".tmp",
                dir=str(self.path.parent),
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(serialized)
                    fh.flush()
                    os.fsync(fh.fileno())
                for attempt in range(4):
                    try:
                        os.replace(tmp_path, self.path)
                        break
                    except PermissionError:
                        if attempt >= 3:
                            raise
                        import time
                        time.sleep(0.03)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            # 仅在落盘彻底成功后才提交内存配置与清理坏密文保护槽。
            self.config = target_cfg
            for slot in clear_set | replaced_slots:
                self._preserved_ciphertexts.pop(slot, None)
            return self.config

    def public_dump(self) -> dict[str, Any]:
        """Return config dict with all API keys masked for safe transmission to the frontend."""
        with self._lock:
            data = self.config.model_dump()
        api_sec = data.get("api")
        if isinstance(api_sec, dict):
            api_sec["api_key"] = mask_secret(str(api_sec.get("api_key") or ""))
            providers = api_sec.get("providers")
            if isinstance(providers, dict):
                for cred in providers.values():
                    if isinstance(cred, dict):
                        cred["api_key"] = mask_secret(str(cred.get("api_key") or ""))
            for ov_name in ("vlm_override", "stt_override", "llm_override"):
                ov = api_sec.get(ov_name)
                if isinstance(ov, dict):
                    ov["api_key"] = mask_secret(str(ov.get("api_key") or ""))
        vo_sec = data.get("voice_out")
        if isinstance(vo_sec, dict):
            vo_sec["fish_tts_api_key"] = mask_secret(str(vo_sec.get("fish_tts_api_key") or ""))
        return data

    def _strip_masked_keys(self, patch: dict[str, Any]) -> tuple[dict[str, Any], list[str], set[str]]:
        """按原始补丁记录清空和重填意图；不能用新旧密钥的值是否相等推断是否重填。"""
        cleaned = copy.deepcopy(patch)
        cleared: list[str] = []
        explicit: set[str] = set()

        def inspect(container: Any, slot: str, field: str = 'api_key') -> None:
            if not isinstance(container, dict) or not isinstance(value := container.get(field), str):
                return
            if is_masked_secret(value):
                del container[field]
            elif value.strip(" "):
                explicit.add(slot)
            else:
                container[field] = ''
                cleared.append(slot)

        api = cleaned.get('api')
        if isinstance(api, dict):
            inspect(api, 'api')
            providers = api.get('providers')
            if isinstance(providers, dict):
                for pid, cred in providers.items():
                    inspect(cred, f'provider:{pid}')
            for name in ('llm_override', 'vlm_override', 'stt_override'):
                inspect(api.get(name), name)
        inspect(cleaned.get('voice_out'), 'voice_out:fish_tts', 'fish_tts_api_key')
        return cleaned, cleared, explicit

    def _isolate_changed_targets(self, updated: AppConfig, cleared: list[str], explicit: set[str]) -> None:
        """跨地址只保留本次明确填写的密钥，包括值恰与旧密钥相同的情况。"""
        old = self.config
        def provider_url(cfg: AppConfig, pid: str) -> str:
            return self._resolve_provider_conn(cfg, pid)[0]

        for pid, cred in updated.api.providers.items():
            before = old.api.providers.get(pid)
            if before is None:
                continue
            moved = provider_url(old, pid) != provider_url(updated, pid)
            if pid == 'doubao_speech':
                # 语音服务对空地址使用官方预设，与通用厂商的顶层地址回填不同。
                default = PROVIDER_PRESETS[pid]['base_url']
                moved |= (before.base_url or default).rstrip('/') != (cred.base_url or default).rstrip('/')
            if not moved:
                continue
            if f'provider:{pid}' not in explicit:
                cred.api_key = ''
                cleared.append(f'provider:{pid}')
                if pid == updated.api.preset:
                    updated.api.api_key = ''
                    cleared.append('api')

        for kind in ('llm', 'vlm', 'stt'):
            slot = f'{kind}_override'
            before, after = getattr(old.api, slot), getattr(updated.api, slot)
            old_url = before.base_url or provider_url(old, getattr(old.api, f'{kind}_provider'))
            new_url = after.base_url or provider_url(updated, getattr(updated.api, f'{kind}_provider'))
            if old_url.rstrip('/') != new_url.rstrip('/') and slot not in explicit:
                after.api_key = ''
                cleared.append(slot)
        if old.voice_out.fish_tts_base_url.rstrip('/') != updated.voice_out.fish_tts_base_url.rstrip('/'):
            if 'voice_out:fish_tts' not in explicit:
                updated.voice_out.fish_tts_api_key = ''
                cleared.append('voice_out:fish_tts')
        if old.api.preset != updated.api.preset and not updated.api.api_key:
            cleared.append('api')

    def preview(self, patch: dict[str, Any]) -> 'ConfigManager':
        # 私有配置快照复用保存时的校验、掩码与镜像合并，不写磁盘或修改运行中的配置。
        with self._lock:
            view = copy.copy(self)
            view.config, _ = self._prepare_update(patch)
            return view

    def update(self, patch: dict[str, Any]) -> AppConfig:
        with self._lock:
            updated, cleared_slots = self._prepare_update(patch)
            return self.save(updated, clear_preserved_slots=cleared_slots)

    def _prepare_update(self, patch: dict[str, Any]) -> tuple[AppConfig, list[str]]:
        with self._lock:
            prev_preset = self.config.api.preset
            merged = self.config.model_dump()
            cleaned, cleared_slots, explicit = self._strip_masked_keys(patch)
            _deep_merge(merged, cleaned)
            # Keep top-level legacy api_key & active provider vault strictly synchronized
            api_patch = cleaned.get("api")
            if isinstance(api_patch, dict):
                api_merged = merged.setdefault("api", {})
                active_preset = str(api_merged.get("preset") or "deepseek")
                providers_merged = api_merged.setdefault("providers", {})
                active_cred = providers_merged.get(active_preset)
                if not isinstance(active_cred, dict):
                    default_url = str(PROVIDER_PRESETS.get(active_preset, {}).get("base_url", ""))
                    active_cred = {"base_url": default_url, "api_key": ""}
                    providers_merged[active_preset] = active_cred

                prov_patch = api_patch.get("providers")
                active_prov_patched_key = (
                    isinstance(prov_patch, dict)
                    and isinstance(prov_patch.get(active_preset), dict)
                    and "api_key" in prov_patch[active_preset]
                )
                if "api_key" in api_patch and not active_prov_patched_key:
                    # Caller explicitly updated or cleared legacy top-level api_key -> sync into active provider
                    active_cred["api_key"] = str(api_patch["api_key"] or "")
                    if "api" in explicit:
                        explicit.add(f"provider:{active_preset}")
                    if not active_cred["api_key"].strip() and f"provider:{active_preset}" not in cleared_slots:
                        cleared_slots.append(f"provider:{active_preset}")
                elif active_preset != prev_preset or active_prov_patched_key:
                    # Preset switched, vault edited, or masked top-level api_key stripped -> mirror active provider's key
                    api_merged["api_key"] = str(active_cred.get("api_key") or "")
                    if active_prov_patched_key and api_merged["api_key"] and "api" in cleared_slots:
                        # 厂商槽优先；同一请求中空的旧顶层字段不能在落盘时删掉新镜像。
                        cleared_slots.remove("api")

                if active_preset != prev_preset and "base_url" not in api_patch:
                    default_url = str(PROVIDER_PRESETS.get(active_preset, {}).get("base_url", ""))
                    api_merged["base_url"] = str(active_cred.get("base_url") or default_url)

                if f"provider:{active_preset}" in cleared_slots and not active_cred.get("api_key"):
                    api_merged["api_key"] = ""
                    cleared_slots.append("api")

            updated = AppConfig.model_validate(merged)
            self._isolate_changed_targets(updated, cleared_slots, explicit)
            return updated, cleared_slots

    def add_ocr_region(self, region: ScreenRegion) -> AppConfig:
        with self._lock:
            regions = list(self.config.screen_ocr.regions)
            regions.append(region)
            return self.update(
                {
                    "screen_ocr": {
                        "regions": [r.model_dump() for r in regions],
                        "active_region_id": region.id,
                    }
                }
            )

    def delete_ocr_region(self, region_id: str) -> AppConfig:
        with self._lock:
            regions = [r for r in self.config.screen_ocr.regions if r.id != region_id]
            active = self.config.screen_ocr.active_region_id
            if active == region_id:
                active = regions[0].id if regions else None
            return self.update(
                {
                    "screen_ocr": {
                        "regions": [r.model_dump() for r in regions],
                        "active_region_id": active,
                    }
                }
            )

    def _resolve_provider_conn(self, cfg: AppConfig, provider_id: str) -> tuple[str, str]:
        pid = (provider_id or cfg.api.preset or "deepseek").strip()
        cred = cfg.api.providers.get(pid)
        preset_url = str(PROVIDER_PRESETS.get(pid, {}).get("base_url", ""))
        url = (cred.base_url.strip() if cred and cred.base_url else "") or (
            cfg.api.base_url.strip() if pid == cfg.api.preset else ""
        ) or preset_url
        # 原始控制字符必须抵达鉴权校验，不可提前用 strip() 悄悄修剪。
        key = (cred.api_key.strip(" ") if cred else "") or (
            cfg.api.api_key.strip(" ") if pid == cfg.api.preset else ""
        )
        return url.rstrip("/"), key

    def probe_target(self, capability: str, provider: str | None = None, *,
                     base_url: str | None = None, api_key: str | None = None) -> tuple[str, str]:
        """测试请求只允许向已配置的目标地址复用该目标的密钥。"""
        with self._lock:
            cfg = self.config
        if (provider or '').strip():
            saved_url, saved_key = self._resolve_provider_conn(cfg, provider.strip())
        elif capability == 'doubao':
            saved_url, saved_key = self.resolve_doubao_speech()
        else:
            resolve = {'llm': self.resolve_llm, 'vlm': self.resolve_vlm, 'stt': self.resolve_stt}
            saved_url, saved_key = resolve[capability]()[:2]
        target = validate_api_base_url((base_url or '').strip() or saved_url).rstrip('/')
        if not target:
            raise ValueError('该厂商尚未配置 API 地址')
        key = api_key or ''
        if api_key is None or is_masked_secret(api_key):
            # 即使厂商名相同，草稿地址改变后也不能沿用原地址的凭证。
            key = saved_key if target == saved_url.rstrip('/') else ''
        key = validate_header_secret(key)
        if not key:
            raise ValueError('该目标地址尚未配置 API Key，请先填写后再测试')
        return target, key

    @staticmethod
    def _override_connection(base_url: str, base_key: str, override: ModuleApiOverride) -> tuple[str, str]:
        """覆盖地址只有与原地址一致时才能继承凭证，否则交由请求层报告缺少密钥。"""
        target = (override.base_url.strip() or base_url).rstrip('/')
        key = override.api_key.strip()
        if not key and target == base_url.rstrip('/'):
            key = base_key
        return target, key

    def resolve_llm(self) -> tuple[str, str, str]:
        with self._lock:
            cfg = self.config
        ov = cfg.api.llm_override
        if ov.enabled:
            validate_header_secret(ov.api_key)
            base_url, base_key = self._resolve_provider_conn(cfg, cfg.api.llm_provider)
            base_url, base_key = self._override_connection(base_url, base_key, ov)
            return (
                base_url,
                base_key,
                ov.model or cfg.api.llm_model,
            )
        base_url, key = self._resolve_provider_conn(cfg, cfg.api.llm_provider)
        return base_url, key, cfg.api.llm_model

    def resolve_vlm(self) -> tuple[str, str, str]:
        with self._lock:
            cfg = self.config
        ov = cfg.api.vlm_override
        if ov.enabled:
            validate_header_secret(ov.api_key)
            base_url, base_key = self._resolve_provider_conn(cfg, cfg.api.vlm_provider)
            base_url, base_key = self._override_connection(base_url, base_key, ov)
            return (
                base_url,
                base_key,
                ov.model or cfg.api.vlm_model,
            )
        base_url, key = self._resolve_provider_conn(cfg, cfg.api.vlm_provider)
        return base_url, key, cfg.api.vlm_model

    def resolve_stt(self) -> tuple[str, str, str, Literal["deepseek_asr", "doubao_asr", "chat_audio", "transcriptions"]]:
        with self._lock:
            cfg = self.config
        ov = cfg.api.stt_override
        base_url, key = self._resolve_provider_conn(cfg, cfg.api.stt_provider)
        if ov.enabled:
            validate_header_secret(ov.api_key)
            resolved_url, resolved_key = self._override_connection(base_url, key, ov)
            model = ov.model.strip() or cfg.api.stt_model
            mode = infer_override_stt_mode(
                model,
                resolved_url,
                explicit_mode=ov.stt_mode,
                default_mode=cfg.api.stt_mode,
                url_changed=(resolved_url.rstrip("/") != base_url.rstrip("/")),
            )
            return (
                resolved_url,
                resolved_key,
                model,
                mode,
            )
        mode = infer_stt_mode(
            cfg.api.stt_provider,
            cfg.api.stt_model,
            base_url,
            cfg.api.stt_mode,
        )
        return base_url, key, cfg.api.stt_model, mode

    def resolve_doubao_speech(self) -> tuple[str, str]:
        """Resolve unified (base_url, api_key) for Volcengine Doubao Speech (ASR & TTS)."""
        with self._lock:
            cfg = self.config
        cred = cfg.api.providers.get("doubao_speech")
        default_url = str(PROVIDER_PRESETS["doubao_speech"]["base_url"]).rstrip("/")
        url = (cred.base_url.strip() if cred and cred.base_url else "") or default_url
        access_key = cred.api_key if cred else ""
        return url.rstrip("/"), access_key

    def resolve_deepseek_tts(self) -> tuple[str, str]:
        """Resolve DeepSeek credentials specifically for /tools/tts even if LLM uses another provider."""
        with self._lock:
            cfg = self.config
        cred = cfg.api.providers.get("deepseek")
        if cred and cred.api_key.strip(" "):
            url = (cred.base_url.strip() or str(PROVIDER_PRESETS["deepseek"]["base_url"])).rstrip("/")
            return url, cred.api_key
        llm_url, llm_key, _ = self.resolve_llm()
        if llm_key.strip() and is_deepseek_base_url(llm_url):
            return llm_url, llm_key
        return str(PROVIDER_PRESETS["deepseek"]["base_url"]).rstrip("/"), ""

    def resolve_fish_tts(self) -> tuple[str, str]:
        """Resolve (base_url, api_key) for Fish Audio TTS."""
        with self._lock:
            vo = self.config.voice_out
        url = (vo.fish_tts_base_url or "https://api.fish.audio").strip().rstrip("/")
        return url, vo.fish_tts_api_key

    def has_any_api_key(self) -> bool:
        with self._lock:
            cfg = self.config
        if cfg.api.api_key.strip():
            return True
        if cfg.voice_out.fish_tts_api_key.strip():
            return True
        if any(c.api_key.strip() for c in cfg.api.providers.values()):
            return True
        for ov in (cfg.api.llm_override, cfg.api.vlm_override, cfg.api.stt_override):
            if ov.enabled and ov.api_key.strip():
                return True
        return False

    def get_glossary(self) -> tuple[str, str]:
        with self._lock:
            profile_id = self.config.game_profile
        prof = GAME_PROFILES.get(profile_id, GAME_PROFILES["fps_general"])
        return prof["name"], prof["glossary"]


def _check_dict_depth(obj: Any, *, depth: int, max_depth: int) -> None:
    if depth > max_depth:
        raise ValueError("配置嵌套层级过深")
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, dict):
                _check_dict_depth(v, depth=depth + 1, max_depth=max_depth)


def _deep_merge(
    base: dict[str, Any],
    patch: dict[str, Any],
    *,
    _depth: int = 0,
    max_depth: int = 8,
) -> None:
    if _depth > max_depth:
        raise ValueError("配置嵌套层级过深")
    for key, val in patch.items():
        if isinstance(val, dict):
            _check_dict_depth(val, depth=_depth + 1, max_depth=max_depth)
        if isinstance(val, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], val, _depth=_depth + 1, max_depth=max_depth)
        else:
            base[key] = val
