from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from pydantic import BaseModel, Field, field_validator

from app.security import (
    decrypt_secret_checked,
    encrypt_secret,
    is_encrypted,
    is_masked_secret,
    mask_secret,
)

ROOT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT_DIR / "data"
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
    parsed = urlparse(cleaned)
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
        "description": "一个 Key 通吃全部四大功能！deepseek-flash 负责看图 OCR 与地道翻译（晚间/周末5折），官方 /tools/asr 听懂中英语音",
        "base_url": "https://api.deepseek.com/v1",
        "llm_model": "deepseek-flash",
        "vlm_model": "deepseek-flash",
        "stt_mode": "deepseek_asr",
        "stt_model": "deepseek-asr",
        "docs_url": "https://platform.deepseek.com/",
    },
    "dashscope": {
        "name": "阿里云百炼 (DashScope)",
        "badge": "全能一站式",
        "description": "国内直连极快，一个 Key 通吃 qwen-vl-flash 低价识图、qwen-turbo 翻译与 qwen-omni-turbo 语音听译",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "llm_model": "qwen-turbo-latest",
        "vlm_model": "qwen-vl-flash",
        "stt_mode": "chat_audio",
        "stt_model": "qwen-omni-turbo",
        "docs_url": "https://bailian.console.aliyun.com/",
    },
    "siliconflow": {
        "name": "硅基流动 (SiliconFlow)",
        "badge": "语音极速省钱",
        "description": "内置 SenseVoiceSmall 超快高性价比语音识别 + Qwen 视觉与文本模型",
        "base_url": "https://api.siliconflow.cn/v1",
        "llm_model": "Qwen/Qwen2.5-7B-Instruct",
        "vlm_model": "Qwen/Qwen2.5-VL-7B-Instruct",
        "stt_mode": "transcriptions",
        "stt_model": "FunAudioLLM/SenseVoiceSmall",
        "docs_url": "https://cloud.siliconflow.cn/",
    },
    "volcengine": {
        "name": "火山方舟 (豆包 Ark)",
        "badge": "字节低延迟",
        "description": "国内极速响应，适合识图与文本翻译（语音识别可混搭硅基流动或百炼）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "llm_model": "doubao-1-5-lite-32k-250115",
        "vlm_model": "doubao-1-5-vision-lite-250115",
        "stt_mode": "transcriptions",
        "stt_model": "FunAudioLLM/SenseVoiceSmall",
        "docs_url": "https://console.volcengine.com/ark",
    },
    "custom": {
        "name": "自定义 OpenAI 兼容接口",
        "badge": "灵活中转",
        "description": "兼容 OpenAI 官方、OneAPI / NewAPI 等任意兼容中转站",
        "base_url": "https://api.openai.com/v1",
        "llm_model": "gpt-4o-mini",
        "vlm_model": "gpt-4o-mini",
        "stt_mode": "transcriptions",
        "stt_model": "whisper-1",
        "docs_url": "",
    },
}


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


class ModuleApiOverride(BaseModel):
    enabled: bool = False
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    stt_mode: Literal["", "deepseek_asr", "chat_audio", "transcriptions"] = ""

    @field_validator("base_url")
    @classmethod
    def _validate_override_base_url(cls, val: str) -> str:
        return validate_api_base_url(val)


