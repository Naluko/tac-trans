"""第二轮审查回归：隔离网络、窗口和音频设备，验证真实入口与发送边界。"""
import asyncio
import base64
import builtins
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from app.config import ConfigManager
from app.providers.llm import LlmClient
from app.providers.stt import SttClient
from app.providers.tts import TtsClient
from app.services.screen_ocr import ScreenOcrService
from app.services.voice_out import VoiceOutService
from app.ws_hub import WsHub


@pytest.fixture
def mgr(tmp_path):
    manager = ConfigManager(path=tmp_path / 'config.json')
    manager.update({'api': {'stt_provider': 'deepseek', 'stt_mode': 'deepseek_asr',
                            'providers': {'deepseek': {'api_key': 'FAKE_A'},
                                          'doubao_speech': {'api_key': 'FAKE_GOOD', 'app_id': 'APP'}}}})
    return manager


def test_stop_monitor_during_status_releases_scan_lock(mgr):
    mgr.config.screen_ocr.ocr_engine = 'vlm'
    ocr = ScreenOcrService(mgr, AsyncMock(), WsHub())
    ocr.get_active_region = lambda: SimpleNamespace(name='测试', model_dump=lambda: {})
    frame = np.zeros((8, 8, 3), dtype=np.uint8)
    ocr.grab_region_arrays = lambda _: (frame, frame[:, :, 0])
    ocr.llm.translate_screenshot.return_value = {'entries': [], 'latency_ms': 1, 'model': 'fake'}
    async def scenario():
        entered = asyncio.Event()
        async def broadcast(event, payload):
            if event == 'ocr_status' and payload.get('scanning'):
                entered.set()
                await asyncio.Event().wait()
            elif entered.is_set():
                assert not ocr._scan_lock.locked()  # 结束广播前必须已释放锁。
        ocr.hub.broadcast = broadcast
        await ocr.start_monitor()
        try:
            await asyncio.wait_for(entered.wait(), 2)
        finally:
            await asyncio.wait_for(ocr.stop_monitor(), 2)
        assert not ocr._scan_lock.locked()
        ocr.hub.broadcast = AsyncMock()
        assert {'empty': True, 'latency_ms': 1} == await ocr.translate_region({})
        ocr.llm.translate_screenshot.assert_awaited_once()
    asyncio.run(scenario())


@pytest.mark.parametrize('frozen', [False, True])
def test_selector_command(mgr, monkeypatch, frozen):
    import app.services.screen_ocr as module
    monkeypatch.setattr(sys, 'frozen', frozen, raising=False)
    suffix = ['--screen-selector'] if frozen else ['-m', 'app.services.screen_selector']
    assert [sys.executable, *suffix] == module._build_selector_command()


def test_desktop_dispatch_avoids_main_service_imports(monkeypatch):
    from app.services import screen_selector
    entry = Mock(return_value=0)
    monkeypatch.setattr(screen_selector, 'main', entry, raising=False)
    original_import = builtins.__import__
    forbidden = {'uvicorn', 'webview', 'app.main', 'app.services.key_sender', 'app.services.window_ctrl'}
    def guarded_import(name, *args, **kwargs):
        assert name not in forbidden, f'框选入口不应导入 {name}'
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', guarded_import)
    # 独立加载真实入口，避免其他测试已缓存 desktop 掩盖顶层重型导入。
    spec = importlib.util.spec_from_file_location('selector_desktop', Path(__file__).parents[1] / 'app/desktop.py')
    desktop = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(desktop)
    forbidden_call = Mock(side_effect=AssertionError('框选入口不应初始化桌面'))
    monkeypatch.setattr(desktop, '_ensure_stdio_streams', forbidden_call)
    monkeypatch.setattr(desktop, '_is_port_open', forbidden_call)
    monkeypatch.setattr(sys, 'argv', ['TacTrans.exe', '--screen-selector'])
    with pytest.raises(SystemExit) as exc:
        desktop.main()
    assert 0 == exc.value.code
    entry.assert_called_once_with()
    forbidden_call.assert_not_called()


