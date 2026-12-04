from __future__ import annotations

import asyncio
import io
import queue
import math
import threading
import time
import uuid
import wave
from collections import deque
from concurrent.futures import Future
from datetime import datetime
from typing import Any

import numpy as np

from app.config import ConfigManager
from app.providers.stt import SttClient
from app.services.audio_probe import get_default_communications_device_name
from app.services.denoiser import DeepFilterDenoiser
from app.services.vad import SileroVadEngine
from app.ws_hub import WsHub

try:
    import pyaudiowpatch as pyaudio
except Exception:
    pyaudio = None


TARGET_SR = 16000
DENOISE_SR = 48000
SILERO_FLOOR_RMS = 0.0005
MIN_SILERO_VOICED_SEC = 0.15


def downmix_to_mono_f32(raw_f32: np.ndarray, channels: int) -> np.ndarray:
    """Power-preserving multichannel downmix for loopback audio.

    Drops LFE (index 3) on 5.1/7.1 surround streams and normalizes by sqrt(active)
    so far-field 3D proximity voice in 1-2 channels isn't crushed when ambient
    sound occupies the remaining surround channels.
    """
    if channels <= 1 or raw_f32.size == 0:
        return raw_f32.astype(np.float32, copy=False).reshape(-1)

    frames = raw_f32.size // channels
    if frames <= 0:
        return np.zeros(0, dtype=np.float32)

    arr = raw_f32[: frames * channels].reshape(frames, channels).astype(np.float32, copy=False)
    if channels >= 6:
        # Standard WASAPI channel order: FL, FR, FC, LFE, BL, BR, (SL, SR...)
        kept = np.delete(arr, 3, axis=1)
    else:
        kept = arr

    ch_rms = np.sqrt(np.mean(kept * kept, axis=0))
    max_rms = float(ch_rms.max()) if ch_rms.size else 0.0
    if max_rms < 1e-7:
        return np.zeros(frames, dtype=np.float32)

    active = max(1, int(np.sum(ch_rms >= max_rms * 0.15)))
    mixed = kept.sum(axis=1) / math.sqrt(float(active))
    if float(np.max(np.abs(mixed))) > 0.95:
        mixed = np.tanh(mixed)
    return np.clip(mixed, -1.0, 1.0).astype(np.float32, copy=False)


class SoftAgc:
    """Fast-reacting automatic gain control tuned for 3D proximity voice."""

    def __init__(
        self,
        target_rms: float = 0.09,
        noise_floor: float = 0.00025,
        min_gain: float = 0.5,
        max_gain: float = 24.0,
    ) -> None:
        self.target_rms = float(target_rms)
        self.noise_floor = float(noise_floor)
        self.min_gain = float(min_gain)
        self.max_gain = float(max_gain)
        self._gain = 1.0

    def reset(self) -> None:
        self._gain = 1.0

    def process(self, chunk: np.ndarray) -> np.ndarray:
        if chunk.size == 0:
            return chunk
        rms = float(np.sqrt(np.mean(chunk * chunk)))
        if rms < self.noise_floor:
            desired = 1.0
        else:
            desired = min(self.max_gain, max(self.min_gain, self.target_rms / rms))

        # Fast attack (0.65) when loud, quick boost (0.45) for distant callouts
        alpha = 0.65 if desired < self._gain else 0.45
        self._gain += alpha * (desired - self._gain)

        amplified = chunk.astype(np.float32, copy=False) * float(self._gain)
        peak = float(np.max(np.abs(amplified)))
        if peak > 0.9:
            amplified = np.tanh(amplified * 1.15)
        return np.clip(amplified, -1.0, 1.0).astype(np.float32, copy=False)


def normalize_utterance_f32(
    mono_16k: np.ndarray,
    target_rms: float = 0.10,
    max_gain: float = 12.0,
) -> np.ndarray:
    """Normalize a finished utterance clip so distant proximity speech stays clear for STT."""
    if mono_16k.size == 0:
        return mono_16k.astype(np.float32, copy=False)
    arr = mono_16k.astype(np.float32, copy=False)
    rms = float(np.sqrt(np.mean(arr * arr)))
    if rms < 0.0004 or rms >= target_rms:
        return np.clip(arr, -1.0, 1.0).astype(np.float32, copy=False)

    gain = min(max_gain, target_rms / rms)
    peak = float(np.max(np.abs(arr)))
    if peak * gain > 0.95:
        gain = max(1.0, 0.95 / max(peak, 1e-6))
    return np.clip(arr * gain, -1.0, 1.0).astype(np.float32, copy=False)


