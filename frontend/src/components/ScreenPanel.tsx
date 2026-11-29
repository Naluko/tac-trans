import { memo, useEffect, useRef, useState } from 'react';
import {
  Camera,
  Copy,
  Crop,
  Eye,
  EyeOff,
  Image as ImageIcon,
  Languages,
  Loader2,
  Plus,
  Trash2,
  Zap,
} from 'lucide-react';
import { api } from '../api';
import type { AppConfig, OcrItem } from '../types';
import { formatHotkey } from '../utils/hotkey';

const SPEAKER_COLORS = [
  'text-cyan-300',
  'text-emerald-300',
  'text-amber-300',
  'text-violet-300',
  'text-sky-300',
  'text-rose-300',
];

function getSpeakerColor(name: string): string {
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = (hash * 31 + name.charCodeAt(i)) | 0;
  }
  return SPEAKER_COLORS[Math.abs(hash) % SPEAKER_COLORS.length];
}

function detectOrigLangTag(orig: string): { label: string; cls: string } | null {
  if (!orig) return null;
  const hasRu = /[\u0400-\u04ff]/.test(orig);
  const hasEn = /[A-Za-z]{2,}/.test(orig);
  if (hasRu && hasEn) {
    return {
      label: 'EN+RU',
      cls: 'border-violet-500/35 bg-violet-500/15 text-violet-300',
    };
  }
  if (hasRu) {
    return {
      label: 'RU',
      cls: 'border-rose-500/35 bg-rose-500/15 text-rose-300',
    };
  }
  if (hasEn) {
    return {
      label: 'EN',
      cls: 'border-cyan-500/30 bg-cyan-500/10 text-cyan-300',
    };
  }
  return null;
}

interface Props {
  config: AppConfig;
  items: OcrItem[];
  monitoring: boolean;
  scanning: boolean;
  onConfigChange: (cfg: AppConfig) => void;
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', msg: string) => void;
}

