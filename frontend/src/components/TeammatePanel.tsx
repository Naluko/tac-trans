import { memo, useEffect, useRef, useState } from 'react';
import { useAutoScroll } from '../hooks/useAutoScroll';
import {
  AudioWaveform,
  Headphones,
  Loader2,
  MicOff,
  Radar,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Volume2,
  X,
} from 'lucide-react';
import { api } from '../api';
import { useAudioInLevel } from '../hooks/useTacTransSocket';
import type {
  AppConfig,
  AudioProbeEndpoint,
  LoopbackDevice,
  TeammateSubtitle,
} from '../types';

interface Props {
  config: AppConfig;
  devices: LoopbackDevice[];
  subtitles: TeammateSubtitle[];
  running: boolean;
  vadEngine: 'silero' | 'rms';
  onConfigChange: (cfg: AppConfig) => void;
  onDevicesRefresh: () => void;
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', msg: string) => void;
}

function TeammateSpeakingBadge() {
  const { speaking } = useAudioInLevel();
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium border ${
        speaking
          ? 'bg-emerald-500/25 text-emerald-200 border-emerald-400/50'
          : 'bg-emerald-500/10 text-emerald-300 border-emerald-500/30'
      }`}
    >
      <span
        className={`h-1.5 w-1.5 rounded-full ${
          speaking ? 'bg-emerald-300 animate-ping' : 'bg-emerald-400'
        }`}
      />
      {speaking ? '队友说话中' : '监听中'}
    </span>
  );
}

function stageBadge(running: boolean, stage: string, prob: number | null) {
  if (!running) {
    return { text: '未开启', cls: 'text-slate-500 border-slate-700/70 bg-slate-900/70' };
  }
  switch (stage) {
    case 'speaking':
      return {
        text: prob !== null ? `收音中 ${Math.round(prob * 100)}%` : '收音中',
        cls: 'text-emerald-200 border-emerald-400/50 bg-emerald-500/20',
      };
    case 'translating':
      return { text: '翻译中...', cls: 'text-cyan-200 border-cyan-400/40 bg-cyan-500/15' };
    case 'stt_empty':
      return { text: '识别为空', cls: 'text-amber-200 border-amber-400/40 bg-amber-500/15' };
    case 'noise_filtered':
      return { text: '已滤杂音', cls: 'text-slate-300 border-slate-600/60 bg-slate-800/80' };
    case 'low_level':
      return { text: '音量偏低', cls: 'text-amber-300 border-amber-500/40 bg-amber-500/10' };
    case 'silent':
      return { text: '无信号', cls: 'text-slate-500 border-slate-700/70 bg-slate-900/70' };
    default:
      return { text: '待命中', cls: 'text-slate-400 border-slate-700/70 bg-slate-900/70' };
  }
}

function TeammateVadMeter({
  running,
  showSileroMeter,
  localSileroThreshold,
  localRmsThreshold,
  onThresholdChange,
}: {
  running: boolean;
  showSileroMeter: boolean;
  localSileroThreshold: number;
  localRmsThreshold: number;
  onThresholdChange: (field: 'vad_threshold' | 'silero_threshold', val: number) => void;
}) {
  const { rms, rawRms, speaking, speechProb, stage, denoiseActive } = useAudioInLevel();
  const rmsPct = Math.min(100, Math.round((rms / 0.12) * 100));
  const rmsThreshPct = Math.min(100, Math.round((localRmsThreshold / 0.12) * 100));
  const probPct = speechProb !== null ? Math.min(100, Math.round(speechProb * 100)) : 0;
  const sileroThreshPct = Math.min(100, Math.round(localSileroThreshold * 100));
  const badge = stageBadge(running, stage, speechProb);
  const meterTitle = `原始 RMS: ${rawRms.toFixed(4)} | 增强 RMS: ${rms.toFixed(4)}${denoiseActive ? ' | DeepFilterNet3 旁路降噪已生效' : ''}`;

  if (showSileroMeter) {
    return (
      <div className="flex items-center gap-2 text-[11px] text-slate-400">
        <span
          className={`inline-flex items-center justify-center rounded border px-1.5 py-0.5 font-mono text-[10px] shrink-0 w-[76px] truncate ${badge.cls}`}
          title={meterTitle}
        >
          {badge.text}
        </span>
        <div
          className="relative flex-1 h-2 rounded-full bg-slate-800 overflow-hidden"
          title={meterTitle}
        >
          <div
            className={`h-full transition-all duration-75 ${
              speaking ? 'bg-emerald-400' : 'bg-cyan-500/70'
            }`}
            style={{ width: `${running ? probPct : 0}%` }}
          />
          <div
            className="absolute top-0 bottom-0 w-0.5 bg-amber-400"
            style={{ left: `${sileroThreshPct}%` }}
            title={`AI 人声触发阈值: ${Math.round(localSileroThreshold * 100)}%`}
          />
        </div>
        <label className="flex items-center gap-1 shrink-0" title="AI 判定为人声的置信度阈值（越低越灵敏）">
          <span>阈值</span>
          <input
            type="range"
            min={0.15}
            max={0.8}
            step={0.05}
            value={localSileroThreshold}
            onChange={(e) =>
              onThresholdChange('silero_threshold', parseFloat(e.target.value))
            }
            className="w-16 accent-amber-400 cursor-pointer"
          />
        </label>
      </div>
    );
  }

  return (
    <div className="flex items-center gap-2 text-[11px] text-slate-400">
      <Volume2 className="h-3.5 w-3.5 text-slate-500 shrink-0" />
      <span
        className={`inline-flex items-center justify-center rounded border px-1.5 py-0.5 font-mono text-[10px] shrink-0 w-[64px] truncate ${badge.cls}`}
        title={meterTitle}
      >
        {badge.text}
      </span>
      <div
        className="relative flex-1 h-2 rounded-full bg-slate-800 overflow-hidden"
        title={meterTitle}
      >
        <div
          className={`h-full transition-all duration-75 ${
            speaking ? 'bg-emerald-400' : 'bg-slate-500'
          }`}
          style={{ width: `${running ? rmsPct : 0}%` }}
        />
        <div
          className="absolute top-0 bottom-0 w-0.5 bg-amber-400"
          style={{ left: `${rmsThreshPct}%` }}
          title="音量触发阈值"
        />
      </div>
      <label className="flex items-center gap-1 shrink-0">
        <span>阈值</span>
        <input
          type="range"
          min={0.002}
          max={0.06}
          step={0.002}
          value={localRmsThreshold}
          onChange={(e) =>
            onThresholdChange('vad_threshold', parseFloat(e.target.value))
          }
          className="w-16 accent-amber-400 cursor-pointer"
        />
      </label>
    </div>
  );
}

export const TeammatePanel = memo(function TeammatePanel({
  config,
  devices,
  subtitles,
  running,
  vadEngine,
  onConfigChange,
  onDevicesRefresh,
  onNotify,
}: Props) {
  const [busy, setBusy] = useState(false);
  const [probing, setProbing] = useState(false);
  const [probeOpen, setProbeOpen] = useState(false);
  const [probeEndpoints, setProbeEndpoints] = useState<AudioProbeEndpoint[] | null>(null);
  const [probeError, setProbeError] = useState('');
  const [localRmsThreshold, setLocalRmsThreshold] = useState(config.audio_in.vad_threshold);
  const [localSileroThreshold, setLocalSileroThreshold] = useState(
    config.audio_in.silero_threshold
  );
  const thresholdTimerRef = useRef<number | undefined>(undefined);
  const feedScroll = useAutoScroll(subtitles[subtitles.length - 1]?.id ?? '');

  useEffect(() => {
    setLocalRmsThreshold(config.audio_in.vad_threshold);
  }, [config.audio_in.vad_threshold]);

  useEffect(() => {
    setLocalSileroThreshold(config.audio_in.silero_threshold);
  }, [config.audio_in.silero_threshold]);

  useEffect(() => {
    return () => {
      if (thresholdTimerRef.current !== undefined) {
        window.clearTimeout(thresholdTimerRef.current);
      }
    };
  }, []);


  const selectedIdx: number | null =
    config.audio_in.loopback_device_index ??
    devices.find((d) => d.is_default)?.index ??
    (devices.length > 0 ? devices[0].index : null);

  const isSileroMode = config.audio_in.vad_mode === 'silero';
  const denoiseEnabled = config.audio_in.denoise_enabled !== false;

  const handleDenoiseToggle = async () => {
    const next = !denoiseEnabled;
    try {
      const res = await api.updateConfig({ audio_in: { denoise_enabled: next } });
      onConfigChange(res.config);
      onNotify(
        'info',
        next
          ? '已开启 DeepFilterNet3 旁路人声降噪（仅作用于识别流，不影响耳机脚步声）'
          : '已关闭旁路人声降噪（直通原始声道给 VAD/STT）'
      );
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleProbe = async () => {
    if (probing) return;
    setProbing(true);
    setProbeOpen(true);
    setProbeError('');
    try {
      const res = await api.probeAudioIn();
      if (!res.available) {
        setProbeError(res.error || '通道探测暂不可用');
        setProbeEndpoints([]);
      } else {
        setProbeEndpoints(res.endpoints || []);
      }
    } catch (e) {
      setProbeError((e as Error).message);
    } finally {
      setProbing(false);
    }
  };

  const handleToggle = async () => {
    if (busy) return;
    setBusy(true);
    try {
      if (running) {
        await api.stopAudioIn();
      } else {
        await api.startAudioIn(selectedIdx);
        onNotify('success', '已开启队友语音实时中文字幕');
      }
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const handleDeviceChange = async (val: string, explicitName?: string) => {
    if (busy) return;
    const idx = val === '' ? null : Number(val);
    const dev = devices.find((d) => d.index === idx);
    setBusy(true);
    try {
      const res = await api.updateConfig({
        audio_in: {
          loopback_device_index: idx,
          loopback_device_name: explicitName || dev?.name || '',
        },
      });
      onConfigChange(res.config);
      if (idx !== null && !dev) {
        onDevicesRefresh();
      }
      if (running) {
        await api.stopAudioIn();
        await api.startAudioIn(idx);
      }
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const handleVadModeSwitch = async (mode: 'silero' | 'rms') => {
    try {
      const res = await api.updateConfig({ audio_in: { vad_mode: mode } });
      onConfigChange(res.config);
      onNotify(
        'info',
        mode === 'silero'
          ? '已开启 Silero AI 防枪声人声检测'
          : '已切换为纯音量门限检测'
      );
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleThresholdChange = (field: 'vad_threshold' | 'silero_threshold', val: number) => {
    if (field === 'silero_threshold') {
      setLocalSileroThreshold(val);
    } else {
      setLocalRmsThreshold(val);
    }
    if (thresholdTimerRef.current !== undefined) {
      window.clearTimeout(thresholdTimerRef.current);
    }
    thresholdTimerRef.current = window.setTimeout(async () => {
      try {
        const res = await api.updateConfig({ audio_in: { [field]: val } });
        onConfigChange(res.config);
      } catch {
        // ignore slider burst errors
      }
    }, 300);
  };

  const showSileroMeter = isSileroMode && (!running || vadEngine === 'silero');

  return (
    <section className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/80 shadow-lg overflow-hidden min-h-0">
      {/* Header */}
      <div className="flex items-center justify-between gap-2 px-3.5 py-2.5 border-b border-slate-800 bg-slate-900/95 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-md bg-emerald-500/15 text-emerald-400 text-xs font-bold border border-emerald-500/30">
            P2
          </span>
          <h2 className="text-sm font-semibold text-slate-100 truncate">
            队友英/俄语音 → 实时中文字幕
          </h2>
          {running && <TeammateSpeakingBadge />}
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            onClick={handleDenoiseToggle}
            title={
              denoiseEnabled
                ? '旁路 DeepFilterNet3 人声降噪已开启（压制枪声爆炸，100% 不影响耳机听脚步），点击关闭'
                : '点击开启 DeepFilterNet3 旁路人声降噪（仅过滤识别流枪声，不影响耳机原声）'
            }
            className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition ${
              denoiseEnabled
                ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200 hover:bg-cyan-500/25'
                : 'border-slate-700 bg-slate-800 text-slate-400 hover:text-slate-200'
            }`}
          >
            <AudioWaveform className="h-3.5 w-3.5" />
            旁路降噪
          </button>

          <button
            type="button"
            onClick={() => handleVadModeSwitch(isSileroMode ? 'rms' : 'silero')}
            title={
              isSileroMode
                ? '当前：Silero AI 人声检测（过滤枪声/爆炸误触发），点击切换为纯音量检测'
                : '当前：纯音量门限检测，点击开启 Silero AI 防枪声检测'
            }
            className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition ${
              isSileroMode
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25'
                : 'border-slate-700 bg-slate-800 text-slate-400 hover:text-slate-200'
            }`}
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            {isSileroMode ? 'AI检测' : '纯音量'}
          </button>

          <button
            onClick={async () => {
              try {
                await api.clearHistory('teammate');
              } catch (e) {
                onNotify('error', (e as Error).message);
              }
            }}
            title="清空语音字幕"
            className="p-1.5 rounded-md border border-slate-700/70 bg-slate-800/70 text-slate-400 hover:text-rose-300 transition shrink-0"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Controls */}
      <div className="px-3.5 py-2 border-b border-slate-800/70 bg-slate-950/40 space-y-2 shrink-0">
        <div className="flex items-center gap-1.5">
          <select
            value={selectedIdx ?? ''}
            disabled={busy}
            onChange={(e) => handleDeviceChange(e.target.value)}
            className="flex-1 min-w-0 rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-200 focus:border-emerald-500 focus:outline-none disabled:opacity-50"
          >
            {devices.length === 0 ? (
              <option value="">未检测到 WASAPI 音频设备</option>
            ) : (
              devices.map((d) => (
                <option key={d.index} value={d.index}>
                  {d.is_communications
                    ? '★ [默认通信] '
                    : d.recommended_chat
                      ? '★ [语音专用] '
                      : d.is_default
                        ? '[默认] '
                        : ''}
                  {d.name} ({d.channels}ch)
                </option>
              ))
            )}
          </select>

          <button
            type="button"
            onClick={handleProbe}
            disabled={probing}
            title="探测游戏/语音软件当前实际发声的音频通道，避免选错监听设备"
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-cyan-500/40 bg-cyan-500/10 text-cyan-200 hover:bg-cyan-500/20 text-[11px] font-medium transition shrink-0 disabled:opacity-50"
          >
            {probing ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Radar className="h-3.5 w-3.5" />
            )}
            探测
          </button>

          <button
            onClick={onDevicesRefresh}
            title="刷新音频设备列表"
            className="p-1 rounded-md border border-slate-700 bg-slate-800 text-slate-400 hover:text-slate-200 transition"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>

          <button
            onClick={handleToggle}
            disabled={busy || devices.length === 0}
            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-semibold transition disabled:opacity-40 shrink-0 ${
              running
                ? 'bg-rose-500/20 text-rose-300 border border-rose-500/40 hover:bg-rose-500/30'
                : 'bg-emerald-500 text-slate-950 hover:bg-emerald-400'
            }`}
          >
            {running ? <MicOff className="h-3.5 w-3.5" /> : <Headphones className="h-3.5 w-3.5" />}
            {running ? '停止字幕' : '开启字幕'}
          </button>
        </div>

        {/* Live VAD meter + threshold slider */}
        <TeammateVadMeter
          running={running}
          showSileroMeter={showSileroMeter}
          localSileroThreshold={localSileroThreshold}
          localRmsThreshold={localRmsThreshold}
          onThresholdChange={handleThresholdChange}
        />

        {/* Active WASAPI endpoint & process probe drawer */}
        {probeOpen && (
          <div className="rounded-lg border border-cyan-500/30 bg-slate-900/95 p-2 space-y-1.5 text-[11px]">
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold text-cyan-200">
                实时音频路由探测（识别游戏与语音进程所在通道）
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={handleProbe}
                  disabled={probing}
                  className="text-[10px] px-1.5 py-0.5 rounded border border-slate-700 bg-slate-800 text-slate-300 hover:text-white transition"
                >
                  {probing ? '扫描中...' : '重扫'}
                </button>
                <button
                  type="button"
                  onClick={() => setProbeOpen(false)}
                  title="关闭探测面板"
                  className="p-0.5 text-slate-400 hover:text-slate-200"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>

            {probeError ? (
              <p className="text-rose-300 text-[11px]">{probeError}</p>
            ) : probing && !probeEndpoints ? (
              <p className="text-slate-400">正在采样系统 WASAPI 音频会话与峰值...</p>
            ) : probeEndpoints && probeEndpoints.length > 0 ? (
              <div className="max-h-40 overflow-y-auto space-y-1 pr-0.5">
                {probeEndpoints
                  .filter(
                    (ep, idx) =>
                      ep.has_audible ||
                      ep.sessions.length > 0 ||
                      ep.is_default_communications ||
                      ep.is_default_multimedia ||
                      idx < 4
                  )
                  .map((ep) => {
                    const isCurrent =
                      ep.loopback_index !== null && ep.loopback_index === selectedIdx;
                    const peakPct = Math.min(100, Math.round(ep.peak * 100));
                    return (
                      <div
                        key={ep.name}
                        className={`rounded border px-2 py-1.5 space-y-1 ${
                          ep.has_audible
                            ? 'border-emerald-500/40 bg-emerald-500/5'
                            : 'border-slate-800 bg-slate-950/60'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5 min-w-0">
                            <span
                              className="font-medium text-slate-200 truncate"
                              title={ep.name}
                            >
                              {ep.name}
                            </span>
                            {ep.channels && (
                              <span className="text-[10px] font-mono text-slate-500 shrink-0">
                                {ep.channels}ch
                              </span>
                            )}
                            {ep.is_default_communications && (
                              <span className="rounded bg-emerald-500/20 px-1 py-0.2 text-[9px] text-emerald-300 shrink-0">
                                默认通信
                              </span>
                            )}
                            {ep.is_default_multimedia && (
                              <span className="rounded bg-cyan-500/20 px-1 py-0.2 text-[9px] text-cyan-300 shrink-0">
                                默认播放
                              </span>
                            )}
                          </div>

                          <div className="flex items-center gap-1.5 shrink-0">
                            <div className="w-12 h-1.5 rounded-full bg-slate-800 overflow-hidden">
                              <div
                                className={`h-full ${
                                  ep.has_audible ? 'bg-emerald-400' : 'bg-slate-600'
                                }`}
                                style={{ width: `${peakPct}%` }}
                              />
                            </div>
                            {ep.loopback_index !== null && (
                              <button
                                type="button"
                                disabled={busy || isCurrent}
                                onClick={() => {
                                  void handleDeviceChange(String(ep.loopback_index), ep.loopback_name);
                                }}
                                className={`rounded px-1.5 py-0.5 text-[10px] font-medium transition ${
                                  isCurrent
                                    ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                                    : 'bg-cyan-500/20 text-cyan-200 hover:bg-cyan-500/30 border border-cyan-500/40'
                                }`}
                              >
                                {isCurrent ? '当前监听' : '切到此路'}
                              </button>
                            )}
                          </div>
                        </div>

                        {ep.sessions.length > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {ep.sessions.map((s) => (
                              <span
                                key={`${s.pid}-${s.process_name}`}
                                className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-mono ${
                                  s.peak >= 0.001
                                    ? 'bg-emerald-500/20 text-emerald-200 border border-emerald-500/30'
                                    : 'bg-slate-800/80 text-slate-400'
                                }`}
                              >
                                {s.process_name}
                                {s.peak >= 0.001 ? ` · ${Math.round(s.peak * 100)}%` : ''}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
              </div>
            ) : (
              <p className="text-slate-400">未检测到活跃的音频会话。</p>
            )}
          </div>
        )}
      </div>

      {/* Subtitle feed */}
      <div {...feedScroll} className="flex-1 overflow-y-auto p-3 space-y-2.5 min-h-0">
        {subtitles.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center px-6 py-4 text-slate-400">
            <Headphones className="h-8 w-8 text-slate-600 mb-2" />
            <p className="text-sm font-medium text-slate-300">等待队友开麦语音</p>
            <p className="text-xs text-slate-500 mt-1 leading-relaxed max-w-sm">
              选择你的耳机或 <span className="text-emerald-300">SteelSeries Sonar Chat</span> 语音通道后点击「开启字幕」。已启用 <span className="text-emerald-300">Silero AI</span> 过滤枪声与爆炸噪声。
            </p>
          </div>
        ) : (
          subtitles.map((sub) => (
            <div
              key={sub.id}
              className="rounded-lg border border-emerald-500/20 bg-slate-950/75 px-3 py-2.5"
            >
              <div className="flex items-start justify-between gap-2">
                <p className="text-base font-bold text-emerald-100 leading-snug">
                  {sub.translated}
                </p>
                <span className="text-[11px] font-mono text-slate-500 shrink-0 mt-0.5">
                  {sub.ts} · {sub.latency_ms}ms
                </span>
              </div>
              {sub.original && (
                <p className="text-xs text-slate-400 mt-1 leading-snug">{sub.original}</p>
              )}
            </div>
          ))
        )}
      </div>
    </section>
  );
});
