"""第五轮定稿修复：所有凭证、网络、设备及配置均使用隔离替身。"""
import asyncio
import gc
import json
import shutil
import subprocess
import sys
import threading
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from app import security
from app.config import AppConfig, ConfigManager
from app.desktop import _DesktopBridge
from app.providers import llm, stt, tts
from app.security import mask_secret
from app.services import audio_in, hotkeys, voice_out
from app.services.local_ocr import LocalOcrEngine
from app.ws_hub import WsHub


@pytest.mark.parametrize('scope', ['api', 'custom', 'llm_override', 'vlm_override', 'stt_override', 'fish'])
@pytest.mark.parametrize('intent', ['omitted', 'masked', 'same'])
def test_retarget_key_intent(tmp_path: Path, scope: str, intent: str) -> None:
    mgr = ConfigManager(tmp_path / 'config.json')
    old, new, key = 'https://old.example', 'https://new.example', 'fake-reentered-key'

    def patch(url: str, fields: dict) -> dict:
        if scope == 'fish':
            return {'voice_out': {'fish_tts_base_url': url, **{'fish_tts_' + k: v for k, v in fields.items()}}}
        if scope.endswith('_override'):
            return {'api': {scope: {'base_url': url, **fields}}}
        cred = {'base_url': url, **(fields if scope == 'custom' else {})}
        return {'api': {'preset': 'custom', 'base_url': url, 'providers': {'custom': cred},
                        **(fields if scope == 'api' else {})}}

    mgr.update(patch(old, {'api_key': key}))
    fields = {} if intent == 'omitted' else {'api_key': mask_secret(key) if intent == 'masked' else key}
    mgr.update(patch(new, fields))
    cfg = ConfigManager(mgr.path).config
    expected = key if intent == 'same' else ''
    if scope == 'fish':
        assert cfg.voice_out.fish_tts_api_key == expected
    elif scope.endswith('_override'):
        assert getattr(cfg.api, scope).api_key == expected
    else:
        assert cfg.api.api_key == cfg.api.providers['custom'].api_key == expected


@pytest.mark.parametrize('provider_mode,voice_mode,provider_key,expected', [
    ('legacy_app', '', 'dpapi:QUJDREVGRw==', ''), ('legacy_app', 'legacy_app', 'fake-old', ''),
    ('api_key', 'legacy_app', 'fake-independent', 'fake-independent'), ('', 'api_key', '', 'fake-voice'),
    ('', '', '', 'fake-voice'), ('', 'legacy_app', '', ''),
])
def test_doubao_upgrade_auth_boundary(tmp_path: Path, provider_mode: str, voice_mode: str,
                                      provider_key: str, expected: str) -> None:
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'api': {'preset': 'doubao_speech', 'api_key': provider_key or 'fake-voice',
        'providers': {'doubao_speech': {'api_key': provider_key, 'auth_mode': provider_mode}}},
        'voice_out': {'doubao_tts_auth_mode': voice_mode,
                      'doubao_tts_access_key': 'fake-voice' if voice_mode or not provider_mode else ''}}), encoding='utf-8')
    mgr = ConfigManager(path)
    legacy = 'legacy_app' in (voice_mode, provider_mode)
    assert any('X-Api-Key' in msg for msg in mgr.load_warnings) == legacy
    assert mgr.resolve_doubao_speech()[1] == expected
    assert ConfigManager(path).resolve_doubao_speech()[1] == expected
    assert 'provider:doubao_speech' not in mgr._preserved_ciphertexts
    assert 'legacy_app' not in path.read_text(encoding='utf-8')


def test_probe_empty_is_not_override_inheritance(tmp_path: Path) -> None:
    mgr = ConfigManager(tmp_path / 'config.json')
    mgr.update({'api': {'api_key': 'fake-key', 'llm_override': {'enabled': True, 'api_key': ''}}})
    target, key, _ = mgr.resolve_llm()
    for value in (None, mask_secret(key)):
        assert mgr.probe_target('llm', api_key=value) == (target, 'fake-key')
        with pytest.raises(ValueError, match='API Key'):
            mgr.probe_target('llm', base_url='https://other.example', api_key=value)
    for value in ('', '   '):
        with pytest.raises(ValueError, match='API Key'):
            mgr.probe_target('llm', api_key=value)


def test_logger_late_callback_does_not_reopen_file(tmp_path: Path) -> None:
    from app.logger import AppLogger
    from app.ws_hub import WsHub

    logger = AppLogger(WsHub(), log_dir=tmp_path)
    logger.info('测试', '首次写入')
    logger.close()
    path = tmp_path / 'tactrans.log'
    path.unlink()
    logger.info('测试', '迟到的回调')
    assert not path.exists()
    assert logger._ensure_file_logger() is None
    logger.reopen()
    logger.info('测试', '重新打开')
    logger.close()
    assert '重新打开' in path.read_text(encoding='utf-8')


