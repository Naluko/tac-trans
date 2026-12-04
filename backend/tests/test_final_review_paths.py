"""终审链路：只用临时配置、合成图像及内存中的假传输。"""
import asyncio
import copy
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import numpy as np
import pytest
from fastapi import HTTPException

from app import main
from app.config import ConfigManager
from app.providers.llm import LlmClient
from app.providers.stt import SttClient
from app.providers.tts import TtsClient
from app.services.screen_ocr import ScreenOcrService
from app.ws_hub import WsHub

A, B = 'https://a.example', 'https://b.example'
FLASH = 'volc.bigasr.auc_turbo'


def settings_payload(saved, draft):
    frontend = Path(__file__).resolve().parents[2] / 'frontend'
    proc = subprocess.run(['node', 'tests/captureSettingsDraft.cjs'], cwd=frontend, check=True,
                          input=json.dumps({'config': saved, 'draft': draft}), capture_output=True, encoding='utf-8')
    return json.loads(proc.stdout)['stt']


@pytest.mark.parametrize('case', ['switch', 'clear', 'masked', 'omitted',
                                  'custom_clear', 'custom_masked', 'db_clear', 'db_masked'])
def test_stt_preview_and_saved_transport(tmp_path, monkeypatch, case):
    mgr = ConfigManager(tmp_path / 'config.json')
    mgr.update({'api': {'preset': 'custom', 'stt_provider': 'custom', 'stt_mode': 'transcriptions',
                        'stt_model': 'whisper', 'stt_override': {'enabled': True}, 'providers': {
                            'custom': {'base_url': A, 'api_key': 'FAKE_CUSTOM'},
                            'doubao_speech': {'base_url': A, 'api_key': 'FAKE_DB'},
                        }}})
    saved = mgr.public_dump()
    draft = copy.deepcopy(saved)
    api = draft['api']
    if case.startswith(('custom_', 'db_')):
        api['stt_override']['enabled'] = False
        if case.startswith('db_'):
            api.update(preset='doubao_speech', stt_provider='doubao_speech', stt_mode='doubao_asr', stt_model=FLASH)
            api['api_key'] = api['providers']['doubao_speech']['api_key']
        if case in ('custom_clear', 'db_clear'):
            api['providers'][api['preset']]['api_key'] = api['api_key'] = ''
    if case == 'switch':
        api.update(stt_provider='doubao_speech', stt_mode='doubao_asr', stt_model=FLASH)
    elif case == 'clear':
        api['providers']['custom']['api_key'] = ''
    elif case == 'omitted':
        del api['providers']['custom']['api_key']
    client = SttClient(mgr, LlmClient(mgr))
    monkeypatch.setattr(main, 'cfg_mgr', mgr)
    monkeypatch.setattr(main, 'stt_client', client)
    post = AsyncMock(return_value=httpx.Response(200, json={'text': 'hello', 'result': {'text': 'hello'}}))
    monkeypatch.setattr('app.providers.stt.get_http_client', lambda: Mock(post=post))
    payload = settings_payload(saved, draft)
    original = mgr.path.read_bytes()
    def check(call, error_type):
        if case in ('clear', 'custom_clear', 'db_clear'):
            with pytest.raises(error_type) as err:
                asyncio.run(call)
            assert 'API Key' in str(err.value)
            post.assert_not_awaited()
        else:
            asyncio.run(call)
            post.assert_awaited_once()
            args = post.await_args
            if case in ('switch', 'db_masked'):
                assert '/recognize/flash' in args.args[0] and args.kwargs['headers']['X-Api-Key'] == 'FAKE_DB'
            else:
                assert args.args[0] == A + '/audio/transcriptions'
                assert args.kwargs['headers']['Authorization'] == 'Bearer FAKE_CUSTOM'
            post.reset_mock()
    check(main.test_stt(main.TestSttReq(**payload)), HTTPException)
    assert original == mgr.path.read_bytes() and saved == mgr.public_dump()
    mgr.update(draft)
    loaded = ConfigManager(mgr.path)
    check(SttClient(loaded, LlmClient(loaded)).transcribe_only(b'wav'), ValueError)


def test_tts_retarget_does_not_recover_old_key(tmp_path, monkeypatch):
    mgr = ConfigManager(tmp_path / 'config.json')
    mgr.update({'api': {'preset': 'doubao_speech', 'providers': {'doubao_speech': {
        'base_url': A, 'api_key': 'FAKE_A'}}}, 'voice_out': {
        'tts_engine': 'doubao_tts', 'doubao_tts_resource_id': 'seed-tts-2.0'}})
    draft = mgr.public_dump()
    draft['api']['base_url'] = draft['api']['providers']['doubao_speech']['base_url'] = B
    mgr.update(draft)
    loaded = ConfigManager(mgr.path)
    post = AsyncMock(side_effect=AssertionError('禁止发送旧密钥'))
    monkeypatch.setattr('app.providers.tts.get_http_client', lambda: Mock(post=post))
    # 正式播报允许回退；替换 Edge 传输，避免访问网络和设备。
    tts = TtsClient(loaded)
    monkeypatch.setattr(tts, '_synthesize_edge', AsyncMock(return_value=(np.zeros(16), 16000)))
    asyncio.run(tts.synthesize_pcm('hello'))
    post.assert_not_awaited()
    assert (B, '') == loaded.resolve_doubao_speech()
    assert not loaded.config.api.api_key and not loaded.config.api.providers['doubao_speech'].api_key