@pytest.mark.parametrize('code,stdout,expected', [
    (0, 'null\n', None), (0, '{"left":-20,"top":0,"width":16,"height":12}\n',
                         {'left': -20, 'top': 0, 'width': 16, 'height': 12}),
    (0, '{"width":16,"height":11}', None), (2, 'null\n', '退出码 2'),
    (2, '', '退出码 2'), (0, '', '框选器'), (0, 'broken', '框选器')])
def test_selector_results(mgr, monkeypatch, code, stdout, expected):
    process = SimpleNamespace(returncode=code, communicate=AsyncMock(return_value=(stdout.encode(), b'failure')))
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', AsyncMock(return_value=process))
    ocr = ScreenOcrService(mgr, AsyncMock(), WsHub())
    if isinstance(expected, str):
        with pytest.raises(RuntimeError, match=expected):
            asyncio.run(ocr.launch_selector())
    else:
        assert expected == asyncio.run(ocr.launch_selector())
    assert not ocr._selecting


@pytest.fixture
def http_post(monkeypatch):
    response = SimpleNamespace(status_code=200, json=lambda: {
        'text': 'OK', 'choices': [{'message': {'content': '{"original":"测试","translated":"test"}'}}]})
    post = AsyncMock(return_value=response)
    for module in ('app.providers.llm', 'app.providers.stt'):
        monkeypatch.setattr(module + '.get_http_client', lambda: SimpleNamespace(post=post))
    monkeypatch.setattr('app.providers.stt._make_test_wav_bytes', lambda: b'fake wav')
    return post


@pytest.mark.parametrize('mode', ['transcriptions', 'chat_audio', ''])
@pytest.mark.parametrize('draft', [{}, {'api_key': 'FAKE_B'}, {'provider': ' '}])
def test_stt_probe_matches_active_override(mgr, http_post, mode, draft):
    override = mgr.config.api.stt_override
    override.enabled, override.base_url, override.api_key = True, 'https://provider-b.example/v1', 'FAKE_B'
    override.stt_mode, override.model = mode, 'test-model'
    stt = SttClient(mgr, LlmClient(mgr))
    result = asyncio.run(stt.test_connection(**draft))
    if mode == 'chat_audio':
        asyncio.run(stt.speech_to_translated(b'fake wav', direction='zh_to_en'))
        endpoint = '/chat/completions'
    else:
        asyncio.run(stt.transcribe_only(b'fake wav', language='zh'))
        endpoint = '/audio/transcriptions'
    assert (mode or 'transcriptions') == result['stt_mode']
    probe, real = http_post.await_args_list
    assert probe == real  # 同一音频、方向下，完整发送参数也必须相同。
    assert override.base_url + endpoint == probe.args[0]
    assert 'Bearer FAKE_B' == probe.kwargs['headers']['Authorization']
    if mode == 'chat_audio':
        payload = probe.kwargs['json']
        assert 'test-model' == payload['model']
        assert {'type': 'input_audio', 'input_audio': {'format': 'wav',
                'data': 'data:audio/wav;base64,' + base64.b64encode(b'fake wav').decode()}} == payload['messages'][0]['content'][0]
    else:
        assert {'model': 'test-model', 'language': 'zh'} == probe.kwargs['data']
        assert {'file': ('audio.wav', b'fake wav', 'audio/wav')} == probe.kwargs['files']
        assert 'json' not in probe.kwargs