@pytest.mark.parametrize('action', ['unrelated', 'edited_then_cleared', 'retarget'])
def test_settings_save_protected_ciphertexts(tmp_path: Path, action: str) -> None:
    from copy import deepcopy

    bad = 'dpapi:QUJDREVGRw=='
    path = tmp_path / 'config.json'
    scopes = ('llm_override', 'vlm_override', 'stt_override')
    path.write_text(json.dumps({'api': {'preset': 'custom', 'base_url': 'https://a.example', 'api_key': bad,
        'providers': {'custom': {'base_url': 'https://a.example', 'api_key': bad}},
        **{k: {'api_key': bad, 'base_url': 'https://a.example'} for k in scopes}},
        'voice_out': {'fish_tts_api_key': bad, 'fish_tts_base_url': 'https://a.example'}}), encoding='utf-8')
    mgr = ConfigManager(path)
    saved = mgr.public_dump()
    draft = deepcopy(saved)
    draft['target_language'] = 'ru'
    edits = []

    def slots(config: dict) -> list[tuple[dict, str]]:
        api = config['api']
        return [(s, 'api_key') for s in [api, api['providers']['custom'], *(api[k] for k in scopes)]] + [
            (config['voice_out'], 'fish_tts_api_key')]

    if action == 'edited_then_cleared':
        typed = deepcopy(draft)
        for owner, field in slots(typed):
            owner[field] = 'fake-typed'
        edits.append(typed)
    elif action == 'retarget':
        for owner, field in slots(draft):
            owner[field.replace('api_key', 'base_url')] = 'https://b.example'
    edits.append(draft)
    # 通过实际 React 设置回调生成请求体，再交给与 PUT 相同的持久化路径。
    frontend = Path(__file__).resolve().parents[2] / 'frontend'
    proc = subprocess.run(['node', 'tests/captureSettingsDraft.cjs'], cwd=frontend, check=True,
                          input=json.dumps({'config': saved, 'saveEdits': edits}), encoding='utf-8', capture_output=True)
    body = json.loads(proc.stdout)['save']
    for owner, field in slots(body):
        if action == 'edited_then_cleared':
            assert owner[field] == ''
        else:
            assert field not in owner
    mgr.update(body)
    for owner, field in slots(json.loads(path.read_text(encoding='utf-8'))):
        assert owner[field] == (bad if action == 'unrelated' else '')


def test_example_and_hotkey_layout_match_current_contracts() -> None:
    root = Path(__file__).resolve().parents[2]
    providers = json.loads((root / 'config.example.json').read_text(encoding='utf-8'))['api']['providers']
    assert all(set(cred) == {'base_url', 'api_key'} for cred in providers.values())
    game = (root / 'frontend/src/components/settings/GameHotkeyTab.tsx').read_text(encoding='utf-8')
    assert 'sm:col-span-2">CapsLock' in game


@pytest.fixture
def fifth_mgr(tmp_path):
    return ConfigManager(tmp_path / 'config.json')


@pytest.mark.parametrize('path', ['db2', 'db3', 'fish', 'deepseek', 'chat', 'models', 'asr', 'ds_asr', 'ws'])
@pytest.mark.parametrize('bad', ['prefix\r\nsuffix', 'prefix suffix', 'prefix,suffix', 'prefix\x7f', '\tprefix'])
def test_fifth_invalid_header_before_transport(fifth_mgr, monkeypatch, path, bad):
    # 真实请求完全不可达；显式统计传输调用，避免把网络异常误判为本地校验。
    transport = Mock(post=AsyncMock(side_effect=AssertionError('不应发送 POST')),
                     get=AsyncMock(side_effect=AssertionError('不应发送 GET')))
    for mod in (llm, stt, tts):
        monkeypatch.setattr(mod, 'get_http_client', lambda: transport)
    ws = Mock(side_effect=AssertionError('不应连接 WS'))
    monkeypatch.setattr(stt, '_ws_connect', ws)
    speech = tts.TtsClient(fifth_mgr)
    chat = llm.LlmClient(fifth_mgr)
    recog = stt.SttClient(fifth_mgr, chat)
    url = 'https://example.invalid'
    calls = {
        'db2': lambda: speech._synthesize_doubao_v2('t', bad, 'v'),
        'db3': lambda: speech._synthesize_doubao_v3('t', bad, 'v'),
        'fish': lambda: speech._synthesize_fish('t', api_key=bad),
        'deepseek': lambda: speech._synthesize_deepseek('t', 'v', base_url='https://api.deepseek.com', api_key=bad),
        'chat': lambda: chat._post_chat(url, bad, {}),
        'models': lambda: chat.list_models(base_url=url, api_key=bad),
        'asr': lambda: recog._transcribe_http_asr(b'x', base_url=url, api_key=bad, model='m', stt_mode='transcriptions'),
        'ds_asr': lambda: recog._transcribe_http_asr(b'x', base_url=url, api_key=bad, model='m', stt_mode='deepseek_asr'),
        'ws': lambda: recog._transcribe_doubao_asr(b'x', 'volc.seedasr.sauc.duration', cred_override=(url, bad)),
    }
    with pytest.raises(ValueError) as err:
        asyncio.run(calls[path]())
    assert str(err.value) == 'API Key 含非法请求头字符'
    transport.post.assert_not_called()
    transport.get.assert_not_called()
    ws.assert_not_called()


