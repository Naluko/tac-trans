import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.config import ConfigManager
from app.security import get_session_token


@pytest.mark.parametrize('route,cap', [('test-api', 'llm'), ('test-api', 'vlm'),
                                      ('provider-models', 'llm'), ('test-stt', 'stt')])
def test_probe_credentials_follow_target(route, cap, tmp_path, monkeypatch):
    import app.main as main
    from app.providers import llm

    mgr = ConfigManager(path=tmp_path / 'config.json')
    mgr.update({'api': {'providers': {'deepseek': {'api_key': 'key-A'},
                                      'siliconflow': {'api_key': ''}}}})
    for obj, attr in [(main, 'cfg_mgr'), (main.llm_client, 'cfg_mgr'), (main.stt_client, 'cfg_mgr')]:
        monkeypatch.setattr(obj, attr, mgr)
    client = TestClient(main.app, base_url='http://127.0.0.1:18765')
    payload = {'capability': cap} if cap != 'stt' else {'stt_mode': 'transcriptions'}
    def post(**changes):
        return client.post('/api/' + route, json=payload | changes,
                           headers={'X-TacTrans-Token': get_session_token()})

    # 只观察发送边界；假凭证、假地址和响应均不离开进程。
    chat = AsyncMock(return_value='OK')
    models = AsyncMock()
    import httpx
    models.get.return_value = httpx.Response(200, json={'data': [{'id': 'demo'}]})
    speech = AsyncMock(return_value=('测试', 1, 'demo'))
    monkeypatch.setattr(main.llm_client, '_post_chat', chat)
    monkeypatch.setattr(llm, 'get_http_client', lambda: models)
    monkeypatch.setattr(main.stt_client, '_transcribe_http_asr', speech)
    for args in [{'provider': 'siliconflow'}, {'base_url': 'https://other.example/v1'},
                 {'provider': 'deepseek', 'base_url': 'https://other.example/v1'}]:
        assert post(**args).status_code == 400
    assert not any(mock.await_count for mock in (chat, models.get, speech))
    mgr.config.api.providers['siliconflow'].api_key = 'key-B'
    assert post(provider='siliconflow').status_code == 200
    if route == 'test-api':
        url, key = chat.await_args.args[:2]
    elif route == 'provider-models':
        url = models.get.await_args.args[0]
        key = models.get.await_args.kwargs['headers']['Authorization'].removeprefix('Bearer ')
    else:
        url, key = (speech.await_args.kwargs[k] for k in ('base_url', 'api_key'))
    assert 'siliconflow' in url and key == 'key-B'


def test_default_vlm_probe_uses_only_active_vlm(tmp_path, monkeypatch):
    from app.providers.llm import LlmClient
    mgr = ConfigManager(path=tmp_path / 'config.json')
    mgr.update({'api': {'llm_provider': 'deepseek', 'vlm_provider': 'zhipu',
                        'providers': {'deepseek': {'api_key': 'llm-A'}, 'zhipu': {'api_key': 'vlm-B'}}}})
    client = LlmClient(mgr)
    chat = AsyncMock(return_value='OK')
    monkeypatch.setattr(client, '_post_chat', chat)
    # 空目标保留当前能力的配置，视觉请求不能走文本模型的默认凭证。
    asyncio.run(client.test_connection(capability='vlm'))
    assert chat.await_args.args[:2] == mgr.resolve_vlm()[:2]
    assert chat.await_args.args[1] == 'vlm-B'


def test_doubao_probe_rejects_draft_address_without_new_key(tmp_path, monkeypatch):
    from app.providers.llm import LlmClient
    from app.providers.stt import SttClient
    mgr = ConfigManager(path=tmp_path / 'config.json')
    mgr.update({'api': {'providers': {'doubao_speech': {'api_key': 'asr-B'}}}})
    client = SttClient(mgr, LlmClient(mgr))
    send = AsyncMock()
    monkeypatch.setattr(client, '_transcribe_doubao_asr', send)
    with pytest.raises(ValueError, match='API Key'):
        asyncio.run(client.test_connection(provider='doubao_speech', base_url='https://other.example'))
    send.assert_not_awaited()


def test_static_ocr_recovers_after_timeout(tmp_path, monkeypatch):
    import numpy as np
    from app.services.screen_ocr import ScreenOcrService
    from app.ws_hub import WsHub

    llm = AsyncMock()
    lines = ['Alice: enemy at the bridge']
    llm.translate_chat_lines.side_effect = [TimeoutError(), {'entries': [{'orig': lines[0], 'zh': '桥上有敌人'}],
                                                              'latency_ms': 1, 'model': 'demo'}]
    ocr = ScreenOcrService(ConfigManager(path=tmp_path / 'cfg.json'), llm, WsHub())
    frame = np.zeros((8, 8, 3), dtype=np.uint8)
    ocr._update_screen_snapshot(lines)
    async def scan():
        return await ocr._translate_and_broadcast_lines(lines, frame, mode='chat', label='游戏',
                                                       ocr_ms=1, remember_for_dedup=True)
    with pytest.raises(TimeoutError):
        asyncio.run(scan())
    assert ocr._filter_fresh_local_lines(lines) == []
    due = ocr._retry[0][2]
    # 只推进去重逻辑的时钟，不等待真实退避时间。
    from types import SimpleNamespace
    import app.services.screen_ocr as module
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: due + 1))
    assert ocr._filter_fresh_local_lines(lines) == lines
    assert asyncio.run(scan())['entries'][0]['zh'] == '桥上有敌人'
    assert not ocr._retry and ocr._is_text_seen(lines[0], due + 1000)
    asyncio.run(ocr.stop_monitor())
    assert not ocr._is_text_seen(lines[0])


