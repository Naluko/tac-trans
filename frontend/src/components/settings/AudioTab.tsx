import { ExternalLink, Loader2, Play, RefreshCw } from 'lucide-react';
import type { AppConfig, AudioIoDevice, LoopbackDevice, TtsVoice } from '../../types';

interface Props {
  draft: AppConfig;
  loopbackDevices: LoopbackDevice[];
  ioDevices: { inputs: AudioIoDevice[]; outputs: AudioIoDevice[] };
  ttsVoices: TtsVoice[];
  ttsVoicesRu: TtsVoice[];
  deepseekTtsVoices: TtsVoice[];
  testingTts: boolean;
  onChange: (next: AppConfig) => void;
  onDevicesRefresh: () => void;
  onTestTts: () => void;
}

export function AudioTab({
  draft,
  loopbackDevices,
  ioDevices,
  ttsVoices,
  ttsVoicesRu,
  deepseekTtsVoices,
  testingTts,
  onChange,
  onDevicesRefresh,
  onTestTts,
}: Props) {
  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3 text-emerald-200/90 leading-relaxed space-y-2">
        <div className="flex items-center justify-between gap-2">
          <span className="font-semibold text-emerald-300">
            FPS 语音最佳配置建议（防枪声 + 虚拟麦克风安装）
          </span>
          <button
            type="button"
            onClick={onDevicesRefresh}
            className="inline-flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-200 hover:bg-emerald-500/25 transition shrink-0"
          >
            <RefreshCw className="h-3 w-3" />
            刷新设备列表
          </button>
        </div>
        <p>
          1. <strong>听懂队友（P2）</strong>：如游戏支持分离语音输出，可指向{' '}
          <code className="bg-slate-900 px-1 rounded">SteelSeries Sonar - Chat</code>；若语音与枪声/脚步混在同一通道，开启下方{' '}
          <strong>DeepFilterNet3 旁路降噪 + Silero AI 人声检测</strong>（旁路复制处理，<strong>100% 不影响你耳机里的游戏脚步声</strong>）。
        </p>
        <div className="rounded-md border border-violet-500/30 bg-slate-950/70 p-2.5 space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-violet-200">
              2. 开口报点（P3）需安装免费虚拟声卡：VB-Cable
            </span>
            <a
              href="https://vb-audio.com/Cable/"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-md bg-violet-500 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-violet-400 transition"
            >
              前往官网下载 VB-Cable
              <ExternalLink className="h-3 w-3" />
            </a>
          </div>
          <p className="text-[11px] text-slate-300">
            下载地址：
            <a
              href="https://vb-audio.com/Cable/"
              target="_blank"
              rel="noopener noreferrer"
              className="text-cyan-300 underline hover:text-cyan-200 font-mono"
            >
              https://vb-audio.com/Cable/
            </a>
          </p>
          <p className="text-[11px] text-slate-400">
            安装步骤：① 下载并解压 <code className="text-slate-300">VBCABLE_Driver_Pack</code> → ②
            右键<strong>以管理员身份运行</strong>{' '}
            <code className="text-slate-300">VBCABLE_Setup_x64.exe</code> 点击 Install → ③
            点上方「刷新设备列表」，下方「虚拟麦克风输出」选{' '}
            <code className="text-violet-300">CABLE Input</code>，游戏/Discord 麦克风输入选{' '}
            <code className="text-violet-300">CABLE Output</code> 即可。
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div className="sm:col-span-2">
          <label className="block text-slate-300 font-medium mb-1">
            P2 队友语音捕获设备 (WASAPI Loopback)
          </label>
          <select
            value={draft.audio_in.loopback_device_index ?? ''}
            onChange={(e) => {
              const idx = e.target.value === '' ? null : Number(e.target.value);
              const dev = loopbackDevices.find((d) => d.index === idx);
              onChange({
                ...draft,
                audio_in: {
                  ...draft.audio_in,
                  loopback_device_index: idx,
                  loopback_device_name: dev?.name ?? '',
                },
              });
            }}
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200"
          >
            <option value="">自动使用系统默认播放设备</option>
            {loopbackDevices.map((d) => (
              <option key={d.index} value={d.index}>
                {d.is_communications
                  ? '★ [默认通信] '
                  : d.recommended_chat
                    ? '★ [语音专用] '
                    : ''}
                {d.name} ({d.channels}ch)
              </option>
            ))}
          </select>
        </div>

        {/* P2 Silero VAD settings */}
        <div className="sm:col-span-2 rounded-lg border border-emerald-500/25 bg-slate-950/60 p-3 space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-slate-200">
              P2 队友语音人声检测 (Silero VAD 防枪声)
            </span>
            <div className="flex rounded-md border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() =>
                  onChange({
                    ...draft,
                    audio_in: { ...draft.audio_in, vad_mode: 'silero' },
                  })
                }
                className={`px-2 py-0.5 rounded transition ${
                  draft.audio_in.vad_mode === 'silero'
                    ? 'bg-emerald-500/25 text-emerald-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                AI 人声检测 (Silero 推荐)
              </button>
              <button
                type="button"
                onClick={() =>
                  onChange({
                    ...draft,
                    audio_in: { ...draft.audio_in, vad_mode: 'rms' },
                  })
                }
                className={`px-2 py-0.5 rounded transition ${
                  draft.audio_in.vad_mode === 'rms'
                    ? 'bg-amber-500/25 text-amber-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                纯音量门限
              </button>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 pt-0.5">
            <label className="flex items-start gap-2 rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-2 cursor-pointer">
              <input
                type="checkbox"
                checked={draft.audio_in.denoise_enabled !== false}
                onChange={(e) =>
                  onChange({
                    ...draft,
                    audio_in: { ...draft.audio_in, denoise_enabled: e.target.checked },
                  })
                }
                className="mt-0.5 accent-cyan-400"
              />
              <div className="space-y-0.5">
                <div className="text-xs font-medium text-cyan-200">
                  DeepFilterNet3 旁路人声降噪
                </div>
                <div className="text-[11px] text-slate-400">
                  仅作用于识别流以滤除枪声/载具噪音，绝不影响耳机听脚步
                </div>
              </div>
            </label>

            <label className="flex items-start gap-2 rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-2 cursor-pointer">
              <input
                type="checkbox"
                checked={draft.audio_in.agc_enabled !== false}
                onChange={(e) =>
                  onChange({
                    ...draft,
                    audio_in: { ...draft.audio_in, agc_enabled: e.target.checked },
                  })
                }
                className="mt-0.5 accent-emerald-400"
              />
              <div className="space-y-0.5">
                <div className="text-xs font-medium text-emerald-200">
                  弱音自动增益 (AGC)
                </div>
                <div className="text-[11px] text-slate-400">
                  自动拉齐远距离/小声麦队友语音音量，防 7.1 混音音量偏小漏字
                </div>
              </div>
            </label>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <div className="flex items-center justify-between text-slate-300 mb-1">
                <span>AI 人声阈值</span>
                <span className="font-mono text-emerald-300">
                  {Math.round(draft.audio_in.silero_threshold * 100)}%
                </span>
              </div>
              <input
                type="range"
                min={0.15}
                max={0.8}
                step={0.05}
                disabled={draft.audio_in.vad_mode !== 'silero'}
                value={draft.audio_in.silero_threshold}
                onChange={(e) =>
                  onChange({
                    ...draft,
                    audio_in: { ...draft.audio_in, silero_threshold: Number(e.target.value) },
                  })
                }
                className="w-full accent-emerald-400 disabled:opacity-40"
              />
            </div>

            <div>
              <div className="flex items-center justify-between text-slate-300 mb-1">
                <span>纯音量门限</span>
                <span className="font-mono text-amber-300">
                  {draft.audio_in.vad_threshold.toFixed(3)}
                </span>
              </div>
              <input
                type="range"
                min={0.002}
                max={0.06}
                step={0.002}
                value={draft.audio_in.vad_threshold}
                onChange={(e) =>
                  onChange({
                    ...draft,
                    audio_in: { ...draft.audio_in, vad_threshold: Number(e.target.value) },
                  })
                }
                className="w-full accent-amber-400"
              />
              <p className="text-[10px] text-slate-500 mt-0.5">
                Silero 模式下已自动解耦，仅作纯音量模式阈值
              </p>
            </div>

            <div>
              <div className="flex items-center justify-between text-slate-300 mb-1">
                <span>停顿断句时长</span>
                <span className="font-mono text-cyan-300">{draft.audio_in.silence_ms}ms</span>
              </div>
              <input
                type="range"
                min={250}
                max={1200}
                step={50}
                value={draft.audio_in.silence_ms}
                onChange={(e) =>
                  onChange({
                    ...draft,
                    audio_in: { ...draft.audio_in, silence_ms: Number(e.target.value) },
                  })
                }
                className="w-full accent-cyan-400"
              />
            </div>
          </div>
        </div>

        <div>
          <label className="block text-slate-300 font-medium mb-1">
            P3 我的真实麦克风（录中文）
          </label>
          <select
            value={draft.voice_out.mic_device_index ?? ''}
            onChange={(e) => {
              const idx = e.target.value === '' ? null : Number(e.target.value);
              const dev = ioDevices.inputs.find((d) => d.index === idx);
              onChange({
                ...draft,
                voice_out: {
                  ...draft.voice_out,
                  mic_device_index: idx,
                  mic_device_name: dev?.raw_name ?? '',
                },
              });
            }}
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200"
          >
            <option value="">系统默认麦克风</option>
            {ioDevices.inputs.map((d) => (
              <option key={d.index} value={d.index}>
                {d.is_default ? '[默认] ' : ''}
                {d.name}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="block text-slate-300 font-medium mb-1">
            P3 虚拟麦克风输出（发给队友的外语语音）
          </label>
          <select
            value={draft.voice_out.virtual_mic_device_index ?? ''}
            onChange={(e) => {
              const idx = e.target.value === '' ? null : Number(e.target.value);
              const dev = ioDevices.outputs.find((d) => d.index === idx);
              onChange({
                ...draft,
                voice_out: {
                  ...draft.voice_out,
                  virtual_mic_device_index: idx,
                  virtual_mic_device_name: dev?.raw_name ?? '',
                },
              });
            }}
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200"
          >
            <option value="">暂未选择（仅从本地耳机播放试听）</option>
            {ioDevices.outputs.map((d) => (
              <option key={d.index} value={d.index}>
                {d.is_virtual_mic ? '★ [虚拟声卡] ' : ''}
                {d.name}
              </option>
            ))}
          </select>
        </div>

        {/* TTS Engine & Voice selection */}
        <div className="sm:col-span-2 rounded-lg border border-violet-500/25 bg-slate-950/60 p-3 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-slate-200">语音合成引擎与音色 (TTS)</span>
            <div className="flex rounded-md border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() =>
                  onChange({
                    ...draft,
                    voice_out: { ...draft.voice_out, tts_engine: 'deepseek_tts' },
                  })
                }
                className={`px-2 py-0.5 rounded transition ${
                  draft.voice_out.tts_engine === 'deepseek_tts'
                    ? 'bg-cyan-500/25 text-cyan-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                DeepSeek 官方 TTS（推荐 · 100% 同声稳定）
              </button>
              <button
                type="button"
                onClick={() =>
                  onChange({
                    ...draft,
                    voice_out: { ...draft.voice_out, tts_engine: 'edge_tts' },
                  })
                }
                className={`px-2 py-0.5 rounded transition ${
                  draft.voice_out.tts_engine === 'edge_tts'
                    ? 'bg-violet-500/25 text-violet-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                Edge-TTS（免费 · 可调语速音高）
              </button>
            </div>
          </div>

          {draft.voice_out.tts_engine === 'deepseek_tts' ? (
            <div className="flex gap-2">
              <select
                value={draft.voice_out.deepseek_tts_voice}
                onChange={(e) =>
                  onChange({
                    ...draft,
                    voice_out: {
                      ...draft.voice_out,
                      deepseek_tts_voice: e.target.value as 'tide' | 'stella',
                    },
                  })
                }
                className="flex-1 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-200"
              >
                {deepseekTtsVoices.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.name}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={onTestTts}
                disabled={testingTts}
                className="inline-flex items-center gap-1 rounded-md border border-violet-500/40 bg-violet-500/15 px-3.5 py-1.5 font-semibold text-violet-200 hover:bg-violet-500/25 shrink-0"
              >
                {testingTts ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Play className="h-3.5 w-3.5" />
                )}
                试听效果
              </button>
            </div>
          ) : (
            <>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">
                    英语音色 (EN · 16种)
                  </label>
                  <select
                    value={draft.voice_out.tts_voice}
                    onChange={(e) =>
                      onChange({
                        ...draft,
                        voice_out: { ...draft.voice_out, tts_voice: e.target.value },
                      })
                    }
                    className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200"
                  >
                    {ttsVoices.map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">俄语音色 (RU)</label>
                  <div className="flex gap-1.5">
                    <select
                      value={draft.voice_out.tts_voice_ru}
                      onChange={(e) =>
                        onChange({
                          ...draft,
                          voice_out: { ...draft.voice_out, tts_voice_ru: e.target.value },
                        })
                      }
                      className="flex-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200"
                    >
                      {ttsVoicesRu.map((v) => (
                        <option key={v.id} value={v.id}>
                          {v.name}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={onTestTts}
                      disabled={testingTts}
                      className="inline-flex items-center gap-1 rounded-md border border-violet-500/40 bg-violet-500/15 px-3 py-1.5 font-semibold text-violet-200 hover:bg-violet-500/25 shrink-0"
                    >
                      {testingTts ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Play className="h-3.5 w-3.5" />
                      )}
                      试听
                    </button>
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <div className="flex items-center justify-between text-slate-300 mb-1">
                    <span className="font-medium">播报语速</span>
                    <span className="font-mono text-cyan-300">{draft.voice_out.tts_rate}</span>
                  </div>
                  <input
                    type="range"
                    min={-20}
                    max={40}
                    step={5}
                    value={parseInt(draft.voice_out.tts_rate, 10) || 0}
                    onChange={(e) => {
                      const n = Number(e.target.value);
                      onChange({
                        ...draft,
                        voice_out: { ...draft.voice_out, tts_rate: `${n >= 0 ? '+' : ''}${n}%` },
                      });
                    }}
                    className="w-full accent-cyan-400"
                  />
                </div>

                <div>
                  <div className="flex items-center justify-between text-slate-300 mb-1">
                    <span className="font-medium">音高微调 (Pitch)</span>
                    <span className="font-mono text-violet-300">
                      {draft.voice_out.tts_pitch || '+0Hz'}
                    </span>
                  </div>
                  <input
                    type="range"
                    min={-15}
                    max={15}
                    step={1}
                    value={parseInt(draft.voice_out.tts_pitch || '0', 10) || 0}
                    onChange={(e) => {
                      const n = Number(e.target.value);
                      onChange({
                        ...draft,
                        voice_out: {
                          ...draft.voice_out,
                          tts_pitch: `${n >= 0 ? '+' : ''}${n}Hz`,
                        },
                      });
                    }}
                    className="w-full accent-violet-400"
                  />
                </div>
              </div>
            </>
          )}
          <p className="text-[11px] text-slate-500">
            说明：国内直连 Edge-TTS 偶发断连会触发兜底变声；使用{' '}
            <strong>DeepSeek 官方 TTS</strong> 可确保小队麦与公麦 100% 永远保持同一人声（支持英语与俄语）。
          </p>
        </div>

        {/* Local Monitor Playback & Device */}
        <div className="sm:col-span-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3 space-y-2">
          <label className="flex items-center gap-2 text-slate-200">
            <input
              type="checkbox"
              checked={draft.voice_out.enable_local_monitor}
              onChange={(e) =>
                onChange({
                  ...draft,
                  voice_out: {
                    ...draft.voice_out,
                    enable_local_monitor: e.target.checked,
                  },
                })
              }
            />
            发送外语语音给队友时，同时在自己耳机里小声回放（确认没翻错）
          </label>

          {draft.voice_out.enable_local_monitor && (
            <div>
              <label className="block text-[11px] text-slate-400 mb-1">
                本地回放耳机设备（可选，默认跟随系统默认播放设备）
              </label>
              <select
                value={draft.voice_out.monitor_device_index ?? ''}
                onChange={(e) => {
                  const idx = e.target.value === '' ? null : Number(e.target.value);
                  const dev = ioDevices.outputs.find((d) => d.index === idx);
                  onChange({
                    ...draft,
                    voice_out: {
                      ...draft.voice_out,
                      monitor_device_index: idx,
                      monitor_device_name: dev?.raw_name ?? '',
                    },
                  });
                }}
                className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-200"
              >
                <option value="">跟随系统默认播放设备</option>
                {ioDevices.outputs
                  .filter((d) => !d.is_virtual_mic)
                  .map((d) => (
                    <option key={d.index} value={d.index}>
                      {d.is_default ? '[默认] ' : ''}
                      {d.name}
                    </option>
                  ))}
              </select>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