@pytest.mark.parametrize('raw', [repr(b"ab cd, ef\\gh'ij\"kl\r\n"), repr('Bearer ab cd, ef\n'), "'ab cd, ef'"])
def test_fifth_redact_entire_header_literal(raw):
    assert security.redact_secrets(f'Illegal header value {raw}; retry') == 'Illegal header value <redacted>; retry'


@pytest.mark.parametrize('engine', ['fish', 'doubao', 'edge', 'deepseek'])
def test_fifth_only_selected_tts_draft_parsed(fifth_mgr, monkeypatch, engine):
    client = tts.TtsClient(fifth_mgr)
    synth = AsyncMock(return_value=(np.ones(1), 16000))
    monkeypatch.setattr(client, '_synthesize_' + engine, synth)
    # 未选中的引擎包含坏 URL 或坏数值，不能影响严格试听。
    kwargs = dict(fish_overrides={'fish_tts_speed': '坏'}, doubao_overrides={'doubao_tts_pitch': '坏'},
                  deepseek_overrides={'deepseek_tts_base_url': '坏'})
    if engine != 'edge':
        kwargs[engine + '_overrides'] = {engine + '_tts_api_key': 'fake-key'}
    asyncio.run(client.synthesize_pcm('t', tts_engine=engine + '_tts', strict_engine=True, **kwargs))
    synth.assert_awaited_once()


@pytest.mark.parametrize('bad_url', [False, True])
def test_fifth_edge_deepseek_fallback(fifth_mgr, monkeypatch, bad_url):
    client = tts.TtsClient(fifth_mgr)
    audio = (np.ones(1), 16000)
    ds = AsyncMock(return_value=audio)
    sapi = Mock(return_value=audio)
    monkeypatch.setattr(client, '_synthesize_edge', AsyncMock(side_effect=RuntimeError('离线')))
    monkeypatch.setattr(client, '_synthesize_deepseek', ds)
    monkeypatch.setattr(client, '_windows_sapi_fallback', sapi)
    monkeypatch.setattr(tts.sys, 'platform', 'win32')
    url = '非法地址' if bad_url else 'https://api.deepseek.com/v1'
    asyncio.run(client.synthesize_pcm('t', voice='en-US-AriaNeural', tts_engine='edge_tts',
                deepseek_overrides={'deepseek_tts_base_url': url, 'deepseek_tts_api_key': 'draft-key'}))
    if bad_url:
        sapi.assert_called_once_with('t')
        ds.assert_not_awaited()
    else:
        ds.assert_awaited_once_with('t', 'stella', base_url=url, api_key='draft-key')
        sapi.assert_not_called()


@pytest.mark.parametrize('engine', ['fish', 'doubao', 'deepseek'])
def test_fifth_cache_scoped_to_endpoint_and_account(fifth_mgr, monkeypatch, engine):
    client = tts.TtsClient(fifth_mgr)
    synth = AsyncMock(return_value=(np.ones(1), 16000))
    monkeypatch.setattr(client, '_synthesize_' + engine, synth)
    monkeypatch.setattr(client, '_synthesize_edge', AsyncMock(side_effect=AssertionError('不应降级')))
    prefix = engine + '_tts_'
    # 使用同一官方域名的不同路径，兼容 DeepSeek 的官方域名检查。
    for route, key, count in [('a', 'fake-first', 1), ('a/', 'fake-first', 1),
                              ('b', 'fake-first', 2), ('b', 'fake-second', 3)]:
        draft = {prefix + 'base_url': 'https://api.deepseek.com/' + route, prefix + 'api_key': key}
        if engine == 'doubao':
            draft['doubao_tts_resource_id'] = 'seed-tts-2.0'
        asyncio.run(client.synthesize_pcm('t', tts_engine=engine + '_tts', **{engine + '_overrides': draft}))
        assert synth.await_count == count
    assert not any(secret in repr(list(client._cache)) for secret in ('fake-first', 'fake-second'))


@pytest.mark.parametrize('status', [401, 403])
def test_fifth_doubao_auth_guidance(status):
    for hint in [stt._format_doubao_asr_error(status, '拒绝', 'resource', status),
                 tts._format_doubao_error(status, status, '拒绝')]:
        assert 'X-Api-Key' in hint and '切换鉴权模式' not in hint
        assert ('资源 ID' in hint) == (status == 403)


