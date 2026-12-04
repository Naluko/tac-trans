"""第三轮审查回归：模拟传输与播放，保留真实配置解析和协议处理。"""
import asyncio
import copy
import json
import os
import shutil
import struct
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import numpy as np
import pytest
from websockets.exceptions import ConnectionClosedError

from app.config import ConfigManager
from app.providers import stt as asr
from app.providers.llm import LlmClient
from app.providers.tts import TtsClient
from app.services.voice_out import VoiceOutService
from app.ws_hub import WsHub

SAVED = 'https://saved.example/speech'
DRAFT = 'https://draft.example/speech'
RESOURCE = 'volc.seedasr.sauc.duration'
PCM = (np.zeros((8, 1), dtype=np.float32), 16000)


@pytest.fixture
def mgr(tmp_path):
    manager = ConfigManager(path=tmp_path / 'config.json')
    manager.update({'api': {'stt_provider': 'doubao_speech', 'stt_model': RESOURCE, 'providers': {
        'doubao_speech': {'base_url': SAVED, 'api_key': 'FAKE_SAVED'},
        'deepseek': {'api_key': 'FAKE_DS'},
    }}})
    return manager


@pytest.fixture
def stt(mgr):
    return asr.SttClient(mgr, LlmClient(mgr))


def frame(text: str, *, final: bool = False) -> bytes:
    # 模拟 JSON 编码的服务端响应，终帧由协议标志位标识。
    body = json.dumps({'result': {'text': text}}).encode()
    return bytes([0x11, 0x92 if final else 0x90, 0x10, 0]) + struct.pack('>I', len(body)) + body


@pytest.mark.parametrize('recover', [True, False])
@pytest.mark.parametrize('partial', ['半句话', ''])
def test_stream_disconnect_before_final(stt, monkeypatch, recover, partial):
    def session(frames):
        ws = MagicMock()
        ws.__aenter__.return_value = ws
        ws.send = AsyncMock()
        ws.recv = AsyncMock(side_effect=frames)
        return ws

    def broken():
        return session([frame(''), frame(partial), ConnectionClosedError(None, None)])

    retry = session([frame(''), frame('完整', final=True)]) if recover else broken()
    connect = Mock(side_effect=[broken(), retry])
    monkeypatch.setattr(asr, '_ws_connect', connect)
    call = stt.transcribe_only(asr._make_test_wav_bytes())
    if recover:
        assert '完整' == asyncio.run(call)[0]
    else:
        with pytest.raises(RuntimeError, match='豆包流式语音识别连接失败') as error:
            asyncio.run(call)
        assert isinstance(error.value.__cause__, ConnectionClosedError)
    assert 2 == connect.call_count


@pytest.mark.parametrize('probe', [False, True])
@pytest.mark.parametrize('url,key', [
    (DRAFT, 'FAKE_DRAFT'), (DRAFT, ''), (SAVED + '/', 'FAKE_DRAFT'),
])
def test_asr_active_target(stt, mgr, monkeypatch, probe, url, key):
    ov = mgr.config.api.stt_override
    ov.enabled, ov.stt_mode, ov.base_url, ov.api_key = True, 'doubao_asr', url, key
    send = AsyncMock(return_value=('识别', 1, RESOURCE))
    monkeypatch.setattr(stt, '_transcribe_doubao_sauc_nostream', send)
    call = stt.test_connection() if probe else stt.transcribe_only(b'wav')
    if not key:
        with pytest.raises(ValueError, match='API Key'):
            asyncio.run(call)
        send.assert_not_awaited()
        return
    asyncio.run(call)
    args = send.await_args.kwargs
    assert (url.rstrip('/'), key) == (args['base_url'], args['token'])


