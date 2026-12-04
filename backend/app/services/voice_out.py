from __future__ import annotations

import asyncio
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import numpy as np
import sounddevice as sd

from app.config import ConfigManager
from app.providers.stt import SttClient
from app.providers.tts import TtsClient
from app.services.audio_in import TARGET_SR, pcm_f32_to_wav_bytes, resample_mono_f32
from app.services.key_sender import hold_game_ptt_key
from app.ws_hub import WsHub

MAX_PENDING_RECORDINGS = 16
MIN_RECORDING_SEC = 0.25


def _resample_audio(audio: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """Band-limited FFT resampling (zero aliasing buzz) + DC removal + smooth cosine fade-in/out."""
    if audio.size == 0 or dst_sr <= 0:
        return np.zeros((0, 1), dtype=np.float32)
    if audio.ndim == 1:
        audio = audio.reshape(-1, 1)

    audio = audio.astype(np.float32, copy=True)
    # Remove any DC offset that can cause audible clicks/buzz on open/close
    audio -= np.mean(audio, axis=0, keepdims=True)

    if src_sr > 0 and src_sr != dst_sr:
        src_len = audio.shape[0]
        dst_len = max(1, int(round(src_len * dst_sr / src_sr)))
        cols: list[np.ndarray] = []
        for ch in range(audio.shape[1]):
            spec = np.fft.rfft(audio[:, ch])
            target_bins = dst_len // 2 + 1
            if target_bins > spec.size:
                out_spec = np.zeros(target_bins, dtype=np.complex128)
                out_spec[: spec.size] = spec
            else:
                out_spec = spec[:target_bins]
            resampled = np.fft.irfft(out_spec, n=dst_len) * (dst_len / float(src_len))
            cols.append(resampled.astype(np.float32))
        audio = np.stack(cols, axis=1)

    # Apply 12ms cosine fade-in / fade-out to eliminate start/stop pops
    fade_n = min(int(dst_sr * 0.012), audio.shape[0] // 4)
    if fade_n > 1:
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, fade_n, dtype=np.float32)))
        audio[:fade_n, :] *= ramp[:, None]
        audio[-fade_n:, :] *= ramp[::-1, None]

    # Add 50ms leading silence & 160ms trailing silence so WASAPI/VB-Cable drains cleanly
    lead_pad = np.zeros((int(dst_sr * 0.05), audio.shape[1]), dtype=np.float32)
    tail_pad = np.zeros((int(dst_sr * 0.16), audio.shape[1]), dtype=np.float32)
    out = np.concatenate([lead_pad, audio, tail_pad], axis=0)
    return np.ascontiguousarray(np.clip(out, -0.95, 0.95), dtype=np.float32)


def _match_channels(audio: np.ndarray, target_ch: int) -> np.ndarray:
    """Convert mono/stereo audio to exact target channel count (for 7.1/8ch WASAPI, maps stereo to FL/FR)."""
    if audio.ndim == 1:
        audio = audio.reshape(-1, 1)
    src_ch = audio.shape[1]
    if target_ch <= 1:
        out = audio.mean(axis=1, keepdims=True) if src_ch > 1 else audio
    elif target_ch == 2:
        out = np.repeat(audio, 2, axis=1) if src_ch == 1 else audio[:, :2]
    else:
        # Multi-channel WASAPI device (e.g. 8ch 7.1 SteelSeries Sonar): place clean stereo on FL (0) & FR (1)
        stereo = np.repeat(audio, 2, axis=1) if src_ch == 1 else audio[:, :2]
        out = np.zeros((stereo.shape[0], target_ch), dtype=np.float32)
        out[:, 0] = stereo[:, 0]
        out[:, 1] = stereo[:, 1]
    return np.ascontiguousarray(out, dtype=np.float32)


def _resolve_preferred_default_output() -> int | None:
    """Prefer Windows WASAPI default output over PortAudio's legacy MME default to avoid crackle."""
    try:
        hostapis = sd.query_hostapis()
        for api in hostapis:
            if "WASAPI" in str(api.get("name", "")):
                def_out = int(api.get("default_output_device", -1))
                if def_out >= 0:
                    return def_out
    except Exception:
        pass
    return None


