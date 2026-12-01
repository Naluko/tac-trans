import { useEffect, useRef, useState } from 'react';
import { Cpu, Gamepad2, Headphones, Loader2, Save, X } from 'lucide-react';
import { api } from '../api';
import type {
  AppConfig,
  AudioIoDevice,
  ComboPreset,
  GameProfile,
  LoopbackDevice,
  ProviderPreset,
  TtsVoice,
} from '../types';
import { ApiTab, type ModelSubTab } from './settings/ApiTab';
import { AudioTab } from './settings/AudioTab';
import { GameHotkeyTab } from './settings/GameHotkeyTab';

interface Props {
  open: boolean;
  initialTab?: 'api' | 'audio' | 'game';
  config: AppConfig;
  presets: Record<string, ProviderPreset>;
  comboPresets: ComboPreset[];
  gameProfiles: Record<string, GameProfile>;
  ttsVoices: TtsVoice[];
  ttsVoicesRu: TtsVoice[];
  deepseekTtsVoices: TtsVoice[];
  doubaoTtsVoicesV3: TtsVoice[];
  doubaoTtsVoicesV2: TtsVoice[];
  doubaoTtsResources: TtsVoice[];
  loopbackDevices: LoopbackDevice[];
  ioDevices: { inputs: AudioIoDevice[]; outputs: AudioIoDevice[] };
  onClose: () => void;
  onSaved: (cfg: AppConfig) => void;
  onDevicesRefresh: () => void;
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', msg: string) => void;
}

function normalizeDraftProviders(cfg: AppConfig): AppConfig {
  const cloned = structuredClone(cfg);
  const preset = cloned.api.preset || 'deepseek';
  const providers = { ...(cloned.api.providers || {}) };
  const activeCred = providers[preset];
  if (cloned.api.api_key?.trim() && (!activeCred || !activeCred.api_key?.trim())) {
    providers[preset] = {
      base_url: activeCred?.base_url || cloned.api.base_url || '',
      api_key: cloned.api.api_key,
    };
    cloned.api.providers = providers;
  }
  return cloned;
}

