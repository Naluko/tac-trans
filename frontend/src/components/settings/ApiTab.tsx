import { useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  AudioLines,
  CheckCircle2,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Layers,
  Loader2,
  Lock,
  MessageSquareText,
  Mic,
  Play,
  RotateCcw,
  ScanEye,
  Sparkles,
  Volume2,
  X,
} from 'lucide-react';
import type {
  AppConfig,
  ComboPreset,
  ProviderPreset,
  TtsVoice,
} from '../../types';

export type ModelSubTab = 'presets' | 'keys' | 'llm' | 'vlm' | 'stt' | 'tts';

interface Props {
  subTab: ModelSubTab;
  onSubTabChange: (next: ModelSubTab) => void;
  draft: AppConfig;
  presets: Record<string, ProviderPreset>;
  comboPresets: ComboPreset[];
  ttsVoices: TtsVoice[];
  ttsVoicesRu: TtsVoice[];
  deepseekTtsVoices: TtsVoice[];
  doubaoTtsVoicesV3: TtsVoice[];
  doubaoTtsVoicesV2: TtsVoice[];
  doubaoTtsResources: TtsVoice[];
  fishTtsModels?: TtsVoice[];
  fishTtsVoicesEn?: TtsVoice[];
  fishTtsVoicesRu?: TtsVoice[];
  testingProvider?: string | null;
  testingProviders?: Record<string, boolean>;
  testingStt: boolean;
  testingTts: boolean;
  onChange: (next: AppConfig) => void;
  onApplyPreset: (key: string) => void;
  onApplyCombo: (combo: ComboPreset) => void;
  onTestProvider: (providerId: string, modelOverride?: string, capability?: 'llm' | 'vlm') => void;
  onTestStt: () => void;
  onTestTts: () => void;
}

function shortProviderLabel(presets: Record<string, ProviderPreset>, pid: string): string {
  const full = presets[pid]?.name || pid || 'DeepSeek';
  return full.split('(')[0].trim();
}

function isDeepseekHost(baseUrl?: string): boolean {
  if (!baseUrl) return false;
  try {
    const host = new URL(baseUrl).hostname.toLowerCase();
    return host === 'deepseek.com' || host.endsWith('.deepseek.com');
  } catch {
    return false;
  }
}

function inferSttMode(
  providerId: string,
  modelId: string,
  preset?: ProviderPreset,
  baseUrl?: string
): 'deepseek_asr' | 'doubao_asr' | 'chat_audio' | 'transcriptions' {
  const low = (modelId || '').toLowerCase();
  if (providerId === 'doubao_speech') return 'doubao_asr';
  const cleanUrl = (baseUrl || '').trim();
  if ((providerId === 'deepseek' && (!cleanUrl || isDeepseekHost(cleanUrl))) || isDeepseekHost(cleanUrl)) {
    return 'deepseek_asr';
  }
  const matchedOpt = preset?.recommended_stt?.find((o) => o.model === modelId);
  if (matchedOpt) return matchedOpt.mode;
  if (
    low.includes('omni') ||
    low.includes('gemini-') ||
    low.includes('gpt-4o-audio') ||
    ((providerId === 'dashscope' || providerId === 'gemini') && (!cleanUrl || !isDeepseekHost(cleanUrl)))
  ) {
    return 'chat_audio';
  }
  return preset?.stt_mode || 'transcriptions';
}

