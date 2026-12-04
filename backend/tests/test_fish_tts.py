"""Fish Audio TTS (`s3-pro-free`) 配置、凭据隔离与合成回归测试。"""

from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from app.config import FISH_TTS_MODELS, FISH_TTS_VOICES_EN, FISH_TTS_VOICES_RU, PROVIDER_PRESETS, ConfigManager
import app.providers.tts as tts_mod
from app.providers.tts import TtsClient, _normalize_fish_tts_endpoint
from app.security import DPAPI_PREFIX, is_masked_secret
from app.services.voice_out import VoiceOutService
from app.ws_hub import WsHub


def _make_wav_bytes(samples: int = 160, sr: int = 24000) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, np.zeros((samples, 1), dtype=np.float32), sr, format="WAV")
    return buf.getvalue()


def test_fish_tts_config_defaults_not_in_provider_presets_and_secret_protection(tmp_path: Path) -> None:
    # 厂商预设与密钥池不得加入 Fish Audio，只存在于语音合成页。
    assert "fish" not in PROVIDER_PRESETS
    assert "fish_audio" not in PROVIDER_PRESETS
    assert "fish_tts" not in PROVIDER_PRESETS
    assert [item["id"] for item in FISH_TTS_MODELS] == ["s3-pro-free"]
    assert FISH_TTS_VOICES_EN[0]["id"] == "" and len(FISH_TTS_VOICES_EN) >= 5
    assert FISH_TTS_VOICES_RU[0]["id"] == "" and len(FISH_TTS_VOICES_RU) >= 5
    assert all(len(v["id"]) == 32 for v in FISH_TTS_VOICES_EN[1:] + FISH_TTS_VOICES_RU[1:])

    cfg_path = tmp_path / "config.json"
    mgr = ConfigManager(path=cfg_path)
    vo = mgr.config.voice_out
    assert vo.fish_tts_base_url == "https://api.fish.audio"
    assert vo.fish_tts_model == "s3-pro-free"
    assert vo.fish_tts_speed == 1.0
    assert vo.fish_tts_volume == 0
    assert vo.fish_tts_temperature == 0.7
    assert vo.fish_tts_top_p == 0.7
    assert vo.fish_tts_latency == "balanced"
    assert vo.fish_tts_chunk_length == 200
    assert vo.fish_tts_normalize is True
    assert vo.fish_tts_mp3_bitrate == 128

    mgr.update(
        {
            "voice_out": {
                "tts_engine": "fish_tts",
                "fish_tts_api_key": "fish_secret_key_12345678",
                "fish_tts_model": "s3-pro-free",
                "fish_tts_reference_id": "ref_en_001",
                "fish_tts_reference_id_ru": "ref_ru_002",
                "fish_tts_emotion": "[urgent]",
                "fish_tts_speed": 1.25,
                "fish_tts_volume": 4,
                "fish_tts_temperature": 0.45,
                "fish_tts_top_p": 0.85,
                "fish_tts_latency": "normal",
                "fish_tts_chunk_length": 240,
                "fish_tts_normalize": False,
                "fish_tts_mp3_bitrate": 192,
            }
        }
    )
    assert mgr.has_any_api_key() is True

    # 磁盘落盘走 DPAPI 加密（Windows）且 public_dump() 严格脱敏。
    raw_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
    if sys.platform == "win32":
        assert raw_disk["voice_out"]["fish_tts_api_key"].startswith(DPAPI_PREFIX)
    pub = mgr.public_dump()
    assert is_masked_secret(pub["voice_out"]["fish_tts_api_key"])
    assert "fish_secret_key_12345678" not in pub["voice_out"]["fish_tts_api_key"]

    # 发送脱敏占位符不应覆盖已保存密钥；显式空字符串可清空密钥。
    mgr.update({"voice_out": {"fish_tts_api_key": pub["voice_out"]["fish_tts_api_key"], "fish_tts_volume": 2}})
    assert mgr.resolve_fish_tts() == ("https://api.fish.audio", "fish_secret_key_12345678")
    mgr.update({"voice_out": {"fish_tts_api_key": ""}})
    assert mgr.resolve_fish_tts() == ("https://api.fish.audio", "")

    # 损坏密文在重加载后保留，且其他字段保存不得覆写磁盘坏密文。
    broken_cipher = DPAPI_PREFIX + "QUJDREVGRw=="
    raw_disk["voice_out"]["fish_tts_api_key"] = broken_cipher
    cfg_path.write_text(json.dumps(raw_disk), encoding="utf-8")
    mgr2 = ConfigManager(path=cfg_path)
    assert "voice_out:fish_tts" in mgr2._preserved_ciphertexts
    mgr2.update({"voice_out": {"fish_tts_volume": -3}})
    assert json.loads(cfg_path.read_text(encoding="utf-8"))["voice_out"]["fish_tts_api_key"] == broken_cipher


