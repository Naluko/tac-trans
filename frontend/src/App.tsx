import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  GripVertical,
  LayoutGrid,
  Minus,
  PictureInPicture2,
  Pin,
  PinOff,
  ScrollText,
  Settings,
  ShieldCheck,
  Square,
  Wifi,
  WifiOff,
  X,
} from 'lucide-react';
import { api } from './api';
import { LogsModal } from './components/LogsModal';
import { MicOutPanel } from './components/MicOutPanel';
import { QuickTextPanel } from './components/QuickTextPanel';
import { ScreenPanel } from './components/ScreenPanel';
import { SettingsModal } from './components/SettingsModal';
import { TeammatePanel } from './components/TeammatePanel';
import { useTacTransSocket } from './hooks/useTacTransSocket';
import type { AppConfig, BootstrapData, ToastMessage } from './types';

function hasAnyVaultKey(cfg: AppConfig): boolean {
  if (cfg.api.api_key?.trim()) return true;
  if (cfg.voice_out.fish_tts_api_key?.trim()) return true;
  const providers = cfg.api.providers || {};
  return Object.values(providers).some((cred) => Boolean(cred?.api_key?.trim()));
}
import { formatHotkey } from './utils/hotkey';

type PanelKey = 'p1' | 'p2' | 'p3' | 'p4';
const PANEL_ORDER: PanelKey[] = ['p1', 'p2', 'p3', 'p4'];
const PANEL_TABS: Array<{ key: PanelKey; short: string; label: string; activeCls: string }> = [
  { key: 'p1', short: 'P1', label: '画面', activeCls: 'bg-cyan-500/25 text-cyan-200 border-cyan-500/40' },
  { key: 'p2', short: 'P2', label: '字幕', activeCls: 'bg-emerald-500/25 text-emerald-200 border-emerald-500/40' },
  { key: 'p3', short: 'P3', label: '报点', activeCls: 'bg-violet-500/25 text-violet-200 border-violet-500/40' },
  { key: 'p4', short: 'P4', label: '短语', activeCls: 'bg-amber-500/25 text-amber-200 border-amber-500/40' },
];

