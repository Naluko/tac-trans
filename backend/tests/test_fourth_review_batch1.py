"""第四轮审查批次 1 回归测试：安全边界、脱敏、URL 校验、配置原子落盘与构建脚本。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.config as cfg_mod
from app.config import ConfigManager, validate_api_base_url
from app.desktop import _DesktopBridge
from app.providers.doubao_auth import doubao_auth_headers
from app.security import DPAPI_PREFIX, get_session_token, is_valid_session_token, redact_secrets


def test_cors_spa_token_and_middleware_order(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TACTRANS_SKIP_PREWARM", "1")
    monkeypatch.delenv("TACTRANS_DISABLE_AUTH", raising=False)
    import app.main as main_mod

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text(
        "<!doctype html><html><head><title>TacTrans</title></head><body></body></html>",
        encoding="utf-8",
    )
    monkeypatch.setattr(main_mod, "FRONTEND_DIST", dist_dir)
    monkeypatch.setattr(main_mod, "_FRONTEND_DIST_RESOLVED", dist_dir.resolve())
    monkeypatch.setattr(main_mod, "_INDEX_HTML_CACHE", None)

    token = get_session_token()
    client = TestClient(main_mod.app, base_url="http://127.0.0.1:18765")

    # 1. 跨端口 Origin 访问 GET / 不得返回 ACAO 头，且不得注入明文会话令牌
    resp_cross = client.get("/", headers={"Origin": "http://localhost:9999"})
    assert resp_cross.status_code == 200
    assert "access-control-allow-origin" not in {k.lower() for k in resp_cross.headers}
    assert token not in resp_cross.text

    # 2. 非导航 Sec-Fetch-Mode（如 fetch/cors）不得拿到会话令牌
    resp_fetch = client.get("/", headers={"Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "cross-site"})
    assert resp_fetch.status_code == 200
    assert token not in resp_fetch.text

    # 3. 同源导航仍注入令牌
    resp_nav = client.get("/", headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-origin"})
    assert resp_nav.status_code == 200
    assert token in resp_nav.text

    # 4. TrustedHost 位于最外层，非法 Host 即使带坏 Token 也由最外层返回 400
    evil_client = TestClient(main_mod.app, base_url="http://evil.attacker.com:18765")
    resp_evil = evil_client.get("/api/bootstrap", headers={"X-TacTrans-Token": "invalid"})
    assert resp_evil.status_code == 400


def test_non_ascii_token_and_secret_redaction_and_url_validation() -> None:
    # 1. 非 ASCII Token 返回 False，不得抛 TypeError
    assert is_valid_session_token("测试令牌") is False
    assert is_valid_session_token("ééé") is False

    # 2. JSON 与 Python dict 中的非 sk- 密钥均应被脱敏
    samples = [
        '{"api_key": "volc-secret-uuid-123456"}',
        "{'X-Api-Key': 'volc-secret-9999', 'X-Api-Access-Key': 'acc-secret-8888'}",
        '{"X-Api-Key": "12345678-1234-1234-1234-1234567890ab"}',
    ]
    for s in samples:
        masked = redact_secrets(s)
        assert "volc-secret" not in masked
        assert "acc-secret" not in masked
        assert "12345678-1234" not in masked
        assert "****" in masked

    # 3. validate_api_base_url 拒绝控制字符、反斜杠、userinfo、query/fragment 与越界端口
    bad_urls = [
        "https://evil.com\\@api.deepseek.com/v1",
        "https://api.deepseek.com/v1\r\nX-Test: 1",
        "https://user:pass@api.deepseek.com/v1",
        "https://api.deepseek.com/v1?api_key=leak",
        "https://api.deepseek.com/v1#frag",
        "https://api.deepseek.com:999999/v1",
    ]
    for u in bad_urls:
        with pytest.raises(ValueError):
            validate_api_base_url(u)

    # 4. doubao_auth_headers 校验空 token、控制字符并生成 X-Api-Key
    with pytest.raises(ValueError):
        doubao_auth_headers("   ")
    with pytest.raises(ValueError):
        doubao_auth_headers("tok\nen")
    assert doubao_auth_headers("valid_tok") == {"X-Api-Key": "valid_tok"}


def test_config_save_atomic_on_replace_failure_and_legacy_doubao_auth_migration(tmp_path: Path, monkeypatch) -> None:
    cfg_path = tmp_path / "config.json"
    broken_cipher = DPAPI_PREFIX + "QUJDREVGRw=="
    cfg_path.write_text(
        json.dumps(
            {
                "api": {"preset": "deepseek", "providers": {"deepseek": {"api_key": broken_cipher}}},
                "voice_out": {
                    "doubao_tts_auth_mode": "legacy_app",
                    "doubao_tts_app_id": "123456",
                    "doubao_tts_access_key": "legacy-tok",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    mgr = ConfigManager(path=cfg_path)
    # 显式旧鉴权不能迁移为新版密钥，需引导用户重新填写。
    assert mgr.config.api.providers["doubao_speech"].api_key == ""
    assert mgr.resolve_doubao_speech()[1] == ""
    assert any("X-Api-Key" in msg for msg in mgr.load_warnings)
    migrated_raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "doubao_tts_access_key" not in migrated_raw["voice_out"]
    assert "provider:deepseek" in mgr._preserved_ciphertexts

    # 2. 落盘时 os.replace 失败不得污染内存配置，也不得丢弃坏密文保护
    monkeypatch.setattr(cfg_mod.os, "replace", lambda *a, **kw: (_ for _ in ()).throw(PermissionError("locked")))
    monkeypatch.setattr("time.sleep", lambda *_: None)
    with pytest.raises(PermissionError):
        mgr.update({"target_language": "ru", "api": {"providers": {"deepseek": {"api_key": ""}}}})
    assert mgr.config.target_language == "en"
    assert "provider:deepseek" in mgr._preserved_ciphertexts

    # 3. 恢复 os.replace 后通过清空顶层 api.api_key 也应清理 provider:<active> 坏密文槽位
    monkeypatch.undo()
    mgr.update({"api": {"api_key": ""}})
    assert "provider:deepseek" not in mgr._preserved_ciphertexts
    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["api"]["providers"]["deepseek"]["api_key"] == ""


def test_desktop_bridge_origin_check_and_ps1_bom() -> None:
    class FakeWindow:
        def __init__(self, url: str) -> None:
            self._url = url

        def get_current_url(self) -> str:
            return self._url

    token = get_session_token()
    bridge_ok = _DesktopBridge(FakeWindow("http://127.0.0.1:18765/index.html"), "http://127.0.0.1:18765")
    assert bridge_ok.get_session_token() == token

    bridge_evil = _DesktopBridge(FakeWindow("https://evil.example/"), "http://127.0.0.1:18765")
    assert bridge_evil.get_session_token() == ""

    root = Path(__file__).resolve().parents[2]
    for name in ("start.ps1", "restart.ps1", "build_release.ps1"):
        p = root / name
        if name == "build_release.ps1" and not p.exists():
            continue
        assert p.read_bytes().startswith(b"\xef\xbb\xbf"), f"{name} 必须包含 UTF-8 BOM"
        if sys.platform != "win32":
            continue
        # 使用 Windows 自带的 5.1 解析器逐个检查，不运行脚本或启动设备。
        res = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                '$ErrorActionPreference="Stop"; if ($PSVersionTable.PSVersion.ToString(2) -ne "5.1") {exit 2}; '
                f'$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path {name}),'
                '[ref]$t,[ref]$e);if($e){$e | Out-String | Write-Error; exit 1}',
            ],
            cwd=root,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stderr