def test_stt_settings_probe_uses_unsaved_override_draft(stt, mgr, monkeypatch):
    # 设置页提交覆盖草稿时省略 provider；草稿与已保存覆盖、厂商地址都不同。
    ov = mgr.config.api.stt_override
    ov.enabled, ov.base_url, ov.api_key = True, SAVED + '/other', 'FAKE_OTHER'
    send = AsyncMock(return_value=('识别', 1, RESOURCE))
    monkeypatch.setattr(stt, '_transcribe_doubao_sauc_nostream', send)
    result = asyncio.run(stt.test_connection(base_url=DRAFT, api_key='FAKE_NEW', model=RESOURCE,
                                             stt_mode='doubao_asr'))
    assert 'doubao_asr' == result['stt_mode']
    args = send.await_args.kwargs
    assert (DRAFT, 'FAKE_NEW') == (args['base_url'], args['token'])


def test_asr_probe_explicit_provider_with_active_override(stt, mgr, monkeypatch):
    ov = mgr.config.api.stt_override
    ov.enabled, ov.stt_mode, ov.base_url, ov.api_key = True, 'doubao_asr', DRAFT, 'FAKE_DRAFT'
    send = AsyncMock(return_value=('识别', 1, RESOURCE))
    monkeypatch.setattr(stt, '_transcribe_doubao_sauc_nostream', send)
    asyncio.run(stt.test_connection(provider='doubao_speech', model=RESOURCE))
    assert (SAVED, 'FAKE_SAVED') == (send.await_args.kwargs['base_url'], send.await_args.kwargs['token'])


@pytest.mark.parametrize('url,key,expected_key', [
    (DRAFT + '/', 'FAKE_NEW', 'FAKE_NEW'), (DRAFT, '****', ''),
    (DRAFT, '', ''), (DRAFT, None, ''), (SAVED + '/', '****', 'FAKE_SAVED'),
])
def test_tts_preview_target(mgr, stt, monkeypatch, url, key, expected_key):
    tts = TtsClient(mgr)
    service = VoiceOutService(mgr, stt, tts, WsHub())
    send = AsyncMock(return_value=PCM)
    monkeypatch.setattr(tts, '_synthesize_doubao_v2', send)
    monkeypatch.setattr(service, '_play_audio', AsyncMock())
    ov = {'tts_engine': 'doubao_tts', 'doubao_tts_resource_id': 'seed-tts-2.0', 'doubao_tts_base_url': url}
    if key is not None:
        ov['doubao_tts_access_key'] = key
    call = service.speak_target_direct('试听', source='preview', tts_overrides=ov)
    if not expected_key:
        with pytest.raises(RuntimeError, match='API Key'):
            asyncio.run(call)
        send.assert_not_awaited()
        return
    asyncio.run(call)
    assert url.rstrip('/') == send.await_args.kwargs['base_url']
    assert expected_key == send.await_args.args[1]


@pytest.mark.parametrize('strict', [True, False])
def test_edge_synthesis_failure(mgr, monkeypatch, strict):
    tts = TtsClient(mgr)
    edge_error = RuntimeError('模拟 Edge 失败')
    deepseek, sapi = AsyncMock(return_value=PCM), Mock(return_value=PCM)
    monkeypatch.setattr(tts, '_synthesize_edge', AsyncMock(side_effect=edge_error))
    monkeypatch.setattr(tts, '_synthesize_deepseek', deepseek)
    monkeypatch.setattr(tts, '_windows_sapi_fallback', sapi)
    # 设置页会同时传入其他引擎的草稿，Edge 试听只应报告自身错误。
    call = tts.synthesize_pcm('试听', tts_engine='edge_tts', strict_engine=strict,
                              doubao_overrides={'doubao_tts_base_url': 'unfinished'})
    if strict:
        with pytest.raises(RuntimeError) as error:
            asyncio.run(call)
        assert edge_error is error.value
        deepseek.assert_not_awaited()
    else:
        assert PCM[1] == asyncio.run(call)[1]
        deepseek.assert_awaited_once()
    sapi.assert_not_called()