@pytest.mark.parametrize('override,draft,mode', [
    (False, {'base_url': 'https://b.example/v1'}, 'transcriptions'),
    (False, {'base_url': 'https://b.example/v1', 'model': 'qwen-omni'}, 'chat_audio'),
    (True, {'model': 'qwen-omni'}, 'chat_audio'), (True, {'model': 'whisper'}, 'transcriptions'),
    (True, {'base_url': 'https://api.deepseek.com'}, 'deepseek_asr'),
    (False, {'provider': 'deepseek', 'base_url': 'https://b.example/v1'}, 'transcriptions'),
    (False, {'provider': 'deepseek', 'base_url': 'https://b.example/v1', 'stt_mode': 'chat_audio'}, 'chat_audio'),
    (False, {'provider': 'siliconflow', 'stt_mode': 'transcriptions'}, 'transcriptions'),
    (False, {'model': 'whisper'}, 'deepseek_asr')])
def test_stt_draft_protocol(mgr, http_post, override, draft, mode):
    ov = mgr.config.api.stt_override
    ov.enabled, ov.base_url = override, 'https://b.example/v1'
    stt = SttClient(mgr, LlmClient(mgr))
    assert mode == asyncio.run(stt.test_connection(api_key='FAKE_DRAFT', **draft))['stt_mode']
    call = http_post.await_args
    endpoint = {'chat_audio': '/chat/completions', 'deepseek_asr': '/tools/asr',
                'transcriptions': '/audio/transcriptions'}[mode]
    assert call.args[0].endswith(endpoint)
    assert 'Bearer FAKE_DRAFT' == call.kwargs['headers']['Authorization']


@pytest.mark.parametrize('provider,mode', [('deepseek', 'doubao_asr'), ('doubao_speech', 'transcriptions')])
def test_stt_rejects_mismatched_doubao_mode(mgr, http_post, provider, mode):
    stt = SttClient(mgr, LlmClient(mgr))
    stt._transcribe_doubao_asr = AsyncMock(return_value=('OK', 1, 'fake'))
    with pytest.raises(ValueError, match='豆包识别模式与所选厂商不匹配'):
        asyncio.run(stt.test_connection(provider=provider, stt_mode=mode))
    http_post.assert_not_awaited()
    stt._transcribe_doubao_asr.assert_not_awaited()


@pytest.fixture
def tts(mgr):
    client = TtsClient(mgr)
    async def doubao(text, **kwargs):
        if kwargs['access_key'] != 'FAKE_GOOD':
            raise RuntimeError('模拟鉴权失败')
        return np.ones((100, 1), dtype=np.float32), 16000
    client._synthesize_doubao = AsyncMock(side_effect=doubao)
    client._synthesize_deepseek = AsyncMock(return_value=(np.ones((100, 1), dtype=np.float32), 16000))
    client._synthesize_edge = AsyncMock(side_effect=AssertionError('严格试听不得回退'))
    return client


@pytest.mark.parametrize('key', ['FAKE_BAD', ''])
def test_doubao_preview_revalidates_changed_key(tts, key):
    asyncio.run(tts.synthesize_pcm('试听', tts_engine='doubao_tts', strict_engine=True))
    with pytest.raises(RuntimeError, match='鉴权失败'):
        asyncio.run(tts.synthesize_pcm('试听', tts_engine='doubao_tts', strict_engine=True,
                                      doubao_overrides={'doubao_tts_access_key': key}))
    assert 2 == tts._synthesize_doubao.await_count
    assert key == tts._synthesize_doubao.await_args.kwargs['access_key']
    assert not tts._cache


@pytest.mark.parametrize('key', [None, '********', 'FAKE_GOOD'])
def test_doubao_preview_uses_draft_auth_and_empty_app_id(tts, key):
    asyncio.run(tts.synthesize_pcm('试听', tts_engine='doubao_tts', strict_engine=True))
    asyncio.run(tts.synthesize_pcm('试听', tts_engine='doubao_tts', strict_engine=True, doubao_overrides={
        'doubao_tts_auth_mode': 'legacy_app', 'doubao_tts_app_id': '', 'doubao_tts_access_key': key}))
    assert 2 == tts._synthesize_doubao.await_count
    kwargs = tts._synthesize_doubao.await_args.kwargs
    assert ('legacy_app', '', 'FAKE_GOOD') == (kwargs['auth_mode'], kwargs['app_id'], kwargs['access_key'])
    assert not tts._cache


