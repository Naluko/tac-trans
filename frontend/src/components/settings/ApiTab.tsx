import { useState } from 'react';
import { CheckCircle2, Eye, EyeOff, Loader2, Lock } from 'lucide-react';
import type { AppConfig, ProviderPreset } from '../../types';

interface Props {
  draft: AppConfig;
  presets: Record<string, ProviderPreset>;
  testing: boolean;
  onChange: (next: AppConfig) => void;
  onApplyPreset: (key: string) => void;
  onTestApi: () => void;
}

const OVERRIDE_MODULES = [
  ['vlm_override', '独立配置：视觉 OCR 翻译 (P1)'],
  ['stt_override', '独立配置：语音识别 STT (P2 / P3)'],
  ['llm_override', '独立配置：文本翻译 LLM (P4)'],
] as const;

export function ApiTab({
  draft,
  presets,
  testing,
  onChange,
  onApplyPreset,
  onTestApi,
}: Props) {
  const [showKey, setShowKey] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(
    draft.api.vlm_override.enabled ||
    draft.api.stt_override.enabled ||
    draft.api.llm_override.enabled
  );

  return (
    <>
      <div>
        <label className="block text-slate-300 font-semibold mb-2">
          一键选择国内直连厂商预设
        </label>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
          {Object.entries(presets).map(([key, p]) => (
            <button
              key={key}
              onClick={() => onApplyPreset(key)}
              className={`text-left rounded-lg border p-2.5 transition ${draft.api.preset === key
                  ? 'border-cyan-400 bg-cyan-500/10'
                  : 'border-slate-800 bg-slate-950/60 hover:border-slate-600'
                }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-100">{p.name}</span>
                <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-cyan-300">
                  {p.badge}
                </span>
              </div>
              <p className="text-[11px] text-slate-400 mt-1 leading-snug">{p.description}</p>
            </button>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div className="sm:col-span-2">
          <div className="flex items-center justify-between mb-1">
            <label className="text-slate-300 font-medium">
              API Key（保存在本机 <code className="text-slate-400">data/config.json</code>）
            </label>
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-emerald-300">
              <Lock className="h-3 w-3" />
              Windows DPAPI 本地加密存储
            </span>
          </div>
          <div className="flex gap-2">
            <div className="relative flex-1">
              <input
                type={showKey ? 'text' : 'password'}
                value={draft.api.api_key}
                onChange={(e) =>
                  onChange({ ...draft, api: { ...draft.api, api_key: e.target.value } })
                }
                placeholder="粘贴你的 sk-xxxx API Key"
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 pr-9 text-slate-100 font-mono focus:border-cyan-500 focus:outline-none"
              />
              <button
                type="button"
                onClick={() => setShowKey((v) => !v)}
                className="absolute right-2.5 top-2 text-slate-400 hover:text-slate-200"
              >
                {showKey ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
            <button
              type="button"
              onClick={onTestApi}
              disabled={testing || !draft.api.api_key.trim()}
              className="inline-flex items-center gap-1.5 rounded-md border border-cyan-500/40 bg-cyan-500/15 px-3 py-2 font-semibold text-cyan-200 hover:bg-cyan-500/25 disabled:opacity-40"
            >
              {testing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <CheckCircle2 className="h-3.5 w-3.5" />
              )}
              测试连通
            </button>
          </div>
          {draft.api.api_key.includes('****') && (
            <p className="mt-1 text-[11px] text-emerald-400/80">
              已安全脱敏显示当前密钥；不修改此栏将保留原有加密 Key，如需更换请直接粘贴新 Key。
            </p>
          )}
        </div>

        <div className="sm:col-span-2">
          <label className="block text-slate-400 mb-1">Base URL (OpenAI 兼容地址)</label>
          <input
            type="text"
            value={draft.api.base_url}
            onChange={(e) =>
              onChange({ ...draft, api: { ...draft.api, base_url: e.target.value } })
            }
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200 font-mono focus:border-cyan-500 focus:outline-none"
          />
        </div>

        <div>
          <label className="block text-slate-400 mb-1">视觉 OCR 翻译模型 (P1)</label>
          <input
            type="text"
            value={draft.api.vlm_model}
            onChange={(e) =>
              onChange({ ...draft, api: { ...draft.api, vlm_model: e.target.value } })
            }
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200 font-mono"
          />
        </div>

        <div>
          <label className="block text-slate-400 mb-1">高速文本翻译模型 (P4 / 字幕润色)</label>
          <input
            type="text"
            value={draft.api.llm_model}
            onChange={(e) =>
              onChange({ ...draft, api: { ...draft.api, llm_model: e.target.value } })
            }
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200 font-mono"
          />
        </div>

        <div>
          <label className="block text-slate-400 mb-1">语音识别接口协议 (P2 / P3)</label>
          <select
            value={draft.api.stt_mode}
            onChange={(e) =>
              onChange({
                ...draft,
                api: {
                  ...draft.api,
                  stt_mode: e.target.value as 'deepseek_asr' | 'chat_audio' | 'transcriptions',
                },
              })
            }
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200"
          >
            <option value="deepseek_asr">DeepSeek 官方语音识别（推荐：/tools/asr，一个 Key 全通）</option>
            <option value="chat_audio">多模态直听一步翻译（推荐百炼 qwen-omni-turbo）</option>
            <option value="transcriptions">标准 /audio/transcriptions（推荐硅基流动 SenseVoiceSmall）</option>
          </select>
        </div>

        <div>
          <label className="block text-slate-400 mb-1">语音识别模型名</label>
          <input
            type="text"
            value={draft.api.stt_model}
            onChange={(e) =>
              onChange({ ...draft, api: { ...draft.api, stt_model: e.target.value } })
            }
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-200 font-mono"
          />
        </div>
      </div>

      {/* Advanced Per-Module Overrides */}
      <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
        <button
          type="button"
          onClick={() => setShowAdvanced((v) => !v)}
          className="text-cyan-300 font-medium hover:underline"
        >
          {showAdvanced
            ? '▼ 收起高级混搭设置'
            : '▶ 高级：不同模块混搭不同厂商 API（如 硅基流动语音 + DeepSeek 翻译）'}
        </button>
        {showAdvanced && (
          <div className="mt-3 space-y-3">
            {OVERRIDE_MODULES.map(([field, title]) => {
              const ov = draft.api[field];
              return (
                <div
                  key={field}
                  className="rounded border border-slate-800 bg-slate-900/70 p-2.5 space-y-2"
                >
                  <label className="flex items-center gap-2 font-medium text-slate-200">
                    <input
                      type="checkbox"
                      checked={ov.enabled}
                      onChange={(e) =>
                        onChange({
                          ...draft,
                          api: {
                            ...draft.api,
                            [field]: { ...ov, enabled: e.target.checked },
                          },
                        })
                      }
                    />
                    {title}
                  </label>
                  {ov.enabled && (
                    <div className="space-y-2">
                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                        <input
                          placeholder="Base URL"
                          value={ov.base_url}
                          onChange={(e) =>
                            onChange({
                              ...draft,
                              api: {
                                ...draft.api,
                                [field]: { ...ov, base_url: e.target.value },
                              },
                            })
                          }
                          className="rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-slate-200"
                        />
                        <input
                          type="password"
                          placeholder="独立 API Key"
                          value={ov.api_key}
                          onChange={(e) =>
                            onChange({
                              ...draft,
                              api: {
                                ...draft.api,
                                [field]: { ...ov, api_key: e.target.value },
                              },
                            })
                          }
                          className="rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-slate-200"
                        />
                        <input
                          placeholder="模型名称"
                          value={ov.model}
                          onChange={(e) =>
                            onChange({
                              ...draft,
                              api: {
                                ...draft.api,
                                [field]: { ...ov, model: e.target.value },
                              },
                            })
                          }
                          className="rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-slate-200"
                        />
                      </div>
                      {field === 'stt_override' && (
                        <div className="flex items-center gap-2">
                          <span className="text-[11px] text-slate-400 shrink-0">
                            独立语音协议:
                          </span>
                          <select
                            value={ov.stt_mode || ''}
                            onChange={(e) =>
                              onChange({
                                ...draft,
                                api: {
                                  ...draft.api,
                                  stt_override: {
                                    ...ov,
                                    stt_mode: e.target.value as
                                      | ''
                                      | 'deepseek_asr'
                                      | 'chat_audio'
                                      | 'transcriptions',
                                  },
                                },
                              })
                            }
                            className="flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                          >
                            <option value="">自动（非 DeepSeek 域名默认标准 /audio/transcriptions）</option>
                            <option value="transcriptions">标准 /audio/transcriptions（硅基流动 / OpenAI）</option>
                            <option value="chat_audio">多模态直听一步翻译（阿里云百炼 qwen-omni-turbo）</option>
                            <option value="deepseek_asr">DeepSeek 官方语音识别 (/tools/asr)</option>
                          </select>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </>
  );
}
