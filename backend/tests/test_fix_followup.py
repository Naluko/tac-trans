"""复核遗漏的回归：假凭证、固定画面和模拟音频流，不访问外部服务或设备。"""
import asyncio
import base64
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock
import threading

import numpy as np
import pytest

from app.config import ConfigManager
from app.providers.llm import LlmClient
from app.providers.stt import SttClient
from app.services.screen_ocr import ScreenOcrService
from app.services.voice_out import VoiceOutService
from app.ws_hub import WsHub


@pytest.fixture
def mgr(tmp_path):
    manager = ConfigManager(path=tmp_path / 'config.json')
    manager.update({'api': {'llm_provider': 'deepseek', 'vlm_provider': 'deepseek',
                            'stt_provider': 'deepseek', 'providers': {'deepseek': {'api_key': 'FAKE_A'}}}})
    return manager


@pytest.mark.parametrize('capability', ['llm', 'vlm', 'stt'])
def test_override_never_inherits_key_from_other_address(mgr, capability):
    override = getattr(mgr.config.api, capability + '_override')
    override.enabled = True
    override.base_url = 'https://provider-b.example/v1'
    override.api_key = ''
    resolver = getattr(mgr, 'resolve_' + capability)
    # 配置解析保留目标和模型，但绝不返回其他地址的密钥。
    assert resolver()[:2] == ('https://provider-b.example/v1', '')
    llm = LlmClient(mgr)
    llm._post_chat = AsyncMock(return_value='OK')
    stt = SttClient(mgr, llm)
    stt._transcribe_http_asr = AsyncMock(return_value=('OK', 1, 'fake'))
    with pytest.raises(ValueError, match='API Key'):
        asyncio.run(stt.test_connection() if capability == 'stt' else llm.test_connection(capability=capability))
    llm._post_chat.assert_not_awaited()
    stt._transcribe_http_asr.assert_not_awaited()
    override.api_key = 'FAKE_B'
    assert resolver()[:2] == ('https://provider-b.example/v1', 'FAKE_B')
    override.base_url = mgr.config.api.providers['deepseek'].base_url + '/'
    override.api_key = ''
    assert resolver()[1] == 'FAKE_A'


@pytest.mark.parametrize('capability', ['llm', 'vlm', 'stt', 'chat_audio'])
def test_real_request_boundary_and_draft_credentials(mgr, monkeypatch, capability):
    import app.providers.llm as llm_module
    import app.providers.stt as stt_module
    override = getattr(mgr.config.api, ('stt' if capability == 'chat_audio' else capability) + '_override')
    override.enabled, override.base_url, override.api_key = True, 'https://provider-b.example/v1', ''
    if capability == 'chat_audio':
        override.stt_mode = 'chat_audio'
    response = SimpleNamespace(status_code=200, json=lambda: {
        'text': 'OK', 'choices': [{'message': {'content': '{"entries": []}'}}]})
    post = AsyncMock(return_value=response)
    monkeypatch.setattr(stt_module, '_make_test_wav_bytes', lambda: b'fake wav')
    # 只替换 HTTP 发送层，保留配置解析、实际翻译/识图/识音和空密钥校验。
    for module in (llm_module, stt_module):
        monkeypatch.setattr(module, 'get_http_client', lambda: SimpleNamespace(post=post))
    llm = LlmClient(mgr)
    stt = SttClient(mgr, llm)
    requests = {'llm': lambda: llm.translate_en_to_zh('hello'),
                'vlm': lambda: llm.translate_screenshot(b'fake image'),
                'stt': lambda: stt.transcribe_only(b'fake wav'),
                'chat_audio': lambda: stt.speech_to_translated(b'fake wav')}
    with pytest.raises(ValueError, match='API Key'):
        asyncio.run(requests[capability]())
    post.assert_not_awaited()
    draft = (stt.test_connection(api_key='FAKE_B') if capability in ('stt', 'chat_audio')
             else llm.test_connection(api_key='FAKE_B', capability=capability))
    asyncio.run(draft)
    assert override.api_key == ''  # 测试草稿凭证不写入已保存配置。
    override.api_key = 'FAKE_B'
    asyncio.run(requests[capability]())
    assert post.await_count == 2
    for call in post.await_args_list:
        endpoint = '/audio/transcriptions' if capability == 'stt' else '/chat/completions'
        assert override.base_url + endpoint == call.args[0]
        assert call.kwargs['headers']['Authorization'] == 'Bearer FAKE_B'
        if capability == 'stt':
            assert {'file': ('audio.wav', b'fake wav', 'audio/wav')} == call.kwargs['files']
            assert mgr.resolve_stt()[2] == call.kwargs['data']['model']
            assert 'json' not in call.kwargs
        elif capability == 'chat_audio':
            payload = call.kwargs['json']
            assert mgr.resolve_stt()[2] == payload['model']
            # 测试和正式请求均应发送音频 JSON，不能混入 DeepSeek ASR 表单。
            assert {'type': 'input_audio', 'input_audio': {'format': 'wav',
                    'data': 'data:audio/wav;base64,' + base64.b64encode(b'fake wav').decode()}} == payload['messages'][0]['content'][0]
            assert 'files' not in call.kwargs and 'data' not in call.kwargs