export function ApiTab({
  subTab,
  onSubTabChange,
  draft,
  presets,
  comboPresets,
  ttsVoices,
  ttsVoicesRu,
  deepseekTtsVoices,
  doubaoTtsVoicesV3,
  doubaoTtsVoicesV2,
  doubaoTtsResources,
  fishTtsModels = [],
  fishTtsVoicesEn = [],
  fishTtsVoicesRu = [],
  testingProvider = null,
  testingProviders,
  testingStt,
  testingTts,
  onChange,
  onApplyPreset,
  onApplyCombo,
  onTestProvider,
  onTestStt,
  onTestTts,
}: Props) {
  const [revealedKeys, setRevealedKeys] = useState<Record<string, boolean>>({});
  const [customModelInputs, setCustomModelInputs] = useState<Record<string, boolean>>({});
  const [missingKeyPrompt, setMissingKeyPrompt] = useState<{
    title: string;
    missingProviders: string[];
  } | null>(null);
  const [highlightedProviders, setHighlightedProviders] = useState<string[]>([]);

  const isTestingProvider = (pid: string): boolean =>
    Boolean(testingProviders?.[pid] || testingProvider === pid);

  const providerEntries = Object.entries(presets);
  const llmVlmEntries = providerEntries.filter(([, meta]) => meta.supports_llm !== false);
  const sttEntries = providerEntries.filter(
    ([pid, meta]) => meta.supports_stt !== false || pid === (draft.api.stt_provider || draft.api.preset)
  );
  const providersMap = draft.api.providers || {};
  const hasProviderKey = (pid: string): boolean => Boolean(providersMap[pid]?.api_key?.trim());

  const configuredCount = providerEntries.filter(([pid]) => hasProviderKey(pid)).length;
  const effLlmProv = draft.api.llm_provider || draft.api.preset || 'deepseek';
  const effVlmProv = draft.api.vlm_provider || draft.api.preset || 'deepseek';
  const effSttProv = draft.api.stt_provider || draft.api.preset || 'deepseek';

  const updateProviderCred = (
    pid: string,
    patch: { base_url?: string; api_key?: string }
  ) => {
    const prevCred = providersMap[pid] || {
      base_url: presets[pid]?.base_url || '',
      api_key: '',
    };
    const nextCred = { ...prevCred, ...patch };
    const nextApi = {
      ...draft.api,
      providers: {
        ...providersMap,
        [pid]: nextCred,
      },
    };
    // Keep top-level legacy mirror in sync when editing the primary preset's key
    if (pid === draft.api.preset) {
      if (patch.api_key !== undefined) nextApi.api_key = patch.api_key;
      if (patch.base_url !== undefined) nextApi.base_url = patch.base_url;
    }
    onChange({ ...draft, api: nextApi });
  };

  const renderModelSelector = (opts: {
    label: string;
    providerId: string;
    value: string;
    builtinOptions: Array<{ id: string; label?: string }>;
    accentRing: string;
    onSelectModel: (modelId: string) => void;
    actionButton?: React.ReactNode;
  }) => {
    const {
      label,
      providerId,
      value,
      builtinOptions,
      accentRing,
      onSelectModel,
      actionButton,
    } = opts;
    const isKnown = builtinOptions.some((o) => o.id === value);
    const docsUrl = presets[providerId]?.docs_url || '';
    const forceCustom = providerId === 'custom' || builtinOptions.length === 0 || Boolean(customModelInputs[label]);

    return (
      <div className="space-y-1.5">
        <div className="flex items-center justify-between gap-2">
          <label className="block text-slate-300 font-medium">{label}</label>
          {builtinOptions.length > 0 && providerId !== 'custom' && (
            <button
              type="button"
              onClick={() =>
                setCustomModelInputs((prev) => ({ ...prev, [label]: !prev[label] }))
              }
              className="text-[11px] text-cyan-300 hover:text-cyan-200 underline underline-offset-2"
            >
              {forceCustom ? '返回推荐列表' : '手填自定义模型 ID'}
            </button>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          {forceCustom ? (
            <input
              type="text"
              value={value}
              onChange={(e) => onSelectModel(e.target.value)}
              placeholder="输入任意模型 ID（例如 gpt-4o-mini / qwen3-max）"
              className={`flex-1 min-w-[200px] rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100 font-mono text-xs focus:outline-none ${accentRing}`}
            />
          ) : (
            <select
              value={value || builtinOptions[0]?.id || ''}
              onChange={(e) => {
                if (e.target.value === '__custom__') {
                  setCustomModelInputs((prev) => ({ ...prev, [label]: true }));
                  return;
                }
                onSelectModel(e.target.value);
              }}
              className={`flex-1 min-w-[200px] rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100 font-mono text-xs focus:outline-none ${accentRing}`}
            >
              {builtinOptions.length > 0 && (
                <optgroup label="内置推荐模型">
                  {builtinOptions.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label || opt.id}
                    </option>
                  ))}
                </optgroup>
              )}
              {!isKnown && value && (
                <option value={value}>{value} (当前配置)</option>
              )}
              <option value="__custom__">自定义填写其他模型 ID...</option>
            </select>
          )}

          {docsUrl && (
            <a
              href={docsUrl}
              target="_blank"
              rel="noreferrer"
              title={`前往 ${shortProviderLabel(presets, providerId)} 平台查看可用模型`}
              className="inline-flex items-center gap-1 rounded-md border border-slate-600 bg-slate-800/90 px-2.5 py-1.5 text-[11px] font-medium text-slate-200 hover:border-cyan-400 hover:text-cyan-200 shrink-0 transition"
            >
              <ExternalLink className="h-3.5 w-3.5" />
              前往平台
            </a>
          )}

          {actionButton}
        </div>
      </div>
    );
  };

  const navItems: Array<{
    id: ModelSubTab;
    label: string;
    sub: string;
    icon: React.ReactNode;
    accent: string;
  }> = [
    {
      id: 'presets',
      label: '一键厂商预设',
      sub: `${comboPresets.length}套方案 · ${providerEntries.length}厂商`,
      icon: <Layers className="h-3.5 w-3.5" />,
      accent: 'text-cyan-300 border-cyan-500/40 bg-cyan-500/15',
    },
    {
      id: 'keys',
      label: 'API Key 管理',
      sub: `已配 ${configuredCount}/${providerEntries.length} 家`,
      icon: <KeyRound className="h-3.5 w-3.5" />,
      accent: 'text-emerald-300 border-emerald-500/40 bg-emerald-500/15',
    },
    {
      id: 'llm',
      label: '文本模型设置',
      sub: `${shortProviderLabel(presets, effLlmProv)} · ${draft.api.llm_model}`,
      icon: <MessageSquareText className="h-3.5 w-3.5" />,
      accent: 'text-amber-300 border-amber-500/40 bg-amber-500/15',
    },
    {
      id: 'vlm',
      label: '视觉模型设置',
      sub:
        draft.screen_ocr.ocr_engine === 'local_ocr'
          ? '本地去重 (0费用)'
          : `${shortProviderLabel(presets, effVlmProv)} · ${draft.api.vlm_model}`,
      icon: <ScanEye className="h-3.5 w-3.5" />,
      accent: 'text-sky-300 border-sky-500/40 bg-sky-500/15',
    },
    {
      id: 'stt',
      label: '语音识别设置',
      sub: `${shortProviderLabel(presets, effSttProv)} · ${draft.api.stt_model}`,
      icon: <Mic className="h-3.5 w-3.5" />,
      accent: 'text-violet-300 border-violet-500/40 bg-violet-500/15',
    },
    {
      id: 'tts',
      label: '语音合成设置',
      sub:
        draft.voice_out.tts_engine === 'deepseek_tts'
          ? `DeepSeek · ${draft.voice_out.deepseek_tts_voice}`
          : draft.voice_out.tts_engine === 'doubao_tts'
            ? `豆包语音 · ${draft.voice_out.doubao_tts_resource_id}`
            : draft.voice_out.tts_engine === 'fish_tts'
              ? `Fish Audio · ${draft.voice_out.fish_tts_model || 's3-pro-free'}`
              : 'Edge-TTS (免费)',
      icon: <Volume2 className="h-3.5 w-3.5" />,
      accent: 'text-rose-300 border-rose-500/40 bg-rose-500/15',
    },
  ];

  const renderMissingKeyBanner = (pid: string, label: string) => {
    if (hasProviderKey(pid)) return null;
    return (
      <div className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
        <div className="flex items-center gap-1.5">
          <AlertCircle className="h-3.5 w-3.5 text-amber-300 shrink-0" />
          <span>
            当前选定的 <strong>{label}</strong> 尚未填写 API Key
          </span>
        </div>
        <button
          type="button"
          onClick={() => onSubTabChange('keys')}
          className="rounded border border-amber-400/50 bg-amber-500/20 px-2 py-0.5 font-semibold text-amber-100 hover:bg-amber-500/30 shrink-0 transition"
        >
          去填 Key →
        </button>
      </div>
    );
  };

  return (
    <div className="flex flex-col sm:flex-row gap-4 min-h-[430px]">
      {/* Left Vertical Sub-Navigation */}
      <nav className="sm:w-44 shrink-0 flex sm:flex-col gap-1 overflow-x-auto sm:overflow-x-visible pb-1 sm:pb-0 sm:border-r sm:border-slate-800 sm:pr-3">
        {navItems.map((item) => {
          const active = subTab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSubTabChange(item.id)}
              className={`text-left rounded-lg border px-2.5 py-2 transition shrink-0 sm:shrink ${
                active
                  ? item.accent
                  : 'border-transparent bg-slate-950/40 text-slate-400 hover:bg-slate-800/60 hover:text-slate-200'
              }`}
            >
              <div className="flex items-center gap-1.5 text-xs font-semibold">
                {item.icon}
                <span>{item.label}</span>
              </div>
              <div className="mt-0.5 text-[10px] opacity-80 truncate font-mono">{item.sub}</div>
            </button>
          );
        })}
      </nav>

      {/* Right Content Area */}
      <div className="flex-1 min-w-0 space-y-4">
        {/* 1. Presets */}
        {subTab === 'presets' && (
          <div className="space-y-4">
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-slate-200 flex items-center gap-1.5">
                  <Sparkles className="h-3.5 w-3.5 text-amber-300" />
                  实战混搭推荐方案（只切换路由与模型，保留已填的各家 Key）
                </span>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {comboPresets.map((c) => {
                  const involvedProviders = Array.from(
                    new Set([
                      c.llm_provider,
                      c.vlm_provider,
                      c.stt_provider,
                      ...(c.tts_engine === 'deepseek_tts' ? ['deepseek'] : []),
                    ])
                  );
                  const missing = involvedProviders.filter((pid) => !hasProviderKey(pid));
                  const canApply = missing.length === 0;
                  const providerChain = Array.from(
                    new Set([c.llm_provider, c.vlm_provider, c.stt_provider])
                  )
                    .map((pid) => shortProviderLabel(presets, pid))
                    .join(' + ');
                  const isActive =
                    canApply &&
                    effLlmProv === c.llm_provider &&
                    draft.api.llm_model === c.llm_model &&
                    effVlmProv === c.vlm_provider &&
                    draft.api.vlm_model === c.vlm_model &&
                    effSttProv === c.stt_provider &&
                    draft.api.stt_model === c.stt_model &&
                    draft.voice_out.tts_engine === c.tts_engine;
                  return (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => {
                        if (!canApply) {
                          setMissingKeyPrompt({ title: c.name, missingProviders: missing });
                          return;
                        }
                        onApplyCombo(c);
                      }}
                      className={`text-left rounded-lg border p-2.5 transition space-y-1.5 ${
                        isActive
                          ? 'border-amber-400 bg-amber-500/10'
                          : canApply
                            ? 'border-slate-800 bg-slate-950/60 hover:border-slate-600'
                            : 'border-slate-800/80 bg-slate-950/40 opacity-85 hover:border-amber-500/45'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-slate-100">{c.name}</span>
                        <span className="rounded bg-amber-500/15 border border-amber-500/30 px-1.5 py-0.5 text-[10px] text-amber-200 shrink-0">
                          {c.badge}
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-400 leading-snug">{c.description}</p>
                      <div className="flex flex-wrap items-center justify-between gap-1 text-[10px] pt-0.5">
                        <span className="font-mono text-slate-500">
                          {providerChain} + {c.tts_engine === 'deepseek_tts' ? 'DS TTS' : 'Edge TTS'}
                        </span>
                        {canApply ? (
                          <span className="text-emerald-300">✓ Key 已备齐</span>
                        ) : (
                          <span className="inline-flex items-center gap-1 text-amber-300 font-medium">
                            <Lock className="h-2.5 w-2.5" />
                            缺 {missing.map((p) => shortProviderLabel(presets, p)).join('/')} Key
                          </span>
                        )}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="space-y-2 pt-1 border-t border-slate-800/80">
              <div className="font-semibold text-slate-200">
                单厂商全家桶预设（一键把文本 / 视觉 / 语音全部切到同一家）
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {llmVlmEntries.map(([key, p]) => {
                  const hasKey = hasProviderKey(key);
                  const active =
                    hasKey &&
                    draft.api.preset === key &&
                    effLlmProv === key &&
                    effVlmProv === key &&
                    effSttProv === key;
                  return (
                    <button
                      key={key}
                      type="button"
                      onClick={() => {
                        if (!hasKey) {
                          setMissingKeyPrompt({ title: p.name, missingProviders: [key] });
                          return;
                        }
                        onApplyPreset(key);
                      }}
                      className={`text-left rounded-lg border p-2.5 transition ${
                        active
                          ? 'border-cyan-400 bg-cyan-500/10'
                          : hasKey
                            ? 'border-slate-800 bg-slate-950/60 hover:border-slate-600'
                            : 'border-slate-800/80 bg-slate-950/40 opacity-85 hover:border-amber-500/45'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-slate-100 truncate">{p.name}</span>
                        <span
                          className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] shrink-0 ${
                            hasKey
                              ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'
                              : 'bg-amber-500/10 text-amber-300 border border-amber-500/25'
                          }`}
                        >
                          {!hasKey && <Lock className="h-2.5 w-2.5" />}
                          {hasKey ? '✓ 已配 Key' : `未配 Key · ${p.badge}`}
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-400 mt-1 leading-snug">{p.description}</p>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
        )}

        {/* 2. Multi-Provider API Key Vault */}
        {subTab === 'keys' && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/5 px-3 py-2">
              <div className="text-[11px] text-emerald-200/90">
                支持同时保存多家厂商密钥，切换方案或混搭模型时<strong>互不影响、不覆盖</strong>。
              </div>
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-300 shrink-0">
                <Lock className="h-3 w-3" />
                Windows DPAPI 本地加密
              </span>
            </div>

            <div className="space-y-2.5">
              {providerEntries.map(([pid, meta]) => {
                const cred = providersMap[pid] || {
                  base_url: meta.base_url,
                  api_key: '',
                };
                const configured = hasProviderKey(pid);
                const needsAttention = !configured && highlightedProviders.includes(pid);
                const revealed = Boolean(revealedKeys[pid]);
                const isTesting = isTestingProvider(pid);
                return (
                  <div
                    key={pid}
                    className={`rounded-lg border p-3 space-y-2 transition ${
                      needsAttention
                        ? 'border-amber-400 bg-amber-500/10 ring-1 ring-amber-400/40'
                        : configured
                          ? 'border-emerald-500/30 bg-slate-950/75'
                          : 'border-slate-800 bg-slate-950/50'
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span
                          className={`h-2 w-2 rounded-full ${
                            configured
                              ? 'bg-emerald-400'
                              : needsAttention
                                ? 'bg-amber-400 animate-pulse'
                                : 'bg-slate-600'
                          }`}
                        />
                        <span className="font-semibold text-slate-100">{meta.name}</span>
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-cyan-300">
                          {meta.badge}
                        </span>
                        {needsAttention && (
                          <span className="rounded bg-amber-500/20 border border-amber-400/50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-200">
                            待填写
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-2">
                        {meta.docs_url && (
                          <a
                            href={meta.docs_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-0.5 text-[10px] text-slate-400 hover:text-cyan-300"
                          >
                            控制台
                            <ExternalLink className="h-2.5 w-2.5" />
                          </a>
                        )}
                        {pid === 'doubao_speech' ? (
                          <button
                            type="button"
                            onClick={() => onSubTabChange('tts')}
                            className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-semibold text-amber-200 hover:bg-amber-500/25 transition"
                          >
                            去 TTS 试听验证 →
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={() => onTestProvider(pid)}
                            disabled={isTesting || !cred.api_key.trim()}
                            className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-40 transition"
                          >
                            {isTesting ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                              <CheckCircle2 className="h-3 w-3" />
                            )}
                            测试连通
                          </button>
                        )}
                      </div>
                    </div>

                    <p className="text-[11px] text-slate-400 leading-snug">{meta.description}</p>

                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      <div className="relative">
                        <input
                          type={revealed ? 'text' : 'password'}
                          value={cred.api_key}
                          onChange={(e) => updateProviderCred(pid, { api_key: e.target.value })}
                          placeholder={
                            pid === 'doubao_speech'
                              ? '填入豆包语音控制台 API Key (X-Api-Key)'
                              : `填入 ${shortProviderLabel(presets, pid)} API Key`
                          }
                          className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 pr-8 text-slate-100 font-mono text-[11px] focus:border-cyan-500 focus:outline-none"
                        />
                        <button
                          type="button"
                          onClick={() =>
                            setRevealedKeys((prev) => ({ ...prev, [pid]: !prev[pid] }))
                          }
                          className="absolute right-2 top-1.5 text-slate-400 hover:text-slate-200"
                          title={revealed ? '隐藏密钥' : '显示密钥'}
                        >
                          {revealed ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                        </button>
                      </div>

                      <div className="flex gap-1">
                        <input
                          type="text"
                          value={cred.base_url}
                          onChange={(e) => updateProviderCred(pid, { base_url: e.target.value })}
                          placeholder={meta.base_url}
                          className="flex-1 min-w-0 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-300 font-mono text-[11px] focus:border-cyan-500 focus:outline-none"
                        />
                        {cred.base_url !== meta.base_url && (
                          <button
                            type="button"
                            onClick={() => updateProviderCred(pid, { base_url: meta.base_url })}
                            title="恢复默认 Base URL"
                            className="px-2 rounded-md border border-slate-700 bg-slate-800 text-slate-400 hover:text-slate-200"
                          >
                            <RotateCcw className="h-3 w-3" />
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* 3. LLM Text Model */}
        {subTab === 'llm' && (
          <div className="space-y-3">
            <div className="rounded-lg border border-amber-500/25 bg-slate-950/60 p-3 space-y-3">
              <div>
                <div className="font-semibold text-amber-200">文本翻译大模型 (LLM)</div>
                <p className="text-[11px] text-slate-400 mt-0.5">
                  负责 <strong>P1 本地 OCR 提取文字后的翻译</strong>、<strong>P2/P3 语音文本互译</strong>、以及 <strong>P4 快捷文字</strong>。
                </p>
              </div>

              {renderMissingKeyBanner(effLlmProv, shortProviderLabel(presets, effLlmProv))}

              <div>
                <label className="block text-slate-300 font-medium mb-1">选择文本模型厂商</label>
                <select
                  value={effLlmProv}
                  onChange={(e) => {
                    const pid = e.target.value;
                    const recModel = presets[pid]?.llm_model || draft.api.llm_model;
                    onChange({
                      ...draft,
                      api: {
                        ...draft.api,
                        llm_provider: pid,
                        llm_model: recModel,
                      },
                    });
                  }}
                  className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100"
                >
                  {llmVlmEntries.map(([pid, p]) => (
                    <option key={pid} value={pid}>
                      {hasProviderKey(pid) ? '✓ [已配Key] ' : '○ [未配Key] '}
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>

              {renderModelSelector({
                label: '文本模型 ID',
                providerId: effLlmProv,
                value: draft.api.llm_model,
                builtinOptions: (presets[effLlmProv]?.recommended_llm || []).map((m) => {
                  const note = presets[effLlmProv]?.model_notes?.[m];
                  return { id: m, label: note ? `${m}（${note}）` : m };
                }),
                accentRing: 'focus:border-amber-400',
                onSelectModel: (m) =>
                  onChange({ ...draft, api: { ...draft.api, llm_model: m } }),
                actionButton: (
                  <button
                    type="button"
                    onClick={() => onTestProvider(effLlmProv, draft.api.llm_model, 'llm')}
                    disabled={isTestingProvider(effLlmProv) || !hasProviderKey(effLlmProv)}
                    className="inline-flex items-center gap-1.5 rounded-md border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-40 shrink-0"
                  >
                    {isTestingProvider(effLlmProv) ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <CheckCircle2 className="h-3.5 w-3.5" />
                    )}
                    测试当前文本模型
                  </button>
                ),
              })}
            </div>
          </div>
        )}

        {/* 4. VLM Vision Model */}
        {subTab === 'vlm' && (
          <div className="space-y-3">
            <div className="rounded-lg border border-sky-500/25 bg-slate-950/60 p-3 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="font-semibold text-sky-200">视觉识图模型 (P1 VLM)</div>
                  <p className="text-[11px] text-slate-400 mt-0.5">
                    开启「本地去重」时 0 视觉费用；切换到「云端识图」时直接把截图发给此处选定的视觉模型。
                  </p>
                </div>
                <div className="flex rounded-md border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() =>
                      onChange({
                        ...draft,
                        screen_ocr: { ...draft.screen_ocr, ocr_engine: 'local_ocr' },
                      })
                    }
                    className={`px-2 py-0.5 rounded transition ${
                      draft.screen_ocr.ocr_engine === 'local_ocr'
                        ? 'bg-emerald-500/25 text-emerald-200 font-semibold'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    本地去重 (推荐 · 0费)
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      onChange({
                        ...draft,
                        screen_ocr: { ...draft.screen_ocr, ocr_engine: 'vlm' },
                      })
                    }
                    className={`px-2 py-0.5 rounded transition ${
                      draft.screen_ocr.ocr_engine === 'vlm'
                        ? 'bg-sky-500/25 text-sky-200 font-semibold'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    云端视觉识图
                  </button>
                </div>
              </div>

              {renderMissingKeyBanner(effVlmProv, shortProviderLabel(presets, effVlmProv))}

              <div>
                <label className="block text-slate-300 font-medium mb-1">选择视觉模型厂商</label>
                <select
                  value={effVlmProv}
                  onChange={(e) => {
                    const pid = e.target.value;
                    const recModel = presets[pid]?.vlm_model || draft.api.vlm_model;
                    onChange({
                      ...draft,
                      api: {
                        ...draft.api,
                        vlm_provider: pid,
                        vlm_model: recModel,
                      },
                    });
                  }}
                  className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100"
                >
                  {llmVlmEntries.map(([pid, p]) => (
                    <option key={pid} value={pid}>
                      {hasProviderKey(pid) ? '✓ [已配Key] ' : '○ [未配Key] '}
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>

              {renderModelSelector({
                label: '视觉模型 ID',
                providerId: effVlmProv,
                value: draft.api.vlm_model,
                builtinOptions: (presets[effVlmProv]?.recommended_vlm || []).map((m) => {
                  const note = presets[effVlmProv]?.model_notes?.[m];
                  return { id: m, label: note ? `${m}（${note}）` : m };
                }),
                accentRing: 'focus:border-sky-400',
                onSelectModel: (m) =>
                  onChange({ ...draft, api: { ...draft.api, vlm_model: m } }),
                actionButton: (
                  <button
                    type="button"
                    onClick={() => onTestProvider(effVlmProv, draft.api.vlm_model, 'vlm')}
                    disabled={isTestingProvider(effVlmProv) || !hasProviderKey(effVlmProv)}
                    className="inline-flex items-center gap-1.5 rounded-md border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-40 shrink-0"
                  >
                    {isTestingProvider(effVlmProv) ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <CheckCircle2 className="h-3.5 w-3.5" />
                    )}
                    测试视觉模型
                  </button>
                ),
              })}
            </div>
          </div>
        )}

        {/* 5. STT Speech Recognition */}
        {subTab === 'stt' && (
          <div className="space-y-3">
            <div className="rounded-lg border border-violet-500/25 bg-slate-950/60 p-3 space-y-3">
              <div>
                <div className="font-semibold text-violet-200">语音识别模型 (P2 / P3 STT)</div>
                <p className="text-[11px] text-slate-400 mt-0.5">
                  负责 <strong>P2 队友英/俄语音转字幕</strong> 与 <strong>P3 你说中文转外语报点</strong>。强烈建议混搭硅基流动免费{' '}
                  <code className="text-emerald-300">SenseVoiceSmall</code> 或百炼{' '}
                  <code className="text-cyan-300">qwen-omni-turbo</code>。
                </p>
              </div>

              {renderMissingKeyBanner(effSttProv, shortProviderLabel(presets, effSttProv))}

              {effSttProv === 'volcengine' && (
                <div className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
                  <span>
                    豆包语音识别 (ASR) 请走独立的 <strong>火山豆包语音 (OpenSpeech)</strong>，火山方舟不支持语音识别。
                  </span>
                  <button
                    type="button"
                    onClick={() =>
                      onChange({
                        ...draft,
                        api: {
                          ...draft.api,
                          stt_provider: 'doubao_speech',
                          stt_mode: 'doubao_asr',
                          stt_model: presets.doubao_speech?.stt_model || 'volc.seedasr.sauc.duration',
                        },
                      })
                    }
                    className="rounded border border-amber-400/50 bg-amber-500/20 px-2 py-0.5 font-semibold text-amber-100 hover:bg-amber-500/30 shrink-0"
                  >
                    一键切到豆包语音 →
                  </button>
                </div>
              )}

              {effSttProv === 'doubao_speech' && (
                <div className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 text-[11px] text-cyan-100 leading-relaxed">
                  默认使用 <strong>豆包流式语音识别 2.0 一句话识别</strong>{' '}
                  (<code className="text-cyan-200">wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream</code>)，支持中/英/俄自动语种识别；请在下方选择与控制台已开通一致的资源 ID（小时版{' '}
                  <code className="text-cyan-200">volc.seedasr.sauc.duration</code> 或并发版{' '}
                  <code className="text-cyan-200">volc.seedasr.sauc.concurrent</code>）。
                </div>
              )}

              <div>
                <label className="block text-slate-300 font-medium mb-1">选择语音识别厂商</label>
                <select
                  value={effSttProv}
                  onChange={(e) => {
                    const pid = e.target.value;
                    const meta = presets[pid];
                    const nextModel = meta?.stt_model || draft.api.stt_model;
                    onChange({
                      ...draft,
                      api: {
                        ...draft.api,
                        stt_provider: pid,
                        stt_mode: inferSttMode(
                          pid,
                          nextModel,
                          meta,
                          providersMap[pid]?.base_url || meta?.base_url
                        ),
                        stt_model: nextModel,
                      },
                    });
                  }}
                  className="w-full rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-100"
                >
                  {sttEntries.map(([pid, p]) => (
                    <option key={pid} value={pid}>
                      {hasProviderKey(pid) ? '✓ [已配Key] ' : '○ [未配Key] '}
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>

              {renderModelSelector({
                label: '语音识别模型 / 资源 ID',
                providerId: effSttProv,
                value: draft.api.stt_model,
                builtinOptions: (presets[effSttProv]?.recommended_stt || []).map((opt) => ({
                  id: opt.model,
                  label: opt.note ? `${opt.model} · ${opt.note}` : opt.model,
                })),
                accentRing: 'focus:border-violet-400',
                onSelectModel: (m) =>
                  onChange({
                    ...draft,
                    api: {
                      ...draft.api,
                      stt_model: m,
                      stt_mode: inferSttMode(
                        effSttProv,
                        m,
                        presets[effSttProv],
                        providersMap[effSttProv]?.base_url || presets[effSttProv]?.base_url
                      ),
                    },
                  }),
                actionButton: (
                  <button
                    type="button"
                    onClick={onTestStt}
                    disabled={testingStt || !hasProviderKey(effSttProv)}
                    className="inline-flex items-center gap-1.5 rounded-md border border-violet-500/40 bg-violet-500/15 px-3 py-1.5 font-semibold text-violet-200 hover:bg-violet-500/25 disabled:opacity-40 shrink-0"
                  >
                    {testingStt ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <CheckCircle2 className="h-3.5 w-3.5" />
                    )}
                    测试识别模型
                  </button>
                ),
              })}
            </div>
          </div>
        )}

        {/* 6. TTS Voice Synthesis */}
        {subTab === 'tts' && (
          <div className="space-y-3">
            <div className="rounded-lg border border-rose-500/25 bg-slate-950/60 p-3 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="font-semibold text-rose-200 flex items-center gap-1.5">
                    <AudioLines className="h-4 w-4" />
                    语音合成引擎与音色 (P3 / P4 TTS)
                  </div>
                  <p className="text-[11px] text-slate-400 mt-0.5">
                    DeepSeek TTS 可直接复用密钥池里的 DeepSeek Key；也可选择火山引擎豆包大模型 TTS、Fish Audio TTS（活动模型 s3-pro-free 限时免费）或免费 Edge-TTS。
                  </p>
                </div>
                <div className="flex flex-wrap rounded-md border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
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
                    DeepSeek 官方 TTS（稳定）
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      onChange({
                        ...draft,
                        voice_out: { ...draft.voice_out, tts_engine: 'doubao_tts' },
                      })
                    }
                    className={`px-2 py-0.5 rounded transition ${
                      draft.voice_out.tts_engine === 'doubao_tts'
                        ? 'bg-amber-500/25 text-amber-200 font-semibold'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    火山豆包语音 TTS（拟真）
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      onChange({
                        ...draft,
                        voice_out: { ...draft.voice_out, tts_engine: 'fish_tts' },
                      })
                    }
                    className={`px-2 py-0.5 rounded transition ${
                      draft.voice_out.tts_engine === 'fish_tts'
                        ? 'bg-emerald-500/25 text-emerald-200 font-semibold'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    Fish Audio（限时免费）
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
                    Edge-TTS（免费）
                  </button>
                </div>
              </div>

              {draft.voice_out.tts_engine === 'deepseek_tts' &&
                renderMissingKeyBanner('deepseek', 'DeepSeek (用于官方 TTS)')}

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
              ) : draft.voice_out.tts_engine === 'doubao_tts' ? (
                (() => {
                  const isV3 = draft.voice_out.doubao_tts_resource_id === 'seed-tts-3.0';
                  const activeDoubaoVoices = isV3 ? doubaoTtsVoicesV3 : doubaoTtsVoicesV2;
                  const speedMultiplier = (1 + (draft.voice_out.doubao_tts_speech_rate ?? 0) / 100).toFixed(1);
                  const loudnessMultiplier = (1 + (draft.voice_out.doubao_tts_loudness_rate ?? 0) / 100).toFixed(1);

                  const switchDoubaoVersion = (nextResId: string) => {
                    const targetIsV3 = nextResId === 'seed-tts-3.0';
                    const prevList = targetIsV3 ? doubaoTtsVoicesV2 : doubaoTtsVoicesV3;
                    const nextList = targetIsV3 ? doubaoTtsVoicesV3 : doubaoTtsVoicesV2;
                    const curEn = draft.voice_out.doubao_tts_voice;
                    const curRu = draft.voice_out.doubao_tts_voice_ru;
                    const isKnownInPrevEn = !curEn || prevList.some((v) => v.id === curEn);
                    const isKnownInPrevRu = !curRu || prevList.some((v) => v.id === curRu);
                    const nextEn = isKnownInPrevEn
                      ? targetIsV3
                        ? 'multi_male_jamie_v3_uranus_bigtts'
                        : 'en_male_tim_uranus_bigtts'
                      : curEn;
                    const nextRu = isKnownInPrevRu
                      ? targetIsV3
                        ? 'multi_male_m191_v3_uranus_bigtts'
                        : 'zh_male_m191_uranus_bigtts'
                      : curRu;
                    void nextList;
                    onChange({
                      ...draft,
                      voice_out: {
                        ...draft.voice_out,
                        doubao_tts_resource_id: nextResId,
                        doubao_tts_voice: nextEn,
                        doubao_tts_voice_ru: nextRu,
                      },
                    });
                  };

                  return (
                    <div className="space-y-3">
                      {renderMissingKeyBanner('doubao_speech', '火山豆包语音 (用于豆包 TTS)')}

                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200/90">
                        <span>
                          已统一复用「API Key 管理」中的<strong>火山豆包语音</strong> API Key (<code className="px-1 rounded bg-slate-900">X-Api-Key</code>)，TTS 3.0 / 2.0 / ASR 共用。
                        </span>
                        <a
                          href="https://console.volcengine.com/speech/app"
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 rounded border border-amber-400/50 bg-amber-500/20 px-2 py-0.5 font-semibold text-amber-100 hover:bg-amber-500/30 shrink-0"
                        >
                          豆包语音控制台
                          <ExternalLink className="h-3 w-3" />
                        </a>
                      </div>

                      {/* 模型版本：仅保留 TTS 3.0 与 TTS 2.0 */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 items-center">
                        <div>
                          <label className="block text-[11px] text-slate-400 mb-1">
                            模型版本（仅 TTS 3.0 / 2.0）
                          </label>
                          <div className="grid grid-cols-2 rounded-md border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
                            {(doubaoTtsResources.length > 0
                              ? doubaoTtsResources
                              : [
                                  { id: 'seed-tts-3.0', name: 'TTS 3.0' },
                                  { id: 'seed-tts-2.0', name: 'TTS 2.0' },
                                ]
                            ).map((r) => (
                              <button
                                key={r.id}
                                type="button"
                                onClick={() => switchDoubaoVersion(r.id)}
                                className={`py-1 px-2 rounded transition ${
                                  draft.voice_out.doubao_tts_resource_id === r.id
                                    ? 'bg-amber-500/25 text-amber-200 font-semibold'
                                    : 'text-slate-400 hover:text-slate-200'
                                }`}
                              >
                                {r.id === 'seed-tts-3.0' ? 'TTS 3.0 (推荐)' : 'TTS 2.0'}
                              </button>
                            ))}
                          </div>
                        </div>

                        <div>
                          <label className="block text-[11px] text-slate-400 mb-1">语言</label>
                          <select
                            value={draft.voice_out.doubao_tts_language || 'auto'}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  doubao_tts_language: e.target.value as 'auto' | 'en' | 'ru' | 'zh-cn',
                                },
                              })
                            }
                            className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200 text-xs"
                          >
                            <option value="auto">自动</option>
                            <option value="en">英语 (en)</option>
                            <option value="ru">俄语 (ru)</option>
                            <option value="zh-cn">中文/混合 (zh-cn)</option>
                          </select>
                        </div>
                      </div>

                      {/* 音色选取（EN & RU，按 TTS 3.0 / 2.0 版本自动切换音色库，支持自定义复刻音色 ID） */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        {(
                          [
                            {
                              field: 'doubao_tts_voice',
                              label: `音色 · 英语输出 (${isV3 ? 'TTS 3.0' : 'TTS 2.0'})`,
                              val: draft.voice_out.doubao_tts_voice,
                            },
                            {
                              field: 'doubao_tts_voice_ru',
                              label: `音色 · 俄语输出 (${isV3 ? 'TTS 3.0' : 'TTS 2.0'})`,
                              val: draft.voice_out.doubao_tts_voice_ru,
                            },
                          ] as const
                        ).map((item) => (
                          <div key={item.field} className="space-y-1.5">
                            <label className="block text-[11px] text-slate-400">{item.label}</label>
                            {activeDoubaoVoices.length > 0 && (
                              <select
                                value={
                                  activeDoubaoVoices.some((v) => v.id === item.val)
                                    ? item.val
                                    : '__custom'
                                }
                                onChange={(e) => {
                                  if (e.target.value === '__custom') return;
                                  onChange({
                                    ...draft,
                                    voice_out: {
                                      ...draft.voice_out,
                                      [item.field]: e.target.value,
                                    },
                                  });
                                }}
                                className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200 text-[11px]"
                              >
                                {activeDoubaoVoices.map((v) => (
                                  <option key={v.id} value={v.id}>
                                    {v.name}
                                  </option>
                                ))}
                                <option value="__custom">自定义音色 / 复刻音色 ID...</option>
                              </select>
                            )}
                            <input
                              type="text"
                              value={item.val}
                              onChange={(e) =>
                                onChange({
                                  ...draft,
                                  voice_out: {
                                    ...draft.voice_out,
                                    [item.field]: e.target.value,
                                  },
                                })
                              }
                              placeholder={
                                isV3
                                  ? '输入 3.0 官方音色或复刻音色 ID'
                                  : '输入 2.0 官方音色或 S_ 复刻音色 ID'
                              }
                              className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-100 font-mono text-[11px] focus:border-amber-400 focus:outline-none"
                            />
                          </div>
                        ))}
                      </div>

                      {/* 相似度：自然 / 高保真 */}
                      <div>
                        <label className="block text-[11px] text-slate-400 mb-1">相似度</label>
                        <div className="grid grid-cols-2 rounded-md border border-slate-700 bg-slate-900 p-0.5 text-xs">
                          <button
                            type="button"
                            onClick={() =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  doubao_tts_similarity: 'natural',
                                },
                              })
                            }
                            className={`py-1 rounded transition ${
                              draft.voice_out.doubao_tts_similarity === 'natural'
                                ? 'bg-slate-700 text-slate-100 font-semibold'
                                : 'text-slate-400 hover:text-slate-200'
                            }`}
                          >
                            自然 (24kHz)
                          </button>
                          <button
                            type="button"
                            onClick={() =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  doubao_tts_similarity: 'high_fidelity',
                                },
                              })
                            }
                            className={`py-1 rounded transition ${
                              (draft.voice_out.doubao_tts_similarity || 'high_fidelity') ===
                              'high_fidelity'
                                ? 'bg-violet-500/25 text-violet-200 font-semibold'
                                : 'text-slate-400 hover:text-slate-200'
                            }`}
                          >
                            高保真 (48kHz)
                          </button>
                        </div>
                      </div>

                      {/* 语速 / 音量 / 声调 */}
                      <div className="space-y-2.5">
                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-300 mb-1">
                            <span>语速</span>
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-amber-300">
                              {speedMultiplier}
                            </span>
                          </div>
                          <input
                            type="range"
                            min={-50}
                            max={100}
                            step={5}
                            value={draft.voice_out.doubao_tts_speech_rate ?? 0}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  doubao_tts_speech_rate: Number(e.target.value),
                                },
                              })
                            }
                            className="w-full accent-violet-400"
                          />
                        </div>

                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-300 mb-1">
                            <span>音量</span>
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-cyan-300">
                              {loudnessMultiplier}
                            </span>
                          </div>
                          <input
                            type="range"
                            min={-50}
                            max={100}
                            step={5}
                            value={draft.voice_out.doubao_tts_loudness_rate ?? 0}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  doubao_tts_loudness_rate: Number(e.target.value),
                                },
                              })
                            }
                            className="w-full accent-violet-400"
                          />
                        </div>

                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-300 mb-1">
                            <span>声调</span>
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-violet-300">
                              {(draft.voice_out.doubao_tts_pitch ?? 0) > 0
                                ? `+${draft.voice_out.doubao_tts_pitch}`
                                : draft.voice_out.doubao_tts_pitch ?? 0}
                            </span>
                          </div>
                          <input
                            type="range"
                            min={-12}
                            max={12}
                            step={1}
                            value={draft.voice_out.doubao_tts_pitch ?? 0}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  doubao_tts_pitch: Number(e.target.value),
                                },
                              })
                            }
                            className="w-full accent-violet-400"
                          />
                        </div>
                      </div>

                      <div className="flex items-center justify-between gap-2 pt-1">
                        <button
                          type="button"
                          onClick={() =>
                            onChange({
                              ...draft,
                              voice_out: {
                                ...draft.voice_out,
                                doubao_tts_language: 'auto',
                                doubao_tts_similarity: 'high_fidelity',
                                doubao_tts_speech_rate: 0,
                                doubao_tts_loudness_rate: 0,
                                doubao_tts_pitch: 0,
                              },
                            })
                          }
                          className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-[11px] text-slate-300 hover:border-slate-500 hover:text-slate-100 transition"
                        >
                          <RotateCcw className="h-3.5 w-3.5" />
                          重置参数
                        </button>

                        <button
                          type="button"
                          onClick={onTestTts}
                          disabled={testingTts}
                          className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/15 px-3.5 py-1.5 font-semibold text-amber-200 hover:bg-amber-500/25 shrink-0"
                        >
                          {testingTts ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Play className="h-3.5 w-3.5" />
                          )}
                          试听效果
                        </button>
                      </div>
                    </div>
                  );
                })()
              ) : draft.voice_out.tts_engine === 'fish_tts' ? (
                (() => {
                  const defaultFishModel = fishTtsModels[0]?.id || 's3-pro-free';
                  const curModel = draft.voice_out.fish_tts_model || defaultFishModel;
                  const fishEnOptions =
                    fishTtsVoicesEn.length > 0
                      ? fishTtsVoicesEn
                      : [
                          { id: '', name: '模型默认音色（不指定 reference_id）' },
                          { id: 'bf322df2096a46f18c579d0baa36f41d', name: 'Adrian（官方英语男声 · 沉稳可靠推荐）' },
                          { id: '536d3a5e000945adb7038665781a4aca', name: 'Ethan（官方英语男声 · 清晰自然）' },
                          { id: '79d0bd3e4e5444b18f7b6d89b5927bf1', name: 'Jordan（官方英语男声 · 有力干脆）' },
                          { id: '933563129e564b19a115bedd57b7406a', name: 'Sarah（官方英语女声 · 最热门自然）' },
                          { id: '9a9cf47702da476aa4629e2506d4a857', name: 'Hannah（官方英语女声 · 对话流畅）' },
                          { id: 'e3cd384158934cc9a01029cd7d278634', name: 'Laura（官方英语女声 · 自信清晰）' },
                        ];
                  const fishRuOptions =
                    fishTtsVoicesRu.length > 0
                      ? fishTtsVoicesRu
                      : [
                          { id: '', name: '复用英语音色 / 模型默认' },
                          { id: 'b871e425b6c0442baa5cf73f6c336bbe', name: 'Artyom / Артём（官方俄语男声 · 清晰自信推荐）' },
                          { id: 'de9a2c99fcee4dfbbaec90327eab36d8', name: 'Egor / Егор（官方俄语男声 · 冷静沉稳）' },
                          { id: '2911dfe1c9d54419b24ed8c4a1489355', name: 'Dmitri / Дмитрий（官方俄语男声 · 干脆利落）' },
                          { id: 'bf75c2e80b0e441485eeec20330a75fa', name: 'Polina / Полина（官方俄语女声 · 清晰自信）' },
                          { id: '911cdc7841634850ba72d88f5ed8c576', name: 'Kira / Кира（官方俄语女声 · 明亮自然）' },
                          { id: '7adab54c80d34cba8c11463ab1502c9a', name: 'Maria / Мария（官方俄语女声 · 标准清晰）' },
                        ];
                  const curSpeed = draft.voice_out.fish_tts_speed ?? 1.0;
                  const curVolume = draft.voice_out.fish_tts_volume ?? 0;
                  const curTemp = draft.voice_out.fish_tts_temperature ?? 0.7;
                  const curTopP = draft.voice_out.fish_tts_top_p ?? 0.7;
                  const curChunkLen = draft.voice_out.fish_tts_chunk_length ?? 200;
                  const curLatency = draft.voice_out.fish_tts_latency || 'balanced';
                  const curBitrate = draft.voice_out.fish_tts_mp3_bitrate ?? 128;
                  const curNormalize = draft.voice_out.fish_tts_normalize ?? true;
                  const emotionPresets = [
                    { tag: '', label: '默认（无标签）' },
                    { tag: '[calm]', label: '冷静 [calm]' },
                    { tag: '[serious]', label: '严肃 [serious]' },
                    { tag: '[urgent]', label: '紧迫 [urgent]' },
                    { tag: '[excited]', label: '兴奋 [excited]' },
                    { tag: '[whisper]', label: '低语 [whisper]' },
                  ];

                  return (
                    <div className="space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-[11px] text-emerald-100/90">
                        <span>
                          走独立的 <strong>Fish Audio OpenAPI</strong>（<code className="px-1 rounded bg-slate-900">POST /v1/tts</code> · 模型{' '}
                          <code className="px-1 rounded bg-slate-900 text-emerald-300">{curModel}</code> 限时免费一个月），无需加入全局厂商密钥池。
                        </span>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <a
                            href="https://fish.audio/discovery"
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 rounded border border-emerald-400/40 bg-emerald-500/15 px-2 py-0.5 font-semibold text-emerald-100 hover:bg-emerald-500/25"
                          >
                            音色库
                            <ExternalLink className="h-3 w-3" />
                          </a>
                          <a
                            href="https://fish.audio/app/api-keys/"
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 rounded border border-emerald-400/50 bg-emerald-500/20 px-2 py-0.5 font-semibold text-emerald-100 hover:bg-emerald-500/30"
                          >
                            获取 API Key
                            <ExternalLink className="h-3 w-3" />
                          </a>
                        </div>
                      </div>

                      {/* API Key & Base URL */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        <div>
                          <div className="flex items-center justify-between mb-1">
                            <label className="text-[11px] text-slate-400">
                              Fish Audio API Key (Bearer Token)
                            </label>
                            <span className="inline-flex items-center gap-0.5 text-[10px] text-emerald-300">
                              <Lock className="h-2.5 w-2.5" />
                              DPAPI 加密
                            </span>
                          </div>
                          <div className="relative">
                            <input
                              type={revealedKeys['fish_tts'] ? 'text' : 'password'}
                              value={draft.voice_out.fish_tts_api_key || ''}
                              onChange={(e) =>
                                onChange({
                                  ...draft,
                                  voice_out: {
                                    ...draft.voice_out,
                                    fish_tts_api_key: e.target.value,
                                  },
                                })
                              }
                              placeholder="填入 Fish Audio API Key"
                              className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 pr-8 text-slate-100 font-mono text-[11px] focus:border-emerald-400 focus:outline-none"
                            />
                            <button
                              type="button"
                              onClick={() =>
                                setRevealedKeys((prev) => ({
                                  ...prev,
                                  fish_tts: !prev.fish_tts,
                                }))
                              }
                              className="absolute right-2 top-1.5 text-slate-400 hover:text-slate-200"
                              title={revealedKeys['fish_tts'] ? '隐藏密钥' : '显示密钥'}
                            >
                              {revealedKeys['fish_tts'] ? (
                                <EyeOff className="h-3.5 w-3.5" />
                              ) : (
                                <Eye className="h-3.5 w-3.5" />
                              )}
                            </button>
                          </div>
                        </div>

                        <div>
                          <label className="block text-[11px] text-slate-400 mb-1">
                            API Base URL（默认官方地址，可填自建代理）
                          </label>
                          <input
                            type="text"
                            value={draft.voice_out.fish_tts_base_url ?? 'https://api.fish.audio'}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  fish_tts_base_url: e.target.value,
                                },
                              })
                            }
                            placeholder="https://api.fish.audio"
                            className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-100 font-mono text-[11px] focus:border-emerald-400 focus:outline-none"
                          />
                        </div>
                      </div>

                      {/* 音色选择（官方默认英文/俄文音色下拉 + 自定义 reference_id） */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        {(
                          [
                            {
                              field: 'fish_tts_reference_id',
                              label: '音色 · 英语输出 (官方默认 / 自定义 ID)',
                              val: draft.voice_out.fish_tts_reference_id || '',
                              options: fishEnOptions,
                              placeholder: '留空用默认，或粘贴自定义 reference_id',
                            },
                            {
                              field: 'fish_tts_reference_id_ru',
                              label: '音色 · 俄语输出 (官方默认 / 留空复用英语)',
                              val: draft.voice_out.fish_tts_reference_id_ru || '',
                              options: fishRuOptions,
                              placeholder: '留空复用英语，或粘贴自定义 reference_id',
                            },
                          ] as const
                        ).map((item) => {
                          const matched = item.options.some((v) => v.id === item.val);
                          return (
                            <div key={item.field} className="space-y-1.5">
                              <label className="block text-[11px] text-slate-400">{item.label}</label>
                              <select
                                value={matched ? item.val : '__custom'}
                                onChange={(e) => {
                                  if (e.target.value === '__custom') return;
                                  onChange({
                                    ...draft,
                                    voice_out: {
                                      ...draft.voice_out,
                                      [item.field]: e.target.value,
                                    },
                                  });
                                }}
                                className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200 text-[11px]"
                              >
                                {item.options.map((v) => (
                                  <option key={v.id || '__default'} value={v.id}>
                                    {v.name}
                                  </option>
                                ))}
                                <option value="__custom">自定义 reference_id...</option>
                              </select>
                              <input
                                type="text"
                                value={item.val}
                                onChange={(e) =>
                                  onChange({
                                    ...draft,
                                    voice_out: {
                                      ...draft.voice_out,
                                      [item.field]: e.target.value,
                                    },
                                  })
                                }
                                placeholder={item.placeholder}
                                className="w-full rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-100 font-mono text-[11px] focus:border-emerald-400 focus:outline-none"
                              />
                            </div>
                          );
                        })}
                      </div>

                      {/* 情感 / 语气控制标签 */}
                      <div className="space-y-1.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <label className="text-[11px] text-slate-400">
                            语气 / 情感前缀标签（S3 Pro 支持如 <code className="text-emerald-300">[calm]</code>、
                            <code className="text-emerald-300">[urgent]</code> 等控制表达）
                          </label>
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {emotionPresets.map((item) => (
                            <button
                              key={item.tag || 'none'}
                              type="button"
                              onClick={() =>
                                onChange({
                                  ...draft,
                                  voice_out: {
                                    ...draft.voice_out,
                                    fish_tts_emotion: item.tag,
                                  },
                                })
                              }
                              className={`rounded border px-2 py-0.5 text-[11px] transition ${
                                (draft.voice_out.fish_tts_emotion || '') === item.tag
                                  ? 'border-emerald-400/60 bg-emerald-500/20 text-emerald-200 font-semibold'
                                  : 'border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-500'
                              }`}
                            >
                              {item.label}
                            </button>
                          ))}
                          <input
                            type="text"
                            value={draft.voice_out.fish_tts_emotion || ''}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  fish_tts_emotion: e.target.value,
                                },
                              })
                            }
                            placeholder="或手动输入标签如 [serious]"
                            className="flex-1 min-w-[160px] rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-100 font-mono text-[11px] focus:border-emerald-400 focus:outline-none"
                          />
                        </div>
                      </div>

                      {/* 韵律与采样精调：语速 / 音量 / Temperature / Top-P */}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-300 mb-1">
                            <span>语速 (prosody.speed)</span>
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-emerald-300">
                              {curSpeed.toFixed(2)}x
                            </span>
                          </div>
                          <input
                            type="range"
                            min={0.5}
                            max={2.0}
                            step={0.05}
                            value={curSpeed}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  fish_tts_speed: Number(e.target.value),
                                },
                              })
                            }
                            className="w-full accent-emerald-400"
                          />
                        </div>

                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-300 mb-1">
                            <span>音量增益 (prosody.volume)</span>
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-cyan-300">
                              {curVolume > 0 ? `+${curVolume}` : curVolume} dB
                            </span>
                          </div>
                          <input
                            type="range"
                            min={-20}
                            max={20}
                            step={1}
                            value={curVolume}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  fish_tts_volume: Number(e.target.value),
                                },
                              })
                            }
                            className="w-full accent-emerald-400"
                          />
                        </div>

                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-300 mb-1">
                            <span>音色随机度 (temperature · 越低越稳)</span>
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-amber-300">
                              {curTemp.toFixed(2)}
                            </span>
                          </div>
                          <input
                            type="range"
                            min={0}
                            max={1}
                            step={0.05}
                            value={curTemp}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  fish_tts_temperature: Number(e.target.value),
                                },
                              })
                            }
                            className="w-full accent-emerald-400"
                          />
                        </div>

                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-300 mb-1">
                            <span>核采样多样性 (top_p)</span>
                            <span className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-violet-300">
                              {curTopP.toFixed(2)}
                            </span>
                          </div>
                          <input
                            type="range"
                            min={0}
                            max={1}
                            step={0.05}
                            value={curTopP}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  fish_tts_top_p: Number(e.target.value),
                                },
                              })
                            }
                            className="w-full accent-emerald-400"
                          />
                        </div>
                      </div>

                      {/* 延迟模式 / 分段长度 / 码率 / 文本规范化 */}
                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 items-end">
                        <div>
                          <label className="block text-[11px] text-slate-400 mb-1">延迟模式 (latency)</label>
                          <div className="grid grid-cols-2 rounded-md border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
                            <button
                              type="button"
                              onClick={() =>
                                onChange({
                                  ...draft,
                                  voice_out: { ...draft.voice_out, fish_tts_latency: 'balanced' },
                                })
                              }
                              className={`py-1 rounded transition ${
                                curLatency === 'balanced'
                                  ? 'bg-emerald-500/25 text-emerald-200 font-semibold'
                                  : 'text-slate-400 hover:text-slate-200'
                              }`}
                            >
                              低延迟 (推荐)
                            </button>
                            <button
                              type="button"
                              onClick={() =>
                                onChange({
                                  ...draft,
                                  voice_out: { ...draft.voice_out, fish_tts_latency: 'normal' },
                                })
                              }
                              className={`py-1 rounded transition ${
                                curLatency === 'normal'
                                  ? 'bg-slate-700 text-slate-100 font-semibold'
                                  : 'text-slate-400 hover:text-slate-200'
                              }`}
                            >
                              标准质量
                            </button>
                          </div>
                        </div>

                        <div>
                          <div className="flex items-center justify-between text-[11px] text-slate-400 mb-1">
                            <span>分段长度 (chunk_length)</span>
                            <span className="font-mono text-slate-200">{curChunkLen}</span>
                          </div>
                          <input
                            type="range"
                            min={100}
                            max={300}
                            step={20}
                            value={curChunkLen}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                voice_out: {
                                  ...draft.voice_out,
                                  fish_tts_chunk_length: Number(e.target.value),
                                },
                              })
                            }
                            className="w-full accent-emerald-400"
                          />
                        </div>

                        <div>
                          <label className="block text-[11px] text-slate-400 mb-1">MP3 码率 (kbps)</label>
                          <div className="grid grid-cols-3 rounded-md border border-slate-700 bg-slate-900 p-0.5 text-[11px]">
                            {([64, 128, 192] as const).map((br) => (
                              <button
                                key={br}
                                type="button"
                                onClick={() =>
                                  onChange({
                                    ...draft,
                                    voice_out: { ...draft.voice_out, fish_tts_mp3_bitrate: br },
                                  })
                                }
                                className={`py-1 rounded font-mono transition ${
                                  curBitrate === br
                                    ? 'bg-emerald-500/25 text-emerald-200 font-semibold'
                                    : 'text-slate-400 hover:text-slate-200'
                                }`}
                              >
                                {br}
                              </button>
                            ))}
                          </div>
                        </div>
                      </div>

                      <label className="flex items-center gap-2 text-[11px] text-slate-300 cursor-pointer select-none">
                        <input
                          type="checkbox"
                          checked={curNormalize}
                          onChange={(e) =>
                            onChange({
                              ...draft,
                              voice_out: {
                                ...draft.voice_out,
                                fish_tts_normalize: e.target.checked,
                              },
                            })
                          }
                          className="accent-emerald-400"
                        />
                        <span>启用文本规范化 (normalize)：自动将数字、单位、缩写转换为自然口语读法</span>
                      </label>

                      <div className="flex items-center justify-between gap-2 pt-1">
                        <button
                          type="button"
                          onClick={() =>
                            onChange({
                              ...draft,
                              voice_out: {
                                ...draft.voice_out,
                                fish_tts_model: 's3-pro-free',
                                fish_tts_reference_id: '',
                                fish_tts_reference_id_ru: '',
                                fish_tts_emotion: '',
                                fish_tts_speed: 1.0,
                                fish_tts_volume: 0,
                                fish_tts_temperature: 0.7,
                                fish_tts_top_p: 0.7,
                                fish_tts_latency: 'balanced',
                                fish_tts_chunk_length: 200,
                                fish_tts_normalize: true,
                                fish_tts_mp3_bitrate: 128,
                              },
                            })
                          }
                          className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-[11px] text-slate-300 hover:border-slate-500 hover:text-slate-100 transition"
                        >
                          <RotateCcw className="h-3.5 w-3.5" />
                          重置参数
                        </button>

                        <button
                          type="button"
                          onClick={onTestTts}
                          disabled={testingTts}
                          className="inline-flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-3.5 py-1.5 font-semibold text-emerald-200 hover:bg-emerald-500/25 shrink-0"
                        >
                          {testingTts ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <Play className="h-3.5 w-3.5" />
                          )}
                          试听效果
                        </button>
                      </div>
                    </div>
                  );
                })()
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
                            voice_out: {
                              ...draft.voice_out,
                              tts_rate: `${n >= 0 ? '+' : ''}${n}%`,
                            },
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
                <strong>DeepSeek 官方 TTS</strong>（折后 ¥1.50/万字符）、{' '}
                <strong>火山豆包语音 TTS</strong>（2.0 超拟真/声音复刻，支持自定义 `S_` 音色）或{' '}
                <strong>Fish Audio TTS</strong>（活动模型 <code className="text-emerald-300">s3-pro-free</code> 限时免费一个月）均可确保双麦人声完全一致。
              </p>
            </div>
          </div>
        )}
      </div>

      {/* Missing API Key Interceptor Dialog */}
      {missingKeyPrompt && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/70 backdrop-blur-sm p-4"
          onClick={() => setMissingKeyPrompt(null)}
        >
          <div
            className="w-full max-w-md rounded-xl border border-amber-500/45 bg-slate-900 shadow-2xl overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-2 px-4 py-3 border-b border-slate-800 bg-amber-500/10">
              <div className="flex items-center gap-2 text-amber-200 font-bold text-sm">
                <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0" />
                <span>尚未配齐所需 API Key，无法启用该方案</span>
              </div>
              <button
                type="button"
                onClick={() => setMissingKeyPrompt(null)}
                className="p-1 rounded text-slate-400 hover:bg-slate-800 hover:text-slate-100"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="p-4 space-y-3 text-xs text-slate-300">
              <p className="leading-relaxed">
                方案 <strong className="text-slate-100">「{missingKeyPrompt.title}」</strong> 还差{' '}
                <strong className="text-amber-300">
                  {missingKeyPrompt.missingProviders.length} 家
                </strong>{' '}
                厂商未填写 API Key，配置完成后即可一键切换：
              </p>

              <div className="space-y-1.5">
                {missingKeyPrompt.missingProviders.map((pid) => {
                  const meta = presets[pid];
                  return (
                    <div
                      key={pid}
                      className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2"
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <Lock className="h-3.5 w-3.5 text-amber-300 shrink-0" />
                        <span className="font-semibold text-amber-100 truncate">
                          {meta?.name || pid}
                        </span>
                      </div>
                      <span className="text-[10px] text-amber-200/80 shrink-0">未填写 Key</span>
                    </div>
                  );
                })}
              </div>

              <p className="text-[11px] text-slate-400">
                点击下方按钮跳转后将高亮标注待填写厂商，填完 Key 即可切回本页一键启用。
              </p>
            </div>

            <div className="flex items-center justify-end gap-2 px-4 py-3 border-t border-slate-800 bg-slate-950/60">
              <button
                type="button"
                onClick={() => setMissingKeyPrompt(null)}
                className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800 transition"
              >
                知道了
              </button>
              <button
                type="button"
                onClick={() => {
                  setHighlightedProviders(missingKeyPrompt.missingProviders);
                  setMissingKeyPrompt(null);
                  onSubTabChange('keys');
                }}
                className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-3.5 py-1.5 text-xs font-bold text-slate-950 hover:bg-amber-400 transition"
              >
                <span>去 API Key 管理填写</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