export const ScreenPanel = memo(function ScreenPanel({
  config,
  items,
  monitoring,
  scanning,
  onConfigChange,
  onNotify,
}: Props) {
  const [busyAction, setBusyAction] = useState(false);
  const [showPreviews, setShowPreviews] = useState(false);
  const [showOriginals, setShowOriginals] = useState(true);
  const feedEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [items.length]);

  const regions = config.screen_ocr.regions;
  const activeRegionId = config.screen_ocr.active_region_id ?? regions[0]?.id ?? '';
  const latestLatency = items.length > 0 ? items[items.length - 1].latency_ms : null;

  const handleSelectRegion = async () => {
    setBusyAction(true);
    try {
      const defaultName = `聊天框 ${regions.length + 1}`;
      const res = await api.selectRegion(defaultName);
      if (res.cancelled) {
        onNotify('info', '已取消框选区域');
      } else {
        if (res.config) {
          onConfigChange(res.config);
        } else {
          const boot = await api.bootstrap();
          onConfigChange(boot.config);
        }
        onNotify('success', '已保存游戏聊天框坐标，可以点击「开启自动监控」了！');
      }
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setBusyAction(false);
    }
  };

  const handleDeleteRegion = async () => {
    if (!activeRegionId) return;
    try {
      const res = await api.deleteRegion(activeRegionId);
      onConfigChange(res.config);
      onNotify('info', '已删除该选区');
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleRegionSwitch = async (id: string) => {
    try {
      const res = await api.updateConfig({ screen_ocr: { active_region_id: id } });
      onConfigChange(res.config);
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleEngineSwitch = async (engine: 'local_ocr' | 'vlm') => {
    try {
      const res = await api.updateConfig({ screen_ocr: { ocr_engine: engine } });
      onConfigChange(res.config);
      onNotify(
        'info',
        engine === 'local_ocr'
          ? '已切换为「本地前置 OCR」：请求模型前先在本地去重，无新消息 0 费用'
          : '已切换为「云端视觉 VLM」：直接把截图发给视觉大模型识别翻译'
      );
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleToggleMonitor = async () => {
    setBusyAction(true);
    try {
      if (monitoring) {
        await api.stopOcrMonitor();
      } else {
        await api.startOcrMonitor();
        onNotify('success', '已开启聊天框自动监控（仅画面变化时调 API）');
      }
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setBusyAction(false);
    }
  };

  const handleSnip = async () => {
    setBusyAction(true);
    try {
      const res = await api.snipTranslate();
      if (res.cancelled) {
        onNotify('info', '已取消即时框选');
      } else if (res.empty) {
        onNotify('info', '未在框选区域识别到外语内容（英/俄），请确认选区包含清晰文字');
      }
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setBusyAction(false);
    }
  };

  const handleScanNow = async () => {
    setBusyAction(true);
    try {
      const res = await api.scanActiveRegion();
      if (res.empty) {
        onNotify('info', '当前聊天框区域未检测到新的外语内容（英/俄）');
      }
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setBusyAction(false);
    }
  };

  const handleCopyLine = async (text: string) => {
    try {
      await api.copyText(text);
      onNotify('success', `已复制: ${text}`);
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  return (
    <section className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/80 shadow-lg overflow-hidden min-h-0">
      {/* Header */}
      <div className="flex items-center justify-between gap-2 px-3.5 py-2.5 border-b border-slate-800 bg-slate-900/95 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-md bg-cyan-500/15 text-cyan-400 text-xs font-bold border border-cyan-500/30">
            P1
          </span>
          <h2 className="text-sm font-semibold text-slate-100 truncate">
            游戏画面 / 聊天框 OCR 翻译
          </h2>
          {monitoring && (
            <span className="inline-flex items-center gap-1 rounded-full bg-cyan-500/15 px-2 py-0.5 text-[11px] font-medium text-cyan-300 border border-cyan-500/30">
              <span className="h-1.5 w-1.5 rounded-full bg-cyan-400 animate-pulse" />
              自动监控中
            </span>
          )}
          {scanning && (
            <Loader2 className="h-3.5 w-3.5 text-cyan-400 animate-spin shrink-0" />
          )}
          {latestLatency !== null && (
            <span className="hidden sm:inline font-mono text-[10px] text-slate-500 shrink-0">
              {latestLatency}ms
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <div className="flex rounded-md border border-slate-800 bg-slate-950 p-0.5 text-[10px]">
            <button
              type="button"
              onClick={() => handleEngineSwitch('local_ocr')}
              title="请求模型前先用本地 CPU OCR 提取英/俄文字并去重：无新消息 0 API 费用，有新消息仅传纯文本（极快极省）"
              className={`px-1.5 py-0.5 rounded transition ${
                config.screen_ocr.ocr_engine === 'local_ocr'
                  ? 'bg-emerald-500/20 text-emerald-300 font-semibold'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              本地去重
            </button>
            <button
              type="button"
              onClick={() => handleEngineSwitch('vlm')}
              title="直接把截图发给云端视觉大模型识图翻译（适合特殊艺术字或复杂图标界面）"
              className={`px-1.5 py-0.5 rounded transition ${
                config.screen_ocr.ocr_engine === 'vlm'
                  ? 'bg-cyan-500/20 text-cyan-300 font-semibold'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              云端识图
            </button>
          </div>
          <button
            onClick={() => setShowOriginals((v) => !v)}
            title={showOriginals ? '隐藏原文（仅显示纯中文聊天流）' : '显示英/俄原文'}
            className={`p-1.5 rounded-md border text-xs transition ${
              showOriginals
                ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300'
                : 'border-slate-700/70 bg-slate-800/70 text-slate-400 hover:text-slate-200'
            }`}
          >
            <Languages className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={() => setShowPreviews((v) => !v)}
            title="显示/隐藏截图缩略图"
            className={`p-1.5 rounded-md border text-xs transition ${
              showPreviews
                ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300'
                : 'border-slate-700/70 bg-slate-800/70 text-slate-400 hover:text-slate-200'
            }`}
          >
            <ImageIcon className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={async () => {
              try {
                await api.clearHistory('ocr');
              } catch (e) {
                onNotify('error', (e as Error).message);
              }
            }}
            title="清空画面翻译记录"
            className="p-1.5 rounded-md border border-slate-700/70 bg-slate-800/70 text-slate-400 hover:text-rose-300 transition"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Controls */}
      <div className="flex flex-wrap items-center gap-2 px-3.5 py-2 border-b border-slate-800/70 bg-slate-950/40 shrink-0">
        <div className="flex items-center gap-1 flex-1 min-w-[170px]">
          <select
            value={activeRegionId}
            onChange={(e) => handleRegionSwitch(e.target.value)}
            disabled={regions.length === 0}
            className="flex-1 min-w-0 rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
          >
            {regions.length === 0 ? (
              <option value="">尚未框选聊天框区域</option>
            ) : (
              regions.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name} ({r.width}×{r.height})
                </option>
              ))
            )}
          </select>
          <button
            onClick={handleSelectRegion}
            disabled={busyAction}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2 py-1 text-xs font-medium text-slate-200 hover:border-cyan-500/50 hover:text-cyan-300 transition shrink-0"
            title="在主屏框选并保存聊天框坐标"
          >
            <Plus className="h-3.5 w-3.5" />
            框选聊天框
          </button>
          {activeRegionId && (
            <button
              onClick={handleDeleteRegion}
              title="删除当前选区"
              className="p-1 rounded-md border border-slate-700/70 bg-slate-800/60 text-slate-400 hover:text-rose-300 transition"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <button
            onClick={handleToggleMonitor}
            disabled={busyAction || regions.length === 0}
            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-semibold transition disabled:opacity-40 ${
              monitoring
                ? 'bg-rose-500/20 text-rose-300 border border-rose-500/40 hover:bg-rose-500/30'
                : 'bg-cyan-500 text-slate-950 hover:bg-cyan-400'
            }`}
          >
            {monitoring ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
            {monitoring ? '停止监控' : '自动监控'}
          </button>

          <button
            onClick={handleScanNow}
            disabled={busyAction || regions.length === 0}
            title={`单次扫描并翻译已保存的聊天框区域（全局快捷键：${formatHotkey(config.hotkeys.ocr_rescan)}）`}
            className="inline-flex items-center gap-1 rounded-md border border-sky-500/45 bg-sky-500/15 px-2.5 py-1 text-xs font-medium text-sky-200 hover:bg-sky-500/25 disabled:opacity-40 transition"
          >
            <Zap className={`h-3.5 w-3.5 ${scanning ? 'animate-pulse' : ''}`} />
            单次翻译 ({formatHotkey(config.hotkeys.ocr_rescan)})
          </button>

          <button
            onClick={handleSnip}
            disabled={busyAction}
            title={`随时框选屏幕任意英/俄外语区域翻译（全局快捷键：${formatHotkey(config.hotkeys.ocr_snip)}）`}
            className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-xs font-medium text-amber-200 hover:bg-amber-500/25 transition"
          >
            <Crop className="h-3.5 w-3.5" />
            即时框选 ({formatHotkey(config.hotkeys.ocr_snip)})
          </button>
        </div>
      </div>

      {/* Game Chat-Box Style Feed */}
      <div className="flex-1 overflow-y-auto p-2.5 min-h-0">
        {items.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center px-6 py-4 text-slate-400">
            <Camera className="h-8 w-8 text-slate-600 mb-2" />
            <p className="text-sm font-medium text-slate-300">暂无画面翻译记录</p>
            <p className="text-xs text-slate-500 mt-1 leading-relaxed max-w-sm">
              先点 <span className="text-cyan-300">「框选聊天框」</span> 锁定区域，之后可随时按{' '}
              <kbd className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-sky-300 border border-slate-700">
                {formatHotkey(config.hotkeys.ocr_rescan)}
              </kbd>{' '}
              单次翻译聊天框、开启自动监控（智能去重），或按{' '}
              <kbd className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-amber-300 border border-slate-700">
                {formatHotkey(config.hotkeys.ocr_snip)}
              </kbd>{' '}
              框选任意英/俄外语界面翻译。
            </p>
          </div>
        ) : (
          <div className="rounded-lg border border-slate-800/80 bg-slate-950/85 px-2.5 py-2 space-y-0.5">
            {items.map((item) => {
              const shortTs = item.ts.slice(0, 5);
              return (
                <div key={item.id} className="space-y-0.5">
                  {item.mode === 'snip' && (
                    <div className="flex items-center gap-2 py-1 text-[10px] text-amber-300/80">
                      <div className="flex-1 h-px bg-amber-500/20" />
                      <span className="shrink-0 font-medium">
                        {item.label} · {shortTs} · {item.latency_ms}ms
                      </span>
                      <div className="flex-1 h-px bg-amber-500/20" />
                    </div>
                  )}

                  {showPreviews && item.preview && (
                    <div className="py-1 pl-1">
                      <img
                        src={item.preview}
                        alt="capture preview"
                        className="max-h-24 rounded border border-slate-800 object-contain bg-black"
                      />
                    </div>
                  )}

                  {item.entries.map((entry, idx) => {
                    const origText = (entry.orig || entry.en || '').trim();
                    const langTag = detectOrigLangTag(origText);
                    return (
                      <div
                        key={`${item.id}-${idx}`}
                        className="group flex items-start justify-between gap-2 rounded px-1.5 py-1 hover:bg-slate-800/45 transition-colors"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-baseline gap-1.5 flex-wrap leading-snug">
                            <span className="font-mono text-[10px] text-slate-500 shrink-0 select-none">
                              {shortTs}
                            </span>
                            {langTag && (
                              <span
                                className={`inline-block rounded border px-1 py-0 text-[9px] font-semibold leading-tight shrink-0 ${langTag.cls}`}
                              >
                                {langTag.label}
                              </span>
                            )}
                            {entry.speaker && (
                              <span
                                className={`text-[13px] font-bold shrink-0 ${getSpeakerColor(
                                  entry.speaker
                                )}`}
                              >
                                [{entry.speaker}]
                              </span>
                            )}
                            <span className="text-[14px] font-medium text-slate-100 break-words">
                              {entry.zh}
                            </span>
                          </div>
                          {showOriginals && origText && (
                            <div className="pl-[36px] text-[11px] text-slate-400/90 leading-snug break-words mt-0.5">
                              {origText}
                            </div>
                          )}
                        </div>
                        <button
                          type="button"
                          onClick={() => handleCopyLine(entry.zh || origText)}
                          title="复制译文"
                          className="opacity-0 group-hover:opacity-100 p-1 rounded text-slate-400 hover:text-cyan-300 hover:bg-slate-800 transition shrink-0"
                        >
                          <Copy className="h-3 w-3" />
                        </button>
                      </div>
                    );
                  })}
                </div>
              );
            })}
            <div ref={feedEndRef} />
          </div>
        )}
      </div>
    </section>
  );
});