def test_retarget_clears_unreadable_ciphertext_mirrors(tmp_path):
    path = tmp_path / 'config.json'
    bad = 'dpapi:QUJDREVGRw=='
    # 模拟旧配置中仅有 voice_out.doubao_tts_access_key 的坏密文：一次性迁移保底至 provider:doubao_speech，更换目标地址后清理。
    path.write_text(json.dumps({'api': {'preset': 'doubao_speech', 'base_url': A, 'api_key': bad,
        'providers': {'doubao_speech': {'base_url': A}}},
        'voice_out': {'doubao_tts_access_key': bad}}), encoding='utf-8')
    mgr = ConfigManager(path)
    assert {'api', 'provider:doubao_speech'} <= mgr._preserved_ciphertexts.keys()
    assert mgr._preserved_ciphertexts['provider:doubao_speech'] == bad
    mgr.update({'api': {'providers': {'doubao_speech': {'base_url': B}}}})
    assert bad not in path.read_text(encoding='utf-8')
    assert not ConfigManager(path)._preserved_ciphertexts


@pytest.mark.parametrize('scope', ['provider', 'fish', 'llm_override', 'vlm_override', 'stt_override'])
@pytest.mark.parametrize('replacement', [None, 'FAKE_NEW'])
def test_retarget_other_slots(tmp_path, scope, replacement):
    mgr = ConfigManager(tmp_path / 'config.json')
    def patch(url, key):
        fields = {'base_url': url, 'api_key': key}
        if scope == 'provider':
            return {'api': {'preset': 'custom', 'providers': {'custom': fields}}}
        if scope == 'fish':
            return {'voice_out': {'fish_tts_base_url': url, 'fish_tts_api_key': key}}
        return {'api': {scope: {**fields, 'enabled': True}}}
    mgr.update(patch(A, 'FAKE_OLD'))
    mgr.update(patch(B, replacement or '****'))
    loaded = ConfigManager(mgr.path)
    if scope == 'fish':
        url, key = loaded.resolve_fish_tts()
    elif scope == 'provider':
        cred = loaded.config.api.providers['custom']
        url, key = cred.base_url, cred.api_key
        assert loaded.config.api.api_key == key
    else:
        url, key, *_ = getattr(loaded, 'resolve_' + scope.split('_')[0])()
    assert (B, replacement or '') == (url, key)


@pytest.mark.parametrize('scope', ['llm', 'vlm', 'stt'])
def test_override_without_url_follows_changed_base_without_old_key(tmp_path, scope):
    mgr = ConfigManager(tmp_path / 'config.json')
    mgr.update({'api': {f'{scope}_provider': 'custom', 'providers': {'custom': {'base_url': A}},
                        f'{scope}_override': {'enabled': True, 'api_key': 'FAKE_A'}}})
    mgr.update({'api': {'providers': {'custom': {'base_url': B, 'api_key': 'FAKE_B'}}}})
    loaded = ConfigManager(mgr.path)
    assert not getattr(loaded.config.api, f'{scope}_override').api_key
    assert (B, 'FAKE_B') == getattr(loaded, 'resolve_' + scope)()[:2]


@pytest.mark.parametrize('failed', [False, True])
def test_late_vlm_does_not_publish_or_deduplicate_next_region(tmp_path, monkeypatch, failed):
    mgr = ConfigManager(tmp_path / 'config.json')
    regions = [dict(id=name, name=name, left=i * 16, top=0, width=16, height=16) for i, name in enumerate('AB')]
    mgr.update({'screen_ocr': {'ocr_engine': 'vlm', 'regions': regions, 'active_region_id': 'A'}})
    hub = WsHub()
    events = []
    hub.set_observer(lambda event, data: events.append((event, data)))
    service = ScreenOcrService(mgr, AsyncMock(), hub)
    frame = np.zeros((16, 16, 3), dtype=np.uint8)
    monkeypatch.setattr(service, 'grab_region_arrays', lambda _: (frame, frame[:, :, 0]))
    monkeypatch.setattr(main, 'cfg_mgr', mgr)
    monkeypatch.setattr(main, 'ocr_service', service)
    monkeypatch.setattr(main, 'hub', hub)
    monkeypatch.setattr(main, '_current_status', lambda: {})
    async def scenario():
        started, resume = asyncio.Event(), asyncio.Event()
        async def cloud(*args, **kwargs):
            if not started.is_set():
                started.set()
                await resume.wait()
                if failed:
                    raise RuntimeError('旧选区云端错误')
            return {'entries': [{'en': 'same message', 'zh': '相同消息'}], 'latency_ms': 1, 'model': 'fake'}
        service.llm.translate_screenshot.side_effect = cloud
        task = asyncio.create_task(service.scan_active_region(force=False))
        await asyncio.wait_for(started.wait(), 2)
        await main.update_config({'screen_ocr': {'active_region_id': 'B'}})
        resume.set()
        assert (await task).get('skipped')
        assert not service._recent_entries and service._prev_gray is None
        assert (await service.scan_active_region(force=False))['entries']
    asyncio.run(scenario())
    assert ['单次翻译 · B'] == [item['label'] for event, item in events if event == 'ocr_result']
    assert not any(event == 'toast' for event, _ in events)
    assert ['单次翻译 · B'] == [item['label'] for item in hub.history['ocr']]