@pytest.mark.parametrize('timeout', [False, True])
@pytest.mark.parametrize('cleanup_error', [False, True])
def test_fifth_sauc_reaps_both_tasks(fifth_mgr, monkeypatch, timeout, cleanup_error):
    async def scenario():
        tasks = set()
        ready = asyncio.Event()
        unhandled = []
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: unhandled.append(context))

        async def block():
            tasks.add(asyncio.current_task())
            if len(tasks) == 2:
                ready.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                if cleanup_error:
                    raise RuntimeError('模拟子任务关闭失败') from None
                raise

        class Socket:
            async def send(self, frame):
                if frame[1] >> 4 == 2:  # 首次配置帧放行，音频帧阻塞。
                    await block()

            async def recv(self):
                if not hasattr(self, 'acked'):
                    self.acked = True
                    return 'ack'
                await block()

        @asynccontextmanager
        async def connect(*args, **kwargs):
            yield Socket()

        monkeypatch.setattr(stt, '_ws_connect', connect)
        client = stt.SttClient(fifth_mgr, llm.LlmClient(fifth_mgr))
        # 通过事件精确卡在两个子任务都挂起时，再取消或触发外层超时。
        boundary = asyncio.timeout(None)

        async def recognize():
            async with boundary:
                return await client._transcribe_doubao_sauc_nostream(
                    b'x', 'resource', base_url='https://example.invalid', token='fake')

        parent = asyncio.create_task(recognize())
        await asyncio.wait_for(ready.wait(), 2)
        if timeout:
            boundary.reschedule(asyncio.get_running_loop().time())
        else:
            parent.cancel()
        with pytest.raises(TimeoutError if timeout else asyncio.CancelledError):
            await parent
        assert all(task.done() for task in tasks)
        if not cleanup_error:
            assert all(task.cancelled() for task in tasks)
        # 释放最后的引用；未取回的子任务异常会报告给本次事件循环。
        tasks.clear()
        del parent
        await asyncio.sleep(0)
        gc.collect()
        assert not unhandled

    asyncio.run(scenario())


@pytest.mark.parametrize(('raw', 'expected'), [('', ''), ('   ', ''), (' ab****cd ', 'ab****cd')])
def test_fifth_header_secret_keeps_empty_and_mask(raw, expected):
    assert security.validate_header_secret(raw) == expected


def test_fifth_truncated_header_literal_masks_until_end():
    # 错误预览可能正好截断在转义符处，不应因缺失闭引号而漏掉尾部。
    assert security.redact_secrets("Illegal header value b'head, tail" + chr(92)) == 'Illegal header value <redacted>'


_FIFTH_ROOT = Path(__file__).resolve().parents[2]


def test_fifth_bridge_only_serves_bound_origin(monkeypatch):
    monkeypatch.setattr("app.desktop.get_session_token", lambda: "fake-desktop-token")
    bridge = _DesktopBridge()
    assert bridge.get_session_token() == ""
    # pywebview 仅暴露非下划线开头的属性；绑定方法不能出现在该集合中。
    assert [name for name in dir(bridge) if not name.startswith("_")] == ["get_session_token"]
    origin = "http://127.0.0.1:18765"
    window = Mock()
    assert _DesktopBridge(window, "").get_session_token() == ""
    bridge._attach(window, origin)
    window.get_current_url.return_value = origin + "/index.html?q=1"
    assert bridge.get_session_token() == "fake-desktop-token"
    for url in ("", "about:blank", "https://127.0.0.1:18765", "http://other:18765",
                "http://127.0.0.1:18766", "http://127.0.0.1:bad"):
        window.get_current_url.return_value = url
        assert bridge.get_session_token() == ""
    window.get_current_url.side_effect = RuntimeError("窗口已关闭")
    assert bridge.get_session_token() == ""


@pytest.mark.parametrize("failure", ["constructor", "lazy_rec", None])
def test_fifth_strict_ocr(monkeypatch, failure):
    # 模拟实际的延迟加载：构造器成功不等于识别模型能加载。
    preferred, fallback = Mock(), Mock()
    factory = Mock(side_effect=lambda **kw: preferred if kw else fallback)
    if failure == "constructor":
        factory.side_effect = [OSError("模拟缺少模型"), OSError("模拟缺少模型"), fallback]
    elif failure == "lazy_rec":
        preferred._load_rec_model.side_effect = OSError("模拟缺少模型")
    monkeypatch.setitem(sys.modules, "rapidocr", SimpleNamespace(
        RapidOCR=factory, LangRec=SimpleNamespace(ESLAV="eslav"),
        OCRVersion=SimpleNamespace(PPOCRV5="v5"), ModelType=SimpleNamespace(MOBILE="mobile"),
    ))
    engine = LocalOcrEngine()
    if failure:
        with pytest.raises(OSError, match="模拟缺少模型"):
            engine._ensure_loaded(strict_eslav=True)
        assert factory.call_count == 1  # 发布校验不得构造默认引擎。
        assert engine._ensure_loaded() is fallback
        with pytest.raises(RuntimeError, match="ESLAV"):
            engine._ensure_loaded(strict_eslav=True)  # 旧的降级缓存也不能通过校验。
    else:
        assert engine._ensure_loaded(strict_eslav=True) is preferred
        assert engine._ensure_loaded() is preferred
        preferred._load_rec_model.assert_called_once_with()
    assert factory.call_args_list[0].kwargs["params"]["Rec.lang_type"] == "eslav"


def test_fifth_release_checks_model_before_packaging():
    script_path = _FIFTH_ROOT / "build_release.ps1"
    if not script_path.exists():
        pytest.skip("build_release.ps1 仅用于本地打包，未纳入仓库版本控制")
    script = script_path.read_text(encoding="utf-8-sig")
    check = script.index("_ensure_loaded(strict_eslav=True)")
    guard = script.index("if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }", check)
    pack = script.index("pyinstaller --noconfirm --clean")
    assert check < guard < pack
    assert 'uv run --offline --with "pyinstaller>=6.11.0"' in script