def test_fish_tts_endpoint_payload_headers_and_cross_url_isolation(tmp_path: Path, monkeypatch) -> None:
    assert _normalize_fish_tts_endpoint("https://api.fish.audio") == "https://api.fish.audio/v1/tts"
    assert _normalize_fish_tts_endpoint("https://proxy.example/v1/") == "https://proxy.example/v1/tts"
    assert _normalize_fish_tts_endpoint("https://proxy.example/v1/tts") == "https://proxy.example/v1/tts"

    mgr = ConfigManager(path=tmp_path / "config.json")
    mgr.update(
        {
            "target_language": "en",
            "voice_out": {
                "tts_engine": "fish_tts",
                "fish_tts_base_url": "https://api.fish.audio",
                "fish_tts_api_key": "fish_saved_secret_9999",
                "fish_tts_model": "s3-pro-free",
                "fish_tts_reference_id": "voice_en_123",
                "fish_tts_reference_id_ru": "",
                "fish_tts_emotion": "[urgent]",
                "fish_tts_speed": 1.15,
                "fish_tts_volume": -5,
                "fish_tts_temperature": 0.55,
                "fish_tts_top_p": 0.8,
                "fish_tts_latency": "balanced",
                "fish_tts_chunk_length": 180,
                "fish_tts_normalize": False,
                "fish_tts_mp3_bitrate": 192,
            },
        }
    )
    tts = TtsClient(mgr)
    wav_bytes = _make_wav_bytes()
    sent: list[dict[str, Any]] = []

    class FakeResp:
        def __init__(self, status_code: int, content: bytes, text: str = "") -> None:
            self.status_code = status_code
            self.content = content
            self.text = text

    class FakeClient:
        async def post(self, url: str, headers=None, json=None, timeout=25.0):
            sent.append({"url": url, "headers": dict(headers or {}), "json": dict(json or {})})
            return FakeResp(200, wav_bytes)

    monkeypatch.setattr(tts_mod, "get_http_client", lambda: FakeClient())

    # 1. 英语正常合成与完整参数校验
    _, sr, _ = asyncio.run(tts.synthesize_pcm("Push B site!"))
    assert sr == 24000
    assert len(sent) == 1
    req = sent[-1]
    assert req["url"] == "https://api.fish.audio/v1/tts"
    assert req["headers"]["Authorization"] == "Bearer fish_saved_secret_9999"
    assert req["headers"]["model"] == "s3-pro-free"
    assert req["json"] == {
        "text": "[urgent] Push B site!",
        "reference_id": "voice_en_123",
        "format": "mp3",
        "mp3_bitrate": 192,
        "normalize": False,
        "chunk_length": 180,
        "latency": "balanced",
        "temperature": 0.55,
        "top_p": 0.8,
        "prosody": {"speed": 1.15, "volume": -5},
    }

    # 2. 再次播报同一句命中本地缓存（不发 HTTP 请求）
    _, _, cached_ms = asyncio.run(tts.synthesize_pcm("Push B site!"))
    assert cached_ms == 0
    assert len(sent) == 1

    # 3. 俄语留空 fish_tts_reference_id_ru 时回退英语 reference_id；全空时不发送 reference_id 键
    _, _, _ = asyncio.run(
        tts.synthesize_pcm(
            "Враг справа!",
            lang="ru",
            strict_engine=True,
        )
    )
    assert sent[-1]["json"]["reference_id"] == "voice_en_123"

    _, _, _ = asyncio.run(
        tts.synthesize_pcm(
            "Hold position",
            fish_overrides={"fish_tts_reference_id": "", "fish_tts_emotion": ""},
            strict_engine=True,
        )
    )
    assert "reference_id" not in sent[-1]["json"]
    assert sent[-1]["json"]["text"] == "Hold position"

    # 4. 更换 base_url 且提供脱敏/空密钥时，禁止将旧官方密钥发送至新地址
    with pytest.raises(RuntimeError, match="API Key"):
        asyncio.run(
            tts.synthesize_pcm(
                "Cross host check",
                fish_overrides={
                    "fish_tts_base_url": "https://other.proxy.example",
                    "fish_tts_api_key": "fish****9999",
                },
                strict_engine=True,
            )
        )


