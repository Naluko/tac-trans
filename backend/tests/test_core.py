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

    # Hotkey refcount, conflict skipping, and Hold-to-Talk (PTT) press/release behavior
    mgr.update({"hotkeys": {"ocr_snip": "<alt>+q", "ocr_rescan": "<alt>+q", "ptt": "<alt>+3", "enabled": True}})
    hk_calls: list[str] = []
    fake_listeners: list[Any] = []

    class FakeListener:
        def __init__(self, on_press=None, on_release=None):
            self.on_press = on_press
            self.on_release = on_release
            fake_listeners.append(self)
            hk_calls.append("init")

        def canonical(self, key):
            if key == hk_mod.keyboard.Key.alt_l:
                return hk_mod.keyboard.Key.alt
            return key

        def start(self):
            hk_calls.append("start")

        def stop(self):
            hk_calls.append("stop")

    import app.services.hotkeys as hk_mod

    monkeypatch.setattr(hk_mod.keyboard, "Listener", FakeListener)
    hk_svc = HotkeyService(mgr, ocr, None, None, hub)  # type: ignore[arg-type]
    ptt_events: list[str] = []
    monkeypatch.setattr(hk_svc, "_start_ptt", lambda ch=None: ptt_events.append(f"start:{ch}"))
    monkeypatch.setattr(hk_svc, "_stop_ptt", lambda: ptt_events.append("stop"))

    hk_svc.start()
    assert len(hk_svc._hotkeys) + len(hk_svc._ptt_bindings) == 4  # 5 configured - 1 duplicate skipped
    assert hk_calls.count("start") == 1
    hk_svc.pause()
    hk_svc.pause()
    hk_svc.resume()
    assert hk_calls.count("start") == 1  # Still paused until second resume
    hk_svc.resume()
    assert hk_calls.count("start") == 2

    # Simulate holding <alt>+3 with OS key-repeat events; must trigger start once and stop on first key release
    k_alt = hk_mod.keyboard.Key.alt_l
    k_3 = hk_mod.keyboard.KeyCode.from_char("3")
    lst = fake_listeners[-1]
    lst.on_press(k_alt)
    lst.on_press(k_3)
    lst.on_press(k_3)
    lst.on_press(k_3)
    assert ptt_events == ["start:channel_1"]
    # Releasing '3' first stops PTT; releasing 'alt_l' afterwards is a no-op
    lst.on_release(k_3)
    lst.on_release(k_alt)
    assert ptt_events == ["start:channel_1", "stop"]

    # Releasing modifier 'alt_l' first also stops PTT cleanly
    lst.on_press(k_alt)
    lst.on_press(k_3)
    lst.on_release(k_alt)
    lst.on_release(k_3)
    assert ptt_events == ["start:channel_1", "stop", "start:channel_1", "stop"]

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


def test_p1_wrapped_chat_line_merging() -> None:
    from app.services.local_ocr import is_chat_message_start, merge_wrapped_chat_rows

    assert is_chat_message_start("[队伍]karma8914: can anyone help")
    assert is_chat_message_start("[] karma8914: can anyone help")
    assert is_chat_message_start("Ivan: tank north")
    assert not is_chat_message_start("at church")
    assert not is_chat_message_start("12:30")

    rows = [
        (0.0, 26.0, 26.0, "[] karma8914: can anyone with a large hammer help out"),
        (28.0, 52.0, 24.0, "at church"),
        (56.0, 82.0, 26.0, "[全部]Ivan: tank north"),
        (84.0, 108.0, 24.0, "need AT"),
    ]
    merged = merge_wrapped_chat_rows(rows)
    assert merged == [
        "karma8914: can anyone with a large hammer help out at church",
        "[全部]Ivan: tank north need AT",
    ]


def test_p1_dedup_prevents_drops_and_repeats(tmp_path: Path) -> None:
    from app.services.screen_ocr import DEDUP_TTL_SEC

    mgr = ConfigManager(path=tmp_path / "config.json")
    hub = WsHub()
    ocr = ScreenOcrService(mgr, None, hub)  # type: ignore[arg-type]

    # 1. Different speakers saying identical short lines must NOT drop the second speaker
    line_alice = "[队伍]Alice: need ammo"
    line_bob = "[小队]Bob: need ammo"
    ocr._update_screen_snapshot([line_alice])
    ocr._remember_raw_lines([line_alice], now=100.0)
    assert ocr._is_text_seen(line_alice, now=101.0)
    assert not ocr._is_text_seen(line_bob, now=101.0)

    # 2. Short callout variants on same speaker ("on A" vs "on B") must NOT drop
    ocr.clear_dedup_cache()
    ocr._remember_raw_lines(["[队伍]Alice: on A"], now=100.0)
    assert not ocr._is_text_seen("[队伍]Alice: on B", now=102.0)

    # 3. On-screen shimmer / slight OCR letter jitter must NOT repeat translation
    ocr.clear_dedup_cache()
    full_msg = "karma8914: can anyone with a large hammer help out at church"
    shimmer_msg = "karma8914: can any0ne with a largc hammer help 0ut at church"
    ocr._update_screen_snapshot([full_msg])
    # 驻留去重仅适用于已经得到云端确认的消息。
    ocr._translation_outcome([full_msg], success=True)
    assert ocr._is_text_seen(shimmer_msg, now=200.0)
    # Partial scrolled-off tail fragment ("at church") must also NOT re-translate
    assert ocr._is_text_seen("at church", now=200.0)

    # 4. After TTL expires AND message scrolled off screen, identical short phrase can translate again
    ocr._update_screen_snapshot(["[全部]Other: moving east"])
    ocr._update_screen_snapshot(["[全部]Other: moving east"])
    assert ocr._is_text_seen(line_alice, now=100.0) is False  # cleared from _last_screen_lines; check TTL
    ocr._remember_raw_lines([line_alice], now=100.0)
    assert ocr._is_text_seen(line_alice, now=100.0 + DEDUP_TTL_SEC + 5.0) is False