@pytest.fixture
def fifth_ps(tmp_path):
    if sys.platform != "win32":
        pytest.skip("仅 Windows PowerShell 脚本")
    # 在假仓库执行入口；不使用真实虚拟环境、配置、进程表或监听端口。
    root = tmp_path / "Tac.Trans demo"
    (root / "backend").mkdir(parents=True)
    (root / "frontend/node_modules").mkdir(parents=True)
    (root / "frontend/dist").mkdir()
    (root / "frontend/dist/index.html").touch()
    for name in ("start.ps1", "restart.ps1", "scripts/process-cleanup.ps1"):
        src = _FIFTH_ROOT / name
        assert src.read_bytes().startswith(b"\xef\xbb\xbf")
        (root / name).parent.mkdir(exist_ok=True)
        shutil.copy(src, root / name)

    def run(body):
        # 全部外部副作用均由函数遮蔽；即使被测脚本出现回归也不能强停真实 PID。
        harness = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
function uv { Write-Output "UV_AUTH:$env:TACTRANS_DISABLE_AUTH"; $global:LASTEXITCODE = 0 }
function pnpm { throw '不应构建前端' }
function Start-Process { }
function Get-CimInstance { $global:processes }
function Get-NetTCPConnection { if ($listener -and $listener -notin $global:stopped) { [pscustomobject]@{OwningProcess=$listener} } }
function Stop-Process { param($Id,[switch]$Force,$ErrorAction); $global:stopped += $Id }
function Start-Sleep { }
function Get-Process { }
$global:stopped = @()
''' + body
        path = root / "模拟.ps1"
        path.write_text(harness, encoding="utf-8-sig")
        res = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                              "-File", str(path)], cwd=root, capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        assert res.returncode == 0, res.stdout + res.stderr
        return res.stdout

    return run


@pytest.mark.parametrize("original", [None, "previous"])
def test_fifth_start_dev_auth_scope(fifth_ps, original):
    setup = ("Remove-Item Env:TACTRANS_DISABLE_AUTH -ErrorAction SilentlyContinue" if original is None
             else "$env:TACTRANS_DISABLE_AUTH = 'previous'")
    output = fifth_ps(setup + r'''
& .\start.ps1 -Dev
Write-Output "RESTORED:[$env:TACTRANS_DISABLE_AUTH]"
$env:TACTRANS_DISABLE_AUTH = '1'
& (Join-Path $PSScriptRoot 'start.ps1')
''')
    assert "UV_AUTH:1" in output.splitlines()
    assert f"RESTORED:[{original or ''}]" in output.splitlines()
    assert "UV_AUTH:" in output.splitlines()


def test_fifth_start_dev_restores_auth_on_error(fifth_ps):
    output = fifth_ps(r'''
$env:TACTRANS_DISABLE_AUTH = 'previous'
function uv { throw '模拟启动失败' }
try { & .\start.ps1 -Dev } catch { Write-Output "FAILED:$_" }
Write-Output "RESTORED:$env:TACTRANS_DISABLE_AUTH"
''')
    assert "FAILED:模拟启动失败" in output.splitlines()
    assert "RESTORED:previous" in output.splitlines()


@pytest.mark.parametrize("entry", ["start.ps1", "restart.ps1 -NoWindow"])
@pytest.mark.parametrize("foreign_listener", [False, True])
def test_fifth_cleanup_only_stops_own_processes(fifth_ps, entry, foreign_listener):
    output = fifth_ps(r'''
