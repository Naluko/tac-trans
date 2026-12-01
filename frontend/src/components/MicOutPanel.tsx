import { memo, useEffect, useRef } from 'react';
import { useAutoScroll } from '../hooks/useAutoScroll';
import { Copy, Loader2, Mic, Radio, Settings2, Trash2, Volume2 } from 'lucide-react';
import { api } from '../api';
import { useVoiceOutLevel } from '../hooks/useTacTransSocket';
import type { AppConfig, VoiceOutItem } from '../types';
import { formatHotkey } from '../utils/hotkey';

interface Props {
  config: AppConfig;
  items: VoiceOutItem[];
  voiceState: 'idle' | 'recording' | 'translating' | 'speaking';
  voicePending: number;
  voiceStage: string;
  onConfigChange: (cfg: AppConfig) => void;
  onOpenAudioSettings: () => void;
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', msg: string) => void;
}

const STYLES: Array<{ id: 'callout' | 'casual' | 'friendly'; label: string }> = [
  { id: 'callout', label: '简短报点' },
  { id: 'casual', label: '自然口语' },
  { id: 'friendly', label: '友善鼓励' },
];

function MicLevelBar({ recording }: { recording: boolean }) {
  const rms = useVoiceOutLevel();
  const meterPct = Math.min(100, Math.round((rms / 0.14) * 100));
  return (
    <div className="h-1.5 rounded-full bg-slate-800 overflow-hidden">
      <div
        className={`h-full transition-all duration-75 ${
          recording ? 'bg-rose-400' : 'bg-violet-500/50'
        }`}
        style={{ width: `${recording ? meterPct : 0}%` }}
      />
    </div>
  );
}

