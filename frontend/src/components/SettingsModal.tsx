import { useEffect, useRef, useState } from 'react';
import { Activity, Cpu, Gamepad2, Headphones, Loader2, Save, X } from 'lucide-react';
import { api } from '../api';
import type {
  AppConfig,
  AudioIoDevice,
  BootstrapData,
  ComboPreset,
  GameProfile,
  LoopbackDevice,
  ProviderPreset,
  TtsVoice,
} from '../types';
import { ApiTab, type ModelSubTab } from './settings/ApiTab';
import { AudioTab } from './settings/AudioTab';
import { EnvCheckTab } from './settings/EnvCheckTab';
import { GameHotkeyTab } from './settings/GameHotkeyTab';

interface Props {
  open: boolean;
  initialTab?: 'api' | 'audio' | 'game' | 'env';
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
  fishTtsModels?: TtsVoice[];
  fishTtsVoicesEn?: TtsVoice[];
  fishTtsVoicesRu?: TtsVoice[];
  loopbackDevices: LoopbackDevice[];
  ioDevices: { inputs: AudioIoDevice[]; outputs: AudioIoDevice[] };
  onClose: () => void;
  onSaved: (cfg: AppConfig, status?: BootstrapData['status']) => void;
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

type SecretOwner = { api_key?: string; fish_tts_api_key?: string };

function visitSecretFields(
  cfg: AppConfig,
  visit: (slot: string, owner: SecretOwner, field: keyof SecretOwner) => void,
) {
  visit('api', cfg.api, 'api_key');
  for (const [pid, credential] of Object.entries(cfg.api.providers || {})) {
    visit(`provider:${pid}`, credential, 'api_key');
  }
  for (const slot of ['llm_override', 'vlm_override', 'stt_override'] as const) {
    if (cfg.api[slot]) visit(slot, cfg.api[slot], 'api_key');
  }
  visit('fish', cfg.voice_out, 'fish_tts_api_key');
}

function secretValues(cfg: AppConfig) {
  const values = new Map<string, string>();
  visitSecretFields(cfg, (slot, owner, field) => values.set(slot, owner[field] || ''));
  return values;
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
  fishTtsModels = [],
  fishTtsVoicesEn = [],
  fishTtsVoicesRu = [],
  loopbackDevices,
  ioDevices,
  onClose,
  onSaved,
  onDevicesRefresh,
  onNotify,
}: Props) {
  const [tab, setTab] = useState<'api' | 'audio' | 'game' | 'env'>(initialTab);
  const [modelSubTab, setModelSubTab] = useState<ModelSubTab>('presets');
  const [draft, setDraft] = useState<AppConfig>(() => normalizeDraftProviders(config));
  const [saving, setSaving] = useState(false);
  const [testingProviders, setTestingProviders] = useState<Record<string, boolean>>({});
  const [testingStt, setTestingStt] = useState(false);
  const [testingTts, setTestingTts] = useState(false);
  const initialKeys = useRef(new Map<string, string>());
  const editedKeys = useRef(new Set<string>());
  const prevOpenRef = useRef(false);

  useEffect(() => {
    if (open && !prevOpenRef.current) {
      setTab(initialTab);
      setModelSubTab('presets');
      const initial = normalizeDraftProviders(config);
      initialKeys.current = secretValues(initial);
      editedKeys.current.clear();
      setDraft(initial);
    }
    prevOpenRef.current = open;
  }, [open, initialTab, config]);

  if (!open) return null;

  const hasDraftKey = (cfg: AppConfig, pid: string): boolean =>
    Boolean(cfg.api.providers?.[pid]?.api_key?.trim());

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

  const changeDraft = (next: AppConfig) => {
    // 记录编辑后又删空的操作，使它与从未编辑的空输入框可区分。
    const before = secretValues(draft);
    visitSecretFields(next, (slot, owner, field) => {
      if ((owner[field] || '') !== (before.get(slot) || '')) editedKeys.current.add(slot);
    });
    setDraft(next);
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const payload = structuredClone(draft);
      visitSecretFields(payload, (slot, owner, field) => {
        // 解密失败也会显示空串；只省略未动过的空字段，避免删除受保护的磁盘密文。
        if (!owner[field] && !initialKeys.current.get(slot) && !editedKeys.current.has(slot)) {
          delete owner[field];
        }
      });
      const res = await api.updateConfig(payload as unknown as Record<string, unknown>);
      onSaved(res.config, res.status);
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
    setTestingProviders((prev) => ({ ...prev, [providerId]: true }));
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
      setTestingProviders((prev) => {
        const next = { ...prev };
        delete next[providerId];
        return next;
      });
    }
  };

  const sttTestDraft = (): Parameters<typeof api.testStt>[0] => {
    // 常规与覆盖测试共用保存快照：明确清空不能被顶层密钥或旧镜像回填。
    const { preset, base_url, api_key, stt_provider, stt_model, stt_mode, stt_override, providers } = draft.api;
    return {
      override_draft: {
        api: {
          preset,
          base_url,
          api_key,
          stt_provider,
          stt_model,
          stt_mode,
          stt_override,
          providers: Object.fromEntries(
            Object.entries(providers || {}).filter(
              ([id]) => id === stt_provider || id === preset || id === 'doubao_speech'
            )
          ),
        },
      },
    };
  };

  const handleTestStt = async () => {
    setTestingStt(true);
    try {
      const testRes = await api.testStt(sttTestDraft());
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
      const deepseekCred = draft.api.providers?.deepseek;
      const deepseekFallbackUrl =
        draft.api.preset === 'deepseek' ? draft.api.base_url || '' : '';
      const deepseekFallbackKey =
        draft.api.preset === 'deepseek' ? draft.api.api_key || '' : '';
      await api.speakTarget(sample, '试听测试', {
        source: 'preview',
        tts_overrides: {
          target_language: draft.target_language,
          ...draft.voice_out,
          fish_tts_base_url: draft.voice_out.fish_tts_base_url ?? '',
          deepseek_tts_base_url: deepseekCred?.base_url ?? deepseekFallbackUrl,
          deepseek_tts_api_key: deepseekCred?.api_key || deepseekFallbackKey,
          doubao_tts_base_url: dsCred?.base_url ?? '',
          doubao_tts_access_key: dsCred?.api_key || '',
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

        {/* Top-Level 4 Tabs */}
        <div className="flex flex-wrap gap-1 px-5 pt-3 border-b border-slate-800 bg-slate-950/30">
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
          <button
            onClick={() => setTab('env')}
            className={`inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold rounded-t-lg border-b-2 transition ${
              tab === 'env'
                ? 'border-sky-400 text-sky-300 bg-slate-900'
                : 'border-transparent text-slate-400 hover:text-slate-200'
            }`}
          >
            <Activity className="h-3.5 w-3.5" />
            环境检查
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
              fishTtsModels={fishTtsModels}
              fishTtsVoicesEn={fishTtsVoicesEn}
              fishTtsVoicesRu={fishTtsVoicesRu}
              testingProviders={testingProviders}
              testingStt={testingStt}
              testingTts={testingTts}
              onChange={changeDraft}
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
              onChange={changeDraft}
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
              onChange={changeDraft}
            />
          )}
          {tab === 'env' && (
            <EnvCheckTab
              onNavigate={(targetTab, subTab) => {
                setTab(targetTab);
                if (targetTab === 'api' && subTab) {
                  setModelSubTab(subTab);
                }
              }}
              onNotify={onNotify}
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
