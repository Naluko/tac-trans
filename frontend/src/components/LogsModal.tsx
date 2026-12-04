import { useMemo, useState } from 'react';
import { useAutoScroll } from '../hooks/useAutoScroll';
import { Copy, FolderOpen, ScrollText, Search, Trash2, X } from 'lucide-react';
import { api } from '../api';
import type { LogEntry } from '../types';

interface Props {
  open: boolean;
  logs: LogEntry[];
  onClose: () => void;
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', msg: string) => void;
}

export function LogsModal({ open, logs, onClose, onNotify }: Props) {
  const [levelFilter, setLevelFilter] = useState<'all' | 'warn_err' | 'error'>('all');
  const [moduleFilter, setModuleFilter] = useState<string>('全部');
  const [query, setQuery] = useState('');

  const modules = useMemo(
    () => ['全部', ...Array.from(new Set(logs.map((l) => l.module)))],
    [logs]
  );
  const effectiveModule = modules.includes(moduleFilter) ? moduleFilter : '全部';

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return logs.filter((l) => {
      if (levelFilter === 'error' && l.level !== 'error') return false;
      if (levelFilter === 'warn_err' && l.level === 'info') return false;
      if (effectiveModule !== '全部' && l.module !== effectiveModule) return false;
      if (q) {
        const hay = `${l.module} ${l.message} ${l.detail || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [logs, levelFilter, effectiveModule, query]);

  const feedScroll = useAutoScroll(filtered[filtered.length - 1]?.id ?? '', open);

  if (!open) return null;

  const handleCopyAll = async () => {
    const text = filtered
      .map(
        (l) =>
          `[${l.ts}] [${l.level.toUpperCase()}] [${l.module}] ${l.message}${l.detail ? ` :: ${l.detail}` : ''}`
      )
      .join('\n');
    try {
      await api.copyText(text || '(无日志)');
      onNotify('success', `已复制 ${filtered.length} 条日志到剪贴板`);
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleClear = async () => {
    try {
      await api.clearLogs();
      setModuleFilter('全部');
      onNotify('info', '日志已清空');
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  const handleOpenFolder = async () => {
    try {
      await api.openLogsFolder();
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4">
      <div className="flex flex-col w-full max-w-4xl h-[82vh] rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between px-4 py-3 border-b border-slate-800 bg-slate-950/70">
          <div className="flex items-center gap-2">
            <ScrollText className="h-4 w-4 text-cyan-400" />
            <h3 className="text-sm font-bold text-slate-100">实时运行日志</h3>
            <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[11px] font-mono text-slate-400">
              {filtered.length} / {logs.length}
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              onClick={handleOpenFolder}
              title="打开本地滚动日志目录 (data/logs)"
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-200 hover:border-emerald-500/50 hover:text-emerald-200"
            >
              <FolderOpen className="h-3.5 w-3.5" />
              日志目录
            </button>
            <button
              onClick={handleCopyAll}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-200 hover:border-cyan-500/50 hover:text-cyan-200"
            >
              <Copy className="h-3.5 w-3.5" />
              复制日志
            </button>
            <button
              onClick={handleClear}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-300 hover:border-rose-500/40 hover:text-rose-300"
            >
              <Trash2 className="h-3.5 w-3.5" />
              清空
            </button>
            <button
              onClick={onClose}
              className="p-1 rounded-md text-slate-400 hover:bg-slate-800 hover:text-slate-100"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        {/* Filters */}
        <div className="flex flex-wrap items-center gap-2 px-4 py-2 border-b border-slate-800 bg-slate-950/40 text-xs">
          <div className="flex rounded-md border border-slate-800 bg-slate-950 p-0.5 text-[11px]">
            {(
              [
                ['all', '全部级别'],
                ['warn_err', '警告+错误'],
                ['error', '仅错误'],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                onClick={() => setLevelFilter(k)}
                className={`px-2 py-0.5 rounded transition ${
                  levelFilter === k
                    ? 'bg-cyan-500/20 text-cyan-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap gap-1">
            {modules.map((m) => (
              <button
                key={m}
                onClick={() => setModuleFilter(m)}
                className={`rounded px-2 py-0.5 text-[11px] border transition ${
                  effectiveModule === m
                    ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200 font-medium'
                    : 'border-slate-800 bg-slate-900 text-slate-400 hover:text-slate-200'
                }`}
              >
                {m}
              </button>
            ))}
          </div>

          <div className="relative flex-1 min-w-[160px] ml-auto">
            <Search className="h-3.5 w-3.5 text-slate-500 absolute left-2.5 top-2" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索关键词..."
              className="w-full rounded-md border border-slate-700 bg-slate-950 pl-8 pr-2.5 py-1 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
            />
          </div>
        </div>

        {/* Log stream */}
        <div {...feedScroll} className="flex-1 overflow-y-auto p-3 font-mono text-xs space-y-1 bg-slate-950/80">
          {filtered.length === 0 ? (
            <div className="h-full flex items-center justify-center text-slate-500">
              暂无匹配的日志记录
            </div>
          ) : (
            filtered.map((entry) => (
              <div
                key={entry.id}
                className={`rounded px-2.5 py-1.5 border leading-relaxed ${
                  entry.level === 'error'
                    ? 'border-rose-500/30 bg-rose-950/35 text-rose-200'
                    : entry.level === 'warn'
                      ? 'border-amber-500/30 bg-amber-950/25 text-amber-200'
                      : 'border-slate-800/70 bg-slate-900/60 text-slate-200'
                }`}
              >
                <div className="flex items-start gap-2">
                  <span className="text-slate-500 shrink-0">{entry.ts}</span>
                  <span
                    className={`rounded px-1.5 py-0.2 text-[10px] font-bold uppercase shrink-0 ${
                      entry.level === 'error'
                        ? 'bg-rose-500/25 text-rose-300'
                        : entry.level === 'warn'
                          ? 'bg-amber-500/25 text-amber-300'
                          : 'bg-cyan-500/15 text-cyan-300'
                    }`}
                  >
                    {entry.level}
                  </span>
                  <span className="text-emerald-300 shrink-0">[{entry.module}]</span>
                  <span className="break-all">{entry.message}</span>
                </div>
                {entry.detail && (
                  <div className="mt-1 pl-[84px] text-[11px] text-slate-400 break-all">
                    {entry.detail}
                  </div>
                )}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
