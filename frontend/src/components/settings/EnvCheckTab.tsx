import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Copy,
  ExternalLink,
  Globe,
  Loader2,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from 'lucide-react';
import { api } from '../../api';
import type { EnvCheckItem, EnvCheckReport } from '../../types';
import type { ModelSubTab } from './ApiTab';

interface Props {
  onNavigate: (tab: 'api' | 'audio' | 'game', subTab?: ModelSubTab) => void;
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', msg: string) => void;
}

function statusMeta(status: EnvCheckItem['status']) {
  if (status === 'ok') {
    return {
      icon: <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0 mt-0.5" />,
      cardCls: 'border-emerald-500/20 bg-slate-950/65',
      badgeCls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
      label: '正常',
    };
  }
  if (status === 'warn') {
    return {
      icon: <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0 mt-0.5" />,
      cardCls: 'border-amber-500/35 bg-amber-500/5',
      badgeCls: 'bg-amber-500/15 text-amber-200 border-amber-500/35',
      label: '注意',
    };
  }
  return {
    icon: <XCircle className="h-4 w-4 text-rose-400 shrink-0 mt-0.5" />,
    cardCls: 'border-rose-500/40 bg-rose-500/10',
    badgeCls: 'bg-rose-500/20 text-rose-200 border-rose-500/40',
    label: '异常',
  };
}

function formatPlainReport(report: EnvCheckReport): string {
  const lines: string[] = [
    `=== TacTrans 环境诊断报告 (${report.checked_at}) ===`,
    `总览: 正常 ${report.summary.ok} / 注意 ${report.summary.warn} / 异常 ${report.summary.error} (共 ${report.summary.total} 项)`,
    `系统: ${report.system.os}`,
    `运行: ${report.system.runtime_mode} | Python ${report.system.python} | ${report.system.auth_mode}`,
    `代理: ${report.system.proxy_summary}`,
    `目录: data=${report.system.data_dir} | logs=${report.system.log_dir}`,
    '',
  ];
  for (const grp of report.groups) {
    lines.push(`[${grp.title}]`);
    for (const item of grp.items) {
      const tag = item.status === 'ok' ? 'OK' : item.status === 'warn' ? 'WARN' : 'ERROR';
      const lat = typeof item.latency_ms === 'number' ? ` (${item.latency_ms}ms)` : '';
      lines.push(`- [${tag}] ${item.name}: ${item.summary}${lat}`);
      if (item.detail) lines.push(`    详情: ${item.detail}`);
      if (item.action_hint) lines.push(`    建议: ${item.action_hint}`);
    }
    lines.push('');
  }
  return lines.join('\n').trim();
}

