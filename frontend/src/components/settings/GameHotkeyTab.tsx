import { useState } from 'react';
import { formatHotkey } from '../../utils/hotkey';
import { HotkeyRecorder } from '../HotkeyRecorder';
import type { AppConfig, GameProfile } from '../../types';

interface Props {
  draft: AppConfig;
  gameProfiles: Record<string, GameProfile>;
  onChange: (next: AppConfig) => void;
}

export function GameHotkeyTab({ draft, gameProfiles, onChange }: Props) {
  const [activeRecorderKey, setActiveRecorderKey] = useState<string | null>(null);
  const setHotkey = (key: keyof AppConfig['hotkeys'], val: string) => {
    onChange({ ...draft, hotkeys: { ...draft.hotkeys, [key]: val } });
  };

  const setVoiceOutKey = (field: 'game_ptt_key_1' | 'game_ptt_key_2', val: string) => {
    onChange({ ...draft, voice_out: { ...draft.voice_out, [field]: val } });
  };

  const hotkeyCards: Array<{
    key: string;
    label: string;
    value: string;
    colorClass: string;
    singleKeyOnly?: boolean;
    placeholder?: string;
    presets: Array<[string, string]>;
    onApply: (val: string) => void;
  }> = [
    {
      key: 'ocr_rescan',
      label: '单次快捷键翻译聊天框 (P1)',
      value: draft.hotkeys.ocr_rescan,
      colorClass: 'text-sky-300',
      presets: [
        ['F8', '<f8>'],
        ['F9', '<f9>'],
        ['Alt+W', '<alt>+w'],
      ],
      onApply: (v) => setHotkey('ocr_rescan', v),
    },
    {
      key: 'ocr_snip',
      label: '单次框选任意区域翻译 (P1)',
      value: draft.hotkeys.ocr_snip,
      colorClass: 'text-amber-300',
      presets: [
        ['F7', '<f7>'],
        ['Alt+1', '<alt>+1'],
        ['Alt+Q', '<alt>+q'],
      ],
      onApply: (v) => setHotkey('ocr_snip', v),
    },
    {
      key: 'ptt',
      label: `${draft.voice_out.game_ptt_label_1}开麦热键 · 按住说话松开发送 (P3)`,
      value: draft.hotkeys.ptt,
      colorClass: 'text-violet-300',
      presets: [
        ['F6', '<f6>'],
        ['Alt+2', '<alt>+2'],
        ['Alt+V', '<alt>+v'],
      ],
      onApply: (v) => setHotkey('ptt', v),
    },
    {
      key: 'game_ptt_key_1',
      label: `游戏内「${draft.voice_out.game_ptt_label_1}」按键（可改键）`,
      value: draft.voice_out.game_ptt_key_1,
      colorClass: 'text-emerald-300',
      singleKeyOnly: true,
      placeholder: '点击按游戏小队麦键',
      presets: [
        ['K', 'k'],
        ['V', 'v'],
        ['CapsLock', 'caps_lock'],
      ],
      onApply: (v) => setVoiceOutKey('game_ptt_key_1', v || 'k'),
    },
    {
      key: 'ptt_channel_2',
      label: `${draft.voice_out.game_ptt_label_2}开麦热键 · 按住说话松开发送 (P3)`,
      value: draft.hotkeys.ptt_channel_2,
      colorClass: 'text-amber-300',
      placeholder: '点击录制（如 Alt+3）',
      presets: [
        ['F5', '<f5>'],
        ['Alt+3', '<alt>+3'],
      ],
      onApply: (v) => setHotkey('ptt_channel_2', v),
    },
    {
      key: 'game_ptt_key_2',
      label: `游戏内「${draft.voice_out.game_ptt_label_2}」按键（可改键）`,
      value: draft.voice_out.game_ptt_key_2,
      colorClass: 'text-amber-300',
      singleKeyOnly: true,
      placeholder: '点击按游戏公麦键',
      presets: [
        ['L', 'l'],
        ['T', 't'],
        ['B', 'b'],
      ],
      onApply: (v) => setVoiceOutKey('game_ptt_key_2', v || 'l'),
    },
    {
      key: 'overlay_cycle',
      label: '悬浮窗切换页面 (P1→P2→P3→P4)',
      value: draft.hotkeys.overlay_cycle,
      colorClass: 'text-cyan-300',
      presets: [
        ['Alt+`', '<alt>+`'],
        ['F11', '<f11>'],
      ],
      onApply: (v) => setHotkey('overlay_cycle', v),
    },
    {
      key: 'clip_translate',
      label: '剪贴板中英/俄互译 (P4)',
      value: draft.hotkeys.clip_translate,
      colorClass: 'text-emerald-300',
      presets: [
        ['Alt+T', '<alt>+t'],
        ['F10', '<f10>'],
      ],
      onApply: (v) => setHotkey('clip_translate', v),
    },
  ];

  return (
    <div className="space-y-4">
      <div>
        <label className="block text-slate-300 font-semibold mb-1.5">
          当前游戏黑话词库预设
        </label>
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
          {Object.entries(gameProfiles).map(([id, prof]) => (
            <button
              key={id}
              onClick={() => onChange({ ...draft, game_profile: id })}
              className={`rounded-lg border px-3 py-2 text-left transition ${
                draft.game_profile === id
                  ? 'border-amber-400 bg-amber-500/15 text-amber-200 font-semibold'
                  : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-600'
              }`}
            >
              {prof.name}
            </button>
          ))}
        </div>
        <p className="mt-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 text-[11px] text-slate-400 leading-relaxed">
          <span className="text-amber-300 font-medium">已内置术语：</span>
          {gameProfiles[draft.game_profile]?.glossary}
        </p>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label className="block text-slate-400 mb-1">
            P1 聊天框自动监控检测间隔：{draft.screen_ocr.monitor_interval_ms}ms
          </label>
          <input
            type="range"
            min={600}
            max={3000}
            step={200}
            value={draft.screen_ocr.monitor_interval_ms}
            onChange={(e) =>
              onChange({
                ...draft,
                screen_ocr: {
                  ...draft.screen_ocr,
                  monitor_interval_ms: Number(e.target.value),
                },
              })
            }
            className="w-full accent-cyan-400"
          />
        </div>
        <div>
          <label className="block text-slate-400 mb-1">
            画面变化触发阈值（越小越敏感）：{draft.screen_ocr.diff_threshold}%
          </label>
          <input
            type="range"
            min={0.8}
            max={10.0}
            step={0.2}
            value={draft.screen_ocr.diff_threshold}
            onChange={(e) =>
              onChange({
                ...draft,
                screen_ocr: {
                  ...draft.screen_ocr,
                  diff_threshold: Number(e.target.value),
                },
              })
            }
            className="w-full accent-cyan-400"
          />
        </div>
      </div>

      <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="font-semibold text-slate-200">全局快捷键与游戏内开麦键绑定</span>
          <div className="flex items-center gap-3">
            <div className="flex items-center gap-1 text-[11px]">
              <span className="text-slate-400">播报自动按键:</span>
              {(
                [
                  ['off', '关闭'],
                  [
                    'channel_1',
                    `${draft.voice_out.game_ptt_label_1}(${formatHotkey(draft.voice_out.game_ptt_key_1)})`,
                  ],
                  [
                    'channel_2',
                    `${draft.voice_out.game_ptt_label_2}(${formatHotkey(draft.voice_out.game_ptt_key_2)})`,
                  ],
                ] as const
              ).map(([mode, label]) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() =>
                    onChange({
                      ...draft,
                      voice_out: { ...draft.voice_out, game_ptt_mode: mode },
                    })
                  }
                  className={`rounded px-1.5 py-0.5 transition ${
                    draft.voice_out.game_ptt_mode === mode
                      ? 'bg-cyan-500/25 text-cyan-200 font-semibold border border-cyan-500/40'
                      : 'bg-slate-800 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            <label className="flex items-center gap-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={draft.hotkeys.enabled}
                onChange={(e) =>
                  onChange({
                    ...draft,
                    hotkeys: { ...draft.hotkeys, enabled: e.target.checked },
                  })
                }
              />
              启用全局热键
            </label>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <p className="text-xs text-slate-400 sm:col-span-2">CapsLock 用作全局热键时，Windows 仍会切换大小写状态。</p>
          {hotkeyCards.map((card) => (
            <div key={card.key}>
              <div className="flex items-center justify-between mb-1">
                <label className="text-slate-400">{card.label}</label>
                <div className="flex gap-1">
                  {card.presets.map(([label, val]) => (
                    <button
                      key={label}
                      type="button"
                      onClick={() => {
                        setActiveRecorderKey(null);
                        card.onApply(val);
                      }}
                      className={`rounded bg-slate-800 px-1.5 py-0.5 text-[10px] ${card.colorClass} hover:bg-slate-700`}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <HotkeyRecorder
                singleKeyOnly={card.singleKeyOnly}
                value={card.value}
                colorClass={card.colorClass}
                placeholder={card.placeholder}
                isRecording={activeRecorderKey === card.key}
                onRecordingChange={(next) =>
                  setActiveRecorderKey((prev) =>
                    next ? card.key : prev === card.key ? null : prev
                  )
                }
                onChange={card.onApply}
              />
            </div>
          ))}
        </div>

        <p className="text-[11px] text-slate-500">
          点击任意快捷键框后直接按下键盘单键（如 <code className="text-slate-300">F8</code>
          ）或组合键（如 <code className="text-slate-300">Alt+2</code>
          ）即可自动录入；录制期间会自动暂停旧热键防误触。
        </p>
      </div>
    </div>
  );
}