@pytest.mark.parametrize('source', ['你好', 'hello'])
@pytest.mark.parametrize('busy', [True, False])
def test_clipboard_reports_actual_result(source, busy, monkeypatch):
    from app.services import text_trans
    from app.ws_hub import WsHub
    llm = AsyncMock()
    llm.translate_zh_to_target.return_value = {'zh': '你好', 'target_text': 'hello', 'latency_ms': 1}
    llm.translate_en_to_zh.return_value = {'zh': '你好', 'en': 'hello', 'latency_ms': 1}
    hub = WsHub()
    events = []
    hub.set_observer(lambda event, data: events.append((event, data)))
    monkeypatch.setattr(text_trans.pyperclip, 'paste', lambda: source)
    def copy(_text):
        if busy:
            raise OSError('剪贴板占用')
    monkeypatch.setattr(text_trans.pyperclip, 'copy', copy)
    item = asyncio.run(text_trans.TextTransService(llm, hub).translate_clipboard())
    assert item['copied'] is not busy and bool(item.get('copy_error')) == busy
    assert item['translated'] and hub.history['quick_text'][-1] == item
    assert events[-1][1]['level'] == ('warn' if busy else 'success')


def test_invalid_hotkey_does_not_persist(tmp_path, monkeypatch):
    from pynput import keyboard
    import app.main as main
    from app.services.hotkeys import validate_hotkey_spec
    for raw in ('CapsLock', '<caps_lock>', 'Ctrl+CapsLock'):
        keys = keyboard.HotKey.parse(validate_hotkey_spec(raw))
        assert keyboard.Listener().canonical(keyboard.Key.caps_lock) in keys
    mgr = ConfigManager(path=tmp_path / 'cfg.json')
    monkeypatch.setattr(main, 'cfg_mgr', mgr)
    before = mgr.config.hotkeys.ptt
    client = TestClient(main.app, base_url='http://127.0.0.1:18765')
    r = client.put('/api/config', json={'hotkeys': {'ptt': 'not-a-key'}},
                   headers={'X-TacTrans-Token': get_session_token()})
    assert r.status_code == 400 and mgr.config.hotkeys.ptt == before


@pytest.fixture
def queued_voice_service(tmp_path, monkeypatch):
    import numpy as np
    from app.services.voice_out import VoiceOutService
    from app.ws_hub import WsHub
    hub, stt, tts = WsHub(), AsyncMock(), AsyncMock()
    service = VoiceOutService(ConfigManager(path=tmp_path / 'cfg.json'), stt, tts, hub)
    def capture(channel):
        # 模拟已采集足够长的音频，保留真实停录、排队和状态广播逻辑。
        service._recording = True
        service._rec_started_at += 1
        service._channel_override = channel
        service._chunks = [np.zeros(8000, dtype=np.float32)]
        return {'recording': True}
    monkeypatch.setattr(service, 'start_recording', capture)
    monkeypatch.setattr(service, '_play_to_targets', lambda *_: None)
    tts.synthesize_pcm.return_value = (np.zeros(10), 16000, 1)
    return service, stt, hub


def test_next_capture_during_previous_translation(queued_voice_service):
    service, stt, hub = queued_voice_service
    statuses = []
    hub.set_observer(lambda event, data: statuses.append(data) if event == 'voice_out_status' else None)
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        async def translate(*args, **kwargs):
            entered.set()
            await release.wait()
            return {'translated': str(stt.speech_to_translated.await_count), 'original': '报点', 'latency_ms': 1}
        stt.speech_to_translated.side_effect = translate
        await service.start_recording_ptt('channel_1')
        assert (await service.stop_recording_ptt())['queued']
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert (await service.start_recording_ptt('channel_2'))['recording']
        await service._broadcast_state()
        assert (await service.stop_recording_ptt())['queued']
        assert statuses[-1]['recording'] is False and statuses[-1]['pending'] == 2
        # 旧录音超时不能误停新一轮；后台两句结束也不能覆盖第三次采集。
        assert (await service.start_recording_ptt('channel_1'))['recording']
        assert (await service.stop_recording_ptt(expected_start=1))['skipped']
        statuses.clear()
        release.set()
        await asyncio.wait_for(service._queue.join(), timeout=2)
        assert statuses and all(status['state'] == 'recording' for status in statuses)
        assert service.status()['state'] == 'recording'
        await service.stop_recording_ptt()
        await asyncio.wait_for(service._queue.join(), timeout=2)
        assert [item['target_text'] for item in hub.history['voice_out']] == ['1', '2', '3']
        assert service.status()['state'] == 'idle'
        await service.shutdown()
    asyncio.run(scenario())


def test_shutdown_cancels_voice_worker_and_pending_audio(queued_voice_service):
    service, stt, _ = queued_voice_service
    async def scenario():
        entered = asyncio.Event()
        async def translate(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()
        stt.speech_to_translated.side_effect = translate
        await service.start_recording_ptt()
        await service.stop_recording_ptt()
        await asyncio.wait_for(entered.wait(), timeout=2)
        await service.start_recording_ptt()
        await service.stop_recording_ptt()
        worker = service._worker
        await service.shutdown()
        await asyncio.wait_for(service._queue.join(), timeout=2)
        assert worker.done() and service._worker is None
        assert service.status()['pending'] == 0 and service.status()['state'] == 'idle'
    asyncio.run(scenario())