def resample_mono_f32(mono: np.ndarray, src_sr: int, dst_sr: int = TARGET_SR) -> np.ndarray:
    if src_sr <= 0 or dst_sr <= 0 or src_sr == dst_sr or mono.size == 0:
        return mono.astype(np.float32, copy=False)
    arr = mono.astype(np.float32, copy=False)
    # Lightweight box pre-filter when downsampling (e.g. 48kHz -> 16kHz) to suppress aliasing
    if src_sr > dst_sr * 1.5:
        factor = max(2, int(round(src_sr / float(dst_sr))))
        trim = (arr.size // factor) * factor
        if trim >= factor:
            arr = arr[:trim].reshape(-1, factor).mean(axis=1)
            eff_sr = src_sr / float(factor)
            if abs(eff_sr - dst_sr) < 1.0:
                return arr.astype(np.float32, copy=False)
            src_sr_f = eff_sr
        else:
            src_sr_f = float(src_sr)
    else:
        src_sr_f = float(src_sr)

    dst_len = max(1, int(round(arr.size * dst_sr / src_sr_f)))
    x_old = np.linspace(0.0, 1.0, num=arr.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
    return np.interp(x_new, x_old, arr).astype(np.float32)


def pcm_f32_to_wav_bytes(mono_f32: np.ndarray, sample_rate: int = TARGET_SR) -> bytes:
    clipped = np.clip(mono_f32, -1.0, 1.0)
    int16 = (clipped * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(int16.tobytes())
    return buf.getvalue()


class TeammateAudioService:
    """Captures Windows WASAPI Loopback audio, segments utterances with VAD, and emits Chinese subtitles."""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        stt: SttClient,
        hub: WsHub,
    ) -> None:
        self.cfg_mgr = cfg_mgr
        self.stt = stt
        self.hub = hub
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stt_sem: asyncio.Semaphore | None = None
        self._flight_lock = threading.Lock()
        self._in_flight: int = 0
        self._pending_futures: set[Future[None]] = set()
        self._ctrl_lock = threading.Lock()
        self._running = False
        self._closed = False
        self._session_id: int = 0
        self._active_stop_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._vad_lock = threading.Lock()
        self._vad: SileroVadEngine | None = None
        self._denoiser_lock = threading.Lock()
        self._denoiser: DeepFilterDenoiser | None = None
        self._last_empty_ts: float = 0.0

    def _ensure_vad(self) -> SileroVadEngine:
        with self._vad_lock:
            if self._vad is None:
                self._vad = SileroVadEngine()
            return self._vad

    def _ensure_denoiser(self) -> DeepFilterDenoiser:
        with self._denoiser_lock:
            if self._closed:
                raise RuntimeError("TeammateAudioService 已关闭")
            if self._denoiser is None:
                self._denoiser = DeepFilterDenoiser()
            return self._denoiser

    def prewarm_vad(self) -> tuple[bool, str]:
        if self._closed:
            return False, "service closed"
        vad = self._ensure_vad()
        return vad.available, vad.error

    def prewarm_denoiser(self) -> tuple[bool, str]:
        if self._closed:
            return False, "service closed"
        try:
            denoiser = self._ensure_denoiser()
            return denoiser.available, denoiser.error
        except RuntimeError as exc:
            return False, str(exc)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._stt_sem = asyncio.Semaphore(2)

    @property
    def is_running(self) -> bool:
        return self._running

    def list_loopback_devices(self) -> list[dict[str, Any]]:
        if pyaudio is None:
            return []
        devices: list[dict[str, Any]] = []
        comm_device_name = get_default_communications_device_name().strip().lower()
        p = pyaudio.PyAudio()
        try:
            default_speakers_name = ""
            try:
                wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                def_out = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
                default_speakers_name = str(def_out.get("name", ""))
            except Exception:
                pass

            for dev in p.get_loopback_device_info_generator():
                name = str(dev.get("name", ""))
                lower_name = name.lower()
                is_default = bool(default_speakers_name and default_speakers_name in name)
                is_comm = bool(comm_device_name and comm_device_name in lower_name)
                is_chat_channel = is_comm or any(
                    k in lower_name for k in ("sonar - chat", "chat", "voice", "discord", "communications")
                )
                devices.append(
                    {
                        "index": int(dev["index"]),
                        "name": name,
                        "channels": int(dev["maxInputChannels"]),
                        "sample_rate": int(dev["defaultSampleRate"]),
                        "is_default": is_default,
                        "is_communications": is_comm,
                        "recommended_chat": is_chat_channel,
                    }
                )
        finally:
            p.terminate()
        return devices

    def start(self, device_index: int | None = None) -> dict[str, Any]:
        if pyaudio is None:
            raise RuntimeError("未安装 pyaudiowpatch，无法捕获 Windows WASAPI Loopback 音频。")
        with self._ctrl_lock:
            if self._closed:
                raise RuntimeError("队友语音服务已关闭")
            if self._running:
                return {"running": True}

            explicit_idx = device_index is not None
            target_idx = device_index if explicit_idx else self.cfg_mgr.config.audio_in.loopback_device_index
            devices = self.list_loopback_devices()
            if not devices:
                raise RuntimeError("未检测到任何可用的 WASAPI 扬声器环回设备。")

            chosen = None
            saved_name = self.cfg_mgr.config.audio_in.loopback_device_name.strip().lower()
            if target_idx is not None:
                cand = next((d for d in devices if d["index"] == target_idx), None)
                # 显式传入 device_index 时不得被旧配置的 saved_name 否决。
                if cand and (explicit_idx or not saved_name or saved_name in cand["name"].lower()):
                    chosen = cand
            if chosen is None and not explicit_idx and saved_name:
                chosen = next((d for d in devices if saved_name in d["name"].lower()), None)
            if chosen is None:
                chosen = next((d for d in devices if d["is_default"]), devices[0])

            self.cfg_mgr.update(
                {
                    "audio_in": {
                        "loopback_device_index": chosen["index"],
                        "loopback_device_name": chosen["name"],
                    }
                }
            )

            stop_event = threading.Event()
            self._active_stop_event = stop_event
            self._session_id += 1
            session_id = self._session_id
            self._running = True
            self._last_empty_ts = 0.0
            cfg_in = self.cfg_mgr.config.audio_in
            use_silero = False
            if cfg_in.vad_mode == "silero":
                vad = self._ensure_vad()
                if vad.available:
                    vad.reset()
                    use_silero = True
                else:
                    self.hub.emit_sync(
                        "toast",
                        {"level": "info", "message": f"Silero VAD 不可用（{vad.error}），已自动切换为纯音量检测"},
                    )

            denoise_active = False
            if cfg_in.denoise_enabled:
                denoiser = self._ensure_denoiser()
                if denoiser.available:
                    denoiser.reset()
                    denoise_active = True
                else:
                    self.hub.emit_sync(
                        "toast",
                        {"level": "info", "message": f"DeepFilterNet3 降噪不可用（{denoiser.error}），已自动使用直通音频"},
                    )

            self._thread = threading.Thread(
                target=self._capture_worker,
                args=(chosen["index"], chosen["channels"], chosen["sample_rate"], stop_event, session_id),
                daemon=True,
            )
            self._thread.start()
            self.hub.emit_sync(
                "audio_in_status",
                {
                    "running": True,
                    "device_name": chosen["name"],
                    "device_index": chosen["index"],
                    "vad_engine": "silero" if use_silero else "rms",
                    "denoise_active": denoise_active,
                },
            )
            return {
                "running": True,
                "device": chosen,
                "vad_engine": "silero" if use_silero else "rms",
                "denoise_active": denoise_active,
            }

    def stop(self) -> dict[str, Any]:
        with self._ctrl_lock:
            self._running = False
            if self._active_stop_event is not None:
                self._active_stop_event.set()
            t = self._thread
            self._thread = None
            stopped_sid = self._session_id
        if t and t.is_alive():
            t.join(timeout=2.0)
        with self._ctrl_lock:
            if not self._running and self._session_id == stopped_sid:
                self.hub.emit_sync("audio_in_status", {"running": False, "denoise_active": False})
        return {"running": False}

    def close(self) -> None:
        """Stop capture and release native denoiser resources on shutdown."""
        with self._flight_lock:
            self._closed = True
            pending = tuple(self._pending_futures)
        self.stop()
        # cancel 会同步执行完成回调，因此不能在登记 Future 的锁内调用。
        for fut in pending:
            fut.cancel()
        with self._denoiser_lock:
            if self._denoiser is not None:
                try:
                    self._denoiser.close()
                except Exception:
                    pass
                self._denoiser = None

    def _capture_worker(
        self,
        dev_index: int,
        channels: int,
        sample_rate: int,
        stop_event: threading.Event,
        session_id: int = 0,
    ) -> None:
        assert pyaudio is not None
        p = None
        frames_per_buffer = max(256, int(sample_rate * 0.05))  # 50ms chunks
        stream = None
        pcm_queue: queue.Queue[bytes] = queue.Queue(maxsize=40)
        use_callback = False

        def _pa_callback(in_data: bytes, _frame_count: int, _time_info: Any, _status_flags: int) -> tuple[None, int]:
            if stop_event.is_set() or self._closed:
                return (None, pyaudio.paComplete)
            try:
                pcm_queue.put_nowait(in_data)
            except queue.Full:
                try:
                    pcm_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    pcm_queue.put_nowait(in_data)
                except queue.Full:
                    pass
            return (None, pyaudio.paContinue)

        try:
            # 初始化失败也必须经过当前采集会话的状态清理。
            p = pyaudio.PyAudio()
            try:
                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=max(1, channels),
                    rate=sample_rate,
                    input=True,
                    input_device_index=dev_index,
                    frames_per_buffer=frames_per_buffer,
                    stream_callback=_pa_callback,
                )
                use_callback = True
            except TypeError:
                stream = p.open(
                    format=pyaudio.paInt16,
                    channels=max(1, channels),
                    rate=sample_rate,
                    input=True,
                    input_device_index=dev_index,
                    frames_per_buffer=frames_per_buffer,
                )

            pre_roll: deque[np.ndarray] = deque(maxlen=6)  # ~300ms pre-roll @ 16kHz
            speech_chunks: list[np.ndarray] = []
            pre_agc = SoftAgc()
            post_agc = SoftAgc(target_rms=0.09, noise_floor=0.0005, max_gain=6.0)
            speaking = False
            silence_acc = 0.0
            speech_acc = 0.0
            voiced_acc = 0.0
            long_silence_acc = 0.0
            last_meter_emit = 0.0
            prev_use_silero = False
            prev_denoise_active = False
            consecutive_read_errors = 0

            while not stop_event.is_set() and self._running and not self._closed:
                if use_callback:
                    try:
                        raw = pcm_queue.get(timeout=0.1)
                        consecutive_read_errors = 0
                    except queue.Empty:
                        if stream is not None and hasattr(stream, "is_active"):
                            try:
                                if not stream.is_active() and not stop_event.is_set():
                                    consecutive_read_errors += 1
                                    if consecutive_read_errors >= 15:
                                        raise RuntimeError("音频设备流已停止或断开")
                            except RuntimeError:
                                raise
                            except Exception:
                                pass
                        continue
                else:
                    try:
                        raw = stream.read(frames_per_buffer, exception_on_overflow=False)
                        consecutive_read_errors = 0
                    except Exception as read_exc:
                        consecutive_read_errors += 1
                        if consecutive_read_errors >= 15:
                            raise RuntimeError(f"音频设备已断开或不可用 ({read_exc})") from read_exc
                        time.sleep(0.03)
                        continue

                if stop_event.is_set() or self._closed:
                    break

                raw_f32 = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                mono = downmix_to_mono_f32(raw_f32, channels)
                raw_rms = float(np.sqrt(np.mean(mono * mono))) if mono.size else 0.0

                cfg = self.cfg_mgr.config.audio_in
                # Pre-AGC lifts distant proximity speech into DeepFilterNet3 & Silero's sweet spot
                # before denoising so weak far-field speech isn't erased as background hiss.
                proc_mono = pre_agc.process(mono) if (cfg.agc_enabled and mono.size > 0) else mono

                denoise_active = False
                if cfg.denoise_enabled and not self._closed:
                    try:
                        denoiser = self._ensure_denoiser()
                    except RuntimeError:
                        break
                    if denoiser.available:
                        if not prev_denoise_active:
                            denoiser.reset()
                        mono_48k = resample_mono_f32(proc_mono, sample_rate, DENOISE_SR)
                        clean_48k = denoiser.process_48k(mono_48k)
                        prev_denoise_active = True
                        if clean_48k.size == 0:
                            continue
                        chunk_16k = resample_mono_f32(clean_48k, DENOISE_SR, TARGET_SR)
                        denoise_active = True
                    else:
                        prev_denoise_active = False
                        chunk_16k = resample_mono_f32(proc_mono, sample_rate, TARGET_SR)
                else:
                    prev_denoise_active = False
                    chunk_16k = resample_mono_f32(proc_mono, sample_rate, TARGET_SR)

                if cfg.agc_enabled and denoise_active and chunk_16k.size > 0:
                    chunk_16k = post_agc.process(chunk_16k)

                chunk_dur = chunk_16k.size / float(TARGET_SR)
                eff_rms = float(np.sqrt(np.mean(chunk_16k * chunk_16k))) if chunk_16k.size else 0.0

                use_silero = False
                speech_prob: float | None = None
                if cfg.vad_mode == "silero":
                    vad = self._ensure_vad()
                    if vad.available:
                        use_silero = True
                        if not prev_use_silero:
                            vad.reset()
                        speech_prob = vad.process_16k(chunk_16k)
                prev_use_silero = use_silero

                is_voiced = (
                    (eff_rms >= SILERO_FLOOR_RMS) and (speech_prob >= cfg.silero_threshold)
                    if use_silero and speech_prob is not None
                    else (eff_rms >= cfg.vad_threshold)
                )

                now = time.monotonic()
                if now - last_meter_emit >= 0.09:
                    last_meter_emit = now
                    with self._flight_lock:
                        in_flight = self._in_flight
                    if speaking:
                        stage = "speaking"
                    elif in_flight > 0:
                        stage = "translating"
                    elif now - self._last_empty_ts < 2.5:
                        stage = "stt_empty"
                    elif raw_rms < 0.00025 and eff_rms < 0.0005:
                        stage = "silent"
                    elif raw_rms >= 0.001 and not is_voiced:
                        stage = "noise_filtered"
                    elif raw_rms >= 0.00025 and eff_rms < SILERO_FLOOR_RMS:
                        stage = "low_level"
                    else:
                        stage = "listening"

                    self.hub.emit_sync(
                        "audio_in_level",
                        {
                            "rms": round(eff_rms, 4),
                            "raw_rms": round(raw_rms, 4),
                            "speaking": speaking,
                            "threshold": cfg.vad_threshold,
                            "speech_prob": round(speech_prob, 3) if speech_prob is not None else None,
                            "silero_threshold": cfg.silero_threshold,
                            "vad_engine": "silero" if use_silero else "rms",
                            "stage": stage,
                            "denoise_active": denoise_active,
                            "in_flight": in_flight,
                        },
                    )

                if is_voiced:
                    long_silence_acc = 0.0
                    if not speaking:
                        speaking = True
                        speech_chunks = list(pre_roll)
                        speech_acc = sum(c.size for c in speech_chunks) / float(TARGET_SR)
                        voiced_acc = 0.0
                    speech_chunks.append(chunk_16k)
                    speech_acc += chunk_dur
                    voiced_acc += chunk_dur
                    silence_acc = 0.0

                    if speech_acc >= cfg.max_chunk_sec:
                        should_flush = voiced_acc >= MIN_SILERO_VOICED_SEC if use_silero else speech_acc >= cfg.min_chunk_sec
                        if should_flush:
                            self._flush_utterance(speech_chunks)
                        speech_chunks = []
                        speech_acc = 0.0
                        voiced_acc = 0.0
                        silence_acc = 0.0
                        speaking = False
                else:
                    pre_roll.append(chunk_16k)
                    if speaking:
                        speech_chunks.append(chunk_16k)
                        speech_acc += chunk_dur
                        silence_acc += chunk_dur
                        if silence_acc * 1000.0 >= cfg.silence_ms:
                            should_flush = (speech_acc >= cfg.min_chunk_sec) and (
                                not use_silero or voiced_acc >= MIN_SILERO_VOICED_SEC
                            )
                            if should_flush:
                                self._flush_utterance(speech_chunks)
                            speech_chunks = []
                            speech_acc = 0.0
                            voiced_acc = 0.0
                            silence_acc = 0.0
                            speaking = False
                    elif use_silero:
                        long_silence_acc += chunk_dur
                        if long_silence_acc >= 10.0:
                            long_silence_acc = 0.0
                            self._ensure_vad().reset()
                            pre_agc.reset()
                            post_agc.reset()

            # Flush any trailing utterance when stopped gracefully
            if speaking and speech_chunks:
                cfg = self.cfg_mgr.config.audio_in
                should_flush = (speech_acc >= cfg.min_chunk_sec) and (
                    not prev_use_silero or voiced_acc >= MIN_SILERO_VOICED_SEC
                )
                if should_flush:
                    self._flush_utterance(speech_chunks)

        except Exception as exc:
            self.hub.emit_sync("toast", {"level": "error", "message": f"队友语音捕获异常: {exc}"})
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass
            with self._ctrl_lock:
                if self._active_stop_event is stop_event and self._session_id == session_id:
                    self._running = False
                    self._active_stop_event = None
                    self._thread = None
                    self.hub.emit_sync("audio_in_status", {"running": False, "denoise_active": False})

    def _flush_utterance(self, chunks_16k: list[np.ndarray]) -> None:
        if not chunks_16k or not self._loop or not self._loop.is_running():
            return
        with self._flight_lock:
            if self._closed or self._in_flight >= 4:
                return
            self._in_flight += 1

        try:
            spoken_ts = datetime.now().strftime("%H:%M:%S")
            mono_16k = normalize_utterance_f32(np.concatenate(chunks_16k))
            wav_bytes = pcm_f32_to_wav_bytes(mono_16k, TARGET_SR)
            with self._flight_lock:
                # 编码期间可能已经关闭；提交与登记须一起完成，不能让 close 漏掉排队任务。
                if self._closed:
                    self._in_flight -= 1
                    return
                coro = self._process_wav(wav_bytes, spoken_ts)
                try:
                    fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
                except Exception:
                    coro.close()
                    raise
                self._pending_futures.add(fut)
            fut.add_done_callback(self._forget_future)
        except Exception:
            with self._flight_lock:
                self._in_flight = max(0, self._in_flight - 1)

    def _forget_future(self, fut: Future[None]) -> None:
        with self._flight_lock:
            # 即便协程首次执行之前就被取消，Future 也一定会归还名额。
            self._pending_futures.remove(fut)
            self._in_flight -= 1
        if not fut.cancelled():
            fut.exception()

    async def _process_wav(self, wav_bytes: bytes, spoken_ts: str | None = None) -> None:
        try:
            if self._closed:
                return
            if self._stt_sem is None:
                self._stt_sem = asyncio.Semaphore(2)
            async with self._stt_sem:
                if self._closed:
                    return
                res = await self.stt.speech_to_translated(wav_bytes, direction="en_to_zh")
            if self._closed:
                return
            if res.get("empty") or not res.get("translated"):
                self._last_empty_ts = time.monotonic()
                return
            item = {
                "id": uuid.uuid4().hex[:10],
                "ts": spoken_ts or datetime.now().strftime("%H:%M:%S"),
                "original": res["original"],
                "translated": res["translated"],
                "latency_ms": res["latency_ms"],
                "model": res["model"],
            }
            # 即使第三方识别器忽略取消并返回，也不能在关闭后发布迟到字幕。
            with self._flight_lock:
                if self._closed:
                    return
                self.hub.record_history("teammate", item)
            if self._closed:
                return
            await self.hub.broadcast("teammate_subtitle", item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._closed:
                return
            await self.hub.broadcast("toast", {"level": "error", "message": f"语音字幕翻译失败: {exc}"})