MAX_RECORDING_SEC = 15.0


class VoiceOutService:
    """Captures user's Chinese mic input, translates to short FPS English, synthesizes TTS, and routes to virtual mic."""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        stt: SttClient,
        tts: TtsClient,
        hub: WsHub,
    ) -> None:
        self.cfg_mgr = cfg_mgr
        self.stt = stt
        self.tts = tts
        self.hub = hub
        self._loop: asyncio.AbstractEventLoop | None = None
        self._recording = False
        self._stream: sd.InputStream | None = None
        self._chunks: list[np.ndarray] = []
        self._rec_sr: int = 16000
        self._rec_started_at: float = 0.0
        self._auto_stop_triggered: bool = False
        self._lock = threading.Lock()
        self._pa_lock = threading.Lock()
        self._play_lock = asyncio.Lock()
        self._toggle_lock = asyncio.Lock()
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=MAX_PENDING_RECORDINGS)
        self._worker: asyncio.Task | None = None
        self._translating = 0
        self._speaking = 0
        self._last_level_emit = 0.0
        self._channel_override: str | None = None
        self._playback_stop = threading.Event()
        self._speech_tasks: set[asyncio.Task] = set()
        self._shutdown_task: asyncio.Task | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def toggle_recording(self, channel_override: str | None = None) -> dict[str, Any]:
        """Atomically start or stop PTT recording so rapid double-taps cannot race."""
        async with self._toggle_lock:
            if self._recording:
                result = await self._finish_capture()
            else:
                result = await asyncio.to_thread(self.start_recording, channel_override)
        await self._broadcast_state()
        return result

    async def start_recording_ptt(self, channel_override: str | None = None) -> dict[str, Any]:
        """Atomically start hold-to-talk recording under _toggle_lock."""
        async with self._toggle_lock:
            self._ensure_open()
            if self._recording:
                return {"recording": True}
            return await asyncio.to_thread(self.start_recording, channel_override)

    async def stop_recording_ptt(self, expected_start: float | None = None) -> dict[str, Any]:
        """Atomically stop hold-to-talk recording under _toggle_lock."""
        async with self._toggle_lock:
            if not self._recording or (expected_start is not None and expected_start != self._rec_started_at):
                return {"skipped": True}
            result = await self._finish_capture()
        # 松键立即通知前端，且不在采集锁内等待 WebSocket 客户端。
        await self._broadcast_state()
        return result

    def status(self) -> dict[str, Any]:
        # 录音状态优先；上一句结束不能覆盖当前的采集状态。
        busy = 'translating' if self._translating else 'speaking' if self._speaking else 'idle'
        if busy == 'idle' and not self._queue.empty():
            busy = 'translating'
        return {'state': 'recording' if self._recording else busy, 'recording': self._recording,
                'busy_stage': busy, 'pending': self._queue.qsize() + self._translating + self._speaking}

    async def _broadcast_state(self) -> None:
        await self.hub.broadcast('voice_out_status', self.status())

    async def shutdown(self) -> None:
        # 同一关闭任务承接重复调用；调用方取消等待也不能中断资源回收。
        self._playback_stop.set()
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._shutdown_task)

    async def _shutdown(self) -> None:
        async with self._toggle_lock:
            await asyncio.to_thread(self.stop_recording_sync)
        tasks = self._speech_tasks.copy()
        if self._worker is not None:
            tasks.add(self._worker)
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        while not self._queue.empty():
            self._queue.get_nowait()
            self._queue.task_done()
        self._worker = None

    def _ensure_open(self) -> None:
        if self._playback_stop.is_set():
            raise ValueError('语音服务已关闭')

    @asynccontextmanager
    async def _speech_session(self):
        self._ensure_open()
        task = asyncio.current_task()
        self._speech_tasks.add(task)
        try:
            async with self._play_lock:
                self._ensure_open()
                yield
        finally:
            self._speech_tasks.discard(task)

    async def _play_audio(self, audio: np.ndarray, sr: int, *, ptt_key, overrides) -> None:
        # 取消协程不能杀死线程，必须等设备流关闭后再释放播放锁和忙碌状态。
        playback = asyncio.create_task(asyncio.to_thread(self._play_to_targets, audio, sr, ptt_key, overrides))
        cancelled = False
        while not playback.done():
            try:
                await asyncio.shield(playback)
            except asyncio.CancelledError:
                cancelled = True
        playback.result()
        if cancelled:
            raise asyncio.CancelledError

    def _close_input_stream(self, stream: sd.InputStream | None) -> None:
        if stream is None:
            return
        with self._pa_lock:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def stop_recording_sync(self) -> None:
        with self._lock:
            self._recording = False
            stream = self._stream
            self._stream = None
            self._chunks = []
            self._channel_override = None
        self._close_input_stream(stream)

    @property
    def is_recording(self) -> bool:
        return self._recording

    def list_io_devices(self) -> dict[str, list[dict[str, Any]]]:
        inputs: list[dict[str, Any]] = []
        outputs: list[dict[str, Any]] = []
        hostapis = sd.query_hostapis()
        all_devs = sd.query_devices()

        wasapi_api_idx: int | None = None
        wasapi_def_in = -1
        wasapi_def_out = -1
        for i, api in enumerate(hostapis):
            if "WASAPI" in str(api.get("name", "")):
                wasapi_api_idx = i
                wasapi_def_in = int(api.get("default_input_device", -1))
                wasapi_def_out = int(api.get("default_output_device", -1))
                break

        default_in, default_out = (
            (wasapi_def_in, wasapi_def_out) if wasapi_api_idx is not None else sd.default.device
        )

        for idx, dev in enumerate(all_devs):
            api_idx = int(dev["hostapi"])
            api_name = hostapis[api_idx]["name"] if api_idx < len(hostapis) else ""
            if wasapi_api_idx is not None:
                if api_idx != wasapi_api_idx:
                    continue
            elif "WDM-KS" in api_name:
                continue

            name = str(dev["name"])
            sr = int(dev["default_samplerate"])
            if dev["max_input_channels"] > 0:
                inputs.append(
                    {
                        "index": idx,
                        "name": f"{name} · {sr // 1000}kHz",
                        "raw_name": name,
                        "hostapi": api_name,
                        "channels": int(dev["max_input_channels"]),
                        "sample_rate": sr,
                        "is_default": idx == default_in,
                    }
                )
            if dev["max_output_channels"] > 0:
                low = name.lower()
                is_virtual = any(
                    k in low for k in ("cable input", "vb-audio", "virtual", "voicemeeter", "sonar", "steam streaming")
                )
                outputs.append(
                    {
                        "index": idx,
                        "name": f"{name} · {sr // 1000}kHz",
                        "raw_name": name,
                        "hostapi": api_name,
                        "channels": int(dev["max_output_channels"]),
                        "sample_rate": sr,
                        "is_default": idx == default_out,
                        "is_virtual_mic": is_virtual,
                    }
                )

        # Put virtual mic (especially VB-Cable) near top for convenience
        outputs.sort(key=lambda d: (0 if "cable input" in d["raw_name"].lower() else 1 if d["is_virtual_mic"] else 2, d["raw_name"].lower()))
        inputs.sort(key=lambda d: (0 if d["is_default"] else 1, d["raw_name"].lower()))
        return {"inputs": inputs, "outputs": outputs}

    def _resolve_device(
        self, saved_idx: int | None, saved_name: str, kind: str, *, allow_default_fallback: bool = True,
    ) -> int | None:
        """Resolve audio device resiliently by saved name (preferring WASAPI) if numeric indices shifted."""
        hostapis = sd.query_hostapis()
        all_devs = sd.query_devices()
        ch_key = "max_input_channels" if kind == "input" else "max_output_channels"

        # 1. If saved index is valid and matches saved name (or no saved name), use it directly
        if saved_idx is not None and 0 <= saved_idx < len(all_devs):
            d = all_devs[saved_idx]
            if d[ch_key] > 0 and (not saved_name or saved_name.lower() in str(d["name"]).lower()):
                return saved_idx

        # 2. Match by saved name (prefer WASAPI)
        if saved_name:
            target = saved_name.lower()
            fallback_match: int | None = None
            for i, d in enumerate(all_devs):
                if d[ch_key] <= 0:
                    continue
                if target in str(d["name"]).lower():
                    api_name = hostapis[d["hostapi"]]["name"] if d["hostapi"] < len(hostapis) else ""
                    if "WASAPI" in api_name:
                        return i
                    if fallback_match is None and "WDM-KS" not in api_name:
                        fallback_match = i
            if fallback_match is not None:
                return fallback_match

        # 显式绑定的虚拟麦失联时不能将默认扬声器当作匹配结果。
        if not allow_default_fallback:
            return None

        # 3. Fallback to WASAPI default input/output
        def_key = "default_input_device" if kind == "input" else "default_output_device"
        for api in hostapis:
            if "WASAPI" in str(api.get("name", "")):
                idx = int(api.get(def_key, -1))
                if idx >= 0:
                    return idx
        return None

    def _resolve_input_candidates(self, saved_idx: int | None, saved_name: str) -> list[int | None]:
        """Return ordered input device indices for the chosen mic: WASAPI -> DirectSound -> MME -> default."""
        hostapis = sd.query_hostapis()
        all_devs = sd.query_devices()

        primary_idx = self._resolve_device(saved_idx, saved_name, kind="input")
        target_name = saved_name.strip().lower()
        if not target_name and primary_idx is not None and 0 <= primary_idx < len(all_devs):
            target_name = str(all_devs[primary_idx]["name"]).strip().lower()

        by_priority: list[tuple[int, int]] = []
        if primary_idx is not None:
            by_priority.append((0, primary_idx))

        if target_name:
            # Match truncated MME/DirectSound names (31-char limit on legacy Windows APIs)
            short_prefix = target_name[:28]
            for i, d in enumerate(all_devs):
                if d["max_input_channels"] <= 0 or i == primary_idx:
                    continue
                dname = str(d["name"]).strip().lower()
                api_name = hostapis[d["hostapi"]]["name"] if d["hostapi"] < len(hostapis) else ""
                if "WDM-KS" in api_name:
                    continue
                if target_name in dname or dname in target_name or (len(short_prefix) >= 8 and short_prefix in dname):
                    prio = 1 if "WASAPI" in api_name else 2 if "DirectSound" in api_name else 3
                    by_priority.append((prio, i))

        by_priority.sort(key=lambda x: x[0])
        ordered: list[int | None] = []
        for _, idx in by_priority:
            if idx not in ordered:
                ordered.append(idx)
        if None not in ordered:
            ordered.append(None)
        return ordered

    def start_recording(self, channel_override: str | None = None) -> dict[str, Any]:
        with self._lock:
            self._ensure_open()
            if self._recording:
                return {"recording": True}

            vo_cfg = self.cfg_mgr.config.voice_out
            candidates = self._resolve_input_candidates(vo_cfg.mic_device_index, vo_cfg.mic_device_name)
            self._chunks = []
            self._channel_override = channel_override
            self._rec_started_at = time.monotonic()
            started_at = self._rec_started_at
            self._auto_stop_triggered = False

            def callback(indata: np.ndarray, _frames: int, _time_info: Any, _status: Any) -> None:
                if not self._recording:
                    return
                mono = indata.mean(axis=1) if indata.ndim > 1 else indata.copy()
                self._chunks.append(mono.astype(np.float32))
                now = time.monotonic()
                if now - self._last_level_emit >= 0.08:
                    self._last_level_emit = now
                    rms = float(np.sqrt(np.mean(mono * mono))) if mono.size else 0.0
                    self.hub.emit_sync("voice_out_level", {"rms": round(rms, 4), "recording": True})
                if not self._auto_stop_triggered and (now - self._rec_started_at) >= MAX_RECORDING_SEC:
                    self._auto_stop_triggered = True
                    self.hub.emit_sync(
                        "toast",
                        {"level": "info", "message": f"已达单次最长录音 {int(MAX_RECORDING_SEC)} 秒，自动结束并发送"},
                    )
                    if self._loop and self._loop.is_running():
                        fut = asyncio.run_coroutine_threadsafe(self.stop_recording_ptt(started_at), self._loop)
                        fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)

            stream: sd.InputStream | None = None
            last_exc: Exception | None = None

            for dev_idx in candidates:
                try:
                    dev_info = (
                        sd.query_devices(dev_idx, kind="input")
                        if dev_idx is not None
                        else sd.query_devices(kind="input")
                    )
                    sr = int(dev_info["default_samplerate"])
                    max_in_ch = max(1, int(dev_info["max_input_channels"]))
                except Exception as exc:
                    last_exc = exc
                    continue

                seen_ch: list[int] = []
                for ch in (1, min(2, max_in_ch), max_in_ch):
                    if 1 <= ch <= max_in_ch and ch not in seen_ch:
                        seen_ch.append(ch)

                for ch in seen_ch:
                    try:
                        with self._pa_lock:
                            self._rec_sr = sr
                            self._chunks = []
                            stream = sd.InputStream(
                                device=dev_idx,
                                channels=ch,
                                samplerate=sr,
                                dtype="float32",
                                callback=callback,
                            )
                            self._recording = True
                            stream.start()
                        break
                    except Exception as exc:
                        last_exc = exc
                        self._recording = False
                        if stream is not None:
                            with self._pa_lock:
                                try:
                                    stream.close()
                                except Exception:
                                    pass
                            stream = None
                if stream is not None:
                    break

            if stream is None:
                self._recording = False
                self._channel_override = None
                raise last_exc or RuntimeError("无法打开麦克风设备")

            self._stream = stream
            self.hub.emit_sync('voice_out_status', self.status())
            return {"recording": True}

    async def _finish_capture(self) -> dict[str, Any]:
        with self._lock:
            if not self._recording:
                return {"skipped": True}
            self._recording = False
            stream = self._stream
            self._stream = None
            rec_sr = self._rec_sr
            channel_override = self._channel_override
            self._channel_override = None

        await asyncio.to_thread(self._close_input_stream, stream)
        # 停流并等待 PortAudio 回调退出后再读取清空 _chunks，避免尾帧写入竞争。
        with self._lock:
            chunks = list(self._chunks)
            self._chunks = []
        if self._playback_stop.is_set():
            return {'skipped': True}
        if rec_sr <= 0 or sum(chunk.size for chunk in chunks) < rec_sr * MIN_RECORDING_SEC:
            return {"empty": True}
        if self._queue.full():
            await self._broadcast_state()
            raise ValueError('语音队列已满，本句未发送')
        self._queue.put_nowait((chunks, rec_sr, channel_override))
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._drain_queue())
        return {'queued': True}

    async def _drain_queue(self) -> None:
        # 单个消费者保证 STT 和播报均按松键顺序进行，采集无需等待。
        while not self._queue.empty():
            chunks, rec_sr, channel = self._queue.get_nowait()
            try:
                await self._process_recording(np.concatenate(chunks), rec_sr, channel)
            except Exception as exc:
                if not getattr(exc, "_tactrans_toasted", False):
                    await self.hub.broadcast('toast', {'level': 'error', 'message': f'语音报点失败: {exc}'})
            finally:
                self._queue.task_done()

    async def _process_recording(self, mono: np.ndarray, rec_sr: int, channel_override: str | None) -> None:
        self._translating += 1
        try:
            await self._broadcast_state()
            mono_16k = resample_mono_f32(mono, rec_sr, TARGET_SR)
            wav_bytes = pcm_f32_to_wav_bytes(mono_16k, TARGET_SR)
            style = self.cfg_mgr.config.voice_out.speech_style
            res = await self.stt.speech_to_translated(wav_bytes, direction="zh_to_target", style=style)
        finally:
            self._translating -= 1
            await self._broadcast_state()
        if not res.get('empty') and res.get('translated'):
            await self.speak_target_direct(res['translated'], zh_text=res['original'],
                                          extra_latency_ms=res['latency_ms'], source='mic',
                                          channel_override=channel_override)

    def _resolve_game_ptt_key(self, channel_override: str | None = None) -> tuple[str | None, str]:
        cfg = self.cfg_mgr.config.voice_out
        if cfg.game_ptt_mode == "off":
            return None, ""
        mode = channel_override or cfg.game_ptt_mode
        if mode == "channel_1" and cfg.game_ptt_key_1.strip():
            return cfg.game_ptt_key_1.strip(), f"{cfg.game_ptt_label_1}({cfg.game_ptt_key_1.strip().upper()})"
        if mode == "channel_2" and cfg.game_ptt_key_2.strip():
            return cfg.game_ptt_key_2.strip(), f"{cfg.game_ptt_label_2}({cfg.game_ptt_key_2.strip().upper()})"
        return None, ""

    async def speak_target_direct(
        self,
        target_text: str,
        zh_text: str = "",
        extra_latency_ms: int = 0,
        source: str = "quick",
        channel_override: str | None = None,
        tts_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._ensure_open()
        target_text = target_text.strip()
        if not target_text:
            return {"empty": True}

        ov = tts_overrides or {}
        is_preview = source == "preview"
        async with self._speech_session():
            self._speaking += 1
            try:
                await self._broadcast_state()
                lang = str(ov.get("target_language") or "") or None
                engine = str(ov.get("tts_engine") or "") or None
                ds_voice = str(ov.get("deepseek_tts_voice") or "") or None
                # 所有引擎都可能回退到 Edge，备用音色始终跟随实际目标语言。
                eff_lang = lang or self.cfg_mgr.config.target_language
                voice = str(ov.get("tts_voice_ru" if eff_lang == "ru" else "tts_voice") or "") or None
                rate = str(ov.get("tts_rate") or "") or None
                pitch = str(ov.get("tts_pitch") or "") or None

                doubao_ov = {
                    k: ov[k]
                    for k in (
                        "doubao_tts_base_url",
                        "doubao_tts_api_key",
                        "doubao_tts_access_key",
                        "doubao_tts_resource_id",
                        "doubao_tts_voice",
                        "doubao_tts_voice_ru",
                        "doubao_tts_language",
                        "doubao_tts_similarity",
                        "doubao_tts_speech_rate",
                        "doubao_tts_loudness_rate",
                        "doubao_tts_pitch",
                    )
                    if k in ov
                } or None

                fish_ov = {
                    k: ov[k]
                    for k in (
                        "fish_tts_base_url",
                        "fish_tts_api_key",
                        "fish_tts_model",
                        "fish_tts_reference_id",
                        "fish_tts_reference_id_ru",
                        "fish_tts_emotion",
                        "fish_tts_speed",
                        "fish_tts_volume",
                        "fish_tts_temperature",
                        "fish_tts_top_p",
                        "fish_tts_latency",
                        "fish_tts_chunk_length",
                        "fish_tts_normalize",
                        "fish_tts_mp3_bitrate",
                    )
                    if k in ov
                } or None

                deepseek_ov = {
                    k: ov[k]
                    for k in ("deepseek_tts_base_url", "deepseek_tts_api_key")
                    if k in ov
                } or None

                audio, sr, tts_ms = await self.tts.synthesize_pcm(
                    target_text,
                    voice=voice,
                    rate=rate,
                    pitch=pitch,
                    lang=lang,
                    tts_engine=engine,
                    deepseek_tts_voice=ds_voice,
                    doubao_overrides=doubao_ov,
                    fish_overrides=fish_ov,
                    deepseek_overrides=deepseek_ov,
                    strict_engine=is_preview,
                    use_cache=not is_preview,
                )
                ptt_key, ptt_label = (None, "") if is_preview else self._resolve_game_ptt_key(channel_override)

                item = {
                    "id": uuid.uuid4().hex[:10],
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "zh": zh_text,
                    "target_text": target_text,
                    "source": source,
                    "channel": ptt_label,
                    "latency_ms": extra_latency_ms + tts_ms,
                    "tts_ms": tts_ms,
                }
                if not is_preview:
                    self.hub.record_history("voice_out", item)
                    await self.hub.broadcast("voice_out_result", item)

                await self._play_audio(audio, sr, ptt_key=ptt_key, overrides=ov)
                return item
            except Exception as exc:
                setattr(exc, "_tactrans_toasted", True)
                await self.hub.broadcast("toast", {"level": "error", "message": f"外语语音合成/播放失败: {exc}"})
                raise
            finally:
                self._speaking -= 1
                await self._broadcast_state()

    def _play_to_targets(
        self,
        audio: np.ndarray,
        src_sr: int,
        ptt_key: str | None = None,
        device_overrides: dict[str, Any] | None = None,
    ) -> None:
        if self._playback_stop.is_set():
            return
        cfg = self.cfg_mgr.config.voice_out
        ov = device_overrides or {}
        vmic_idx_cfg = ov["virtual_mic_device_index"] if "virtual_mic_device_index" in ov else cfg.virtual_mic_device_index
        if "virtual_mic_device_name" in ov:
            vmic_name_cfg = str(ov.get("virtual_mic_device_name") or "")
        elif "virtual_mic_device_index" in ov:
            vmic_name_cfg = ""
        else:
            vmic_name_cfg = str(cfg.virtual_mic_device_name or "")
        mon_idx_cfg = ov["monitor_device_index"] if "monitor_device_index" in ov else cfg.monitor_device_index
        if "monitor_device_name" in ov:
            mon_name_cfg = str(ov.get("monitor_device_name") or "")
        elif "monitor_device_index" in ov:
            mon_name_cfg = ""
        else:
            mon_name_cfg = str(cfg.monitor_device_name or "")
        enable_local_mon = bool(ov.get("enable_local_monitor", cfg.enable_local_monitor))

        targets: list[tuple[int | None, float]] = []

        vmic_idx = None
        if vmic_idx_cfg is not None or vmic_name_cfg.strip():
            vmic_idx = self._resolve_device(vmic_idx_cfg, vmic_name_cfg.strip(), kind="output", allow_default_fallback=False)
            if vmic_idx is None:
                # 在创建播放线程或按下游戏 PTT 之前终止，避免意外外放或开麦。
                raise RuntimeError("已绑定的虚拟麦克风设备已断开或不可用，请检查虚拟声卡并在设置中重新选择")
            self._preflight_virtual_mic(vmic_idx)
            targets.append((vmic_idx, 1.0))

        if enable_local_mon:
            mon_idx = (
                self._resolve_device(mon_idx_cfg, mon_name_cfg, kind="output")
                if (mon_idx_cfg is not None or mon_name_cfg)
                else _resolve_preferred_default_output()
            )
            # Avoid playing twice to the exact same device
            if mon_idx != vmic_idx or vmic_idx is None:
                targets.append((mon_idx, 0.55 if vmic_idx is not None else 0.9))

        if not targets:
            targets.append((_resolve_preferred_default_output(), 0.9))

        play_errors: list[Exception] = []
        err_lock = threading.Lock()
        with hold_game_ptt_key(
            ptt_key,
            lead_ms=cfg.game_ptt_lead_ms,
            tail_ms=cfg.game_ptt_tail_ms,
            stop_event=self._playback_stop,
        ):
            threads: list[threading.Thread] = []
            for dev_idx, gain in targets:
                def _run_target(idx: int | None = dev_idx, g: float = gain) -> None:
                    err = self._play_single_device(audio * g, src_sr, idx)
                    if err is not None:
                        with err_lock:
                            play_errors.append(err)

                t = threading.Thread(target=_run_target, daemon=True)
                t.start()
                threads.append(t)

            # 子线程在音频块边界响应停止；全部结束后才允许释放游戏按键。
            for t in threads:
                t.join()

        if play_errors and not self._playback_stop.is_set():
            if len(play_errors) >= len(targets):
                first_err = play_errors[0]
                if vmic_idx is not None and len(targets) == 1:
                    raise RuntimeError(
                        f"已绑定的虚拟麦克风设备无法打开（可能已在 Windows 声音设置中被禁用或断开，请检查虚拟声卡）: {first_err}"
                    ) from first_err
                raise first_err
            self.hub.emit_sync("toast", {"level": "warn", "message": f"部分音频输出设备播放失败: {play_errors[0]}"})

    def _preflight_virtual_mic(self, dev_idx: int) -> None:
        """在按下游戏 PTT 前校验已绑定的虚拟麦流设置，尽量拦截运行期间被禁用的缓存设备。"""
        check_fn = getattr(sd, "check_output_settings", None)
        if not callable(check_fn):
            return
        try:
            dev_info = sd.query_devices(dev_idx, kind="output")
        except Exception:
            return
        if not isinstance(dev_info, dict) or "default_samplerate" not in dev_info:
            return
        dst_sr = int(dev_info["default_samplerate"])
        max_ch = max(1, int(dev_info.get("max_output_channels", 2)))
        try:
            hostapi_name = sd.query_hostapis()[dev_info["hostapi"]]["name"]
        except Exception:
            hostapi_name = ""
        ch_candidates = [max_ch, 2] if "WASAPI" in hostapi_name and max_ch > 2 else [min(2, max_ch), max_ch]
        seen_ch: list[int] = []
        for ch in ch_candidates:
            if ch >= 1 and ch not in seen_ch:
                seen_ch.append(ch)
        last_exc: Exception | None = None
        for ch in seen_ch:
            try:
                check_fn(device=dev_idx, samplerate=dst_sr, channels=ch, dtype="float32")
                return
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise RuntimeError(
                f"已绑定的虚拟麦克风设备无法打开（可能已在 Windows 声音设置中被禁用或断开，请检查虚拟声卡）: {last_exc}"
            ) from last_exc

    def _play_single_device(self, audio: np.ndarray, src_sr: int, dev_idx: int | None) -> Exception | None:
        if self._playback_stop.is_set():
            return
        stream: sd.OutputStream | None = None
        try:
            dev_info = sd.query_devices(dev_idx, kind="output") if dev_idx is not None else sd.query_devices(kind="output")
            hostapi_name = sd.query_hostapis()[dev_info["hostapi"]]["name"]
            dst_sr = int(dev_info["default_samplerate"])
            max_ch = max(1, int(dev_info["max_output_channels"]))
            resampled = _resample_audio(audio, src_sr, dst_sr)

            # WASAPI requires exact mix-format channel count (e.g. 8ch for 7.1 Sonar); fallback between max_ch and 2
            ch_candidates = [max_ch, 2] if "WASAPI" in hostapi_name and max_ch > 2 else [min(2, max_ch), max_ch]
            seen_ch: list[int] = []
            for ch in ch_candidates:
                if ch >= 1 and ch not in seen_ch:
                    seen_ch.append(ch)

            block = 2048
            prepared: np.ndarray | None = None
            last_exc: Exception | None = None
            for target_ch in seen_ch:
                try:
                    candidate_buf = _match_channels(resampled, target_ch)
                    with self._pa_lock:
                        if self._playback_stop.is_set():
                            return
                        stream = sd.OutputStream(
                            device=dev_idx,
                            samplerate=dst_sr,
                            channels=target_ch,
                            dtype="float32",
                            blocksize=block,
                            latency="high",
                        )
                        stream.start()
                    prepared = candidate_buf
                    break
                except Exception as exc:
                    last_exc = exc
                    if stream is not None:
                        with self._pa_lock:
                            try:
                                stream.close()
                            except Exception:
                                pass
                        stream = None

            if stream is None or prepared is None:
                raise last_exc or RuntimeError("无法打开音频输出设备")

            total = prepared.shape[0]
            for pos in range(0, total, block):
                if self._playback_stop.is_set():
                    break
                chunk = prepared[pos : pos + block]
                stream.write(chunk)
            return None
        except Exception as exc:
            return exc
        finally:
            if stream is not None:
                with self._pa_lock:
                    try:
                        # 关闭时丢弃剩余缓冲，不等待整段音频播放完成。
                        stream.abort() if self._playback_stop.is_set() else stream.stop()
                    except Exception:
                        pass
                    finally:
                        try:
                            stream.close()
                        except Exception:
                            pass
