import { useEffect, useRef, useState } from 'react';
import { Cpu, Gamepad2, Headphones, Loader2, Save, X } from 'lucide-react';
import { api } from '../api';
import type {
  AppConfig,
  AudioIoDevice,
  GameProfile,
  LoopbackDevice,
  ProviderPreset,
  TtsVoice,
} from '../types';
import { ApiTab } from './settings/ApiTab';
import { AudioTab } from './settings/AudioTab';
import { GameHotkeyTab } from './settings/GameHotkeyTab';

interface Props {
  open: boolean;
  initialTab?: 'api' | 'audio' | 'game';
  config: AppConfig;
  presets: Record<string, ProviderPreset>;
  gameProfiles: Record<string, GameProfile>;
  ttsVoices: TtsVoice[];
  ttsVoicesRu: TtsVoice[];
  deepseekTtsVoices: TtsVoice[];
  loopbackDevices: LoopbackDevice[];
  ioDevices: { inputs: AudioIoDevice[]; outputs: AudioIoDevice[] };
  onClose: () => void;
  onSaved: (cfg: AppConfig) => void;
  onDevicesRefresh: () => void;
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', msg: string) => void;
}

export function SettingsModal({
  open,
  initialTab = 'api',
  config,
  presets,
  gameProfiles,
  ttsVoices,
  ttsVoicesRu,
  deepseekTtsVoices,
  loopbackDevices,
  ioDevices,
  onClose,
  onSaved,
  onDevicesRefresh,
  onNotify,
}: Props) {
  const [tab, setTab] = useState<'api' | 'audio' | 'game'>(initialTab);
  const [draft, setDraft] = useState<AppConfig>(() => structuredClone(config));
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testingTts, setTestingTts] = useState(false);
  const prevOpenRef = useRef(false);

  useEffect(() => {
    if (open && !prevOpenRef.current) {
      setTab(initialTab);
      setDraft(structuredClone(config));
    }
    prevOpenRef.current = open;
  }, [open, initialTab, config]);

  if (!open) return null;

  const applyPreset = (key: string) => {
    const p = presets[key];
    if (!p) return;
    setDraft((prev) => ({
      ...prev,
      api: {
        ...prev.api,
        preset: key,
        base_url: p.base_url,
        llm_model: p.llm_model,
        vlm_model: p.vlm_model,
        stt_mode: p.stt_mode,
        stt_model: p.stt_model,
      },
    }));
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const res = await api.updateConfig(draft as unknown as Record<string, unknown>);
      onSaved(res.config);
      onNotify('success', '配置已保存并立即生效');
      onClose();
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const handleTestApi = async () => {
    setTesting(true);
    try {
      const ov = draft.api.llm_override;
      const testRes = await api.testApi({
        base_url: (ov.enabled && ov.base_url.trim()) || draft.api.base_url,
        api_key: (ov.enabled && ov.api_key.trim()) || draft.api.api_key,
        model: (ov.enabled && ov.model.trim()) || draft.api.llm_model,
      });
      onNotify('success', `API 连通正常！模型 ${testRes.model}，延迟 ${testRes.latency_ms}ms`);
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setTesting(false);
    }
  };

  const handleTestTts = async () => {
    setTestingTts(true);
    try {
      const sample =
        draft.target_language === 'ru'
          ? 'Вражеский танк у башни! Нужен РПГ!'
          : 'Two enemies B door, one is lit! Rotate fast!';
      await api.speakTarget(sample, '试听测试', {
        source: 'preview',
        tts_overrides: {
          target_language: draft.target_language,
          ...draft.voice_out,
        },
      });
      onNotify('success', `已发送${draft.target_language === 'ru' ? '俄语' : '英语'}试听语音`);
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setTestingTts(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4">
      <div className="flex flex-col w-full max-w-3xl max-h-[88vh] rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-3.5 border-b border-slate-800 bg-slate-950/60">
          <h3 className="text-base font-bold text-slate-100">TacTrans 系统配置</h3>
          <button
            onClick={onClose}
            className="p-1 rounded-md text-slate-400 hover:bg-slate-800 hover:text-slate-100"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Tabs */}
        <div className="flex gap-1 px-5 pt-3 border-b border-slate-800 bg-slate-950/30">
          <button
            onClick={() => setTab('api')}
            className={`inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold rounded-t-lg border-b-2 transition ${
              tab === 'api'
                ? 'border-cyan-400 text-cyan-300 bg-slate-900'
                : 'border-transparent text-slate-400 hover:text-slate-200'
            }`}
          >
            <Cpu className="h-3.5 w-3.5" />
            国内大模型 API
          </button>
          <button
            onClick={() => setTab('audio')}
            className={`inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold rounded-t-lg border-b-2 transition ${
              tab === 'audio'
                ? 'border-emerald-400 text-emerald-300 bg-slate-900'
                : 'border-transparent text-slate-400 hover:text-slate-200'
            }`}
          >
            <Headphones className="h-3.5 w-3.5" />
            音频与虚拟麦克风
          </button>
          <button
            onClick={() => setTab('game')}
            className={`inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold rounded-t-lg border-b-2 transition ${
              tab === 'game'
                ? 'border-amber-400 text-amber-300 bg-slate-900'
                : 'border-transparent text-slate-400 hover:text-slate-200'
            }`}
          >
            <Gamepad2 className="h-3.5 w-3.5" />
            游戏词库与热键
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5 text-xs">
          {tab === 'api' && (
            <ApiTab
              draft={draft}
              presets={presets}
              testing={testing}
              onChange={setDraft}
              onApplyPreset={applyPreset}
              onTestApi={handleTestApi}
            />
          )}
          {tab === 'audio' && (
            <AudioTab
              draft={draft}
              loopbackDevices={loopbackDevices}
              ioDevices={ioDevices}
              ttsVoices={ttsVoices}
              ttsVoicesRu={ttsVoicesRu}
              deepseekTtsVoices={deepseekTtsVoices}
              testingTts={testingTts}
              onChange={setDraft}
              onDevicesRefresh={onDevicesRefresh}
              onTestTts={handleTestTts}
            />
          )}
          {tab === 'game' && (
            <GameHotkeyTab
              draft={draft}
              gameProfiles={gameProfiles}
              onChange={setDraft}
            />
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-2 px-5 py-3 border-t border-slate-800 bg-slate-950/60">
          <button
            onClick={onClose}
            className="rounded-lg border border-slate-700 px-4 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
          >
            取消
          </button>
          <button
            onClick={handleSave}
            disabled={saving}
            className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-1.5 text-xs font-bold text-slate-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            保存配置
          </button>
        </div>
      </div>
    </div>
  );
}
