from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from app.config import ConfigManager, ScreenRegion, _deep_merge, is_deepseek_base_url, validate_api_base_url
from app.logger import AppLogger
from app.providers.llm import LlmClient
from app.providers.tts import TtsClient
from app.security import (
    DPAPI_PREFIX,
    decrypt_secret_checked,
    encrypt_secret,
    get_session_token,
    is_masked_secret,
    mask_secret,
    redact_secrets,
    set_desktop_private_auth,
)
from app.services.hotkeys import HotkeyService, normalize_hotkey
from app.services.key_sender import KEYEVENTF_EXTENDEDKEY, KEYEVENTF_SCANCODE, _build_key_flags, release_all_held_keys
from app.services.screen_ocr import ScreenOcrService, dedup_norm_text, is_similar_text, normalize_ocr_text
from app.services.vad import SileroVadEngine
from app.services.voice_out import VoiceOutService, _match_channels, _resample_audio
from app.services.window_ctrl import compute_resized_rect
from app.ws_hub import WsHub


def test_ocr_normalization_and_fuzzy_dedup() -> None:
    assert normalize_ocr_text("[Player1]: Enemy tank at B!") == "enemytankatb"
    assert normalize_ocr_text("[Игрок]: Вражеский танк!") == "вражескийтанк"
    assert is_similar_text("enemytankatbpoint", "enemytankatbpoint1", threshold=0.78)
    assert not is_similar_text("needammo", "enemysniperontower", threshold=0.78)


def test_normalize_hotkey() -> None:
    assert normalize_hotkey("Alt+W") == "<alt>+w"
    assert normalize_hotkey("Control+Shift+T") == "<ctrl>+<shift>+t"
    assert normalize_hotkey("<alt>+`") == "<alt>+`"
    assert normalize_hotkey("F8") == "<f8>"
    assert normalize_hotkey("   ") == ""


def test_secret_masking_and_dpapi_roundtrip() -> None:
    assert mask_secret("") == ""
    assert mask_secret("short") == "****"
    assert mask_secret("sk-1234567890abcdef") == "sk-1****cdef"
    assert is_masked_secret("sk-1****cdef")
    assert not is_masked_secret("sk-1234567890abcdef")

    if sys.platform == "win32":
        cipher = encrypt_secret("sk-test-secret-9999")
        assert cipher.startswith(DPAPI_PREFIX)
        plain, ok = decrypt_secret_checked(cipher)
        assert ok is True
        assert plain == "sk-test-secret-9999"

        bad_plain, bad_ok = decrypt_secret_checked(DPAPI_PREFIX + "not-valid-dpapi-blob!!!")
        assert bad_ok is False
        assert bad_plain == ""