def test_multi_provider_vault_routing_and_migration(tmp_path: Path, monkeypatch) -> None:
    # 1. Legacy flat config auto-migrates key into providers[preset] and initializes all 8 providers
    cfg_file = tmp_path / "legacy_config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "api": {
                    "preset": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-legacy-deepseek-12345",
                    "llm_model": "deepseek-flash",
                }
            }
        ),
        encoding="utf-8",
    )
    mgr = ConfigManager(path=cfg_file)
    assert set(mgr.config.api.providers.keys()) >= {
        "deepseek",
        "siliconflow",
        "dashscope",
        "volcengine",
        "minimax",
        "zhipu",
        "gemini",
        "custom",
    }
    assert mgr.config.api.providers["deepseek"].api_key == "sk-legacy-deepseek-12345"
    assert mgr.config.api.llm_provider == "deepseek"
    assert mgr.has_any_api_key()

    # 2. Save independent keys for SiliconFlow, Zhipu, MiniMax, Gemini without overwriting DeepSeek
    mgr.update(
        {
            "api": {
                "llm_provider": "siliconflow",
                "llm_model": "Qwen/Qwen2.5-7B-Instruct",
                "vlm_provider": "zhipu",
                "vlm_model": "glm-4v-flash",
                "stt_provider": "gemini",
                "stt_mode": "chat_audio",
                "stt_model": "gemini-2.5-flash",
                "providers": {
                    "siliconflow": {"api_key": "sk-sf-secret-8888"},
                    "zhipu": {"api_key": "sk-zhipu-secret-9999"},
                    "minimax": {"api_key": "sk-minimax-secret-7777"},
                    "gemini": {"api_key": "AIzaSyGeminiTestSecret1234"},
                },
            }
        }
    )
    # DeepSeek key must still be intact in vault & resolve_deepseek_tts works even when LLM != deepseek
    assert mgr.config.api.providers["deepseek"].api_key == "sk-legacy-deepseek-12345"
    ds_url, ds_key = mgr.resolve_deepseek_tts()
    assert "deepseek.com" in ds_url and ds_key == "sk-legacy-deepseek-12345"

    assert mgr.resolve_llm() == ("https://api.siliconflow.cn/v1", "sk-sf-secret-8888", "Qwen/Qwen2.5-7B-Instruct")
    assert mgr.resolve_vlm() == ("https://open.bigmodel.cn/api/paas/v4", "sk-zhipu-secret-9999", "glm-4v-flash")
    assert mgr.resolve_stt() == (
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "AIzaSyGeminiTestSecret1234",
        "gemini-2.5-flash",
        "chat_audio",
    )

    # 3. public_dump masks all provider vault keys and preserves them across masked partial updates
    pub = mgr.public_dump()
    assert "****" in pub["api"]["providers"]["minimax"]["api_key"]
    mgr.update({"api": {"llm_model": "Qwen/Qwen2.5-14B-Instruct", "providers": pub["api"]["providers"]}})
    assert mgr.config.api.providers["minimax"].api_key == "sk-minimax-secret-7777"
    assert mgr.config.api.providers["zhipu"].api_key == "sk-zhipu-secret-9999"

    # 4. /api/test-api with provider="zhipu" & masked key uses stored provider credential cleanly
    import copy
    import app.main as main_mod

    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)

    orig_providers = copy.deepcopy(main_mod.cfg_mgr.config.api.providers)
    captured: dict[str, Any] = {}

    async def fake_test_connection(base_url=None, api_key=None, model=None):
        captured["base_url"] = base_url
        captured["api_key"] = api_key
        captured["model"] = model
        return {"ok": True, "model": model or "glm", "latency_ms": 9, "reply": "OK"}

    monkeypatch.setattr(main_mod.cfg_mgr.config.api.providers["zhipu"], "api_key", "sk-zhipu-live-1234")
    monkeypatch.setattr(main_mod.llm_client, "test_connection", fake_test_connection)
    try:
        client = TestClient(main_mod.app, base_url="http://127.0.0.1:18765")
        resp = client.post(
            "/api/test-api",
            headers={"X-TacTrans-Token": get_session_token()},
            json={"provider": "zhipu", "api_key": "sk-z****1234", "model": "glm-4-flash-250414"},
        )
        assert resp.status_code == 200
        assert captured["api_key"] == "sk-zhipu-live-1234"
        assert "open.bigmodel.cn" in captured["base_url"]
        assert captured["model"] == "glm-4-flash-250414"
    finally:
        main_mod.cfg_mgr.config.api.providers = orig_providers


def test_app_icon_assets_valid() -> None:
    from app.services.window_ctrl import APP_ICON_PATH

    assert APP_ICON_PATH.is_file()
    assert APP_ICON_PATH.read_bytes()[:4] == b"\x00\x00\x01\x00"

    repo_root = Path(__file__).resolve().parents[2]
    frontend_ico = repo_root / "frontend" / "public" / "favicon.ico"
    frontend_png = repo_root / "frontend" / "public" / "icon.png"
    assert frontend_ico.is_file()
    assert frontend_ico.read_bytes()[:4] == b"\x00\x00\x01\x00"
    assert frontend_png.is_file()
    assert frontend_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_switch_preset_does_not_leak_api_key_across_providers(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    mgr = ConfigManager(path=cfg_file)
    mgr.update(
        {
            "api": {
                "preset": "deepseek",
                "api_key": "sk-deepseek-only-12345",
            }
        }
    )
    assert mgr.config.api.providers["deepseek"].api_key == "sk-deepseek-only-12345"

    # Switch preset to siliconflow (with masked legacy top-level api_key placeholder)
    # without providing a siliconflow key -> must NOT leak deepseek key or mark siliconflow configured
    pub = mgr.public_dump()
    mgr.update(
        {
            "api": {
                "preset": "siliconflow",
                "api_key": pub["api"]["api_key"],
                "llm_provider": "siliconflow",
                "stt_provider": "siliconflow",
            }
        }
    )
    assert mgr.config.api.providers["siliconflow"].api_key == ""
    assert mgr.config.api.api_key == ""
    assert mgr.resolve_llm()[1] == ""
    assert mgr.config.api.providers["deepseek"].api_key == "sk-deepseek-only-12345"

    # Reloading from disk must preserve clean empty state for siliconflow
    reloaded = ConfigManager(path=cfg_file)
    assert reloaded.config.api.providers["siliconflow"].api_key == ""
    assert reloaded.config.api.api_key == ""
    assert reloaded.config.api.providers["deepseek"].api_key == "sk-deepseek-only-12345"


def test_frozen_runtime_dir_resolution(monkeypatch, tmp_path: Path) -> None:
    import sys
    from app.config import _resolve_runtime_dirs

    exe_dir = tmp_path / "TacTransApp"
    bundle_dir = exe_dir / "_internal"
    fake_exe = exe_dir / "TacTrans.exe"

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_dir), raising=False)

    root, bundle, data = _resolve_runtime_dirs()
    assert root == exe_dir.resolve()
    assert bundle == bundle_dir.resolve()
    assert data == exe_dir.resolve() / "data"