export function SettingsModal({
  open,
  initialTab = 'api',
  config,
  presets,
  comboPresets,
  gameProfiles,
  ttsVoices,
  ttsVoicesRu,
  deepseekTtsVoices,
  doubaoTtsVoicesV3,
  doubaoTtsVoicesV2,
  doubaoTtsResources,
  loopbackDevices,
  ioDevices,
  onClose,
  onSaved,
  onDevicesRefresh,
  onNotify,
}: Props) {
  const [tab, setTab] = useState<'api' | 'audio' | 'game'>(initialTab);
  const [modelSubTab, setModelSubTab] = useState<ModelSubTab>('presets');
  const [draft, setDraft] = useState<AppConfig>(() => normalizeDraftProviders(config));
  const [saving, setSaving] = useState(false);
  const [testingProvider, setTestingProvider] = useState<string | null>(null);
  const [testingStt, setTestingStt] = useState(false);
  const [testingTts, setTestingTts] = useState(false);
  const prevOpenRef = useRef(false);

  useEffect(() => {
    if (open && !prevOpenRef.current) {
      setTab(initialTab);
      setModelSubTab('presets');
      setDraft(normalizeDraftProviders(config));
    }
    prevOpenRef.current = open;
  }, [open, initialTab, config]);

  if (!open) return null;

  const hasDraftKey = (cfg: AppConfig, pid: string): boolean => {
    if (Boolean(cfg.api.providers?.[pid]?.api_key?.trim())) return true;
    if (pid === 'doubao_speech' && Boolean(cfg.voice_out.doubao_tts_access_key?.trim())) return true;
    return false;
  };

  const applyPreset = (key: string) => {
    const p = presets[key];
    if (!p) return;
    if (!hasDraftKey(draft, key)) return;
    const supportsStt =
      p.supports_stt !== false &&
      Boolean(p.stt_model?.trim()) &&
      (p.recommended_stt?.length ?? 0) > 0;
    setDraft((prev) => {
      const existingCred = prev.api.providers?.[key];
      let nextTtsEngine = prev.voice_out.tts_engine;
      if (key !== 'deepseek' && nextTtsEngine === 'deepseek_tts' && !hasDraftKey(prev, 'deepseek')) {
        nextTtsEngine = hasDraftKey(prev, 'doubao_speech') ? 'doubao_tts' : 'edge_tts';
      }
      return {
        ...prev,
        api: {
          ...prev.api,
          preset: key,
          base_url: existingCred?.base_url || p.base_url,
          api_key: existingCred?.api_key || '',
          llm_provider: key,
          vlm_provider: key,
          llm_model: p.llm_model,
          vlm_model: p.vlm_model,
          ...(supportsStt
            ? {
                stt_provider: key,
                stt_mode: p.stt_mode,
                stt_model: p.stt_model,
              }
            : {}),
        },
        voice_out: {
          ...prev.voice_out,
          tts_engine: nextTtsEngine,
        },
      };
    });
    onNotify(
      'success',
      supportsStt
        ? `已套用「${p.name}」预设，点击底部「保存配置」立即生效`
        : `已套用「${p.name}」文本与视觉预设（该厂商不含语音识别，已保留原语音识别配置），点击底部「保存配置」立即生效`
    );
  };

  const applyCombo = (combo: ComboPreset) => {
    const needed = Array.from(
      new Set([
        combo.llm_provider,
        combo.vlm_provider,
        combo.stt_provider,
        ...(combo.tts_engine === 'deepseek_tts' ? ['deepseek'] : []),
      ])
    );
    if (needed.some((pid) => !hasDraftKey(draft, pid))) return;

    setDraft((prev) => {
      const primaryCred = prev.api.providers?.[combo.llm_provider];
      const primaryPreset = presets[combo.llm_provider];
      return {
        ...prev,
        api: {
          ...prev.api,
          preset: combo.llm_provider,
          base_url: primaryCred?.base_url || primaryPreset?.base_url || prev.api.base_url,
          api_key: primaryCred?.api_key || '',
          llm_provider: combo.llm_provider,
          llm_model: combo.llm_model,
          vlm_provider: combo.vlm_provider,
          vlm_model: combo.vlm_model,
          stt_provider: combo.stt_provider,
          stt_mode: combo.stt_mode,
          stt_model: combo.stt_model,
        },
        screen_ocr: {
          ...prev.screen_ocr,
          ocr_engine: combo.ocr_engine,
        },
        voice_out: {
          ...prev.voice_out,
          tts_engine: combo.tts_engine,
        },
      };
    });
    onNotify('success', `已套用方案「${combo.name}」，点击底部「保存配置」立即生效`);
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

  const handleTestProvider = async (
    providerId: string,
    modelOverride?: string,
    capability: 'llm' | 'vlm' = 'llm'
  ) => {
    if (providerId === 'doubao_speech') {
      onNotify('info', '火山豆包语音专供 ASR/TTS，请前往「语音识别设置」或「语音合成设置」直接测试');
      return;
    }
    setTestingProvider(providerId);
    try {
      const cred = draft.api.providers?.[providerId];
      const presetMeta = presets[providerId];
      const testRes = await api.testApi({
        provider: providerId,
        base_url: cred?.base_url || presetMeta?.base_url || draft.api.base_url,
        api_key: cred?.api_key || (providerId === draft.api.preset ? draft.api.api_key : ''),
        model: modelOverride || presetMeta?.llm_model || draft.api.llm_model,
        capability,
      });
      onNotify(
        'success',
        capability === 'vlm'
          ? `视觉模型连通并支持识图！模型 ${testRes.model}，延迟 ${testRes.latency_ms}ms`
          : `API 连通正常！模型 ${testRes.model}，延迟 ${testRes.latency_ms}ms`
      );
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setTestingProvider(null);
    }
  };

  const handleTestStt = async () => {
    setTestingStt(true);
    try {
      const sttProv = draft.api.stt_provider || draft.api.preset || 'deepseek';
      const cred = draft.api.providers?.[sttProv];
      const presetMeta = presets[sttProv];
      const inferMode = (
        pid: string,
        mid: string
      ): 'deepseek_asr' | 'doubao_asr' | 'chat_audio' | 'transcriptions' => {
        const low = (mid || '').toLowerCase();
        if (pid === 'doubao_speech') return 'doubao_asr';
        if (pid === 'deepseek') return 'deepseek_asr';
        const matched = presets[pid]?.recommended_stt?.find((o) => o.model === mid);
        if (matched) return matched.mode;
        if (
          pid === 'dashscope' ||
          pid === 'gemini' ||
          low.includes('omni') ||
          low.includes('gemini-') ||
          low.includes('gpt-4o-audio')
        ) {
          return 'chat_audio';
        }
        return 'transcriptions';
      };
      const effMode = inferMode(sttProv, draft.api.stt_model);
      const isDoubao = sttProv === 'doubao_speech' || effMode === 'doubao_asr';
      const testRes = await api.testStt({
        provider: sttProv,
        base_url: cred?.base_url || presetMeta?.base_url || draft.api.base_url,
        api_key:
          cred?.api_key ||
          (isDoubao ? draft.voice_out.doubao_tts_access_key : '') ||
          (sttProv === draft.api.preset ? draft.api.api_key : ''),
        app_id: isDoubao ? cred?.app_id ?? draft.voice_out.doubao_tts_app_id : cred?.app_id,
        auth_mode: isDoubao
          ? cred?.auth_mode || draft.voice_out.doubao_tts_auth_mode || 'api_key'
          : undefined,
        stt_mode: effMode,
        model: draft.api.stt_model,
      });
      onNotify('success', `语音识别连通正常！模型 ${testRes.model}，延迟 ${testRes.latency_ms}ms`);
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setTestingStt(false);
    }
  };

  const handleTestTts = async () => {
    setTestingTts(true);
    try {
      const sample =
        draft.target_language === 'ru'
          ? 'Вражеский танк у башни! Нужен РПГ!'
          : 'Two enemies B door, one is lit! Rotate fast!';
      const dsCred = draft.api.providers?.doubao_speech;
      await api.speakTarget(sample, '试听测试', {
        source: 'preview',
        tts_overrides: {
          target_language: draft.target_language,
          ...draft.voice_out,
          doubao_tts_auth_mode:
            draft.voice_out.doubao_tts_auth_mode || dsCred?.auth_mode || 'api_key',
          doubao_tts_app_id:
            draft.voice_out.doubao_tts_app_id || dsCred?.app_id || '',
          doubao_tts_access_key:
            draft.voice_out.doubao_tts_access_key || dsCred?.api_key || '',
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
      <div className="flex flex-col w-full max-w-4xl max-h-[90vh] rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl overflow-hidden">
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

        {/* Top-Level 3 Tabs */}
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
            模型设置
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
              subTab={modelSubTab}
              onSubTabChange={setModelSubTab}
              draft={draft}
              presets={presets}
              comboPresets={comboPresets}
              ttsVoices={ttsVoices}
              ttsVoicesRu={ttsVoicesRu}
              deepseekTtsVoices={deepseekTtsVoices}
              doubaoTtsVoicesV3={doubaoTtsVoicesV3}
              doubaoTtsVoicesV2={doubaoTtsVoicesV2}
              doubaoTtsResources={doubaoTtsResources}
              testingProvider={testingProvider}
              testingStt={testingStt}
              testingTts={testingTts}
              onChange={setDraft}
              onApplyPreset={applyPreset}
              onApplyCombo={applyCombo}
              onTestProvider={handleTestProvider}
              onTestStt={handleTestStt}
              onTestTts={handleTestTts}
            />
          )}
          {tab === 'audio' && (
            <AudioTab
              draft={draft}
              loopbackDevices={loopbackDevices}
              ioDevices={ioDevices}
              onChange={setDraft}
              onDevicesRefresh={onDevicesRefresh}
              onOpenTtsSettings={() => {
                setTab('api');
                setModelSubTab('tts');
              }}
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
