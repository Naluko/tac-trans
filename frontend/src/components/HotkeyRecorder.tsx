import { useEffect, useRef, useState } from 'react';
import { Keyboard, X } from 'lucide-react';
import { api } from '../api';
import { formatHotkey } from '../utils/hotkey';

interface Props {
  value: string;
  onChange: (next: string) => void;
  colorClass?: string;
  singleKeyOnly?: boolean;
  placeholder?: string;
  isRecording?: boolean;
  onRecordingChange?: (recording: boolean) => void;
}

const MODIFIER_KEYS = new Set(['Control', 'Alt', 'Shift', 'Meta', 'AltGraph']);

const CODE_MAP: Record<string, string> = {
  Space: '<space>',
  Tab: '<tab>',
  Enter: '<enter>',
  NumpadEnter: '<enter>',
  CapsLock: '<caps_lock>',
  Insert: '<insert>',
  Delete: '<delete>',
  Home: '<home>',
  End: '<end>',
  PageUp: '<page_up>',
  PageDown: '<page_down>',
  ArrowUp: '<up>',
  ArrowDown: '<down>',
  ArrowLeft: '<left>',
  ArrowRight: '<right>',
  Backquote: '`',
  Minus: '-',
  Equal: '=',
  BracketLeft: '[',
  BracketRight: ']',
  Backslash: '\\',
  Semicolon: ';',
  Quote: "'",
  Comma: ',',
  Period: '.',
  Slash: '/',
};

function mapEventKey(e: KeyboardEvent): string | null {
  if (MODIFIER_KEYS.has(e.key)) return null;
  const code = e.code || '';
  // '+' 为组合键分隔符，过滤小键盘加号及字面 '+' 避免解析冲突。
  if (code === 'NumpadAdd' || e.key === '+') return null;

  if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) {
    return `<${code.toLowerCase()}>`;
  }
  if (/^Key[A-Z]$/.test(code)) {
    return code.slice(3).toLowerCase();
  }
  if (/^Digit[0-9]$/.test(code)) {
    return code.slice(5);
  }
  if (/^Numpad[0-9]$/.test(code)) {
    return code.slice(6);
  }
  if (CODE_MAP[code]) {
    return CODE_MAP[code];
  }
  if (e.key && e.key.length === 1) {
    return e.key.toLowerCase();
  }
  return null;
}

export function HotkeyRecorder({
  value,
  onChange,
  colorClass = 'text-cyan-300',
  singleKeyOnly = false,
  placeholder,
  isRecording,
  onRecordingChange,
}: Props) {
  const [internalRecording, setInternalRecording] = useState(false);
  const recording = isRecording ?? internalRecording;
  const [heldMods, setHeldMods] = useState<string[]>([]);
  const onChangeRef = useRef(onChange);
  const onRecordingChangeRef = useRef(onRecordingChange);
  onChangeRef.current = onChange;
  onRecordingChangeRef.current = onRecordingChange;

  const setRecording = (next: boolean | ((prev: boolean) => boolean)) => {
    const resolved = typeof next === 'function' ? next(recording) : next;
    if (isRecording === undefined) {
      setInternalRecording(resolved);
    }
    onRecordingChangeRef.current?.(resolved);
  };

  useEffect(() => {
    if (!recording) return;

    // Pause backend global hotkeys so pressing an existing binding won't fire its action
    api.pauseHotkeys().catch(() => {});

    const stopRecording = () => {
      if (isRecording === undefined) {
        setInternalRecording(false);
      }
      onRecordingChangeRef.current?.(false);
    };

    const getMods = (e: KeyboardEvent) => {
      if (singleKeyOnly) return [];
      const mods: string[] = [];
      if (e.ctrlKey) mods.push('<ctrl>');
      if (e.altKey) mods.push('<alt>');
      if (e.shiftKey) mods.push('<shift>');
      return mods;
    };

    const onKeyDown = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();

      if (e.key === 'Escape') {
        stopRecording();
        return;
      }
      if (e.key === 'Backspace' && !e.ctrlKey && !e.altKey && !e.shiftKey) {
        onChangeRef.current('');
        stopRecording();
        return;
      }

      const mods = getMods(e);
      setHeldMods(mods);

      const mainKey = mapEventKey(e);
      if (!mainKey) return;

      const finalVal = singleKeyOnly ? mainKey.replace(/[<>]/g, '') : [...mods, mainKey].join('+');
      onChangeRef.current(finalVal);
      stopRecording();
    };

    const onKeyUp = (e: KeyboardEvent) => {
      setHeldMods(getMods(e));
    };

    const onBlur = () => {
      stopRecording();
    };

    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('keyup', onKeyUp, true);
    window.addEventListener('blur', onBlur);

    return () => {
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('keyup', onKeyUp, true);
      window.removeEventListener('blur', onBlur);
      setHeldMods([]);
      api.resumeHotkeys().catch(() => {});
    };
  }, [recording, singleKeyOnly, isRecording]);

  const previewText =
    heldMods.length > 0
      ? `${formatHotkey(heldMods.join('+'))} + ...`
      : singleKeyOnly
        ? '请按单个游戏按键...'
        : '请直接按下键盘按键...';

  return (
    <div className="flex items-center gap-1">
      <button
        type="button"
        onClick={() => setRecording((r) => !r)}
        className={`flex-1 flex items-center justify-between gap-2 rounded border px-2.5 py-1.5 font-mono text-xs transition ${
          recording
            ? 'border-cyan-400 bg-cyan-500/15 text-cyan-200 ring-2 ring-cyan-400/35 animate-pulse'
            : 'border-slate-700 bg-slate-900 hover:border-slate-500'
        }`}
        title={
          singleKeyOnly
            ? '点击后直接按下游戏内对应的单个按键（如 K / L / V / CapsLock）'
            : '点击后直接按键盘组合键或单键录制（Esc 取消，Backspace 清空）'
        }
      >
        <span className="flex items-center gap-1.5 truncate">
          <Keyboard className="h-3.5 w-3.5 text-slate-400 shrink-0" />
          <span className={recording ? 'text-cyan-200' : colorClass}>
            {recording ? previewText : value ? formatHotkey(value) : placeholder || '点击录制按键'}
          </span>
        </span>
        <span className="text-[10px] text-slate-500 shrink-0">
          {recording ? 'Esc 取消' : '点击录制'}
        </span>
      </button>
      {value && !recording && (
        <button
          type="button"
          onClick={() => onChange('')}
          title="清除快捷键"
          className="p-1.5 rounded border border-slate-700/80 bg-slate-900 text-slate-400 hover:text-rose-300 transition"
        >
          <X className="h-3.5 w-3.5" />
        </button>
      )}
    </div>
  );
}
