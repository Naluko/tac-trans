"""模拟截图、识别和云端传输，保留真实的监控、区域切换、去重及发布流程。"""
import asyncio
import threading
from unittest.mock import AsyncMock

import numpy as np
import pytest

from app import main
from app.config import ConfigManager
from app.services.screen_ocr import ScreenOcrService
from app.ws_hub import WsHub


@pytest.fixture
def local_service(tmp_path, monkeypatch):
    mgr = ConfigManager(tmp_path / 'config.json')
    regions = [dict(id=name, name=name, left=i, top=0, width=16, height=16) for i, name in enumerate('AB')]
    mgr.update({'screen_ocr': {'ocr_engine': 'local_ocr', 'regions': regions, 'active_region_id': 'A',
                               'monitor_interval_ms': 800}})
    hub, events = WsHub(), []
    hub.set_observer(lambda event, data: events.append((event, data)))
    service = ScreenOcrService(mgr, AsyncMock(), hub)
    frame = np.zeros((16, 16, 3), dtype=np.uint8)
    monkeypatch.setattr(service, 'grab_region_arrays', lambda rect: (frame + rect['left'], frame[:, :, 0]))
    monkeypatch.setattr(service.local_ocr, 'extract_lines', lambda *_: (['same message'], 1))
    monkeypatch.setattr(service, 'launch_selector', AsyncMock(return_value=regions[0]))
    monkeypatch.setattr(main, 'cfg_mgr', mgr)
    monkeypatch.setattr(main, 'ocr_service', service)
    monkeypatch.setattr(main, 'hub', hub)
    monkeypatch.setattr(main, '_current_status', lambda: {})
    return service, events


@pytest.mark.parametrize('path', ['manual', 'monitor', 'snip'])
@pytest.mark.parametrize('stage', ['cloud', 'failure', 'preview'])
def test_local_result_ownership(local_service, monkeypatch, path, stage):
    service, events = local_service

    async def scenario():
        started, resume = asyncio.Event(), asyncio.Event()
        b_started, b_resume = asyncio.Event(), asyncio.Event()
        preview_resume = threading.Event()
        loop = asyncio.get_running_loop()

        async def translate(lines):
            if not started.is_set():
                if stage != 'preview':
                    started.set()
                    await resume.wait()
                    if stage == 'failure':
                        raise RuntimeError('模拟旧请求失败')
            else:
                b_started.set()
                await b_resume.wait()
            return {'entries': [{'en': lines[0], 'zh': '相同消息'}], 'model': 'fake', 'latency_ms': 1}

        def preview(frame):
            if stage == 'preview' and frame[0, 0, 0] == 0:
                loop.call_soon_threadsafe(started.set)
                assert preview_resume.wait(5)
            return 'preview'

        service.llm.translate_chat_lines.side_effect = translate
        monkeypatch.setattr(service, 'encode_preview', preview)
        if path == 'monitor':
            await service.start_monitor()
        else:
            request = service.snip_and_translate() if path == 'snip' else service.scan_active_region(via_hotkey=True)
            task = asyncio.create_task(request)
        try:
            await asyncio.wait_for(started.wait(), 4)
            if path == 'monitor':
                task, = service._bg_tasks
            await main.update_config({'screen_ocr': {'active_region_id': 'B'}})
            if path == 'monitor':
                # B 已登记同文请求且尚未完成，此时释放 A 才能检测旧 finally 误删 B。
                await asyncio.wait_for(b_started.wait(), 4)
            resume.set()
            preview_resume.set()
            if path == 'snip' and stage == 'failure':
                with pytest.raises(RuntimeError, match='模拟旧请求失败'):
                    await task
            else:
                result = await task
                if path == 'manual':
                    assert result == {'skipped': True, 'reason': 'region_changed'}
            assert not service._recent_entries and not service._retry
            if path == 'monitor':
                assert service._is_text_seen('same message')
                b_resume.set()
                await asyncio.wait_for(asyncio.gather(*service._bg_tasks), 4)
                assert not service._in_flight_lines
            elif path == 'manual':
                b_resume.set()
                assert (await service.scan_active_region(force=False))['entries']
        finally:
            resume.set()
            b_resume.set()
            preview_resume.set()
            await service.stop_monitor()

    asyncio.run(scenario())
    expected = {'monitor': ['B'], 'manual': ['单次翻译 · B'], 'snip': [] if stage == 'failure' else ['即时框选']}[path]
    assert expected == [item['label'] for item in service.hub.history['ocr']]
    assert expected == [item['label'] for event, item in events if event == 'ocr_result']
    assert int(path == 'snip' and stage == 'failure') == sum(event == 'toast' for event, _ in events)
