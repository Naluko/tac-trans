import { memo, useState } from 'react';
import { ClipboardCheck, Copy, Loader2, Send, Trash2, Volume2 } from 'lucide-react';
import { api } from '../api';
import type { AppConfig, QuickPhrase, QuickTextItem } from '../types';
import { formatHotkey } from '../utils/hotkey';

interface Props {
  config: AppConfig;
  gameQuickPhrases: Record<string, QuickPhrase[]>;
  gameProfileName: string;
  items: QuickTextItem[];
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', msg: string) => void;
}

export const QuickTextPanel = memo(function QuickTextPanel({ config, gameQuickPhrases, gameProfileName, items, onNotify }: Props) {
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [activeCat, setActiveCat] = useState<string>('全部');

  const activePhrases = gameQuickPhrases[config.game_profile] ?? gameQuickPhrases.default ?? [];
  const categories = ['全部', ...Array.from(new Set(activePhrases.map((p) => p.category)))];
  const effectiveCat = categories.includes(activeCat) ? activeCat : '全部';
  const filteredPhrases =
    effectiveCat === '全部'
      ? activePhrases
      : activePhrases.filter((p) => p.category === effectiveCat);

  const isRu = config.target_language === 'ru';
  const langLabel = isRu ? '俄语' : '英文';
  const phraseText = (p: QuickPhrase) => (isRu && p.ru ? p.ru : p.en);

  const vo = config.voice_out;
  const pttChannelLabel =
    vo.game_ptt_mode === 'channel_1' && vo.game_ptt_key_1.trim()
      ? `${vo.game_ptt_label_1}(${vo.game_ptt_key_1.trim().toUpperCase()})`
      : vo.game_ptt_mode === 'channel_2' && vo.game_ptt_key_2.trim()
        ? `${vo.game_ptt_label_2}(${vo.game_ptt_key_2.trim().toUpperCase()})`
        : '仅虚拟麦(未代按游戏键)';

  const handleTranslate = async (andSpeak = false) => {
    const text = input.trim();
    if (!text || loading) return;
    setLoading(true);
    try {
      // 「翻并播报」仅翻译并语音播报，不写入剪贴板；「翻并复制」才复制译文。
      const shouldCopy = !andSpeak;
      const res = await api.translateText(text, config.voice_out.speech_style, shouldCopy);
      const out = String(res.translated || '');
      setInput('');
      if (shouldCopy) {
        if (res.copied) onNotify('success', `已复制${langLabel}（游戏内 Ctrl+V 发送）: ${out}`);
        else onNotify('warn', '翻译成功，剪贴板写入失败。可从历史记录重新复制。');
      } else if (out) {
        await api.speakTarget(out, text);
      }
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  const handleClipboard = async () => {
    setLoading(true);
    try {
      await api.translateClipboard();
    } catch (e) {
      onNotify('error', (e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  const handlePhraseCopy = async (p: QuickPhrase) => {
    const out = phraseText(p);
    try {
      await api.copyText(out);
      onNotify('success', `已复制${langLabel}: ${out}`);
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handlePhraseSpeak = async (e: React.MouseEvent, p: QuickPhrase) => {
    e.stopPropagation();
    try {
      await api.speakTarget(phraseText(p), p.zh);
    } catch (err) {
      onNotify('error', (err as Error).message);
    }
  };

  return (
    <section className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/80 shadow-lg overflow-hidden min-h-0">
      {/* Header */}
      <div className="flex items-center justify-between gap-2 px-3.5 py-2 border-b border-slate-800 bg-slate-900/95 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-md bg-amber-500/15 text-amber-300 text-xs font-bold border border-amber-500/30">
            P4
          </span>
          <h2 className="text-sm font-semibold text-slate-100 truncate">
            快捷文字中译{isRu ? '俄' : '英'} &amp; 战术短语墙
          </h2>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <button
            onClick={handleClipboard}
            disabled={loading}
            title={`一键互译剪贴板内容 (${formatHotkey(config.hotkeys.clip_translate)})`}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:border-amber-500/50 hover:text-amber-200 transition"
          >
            <ClipboardCheck className="h-3.5 w-3.5" />
            剪贴板互译 ({formatHotkey(config.hotkeys.clip_translate)})
          </button>
          <button
            onClick={async () => {
              try {
                await api.clearHistory('quick_text');
              } catch (e) {
                onNotify('error', (e as Error).message);
              }
            }}
            title="清空翻译历史"
            className="p-1.5 rounded-md border border-slate-700/70 bg-slate-800/70 text-slate-400 hover:text-rose-300 transition"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Input box */}
      <div className="px-3.5 py-2 border-b border-slate-800/70 bg-slate-950/40 flex items-center gap-2 shrink-0">
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229) {
              e.preventDefault();
              handleTranslate(e.ctrlKey);
            }
          }}
          placeholder={`输入中文按 Enter 翻成地道${langLabel}并自动复制（Ctrl+Enter 仅翻译并语音播报）`}
          className="flex-1 min-w-0 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-amber-500 focus:outline-none"
        />
        <button
          onClick={() => handleTranslate(false)}
          disabled={loading || !input.trim()}
          className="inline-flex items-center gap-1 rounded-md bg-amber-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-amber-400 disabled:opacity-40 transition shrink-0"
        >
          {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
          翻并复制
        </button>
        <button
          onClick={() => handleTranslate(true)}
          disabled={loading || !input.trim()}
          title={`翻译后用${langLabel}语音向队友播报 · 当前目标频道：${pttChannelLabel}`}
          className="inline-flex items-center gap-1 rounded-md border border-violet-500/40 bg-violet-500/15 px-2.5 py-1.5 text-xs font-medium text-violet-200 hover:bg-violet-500/25 disabled:opacity-40 transition shrink-0"
        >
          <Volume2 className="h-3.5 w-3.5" />
          翻并播报
        </button>
      </div>

      {/* Quick Phrases + Recent History */}
      <div className="flex-1 overflow-y-auto p-3 space-y-3 min-h-0">
        {/* Phrase Chips */}
        <div>
          <div className="flex flex-wrap items-center justify-between gap-1.5 mb-2">
            <div className="text-[11px] font-medium text-slate-400">
              <span className="text-amber-300 font-semibold">{gameProfileName}</span> 快捷短语（点词复制 · 点喇叭播报：
              <span className="text-violet-300">{pttChannelLabel}</span>）
            </div>
            <div className="flex flex-wrap gap-1">
              {categories.map((cat) => (
                <button
                  key={cat}
                  onClick={() => setActiveCat(cat)}
                  className={`rounded px-1.5 py-0.5 text-[10px] transition ${
                    effectiveCat === cat
                      ? 'bg-amber-500/25 text-amber-200 font-semibold border border-amber-500/40'
                      : 'bg-slate-800/80 text-slate-400 hover:text-slate-200 border border-slate-700/60'
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {filteredPhrases.map((p) => (
              <div
                key={p.id}
                onClick={() => handlePhraseCopy(p)}
                title={phraseText(p)}
                className="group inline-flex items-center gap-1.5 rounded-md border border-slate-700/80 bg-slate-800/70 hover:border-amber-500/50 hover:bg-slate-800 px-2 py-1 text-xs text-slate-200 cursor-pointer transition"
              >
                <span className="text-[10px] text-amber-400/90">{p.category}</span>
                <span>{p.zh}</span>
                <button
                  onClick={(e) => handlePhraseSpeak(e, p)}
                  title={`语音播报 (${langLabel}): ${phraseText(p)}`}
                  className="text-slate-400 hover:text-violet-300 p-0.5 rounded transition"
                >
                  <Volume2 className="h-3 w-3" />
                </button>
              </div>
            ))}
          </div>
        </div>

        {/* Recent Translations */}
        {items.length > 0 && (
          <div className="space-y-1.5 pt-1 border-t border-slate-800/80">
            <div className="text-[11px] font-medium text-slate-400">最近翻译记录</div>
            {[...items].reverse().map((item) => (
              <div
                key={item.id}
                className="rounded-lg border border-slate-800 bg-slate-950/65 px-2.5 py-2 flex items-center justify-between gap-2"
              >
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-amber-100 truncate">
                    {item.translated}
                  </div>
                  <div className="text-[11px] text-slate-500 truncate">
                    {item.source} · {item.ts} · {item.latency_ms}ms
                    {item.copy_error && <span className="ml-2 text-amber-300">复制失败</span>}
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  {item.direction === 'zh_to_target' && (
                    <button
                      onClick={async () => {
                        try {
                          await api.speakTarget(item.translated, item.source);
                        } catch (e) {
                          onNotify('error', (e as Error).message);
                        }
                      }}
                      title="语音播报"
                      className="p-1 rounded border border-slate-700 bg-slate-800 text-slate-300 hover:text-violet-300"
                    >
                      <Volume2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                  <button
                    onClick={async () => {
                      try {
                        await api.copyText(item.translated);
                        onNotify('success', `已复制: ${item.translated}`);
                      } catch (e) {
                        onNotify('error', (e as Error).message);
                      }
                    }}
                    title="复制译文"
                    className="p-1 rounded border border-slate-700 bg-slate-800 text-slate-300 hover:text-amber-300"
                  >
                    <Copy className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
});