def test_doubao_tts_v3_v2_and_secret_protection(tmp_path: Path, monkeypatch) -> None:
    import base64
    import io
    import soundfile as sf

    cfg_file = tmp_path / "config.json"
    mgr = ConfigManager(path=cfg_file)
    mgr.update(
        {
            "voice_out": {
                "tts_engine": "doubao_tts",
                "doubao_tts_app_id": "12345678",
                "doubao_tts_access_key": "volc-secret-token-987654",
                "doubao_tts_resource_id": "seed-tts-2.0",
                "doubao_tts_voice": "en_male_tim_uranus_bigtts",
                "doubao_tts_speech_rate": 15,
            }
        }
    )

    # 1. Disk encryption & public masking + masked preservation + bidirectional sync with doubao_speech vault
    disk_raw = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert disk_raw["voice_out"]["doubao_tts_access_key"].startswith(DPAPI_PREFIX)
    assert mgr.config.voice_out.doubao_tts_auth_mode == "api_key"
    assert mgr.config.api.providers["doubao_speech"].auth_mode == "api_key"
    assert mgr.config.api.providers["doubao_speech"].api_key == "volc-secret-token-987654"
    assert mgr.config.api.providers["doubao_speech"].app_id == "12345678"
    pub = mgr.public_dump()
    assert "****" in pub["voice_out"]["doubao_tts_access_key"]
    assert "987654" not in pub["voice_out"]["doubao_tts_access_key"]

    mgr.update(
        {
            "voice_out": {
                "doubao_tts_access_key": pub["voice_out"]["doubao_tts_access_key"],
                "doubao_tts_speech_rate": 20,
                "doubao_tts_loudness_rate": 15,
                "doubao_tts_pitch": -3,
                "doubao_tts_language": "en",
                "doubao_tts_similarity": "high_fidelity",
            }
        }
    )
    assert mgr.config.voice_out.doubao_tts_access_key == "volc-secret-token-987654"
    assert mgr.config.voice_out.doubao_tts_speech_rate == 20
    assert mgr.config.voice_out.doubao_tts_loudness_rate == 15
    assert mgr.config.voice_out.doubao_tts_pitch == -3

    # Prepare a tiny valid WAV payload encoded as base64 chunks
    wav_buf = io.BytesIO()
    sf.write(wav_buf, np.zeros(480, dtype=np.float32), 24000, format="WAV")
    wav_bytes = wav_buf.getvalue()
    half = len(wav_bytes) // 2
    chunk1_b64 = base64.b64encode(wav_bytes[:half]).decode("ascii")
    chunk2_b64 = base64.b64encode(wav_bytes[half:]).decode("ascii")

    calls: list[dict[str, Any]] = []

    class FakeResp:
        def __init__(self, status_code: int, text: str = "", content: bytes = b"", headers=None) -> None:
            self.status_code = status_code
            self.text = text
            self.content = content
            self.headers = headers or {"content-type": "application/json"}

    class FakeHttpClient:
        async def post(self, url: str, headers=None, json=None, timeout=20.0):
            calls.append({"url": url, "headers": headers or {}, "json": json or {}})
            if "/api/v3/text-to-speech/" in url:
                jsonl = "\n".join(
                    [
                        '{"event": "ready", "task_id": "t3"}',
                        f'{{"event": "audio", "audio": "{chunk1_b64}"}}',
                        f'{{"event": "audio", "audio": "{chunk2_b64}"}}',
                        '{"event": "final", "is_final": true}',
                    ]
                )
                return FakeResp(200, text=jsonl)
            ndjson = "\n".join(
                [
                    f'{{"code": 0, "message": "", "data": "{chunk1_b64}"}}',
                    f'{{"code": 0, "message": "", "data": "{chunk2_b64}"}}',
                    '{"code": 20000000, "message": "OK", "data": null}',
                ]
            )
            return FakeResp(200, text=ndjson)

    import app.providers.tts as tts_mod

    monkeypatch.setattr(tts_mod, "get_http_client", lambda: FakeHttpClient())
    tts = TtsClient(mgr)

    # 2. TTS 2.0 default api_key auth uses single X-Api-Key header (no X-Api-App-Id leak even when app_id is filled)
    audio, sr, ms = asyncio.run(
        tts.synthesize_pcm(
            "Enemy tank spotted!",
            tts_engine="doubao_tts",
            doubao_overrides={"doubao_tts_access_key": pub["voice_out"]["doubao_tts_access_key"]},
            strict_engine=True,
        )
    )
    assert sr == 24000
    assert audio.shape == (480, 1)
    assert ms >= 0
    assert len(calls) == 1
    assert "openspeech.bytedance.com/api/v3/tts/unidirectional" in calls[0]["url"]
    assert calls[0]["headers"]["X-Api-Key"] == "volc-secret-token-987654"
    assert "X-Api-App-Id" not in calls[0]["headers"]
    assert calls[0]["headers"]["X-Api-Resource-Id"] == "seed-tts-2.0"
    req_p = calls[0]["json"]["req_params"]
    assert req_p["speaker"] == "en_male_tim_uranus_bigtts"
    assert req_p["audio_params"]["sample_rate"] == 48000
    assert req_p["audio_params"]["speech_rate"] == 20
    assert req_p["audio_params"]["loudness_rate"] == 15
    additions = json.loads(req_p["additions"])
    assert additions["explicit_language"] == "en"
    assert additions["post_process"]["pitch"] == -3

    # 严格试听不写缓存；首次普通播报重新合成，之后才命中普通缓存。
    asyncio.run(tts.synthesize_pcm("Enemy tank spotted!", tts_engine="doubao_tts"))
    assert 2 == len(calls)
    _, _, ms2 = asyncio.run(tts.synthesize_pcm("Enemy tank spotted!", tts_engine="doubao_tts"))
    assert 0 == ms2 and 2 == len(calls)

    # 3. TTS 2.0 legacy_app auth sends X-Api-App-Id + X-Api-Access-Key; S_ cloned voice routes to seed-icl-2.0 + tone_fidelity when auto
    asyncio.run(
        tts.synthesize_pcm(
            "Rotate B!",
            tts_engine="doubao_tts",
            doubao_overrides={
                "doubao_tts_auth_mode": "legacy_app",
                "doubao_tts_voice": "S_custom_clone_01",
                "doubao_tts_language": "auto",
                "doubao_tts_similarity": "high_fidelity",
            },
            strict_engine=True,
        )
    )
    assert len(calls) == 3
    assert calls[2]["headers"]["X-Api-App-Id"] == "12345678"
    assert calls[2]["headers"]["X-Api-Access-Key"] == "volc-secret-token-987654"
    assert "X-Api-Key" not in calls[2]["headers"]
    assert calls[2]["headers"]["X-Api-Resource-Id"] == "seed-icl-2.0"
    assert json.loads(calls[2]["json"]["req_params"]["additions"])["tone_fidelity"] is True

    # 4. TTS 3.0 hits voice.cn-beijing.volces.com streaming endpoint with JSONL audio events;
    # official _bigtts omits similarity_boost while cloned voice includes it
    audio_v3, sr_v3, _ = asyncio.run(
        tts.synthesize_pcm(
            "Need backup!",
            tts_engine="doubao_tts",
            doubao_overrides={
                "doubao_tts_resource_id": "seed-tts-3.0",
                "doubao_tts_voice": "multi_male_jamie_v3_uranus_bigtts",
                "doubao_tts_similarity": "high_fidelity",
            },
            strict_engine=True,
        )
    )
    assert sr_v3 == 24000 and audio_v3.shape == (480, 1)
    assert len(calls) == 4
    assert (
        calls[3]["url"]
        == "https://voice.cn-beijing.volces.com/api/v3/text-to-speech/multi_male_jamie_v3_uranus_bigtts/streaming"
    )
    assert calls[3]["headers"]["X-Api-Key"] == "volc-secret-token-987654"
    assert "X-Api-App-Id" not in calls[3]["headers"]
    assert calls[3]["json"]["model_id"] == "doubao-seed-tts-3.0"
    assert "similarity_boost" not in calls[3]["json"]["voice_settings"]

    asyncio.run(
        tts.synthesize_pcm(
            "Custom clone speak!",
            tts_engine="doubao_tts",
            doubao_overrides={
                "doubao_tts_resource_id": "seed-tts-3.0",
                "doubao_tts_voice": "custom_clone_voice_99",
                "doubao_tts_similarity": "high_fidelity",
            },
            strict_engine=True,
        )
    )
    assert len(calls) == 5
    assert "similarity_boost" in calls[4]["json"]["voice_settings"]

    # Legacy volcano_tts value normalizes cleanly to seed-tts-2.0
    mgr.update({"voice_out": {"doubao_tts_resource_id": "volcano_tts"}})
    assert mgr.config.voice_out.doubao_tts_resource_id == "seed-tts-2.0"

    # 5. strict_engine=True fails loudly if access key cleared (sync clears doubao_speech vault too)
    mgr.update({"voice_out": {"doubao_tts_access_key": ""}})
    assert mgr.config.voice_out.doubao_tts_access_key == ""
    assert mgr.config.api.providers["doubao_speech"].api_key == ""
    try:
        asyncio.run(tts.synthesize_pcm("Need ammo!", tts_engine="doubao_tts", strict_engine=True))
        raise AssertionError("Expected RuntimeError when doubao_tts_access_key is empty")
    except RuntimeError as exc:
        assert "API Key" in str(exc) or "Access Token" in str(exc)