class ApiConfig(BaseModel):
    preset: str = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    llm_model: str = "deepseek-flash"
    vlm_model: str = "deepseek-flash"
    stt_mode: Literal["deepseek_asr", "chat_audio", "transcriptions"] = "deepseek_asr"
    stt_model: str = "deepseek-asr"
    vlm_override: ModuleApiOverride = Field(default_factory=ModuleApiOverride)
    stt_override: ModuleApiOverride = Field(default_factory=ModuleApiOverride)
    llm_override: ModuleApiOverride = Field(default_factory=ModuleApiOverride)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, val: str) -> str:
        return validate_api_base_url(val)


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
    tts_engine: Literal["deepseek_tts", "edge_tts"] = "deepseek_tts"
    deepseek_tts_voice: Literal["tide", "stella"] = "tide"
    tts_voice: str = "en-US-AndrewNeural"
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
    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.load_warnings: list[str] = []
        self._preserved_ciphertexts: dict[str, str] = {}
        self.config = self._load()

    def _decrypt_raw_keys(self, raw: dict[str, Any]) -> bool:
        """Decrypt DPAPI API keys in-place; returns True if any plaintext key needs encryption migration."""
        needs_migration = False
        api_sec = raw.get("api")
        if not isinstance(api_sec, dict):
            return False

        def _handle(container: dict[str, Any], slot: str) -> None:
            nonlocal needs_migration
            val = container.get("api_key")
            if isinstance(val, str) and val.strip():
                if not is_encrypted(val):
                    needs_migration = True
                plain, ok = decrypt_secret_checked(val)
                if not ok:
                    self._preserved_ciphertexts[slot] = val
                    container["api_key"] = ""
                    self.load_warnings.append(
                        f"配置项 [{slot}] 的 API Key 密文解密失败（可能更换了 Windows 用户或重装系统），"
                        "已保留原密文未覆盖，请在「设置 → 国内大模型 API」中重新填写。"
                    )
                else:
                    self._preserved_ciphertexts.pop(slot, None)
                    container["api_key"] = plain

        _handle(api_sec, "api")
        for ov_name in ("vlm_override", "stt_override", "llm_override"):
            ov = api_sec.get(ov_name)
            if isinstance(ov, dict):
                _handle(ov, ov_name)
        return needs_migration

    def _encrypt_dump_keys(self, data: dict[str, Any]) -> dict[str, Any]:
        api_sec = data.get("api")
        if isinstance(api_sec, dict):
            def _handle(container: dict[str, Any], slot: str) -> None:
                val = container.get("api_key")
                if isinstance(val, str) and val.strip():
                    container["api_key"] = encrypt_secret(val)
                    self._preserved_ciphertexts.pop(slot, None)
                elif slot in self._preserved_ciphertexts:
                    container["api_key"] = self._preserved_ciphertexts[slot]

            _handle(api_sec, "api")
            for ov_name in ("vlm_override", "stt_override", "llm_override"):
                ov = api_sec.get(ov_name)
                if isinstance(ov, dict):
                    _handle(ov, ov_name)
        return data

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

    def _load(self) -> AppConfig:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    needs_migration = self._decrypt_raw_keys(raw)
                    cfg = AppConfig.model_validate(raw)
                    if needs_migration:
                        self.save(cfg)
                    return cfg
                except Exception as exc:
                    self._backup_corrupted_file(exc)
            cfg = AppConfig()
            self.save(cfg)
            return cfg

    def save(self, cfg: AppConfig | None = None) -> AppConfig:
        with self._lock:
            if cfg is not None:
                self.config = cfg
            self.path.parent.mkdir(parents=True, exist_ok=True)
            disk_payload = self._encrypt_dump_keys(self.config.model_dump())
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
                os.replace(tmp_path, self.path)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return self.config

    def public_dump(self) -> dict[str, Any]:
        """Return config dict with all API keys masked for safe transmission to the frontend."""
        with self._lock:
            data = self.config.model_dump()
        api_sec = data.get("api")
        if isinstance(api_sec, dict):
            api_sec["api_key"] = mask_secret(str(api_sec.get("api_key") or ""))
            for ov_name in ("vlm_override", "stt_override", "llm_override"):
                ov = api_sec.get(ov_name)
                if isinstance(ov, dict):
                    ov["api_key"] = mask_secret(str(ov.get("api_key") or ""))
        return data

    def _strip_masked_keys(self, patch: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Remove masked API key placeholders from patch without side effects; returns (cleaned, cleared_slots)."""
        cleaned = copy.deepcopy(patch)
        cleared_slots: list[str] = []
        api_sec = cleaned.get("api")
        if isinstance(api_sec, dict):
            if "api_key" in api_sec:
                val = api_sec["api_key"]
                if isinstance(val, str) and is_masked_secret(val):
                    del api_sec["api_key"]
                elif isinstance(val, str) and not val.strip():
                    cleared_slots.append("api")
            for ov_name in ("vlm_override", "stt_override", "llm_override"):
                ov = api_sec.get(ov_name)
                if isinstance(ov, dict) and "api_key" in ov:
                    val = ov["api_key"]
                    if isinstance(val, str) and is_masked_secret(val):
                        del ov["api_key"]
                    elif isinstance(val, str) and not val.strip():
                        cleared_slots.append(ov_name)
        return cleaned, cleared_slots

    def update(self, patch: dict[str, Any]) -> AppConfig:
        with self._lock:
            merged = self.config.model_dump()
            cleaned, cleared_slots = self._strip_masked_keys(patch)
            _deep_merge(merged, cleaned)
            updated = AppConfig.model_validate(merged)
            for slot in cleared_slots:
                self._preserved_ciphertexts.pop(slot, None)
            return self.save(updated)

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

    def resolve_llm(self) -> tuple[str, str, str]:
        with self._lock:
            cfg = self.config
        ov = cfg.api.llm_override
        if ov.enabled:
            return (
                (ov.base_url or cfg.api.base_url).rstrip("/"),
                ov.api_key or cfg.api.api_key,
                ov.model or cfg.api.llm_model,
            )
        return (
            cfg.api.base_url.rstrip("/"),
            cfg.api.api_key,
            cfg.api.llm_model,
        )

    def resolve_vlm(self) -> tuple[str, str, str]:
        with self._lock:
            cfg = self.config
        ov = cfg.api.vlm_override
        if ov.enabled:
            return (
                (ov.base_url or cfg.api.base_url).rstrip("/"),
                ov.api_key or cfg.api.api_key,
                ov.model or cfg.api.vlm_model,
            )
        return (
            cfg.api.base_url.rstrip("/"),
            cfg.api.api_key,
            cfg.api.vlm_model,
        )

    def resolve_stt(self) -> tuple[str, str, str, Literal["deepseek_asr", "chat_audio", "transcriptions"]]:
        with self._lock:
            cfg = self.config
        ov = cfg.api.stt_override
        if ov.enabled:
            resolved_url = (ov.base_url or cfg.api.base_url).rstrip("/")
            if ov.stt_mode:
                mode = ov.stt_mode
            elif cfg.api.stt_mode == "deepseek_asr" and not is_deepseek_base_url(resolved_url):
                mode = "transcriptions"
            else:
                mode = cfg.api.stt_mode
            return (
                resolved_url,
                ov.api_key or cfg.api.api_key,
                ov.model or cfg.api.stt_model,
                mode,
            )
        return (
            cfg.api.base_url.rstrip("/"),
            cfg.api.api_key,
            cfg.api.stt_model,
            cfg.api.stt_mode,
        )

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
