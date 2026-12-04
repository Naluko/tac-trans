import type { AppConfig, AudioProbeResponse, BootstrapData, EnvCheckReport } from './types';

declare global {
  interface Window {
    pywebview?: {
      api?: {
        get_session_token?: () => Promise<string>;
      };
    };
  }
}

let cachedSessionToken = '';
let pendingTokenPromise: Promise<string> | null = null;

export function getSessionToken(): string {
  if (cachedSessionToken) {
    return cachedSessionToken;
  }
  const meta = document.querySelector('meta[name="tactrans-token"]');
  const metaToken = meta?.getAttribute('content')?.trim() || '';
  if (metaToken) {
    cachedSessionToken = metaToken;
    return metaToken;
  }
  return '';
}

export async function ensureSessionToken(): Promise<string> {
  const syncToken = getSessionToken();
  if (syncToken) {
    return syncToken;
  }
  if (pendingTokenPromise) {
    return pendingTokenPromise;
  }

  const readBridge = async (): Promise<string> => {
    const fn = window.pywebview?.api?.get_session_token;
    if (typeof fn !== 'function') return '';
    try {
      const tok = String((await fn()) || '').trim();
      if (tok) {
        cachedSessionToken = tok;
      }
      return tok;
    } catch {
      return '';
    }
  };

  const authMode = document.querySelector('meta[name="tactrans-auth-mode"]')?.getAttribute('content');
  const hasDesktopBridge = authMode === 'desktop-bridge' || Boolean(window.pywebview);

  pendingTokenPromise = (async () => {
    const immediate = await readBridge();
    if (immediate) return immediate;
    if (!hasDesktopBridge) return '';

    return await new Promise<string>((resolve) => {
      let settled = false;
      const finish = (tok: string) => {
        if (settled) return;
        settled = true;
        window.removeEventListener('pywebviewready', onReady);
        window.clearInterval(pollTimer);
        window.clearTimeout(timeoutTimer);
        resolve(tok);
      };
      const tryResolve = async () => {
        const tok = await readBridge();
        if (tok) finish(tok);
      };
      const onReady = () => {
        void tryResolve();
      };
      window.addEventListener('pywebviewready', onReady);
      const pollTimer = window.setInterval(() => {
        void tryResolve();
      }, 40);
      const timeoutTimer = window.setTimeout(() => finish(''), 3000);
    });
  })();

  const result = await pendingTokenPromise;
  if (!result) {
    pendingTokenPromise = null;
  }
  return result;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = await ensureSessionToken();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(token ? { 'X-TacTrans-Token': token } : {}),
  };
  if (init?.headers) {
    Object.assign(headers, init.headers);
  }
  const res = await fetch(path, {
    ...init,
    headers,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = `请求失败 (${res.status})`;
    if (typeof data.detail === 'string' && data.detail.trim()) {
      msg = data.detail;
    } else if (Array.isArray(data.detail)) {
      const parts = data.detail
        .map((item: { loc?: Array<string | number>; msg?: string }) => {
          const field = Array.isArray(item?.loc) && item.loc.length > 0 ? String(item.loc[item.loc.length - 1]) : '';
          const errMsg = item?.msg ? String(item.msg) : '';
          return field && errMsg ? `${field}: ${errMsg}` : errMsg;
        })
        .filter(Boolean);
      if (parts.length > 0) msg = parts.join('；');
    }
    throw new Error(msg);
  }
  return data as T;
}