def test_doubao_asr_and_provider_models_api(tmp_path: Path, monkeypatch) -> None:
    import app.providers.stt as stt_mod
    import app.providers.llm as llm_mod
    import app.main as main_mod
    import copy

    cfg_file = tmp_path / "config.json"
    mgr = ConfigManager(path=cfg_file)
    mgr.update(
        {
            "api": {
                "stt_provider": "doubao_speech",
                "stt_mode": "doubao_asr",
                "stt_model": "volc.bigasr.auc_turbo",
                "providers": {
                    "doubao_speech": {
                        "app_id": "app-8888",
                        "api_key": "tok-doubao-asr-secret",
                    }
                },
            }
        }
    )
    # Must also sync into voice_out for unified Doubao Speech credential UX
    assert mgr.config.voice_out.doubao_tts_app_id == "app-8888"
    assert mgr.config.voice_out.doubao_tts_access_key == "tok-doubao-asr-secret"
    assert mgr.config.voice_out.doubao_tts_auth_mode == "api_key"

    asr_calls: list[dict[str, Any]] = []

    class FakeAsrResp:
        def __init__(self) -> None:
            self.status_code = 200
            self.headers = {"X-Api-Status-Code": "20000000", "X-Api-Message": "OK"}
            self.text = json.dumps({"result": {"text": "敌人绕后小心"}})

        def json(self) -> Any:
            return json.loads(self.text)

    class FakeAsrClient:
        async def post(self, url: str, headers=None, json=None, timeout=25.0):
            asr_calls.append({"url": url, "headers": headers or {}, "json": json or {}})
            return FakeAsrResp()

    monkeypatch.setattr(stt_mod, "get_http_client", lambda: FakeAsrClient())
    stt = stt_mod.SttClient(mgr, LlmClient(mgr))
    transcript, ms, used_model = asyncio.run(stt.transcribe_only(b"RIFF....", language="zh"))
    assert transcript == "敌人绕后小心"
    assert ms >= 0 and used_model == "volc.bigasr.auc_turbo"
    assert len(asr_calls) == 1
    assert asr_calls[0]["url"].endswith("/api/v3/auc/bigmodel/recognize/flash")
    assert asr_calls[0]["headers"]["X-Api-Key"] == "tok-doubao-asr-secret"
    assert "X-Api-App-Key" not in asr_calls[0]["headers"]
    assert asr_calls[0]["headers"]["X-Api-Resource-Id"] == "volc.bigasr.auc_turbo"
    assert asr_calls[0]["json"]["audio"]["language"] == "zh-CN"

    # Legacy auth_mode sends X-Api-App-Key + X-Api-Access-Key
    mgr.update({"api": {"providers": {"doubao_speech": {"auth_mode": "legacy_app"}}}})
    assert mgr.config.voice_out.doubao_tts_auth_mode == "legacy_app"
    asyncio.run(stt.transcribe_only(b"RIFF....", language="en"))
    assert len(asr_calls) == 2
    assert asr_calls[1]["headers"]["X-Api-App-Key"] == "app-8888"
    assert asr_calls[1]["headers"]["X-Api-Access-Key"] == "tok-doubao-asr-secret"
    assert "X-Api-Key" not in asr_calls[1]["headers"]

    # 1b. Doubao SAUC bigmodel_nostream binary WebSocket protocol (volc.seedasr.sauc.duration / concurrent)
    import gzip
    import io
    import struct
    import wave

    wav_buf = io.BytesIO()
    with wave.open(wav_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x01\x00" * 3200)
    real_wav = wav_buf.getvalue()

    def _make_server_full_resp(payload: dict[str, Any], *, is_last: bool, seq: int = 1) -> bytes:
        flags = 0b0011 if is_last else 0b0001
        hdr = bytes([(0b0001 << 4) | 1, (0b1001 << 4) | flags, (0b0001 << 4) | 0b0001, 0x00])
        comp = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        return hdr + struct.pack(">i", seq) + struct.pack(">I", len(comp)) + comp

    def _make_server_error_resp(code: int, message: str) -> bytes:
        hdr = bytes([(0b0001 << 4) | 1, (0b1111 << 4) | 0b0000, (0b0001 << 4) | 0b0001, 0x00])
        comp = gzip.compress(json.dumps({"message": message}).encode("utf-8"))
        return hdr + struct.pack(">i", code) + struct.pack(">I", len(comp)) + comp

    ws_sessions: list[dict[str, Any]] = []
    deny_resources: set[str] = set()

    class FakeSaucWs:
        def __init__(self, url: str, headers: dict[str, str]) -> None:
            self.url = url
            self.headers = headers
            self.frames: list[bytes] = []
            self._queue: list[bytes] = []
            self._sess = {"url": url, "headers": headers, "frames": self.frames}
            ws_sessions.append(self._sess)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def send(self, data: bytes) -> None:
            assert isinstance(data, (bytes, bytearray))
            self.frames.append(bytes(data))
            msg_type = data[1] >> 4
            flags = data[1] & 0x0F
            res_id = self.headers.get("X-Api-Resource-Id", "")
            if msg_type == 0b0001:  # Full client request
                if res_id in deny_resources:
                    self._queue.append(_make_server_error_resp(45000030, "requested resource not granted"))
                else:
                    self._queue.append(_make_server_full_resp({"result": {"text": ""}}, is_last=False, seq=1))
            elif msg_type == 0b0010 and (flags & 0x02):  # Last audio chunk (NEG_WITH_SEQ)
                self._queue.append(
                    _make_server_full_resp(
                        {"audio_info": {"duration": 200}, "result": {"text": "敌人上高地了"}},
                        is_last=True,
                        seq=2,
                    )
                )

        async def recv(self) -> bytes:
            for _ in range(100):
                if self._queue:
                    return self._queue.pop(0)
                await asyncio.sleep(0.002)
            raise AssertionError("FakeSaucWs timed out waiting for server frame")

    monkeypatch.setattr(stt_mod, "_ws_connect", lambda url, headers: FakeSaucWs(url, headers))
    mgr.update(
        {
            "api": {
                "stt_model": "volc.seedasr.sauc.duration",
                "providers": {"doubao_speech": {"auth_mode": "api_key"}},
            }
        }
    )
    rt_text, rt_ms, rt_model = asyncio.run(stt.transcribe_only(real_wav, language="zh"))
    assert rt_text == "敌人上高地了"
    assert rt_ms >= 0 and rt_model == "volc.seedasr.sauc.duration"
    assert len(ws_sessions) == 1
    assert ws_sessions[0]["url"] == "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
    assert ws_sessions[0]["headers"]["X-Api-Key"] == "tok-doubao-asr-secret"
    assert ws_sessions[0]["headers"]["X-Api-Resource-Id"] == "volc.seedasr.sauc.duration"
    assert "X-Api-App-Key" not in ws_sessions[0]["headers"]

    # Decode first full client request frame & last audio frame
    frames0 = ws_sessions[0]["frames"]
    assert len(frames0) >= 2
    assert (frames0[0][1] >> 4) == 0b0001 and (frames0[0][1] & 0x0F) == 0b0001
    full_seq = struct.unpack(">i", frames0[0][4:8])[0]
    assert full_seq == 1
    full_json = json.loads(gzip.decompress(frames0[0][12:]).decode("utf-8"))
    assert full_json["audio"]["format"] == "wav"
    assert full_json["audio"]["language"] == "zh-CN"
    assert full_json["request"]["model_name"] == "bigmodel"
    assert full_json["request"]["show_utterances"] is True
    assert full_json["request"]["enable_speaker_info"] is True
    assert "enable_auto_lang" not in full_json["request"]

    # Speaker diarization parsing in _extract_sauc_text
    multi_spk_payload = {
        "result": {
            "text": "One B door. Two B! Watch flank.",
            "utterances": [
                {"text": "One B door.", "additions": {"speaker_id": "0"}},
                {"text": "Two B!", "additions": {"speaker_id": "0"}},
                {"text": "Watch flank.", "additions": {"speaker_id": "1"}},
            ],
        }
    }
    assert stt_mod._extract_sauc_text(multi_spk_payload) == "[说话人1] One B door. Two B!\n[说话人2] Watch flank."

    single_spk_payload = {
        "result": {
            "text": "Need backup!",
            "utterances": [{"text": "Need backup!", "additions": {"speaker_id": "0"}}],
        }
    }
    assert stt_mod._extract_sauc_text(single_spk_payload) == "Need backup!"

    last_frame = frames0[-1]
    assert (last_frame[1] >> 4) == 0b0010 and (last_frame[1] & 0x0F) == 0b0011
    assert struct.unpack(">i", last_frame[4:8])[0] < 0

    # Auto-lang + legacy_app header check when language=None
    mgr.update({"api": {"providers": {"doubao_speech": {"auth_mode": "legacy_app"}}}})
    asyncio.run(stt.transcribe_only(real_wav, language=None))
    assert ws_sessions[1]["headers"]["X-Api-App-Key"] == "app-8888"
    assert ws_sessions[1]["headers"]["X-Api-Access-Key"] == "tok-doubao-asr-secret"
    assert "X-Api-Key" not in ws_sessions[1]["headers"]
    full_json_auto = json.loads(gzip.decompress(ws_sessions[1]["frames"][0][12:]).decode("utf-8"))
    assert "language" not in full_json_auto["audio"]
    assert full_json_auto["request"]["enable_auto_lang"] is True

    # 1c. Auto-fallback: legacy auc_turbo 45000030 -> volc.seedasr.sauc.duration;
    # and if duration 45000030 -> automatically tries volc.seedasr.sauc.concurrent
    class FakeFlash403Resp:
        def __init__(self) -> None:
            self.status_code = 403
            self.headers = {"X-Api-Status-Code": "45000030", "X-Api-Message": "requested resource not granted"}
            self.text = '{"header":{"code":45000030,"message":"requested resource not granted"}}'

    class FakeFlash403Client:
        async def post(self, url: str, headers=None, json=None, timeout=25.0):
            return FakeFlash403Resp()

    monkeypatch.setattr(stt_mod, "get_http_client", lambda: FakeFlash403Client())
    mgr.update(
        {
            "api": {
                "stt_model": "volc.bigasr.auc_turbo",
                "providers": {"doubao_speech": {"auth_mode": "api_key"}},
            }
        }
    )
    fb_text, _, fb_model = asyncio.run(stt.transcribe_only(real_wav, language="zh"))
    assert fb_text == "敌人上高地了"
    assert fb_model == "volc.seedasr.sauc.duration"

    deny_resources.add("volc.seedasr.sauc.duration")
    mgr.update({"api": {"stt_model": "volc.seedasr.sauc.duration"}})
    conc_text, _, conc_model = asyncio.run(stt.transcribe_only(real_wav, language="zh"))
    assert conc_text == "敌人上高地了"
    assert conc_model == "volc.seedasr.sauc.concurrent"

    # When both duration and concurrent fail 45000030, surfaces clear Chinese guidance
    deny_resources.add("volc.seedasr.sauc.concurrent")
    try:
        asyncio.run(stt.transcribe_only(real_wav, language="zh"))
        raise AssertionError("Expected RuntimeError when both SAUC resources are not granted")
    except RuntimeError as exc:
        assert "volc.seedasr.sauc.duration" in str(exc) and "volc.seedasr.sauc.concurrent" in str(exc)

    # 2. /api/provider-models parses OpenAI & Gemini model lists cleanly + handles doubao_speech builtin
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    orig_providers = copy.deepcopy(main_mod.cfg_mgr.config.api.providers)

    class FakeModelsResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self.status_code = 200
            self.text = json.dumps(payload)

        def json(self) -> Any:
            return json.loads(self.text)

    class FakeModelsHttp:
        async def get(self, url: str, headers=None, timeout=12.0):
            if "googleapis.com" in url:
                return FakeModelsResp(
                    {"models": [{"name": "models/gemini-2.5-flash"}, {"name": "models/gemini-2.5-pro"}]}
                )
            return FakeModelsResp({"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]})

    monkeypatch.setattr(llm_mod, "get_http_client", lambda: FakeModelsHttp())
    monkeypatch.setattr(main_mod.cfg_mgr.config.api.providers["deepseek"], "api_key", "sk-ds-models-test")
    monkeypatch.setattr(main_mod.cfg_mgr.config.api.providers["gemini"], "api_key", "AIza-models-test")
    try:
        client = TestClient(main_mod.app, base_url="http://127.0.0.1:18765")
        tok_hdr = {"X-TacTrans-Token": get_session_token()}

        r_ds = client.post("/api/provider-models", headers=tok_hdr, json={"provider": "deepseek"})
        assert r_ds.status_code == 200
        assert r_ds.json()["models"] == ["deepseek-chat", "deepseek-reasoner"]
        assert r_ds.json()["source"] == "remote"

        r_gem = client.post("/api/provider-models", headers=tok_hdr, json={"provider": "gemini"})
        assert r_gem.status_code == 200
        assert r_gem.json()["models"] == ["gemini-2.5-flash", "gemini-2.5-pro"]

        r_db = client.post("/api/provider-models", headers=tok_hdr, json={"provider": "doubao_speech"})
        assert r_db.status_code == 200
        assert "volc.seedasr.sauc.duration" in r_db.json()["models"]
        assert "volc.seedasr.sauc.concurrent" in r_db.json()["models"]
        assert r_db.json()["source"] == "builtin"
        db_items = {it["id"]: it for it in r_db.json()["model_items"]}
        assert db_items["volc.seedasr.sauc.duration"]["capabilities"] == ["stt"]
    finally:
        main_mod.cfg_mgr.config.api.providers = orig_providers


def test_model_capability_classification_and_vlm_stt_test_endpoints(monkeypatch) -> None:
    import copy
    import app.main as main_mod
    import app.providers.llm as llm_mod
    import app.providers.stt as stt_mod

    # 1. Pure unit checks on classify_model_capabilities
    assert "vlm" not in llm_mod.classify_model_capabilities("deepseek", "deepseek-pro")["capabilities"]
    assert "vlm" not in llm_mod.classify_model_capabilities("deepseek", "deepseek-chat")["capabilities"]
    r_reason = llm_mod.classify_model_capabilities("deepseek", "deepseek-reasoner")
    assert "vlm" not in r_reason["capabilities"] and "llm" in r_reason["capabilities"]

    assert "vlm" in llm_mod.classify_model_capabilities("deepseek", "deepseek-flash")["capabilities"]
    assert "vlm" in llm_mod.classify_model_capabilities("siliconflow", "Qwen/Qwen2.5-VL-7B-Instruct")["capabilities"]
    assert "vlm" in llm_mod.classify_model_capabilities("dashscope", "qwen-vl-flash")["capabilities"]

    bge = llm_mod.classify_model_capabilities("siliconflow", "BAAI/bge-m3")
    assert bge["capabilities"] == ["embedding"]
    assert llm_mod.classify_model_capabilities("siliconflow", "FunAudioLLM/SenseVoiceSmall")["capabilities"] == ["stt"]
    assert llm_mod.classify_model_capabilities("doubao_speech", "volc.seedasr.sauc.duration")["capabilities"] == ["stt"]

    for prov, mid in (("dashscope", "qwen-omni-turbo"), ("gemini", "gemini-2.5-flash")):
        caps = llm_mod.classify_model_capabilities(prov, mid)["capabilities"]
        assert {"llm", "vlm", "stt"}.issubset(set(caps))

    # 2. /api/provider-models model_items + /api/test-api (capability="vlm") + /api/test-stt without mutating saved config
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    orig_api = copy.deepcopy(main_mod.cfg_mgr.config.api)
    orig_voice_out = copy.deepcopy(main_mod.cfg_mgr.config.voice_out)

    chat_posts: list[dict[str, Any]] = []
    stt_posts: list[dict[str, Any]] = []
    ws_urls: list[str] = []

    class FakeHttpResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self.status_code = 200
            self.text = json.dumps(payload)
            self.headers = {"content-type": "application/json"}

        def json(self) -> Any:
            return json.loads(self.text)

    class FakeLlmHttp:
        async def get(self, url: str, headers=None, timeout=12.0):
            return FakeHttpResp(
                {
                    "data": [
                        {"id": "deepseek-pro"},
                        {"id": "deepseek-flash"},
                        {"id": "deepseek-reasoner"},
                        {"id": "BAAI/bge-m3"},
                    ]
                }
            )

        async def post(self, url: str, headers=None, json=None, timeout=25.0):
            chat_posts.append({"url": url, "headers": headers or {}, "json": json or {}})
            return FakeHttpResp({"choices": [{"message": {"content": "OK"}}]})

    class FakeSttHttp:
        async def post(self, url: str, headers=None, data=None, files=None, timeout=25.0):
            stt_posts.append({"url": url, "headers": headers or {}, "data": data or {}})
            return FakeHttpResp({"text": "test ok"})

    import gzip
    import struct

    class FakeTestSaucWs:
        def __init__(self, url: str, headers: dict[str, str]) -> None:
            ws_urls.append(url)
            self.headers = headers
            self._queue: list[bytes] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def send(self, data: bytes) -> None:
            msg_type = data[1] >> 4
            flags = data[1] & 0x0F
            hdr = bytes([(0b0001 << 4) | 1, (0b1001 << 4) | (0b0011 if (msg_type == 0b0010 and flags & 0x02) else 0b0001), (0b0001 << 4) | 0b0001, 0x00])
            if msg_type == 0b0001:
                comp = gzip.compress(b'{"result":{"text":""}}')
                self._queue.append(hdr + struct.pack(">i", 1) + struct.pack(">I", len(comp)) + comp)
            elif msg_type == 0b0010 and (flags & 0x02):
                comp = gzip.compress(json.dumps({"result": {"text": "测试通畅"}}).encode("utf-8"))
                self._queue.append(hdr + struct.pack(">i", 2) + struct.pack(">I", len(comp)) + comp)

        async def recv(self) -> bytes:
            for _ in range(100):
                if self._queue:
                    return self._queue.pop(0)
                await asyncio.sleep(0.002)
            raise AssertionError("FakeTestSaucWs timed out")

    monkeypatch.setattr(llm_mod, "get_http_client", lambda: FakeLlmHttp())
    monkeypatch.setattr(stt_mod, "get_http_client", lambda: FakeSttHttp())
    monkeypatch.setattr(stt_mod, "_ws_connect", lambda url, headers: FakeTestSaucWs(url, headers))

    monkeypatch.setattr(main_mod.cfg_mgr.config.api.providers["deepseek"], "api_key", "sk-ds-saved-secret")
    monkeypatch.setattr(main_mod.cfg_mgr.config.api.providers["siliconflow"], "api_key", "sk-sf-saved-secret")
    monkeypatch.setattr(main_mod.cfg_mgr.config.api.providers["doubao_speech"], "api_key", "db-saved-key-999")

    try:
        client = TestClient(main_mod.app, base_url="http://127.0.0.1:18765")
        tok_hdr = {"X-TacTrans-Token": get_session_token()}

        r_models = client.post("/api/provider-models", headers=tok_hdr, json={"provider": "deepseek"})
        assert r_models.status_code == 200
        by_id = {item["id"]: item for item in r_models.json()["model_items"]}
        assert "vlm" not in by_id["deepseek-pro"]["capabilities"]
        assert "vlm" in by_id["deepseek-flash"]["capabilities"]
        assert by_id["BAAI/bge-m3"]["capabilities"] == ["embedding"]

        # VLM test sends image_url multimodal payload and leaves saved vlm_model untouched
        saved_vlm_before = main_mod.cfg_mgr.config.api.vlm_model
        r_vlm = client.post(
            "/api/test-api",
            headers=tok_hdr,
            json={"provider": "deepseek", "model": "deepseek-flash", "capability": "vlm"},
        )
        assert r_vlm.status_code == 200
        assert r_vlm.json()["ok"] is True
        assert r_vlm.json()["capability"] == "vlm"
        assert len(chat_posts) == 1
        sent_content = chat_posts[0]["json"]["messages"][0]["content"]
        assert isinstance(sent_content, list) and any(p.get("type") == "image_url" for p in sent_content)
        assert main_mod.cfg_mgr.config.api.vlm_model == saved_vlm_before

        # /api/test-stt supports doubao_asr with masked api_key fallback
        r_stt_db = client.post(
            "/api/test-stt",
            headers=tok_hdr,
            json={
                "provider": "doubao_speech",
                "stt_mode": "doubao_asr",
                "model": "volc.seedasr.sauc.duration",
                "api_key": "db-****999",
            },
        )
        assert r_stt_db.status_code == 200
        assert r_stt_db.json()["ok"] is True
        assert r_stt_db.json()["model"] == "volc.seedasr.sauc.duration"
        assert ws_urls == ["wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"]

        # /api/test-stt supports standard /audio/transcriptions without mutating saved stt_model
        saved_stt_before = main_mod.cfg_mgr.config.api.stt_model
        r_stt_sf = client.post(
            "/api/test-stt",
            headers=tok_hdr,
            json={
                "provider": "siliconflow",
                "stt_mode": "transcriptions",
                "model": "FunAudioLLM/SenseVoiceSmall",
            },
        )
        assert r_stt_sf.status_code == 200
        assert r_stt_sf.json()["ok"] is True
        assert r_stt_sf.json()["model"] == "FunAudioLLM/SenseVoiceSmall"
        assert stt_posts[0]["url"].endswith("/audio/transcriptions")
        assert stt_posts[0]["headers"]["Authorization"] == "Bearer sk-sf-saved-secret"
        assert main_mod.cfg_mgr.config.api.stt_model == saved_stt_before
    finally:
        main_mod.cfg_mgr.config.api = orig_api
        main_mod.cfg_mgr.config.voice_out = orig_voice_out


def test_infer_stt_mode_and_resolve_stt(tmp_path: Path) -> None:
    from app.config import infer_stt_mode

    assert infer_stt_mode("doubao_speech", "volc.seedasr.sauc.duration") == "doubao_asr"
    assert infer_stt_mode("deepseek", "deepseek-asr") == "deepseek_asr"
    assert infer_stt_mode("dashscope", "qwen-omni-turbo") == "chat_audio"
    assert infer_stt_mode("gemini", "gemini-2.5-flash") == "chat_audio"
    assert infer_stt_mode("siliconflow", "FunAudioLLM/SenseVoiceSmall") == "transcriptions"
    assert infer_stt_mode("zhipu", "glm-asr") == "transcriptions"
    assert infer_stt_mode("custom", "gpt-4o-audio-preview", fallback_mode="transcriptions") == "chat_audio"
    assert infer_stt_mode("custom", "whisper-1", fallback_mode="chat_audio") == "transcriptions"
    assert infer_stt_mode("custom", "my-custom-audio-model", fallback_mode="chat_audio") == "chat_audio"

    # Even if saved stt_mode is stale/mismatched, resolve_stt() corrects it automatically
    mgr = ConfigManager(path=tmp_path / "cfg_stt.json")
    cases = [
        ("doubao_speech", "volc.seedasr.sauc.duration", "transcriptions", "doubao_asr"),
        ("deepseek", "deepseek-asr", "transcriptions", "deepseek_asr"),
        ("dashscope", "qwen-omni-turbo", "deepseek_asr", "chat_audio"),
        ("gemini", "gemini-2.5-flash", "transcriptions", "chat_audio"),
        ("siliconflow", "FunAudioLLM/SenseVoiceSmall", "deepseek_asr", "transcriptions"),
        ("zhipu", "glm-asr", "chat_audio", "transcriptions"),
    ]
    for prov, model, stale_mode, expected_mode in cases:
        mgr.update({"api": {"stt_provider": prov, "stt_model": model, "stt_mode": stale_mode}})
        _, _, got_model, got_mode = mgr.resolve_stt()
        assert got_model == model
        assert got_mode == expected_mode


def test_builtin_model_catalog_and_free_budget_preset() -> None:
    from app.config import COMBO_PRESETS, PROVIDER_PRESETS

    ds_llm = PROVIDER_PRESETS["deepseek"]["recommended_llm"]
    assert "deepseek-pro" in ds_llm
    assert "deepseek-chat" not in ds_llm

    db_stt_models = [item["model"] for item in PROVIDER_PRESETS["doubao_speech"]["recommended_stt"]]
    assert "volc.bigasr.auc_turbo" not in db_stt_models
    assert "volc.seedasr.sauc.duration" in db_stt_models

    zp = PROVIDER_PRESETS["zhipu"]
    assert "glm-4.7-flash" in zp["recommended_llm"]
    assert "glm-4.6v-flash" in zp["recommended_vlm"]
    assert zp["model_notes"]["glm-4.7-flash"] == "免费"
    assert zp["model_notes"]["glm-4.6v-flash"] == "免费"

    free_budget = next(c for c in COMBO_PRESETS if c["id"] == "free_budget")
    assert free_budget["llm_provider"] == "zhipu"
    assert free_budget["llm_model"] == "glm-4.7-flash"
    assert free_budget["vlm_provider"] == "zhipu"
    assert free_budget["vlm_model"] == "glm-4.6v-flash"
    assert free_budget["stt_provider"] == "siliconflow"
    assert free_budget["stt_model"] == "FunAudioLLM/SenseVoiceSmall"


def test_pre_release_security_redaction_and_doubao_key_presence(tmp_path: Path) -> None:
    from app.security import redact_secrets

    gemini_redacted = redact_secrets("Gemini error with key AIzaSyDummyGoogleGeminiKey1234567890 in query")
    assert "AIzaSyDummyGoogleGeminiKey1234567890" not in gemini_redacted
    assert "AIza****" in gemini_redacted

    volc_redacted = redact_secrets(
        "headers X-Api-Key: volc-live-secret-999 and X-Api-Access-Key=tok-secret-888 failed"
    )
    assert "volc-live-secret-999" not in volc_redacted
    assert "tok-secret-888" not in volc_redacted
    assert "X-Api-Key: ****" in volc_redacted
    assert "X-Api-Access-Key=****" in volc_redacted

    mgr = ConfigManager(path=tmp_path / "cfg_doubao_key.json")
    assert mgr.has_any_api_key() is False
    mgr.config.voice_out.doubao_tts_access_key = "db-only-key"
    assert mgr.has_any_api_key() is True
