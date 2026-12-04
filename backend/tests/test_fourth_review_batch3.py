"""第四轮审查批次 3（多厂商 STT/TTS/LLM/TextTrans 契约统一与设置页草稿）回归测试。"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import numpy as np
import pytest

from app.config import ConfigManager, infer_override_stt_mode, infer_stt_mode
from app.providers.llm import LlmClient
from app.providers.stt import _DOUBAO_SAUC_DEFAULT, SttClient, _make_test_wav_bytes
from app.providers.tts import TtsClient
from app.services.text_trans import TextTransService
from app.ws_hub import WsHub


def _build_mgr(tmp_path: Path) -> ConfigManager:
    mgr = ConfigManager(tmp_path / "config.json")
    mgr.update(
        {
            "target_language": "en",
            "api": {
                "preset": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "FAKE_DS_KEY",
                "llm_provider": "deepseek",
                "llm_model": "deepseek-chat",
                "vlm_provider": "siliconflow",
                "vlm_model": "Qwen/Qwen2.5-VL-72B-Instruct",
                "stt_provider": "deepseek",
                "stt_model": "deepseek-asr",
                "stt_mode": "deepseek_asr",
                "providers": {
                    "deepseek": {
                        "base_url": "https://api.deepseek.com/v1",
                        "api_key": "FAKE_DS_KEY",
                    },
                    "siliconflow": {
                        "base_url": "https://api.siliconflow.cn/v1",
                        "api_key": "FAKE_SF_KEY",
                    },
                    "doubao_speech": {
                        "base_url": "https://openspeech.bytedance.com",
                        "api_key": "FAKE_DB_KEY",
                    },
                },
            },
        }
    )
    return mgr


def test_infer_stt_mode_and_override_consistency(tmp_path: Path) -> None:
    # DeepSeek 自定义中转地址不得短路为官方 deepseek_asr 私有端点
    assert infer_stt_mode("deepseek", "whisper-1", base_url="https://proxy.example.com/v1") == "transcriptions"
    assert infer_stt_mode("deepseek", "deepseek-asr", base_url="https://api.deepseek.com/v1") == "deepseek_asr"
    assert infer_override_stt_mode(
        "whisper-large-v3",
        "https://proxy.example.com/v1",
        default_mode="deepseek_asr",
        url_changed=True,
    ) == "transcriptions"

    mgr = _build_mgr(tmp_path)
    mgr.update(
        {
            "api": {
                "stt_provider": "siliconflow",
                "stt_model": "FunAudioLLM/SenseVoiceSmall",
                "stt_mode": "transcriptions",
                "stt_override": {
                    "enabled": True,
                    "base_url": "https://relay.example.com/v1",
                    "api_key": "FAKE_RELAY",
                    "model": "qwen-omni-turbo",
                    "stt_mode": "",
                },
            }
        }
    )
    url, key, model, mode = mgr.resolve_stt()
    assert url == "https://relay.example.com/v1"
    assert key == "FAKE_RELAY"
    assert model == "qwen-omni-turbo"
    assert mode == "chat_audio"

    stt = SttClient(mgr, LlmClient(mgr))
    cur_model, cur_mode = stt._current_test_settings(
        base_url="https://other.example.com/v1",
        model="whisper-1",
        stt_mode="",
    )
    assert cur_model == "whisper-1"
    assert cur_mode == "transcriptions"


def test_stt_test_connection_guards_and_doubao_fallback(tmp_path: Path, monkeypatch) -> None:
    mgr = _build_mgr(tmp_path)
    stt = SttClient(mgr, LlmClient(mgr))

    # 不支持 STT 且未传自定义模型 ID 时应显式拒绝
    with pytest.raises(ValueError, match="不支持语音识别"):
        asyncio.run(stt.test_connection(provider="volcengine", api_key="FAKE_ARK"))

    # provider=None 且指定 stt_mode="doubao_asr"，当前模型非 volc.* 时自动回落豆包 SAUC 模型
    captured: dict[str, object] = {}

    async def fake_doubao_test(wav: bytes, *, model: str, **kwargs):
        captured["model"] = model
        captured["kwargs"] = kwargs
        return "测试通过", 12, model

    monkeypatch.setattr(stt, "_test_doubao_connection", fake_doubao_test)
    res = asyncio.run(stt.test_connection(provider=None, stt_mode="doubao_asr"))
    assert res["ok"] is True
    assert captured["model"] == _DOUBAO_SAUC_DEFAULT


def test_stt_sauc_retry_rotates_request_id_and_keeps_single_cjk(tmp_path: Path, monkeypatch) -> None:
    mgr = _build_mgr(tmp_path)
    stt = SttClient(mgr, LlmClient(mgr))
    req_ids: list[str] = []

    class _FailFirstCtx:
        async def __aenter__(self):
            raise OSError("temporary reset")

        async def __aexit__(self, *args):
            return False

    # 构造一帧合法 SAUC server response: ver=1,header=1(4B),msg_type=9(full server resp),flags=3(pos_seq+is_last),serial=1,comp=0
    body = json.dumps({"result": {"text": "中"}}).encode("utf-8")
    server_frame = bytes([0x11, 0x93, 0x10, 0x00]) + (2).to_bytes(4, "big") + len(body).to_bytes(4, "big") + body

    class _FakeWs:
        def __init__(self) -> None:
            self.sent_count = 0

        async def send(self, _data: bytes) -> None:
            self.sent_count += 1

        async def recv(self) -> bytes:
            if self.sent_count <= 1:
                return bytes([0x11, 0x90, 0x10, 0x00]) + (0).to_bytes(4, "big") + (2).to_bytes(4, "big") + b"{}"
            return server_frame

        def __aiter__(self):
            return self

        async def __anext__(self) -> bytes:
            if self.sent_count >= 2:
                self.sent_count = -1
                return server_frame
            raise StopAsyncIteration

    class _SuccessCtx:
        async def __aenter__(self):
            return _FakeWs()

        async def __aexit__(self, *args):
            return False

    calls = 0

    def fake_ws_connect(_url: str, headers: dict[str, str], **_kwargs):
        nonlocal calls
        calls += 1
        req_ids.append(headers["X-Api-Request-Id"])
        return _FailFirstCtx() if calls == 1 else _SuccessCtx()

    monkeypatch.setattr("app.providers.stt._ws_connect", fake_ws_connect)
    wav = _make_test_wav_bytes()
    text, _ms, _res = asyncio.run(
        stt._transcribe_doubao_sauc_nostream(
            wav,
            _DOUBAO_SAUC_DEFAULT,
            base_url="https://openspeech.bytedance.com",
            token="FAKE_DB_KEY",
        )
    )
    assert text == "中"
    assert len(req_ids) == 2 and req_ids[0] != req_ids[1]

    # 单汉字报点在 speech_to_translated 中不应被 <2 长度过滤丢弃
    llm = LlmClient(mgr)
    llm.translate_zh_to_target = AsyncMock(
        return_value={"target_text": "Mid!", "latency_ms": 5, "model": "deepseek-chat"}
    )
    stt2 = SttClient(mgr, llm)
    stt2.transcribe_only = AsyncMock(return_value=("中", 10, "deepseek-asr"))
    out = asyncio.run(stt2.speech_to_translated(wav, direction="zh_to_en"))
    assert out["empty"] is False
    assert out["original"] == "中"
    assert out["translated"] == "Mid!"


def test_tts_doubao_v2_and_deepseek_overrides(tmp_path: Path, monkeypatch) -> None:
    mgr = _build_mgr(tmp_path)
    tts = TtsClient(mgr)

    # 豆包 V2 兼容字符串 code == "20000000" 终止分片，并捕获损坏 base64 分片
    import base64

    fake_client = SimpleNamespace()
    monkeypatch.setattr("app.providers.tts.get_http_client", lambda: fake_client)

    wav_b64 = base64.b64encode(_make_test_wav_bytes()).decode("ascii")
    stream_ok = "\n".join(
        [
            json.dumps({"code": 0, "data": wav_b64}),
            json.dumps({"code": "20000000"}),
        ]
    )
    fake_client.post = AsyncMock(
        return_value=httpx.Response(
            200,
            text=stream_ok,
            request=httpx.Request("POST", "https://openspeech.bytedance.com/api/v1/tts"),
        )
    )
    v2_audio, v2_sr = asyncio.run(
        tts._synthesize_doubao_v2(
            "hi",
            "FAKE_TOKEN",
            "BV001",
        )
    )
    assert len(v2_audio) > 0 and v2_sr > 0

    fake_client.post = AsyncMock(
        return_value=httpx.Response(
            200,
            json={"code": 0, "data": "abc"},
            request=httpx.Request("POST", "https://openspeech.bytedance.com/api/v1/tts"),
        )
    )
    with pytest.raises(RuntimeError, match="音频解码失败"):
        asyncio.run(
            tts._synthesize_doubao_v2(
                "hi",
                "FAKE_TOKEN",
                "BV001",
            )
        )

    # DeepSeek TTS 草稿凭据跨 URL 隔离（改了非官方/不同域名时不复用已保存 Key）
    mgr.update({"voice_out": {"tts_engine": "deepseek_tts"}})
    isolated_url, isolated_key = tts._deepseek_tts_credentials(
        {"deepseek_tts_base_url": "https://other.deepseek.com/v1"},
        True,
    )
    assert isolated_url == "https://other.deepseek.com/v1"
    assert isolated_key == ""
    with pytest.raises(RuntimeError, match="DeepSeek"):
        asyncio.run(
            tts.synthesize_pcm(
                "Contact front!",
                tts_engine="deepseek_tts",
                strict_engine=True,
                deepseek_overrides={"deepseek_tts_base_url": "https://other.deepseek.com/v1"},
            )
        )

    # DeepSeek 同源/显式 Key 可穿透至合成
    ds_synth = AsyncMock(return_value=(np.ones((64, 1), dtype=np.float32), 24000))
    monkeypatch.setattr(tts, "_synthesize_deepseek", ds_synth)
    pcm, sr, _ms = asyncio.run(
        tts.synthesize_pcm(
            "Contact front!",
            tts_engine="deepseek_tts",
            strict_engine=True,
            deepseek_overrides={
                "deepseek_tts_base_url": "https://api.deepseek.com/v1",
                "deepseek_tts_api_key": "FAKE_DRAFT_DS",
            },
        )
    )
    assert sr == 24000 and len(pcm) == 64
    assert ds_synth.await_args.kwargs["api_key"] == "FAKE_DRAFT_DS"
    assert ds_synth.await_args.kwargs["base_url"] == "https://api.deepseek.com/v1"


def test_tts_edge_fallback_hits_edge_cache(tmp_path: Path, monkeypatch) -> None:
    mgr = _build_mgr(tmp_path)
    mgr.update(
        {
            "api": {"providers": {"doubao_speech": {"api_key": "FAKE_DB"}}},
            "voice_out": {"tts_engine": "doubao_tts"},
        }
    )
    tts = TtsClient(mgr)
    cached_pcm = np.ones((80, 1), dtype=np.float32)

    vo = mgr.config.voice_out
    edge_voice = vo.tts_voice
    edge_key = ("Need smoke", "edge_tts", edge_voice, vo.tts_rate, vo.tts_pitch, "en")
    tts._cache_put(edge_key, cached_pcm, 24000)

    monkeypatch.setattr(tts, "_synthesize_doubao", AsyncMock(side_effect=RuntimeError("doubao down")))
    edge_spy = AsyncMock(side_effect=KeyboardInterrupt("命中 edge_cache_key 后不应再次联网请求 Edge-TTS"))
    monkeypatch.setattr(tts, "_synthesize_edge", edge_spy)

    audio, sr, ms = asyncio.run(tts.synthesize_pcm("Need smoke", strict_engine=False))
    assert ms == 0 and sr == 24000 and np.array_equal(audio, cached_pcm)
    edge_spy.assert_not_awaited()


def test_llm_cross_origin_vlm_prompt_and_text_trans_guards(tmp_path: Path, monkeypatch) -> None:
    mgr = _build_mgr(tmp_path)
    mgr.update({"api": {"stt_provider": "siliconflow", "stt_model": "qwen-omni-turbo", "stt_mode": "chat_audio"}})
    llm = LlmClient(mgr)

    # audio_chat_translate 更换 base_url_override 且未传新 Key 时不得复用 def_key，且应阻断发往第三方主机
    post_spy = AsyncMock(side_effect=AssertionError("缺少新地址密钥时不应复用旧 Key 发请求"))
    monkeypatch.setattr("app.providers.llm.get_http_client", lambda: SimpleNamespace(post=post_spy, get=AsyncMock()))
    with pytest.raises(Exception):
        asyncio.run(
            llm.audio_chat_translate(
                _make_test_wav_bytes(),
                base_url_override="https://evil-relay.example.com/v1",
            )
        )
    post_spy.assert_not_awaited()

    # list_models(..., capability="vlm") 应按 vlm 能力探活并标注 vlm capability
    get_mock = AsyncMock(
        return_value=httpx.Response(
            200,
            json={"data": [{"id": "Qwen/Qwen2.5-VL-72B-Instruct"}, {"id": "Qwen/Qwen2.5-7B-Instruct"}]},
            request=httpx.Request("GET", "https://api.siliconflow.cn/v1/models"),
        )
    )
    monkeypatch.setattr("app.providers.llm.get_http_client", lambda: SimpleNamespace(get=get_mock, post=post_spy))
    models_res = asyncio.run(llm.list_models(provider="siliconflow", capability="vlm"))
    by_id = {item["id"]: item["capabilities"] for item in models_res["model_items"]}
    assert "vlm" in by_id["Qwen/Qwen2.5-VL-72B-Instruct"]

    # 翻译 Prompt 应包含 <source_text> 数据隔离边界
    captured_msgs: list[dict] = []

    async def fake_post(_url: str, *, json: dict, **_kwargs):
        captured_msgs.extend(json.get("messages", []))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "中门有人"}}]},
            request=httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions"),
        )

    monkeypatch.setattr("app.providers.llm.get_http_client", lambda: SimpleNamespace(post=fake_post))
    asyncio.run(llm.translate_en_to_zh("Enemy mid"))
    assert any("<source_text>" in str(m.get("content", "")) for m in captured_msgs)

    # TextTransService：空译文不覆盖剪贴板，超 4000 字符抛出 ValueError
    svc = TextTransService(llm, WsHub())
    with pytest.raises(ValueError, match="4000"):
        asyncio.run(svc.translate_zh_to_target("测" * 4001))

    copy_mock = Mock()
    monkeypatch.setattr("app.services.text_trans.pyperclip.paste", lambda: "One B")
    monkeypatch.setattr("app.services.text_trans.pyperclip.copy", copy_mock)
    llm.translate_en_to_zh = AsyncMock(
        return_value={"en": "One B", "zh": "   ", "latency_ms": 4, "model": "deepseek-chat"}
    )
    item = asyncio.run(svc.translate_clipboard())
    assert item["copied"] is False
    copy_mock.assert_not_called()


def test_settings_modal_batch3_draft_contracts(tmp_path: Path) -> None:
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    if not shutil.which("node") or not (frontend / "node_modules/typescript").exists():
        if os.environ.get("CI"):
            pytest.fail("CI 环境必须安装 Node 和前端依赖以运行设置页载荷回归")
        pytest.skip("设置页载荷检查需要 Node 和已安装的前端依赖")

    mgr = _build_mgr(tmp_path)
    config = mgr.public_dump()

    # 用例 1：常规豆包切换 base_url 时不得沿用旧地址密钥，且 TTS 草稿从 providers.doubao_speech 透传
    draft_doubao = copy.deepcopy(config)
    draft_doubao["api"]["stt_provider"] = "doubao_speech"
    draft_doubao["api"]["stt_override"]["enabled"] = False
    draft_doubao["api"]["providers"]["doubao_speech"]["base_url"] = "https://draft-db.example.com"
    draft_doubao["api"]["providers"]["doubao_speech"]["api_key"] = "FAKE_DRAFT_DB"
    res1 = subprocess.run(
        ["node", "tests/captureSettingsDraft.cjs"],
        cwd=frontend,
        check=True,
        input=json.dumps({"config": config, "draft": draft_doubao}),
        capture_output=True,
        encoding="utf-8",
    )
    body1 = json.loads(res1.stdout)
    assert mgr.preview(body1["stt"]["override_draft"]).resolve_doubao_speech() == (
        "https://draft-db.example.com",
        "FAKE_DRAFT_DB",
    )
    assert body1["tts"]["doubao_tts_base_url"] == "https://draft-db.example.com"
    assert body1["tts"]["doubao_tts_access_key"] == "FAKE_DRAFT_DB"

    # 若仅换地址未填新 Key（保持脱敏），隔离策略应清空沿用的旧密钥
    draft_doubao_retarget = copy.deepcopy(config)
    draft_doubao_retarget["api"]["stt_provider"] = "doubao_speech"
    draft_doubao_retarget["api"]["stt_override"]["enabled"] = False
    draft_doubao_retarget["api"]["providers"]["doubao_speech"]["base_url"] = "https://draft-db.example.com"
    res1_retarget = subprocess.run(
        ["node", "tests/captureSettingsDraft.cjs"],
        cwd=frontend,
        check=True,
        input=json.dumps({"config": config, "draft": draft_doubao_retarget}),
        capture_output=True,
        encoding="utf-8",
    )
    body1_retarget = json.loads(res1_retarget.stdout)
    assert mgr.preview(body1_retarget["stt"]["override_draft"]).resolve_doubao_speech() == (
        "https://draft-db.example.com",
        "",
    )

    # 用例 2：DeepSeek 自定义非官方中转 URL 的 STT 草稿不得强制走 deepseek_asr，且 TTS 透传 DeepSeek 草稿凭据
    draft_ds = copy.deepcopy(config)
    draft_ds["api"]["stt_provider"] = "deepseek"
    draft_ds["api"]["stt_model"] = "whisper-1"
    draft_ds["api"]["stt_override"]["enabled"] = False
    draft_ds["api"]["providers"]["deepseek"]["base_url"] = "https://relay.example.com/v1"
    draft_ds["api"]["providers"]["deepseek"]["api_key"] = "FAKE_RELAY_KEY"
    res2 = subprocess.run(
        ["node", "tests/captureSettingsDraft.cjs"],
        cwd=frontend,
        check=True,
        input=json.dumps({"config": config, "draft": draft_ds}),
        capture_output=True,
        encoding="utf-8",
    )
    body2 = json.loads(res2.stdout)
    assert mgr.preview(body2['stt']['override_draft']).resolve_stt()[3] == 'transcriptions'
    assert body2["tts"]["deepseek_tts_base_url"] == "https://relay.example.com/v1"
    assert body2["tts"]["deepseek_tts_api_key"] == "FAKE_RELAY_KEY"