def test_config_corrupted_file_backup(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text("{broken json!!!", encoding="utf-8")

    mgr = ConfigManager(path=cfg_file)
    assert mgr.config.game_profile == "wardogs"
    assert len(mgr.load_warnings) >= 1
    backups = list(tmp_path.glob("config.broken-*.json"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{broken json!!!"


def test_config_masking_and_undecryptable_dpapi_preservation(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    mgr = ConfigManager(path=cfg_file)
    mgr.update({"api": {"api_key": "sk-real-key-12345678"}})

    pub = mgr.public_dump()
    assert pub["api"]["api_key"] == "sk-r****5678"
    assert mgr.config.api.api_key == "sk-real-key-12345678"

    # Updating with masked placeholder must preserve real key
    mgr.update({"game_profile": "cs2", "api": {"api_key": pub["api"]["api_key"]}})
    assert mgr.config.game_profile == "cs2"
    assert mgr.config.api.api_key == "sk-real-key-12345678"

    # Undecryptable DPAPI ciphertext must be preserved on disk instead of wiped
    fake_cipher = DPAPI_PREFIX + "QUJDREVGRw=="
    raw = json.loads(cfg_file.read_text(encoding="utf-8"))
    raw["api"]["api_key"] = fake_cipher
    cfg_file.write_text(json.dumps(raw), encoding="utf-8")

    mgr2 = ConfigManager(path=cfg_file)
    assert mgr2.config.api.api_key == ""
    assert any("解密失败" in w for w in mgr2.load_warnings)

    # Saving unrelated settings must keep the original ciphertext intact
    mgr2.update({"target_language": "ru"})
    reloaded_disk = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert reloaded_disk["api"]["api_key"] == fake_cipher


def test_audio_resample_and_channel_mapping() -> None:
    t = np.linspace(0.0, 0.25, 6000, endpoint=False, dtype=np.float32)
    sine = np.sin(2.0 * np.pi * 440.0 * t).reshape(-1, 1)
    out = _resample_audio(sine, 24000, 48000)
    assert out.ndim == 2 and out.shape[1] == 1
    assert out.shape[0] > 12000  # includes lead/tail padding
    assert float(np.max(np.abs(out))) <= 0.96

    stereo = _match_channels(out, 2)
    assert stereo.shape == (out.shape[0], 2)

    surround8 = _match_channels(out, 8)
    assert surround8.shape == (out.shape[0], 8)
    assert np.allclose(surround8[:, 0], out[:, 0])
    assert np.allclose(surround8[:, 1], out[:, 0])
    assert float(np.max(np.abs(surround8[:, 2:]))) == 0.0


def test_tts_lru_cache_hit(tmp_path: Path) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    mgr.update({"voice_out": {"tts_engine": "edge_tts"}})
    tts = TtsClient(mgr, cache_size=4)
    sample = np.ones((160, 1), dtype=np.float32) * 0.25
    key = (
        "Rotate A!",
        "edge_tts",
        mgr.config.voice_out.tts_voice,
        mgr.config.voice_out.tts_rate,
        mgr.config.voice_out.tts_pitch,
        "en",
    )
    tts._cache_put(key, sample, 24000)

    audio, sr, ms = asyncio.run(tts.synthesize_pcm("Rotate A!"))
    assert sr == 24000
    assert ms == 0
    assert np.allclose(audio, sample)
    # Mutating returned array must not corrupt cached audio
    audio *= 0.0
    cached_again = tts._cache_get(key)
    assert cached_again is not None
    assert float(np.max(np.abs(cached_again[0]))) > 0.2


def test_rolling_file_logger(tmp_path: Path) -> None:
    hub = WsHub()
    logger = AppLogger(hub, log_dir=tmp_path / "logs")
    logger.info("测试", "滚动日志写入正常", detail="ok")
    log_file = tmp_path / "logs" / "tactrans.log"
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "滚动日志写入正常" in content


def test_api_session_token_auth_and_masked_bootstrap(monkeypatch) -> None:
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    from app.main import app

    client = TestClient(app, base_url="http://127.0.0.1:18765")
    r_unauth = client.get("/api/bootstrap")
    assert r_unauth.status_code == 401

    r_ok = client.get("/api/bootstrap", headers={"X-TacTrans-Token": get_session_token()})
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert "config" in body
    assert "status" in body
    # Ensure plaintext key is never leaked if configured
    api_key_val = body["config"]["api"]["api_key"]
    assert api_key_val == "" or "****" in api_key_val
    assert body["config"]["audio_in"]["vad_mode"] in ("silero", "rms")
    assert "quick_phrases" not in body["config"]
    assert "only_english_speech" not in body["config"]["audio_in"]
    assert "default" in body["game_quick_phrases"]


def test_silero_vad_engine_silence_and_framing() -> None:
    vad = SileroVadEngine()
    assert vad.available, f"Silero VAD unavailable: {vad.error}"
    assert vad.chunk_samples == 512

    # Non-aligned 800-sample silence blocks (50ms @ 16kHz) should buffer cleanly with low speech prob
    silence = np.zeros(800, dtype=np.float32)
    probs = [vad.process_16k(silence) for _ in range(4)]
    assert all(0.0 <= p < 0.25 for p in probs)

    # White noise burst + reset should not raise
    rng = np.random.default_rng(42)
    noise = (rng.normal(0.0, 0.05, 1600)).astype(np.float32)
    p_noise = vad.process_16k(noise)
    assert 0.0 <= p_noise <= 1.0
    vad.reset()
    assert vad.process_16k(np.zeros(512, dtype=np.float32)) < 0.25


def test_voice_out_game_ptt_key_resolution(tmp_path: Path) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    hub = WsHub()

    class DummyStt:
        pass

    class DummyTts:
        pass

    vo = VoiceOutService(mgr, DummyStt(), DummyTts(), hub)  # type: ignore[arg-type]

    # When game_ptt_mode is off, channel_override must still be suppressed
    assert vo._resolve_game_ptt_key("channel_1") == (None, "")

    mgr.update({"voice_out": {"game_ptt_mode": "channel_1"}})
    key1, label1 = vo._resolve_game_ptt_key()
    assert key1 == "k"
    assert "K" in label1

    key2, label2 = vo._resolve_game_ptt_key("channel_2")
    assert key2 == "l"
    assert "L" in label2


def test_config_legacy_fields_ignored_on_load(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "game_profile": "wardogs",
                "audio_in": {"only_english_speech": True, "vad_threshold": 0.02},
                "quick_phrases": [{"id": "old", "category": "test", "zh": "测试", "en": "test"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    mgr = ConfigManager(path=cfg_file)
    assert mgr.load_warnings == []
    assert mgr.config.audio_in.vad_mode == "silero"
    assert mgr.config.audio_in.vad_threshold == 0.02

    mgr.save()
    saved = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert "quick_phrases" not in saved
    assert "only_english_speech" not in saved["audio_in"]


def test_security_host_header_and_spa_path_traversal(monkeypatch) -> None:
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    from app.main import app

    evil_client = TestClient(app, base_url="http://evil.attacker.com:18765")
    resp_evil = evil_client.get("/api/bootstrap", headers={"X-TacTrans-Token": get_session_token()})
    assert resp_evil.status_code == 400

    local_client = TestClient(app, base_url="http://127.0.0.1:18765")
    for bad_path in (
        "/../../data/config.json",
        "/..%5c..%5cdata%5cconfig.json",
        "/C:/Windows/System32/drivers/etc/hosts",
    ):
        r = local_client.get(bad_path)
        assert "dpapi:" not in r.text
        assert "127.0.0.1 localhost" not in r.text


def test_websocket_subprotocol_and_origin_validation(monkeypatch) -> None:
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    from starlette.websockets import WebSocketDisconnect
    from app.main import app

    client = TestClient(app, base_url="http://127.0.0.1:18765")
    token = get_session_token()

    # Subprotocol authentication succeeds
    with client.websocket_connect(
        "/ws",
        subprotocols=[f"tactrans.{token}"],
        headers={"Host": "127.0.0.1:18765", "Origin": "http://127.0.0.1:18765"},
    ) as ws:
        msg = ws.receive_json()
        assert msg["type"] == "history_sync"

    # Malicious origin is rejected
    try:
        with client.websocket_connect(
            "/ws",
            subprotocols=[f"tactrans.{token}"],
            headers={"Host": "127.0.0.1:18765", "Origin": "https://evil.example.com"},
        ):
            raise AssertionError("Malicious origin should have been rejected")
    except WebSocketDisconnect as exc:
        assert exc.code == 4403


def test_url_validation_stt_override_and_config_bounds(tmp_path: Path) -> None:
    assert is_deepseek_base_url("https://api.deepseek.com/v1")
    assert not is_deepseek_base_url("https://evil.com/api.deepseek.com/v1")
    assert validate_api_base_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1"

    import pytest

    with pytest.raises(ValueError):
        validate_api_base_url("http://api.example.com/v1")

    with pytest.raises(ValueError):
        _deep_merge({}, {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": {"j": 1}}}}}}}}}})

    cfg_file = tmp_path / "config.json"
    mgr = ConfigManager(path=cfg_file)
    mgr.update(
        {
            "api": {
                "preset": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "stt_mode": "deepseek_asr",
                "stt_override": {
                    "enabled": True,
                    "base_url": "https://api.siliconflow.cn/v1",
                    "model": "FunAudioLLM/SenseVoiceSmall",
                },
            }
        }
    )
    _, _, _, resolved_mode = mgr.resolve_stt()
    assert resolved_mode == "transcriptions"

    # Validation failure must not wipe preserved undecryptable ciphertexts
    fake_cipher = DPAPI_PREFIX + "QUJDREVGRw=="
    raw = json.loads(cfg_file.read_text(encoding="utf-8"))
    raw["api"]["api_key"] = fake_cipher
    cfg_file.write_text(json.dumps(raw), encoding="utf-8")
    mgr2 = ConfigManager(path=cfg_file)
    with pytest.raises(Exception):
        mgr2.update({"api": {"api_key": ""}, "screen_ocr": {"monitor_interval_ms": 10}})
    assert "api" in mgr2._preserved_ciphertexts


def test_tts_cache_byte_budget_and_key_sender_flags(tmp_path: Path) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    # Limit total cache bytes to ~40KB
    tts = TtsClient(mgr, cache_size=64, max_cache_bytes=40_000)
    chunk = np.ones((2500, 1), dtype=np.float32)  # 10,000 bytes each
    for i in range(6):
        key = (f"msg-{i}", "edge_tts", "en-US-AndrewNeural", "+15%", "+0Hz", "en")
        tts._cache_put(key, chunk, 24000)
    assert len(tts._cache) <= 4
    assert tts._cache_bytes <= 40_000

    # Extended key flag for arrow/navigation keys
    flags_up = _build_key_flags(0x26, 0x48, key_up=False)
    assert (flags_up & KEYEVENTF_EXTENDEDKEY) != 0
    assert (flags_up & KEYEVENTF_SCANCODE) != 0
    release_all_held_keys()


def test_test_api_does_not_mutate_saved_config(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    import app.main as main_mod

    orig_base = main_mod.cfg_mgr.config.api.base_url
    captured: dict[str, object] = {}

    async def fake_test_connection(base_url=None, api_key=None, model=None):
        captured["base_url"] = base_url
        captured["api_key"] = api_key
        captured["model"] = model
        return {"ok": True, "model": model or "m", "latency_ms": 12, "reply": "OK"}

    monkeypatch.setattr(main_mod.llm_client, "test_connection", fake_test_connection)
    client = TestClient(main_mod.app, base_url="http://127.0.0.1:18765")
    resp = client.post(
        "/api/test-api",
        headers={"X-TacTrans-Token": get_session_token()},
        json={"base_url": "https://api.siliconflow.cn/v1", "api_key": "sk-draft-1234", "model": "qwen"},
    )
    assert resp.status_code == 200
    assert captured["base_url"] == "https://api.siliconflow.cn/v1"
    assert main_mod.cfg_mgr.config.api.base_url == orig_base


def test_window_resize_geometry_and_api_validation(monkeypatch) -> None:
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    from app.main import app

    start = (100, 100, 1020, 820)  # 920x720
    # East & South growth
    assert compute_resized_rect(start, 40, -20, "se", 360, 260) == (100, 100, 960, 700)
    # West & North shrink clamped to min size while keeping right=1020, bottom=820 pinned
    l, t, w, h = compute_resized_rect(start, 900, 900, "nw", 360, 260)
    assert (w, h) == (360, 260)
    assert l + w == 1020
    assert t + h == 820

    client = TestClient(app, base_url="http://127.0.0.1:18765")
    r_bad = client.post(
        "/api/window/resize-start",
        headers={"X-TacTrans-Token": get_session_token()},
        json={"edge": "invalid"},
    )
    assert r_bad.status_code == 422

    r_ok = client.post(
        "/api/window/resize-start",
        headers={"X-TacTrans-Token": get_session_token()},
        json={"edge": "se"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is False


def test_redact_secrets_and_atomic_ocr_region_add(tmp_path: Path) -> None:
    raw = "Auth failed: Bearer sk-secret1234567890abcd and api_key=my_secret_val"
    cleaned = redact_secrets(raw)
    assert "sk-secret1234567890abcd" not in cleaned
    assert "my_secret_val" not in cleaned
    assert "****" in cleaned

    mgr = ConfigManager(path=tmp_path / "config.json")
    region = ScreenRegion(id="r1", name="Chat", left=10, top=20, width=300, height=200)
    mgr.add_ocr_region(region)
    assert mgr.config.screen_ocr.active_region_id == "r1"
    assert len(mgr.config.screen_ocr.regions) == 1


def test_ocr_lock_hotkey_refcount_and_preview_speak(tmp_path: Path, monkeypatch) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    hub = WsHub()

    class DummyLlm:
        async def translate_chat_lines(self, lines):
            return {"entries": [{"speaker": "", "en": "hi", "zh": "你好"}], "latency_ms": 5, "model": "m"}

    ocr = ScreenOcrService(mgr, DummyLlm(), hub)  # type: ignore[arg-type]

    async def _run_ocr_busy_check() -> None:
        await ocr._scan_lock.acquire()
        try:
            res = await ocr.translate_region({"left": 0, "top": 0, "width": 50, "height": 50}, wait_if_busy=False)
            assert res == {"skipped": True, "reason": "busy"}
        finally:
            ocr._scan_lock.release()

    asyncio.run(_run_ocr_busy_check())

    # Hotkey refcount & conflict skipping
    mgr.update({"hotkeys": {"ocr_snip": "<alt>+q", "ocr_rescan": "<alt>+q", "enabled": True}})
    hk_calls: list[str] = []

    class FakeGlobalHotKeys:
        def __init__(self, mapping):
            hk_calls.append(f"init:{len(mapping)}")

        def start(self):
            hk_calls.append("start")

        def stop(self):
            hk_calls.append("stop")

    import app.services.hotkeys as hk_mod

    monkeypatch.setattr(hk_mod.keyboard, "GlobalHotKeys", FakeGlobalHotKeys)
    hk_svc = HotkeyService(mgr, ocr, None, None, hub)  # type: ignore[arg-type]
    hk_svc.start()
    assert "init:4" in hk_calls  # 5 configured (ptt_channel_2 is empty by default) - 1 duplicate skipped
    hk_svc.pause()
    hk_svc.pause()
    hk_svc.resume()
    assert hk_calls.count("start") == 1  # Still paused until second resume
    hk_svc.resume()
    assert hk_calls.count("start") == 2

    # VoiceOut preview speak does not mutate saved config or record history
    class FakeTts:
        def __init__(self):
            self.calls = []

        async def synthesize_pcm(self, text, **kwargs):
            self.calls.append((text, kwargs))
            return np.zeros((160, 1), dtype=np.float32), 24000, 5

    fake_tts = FakeTts()
    vo = VoiceOutService(mgr, None, fake_tts, hub)  # type: ignore[arg-type]
    monkeypatch.setattr(vo, "_play_to_targets", lambda *a, **kw: None)
    asyncio.run(
        vo.speak_target_direct(
            "Test callout",
            zh_text="试听",
            source="preview",
            tts_overrides={"tts_engine": "edge_tts", "tts_voice": "en-US-GuyNeural"},
        )
    )
    assert len(hub.history["voice_out"]) == 0
    assert fake_tts.calls[0][1]["tts_engine"] == "edge_tts"
    assert mgr.config.voice_out.tts_engine == "deepseek_tts"


def test_desktop_private_auth_hides_token_from_html(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    import app.main as main_mod
    from app.desktop import _DesktopBridge

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><head><title>TacTrans</title></head><body></body></html>",
        encoding="utf-8",
    )
    monkeypatch.setattr(main_mod, "FRONTEND_DIST", dist_dir)
    monkeypatch.setattr(main_mod, "_FRONTEND_DIST_RESOLVED", dist_dir.resolve())
    monkeypatch.setattr(main_mod, "_INDEX_HTML_CACHE", None)

    client = TestClient(main_mod.app, base_url="http://127.0.0.1:18765")
    token = get_session_token()

    try:
        set_desktop_private_auth(True)
        resp_private = client.get("/")
        assert resp_private.status_code == 200
        assert token not in resp_private.text
        assert 'name="tactrans-auth-mode" content="desktop-bridge"' in resp_private.text

        bridge_token = _DesktopBridge().get_session_token()
        assert bridge_token == token
        r_api = client.get("/api/bootstrap", headers={"X-TacTrans-Token": bridge_token})
        assert r_api.status_code == 200
    finally:
        set_desktop_private_auth(False)

    resp_browser = client.get("/")
    assert resp_browser.status_code == 200
    assert f'<meta name="tactrans-token" content="{token}" />' in resp_browser.text

    # Also verify missing dist directory cleanly returns 404
    missing_dir = tmp_path / "missing_dist"
    monkeypatch.setattr(main_mod, "_FRONTEND_DIST_RESOLVED", missing_dir.resolve())
    assert client.get("/").status_code == 404


def test_p1_mixed_en_ru_dedup_and_orig_preservation(tmp_path: Path, monkeypatch) -> None:
    # 1. Partial shorter snippet must not suppress longer mixed EN+RU sentence
    partial = dedup_norm_text("push B point")
    full_mixed = dedup_norm_text("[Sasha]: push B point, ресни меня плиз!")
    assert not is_similar_text(partial, full_mixed, threshold=0.78)

    # 2. Homoglyph jitter ("рoint" with Cyrillic 'р' vs "point" with Latin 'p') folds cleanly for dedup
    assert dedup_norm_text("Sasha: push B рoint") == dedup_norm_text("[Sasha]: push B point!")

    # 3. LLM preserves Russian Cyrillic in orig (and mirrors to en for compat) instead of translating to English
    mgr = ConfigManager(path=tmp_path / "config.json")
    llm = LlmClient(mgr)

    async def fake_post_chat(base_url, api_key, payload, timeout=25.0):
        return json.dumps(
            {
                "entries": [
                    {
                        "speaker": "Ivan",
                        "orig": "Вражеский танк у башни, нужен РПГ!",
                        "zh": "塔楼有敌方坦克，需要火箭筒！",
                    },
                    {
                        "speaker": "Sasha",
                        "orig": "push B point, ресни меня плиз!",
                        "zh": "冲B点，拉我一下谢谢！",
                    },
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(llm, "_post_chat", fake_post_chat)
    res = asyncio.run(llm.translate_chat_lines(["[Ivan]: Вражеский танк!", "[Sasha]: push B point, ресни!"]))
    assert len(res["entries"]) == 2
    assert res["entries"][0]["orig"] == "Вражеский танк у башни, нужен РПГ!"
    assert res["entries"][0]["en"] == "Вражеский танк у башни, нужен РПГ!"
    assert "ресни меня плиз" in res["entries"][1]["orig"]


def test_p2_downmix_agc_config_and_denoiser(tmp_path: Path) -> None:
    from app.config import AudioInConfig
    from app.services.audio_in import SoftAgc, downmix_to_mono_f32, normalize_utterance_f32
    from app.services.denoiser import DeepFilterDenoiser

    # 1. 7.1 (8ch) downmix: drop LFE (index 3) and preserve power across active channels
    n = 480
    t = np.arange(n, dtype=np.float32) / 48000.0
    voice = 0.2 * np.sin(2 * np.pi * 440.0 * t)
    lfe_boom = 0.8 * np.sin(2 * np.pi * 45.0 * t)
    buf_8ch = np.zeros((n, 8), dtype=np.float32)
    buf_8ch[:, 0] = voice
    buf_8ch[:, 1] = voice
    buf_8ch[:, 3] = lfe_boom  # LFE must be dropped
    mono_stereo = downmix_to_mono_f32(buf_8ch.reshape(-1), 8)
    assert mono_stereo.shape == (n,)
    assert float(np.sqrt(np.mean(mono_stereo * mono_stereo))) > 0.16
    # Pure LFE signal with silent speech channels yields silence
    lfe_only = np.zeros((n, 8), dtype=np.float32)
    lfe_only[:, 3] = lfe_boom
    assert float(np.max(np.abs(downmix_to_mono_f32(lfe_only.reshape(-1), 8)))) == 0.0

    # 2. Single rear surround channel (3D proximity voice) stays full strength;
    # 7ch ambient bed + single weak far-field voice uses sqrt(active) preservation
    rear_only = np.zeros((n, 8), dtype=np.float32)
    rear_only[:, 4] = voice
    mono_rear = downmix_to_mono_f32(rear_only.reshape(-1), 8)
    assert np.allclose(mono_rear, voice, atol=1e-5)

    bed_8ch = np.full((n, 8), 0.002, dtype=np.float32)
    bed_8ch[:, 3] = 0.0  # LFE
    bed_8ch[:, 4] += 0.005 * np.sin(2 * np.pi * 440.0 * t)
    mixed_far = downmix_to_mono_f32(bed_8ch.reshape(-1), 8)
    assert float(np.sqrt(np.mean(mixed_far * mixed_far))) > 0.005

    # 3. SoftAgc: extreme floor stays quiet, far-field weak speech (rms~0.001) boosts fast in 3-5 frames
    agc = SoftAgc()
    silent_in = np.full(800, 0.00005, dtype=np.float32)
    silent_out = agc.process(silent_in)
    assert float(np.sqrt(np.mean(silent_out * silent_out))) < 0.0005

    far_weak_in = 0.0015 * np.sin(2 * np.pi * 300.0 * (np.arange(800, dtype=np.float32) / 16000.0))
    for _ in range(5):
        far_weak_out = agc.process(far_weak_in)
    assert float(np.sqrt(np.mean(far_weak_out * far_weak_out))) > 0.02

    hot_in = np.full(800, 1.5, dtype=np.float32)
    hot_out = agc.process(hot_in)
    assert float(np.max(np.abs(hot_out))) <= 1.0

    # 3b. Utterance-level loudness normalization lifts quiet clip without clipping
    quiet_clip = 0.005 * np.sin(2 * np.pi * 300.0 * (np.arange(4800, dtype=np.float32) / 16000.0))
    norm_clip = normalize_utterance_f32(quiet_clip)
    assert float(np.sqrt(np.mean(norm_clip * norm_clip))) >= 0.04
    assert float(np.max(np.abs(norm_clip))) <= 1.0

    # 4. AudioInConfig defaults & backward compatibility with legacy JSON
    legacy_cfg = AudioInConfig.model_validate(
        {"loopback_device_index": 71, "vad_mode": "silero", "silero_threshold": 0.2}
    )
    assert legacy_cfg.denoise_enabled is True
    assert legacy_cfg.agc_enabled is True
    assert AudioInConfig().min_chunk_sec == 0.30

    # 5. DeepFilterNet3 (18dB gentle atten limit) handles 48k frames cleanly and attenuates noise
    dn = DeepFilterDenoiser()
    try:
        assert dn.available, f"DeepFilterNet3 should be available: {dn.error}"
        assert dn.frame_length == 480
        rng = np.random.default_rng(7)
        noise = (0.05 * rng.standard_normal(dn.frame_length * 30)).astype(np.float32)
        out = dn.process_48k(noise)
        assert out.size == noise.size
        assert np.all(np.isfinite(out))
        in_rms = float(np.sqrt(np.mean(noise * noise)))
        out_rms = float(np.sqrt(np.mean(out[dn.frame_length * 10 :] ** 2)))
        assert out_rms < in_rms * 0.35
        dn.reset()
    finally:
        dn.close()


def test_audio_in_probe_endpoint_auth_and_shape(monkeypatch) -> None:
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    import app.main as main_mod

    monkeypatch.setattr(main_mod.audio_in_service, "list_loopback_devices", lambda: [{"index": 71, "name": "Sonar - Gaming [Loopback]", "channels": 8, "sample_rate": 96000}])
    monkeypatch.setattr(
        main_mod,
        "probe_audio_endpoints",
        lambda lbs: {
            "available": True,
            "endpoints": [
                {
                    "name": "Sonar - Gaming",
                    "loopback_index": 71,
                    "loopback_name": lbs[0]["name"],
                    "channels": 8,
                    "sample_rate": 96000,
                    "is_default_multimedia": True,
                    "is_default_communications": False,
                    "peak": 0.12,
                    "has_audible": True,
                    "sessions": [{"pid": 1234, "process_name": "WARDOGS.exe", "state": "active", "peak": 0.12}],
                }
            ],
        },
    )
    client = TestClient(main_mod.app, base_url="http://127.0.0.1:18765")
    r_unauth = client.get("/api/audio-in/probe")
    assert r_unauth.status_code == 401

    r_ok = client.get("/api/audio-in/probe", headers={"X-TacTrans-Token": get_session_token()})
    assert r_ok.status_code == 200
    data = r_ok.json()
    assert data["available"] is True
    assert data["endpoints"][0]["sessions"][0]["process_name"] == "WARDOGS.exe"


def test_quick_phrases_unambiguous_and_unique_ids() -> None:
    from app.config import GAME_QUICK_PHRASES

    for profile, items in GAME_QUICK_PHRASES.items():
        ids = [item["id"] for item in items]
        assert len(ids) == len(set(ids)), f"Duplicate phrase id in {profile}"
        for item in items:
            for field in ("zh", "en", "ru"):
                val = item.get(field, "")
                assert "/" not in val, f"Ambiguous '/' in {profile}.{item['id']}.{field}: {val}"