@pytest.mark.parametrize('denied', [False, True])
def test_asr_backup_resource_error(stt, monkeypatch, denied):
    primary = asr._DoubaoAsrError('小时版未授权', is_not_granted=True)
    backup = asr._DoubaoAsrError('并发版未授权' if denied else '503 服务不可用', is_not_granted=denied)
    send = AsyncMock(side_effect=[primary, backup])
    monkeypatch.setattr(stt, '_transcribe_doubao_sauc_nostream', send)
    with pytest.raises(asr._DoubaoAsrError) as error:
        asyncio.run(stt.transcribe_only(b'wav'))
    assert [RESOURCE, asr._DOUBAO_SAUC_CONCURRENT] == [call.args[1] for call in send.await_args_list]
    assert denied == error.value.is_not_granted
    if denied:
        assert '均未开通' in str(error.value) and str(backup) in str(error.value)
    else:
        assert backup is error.value


def test_websockets_supports_proxy_parameter():
    project = Path(__file__).resolve().parents[1] / 'pyproject.toml'
    deps = tomllib.loads(project.read_text(encoding='utf-8'))['project']['dependencies']
    assert 'websockets>=15.0' in deps


OFFICIAL = 'https://openspeech.bytedance.com'
VOICE = 'https://voice.cn-beijing.volces.com'


@pytest.fixture
def tts_post(monkeypatch):
    # 一份响应同时含 v2 和 v3 音频字段，保留实际 URL 与鉴权头组装，仅模拟传输与解码。
    response = Mock(status_code=200, text='{"code":0,"data":"YQ==","event":"audio","audio":"YQ=="}')
    post = AsyncMock(return_value=response)
    monkeypatch.setattr('app.providers.tts.get_http_client', lambda: Mock(post=post))
    monkeypatch.setattr('app.providers.tts._decode_audio_bytes', lambda *_: PCM)
    return post


@pytest.mark.parametrize('base,key,target', [('', 'NEW', OFFICIAL), ('   ', '****', None),
                                            (None, '****', SAVED), ('', '****', None)])
def test_v2_reset_gateway(mgr, tts_post, base, key, target):
    ov = {'doubao_tts_base_url': base, 'doubao_tts_access_key': key, 'doubao_tts_resource_id': 'seed-tts-2.0'}
    call = TtsClient(mgr).synthesize_pcm('试听', tts_engine='doubao_tts', strict_engine=True, doubao_overrides=ov)
    if target is None:
        with pytest.raises(RuntimeError, match='API Key'):
            asyncio.run(call)
        tts_post.assert_not_awaited()
    else:
        asyncio.run(call)
        assert target + '/api/v3/tts/unidirectional' == tts_post.await_args.args[0]
        assert ('NEW' if base is not None else 'FAKE_SAVED') == tts_post.await_args.kwargs['headers']['X-Api-Key']
        if base is not None:
            assert 'tactrans' == tts_post.await_args.kwargs['json']['user']['uid']


@pytest.mark.parametrize('base', [DRAFT, '', OFFICIAL + '/', VOICE + '/'])
def test_v3_gateway_allowlist(mgr, tts_post, base):
    ov = {'doubao_tts_base_url': base, 'doubao_tts_access_key': 'NEW', 'doubao_tts_resource_id': 'seed-tts-3.0'}
    call = TtsClient(mgr).synthesize_pcm('试听', tts_engine='doubao_tts', strict_engine=True, doubao_overrides=ov)
    if base == DRAFT:
        with pytest.raises(ValueError, match='TTS 3.0 仅支持官方端点'):
            asyncio.run(call)
        tts_post.assert_not_awaited()
    else:
        asyncio.run(call)
        assert tts_post.await_args.args[0].startswith(VOICE + '/api/v3/text-to-speech/')
        assert 'NEW' == tts_post.await_args.kwargs['headers']['X-Api-Key']


