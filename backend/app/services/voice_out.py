from __future__ import annotations

import asyncio
import threading
import time
import uuid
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
        self._last_level_emit = 0.0
        self._channel_override: str | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def toggle_recording(self, channel_override: str | None = None) -> dict[str, Any]:
        """Atomically start or stop PTT recording so rapid double-taps cannot race."""
        async with self._toggle_lock:
            if self._recording:
                return await self.stop_and_broadcast()
            return await asyncio.to_thread(self.start_recording, channel_override)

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

    def _resolve_device(self, saved_idx: int | None, saved_name: str, kind: str) -> int | None:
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
            if self._recording:
                return {"recording": True}

            vo_cfg = self.cfg_mgr.config.voice_out
            candidates = self._resolve_input_candidates(vo_cfg.mic_device_index, vo_cfg.mic_device_name)
            self._chunks = []
            self._channel_override = channel_override
            self._rec_started_at = time.monotonic()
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
                        fut = asyncio.run_coroutine_threadsafe(self.stop_and_broadcast(), self._loop)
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
            self.hub.emit_sync("voice_out_status", {"state": "recording", "recording": True})
            return {"recording": True}

    async def stop_and_broadcast(self) -> dict[str, Any]:
        with self._lock:
            if not self._recording:
                return {"skipped": True}
            self._recording = False
            stream = self._stream
            self._stream = None
            chunks = list(self._chunks)
            self._chunks = []
            rec_sr = self._rec_sr
            channel_override = self._channel_override
            self._channel_override = None

        await asyncio.to_thread(self._close_input_stream, stream)
        await self.hub.broadcast("voice_out_status", {"state": "translating", "recording": False})

        if not chunks or rec_sr <= 0:
            await self.hub.broadcast("voice_out_status", {"state": "idle", "recording": False})
            return {"empty": True}

        mono = np.concatenate(chunks)
        if mono.size / float(rec_sr) < 0.25:
            await self.hub.broadcast("voice_out_status", {"state": "idle", "recording": False})
            return {"empty": True}

        try:
            mono_16k = resample_mono_f32(mono, rec_sr, TARGET_SR)
            wav_bytes = pcm_f32_to_wav_bytes(mono_16k, TARGET_SR)
            style = self.cfg_mgr.config.voice_out.speech_style
            res = await self.stt.speech_to_translated(wav_bytes, direction="zh_to_target", style=style)
            if res.get("empty") or not res.get("translated"):
                await self.hub.broadcast("voice_out_status", {"state": "idle", "recording": False})
                return {"empty": True}

            target_text = res["translated"]
            chinese = res["original"]
            stt_ms = res["latency_ms"]

            return await self.speak_target_direct(
                target_text=target_text,
                zh_text=chinese,
                extra_latency_ms=stt_ms,
                source="mic",
                channel_override=channel_override,
            )
        except Exception as exc:
            await self.hub.broadcast("voice_out_status", {"state": "idle", "recording": False})
            await self.hub.broadcast("toast", {"level": "error", "message": f"语音报点失败: {exc}"})
            raise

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
        target_text = target_text.strip()
        if not target_text:
            return {"empty": True}

        ov = tts_overrides or {}
        is_preview = source == "preview"
        async with self._play_lock:
            await self.hub.broadcast("voice_out_status", {"state": "speaking", "recording": False})
            try:
                lang = str(ov.get("target_language") or "") or None
                engine = str(ov.get("tts_engine") or "") or None
                ds_voice = str(ov.get("deepseek_tts_voice") or "") or None
                if engine == "edge_tts" or (not engine and self.cfg_mgr.config.voice_out.tts_engine == "edge_tts"):
                    eff_lang = lang or self.cfg_mgr.config.target_language
                    voice = str(ov.get("tts_voice_ru" if eff_lang == "ru" else "tts_voice") or "") or None
                else:
                    eff_lang = lang or self.cfg_mgr.config.target_language
                    voice = str(ov.get("tts_voice_ru" if eff_lang == "ru" else "tts_voice") or "") or None
                rate = str(ov.get("tts_rate") or "") or None
                pitch = str(ov.get("tts_pitch") or "") or None

                audio, sr, tts_ms = await self.tts.synthesize_pcm(
                    target_text,
                    voice=voice,
                    rate=rate,
                    pitch=pitch,
                    lang=lang,
                    tts_engine=engine,
                    deepseek_tts_voice=ds_voice,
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

                await asyncio.to_thread(self._play_to_targets, audio, sr, ptt_key, ov)
                return item
            except Exception as exc:
                await self.hub.broadcast("toast", {"level": "error", "message": f"外语语音合成/播放失败: {exc}"})
                raise
            finally:
                await self.hub.broadcast("voice_out_status", {"state": "idle", "recording": False})

    def _play_to_targets(
        self,
        audio: np.ndarray,
        src_sr: int,
        ptt_key: str | None = None,
        device_overrides: dict[str, Any] | None = None,
    ) -> None:
        cfg = self.cfg_mgr.config.voice_out
        ov = device_overrides or {}
        vmic_idx_cfg = ov["virtual_mic_device_index"] if "virtual_mic_device_index" in ov else cfg.virtual_mic_device_index
        vmic_name_cfg = str(ov.get("virtual_mic_device_name", cfg.virtual_mic_device_name) or "")
        mon_idx_cfg = ov["monitor_device_index"] if "monitor_device_index" in ov else cfg.monitor_device_index
        mon_name_cfg = str(ov.get("monitor_device_name", cfg.monitor_device_name) or "")
        enable_local_mon = bool(ov.get("enable_local_monitor", cfg.enable_local_monitor))

        targets: list[tuple[int | None, float]] = []

        vmic_idx = (
            self._resolve_device(vmic_idx_cfg, vmic_name_cfg, kind="output")
            if (vmic_idx_cfg is not None or vmic_name_cfg)
            else None
        )
        if vmic_idx is not None:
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

        duration_sec = (audio.shape[0] / float(src_sr)) if src_sr > 0 and audio.size else 0.0
        join_timeout = max(20.0, duration_sec + 6.0)

        with hold_game_ptt_key(ptt_key, lead_ms=cfg.game_ptt_lead_ms, tail_ms=cfg.game_ptt_tail_ms):
            threads: list[threading.Thread] = []
            for dev_idx, gain in targets:
                t = threading.Thread(
                    target=self._play_single_device,
                    args=(audio * gain, src_sr, dev_idx),
                    daemon=True,
                )
                t.start()
                threads.append(t)

            for t in threads:
                t.join(timeout=join_timeout)

    def _play_single_device(self, audio: np.ndarray, src_sr: int, dev_idx: int | None) -> None:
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
                chunk = prepared[pos : pos + block]
                stream.write(chunk)
        except Exception as exc:
            self.hub.emit_sync("toast", {"level": "error", "message": f"音频输出设备播放失败: {exc}"})
        finally:
            if stream is not None:
                with self._pa_lock:
                    try:
                        stream.stop()
                        stream.close()
                    except Exception:
                        pass
