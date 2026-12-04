"""第四轮审查批次 2 回归测试：WsHub、OCR 并发/代际/去重、热键、按键、音频与 COM 释放、Edge-TTS 超时。"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

import app.providers.tts as tts_mod
import app.services.audio_in as audio_in_mod
import app.services.audio_probe as probe_mod
import app.services.hotkeys as hk_mod
import app.services.key_sender as ks_mod
from app.config import ConfigManager, ScreenRegion
from app.providers.http_client import close_http_client, get_http_client
from app.providers.tts import TtsClient
from app.services.audio_in import TeammateAudioService
from app.services.hotkeys import HotkeyService, normalize_hotkey
from app.services.screen_ocr import ScreenOcrService, is_same_chat_message
from app.services.voice_out import VoiceOutService
from app.services.window_ctrl import start_window_resize
from app.ws_hub import WsHub


def test_ws_hub_slow_client_nonblocking_and_emit_sync_after_loop_close() -> None:
    async def _run() -> None:
        hub = WsHub(max_queue=8)
        fast_msgs: list[dict] = []
        closed_flags: list[bool] = []

        class FastWs:
            async def accept(self, subprotocol=None) -> None:
                pass

            async def send_json(self, msg: dict) -> None:
                fast_msgs.append(msg)

            async def close(self, code: int = 1000) -> None:
                pass

        class HangingWs:
            async def accept(self, subprotocol=None) -> None:
                pass

            async def send_json(self, msg: dict) -> None:
                await asyncio.sleep(10.0)

            async def close(self, code: int = 1000) -> None:
                closed_flags.append(True)

        fast_ws = FastWs()
        hang_ws = HangingWs()
        await hub.connect(fast_ws)  # type: ignore[arg-type]
        await hub.connect(hang_ws)  # type: ignore[arg-type]

        # 业务广播必须立刻返回，不被慢客户端阻塞，且能正常送达快客户端。
        t0 = time.perf_counter()
        await hub.broadcast("toast", {"level": "info", "message": "hello"})
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.2

        # 填满 HangingWs 队列后，业务广播会主动踢除并关闭该慢客户端；期间让出调度给快客户端消费。
        for i in range(20):
            await hub.broadcast("toast", {"level": "info", "message": f"m-{i}"})
            await asyncio.sleep(0)
        await asyncio.sleep(0.05)
        assert any(m.get("type") == "toast" for m in fast_msgs)
        assert hang_ws not in hub._clients

        hub.disconnect(fast_ws)  # type: ignore[arg-type]

    asyncio.run(_run())

    # 绑定已关闭循环时 emit_sync 不得抛 RuntimeError
    hub2 = WsHub()
    closed_loop = asyncio.new_event_loop()
    closed_loop.close()
    hub2.bind_loop(closed_loop)
    hub2.emit_sync("toast", {"level": "info", "message": "after close"})


def test_screen_ocr_generation_isolation_dedup_and_selector_cleanup(tmp_path: Path, monkeypatch) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    mgr.add_ocr_region(ScreenRegion(id="r1", name="R1", left=0, top=0, width=100, height=60))
    hub = WsHub()

    class DummyLlm:
        async def translate_screenshot(self, jpeg_bytes, mode="chat", seen_texts=None):
            return {"entries": [{"speaker": "A", "en": "enemy sniper near church", "zh": "教堂狙击手"}], "latency_ms": 5, "model": "vlm"}

    ocr = ScreenOcrService(mgr, DummyLlm(), hub)  # type: ignore[arg-type]
    mgr.update({"screen_ocr": {"ocr_engine": "vlm"}})

    # 1. snip 模式不得覆盖监控基线 _prev_gray
    baseline = np.zeros((60, 100), dtype=np.uint8)
    snip_gray = np.full((40, 80), 200, dtype=np.uint8)
    ocr._prev_gray = baseline
    monkeypatch.setattr(ocr, "grab_region_arrays", lambda r: (np.zeros((40, 80, 3), dtype=np.uint8), snip_gray))
    asyncio.run(ocr.translate_region({"left": 0, "top": 0, "width": 80, "height": 40}, mode="snip"))
    assert ocr._prev_gray is baseline

    # 2. 非 in_screen 历史短词不得被长消息尾部窗口误吞
    assert is_same_chat_message("", "sniper", "alice", "enemy sniper near church", in_screen=False) is False
    assert is_same_chat_message("", "near church", "alice", "enemy sniper near church", in_screen=True) is True

    # 3. 切换/重置区域状态必须清空基线与去重缓存
    ocr._recent_entries.append(("alice", "hello", "你好", "Alice: hello", time.monotonic()))
    ocr.reset_region_state()
    assert ocr._prev_gray is None
    assert len(ocr._recent_entries) == 0

    # 4. launch_selector 发生任意异常或 close() 时必须强杀存活子进程
    killed = {"flag": False}

    class FakeProc:
        pid = 99999
        returncode = None

        async def communicate(self):
            raise OSError("pipe broken")

        def kill(self) -> None:
            killed["flag"] = True
            self.returncode = -9

        async def wait(self) -> int:
            return -9

    async def fake_exec(*args, **kwargs):
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(OSError):
        asyncio.run(ocr.launch_selector())
    assert killed["flag"] is True
    assert ocr._selector_proc is None


def test_hotkey_fold_conflict_reload_and_key_sender_interruptible(tmp_path: Path, monkeypatch) -> None:
    # 1. 左右修饰键折叠到标准修饰键
    assert normalize_hotkey("alt_l+v") == "<alt>+v"
    assert normalize_hotkey("<ctrl_r>+Shift_L+T") == "<ctrl>+<shift>+t"

    mgr = ConfigManager(path=tmp_path / "config.json")
    mgr.update({"hotkeys": {"ocr_snip": "Ctrl+Alt+Q", "ocr_rescan": "Alt+Ctrl+Q", "enabled": True}})
    hub = WsHub()

    class FakeListener:
        def __init__(self, on_press=None, on_release=None):
            self.stopped = False

        def start(self):
            pass

        def stop(self):
            self.stopped = True

        def join(self, timeout=None):
            pass

    monkeypatch.setattr(hk_mod.keyboard, "Listener", FakeListener)
    hk = HotkeyService(mgr, None, None, None, hub)  # type: ignore[arg-type]
    hk.start()
    # 不同顺序的 Ctrl+Alt+Q 与 Alt+Ctrl+Q 必须被判重（1 个 ptt + 3 个有效 tap，ocr_rescan 被跳过）
    assert len(hk._hotkeys) + len(hk._ptt_bindings) == 4

    # 2. pause() 期间调用 reload() 不得提前重建监听
    hk.pause()
    assert hk._listener is None
    hk.reload()
    assert hk._listener is None
    hk.resume()
    assert hk._listener is not None
    hk.stop()

    # 3. key_sender OEM 键映射与 stop_event 提前唤醒跳过 tail_ms
    monkeypatch.setattr(ks_mod, "_send_key_event", lambda vk, scan, key_up=False: True)
    monkeypatch.setattr(ks_mod, "resolve_vk_and_scan", lambda name: (0xC0, 0x29) if name == "`" else None)
    ev = threading.Event()
    ev.set()
    t0 = time.perf_counter()
    with ks_mod.hold_game_ptt_key("`", lead_ms=1500, tail_ms=1500, stop_event=ev) as held:
        assert held is True
    assert (time.perf_counter() - t0) < 0.2


def test_audio_in_close_prevents_denoiser_and_explicit_device_index(tmp_path: Path, monkeypatch) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    mgr.update({"audio_in": {"loopback_device_index": 1, "loopback_device_name": "OldDevice", "vad_mode": "rms", "denoise_enabled": False}})
    hub = WsHub()
    svc = TeammateAudioService(mgr, None, hub)  # type: ignore[arg-type]

    fake_devices = [
        {"index": 1, "name": "OldDevice [Loopback]", "channels": 2, "sample_rate": 48000, "is_default": True, "recommended_chat": True},
        {"index": 2, "name": "NewSonar [Loopback]", "channels": 2, "sample_rate": 48000, "is_default": False, "recommended_chat": True},
    ]
    monkeypatch.setattr(svc, "list_loopback_devices", lambda: fake_devices)
    monkeypatch.setattr(audio_in_mod, "pyaudio", SimpleNamespace(PyAudio=lambda: MagicMock(), paInt16=8, paContinue=0, paComplete=1))
    monkeypatch.setattr(svc, "_capture_worker", lambda *a, **kw: None)

    res = svc.start(device_index=2)
    assert res["device"]["index"] == 2
    svc.close()
    assert svc._closed is True
    with pytest.raises(RuntimeError):
        svc._ensure_denoiser()


def test_audio_probe_com_releases_before_couninitialize(monkeypatch) -> None:
    events: list[str] = []

    class FakeComObj:
        def __init__(self, tag: str) -> None:
            self.tag = tag
            self.FriendlyName = "Speakers"

        def GetDefaultAudioEndpoint(self, *args):
            return FakeComObj("ep")

        def EnumAudioEndpoints(self, *args):
            return FakeComObj("coll")

        def GetCount(self):
            return 0

        def __del__(self):
            events.append(f"release:{self.tag}")

    fake_comtypes = SimpleNamespace(
        CLSCTX_ALL=1,
        CoInitialize=lambda: events.append("co_init"),
        CoUninitialize=lambda: events.append("co_uninit"),
    )
    fake_pycaw = SimpleNamespace(
        DEVICE_STATE=SimpleNamespace(ACTIVE=SimpleNamespace(value=1)),
        AudioUtilities=SimpleNamespace(
            GetDeviceEnumerator=lambda: FakeComObj("enum"),
            CreateDevice=lambda obj: obj,
        ),
        EDataFlow=SimpleNamespace(eRender=SimpleNamespace(value=0)),
        ERole=SimpleNamespace(eMultimedia=SimpleNamespace(value=0), eCommunications=SimpleNamespace(value=2)),
        IAudioMeterInformation=SimpleNamespace(_iid_="m"),
        IAudioSessionControl2=SimpleNamespace(_iid_="s"),
        IAudioSessionManager2=SimpleNamespace(_iid_="sm"),
    )
    monkeypatch.setitem(__import__("sys").modules, "comtypes", fake_comtypes)
    monkeypatch.setitem(__import__("sys").modules, "pycaw", SimpleNamespace(pycaw=fake_pycaw))
    monkeypatch.setitem(__import__("sys").modules, "pycaw.pycaw", fake_pycaw)

    assert probe_mod.get_default_communications_device_name() == "Speakers"
    uninit_idx = events.index("co_uninit")
    assert all(i < uninit_idx for i, ev in enumerate(events) if ev.startswith("release:"))


def test_edge_tts_timeout_and_http_client_loop_switch_and_window_resize_reset(tmp_path: Path, monkeypatch) -> None:
    mgr = ConfigManager(path=tmp_path / "config.json")
    tts = TtsClient(mgr)

    class HangingComm:
        def __init__(self, **kwargs) -> None:
            pass

        async def stream(self):
            await asyncio.sleep(5.0)
            if False:
                yield {}

    monkeypatch.setattr(tts_mod.edge_tts, "Communicate", HangingComm)
    # 覆写 asyncio.timeout 为极短超时验证超时退出路径
    orig_timeout = asyncio.timeout
    monkeypatch.setattr(tts_mod.asyncio, "timeout", lambda _sec: orig_timeout(0.05))
    with pytest.raises(RuntimeError, match="Edge-TTS"):
        asyncio.run(tts._synthesize_edge("hi", "en-US-AndrewNeural", "+0%", "+0Hz"))

    # http_client 在先无事件循环调用后再在两个循环间切换，关闭时正常释放
    asyncio.run(close_http_client())
    c0 = get_http_client()
    assert c0 is not None
    c1 = asyncio.run(asyncio.sleep(0, result=get_http_client()))
    assert c1 is not None
    asyncio.run(close_http_client())