@pytest.mark.parametrize('route', ['flash', 'stream', 'tts2', 'override'])
def test_empty_token_blocks_doubao_transport(mgr, stt, monkeypatch, route):
    transport = Mock(side_effect=AssertionError('缺少 API Key 时禁止建立连接'))
    for name in ('stt._ws_connect', 'stt.get_http_client', 'tts.get_http_client'):
        monkeypatch.setattr('app.providers.' + name, transport)
    if route == 'override':
        ov = mgr.config.api.stt_override
        ov.enabled, ov.base_url, ov.api_key, ov.stt_mode = True, DRAFT, '  ', 'doubao_asr'
        call = stt.transcribe_only(asr._make_test_wav_bytes())
        err_pattern = 'API Key'
    elif route == 'tts2':
        call = TtsClient(mgr)._synthesize_doubao_v2('试听', '  ', 'fake_bigtts', base_url=DRAFT)
        err_pattern = '豆包语音鉴权密钥为空'
    else:
        send = stt._transcribe_doubao_flash if route == 'flash' else stt._transcribe_doubao_sauc_nostream
        call = send(asr._make_test_wav_bytes(), RESOURCE, base_url=DRAFT, token='  ')
        err_pattern = '豆包语音鉴权密钥为空'
    with pytest.raises(ValueError, match=err_pattern):
        asyncio.run(call)
    transport.assert_not_called()


@pytest.mark.parametrize('case', ['inherit', 'cross', 'custom_omni', 'custom_fallback', 'deepseek_host'])
def test_settings_draft_payload(mgr, case):
    # 后端独立安装时无前端编译器；联合验证环境从真实设置页回调取载荷。
    frontend = Path(__file__).resolve().parents[2] / 'frontend'
    if not shutil.which('node') or not (frontend / 'node_modules/typescript').exists():
        if os.environ.get('CI'):
            pytest.fail('CI 环境必须安装 Node 和前端依赖以运行设置页载荷回归')
        pytest.skip('设置页载荷检查需要 Node 和已安装的前端依赖')
    config = mgr.public_dump()
    draft = copy.deepcopy(config)
    api = draft['api']
    api.update(stt_provider='custom', stt_model='qwen-omni-turbo', stt_mode='transcriptions')
    api['providers']['custom'] = {'base_url': DRAFT + '/', 'api_key': 'FAKE_EDIT'}
    api['providers']['doubao_speech']['base_url'] = ''
    ov = api['stt_override']
    ov.update(enabled=case in ('inherit', 'cross'), base_url='  ', api_key='  ', model='  ', stt_mode='')
    if case == 'cross':
        ov['base_url'] = SAVED
    elif case == 'custom_fallback':
        api.update(stt_model='other', stt_mode='chat_audio')
    elif case == 'deepseek_host':
        api['providers']['custom']['base_url'] = 'https://api.deepseek.com/v1'
    result = subprocess.run(['node', 'tests/captureSettingsDraft.cjs'], cwd=frontend, check=True,
                            input=json.dumps({'draft': draft, 'config': config}), capture_output=True, encoding='utf-8')
    body = json.loads(result.stdout)
    assert '' == body['tts']['doubao_tts_base_url']
    stt = body['stt']
    if ov['enabled']:
        assert 'provider' not in stt and 'stt_mode' not in stt
        # 请求保留字段来源，再检查实际负责解析这些字段的后端结果。
        view = mgr.preview(stt['override_draft'])
        url, key, model, _ = view.resolve_stt()
        assert (SAVED if case == 'cross' else DRAFT) == url.rstrip('/')
        assert ('' if case == 'cross' else 'FAKE_EDIT') == key
        assert 'qwen-omni-turbo' == model.strip()
    else:
        view = mgr.preview(stt['override_draft'])
        assert 'custom' == view.config.api.stt_provider
        assert ('deepseek_asr' if case == 'deepseek_host' else 'chat_audio') == view.resolve_stt()[3]