export function EnvCheckTab({ onNavigate, onNotify }: Props) {
  const [report, setReport] = useState<EnvCheckReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [includeNetwork, setIncludeNetwork] = useState(true);

  const runCheck = useCallback(
    async (withNetwork: boolean) => {
      setLoading(true);
      setError('');
      try {
        const res = await api.envCheck(withNetwork);
        setReport(res);
      } catch (e) {
        const msg = (e as Error).message || '环境检查失败';
        setError(msg);
        onNotify('error', `环境检查失败: ${msg}`);
      } finally {
        setLoading(false);
      }
    },
    [onNotify]
  );

  useEffect(() => {
    void runCheck(true);
  }, [runCheck]);

  const handleCopyReport = async () => {
    if (!report) return;
    try {
      await api.copyText(formatPlainReport(report));
      onNotify('success', '已复制脱敏环境诊断报告到剪贴板');
    } catch (e) {
      onNotify('error', (e as Error).message);
    }
  };

  return (
    <div className="space-y-4">
      {/* 顶部总览与操作栏 */}
      <div className="rounded-lg border border-sky-500/30 bg-sky-500/5 p-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-sky-300 shrink-0" />
            <span className="font-semibold text-sky-200">一键运行环境与连通性自检</span>
            {report && (
              <span className="text-[10px] font-mono text-slate-400">
                检测于 {report.checked_at}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={includeNetwork}
                onChange={(e) => setIncludeNetwork(e.target.checked)}
                className="accent-sky-400"
              />
              <Globe className="h-3 w-3 text-sky-300" />
              含云端网络探测
            </label>
            <button
              type="button"
              onClick={() => void runCheck(includeNetwork)}
              disabled={loading}
              className="inline-flex items-center gap-1 rounded-md border border-sky-500/45 bg-sky-500/20 px-2.5 py-1 text-[11px] font-semibold text-sky-100 hover:bg-sky-500/30 disabled:opacity-50 transition"
            >
              {loading ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              {loading ? '检测中...' : '重新检测'}
            </button>
            <button
              type="button"
              onClick={handleCopyReport}
              disabled={!report || loading}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] text-slate-200 hover:border-cyan-500/50 hover:text-cyan-200 disabled:opacity-40 transition"
            >
              <Copy className="h-3.5 w-3.5" />
              复制诊断报告
            </button>
          </div>
        </div>

        <p className="text-[11px] text-slate-400 leading-relaxed">
          只读检查本地 OCR / VAD / 降噪模型、屏幕捕获、WASAPI 音频与 VB-Cable 虚拟麦，以及云端语音/模型端点 TCP/TLS 连通性与代理分流状态（<strong>不发送任何 API Key、不产生调用费用</strong>）。
        </p>

        {report && (
          <div className="flex flex-wrap items-center gap-2 pt-0.5 text-[11px]">
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-300">
              <CheckCircle2 className="h-3 w-3" />
              正常 {report.summary.ok}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/35 bg-amber-500/15 px-2.5 py-0.5 font-semibold text-amber-200">
              <AlertTriangle className="h-3 w-3" />
              注意 {report.summary.warn}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-500/15 px-2.5 py-0.5 font-semibold text-rose-200">
              <XCircle className="h-3 w-3" />
              异常 {report.summary.error}
            </span>
          </div>
        )}
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2.5 text-rose-200">
          {error}
        </div>
      )}

      {loading && !report && (
        <div className="flex flex-col items-center justify-center gap-2 py-12 text-slate-400">
          <Loader2 className="h-6 w-6 text-sky-400 animate-spin" />
          <span>正在检测本地模型、音频设备与云端网络连通性...</span>
        </div>
      )}

      {report && (
        <>
          {/* 系统环境信息 */}
          <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1.5 text-[11px]">
            <div className="flex gap-2 min-w-0">
              <span className="text-slate-500 shrink-0">运行模式:</span>
              <span className="text-slate-200 truncate">
                {report.system.runtime_mode} · Python {report.system.python}
              </span>
            </div>
            <div className="flex gap-2 min-w-0">
              <span className="text-slate-500 shrink-0">操作系统:</span>
              <span className="text-slate-200 truncate" title={report.system.os}>
                {report.system.os}
              </span>
            </div>
            <div className="flex gap-2 min-w-0 sm:col-span-2">
              <span className="text-slate-500 shrink-0">代理状态:</span>
              <span className="text-slate-300 break-words">{report.system.proxy_summary}</span>
            </div>
            <div className="flex gap-2 min-w-0 sm:col-span-2">
              <span className="text-slate-500 shrink-0">配置目录:</span>
              <span className="text-slate-400 font-mono truncate" title={report.system.data_dir}>
                {report.system.data_dir}
              </span>
            </div>
          </div>

          {/* 分组检查项 */}
          <div className="space-y-3">
            {report.groups.map((grp) => (
              <div
                key={grp.id}
                className="rounded-lg border border-slate-800 bg-slate-950/40 p-3 space-y-2"
              >
                <div className="flex items-center justify-between">
                  <h4 className="font-semibold text-slate-200">{grp.title}</h4>
                  <span className="text-[10px] text-slate-500 font-mono">
                    {grp.items.length} 项
                  </span>
                </div>

                <div className="space-y-2">
                  {grp.items.map((item) => {
                    const meta = statusMeta(item.status);
                    return (
                      <div
                        key={item.id}
                        className={`rounded-lg border px-3 py-2.5 space-y-1 ${meta.cardCls}`}
                      >
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <div className="flex items-start gap-2 min-w-0 flex-1">
                            {meta.icon}
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="font-semibold text-slate-100">{item.name}</span>
                                <span
                                  className={`rounded border px-1.5 py-0 text-[10px] font-medium ${meta.badgeCls}`}
                                >
                                  {meta.label}
                                </span>
                                {typeof item.latency_ms === 'number' && (
                                  <span className="font-mono text-[10px] text-slate-400">
                                    {item.latency_ms}ms
                                  </span>
                                )}
                              </div>
                              <div className="text-slate-200 mt-0.5">{item.summary}</div>
                              {item.detail && (
                                <div className="text-[11px] text-slate-400 mt-0.5 break-words">
                                  {item.detail}
                                </div>
                              )}
                              {item.action_hint && (
                                <div className="text-[11px] text-amber-200/90 mt-1">
                                  建议：{item.action_hint}
                                </div>
                              )}
                            </div>
                          </div>

                          <div className="flex items-center gap-1.5 shrink-0">
                            {item.action_url && (
                              <a
                                href={item.action_url}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-flex items-center gap-1 rounded border border-violet-500/40 bg-violet-500/15 px-2 py-1 text-[11px] font-medium text-violet-200 hover:bg-violet-500/25 transition"
                              >
                                下载 VB-Cable
                                <ExternalLink className="h-3 w-3" />
                              </a>
                            )}
                            {item.action_tab && (
                              <button
                                type="button"
                                onClick={() =>
                                  onNavigate(
                                    item.action_tab!,
                                    item.action_subtab || undefined
                                  )
                                }
                                className="inline-flex items-center gap-1 rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-1 text-[11px] font-medium text-cyan-200 hover:bg-cyan-500/25 transition"
                              >
                                去处理
                                <ArrowRight className="h-3 w-3" />
                              </button>
                            )}
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