@pytest.mark.parametrize('engine', ['doubao_tts', 'deepseek_tts', 'edge_tts'])
@pytest.mark.parametrize('options', [{'strict_engine': True}, {'use_cache': False}])
def test_preview_bypasses_cache_without_polluting_normal_speech(tts, engine, options):
    synth = getattr(tts, '_synthesize_' + engine.removesuffix('_tts'))
    synth.side_effect = None
    synth.return_value = (np.ones((100, 1), dtype=np.float32), 16000)
    asyncio.run(tts.synthesize_pcm('同文案', tts_engine=engine))
    assert 0 == asyncio.run(tts.synthesize_pcm('同文案', tts_engine=engine))[2]
    synth.assert_awaited_once()
    synth.return_value = (np.zeros((100, 1), dtype=np.float32), 16000)
    preview = asyncio.run(tts.synthesize_pcm('同文案', tts_engine=engine, **options))
    assert 2 == synth.await_count
    assert np.all(preview[0] == 0)
    normal = asyncio.run(tts.synthesize_pcm('同文案', tts_engine=engine))
    assert 0 == normal[2] and np.all(normal[0] == 1)
    assert 2 == synth.await_count


def test_deepseek_preview_rejects_missing_key_despite_cache(tts, monkeypatch):
    asyncio.run(tts.synthesize_pcm('同文案', tts_engine='deepseek_tts'))
    monkeypatch.setattr(tts.cfg_mgr, 'resolve_deepseek_tts', lambda: ('https://api.deepseek.com', ''))
    with pytest.raises(RuntimeError, match='DeepSeek API Key'):
        asyncio.run(tts.synthesize_pcm('同文案', tts_engine='deepseek_tts', strict_engine=True))
    tts._synthesize_deepseek.assert_awaited_once()
    tts._synthesize_edge.assert_not_awaited()


@pytest.mark.parametrize('source', ['preview', 'quick'])
def test_voice_entry_sets_cache_policy(mgr, source):
    tts = AsyncMock()
    tts.synthesize_pcm.return_value = (np.zeros((100, 1)), 16000, 1)
    service = VoiceOutService(mgr, AsyncMock(), tts, WsHub())
    service._play_audio = AsyncMock()  # 仅跳过设备播放，保留真实试听入口。
    asyncio.run(service.speak_target_direct('试听', source=source))
    assert (source == 'preview') == tts.synthesize_pcm.await_args.kwargs['strict_engine']
    assert (source != 'preview') == tts.synthesize_pcm.await_args.kwargs['use_cache']


@pytest.mark.parametrize('failure', [RuntimeError, asyncio.CancelledError])
def test_scan_broadcast_failure_always_releases_lock(mgr, failure):
    ocr = ScreenOcrService(mgr, AsyncMock(), WsHub())
    async def broadcast(event, payload):
        if event == 'ocr_status':
            if not payload['scanning']:
                assert not ocr._scan_lock.locked()
            raise failure('模拟广播失败')
    ocr.hub.broadcast = broadcast
    with pytest.raises(failure):
        asyncio.run(ocr.translate_region({}))
    assert not ocr._scan_lock.locked()


def test_selector_main_flushes_cancel_result(monkeypatch):
    from app.services import screen_selector
    monkeypatch.setattr(screen_selector, 'run_selector', lambda: None)
    output = Mock()
    monkeypatch.setattr(builtins, 'print', output)
    assert 0 == screen_selector.main()
    output.assert_called_once_with(json.dumps(None), flush=True)


@pytest.mark.parametrize('provider', [None, 'doubao_speech'])
def test_doubao_probe_uses_own_credentials(mgr, provider):
    mgr.config.api.stt_provider = 'doubao_speech'
    stt = SttClient(mgr, LlmClient(mgr))
    stt._transcribe_doubao_asr = AsyncMock(return_value=('OK', 1, 'fake'))
    result = asyncio.run(stt.test_connection(provider=provider, app_id='', auth_mode='legacy_app'))
    assert 'doubao_asr' == result['stt_mode']
    expected_url = mgr.resolve_doubao_speech()[0]
    assert (expected_url, '', 'FAKE_GOOD', 'legacy_app') == stt._transcribe_doubao_asr.await_args.kwargs['cred_override']