@pytest.mark.parametrize('after_success', [False, True])
def test_vlm_monitor_retries_failed_frame_then_deduplicates(mgr, monkeypatch, after_success):
    import app.services.screen_ocr as module
    mgr.config.screen_ocr.ocr_engine = 'vlm'
    llm = AsyncMock()
    result = {'entries': [{'orig': 'Enemy at bridge', 'zh': '桥上有敌人'}], 'latency_ms': 1, 'model': 'fake'}
    llm.translate_screenshot.side_effect = ([result] if after_success else []) + [TimeoutError(), result]
    ocr = ScreenOcrService(mgr, llm, WsHub())
    frame = np.zeros((8, 8, 3), dtype=np.uint8)
    ocr.grab_region_arrays = lambda _: (frame.copy(), frame[:, :, 0].copy())
    ocr.get_active_region = lambda: SimpleNamespace(name='测试', model_dump=lambda: {})
    waits = []
    async def tick(delay):
        waits.append(delay)
        if after_success and len(waits) == 1:
            frame[:] = 255
        if len(waits) >= 5:
            ocr._monitoring = False
    # 保留实际监控、识图、去重流程，只替换等待，避免测试耗费退避时间。
    namespace = SimpleNamespace(**{k: getattr(asyncio, k) for k in
                                  ('to_thread', 'wait_for', 'TimeoutError', 'CancelledError')}, sleep=tick)
    monkeypatch.setattr(module, 'asyncio', namespace)
    ocr._monitoring = True
    asyncio.run(ocr._monitor_loop())
    assert llm.translate_screenshot.await_count == (3 if after_success else 2)
    assert len(ocr.hub.history['ocr']) == 1
    assert np.array_equal(ocr._prev_gray, frame[:, :, 0])
    assert 1.5 in waits  # 失败后仍经过现有退避，不连续重发。


@pytest.fixture
def playing_service(mgr, monkeypatch):
    import app.services.voice_out as module
    tts, stt = AsyncMock(), AsyncMock()
    tts.synthesize_pcm.return_value = (np.zeros(12000, dtype=np.float32), 16000, 1)
    stt.speech_to_translated.return_value = {'translated': 'test', 'original': '测试', 'latency_ms': 1}
    service = VoiceOutService(mgr, stt, tts, WsHub())
    entered, release = threading.Event(), threading.Event()
    events = []
    class Stream:
        def start(self): events.append('start')
        def write(self, chunk):
            events.append('write')
            entered.set()
            release.wait(3)
        def stop(self): events.append('stop')
        def abort(self): events.append('abort')
        def close(self): events.append('close')
    monkeypatch.setattr(module.sd, 'query_devices', lambda *a, **kw:
                        {'hostapi': 0, 'default_samplerate': 16000, 'max_output_channels': 1})
    monkeypatch.setattr(module.sd, 'query_hostapis', lambda: [{'name': 'fake'}])
    monkeypatch.setattr(module.sd, 'OutputStream', lambda **kw: Stream())
    monkeypatch.setattr(module, '_resolve_preferred_default_output', lambda: 0)
    monkeypatch.setattr(module, 'hold_game_ptt_key', lambda *a, **kw: nullcontext())
    monkeypatch.setattr(service, '_resolve_device', lambda *a, **kw: 0)
    return service, entered, release, events


@pytest.mark.parametrize('queued', [False, True])
@pytest.mark.parametrize('cancel_waiter', [False, True])
def test_shutdown_waits_for_playback_and_closes_stream(playing_service, queued, cancel_waiter):
    service, entered, release, events = playing_service
    async def scenario():
        if queued:
            service._recording = True
            service._chunks = [np.zeros(8000, dtype=np.float32)]
            await service.stop_recording_ptt()
            task = service._worker
        else:
            task = asyncio.create_task(service.speak_target_direct('test'))
        shutdown = None
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            shutdown = asyncio.create_task(service.shutdown())
            await asyncio.sleep(0.05)
            assert not shutdown.done(), '退出不能先于正在写入的播放线程结束'
            assert service.status()['state'] == 'speaking'
            if cancel_waiter:
                shutdown.cancel()
                await asyncio.gather(shutdown, return_exceptions=True)
                shutdown = asyncio.create_task(service.shutdown())
                await asyncio.sleep(0)
                assert not shutdown.done(), '重复关闭必须等待同一资源回收任务'
            release.set()
            await asyncio.wait_for(shutdown, 2)
            assert task.done() and events[-1] == 'close'
            assert events.count('write') == 1 and 'abort' in events
            assert service.status()['state'] == 'idle'
            with pytest.raises(ValueError, match='关闭'):
                await service.speak_target_direct('禁止退出后重新播放')
            with pytest.raises(ValueError, match='关闭'):
                await service.start_recording_ptt()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            if shutdown:
                await shutdown
    asyncio.run(scenario())


def test_shutdown_cancels_tts_and_waiting_speech(playing_service):
    service, _, _, events = playing_service
    async def scenario():
        entered = asyncio.Event()
        async def synthesize(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()
        service.tts.synthesize_pcm.side_effect = synthesize
        speaking = asyncio.create_task(service.speak_target_direct('合成中'))
        await asyncio.wait_for(entered.wait(), 2)
        waiting = asyncio.create_task(service.speak_target_direct('等待播放锁'))
        await asyncio.sleep(0)
        await asyncio.wait_for(service.shutdown(), 2)
        assert speaking.cancelled() and waiting.cancelled()
        assert not events and not service._speech_tasks
        assert service.status()['state'] == 'idle'
        assert service.tts.synthesize_pcm.await_count == 1
        await service.shutdown()
    asyncio.run(scenario())


def test_normal_playback_drains_without_abort(playing_service):
    service, _, release, events = playing_service
    release.set()
    async def scenario():
        await service.speak_target_direct('正常播放')
        assert events.count('write') > 1 and events[-2:] == ['stop', 'close']
        assert 'abort' not in events and not service._speech_tasks
        await service.shutdown()
    asyncio.run(scenario())