export function App() {
  const [boot, setBoot] = useState<BootstrapData | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

  // Modals
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<'api' | 'audio' | 'game' | 'env'>('api');
  const [logsOpen, setLogsOpen] = useState(false);

  // Floating single-panel overlay state
  const [overlayMode, setOverlayMode] = useState(false);
  const [isMaximized, setIsMaximized] = useState(false);
  const [activePanel, setActivePanel] = useState<PanelKey>('p1');
  const [overlayTopmost, setOverlayTopmost] = useState(true);
  const [overlayOpacity, setOverlayOpacity] = useState(0.92);
  const opacityTimerRef = useRef<number | undefined>(undefined);
  const overlayModeRef = useRef(overlayMode);
  const overlayTopmostRef = useRef(overlayTopmost);
  const loadBootstrapRef = useRef<(() => void) | undefined>(undefined);
  overlayModeRef.current = overlayMode;
  overlayTopmostRef.current = overlayTopmost;

  useEffect(() => {
    return () => {
      if (opacityTimerRef.current !== undefined) {
        window.clearTimeout(opacityTimerRef.current);
      }
    };
  }, []);

  const notify = useCallback((level: 'info' | 'success' | 'warn' | 'error', message: string) => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    setToasts((prev) => [...prev.slice(-3), { id, level, message }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4200);
  }, []);

  const {
    wsConnected,
    ocrMonitoring,
    ocrScanning,
    audioRunning,
    audioVadEngine,
    voiceState,
    voicePending, voiceStage,
    ocrItems,
    subtitles,
    voiceItems,
    textItems,
    logs,
    unreadErrors,
    syncFromBootstrap,
    clearUnreadErrors,
  } = useTacTransSocket({
    onConfigUpdated: (cfg, status) => {
      setBoot((prev) => (prev ? { ...prev, config: cfg, status: status ?? prev.status } : prev));
    },
    onOverlayCycle: () => {
      setActivePanel((cur) => {
        const idx = PANEL_ORDER.indexOf(cur);
        return PANEL_ORDER[(idx + 1) % PANEL_ORDER.length];
      });
    },
    onNotify: notify,
    onReconnected: () => {
      loadBootstrapRef.current?.();
    },
  });

  const loadBootstrap = useCallback(async () => {
    setBootError(null);
    try {
      const data = await api.bootstrap();
      setBoot(data);
      syncFromBootstrap(data);
    } catch (e) {
      const msg = (e as Error).message || '连接失败';
      setBootError(msg);
      notify('error', `无法连接本地引擎: ${msg}`);
    }
  }, [notify, syncFromBootstrap]);
  loadBootstrapRef.current = loadBootstrap;

  useEffect(() => {
    loadBootstrap();
  }, [loadBootstrap]);

  // Local keyboard shortcut 1/2/3/4 when in overlay mode & not typing in an input
  useEffect(() => {
    if (!overlayMode) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.altKey || e.metaKey || e.shiftKey || e.isComposing) return;
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      if (e.key === '1') setActivePanel('p1');
      else if (e.key === '2') setActivePanel('p2');
      else if (e.key === '3') setActivePanel('p3');
      else if (e.key === '4') setActivePanel('p4');
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [overlayMode]);

  const handleConfigChange = useCallback((cfg: AppConfig, status?: BootstrapData['status']) => {
    setBoot((prev) =>
      prev
        ? {
            ...prev,
            config: cfg,
            status: status ?? { ...prev.status, has_api_key: hasAnyVaultKey(cfg) },
          }
        : prev
    );
  }, []);

  const handleRefreshDevices = useCallback(async () => {
    try {
      const devs = await api.refreshDevices();
      setBoot((prev) => (prev ? { ...prev, ...devs } : prev));
      notify('info', '已刷新本机显示器与音频设备列表');
    } catch (e) {
      notify('error', (e as Error).message);
    }
  }, [notify]);

  const handleGameProfileSwitch = async (profileId: string) => {
    try {
      const res = await api.updateConfig({ game_profile: profileId });
      handleConfigChange(res.config, res.status);
      notify('info', `已切换游戏词库：${boot?.game_profiles[profileId]?.name || profileId}`);
    } catch (e) {
      notify('error', (e as Error).message);
    }
  };

  const handleTargetLangSwitch = async (lang: 'en' | 'ru') => {
    try {
      const res = await api.updateConfig({ target_language: lang });
      handleConfigChange(res.config, res.status);
      notify('success', lang === 'ru' ? '已切换输出语言：俄语 (RU)' : '已切换输出语言：英语 (EN)');
    } catch (e) {
      notify('error', (e as Error).message);
    }
  };

  const measureChromeTop = () => {
    const dpr = window.devicePixelRatio || 1;
    // Edge --app outerHeight - innerHeight includes title bar (~30-32 CSS px) + bottom shadow (~7px)
    const rawDiff = Math.max(0, window.outerHeight - window.innerHeight);
    if (rawDiff >= 24 && rawDiff <= 90) {
      return Math.round((rawDiff - 7) * dpr);
    }
    return Math.round(31 * dpr);
  };

  const toggleOverlayMode = async (next: boolean) => {
    if (opacityTimerRef.current !== undefined) {
      window.clearTimeout(opacityTimerRef.current);
      opacityTimerRef.current = undefined;
    }
    setOverlayMode(next);
    overlayModeRef.current = next;
    if (next) {
      setIsMaximized(false);
    }
    try {
      await api.setOverlay({
        overlay: next,
        topmost: overlayTopmostRef.current,
        opacity: overlayOpacity,
        width: next ? 520 : 920,
        height: next ? 400 : 720,
        chrome_top: next ? measureChromeTop() : undefined,
      });
      if (next && boot) {
        notify(
          'info',
          `已进入无边框悬浮窗，按 ${formatHotkey(boot.config.hotkeys.overlay_cycle)} 循环切换 P1–P4，按住左上角 ⋮⋮ 可拖动`
        );
      }
    } catch {
      // UI still works in single-panel mode even if browser isn't in --app window
    }
  };

  const handleToggleTopmost = async () => {
    const nextTop = !overlayTopmost;
    setOverlayTopmost(nextTop);
    overlayTopmostRef.current = nextTop;
    try {
      await api.setOverlay({
        overlay: true,
        topmost: nextTop,
        opacity: overlayOpacity,
        width: -1,
        height: -1,
        chrome_top: measureChromeTop(),
      });
    } catch {
      // ignore
    }
  };

  const handleOpacityChange = (val: number) => {
    setOverlayOpacity(val);
    if (opacityTimerRef.current !== undefined) {
      window.clearTimeout(opacityTimerRef.current);
    }
    opacityTimerRef.current = window.setTimeout(async () => {
      if (!overlayModeRef.current) return;
      try {
        await api.setOverlay({
          overlay: true,
          topmost: overlayTopmostRef.current,
          opacity: val,
          width: -1,
          height: -1,
          chrome_top: measureChromeTop(),
        });
      } catch {
        // ignore
      }
    }, 120);
  };

  const handleOpenAudioSettings = useCallback(() => {
    setSettingsTab('audio');
    setSettingsOpen(true);
  }, []);

  const handleToggleMaximize = useCallback(async () => {
    try {
      const res = await api.windowAction('toggle_maximize');
      if (typeof res.maximized === 'boolean') {
        setIsMaximized(res.maximized);
      }
    } catch {
      // ignore outside desktop mode
    }
  }, []);

  const startResize = useCallback(
    (edge: 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw') =>
      (e: React.MouseEvent) => {
        if (e.button !== 0 || isMaximized) return;
        e.preventDefault();
        e.stopPropagation();
        api.startWindowResize(edge).catch(() => {});
      },
    [isMaximized]
  );

  if (!boot) {
    return (
      <div className="h-screen flex flex-col items-center justify-center bg-slate-950 text-slate-300 gap-3 px-6 text-center">
        {bootError ? (
          <>
            <AlertTriangle className="h-8 w-8 text-rose-400" />
            <p className="text-sm font-medium text-rose-200">无法连接 TacTrans 本地引擎</p>
            <p className="text-xs text-slate-400 max-w-md">{bootError}</p>
            <button
              onClick={loadBootstrap}
              className="mt-1 rounded-lg bg-cyan-500 px-4 py-1.5 text-xs font-bold text-slate-950 hover:bg-cyan-400 transition"
            >
              重新连接
            </button>
          </>
        ) : (
          <>
            <img
              src="/icon.png"
              alt="TacTrans"
              draggable={false}
              className="h-12 w-12 rounded-xl object-cover shadow-lg shadow-cyan-500/25 border border-slate-700/70 animate-pulse"
            />
            <p className="text-sm">正在连接 TacTrans 本地引擎...</p>
          </>
        )}
      </div>
    );
  }

  const hasApiKey = boot.status.has_api_key || hasAnyVaultKey(boot.config);

  const renderPanel = (key: PanelKey) => {
    switch (key) {
      case 'p1':
        return (
          <ScreenPanel
            config={boot.config}
            items={ocrItems}
            monitoring={ocrMonitoring}
            scanning={ocrScanning}
            onConfigChange={handleConfigChange}
            onNotify={notify}
          />
        );
      case 'p2':
        return (
          <TeammatePanel
            config={boot.config}
            devices={boot.loopback_devices}
            subtitles={subtitles}
            running={audioRunning}
            vadEngine={audioVadEngine}
            onConfigChange={handleConfigChange}
            onDevicesRefresh={handleRefreshDevices}
            onNotify={notify}
          />
        );
      case 'p3':
        return (
          <MicOutPanel
            config={boot.config}
            items={voiceItems}
            voiceState={voiceState}
            voicePending={voicePending} voiceStage={voiceStage}
            onConfigChange={handleConfigChange}
            onOpenAudioSettings={handleOpenAudioSettings}
            onNotify={notify}
          />
        );
      case 'p4':
        return (
          <QuickTextPanel
            config={boot.config}
            gameQuickPhrases={boot.game_quick_phrases}
            gameProfileName={
              boot.game_profiles[boot.config.game_profile]?.name || boot.config.game_profile
            }
            items={textItems}
            onNotify={notify}
          />
        );
    }
  };

  return (
    <div className="relative h-screen flex flex-col bg-slate-950 text-slate-100 overflow-hidden border border-slate-700/80">
      {!isMaximized && (
        <>
          <div
            onMouseDown={startResize('n')}
            className="absolute top-0 left-2 right-2 h-[5px] z-40 cursor-ns-resize"
          />
          <div
            onMouseDown={startResize('s')}
            className="absolute bottom-0 left-2 right-2 h-[5px] z-40 cursor-ns-resize"
          />
          <div
            onMouseDown={startResize('w')}
            className="absolute top-2 bottom-2 left-0 w-[5px] z-40 cursor-ew-resize"
          />
          <div
            onMouseDown={startResize('e')}
            className="absolute top-2 bottom-2 right-0 w-[5px] z-40 cursor-ew-resize"
          />
          <div
            onMouseDown={startResize('nw')}
            className="absolute top-0 left-0 w-2.5 h-2.5 z-40 cursor-nwse-resize"
          />
          <div
            onMouseDown={startResize('ne')}
            className="absolute top-0 right-0 w-2.5 h-2.5 z-40 cursor-nesw-resize"
          />
          <div
            onMouseDown={startResize('sw')}
            className="absolute bottom-0 left-0 w-2.5 h-2.5 z-40 cursor-nesw-resize"
          />
          <div
            onMouseDown={startResize('se')}
            className="absolute bottom-0 right-0 w-2.5 h-2.5 z-40 cursor-nwse-resize"
          />
        </>
      )}
      {overlayMode ? (
        /* Frameless Native WebView2 Single-Panel Floating Overlay Header */
        <header className="flex items-center justify-between gap-1.5 px-2 py-1.5 border-b border-slate-800 bg-slate-900/95 shrink-0 select-none">
          <div className="flex items-center gap-1 min-w-0">
            <div
              title="按住这里或顶栏空白处拖动悬浮窗位置"
              className="pywebview-drag-region flex items-center justify-center p-1 rounded text-slate-400 hover:text-cyan-300 hover:bg-slate-800 cursor-move shrink-0"
            >
              <GripVertical className="h-3.5 w-3.5" />
            </div>
            {PANEL_TABS.map((t) => (
              <button
                key={t.key}
                onClick={() => setActivePanel(t.key)}
                title={`切换到 ${t.short} ${t.label}（全局循环热键：${formatHotkey(boot.config.hotkeys.overlay_cycle)}）`}
                className={`whitespace-nowrap rounded-md border px-2 py-0.5 text-[11px] font-semibold transition ${
                  activePanel === t.key
                    ? t.activeCls
                    : 'border-slate-800 bg-slate-950 text-slate-400 hover:text-slate-200'
                }`}
              >
                {t.short} {t.label}
              </button>
            ))}
          </div>

          <div
            className="pywebview-drag-region flex-1 self-stretch min-w-[14px] cursor-move"
            title="按住拖动悬浮窗"
          />

          <div className="flex items-center gap-1.5 shrink-0">
            <button
              onClick={() => handleTargetLangSwitch(boot.config.target_language === 'en' ? 'ru' : 'en')}
              title="切换输出语言（英语 / 俄语）"
              className="rounded border border-slate-700 bg-slate-800 px-1.5 py-0.5 text-[10px] font-bold text-cyan-300 hover:border-cyan-500/50"
            >
              {boot.config.target_language === 'ru' ? 'RU 俄' : 'EN 英'}
            </button>

            <input
              type="range"
              min={0.55}
              max={1}
              step={0.05}
              value={overlayOpacity}
              onChange={(e) => handleOpacityChange(Number(e.target.value))}
              title={`悬浮窗透明度：${Math.round(overlayOpacity * 100)}%`}
              className="w-12 accent-cyan-400 cursor-pointer"
            />

            <button
              onClick={handleToggleTopmost}
              title={overlayTopmost ? '取消窗口置顶' : '窗口置顶'}
              className={`p-1 rounded border transition ${
                overlayTopmost
                  ? 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300'
                  : 'border-slate-700 bg-slate-800 text-slate-400'
              }`}
            >
              {overlayTopmost ? <Pin className="h-3.5 w-3.5" /> : <PinOff className="h-3.5 w-3.5" />}
            </button>

            <button
              onClick={() => toggleOverlayMode(false)}
              title="还原四宫格控制台"
              className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] text-slate-200 hover:border-cyan-500/50 whitespace-nowrap"
            >
              <LayoutGrid className="h-3.5 w-3.5" />
              还原
            </button>
          </div>
        </header>
      ) : (
        /* Full Tactical Header with native frameless drag region & window controls */
        <header className="flex items-center justify-between gap-2 px-3 py-2 border-b border-slate-800 bg-slate-900/95 shrink-0 select-none">
          <div className="pywebview-drag-region flex items-center gap-2.5 min-w-0 cursor-move">
            <div className="flex items-center gap-2">
              <img
                src="/icon.png"
                alt="TacTrans"
                draggable={false}
                className="h-7 w-7 rounded-lg object-cover shadow-md shadow-cyan-500/20 border border-slate-700/70 bg-slate-950"
              />
              <div>
                <h1 className="text-sm font-extrabold tracking-wide text-slate-100 leading-none">
                  TacTrans
                </h1>
                <p className="text-[10px] text-slate-400 mt-0.5 hidden sm:block">
                  FPS 实时战术翻译控制台
                </p>
              </div>
            </div>

            <span
              className="hidden xl:inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-300"
              title="纯外部截屏与 Windows 音频接口，不注入游戏进程、不读内存"
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              零注入反作弊安全
            </span>

            <span
              className={`inline-flex items-center gap-1 text-[11px] ${
                wsConnected ? 'text-emerald-400' : 'text-rose-400'
              }`}
            >
              {wsConnected ? <Wifi className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
              {wsConnected ? '在线' : '重连中'}
            </span>
          </div>

          <div
            onDoubleClick={handleToggleMaximize}
            className="pywebview-drag-region flex-1 self-stretch min-w-[16px] cursor-move"
            title="按住拖动窗口，双击最大化/还原"
          />

          <div className="flex items-center gap-1.5 shrink-0">
            {/* Output Language Switcher (EN / RU) */}
            <div
              className="flex rounded-md border border-slate-700 bg-slate-950 p-0.5 text-[11px]"
              title="切换说中文/打字输出的外语语言（听懂队友与画面 OCR 自动同时支持英语与俄语）"
            >
              <button
                onClick={() => handleTargetLangSwitch('en')}
                className={`px-2 py-0.5 rounded transition ${
                  boot.config.target_language === 'en'
                    ? 'bg-cyan-500/25 text-cyan-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                EN 英
              </button>
              <button
                onClick={() => handleTargetLangSwitch('ru')}
                className={`px-2 py-0.5 rounded transition ${
                  boot.config.target_language === 'ru'
                    ? 'bg-rose-500/25 text-rose-200 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                RU 俄
              </button>
            </div>

            {/* Quick Game Profile selector */}
            <select
              value={boot.config.game_profile}
              onChange={(e) => handleGameProfileSwitch(e.target.value)}
              className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none max-w-[130px]"
              title="切换当前游玩的游戏黑话词库"
            >
              {Object.entries(boot.game_profiles).map(([id, prof]) => (
                <option key={id} value={id}>
                  {prof.name}
                </option>
              ))}
            </select>

            {!hasApiKey && (
              <button
                onClick={() => {
                  setSettingsTab('api');
                  setSettingsOpen(true);
                }}
                className="inline-flex items-center gap-1 rounded-md border border-amber-500/50 bg-amber-500/15 px-2 py-1 text-xs font-semibold text-amber-200 hover:bg-amber-500/25 animate-pulse"
              >
                <AlertTriangle className="h-3.5 w-3.5" />
                配Key
              </button>
            )}

            <button
              onClick={() => toggleOverlayMode(true)}
              title={`切换单页置顶悬浮窗（按 ${formatHotkey(boot.config.hotkeys.overlay_cycle)} 循环切换 P1–P4）`}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 hover:border-cyan-500/50 hover:text-cyan-200 transition"
            >
              <PictureInPicture2 className="h-3.5 w-3.5" />
              悬浮窗
            </button>

            <button
              onClick={() => {
                setLogsOpen(true);
                clearUnreadErrors();
              }}
              className="relative inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 hover:border-cyan-500/50 hover:text-cyan-200 transition"
            >
              <ScrollText className="h-3.5 w-3.5" />
              日志
              {unreadErrors > 0 && (
                <span className="ml-0.5 inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-rose-500 px-1 text-[10px] font-bold text-white">
                  {unreadErrors > 9 ? '9+' : unreadErrors}
                </span>
              )}
            </button>

            <button
              onClick={() => {
                setSettingsTab('api');
                setSettingsOpen(true);
              }}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 hover:border-cyan-500/50 hover:text-cyan-200 transition"
            >
              <Settings className="h-3.5 w-3.5" />
              设置
            </button>

            {/* Native Frameless Window Controls */}
            <div className="flex items-center gap-0.5 ml-1 pl-1.5 border-l border-slate-800">
              <button
                onClick={() => api.windowAction('minimize').catch(() => {})}
                title="最小化"
                className="p-1 rounded text-slate-400 hover:bg-slate-800 hover:text-slate-100 transition"
              >
                <Minus className="h-3.5 w-3.5" />
              </button>
              <button
                onClick={handleToggleMaximize}
                title="最大化 / 还原"
                className="p-1 rounded text-slate-400 hover:bg-slate-800 hover:text-slate-100 transition"
              >
                <Square className="h-3 w-3" />
              </button>
              <button
                onClick={() => api.windowAction('close').catch(() => window.close())}
                title="关闭 TacTrans"
                className="p-1 rounded text-slate-400 hover:bg-rose-600 hover:text-white transition"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </header>
      )}

      {/* Main Content: Single Panel in Overlay Mode, 2x2 Grid in Normal Mode */}
      {overlayMode ? (
        <main className="flex-1 flex flex-col p-2 min-h-0 overflow-hidden [&>section]:flex-1">
          {renderPanel(activePanel)}
        </main>
      ) : (
        <main className="flex-1 grid grid-cols-1 md:grid-cols-2 md:grid-rows-[1.15fr_1fr] gap-2.5 p-2.5 min-h-0 overflow-y-auto md:overflow-hidden [&>section]:min-h-[260px] md:[&>section]:min-h-0">
          {renderPanel('p1')}
          {renderPanel('p2')}
          {renderPanel('p3')}
          {renderPanel('p4')}
        </main>
      )}

      {/* Logs Modal */}
      {logsOpen && (
        <LogsModal
          open={logsOpen}
          logs={logs}
          onClose={() => setLogsOpen(false)}
          onNotify={notify}
        />
      )}

      {/* Settings Modal */}
      {settingsOpen && (
        <SettingsModal
          open={settingsOpen}
          initialTab={settingsTab}
          config={boot.config}
          presets={boot.presets}
          comboPresets={boot.combo_presets ?? []}
          gameProfiles={boot.game_profiles}
          ttsVoices={boot.tts_voices}
          ttsVoicesRu={boot.tts_voices_ru}
          deepseekTtsVoices={boot.deepseek_tts_voices}
          doubaoTtsVoicesV3={boot.doubao_tts_voices_v3 ?? []}
          doubaoTtsVoicesV2={boot.doubao_tts_voices_v2 ?? boot.doubao_tts_voices ?? []}
          doubaoTtsResources={boot.doubao_tts_resources ?? []}
          fishTtsModels={boot.fish_tts_models ?? []}
          fishTtsVoicesEn={boot.fish_tts_voices_en ?? []}
          fishTtsVoicesRu={boot.fish_tts_voices_ru ?? []}
          loopbackDevices={boot.loopback_devices}
          ioDevices={boot.io_devices}
          onClose={() => setSettingsOpen(false)}
          onSaved={handleConfigChange}
          onDevicesRefresh={handleRefreshDevices}
          onNotify={notify}
        />
      )}

      {/* Toasts */}
      <div className="fixed bottom-4 right-4 z-50 flex flex-col gap-2 max-w-sm pointer-events-none">
        {toasts.map((t) => (
          <div
            key={t.id}
            className={`rounded-lg border px-3.5 py-2 text-xs font-medium shadow-xl backdrop-blur-md ${
              t.level === 'error'
                ? 'border-rose-500/50 bg-rose-950/90 text-rose-100'
                : t.level === 'warn'
                  ? 'border-amber-500/50 bg-amber-950/90 text-amber-100'
                  : t.level === 'success'
                    ? 'border-emerald-500/50 bg-emerald-950/90 text-emerald-100'
                    : 'border-cyan-500/40 bg-slate-900/95 text-slate-100'
            }`}
          >
            {t.message}
          </div>
        ))}
      </div>
    </div>
  );
}

export default App;