def test_doubao_ws_direct_proxy_and_retry_on_reset(mgr, monkeypatch):
    import gzip
    import struct
    import app.providers.stt as stt_mod

    # 国内豆包域名默认直连绕过 HTTP 代理 TLS 复位，其他域名保留系统代理。
    assert stt_mod._prefer_direct_ws('wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream')
    assert not stt_mod._prefer_direct_ws('wss://example.com/ws')

    ws_calls: list[dict] = []

    class FakeWs:
        def __init__(self, fail: Exception | None = None):
            self._fail = fail
            self._replies: list[bytes] = []

        async def __aenter__(self):
            if self._fail is not None:
                raise self._fail
            body = gzip.compress(json.dumps({'result': {'text': '收到'}}).encode('utf-8'))
            frame = bytes([0x11, (0b1001 << 4) | 0b0011, 0x11, 0x00]) + struct.pack('>i', -1) + struct.pack('>I', len(body)) + body
            self._replies = [frame]
            return self

        async def __aexit__(self, *_):
            return False

        async def send(self, _data):
            return None

        async def recv(self):
            return self._replies.pop(0)

    attempts = [ConnectionResetError(), None]

    def fake_connect(url, headers, *, proxy=None, _explicit_proxy=False):
        ws_calls.append({'url': url, 'proxy': proxy, 'explicit': _explicit_proxy})
        return FakeWs(attempts.pop(0))

    monkeypatch.setattr(stt_mod, '_ws_connect', fake_connect)
    stt = SttClient(mgr, LlmClient(mgr))
    text, _, _ = asyncio.run(stt._transcribe_doubao_sauc_nostream(
        stt_mod._make_test_wav_bytes(), 'volc.seedasr.sauc.duration', language='zh',
        base_url='https://openspeech.bytedance.com', app_id='', token='FAKE_GOOD', auth_mode='api_key',
    ))
    assert '收到' == text
    assert 2 == len(ws_calls)
    assert ws_calls[0]['explicit'] is False
    assert ws_calls[1]['explicit'] is True and ws_calls[1]['proxy'] is True


def test_doubao_ws_empty_reset_error_reports_exception_name(mgr, monkeypatch):
    import app.providers.stt as stt_mod

    class AlwaysReset:
        async def __aenter__(self):
            raise ConnectionResetError()

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(stt_mod, '_ws_connect', lambda *a, **kw: AlwaysReset())
    stt = SttClient(mgr, LlmClient(mgr))
    with pytest.raises(RuntimeError, match='ConnectionResetError'):
        asyncio.run(stt._transcribe_doubao_sauc_nostream(
            stt_mod._make_test_wav_bytes(), 'volc.seedasr.sauc.duration', language='zh',
            base_url='https://openspeech.bytedance.com', app_id='', token='FAKE_GOOD', auth_mode='api_key',
        ))


def test_quick_text_without_copy_does_not_touch_clipboard(monkeypatch):
    from app.services import text_trans
    from app.services.text_trans import TextTransService

    copy_mock = Mock()
    monkeypatch.setattr(text_trans.pyperclip, 'copy', copy_mock)
    llm = AsyncMock()
    llm.translate_zh_to_target.return_value = {'zh': '能听到吗', 'target_text': 'Can you hear me?', 'target_lang': 'en', 'latency_ms': 10}
    svc = TextTransService(llm, WsHub())
    item = asyncio.run(svc.translate_zh_to_target('能听到吗', copy_to_clipboard=False))
    assert item['copied'] is False
    assert item['translated'] == 'Can you hear me?'
    copy_mock.assert_not_called()