$backend = Join-Path $PSScriptRoot 'backend'
function FakeProc($id, $parent, $exe, $cmd) {
    [pscustomobject]@{ProcessId=$id; ParentProcessId=$parent; Name=[IO.Path]::GetFileName($exe); ExecutablePath=$exe; CommandLine=$cmd}
}
$app = 'uvicorn app.main:app --port 18765'
$global:processes = @(
    (FakeProc 51 52 "$backend\.venv\Scripts\python.exe" "python $app"),
    (FakeProc 52 0 'C:\other\python.exe' "python $app"),
    (FakeProc 53 0 "${backend}-old\python.exe" "`"${backend}-old\python.exe`" $app"),
    (FakeProc 54 0 'C:\other\uv.exe' "uv run --project `"$backend`" python -m app.desktop --port 18765"),
    (FakeProc 55 0 'C:\other\uv.exe' 'uv run python -m app.desktop --port 18765'),
    (FakeProc 57 0 'C:\other\python.exe' "python $app --note `"$backend\.venv\Scripts\python.exe`""),
    (FakeProc 58 0 'C:\other\uv.exe' "uv run python -m app.desktop --port 18765 --project `"$backend`""),
    (FakeProc 59 0 'C:\global\python.exe' "`"$backend\.venv\Scripts\python.exe`" $app"),
    (FakeProc 56 0 "$backend\.venv\Scripts\python.exe" 'python -m app.desktop --port 187650')
)
''' + f"$listener = {53 if foreign_listener else 51}\n& .\\{entry}\n" + r'''
Write-Output "EXIT:$LASTEXITCODE"
Write-Output "STOPPED:$(($stopped | Sort-Object -Unique) -join ',')"
exit 0
''')
    assert "STOPPED:51,54,59" in output.splitlines()
    if foreign_listener:
        assert "EXIT:1" in output.splitlines() and "端口 18765" in output
        assert "UV_AUTH:" not in output
    else:
        assert "EXIT:0" in output.splitlines()


def test_replaced_listener_cannot_control_new_ptt(monkeypatch) -> None:
    cfg = AppConfig()
    cfg.hotkeys.enabled = True
    cfg.hotkeys.ptt = "F8"
    svc = hotkeys.HotkeyService(SimpleNamespace(config=cfg), None, None, None, WsHub())
    joined_under_lock = []

    def listener(on_press, on_release):
        return SimpleNamespace(on_press=on_press, on_release=on_release, start=Mock(), stop=Mock(),
                               join=lambda timeout: joined_under_lock.append(svc._lock.locked()))

    monkeypatch.setattr(hotkeys.keyboard, "Listener", listener)
    start, stop = Mock(), Mock()
    monkeypatch.setattr(svc, "_start_ptt", start)
    monkeypatch.setattr(svc, "_stop_ptt", stop)
    svc.start()
    old = svc._listener
    svc.reload()
    new = svc._listener
    key, = hotkeys.keyboard.HotKey.parse("<f8>")
    # 模拟后端额外传入 injected 参数，且旧线程在新录音期间才送达 release。
    new.on_press(key, False)
    old.on_release(key, False)
    start.assert_called_once_with("channel_1")
    stop.assert_not_called()
    new.on_release(key)
    old.on_press(key)
    stop.assert_called_once_with()
    assert start.call_count == 1
    assert joined_under_lock == [False]


@pytest.mark.parametrize("closing", [True, False])
def test_queued_audio_on_close_or_stop(closing: bool) -> None:
    async def run() -> None:
        waiting = asyncio.Event()

        class Gate(asyncio.Semaphore):
            async def acquire(self):
                waiting.set()
                return await super().acquire()

        result = {"original": "hi", "translated": "你好", "latency_ms": 0, "model": "fake"}
        stt = SimpleNamespace(speech_to_translated=AsyncMock(return_value=result))
        hub = Mock(broadcast=AsyncMock())
        svc = audio_in.TeammateAudioService(None, stt, hub)
        svc.bind_loop(asyncio.get_running_loop())
        svc._stt_sem = Gate(0)
        svc._flush_utterance([np.ones(160, dtype=np.float32)])
        await asyncio.wait_for(waiting.wait(), 1)
        # 不释放信号量：close 必须主动回收排队任务；普通 stop 则应允许尾句完成。
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        if closing:
            svc.close()
        else:
            svc.stop()
            svc._stt_sem.release()
        done, pending = await asyncio.wait(tasks, timeout=1)
        assert not pending
        assert all(t.cancelled() or t.exception() is None for t in done)
        assert svc._in_flight == 0 and not svc._pending_futures
        assert stt.speech_to_translated.await_count == (0 if closing else 1)
        assert hub.record_history.call_count == (0 if closing else 1)
        assert hub.broadcast.await_count == (0 if closing else 1)

    asyncio.run(run())


def test_late_stt_result_after_close_is_discarded() -> None:
    async def run() -> None:
        started, release = asyncio.Event(), asyncio.Event()

        async def transcribe(*args, **kwargs):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass  # 模拟在取消时仍返回结果的第三方识别器。
            return {"original": "hi", "translated": "你好", "latency_ms": 0, "model": "fake"}

        hub = Mock(broadcast=AsyncMock())
        svc = audio_in.TeammateAudioService(None, SimpleNamespace(speech_to_translated=transcribe), hub)
        svc.bind_loop(asyncio.get_running_loop())
        svc._flush_utterance([np.ones(160, dtype=np.float32)])
        await asyncio.wait_for(started.wait(), 1)
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        svc.close()
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        hub.record_history.assert_not_called()
        hub.broadcast.assert_not_awaited()
        assert svc._in_flight == 0 and not svc._pending_futures

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["init", "terminate"])
def test_failed_audio_worker_can_restart(monkeypatch, stage: str) -> None:
    mgr = Mock(config=AppConfig())
    mgr.config.audio_in.vad_mode = "rms"
    mgr.config.audio_in.denoise_enabled = False
    hub = Mock()
    svc = audio_in.TeammateAudioService(mgr, None, hub)
    stopped = threading.Event()
    hub.emit_sync.side_effect = lambda event, data: (
        stopped.set() if event == "audio_in_status" and not data["running"] else None
    )
    dev = {"index": 1, "channels": 1, "sample_rate": 16000, "name": "模拟环回", "is_default": True}
    monkeypatch.setattr(svc, "list_loopback_devices", lambda: [dev])
    p = Mock()
    p.open.side_effect = OSError("模拟打开流失败")
    p.terminate.side_effect = OSError("模拟终止失败")
    factory = Mock(side_effect=OSError("模拟初始化失败")) if stage == "init" else Mock(return_value=p)
    monkeypatch.setattr(audio_in, "pyaudio", SimpleNamespace(PyAudio=factory, paInt16=8))
    for _ in range(2):
        stopped.clear()
        svc.start()
        assert stopped.wait(1)
        assert not svc.is_running and svc._thread is None and svc._active_stop_event is None
    assert factory.call_count == 2


@pytest.mark.parametrize("binding", ["index", "name", "unbound", "renumbered"])
def test_vmic_routing_never_substitutes_speaker(monkeypatch, binding: str) -> None:
    cfg = AppConfig()
    cfg.voice_out.enable_local_monitor = False
    cfg.voice_out.virtual_mic_device_index = None
    cfg.voice_out.virtual_mic_device_name = "失联的虚拟麦" if binding == "name" else ""
    ov = {"virtual_mic_device_index": 9} if binding == "index" else {}
    svc = voice_out.VoiceOutService(SimpleNamespace(config=cfg), None, None, WsHub())
    if binding == "renumbered":
        # 原索引已被扬声器占用，但同名虚拟麦仍在；应按名称重新找到它。
        ov = {"virtual_mic_device_index": 0, "virtual_mic_device_name": "模拟虚拟麦"}
    # 即使 WASAPI 确实提供默认扬声器，也不能用它冒充已绑定的虚拟麦。
    monkeypatch.setattr(voice_out.sd, "query_hostapis", lambda: [{"name": "WASAPI", "default_output_device": 0}])
    devices = [{"name": name, "hostapi": 0, "max_output_channels": 2} for name in ("扬声器", "模拟虚拟麦")]
    monkeypatch.setattr(voice_out.sd, "query_devices", lambda: devices)
    monkeypatch.setattr(voice_out, "_resolve_preferred_default_output", lambda: 0)
    hold, play = Mock(return_value=nullcontext()), Mock(return_value=None)
    monkeypatch.setattr(voice_out, "hold_game_ptt_key", hold)
    monkeypatch.setattr(svc, "_play_single_device", play)
    audio = np.ones(8, dtype=np.float32)
    if binding in ("unbound", "renumbered"):
        svc._play_to_targets(audio, 16000, device_overrides=ov)
        play.assert_called_once()
        samples, rate, idx = play.call_args.args
        expected_idx, gain = (0, 0.9) if binding == "unbound" else (1, 1.0)
        assert (rate, idx) == (16000, expected_idx)
        np.testing.assert_allclose(samples, audio * gain)
    else:
        with pytest.raises(RuntimeError, match="已绑定的虚拟麦克风设备已断开或不可用"):
            svc._play_to_targets(audio, 16000, "v", ov)
        play.assert_not_called()
        hold.assert_not_called()


@pytest.mark.parametrize(("engine", "lang", "expected"), [("edge_tts", "en", "英语"), ("fish_tts", None, "俄语")])
def test_edge_fallback_voice_uses_effective_language(monkeypatch, engine: str, lang: str | None, expected: str) -> None:
    cfg = AppConfig()
    cfg.target_language = "ru"
    tts = Mock(synthesize_pcm=AsyncMock(return_value=(np.zeros(4), 16000, 1)))
    svc = voice_out.VoiceOutService(SimpleNamespace(config=cfg), None, tts, WsHub())
    monkeypatch.setattr(svc, "_play_audio", AsyncMock())
    # 非 Edge 首选引擎也需要传入对应语言的 Edge 备用音色。
    ov = {"tts_engine": engine, "target_language": lang, "tts_voice": "英语", "tts_voice_ru": "俄语"}
    asyncio.run(svc.speak_target_direct("测试", source="preview", tts_overrides=ov))
    assert tts.synthesize_pcm.await_args.kwargs["voice"] == expected


@pytest.mark.parametrize('raw', ["{'Authorization': 'Bearer fake first,second'}", 'Bearer fake,part two',
                                 'Authorization: Bearer fake\r\npart two'])
def test_bearer_redaction_with_ambiguous_boundaries(raw: str) -> None:
    # 服务端异常有时只包含原始头内容而没有 Illegal header value 前缀。
    assert security.redact_secrets(raw).endswith('Bearer ****')
    assert 'fake' not in security.redact_secrets(raw)


def test_close_before_audio_task_enters_loop() -> None:
    async def run() -> None:
        hub = Mock(broadcast=AsyncMock())
        svc = audio_in.TeammateAudioService(None, Mock(), hub)
        svc.bind_loop(asyncio.get_running_loop())
        svc._flush_utterance([np.ones(160, dtype=np.float32)])
        assert svc._in_flight == 1
        svc.close()
        assert not svc._pending_futures and svc._in_flight == 0
        hub.record_history.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize('mode', ['fish', 'doubao'])
def test_cache_uses_effective_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    client = tts.TtsClient(ConfigManager(tmp_path / 'config.json'))
    synth = AsyncMock(return_value=(np.ones(1), 16000))
    monkeypatch.setattr(client, '_synthesize_' + mode, synth)
    urls = ('https://fish.example/v1', 'https://fish.example/v1/tts') if mode == 'fish' else (
        'https://openspeech.bytedance.com', 'https://voice.cn-beijing.volces.com')
    for url in urls:
        draft = {mode + '_tts_api_key': 'fake-account', mode + '_tts_base_url': url}
        if mode == 'doubao':
            draft['doubao_tts_resource_id'] = 'seed-tts-3.0'
        asyncio.run(client.synthesize_pcm('same', tts_engine=mode + '_tts', strict_engine=True,
                    use_cache=True, **{mode + '_overrides': draft}))
    synth.assert_awaited_once()


@pytest.mark.parametrize('via_override', [True, False])
def test_saved_key_controls_rejected_before_test_api_transport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                              via_override: bool) -> None:
    from app import main
    from fastapi import HTTPException

    # 包含首尾换行的旧配置必须经过和新草稿相同的校验；测试接口不得返回原始密钥。
    mgr = ConfigManager(tmp_path / 'config.json')
    bad = '\rfake-private-part\n'
    patch = {'llm_override': {'enabled': True, 'api_key': bad}} if via_override else {'api_key': bad}
    mgr.update({'api': patch})
    loaded = ConfigManager(mgr.path)
    monkeypatch.setattr(main, 'cfg_mgr', loaded)
    monkeypatch.setattr(main, 'llm_client', llm.LlmClient(loaded))
    transport = Mock()
    monkeypatch.setattr(llm, 'get_http_client', transport)
    with pytest.raises(HTTPException) as error:
        asyncio.run(main.test_api())
    assert error.value.detail == 'API Key 含非法请求头字符'
    transport.assert_not_called()


def test_doubao_v3_stream_exits_on_final_and_reports_empty_timeout_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64
    from contextlib import asynccontextmanager
    import httpx

    client = tts.TtsClient(ConfigManager(tmp_path / 'config.json'))
    chunk_b64 = base64.b64encode(b'fake-mp3-bytes').decode('ascii')

    class StreamClient:
        _supports_stream = True

        @asynccontextmanager
        async def stream(self, method: str, url: str, headers=None, json=None, timeout=25.0):
            assert method == 'POST' and url.endswith('/streaming')

            class Resp:
                status_code = 200

                async def aiter_lines(self):
                    yield f'{{"event": "audio", "audio": "{chunk_b64}"}}'
                    yield '{"event": "final", "is_final": true}'
                    # 若未在 final 时提前退出流读取，这里会模拟服务端迟迟不关流。
                    await asyncio.sleep(30)

            yield Resp()

    monkeypatch.setattr(tts, 'get_http_client', lambda: StreamClient())
    monkeypatch.setattr(tts, '_decode_audio_bytes', lambda data, _lbl: (np.ones((4, 1), dtype=np.float32), 24000))
    audio, sr = asyncio.run(
        asyncio.wait_for(
            client._synthesize_doubao_v3('Hello', 'fake-key', 'multi_male_jamie_v3_uranus_bigtts'),
            timeout=2.0,
        )
    )
    assert sr == 24000 and audio.shape == (4, 1)

    class TimeoutClient:
        _supports_stream = True

        @asynccontextmanager
        async def stream(self, *args, **kwargs):
            raise httpx.ReadTimeout('')
            yield  # pragma: no cover

    monkeypatch.setattr(tts, 'get_http_client', lambda: TimeoutClient())
    with pytest.raises(RuntimeError, match='ReadTimeout'):
        asyncio.run(client._synthesize_doubao_v3('Hello', 'fake-key', 'multi_male_jamie_v3_uranus_bigtts'))


def test_disabled_cached_virtual_mic_fails_before_ptt(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = AppConfig()
    cfg.voice_out.enable_local_monitor = False
    cfg.voice_out.virtual_mic_device_index = 1
    cfg.voice_out.virtual_mic_device_name = 'CABLE Input'
    svc = voice_out.VoiceOutService(SimpleNamespace(config=cfg), None, None, WsHub())
    devices = [
        {'name': '扬声器', 'hostapi': 0, 'max_output_channels': 2, 'default_samplerate': 48000.0},
        {'name': 'CABLE Input', 'hostapi': 0, 'max_output_channels': 2, 'default_samplerate': 48000.0},
    ]
    monkeypatch.setattr(voice_out.sd, 'query_hostapis', lambda: [{'name': 'WASAPI', 'default_output_device': 0}])
    monkeypatch.setattr(voice_out.sd, 'query_devices', lambda idx=None, kind=None: devices if idx is None else devices[idx])
    monkeypatch.setattr(
        voice_out.sd,
        'check_output_settings',
        Mock(side_effect=RuntimeError('Error opening OutputStream: Insufficient memory [PaErrorCode -9992]')),
    )
    hold, play = Mock(return_value=nullcontext()), Mock(return_value=None)
    monkeypatch.setattr(voice_out, 'hold_game_ptt_key', hold)
    monkeypatch.setattr(svc, '_play_single_device', play)

    with pytest.raises(RuntimeError, match='可能已在 Windows 声音设置中被禁用或断开'):
        svc._play_to_targets(np.ones(8, dtype=np.float32), 16000, 'k')
    hold.assert_not_called()
    play.assert_not_called()
