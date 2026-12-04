from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigManager
from app.logger import AppLogger
from app.security import DPAPI_PREFIX, get_session_token
from app.services import env_check
from app.ws_hub import WsHub


def _fake_services(
    *,
    using_eslav: bool = True,
    ocr_loaded: bool = True,
    vmic_resolved: int | None = 1,
    vmic_preflight_exc: Exception | None = None,
    has_virtual_out: bool = True,
    listener_alive: bool = True,
) -> tuple[SimpleNamespace, SimpleNamespace, SimpleNamespace, SimpleNamespace]:
    local_ocr = SimpleNamespace(
        _engine=object() if ocr_loaded else None,
        using_eslav=using_eslav,
    )
    ocr_svc = SimpleNamespace(
        local_ocr=local_ocr,
        list_monitors=lambda: [
            {"index": 0, "label": "虚拟全桌面", "left": 0, "top": 0, "width": 2560, "height": 1440},
            {"index": 1, "label": "显示器 1", "left": 0, "top": 0, "width": 2560, "height": 1440},
        ],
    )
    audio_in_svc = SimpleNamespace(
        _vad=SimpleNamespace(available=True, error=""),
        _denoiser=SimpleNamespace(available=True, error=""),
        list_loopback_devices=lambda: [
            {"index": 2, "name": "耳机 [Loopback]", "channels": 2, "sample_rate": 48000, "is_default": True}
        ],
    )

    def _preflight(_idx: int) -> None:
        if vmic_preflight_exc is not None:
            raise vmic_preflight_exc

    outputs = [{"index": 0, "raw_name": "扬声器", "is_virtual_mic": False}]
    if has_virtual_out:
        outputs.append({"index": 1, "raw_name": "CABLE Input (VB-Audio Virtual Cable)", "is_virtual_mic": True})

    voice_out_svc = SimpleNamespace(
        list_io_devices=lambda: {
            "inputs": [{"index": 0, "raw_name": "默认麦克风", "is_default": True}],
            "outputs": outputs,
        },
        _resolve_device=lambda idx, name, kind, allow_default_fallback=True: (
            0 if kind == "input" else vmic_resolved
        ),
        _preflight_virtual_mic=_preflight,
    )
    hotkey_svc = SimpleNamespace(
        _listener=SimpleNamespace(is_alive=lambda: listener_alive) if listener_alive else None,
    )
    return ocr_svc, audio_in_svc, voice_out_svc, hotkey_svc


def _items_by_id(report: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for grp in report["groups"]:
        for item in grp["items"]:
            out[item["id"]] = item
    return out


def test_env_check_detects_fake_ip_proxy_and_never_leaks_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    secret_ds = "sk-deepseek-fake-secret-999999"
    secret_db = "volc-doubao-fake-secret-888888"
    mgr.update(
        {
            "api": {
                "preset": "deepseek",
                "llm_provider": "deepseek",
                "stt_provider": "deepseek",
                "providers": {
                    "deepseek": {"api_key": secret_ds},
                    "doubao_speech": {"api_key": secret_db},
                },
            },
            "voice_out": {
                "tts_engine": "doubao_tts",
                "doubao_tts_resource_id": "seed-tts-3.0",
                "virtual_mic_device_index": 1,
                "virtual_mic_device_name": "CABLE Input",
            },
        }
    )

    def _fake_probe(host: str, port: int, *, use_tls: bool, timeout: float = 3.5) -> dict:
        if host == "voice.cn-beijing.volces.com":
            return {"ok": True, "error": "", "ips": ["198.18.0.160"], "fake_ip": True, "latency_ms": 1320}
        if host == "api.deepseek.com":
            return {"ok": True, "error": "", "ips": ["116.205.40.1"], "fake_ip": False, "latency_ms": 42}
        if host == "speech.platform.bing.com":
            return {"ok": False, "error": "ConnectTimeout", "ips": [], "fake_ip": False, "latency_ms": 3500}
        return {"ok": True, "error": "", "ips": ["1.2.3.4"], "fake_ip": False, "latency_ms": 80}

    monkeypatch.setattr(env_check, "_probe_tcp_tls_endpoint", _fake_probe)
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)

    logger = AppLogger(WsHub(), log_dir=tmp_path / "logs")
    try:
        ocr_svc, audio_in_svc, voice_out_svc, hotkey_svc = _fake_services()
        report = asyncio.run(
            env_check.run_environment_check(
                mgr, ocr_svc, audio_in_svc, voice_out_svc, hotkey_svc, logger, check_network=True
            )
        )
    finally:
        logger.close()

    serialized = json.dumps(report, ensure_ascii=False)
    assert secret_ds not in serialized
    assert secret_db not in serialized

    items = _items_by_id(report)
    assert items["local_ocr"]["status"] == "ok"
    assert items["virtual_mic"]["status"] == "ok"
    assert items["api_keys"]["status"] == "ok"
    assert items["local_auth"]["status"] == "ok"
    assert items["net:api.deepseek.com:443"]["status"] == "ok"
    assert items["net:voice.cn-beijing.volces.com:443"]["status"] == "warn"
    assert "DIRECT" in (items["net:voice.cn-beijing.volces.com:443"]["action_hint"] or "")
    # 非当前使用的备用端点连接失败只记 warn，不记 error。
    assert items["net:speech.platform.bing.com:443"]["status"] == "warn"
    total = report["summary"]["ok"] + report["summary"]["warn"] + report["summary"]["error"]
    assert total == report["summary"]["total"]