def test_fish_tts_voice_out_passthrough_error_redaction_and_edge_fallback(tmp_path: Path, monkeypatch) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    mgr.update(
        {
            "voice_out": {
                "tts_engine": "fish_tts",
                "fish_tts_api_key": "fish_key_secret_abcd",
                "fish_tts_model": "s3-pro-free",
            }
        }
    )
    tts = TtsClient(mgr)
    hub = WsHub()
    vo = VoiceOutService(mgr, None, tts, hub)  # type: ignore[arg-type]
    monkeypatch.setattr(vo, "_play_to_targets", lambda *a, **kw: None)

    captured_payloads: list[dict[str, Any]] = []
    wav_bytes = _make_wav_bytes()

    class FakeErrOrOkResp:
        def __init__(self, status: int, content: bytes = b"", text: str = "") -> None:
            self.status_code = status
            self.content = content
            self.text = text

    mode = {"fail": False}

    class FakeClient:
        async def post(self, url: str, headers=None, json=None, timeout=25.0):
            captured_payloads.append({"headers": dict(headers or {}), "json": dict(json or {})})
            if mode["fail"]:
                return FakeErrOrOkResp(401, text='{"error":"invalid api_key=fish_key_secret_abcd"}')
            return FakeErrOrOkResp(200, content=wav_bytes)

    monkeypatch.setattr(tts_mod, "get_http_client", lambda: FakeClient())

    # 1. VoiceOutService 试听覆盖透传所有 fish_tts_* 控制参数
    asyncio.run(
        vo.speak_target_direct(
            "Check flank!",
            zh_text="试听",
            source="preview",
            tts_overrides={
                "tts_engine": "fish_tts",
                "fish_tts_model": "s3-pro-free",
                "fish_tts_reference_id": "custom_ref_777",
                "fish_tts_emotion": "[calm]",
                "fish_tts_speed": 1.35,
                "fish_tts_volume": 6,
                "fish_tts_temperature": 0.4,
                "fish_tts_top_p": 0.65,
                "fish_tts_latency": "normal",
                "fish_tts_chunk_length": 260,
                "fish_tts_normalize": False,
                "fish_tts_mp3_bitrate": 64,
            },
        )
    )
    last = captured_payloads[-1]
    assert last["headers"]["model"] == "s3-pro-free"
    assert last["json"]["reference_id"] == "custom_ref_777"
    assert last["json"]["text"] == "[calm] Check flank!"
    assert last["json"]["prosody"] == {"speed": 1.35, "volume": 6}
    assert last["json"]["temperature"] == 0.4
    assert last["json"]["top_p"] == 0.65
    assert last["json"]["latency"] == "normal"
    assert last["json"]["chunk_length"] == 260
    assert last["json"]["normalize"] is False
    assert last["json"]["mp3_bitrate"] == 64

    # 2. 严格试听错误须直接报错且脱敏敏感信息；正式播报则平滑降级到 Edge-TTS
    mode["fail"] = True
    with pytest.raises(RuntimeError) as exc_info:
        asyncio.run(tts.synthesize_pcm("Strict preview", strict_engine=True))
    err_msg = str(exc_info.value)
    assert "Fish Audio TTS 失败 (401)" in err_msg
    assert "fish_key_secret_abcd" not in err_msg

    async def fake_edge(text: str, voice: str, rate: str, pitch: str):
        return np.zeros((160, 1), dtype=np.float32), 24000

    monkeypatch.setattr(tts, "_synthesize_edge", fake_edge)
    audio, sr, _ = asyncio.run(tts.synthesize_pcm("Fallback test", strict_engine=False))
    assert sr == 24000
    assert audio.shape[0] == 160