export const api = {
  bootstrap: () => request<BootstrapData>('/api/bootstrap'),
  refreshDevices: () =>
    request<Pick<BootstrapData, 'monitors' | 'loopback_devices' | 'io_devices'>>('/api/devices'),
  envCheck: (checkNetwork = true) =>
    request<EnvCheckReport>(`/api/env-check?network=${checkNetwork ? '1' : '0'}`),
  updateConfig: (patch: Record<string, unknown>) =>
    request<{ config: BootstrapData['config']; status: BootstrapData['status'] }>('/api/config', {
      method: 'PUT',
      body: JSON.stringify(patch),
    }),
  testApi: (draftApi?: {
    provider?: string;
    base_url?: string;
    api_key?: string;
    model?: string;
    capability?: 'llm' | 'vlm';
  }) =>
    request<{ ok: boolean; model: string; capability?: string; latency_ms: number; reply: string }>(
      '/api/test-api',
      {
        method: 'POST',
        body: draftApi ? JSON.stringify(draftApi) : undefined,
      }
    ),
  testStt: (draftStt: {
    override_draft?: { api: Partial<AppConfig['api']>; voice_out?: Partial<AppConfig['voice_out']> };
    provider?: string;
    base_url?: string;
    api_key?: string;
    stt_mode?: 'deepseek_asr' | 'doubao_asr' | 'chat_audio' | 'transcriptions';
    model?: string;
  }) =>
    request<{ ok: boolean; model: string; stt_mode: string; latency_ms: number; transcript: string }>(
      '/api/test-stt',
      {
        method: 'POST',
        body: JSON.stringify(draftStt),
      }
    ),

  // P1: Screen OCR
  selectRegion: (name: string) =>
    request<{ cancelled: boolean; region?: unknown; preview?: string; config?: BootstrapData['config'] }>(
      '/api/ocr/select-region',
      {
        method: 'POST',
        body: JSON.stringify({ name }),
      }
    ),
  deleteRegion: (id: string) =>
    request<{ config: BootstrapData['config'] }>(`/api/ocr/regions/${id}`, { method: 'DELETE' }),
  snipTranslate: () => request<Record<string, unknown>>('/api/ocr/snip', { method: 'POST' }),
  scanActiveRegion: () => request<Record<string, unknown>>('/api/ocr/scan', { method: 'POST' }),
  startOcrMonitor: () =>
    request<{ monitoring: boolean }>('/api/ocr/monitor/start', { method: 'POST' }),
  stopOcrMonitor: () =>
    request<{ monitoring: boolean }>('/api/ocr/monitor/stop', { method: 'POST' }),

  // P2: Teammate audio
  probeAudioIn: () => request<AudioProbeResponse>('/api/audio-in/probe'),
  startAudioIn: (device_index?: number | null) =>
    request<{ running: boolean }>('/api/audio-in/start', {
      method: 'POST',
      body: JSON.stringify({ device_index: device_index ?? null }),
    }),
  stopAudioIn: () => request<{ running: boolean }>('/api/audio-in/stop', { method: 'POST' }),

  // P3: Voice out
  startVoiceOut: (channel_override?: 'channel_1' | 'channel_2' | null) =>
    request<{ recording: boolean }>('/api/voice-out/start', {
      method: 'POST',
      body: JSON.stringify({ channel_override: channel_override ?? null }),
    }),
  stopVoiceOut: () => request<Record<string, unknown>>('/api/voice-out/stop', { method: 'POST' }),
  speakTarget: (
    text: string,
    zh_text = '',
    opts?: { source?: string; tts_overrides?: Record<string, unknown> }
  ) =>
    request<Record<string, unknown>>('/api/voice-out/speak', {
      method: 'POST',
      body: JSON.stringify({
        text,
        zh_text,
        source: opts?.source ?? 'quick',
        tts_overrides: opts?.tts_overrides ?? null,
      }),
    }),

  // P4: Quick text
  translateText: (text: string, style: string, copy_to_clipboard = true) =>
    request<Record<string, unknown>>('/api/text/translate', {
      method: 'POST',
      body: JSON.stringify({ text, style, copy_to_clipboard }),
    }),
  translateClipboard: () => request<Record<string, unknown>>('/api/text/clipboard', { method: 'POST' }),
  copyText: (text: string) =>
    request<{ ok: boolean }>('/api/clipboard/copy', {
      method: 'POST',
      body: JSON.stringify({ text }),
    }),
  pauseHotkeys: () => request<{ paused: boolean }>('/api/hotkeys/pause', { method: 'POST' }),
  resumeHotkeys: () => request<{ resumed: boolean }>('/api/hotkeys/resume', { method: 'POST' }),
  getLogs: () => request<{ logs: BootstrapData['logs'] }>('/api/logs'),
  clearLogs: () => request<{ ok: boolean }>('/api/logs/clear', { method: 'POST' }),
  openLogsFolder: () => request<{ ok: boolean; path?: string }>('/api/logs/open-folder', { method: 'POST' }),
  setOverlay: (opts: {
    overlay: boolean;
    topmost?: boolean;
    opacity?: number;
    width?: number;
    height?: number;
    chrome_top?: number;
  }) =>
    request<{ ok: boolean; overlay?: boolean; topmost?: boolean; opacity?: number }>(
      '/api/window/overlay',
      {
        method: 'POST',
        body: JSON.stringify(opts),
      }
    ),
  windowAction: (action: 'minimize' | 'toggle_maximize' | 'close') =>
    request<{ ok: boolean; maximized?: boolean }>('/api/window/action', {
      method: 'POST',
      body: JSON.stringify({ action }),
    }),
  startWindowResize: (edge: 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw') =>
    request<{ ok: boolean; edge?: string }>('/api/window/resize-start', {
      method: 'POST',
      body: JSON.stringify({ edge }),
    }),
  clearHistory: (bucket?: string) =>
    request<{ ok: boolean }>('/api/history/clear', {
      method: 'POST',
      body: JSON.stringify({ bucket: bucket ?? null }),
    }),
};