def test_env_check_reports_disabled_vmic_degraded_ocr_and_broken_dpapi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "api": {
                    "preset": "deepseek",
                    "providers": {"deepseek": {"api_key": DPAPI_PREFIX + "QUJDREVGRw=="}},
                },
                "voice_out": {
                    "virtual_mic_device_index": 1,
                    "virtual_mic_device_name": "CABLE Input",
                },
            }
        ),
        encoding="utf-8",
    )
    mgr = ConfigManager(path=cfg_path)
    monkeypatch.setenv("TACTRANS_DISABLE_AUTH", "1")

    logger = AppLogger(WsHub(), log_dir=tmp_path / "logs")
    try:
        ocr_svc, audio_in_svc, voice_out_svc, hotkey_svc = _fake_services(
            using_eslav=False,
            vmic_preflight_exc=RuntimeError("PaErrorCode -9992"),
            listener_alive=False,
        )
        report = asyncio.run(
            env_check.run_environment_check(
                mgr, ocr_svc, audio_in_svc, voice_out_svc, hotkey_svc, logger, check_network=False
            )
        )
    finally:
        logger.close()

    items = _items_by_id(report)
    assert report["network_checked"] is False
    assert not any(k.startswith("net:") for k in items)
    assert items["local_ocr"]["status"] == "warn"
    assert items["virtual_mic"]["status"] == "error"
    assert items["virtual_mic"]["action_tab"] == "audio"
    assert items["dpapi_vault"]["status"] == "error"
    assert items["dpapi_vault"]["action_tab"] == "api"
    assert items["dpapi_vault"]["action_subtab"] == "keys"
    assert items["api_keys"]["status"] == "error"
    assert items["local_auth"]["status"] == "warn"
    assert items["hotkeys"]["status"] == "warn"


def test_env_check_endpoint_requires_session_token(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.main as main

    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    probe_spy = Mock(side_effect=AssertionError("network=0 不应发起网络探测"))
    monkeypatch.setattr(env_check, "_probe_tcp_tls_endpoint", probe_spy)

    client = TestClient(main.app, base_url="http://127.0.0.1:18765")
    resp_unauth = client.get("/api/env-check?network=0")
    assert resp_unauth.status_code == 401

    resp_ok = client.get(
        "/api/env-check?network=0",
        headers={"X-TacTrans-Token": get_session_token()},
    )
    assert resp_ok.status_code == 200
    body = resp_ok.json()
    assert body["network_checked"] is False
    assert "summary" in body and "groups" in body and "system" in body
    probe_spy.assert_not_called()