export const MicOutPanel = memo(function MicOutPanel({
  config,
  items,
  voiceState,
  voicePending, voiceStage,
  onConfigChange,
  onOpenAudioSettings,
  onNotify,
}: Props) {
  const feedScroll = useAutoScroll(items[items.length - 1]?.id ?? '');
  const holdReleaseRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    return () => {
      // 切页等同于松键；若启动请求仍在途中，完成后补发停录。
      holdReleaseRef.current?.();
    };
  }, []);

  const handleToggleRecord = async (channel?: 'channel_1' | 'channel_2') => {
    try {
      if (voiceState === 'recording') {
        await api.stopVoiceOut();
      } else if (voiceState === 'idle') {
        await api.startVoiceOut(channel ?? null);
      }
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleHoldStart = async (
    e: React.PointerEvent<HTMLButtonElement>,
    channel?: 'channel_1' | 'channel_2'
  ) => {
    if (e.button !== 0 || voiceState === 'recording' || holdReleaseRef.current) return;
    e.preventDefault();

    let released = false;
    let started = false;
    const clearHold = () => {
      if (holdReleaseRef.current === onRelease) holdReleaseRef.current = null;
    };
    const stopNow = () => {
      // 等后端确认停止，避免快速连按把同一段采集误当作下一句。
      void api.stopVoiceOut().catch((err) => onNotify('error', (err as Error).message)).finally(clearHold);
    };
    const cleanup = () => {
      window.removeEventListener('pointerup', onRelease);
      window.removeEventListener('pointercancel', onRelease);
      window.removeEventListener('blur', onRelease);
    };
    const onRelease = () => {
      if (released) return;
      released = true;
      cleanup();
      if (started) {
        stopNow();
      }
    };

    holdReleaseRef.current = onRelease;
    window.addEventListener('pointerup', onRelease);
    window.addEventListener('pointercancel', onRelease);
    window.addEventListener('blur', onRelease);

    try {
      await api.startVoiceOut(channel ?? null);
      started = true;
      if (released) {
        stopNow();
      }
    } catch (err) {
      cleanup();
      clearHold();
      onNotify('error', (err as Error).message);
    }
  };

  const handleStyleChange = async (style: 'callout' | 'casual' | 'friendly') => {
    try {
      const res = await api.updateConfig({ voice_out: { speech_style: style } });
      onConfigChange(res.config);
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleGamePttMode = async (mode: 'off' | 'channel_1' | 'channel_2') => {
    try {
      const res = await api.updateConfig({ voice_out: { game_ptt_mode: mode } });
      onConfigChange(res.config);
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleReplay = async (item: VoiceOutItem) => {
    try {
      await api.speakTarget(item.target_text, item.zh);
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleCopy = async (text: string) => {
    try {
      await api.copyText(text);
      onNotify('success', `已复制外语: ${text}`);
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const hasVirtualMic = config.voice_out.virtual_mic_device_index !== null;

  return (
    <section className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/80 shadow-lg overflow-hidden min-h-0">
      {/* Header */}
      <div className="flex items-center justify-between gap-2 px-3.5 py-2 border-b border-slate-800 bg-slate-900/95 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-md bg-violet-500/15 text-violet-300 text-xs font-bold border border-violet-500/30">
            P3
          </span>
          <h2 className="text-sm font-semibold text-slate-100 truncate">
            我说中文 → {config.target_language === 'ru' ? '俄语' : '英文'}语音发给队友
          </h2>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <div className="flex rounded-md border border-slate-800 bg-slate-950 p-0.5 text-[11px]">
            {STYLES.map((s) => (
              <button
                key={s.id}
                onClick={() => handleStyleChange(s.id)}
                className={`px-2 py-0.5 rounded transition ${
                  config.voice_out.speech_style === s.id
                    ? 'bg-violet-500/25 text-violet-200 font-medium'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {s.label}
              </button>
            ))}
          </div>
          <button
            onClick={async () => {
              try {
                await api.clearHistory('voice_out');
              } catch (e) {
                onNotify('error', (e as Error).message);
              }
            }}
            title="清空语音报点记录"
            className="p-1.5 rounded-md border border-slate-700/70 bg-slate-800/70 text-slate-400 hover:text-rose-300 transition"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* PTT Control Bar */}
      <div className="px-3.5 py-2.5 border-b border-slate-800/70 bg-slate-950/40 flex flex-wrap items-center gap-2.5 shrink-0">
        {voicePending > 0 && <span className="inline-flex items-center gap-1 text-xs text-violet-300">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          {voiceStage === 'speaking' ? '播报中' : '转译中'}（{voicePending}）
        </span>}
        {voiceState === 'recording' ? (
          <button
            onClick={() => handleToggleRecord()}
            className="inline-flex items-center justify-center gap-2 rounded-lg px-4 py-2 text-xs font-bold shadow-md shrink-0 min-w-[162px] bg-rose-500 text-white animate-pulse"
          >
                <Radio className="h-4 w-4 animate-ping" />
                说话中… 松开结束
          </button>
        ) : config.hotkeys.ptt_channel_2 ? (
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onPointerDown={(e) => handleHoldStart(e, 'channel_1')}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 px-3 py-2 text-xs font-bold text-white transition shadow-md shadow-emerald-600/20 select-none"
              title={`按住 ${formatHotkey(config.hotkeys.ptt)} 说中文，松开发往 ${config.voice_out.game_ptt_label_1}`}
            >
              <Mic className="h-3.5 w-3.5" />
              {config.voice_out.game_ptt_label_1} ({formatHotkey(config.hotkeys.ptt)})
            </button>
            <button
              type="button"
              onPointerDown={(e) => handleHoldStart(e, 'channel_2')}
              className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 px-3 py-2 text-xs font-bold text-white transition shadow-md shadow-amber-600/20 select-none"
              title={`按住 ${formatHotkey(config.hotkeys.ptt_channel_2)} 说中文，松开发往 ${config.voice_out.game_ptt_label_2}`}
            >
              <Mic className="h-3.5 w-3.5" />
              {config.voice_out.game_ptt_label_2} ({formatHotkey(config.hotkeys.ptt_channel_2)})
            </button>
          </div>
        ) : (
          <button
            type="button"
            onPointerDown={(e) => handleHoldStart(e, 'channel_1')}
            className="inline-flex items-center justify-center gap-2 rounded-lg bg-violet-500 hover:bg-violet-400 px-4 py-2 text-xs font-bold text-white transition shadow-md shadow-violet-500/20 shrink-0 min-w-[162px] select-none"
            title={`按住 ${formatHotkey(config.hotkeys.ptt)} 或长按此按钮说话，松开自动发送`}
          >
            <Mic className="h-4 w-4" />
            按住说中文 ({formatHotkey(config.hotkeys.ptt)})
          </button>
        )}

        <div className="flex-1 min-w-0 space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px]">
            <span className="text-slate-400 truncate">
              虚拟麦：{' '}
              {hasVirtualMic ? (
                <span className="text-violet-300 font-medium">
                  {config.voice_out.virtual_mic_device_name || `设备 #${config.voice_out.virtual_mic_device_index}`}
                </span>
              ) : (
                <button
                  onClick={onOpenAudioSettings}
                  className="text-amber-300 hover:underline inline-flex items-center gap-1"
                >
                  未绑定（点此配 VB-Cable）
                  <Settings2 className="h-3 w-3" />
                </button>
              )}
            </span>

            {/* Quick Game PTT Channel Switcher (Off / K / L) */}
            <div
              className="flex items-center rounded-md border border-slate-800 bg-slate-950 p-0.5 text-[10px] shrink-0"
              title="英文语音播报时，是否自动帮你在游戏里按住开麦键（播完自动松开）"
            >
              <button
                type="button"
                onClick={() => handleGamePttMode('off')}
                className={`px-1.5 py-0.5 rounded transition ${
                  config.voice_out.game_ptt_mode === 'off'
                    ? 'bg-slate-700 text-slate-100 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                不按键
              </button>
              <button
                type="button"
                onClick={() => handleGamePttMode('channel_1')}
                className={`px-1.5 py-0.5 rounded transition ${
                  config.voice_out.game_ptt_mode === 'channel_1'
                    ? 'bg-emerald-500/25 text-emerald-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {config.voice_out.game_ptt_label_1}({formatHotkey(config.voice_out.game_ptt_key_1)})
              </button>
              <button
                type="button"
                onClick={() => handleGamePttMode('channel_2')}
                className={`px-1.5 py-0.5 rounded transition ${
                  config.voice_out.game_ptt_mode === 'channel_2'
                    ? 'bg-amber-500/25 text-amber-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {config.voice_out.game_ptt_label_2}({formatHotkey(config.voice_out.game_ptt_key_2)})
              </button>
            </div>
          </div>
          <MicLevelBar recording={voiceState === 'recording'} />
        </div>
      </div>

      {/* Outgoing history */}
      <div {...feedScroll} className="flex-1 overflow-y-auto p-3 space-y-2 min-h-0">
        {items.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center px-4 text-slate-500 text-xs">
            <p className="text-slate-400 font-medium">
              按住 <span className="text-emerald-300">{formatHotkey(config.hotkeys.ptt)}</span> 说中文（松开发{config.voice_out.game_ptt_label_1}）
              {config.hotkeys.ptt_channel_2 ? (
                <>
                  {' · 按住 '}
                  <span className="text-amber-300">{formatHotkey(config.hotkeys.ptt_channel_2)}</span>（松开发{config.voice_out.game_ptt_label_2}）
                </>
              ) : null}
            </p>
            <p className="mt-1">
              例如说“B门两个大残” → 自动合成地道美式英语 <span className="text-violet-300">“Two B door, both lit!”</span> 并经虚拟麦克风发给队友
            </p>
          </div>
        ) : (
          items.map((item) => (
            <div
              key={item.id}
              className="rounded-lg border border-violet-500/20 bg-slate-950/70 px-3 py-2 flex items-start justify-between gap-2"
            >
              <div className="min-w-0">
                <div className="text-sm font-semibold text-violet-100 leading-snug">
                  {item.target_text}
                </div>
                <div className="text-[11px] text-slate-400 mt-0.5 flex items-center gap-2 flex-wrap">
                  {item.channel && (
                    <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300 border border-emerald-500/30">
                      {item.channel}
                    </span>
                  )}
                  {item.zh && <span>「{item.zh}」</span>}
                  <span className="font-mono text-slate-500">
                    {item.ts} · {item.latency_ms}ms
                  </span>
                </div>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                <button
                  onClick={() => handleReplay(item)}
                  title="重新语音播报"
                  className="p-1 rounded border border-slate-700 bg-slate-800/80 text-slate-300 hover:text-violet-300 transition"
                >
                  <Volume2 className="h-3.5 w-3.5" />
                </button>
                <button
                  onClick={() => handleCopy(item.target_text)}
                  title="复制译文"
                  className="p-1 rounded border border-slate-700 bg-slate-800/80 text-slate-300 hover:text-cyan-300 transition"
                >
                  <Copy className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          ))
        )}
      </div>
    </section>
  );
});
