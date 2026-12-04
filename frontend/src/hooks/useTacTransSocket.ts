import { useCallback, useEffect, useReducer, useRef, useSyncExternalStore } from 'react';
import { ensureSessionToken } from '../api';
import type {
  AppConfig,
  BootstrapData,
  LogEntry,
  OcrItem,
  QuickTextItem,
  TeammateSubtitle,
  VoiceOutItem,
} from '../types';

export type VoiceState = 'idle' | 'recording' | 'translating' | 'speaking';

export interface AudioInLevelSnapshot {
  rms: number;
  rawRms: number;
  speaking: boolean;
  speechProb: number | null;
  vadEngine: 'silero' | 'rms';
  stage: string;
  denoiseActive: boolean;
  inFlight: number;
}

const DEFAULT_AUDIO_LEVEL: AudioInLevelSnapshot = {
  rms: 0,
  rawRms: 0,
  speaking: false,
  speechProb: null,
  vadEngine: 'silero',
  stage: 'listening',
  denoiseActive: false,
  inFlight: 0,
};

let audioLevelSnapshot: AudioInLevelSnapshot = DEFAULT_AUDIO_LEVEL;
let micRmsSnapshot = 0;
const audioLevelListeners = new Set<() => void>();
const micRmsListeners = new Set<() => void>();

function setAudioLevelSnapshot(next: AudioInLevelSnapshot) {
  audioLevelSnapshot = next;
  audioLevelListeners.forEach((fn) => fn());
}

function setMicRmsSnapshot(next: number) {
  micRmsSnapshot = next;
  micRmsListeners.forEach((fn) => fn());
}

export function useAudioInLevel(): AudioInLevelSnapshot {
  return useSyncExternalStore(
    (cb) => {
      audioLevelListeners.add(cb);
      return () => audioLevelListeners.delete(cb);
    },
    () => audioLevelSnapshot,
    () => DEFAULT_AUDIO_LEVEL
  );
}

export function useVoiceOutLevel(): number {
  return useSyncExternalStore(
    (cb) => {
      micRmsListeners.add(cb);
      return () => micRmsListeners.delete(cb);
    },
    () => micRmsSnapshot,
    () => 0
  );
}

export interface LiveSocketState {
  wsConnected: boolean;
  ocrMonitoring: boolean;
  ocrScanning: boolean;
  audioRunning: boolean;
  audioVadEngine: 'silero' | 'rms';
  voiceState: VoiceState;
  voicePending: number;
  voiceStage: string;
  ocrItems: OcrItem[];
  subtitles: TeammateSubtitle[];
  voiceItems: VoiceOutItem[];
  textItems: QuickTextItem[];
  logs: LogEntry[];
  unreadErrors: number;
}

const INITIAL_STATE: LiveSocketState = {
  wsConnected: false,
  ocrMonitoring: false,
  ocrScanning: false,
  audioRunning: false,
  audioVadEngine: 'silero',
  voiceState: 'idle',
  voicePending: 0,
  voiceStage: 'idle',
  ocrItems: [],
  subtitles: [],
  voiceItems: [],
  textItems: [],
  logs: [],
  unreadErrors: 0,
};

type SocketAction =
  | { type: 'WS_CONNECTED'; connected: boolean }
  | { type: 'SYNC_BOOTSTRAP'; data: BootstrapData }
  | { type: 'HISTORY_SYNC'; payload: Record<string, unknown> }
  | { type: 'HISTORY_CLEARED'; bucket?: string }
  | { type: 'OCR_STATUS'; monitoring?: boolean; scanning?: boolean }
  | { type: 'OCR_RESULT'; item: OcrItem }
  | { type: 'AUDIO_IN_STATUS'; running: boolean; vadEngine?: 'silero' | 'rms' }
  | { type: 'TEAMMATE_SUBTITLE'; item: TeammateSubtitle }
  | { type: 'VOICE_OUT_STATUS'; state?: VoiceState; pending?: number; stage?: string }
  | { type: 'VOICE_OUT_RESULT'; item: VoiceOutItem }
  | { type: 'QUICK_TEXT_RESULT'; item: QuickTextItem }
  | { type: 'LOG_ENTRY'; entry: LogEntry }
  | { type: 'LOGS_CLEARED' }
  | { type: 'CLEAR_UNREAD_ERRORS' };

function socketReducer(state: LiveSocketState, action: SocketAction): LiveSocketState {
  switch (action.type) {
    case 'WS_CONNECTED':
      return { ...state, wsConnected: action.connected };
    case 'SYNC_BOOTSTRAP':
      return {
        ...state,
        logs: action.data.logs || [],
        ocrMonitoring: action.data.status.ocr_monitoring,
        audioRunning: action.data.status.audio_in_running,
        audioVadEngine: action.data.config.audio_in.vad_mode,
        voiceState: action.data.status.voice_out?.state ?? (action.data.status.voice_out_recording ? 'recording' : 'idle'),
        voicePending: action.data.status.voice_out?.pending ?? 0,
        voiceStage: action.data.status.voice_out?.busy_stage ?? 'idle',
      };
    case 'HISTORY_SYNC':
      return {
        ...state,
        ocrItems: (action.payload.ocr as OcrItem[]) || [],
        subtitles: (action.payload.teammate as TeammateSubtitle[]) || [],
        voiceItems: (action.payload.voice_out as VoiceOutItem[]) || [],
        textItems: (action.payload.quick_text as QuickTextItem[]) || [],
      };
    case 'HISTORY_CLEARED':
      return {
        ...state,
        ocrItems: !action.bucket || action.bucket === 'ocr' ? [] : state.ocrItems,
        subtitles: !action.bucket || action.bucket === 'teammate' ? [] : state.subtitles,
        voiceItems: !action.bucket || action.bucket === 'voice_out' ? [] : state.voiceItems,
        textItems: !action.bucket || action.bucket === 'quick_text' ? [] : state.textItems,
      };
    case 'OCR_STATUS':
      return {
        ...state,
        ocrMonitoring:
          typeof action.monitoring === 'boolean' ? action.monitoring : state.ocrMonitoring,
        ocrScanning: typeof action.scanning === 'boolean' ? action.scanning : state.ocrScanning,
      };
    case 'OCR_RESULT':
      return { ...state, ocrItems: [...state.ocrItems.slice(-39), action.item] };
    case 'AUDIO_IN_STATUS':
      return {
        ...state,
        audioRunning: action.running,
        audioVadEngine: action.vadEngine ?? state.audioVadEngine,
      };
    case 'TEAMMATE_SUBTITLE':
      return { ...state, subtitles: [...state.subtitles.slice(-79), action.item] };
    case 'VOICE_OUT_STATUS':
      return {
        ...state,
        voiceState: action.state ?? state.voiceState,
        voicePending: action.pending ?? 0,
        voiceStage: action.stage ?? 'idle',
      };
    case 'VOICE_OUT_RESULT':
      return { ...state, voiceItems: [...state.voiceItems.slice(-39), action.item] };
    case 'QUICK_TEXT_RESULT':
      return { ...state, textItems: [...state.textItems.slice(-39), action.item] };
    case 'LOG_ENTRY':
      return {
        ...state,
        logs: [...state.logs.slice(-399), action.entry],
        unreadErrors: action.entry.level === 'error' ? state.unreadErrors + 1 : state.unreadErrors,
      };
    case 'LOGS_CLEARED':
      return { ...state, logs: [], unreadErrors: 0 };
    case 'CLEAR_UNREAD_ERRORS':
      return { ...state, unreadErrors: 0 };
  }
}

interface HookCallbacks {
  onConfigUpdated: (config: AppConfig, status?: BootstrapData['status']) => void;
  onOverlayCycle: () => void;
  onNotify: (level: 'info' | 'success' | 'warn' | 'error', message: string) => void;
  onReconnected?: () => void;
}

export function useTacTransSocket(callbacks: HookCallbacks) {
  const [state, dispatch] = useReducer(socketReducer, INITIAL_STATE);
  const cbRef = useRef(callbacks);
  cbRef.current = callbacks;

  const syncFromBootstrap = useCallback((data: BootstrapData) => {
    dispatch({ type: 'SYNC_BOOTSTRAP', data });
  }, []);

  const clearUnreadErrors = useCallback(() => {
    dispatch({ type: 'CLEAR_UNREAD_ERRORS' });
  }, []);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let timer: number | undefined;
    let disposed = false;
    let hasConnectedOnce = false;

    const connect = async () => {
      if (disposed) return;
      const token = await ensureSessionToken();
      if (disposed) return;
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const wsUrl = `${proto}//${window.location.host}/ws`;
      const currentWs = token ? new WebSocket(wsUrl, [`tactrans.${token}`]) : new WebSocket(wsUrl);
      ws = currentWs;
      currentWs.onopen = () => {
        if (disposed || ws !== currentWs) return;
        dispatch({ type: 'WS_CONNECTED', connected: true });
        if (hasConnectedOnce) {
          cbRef.current.onReconnected?.();
        }
        hasConnectedOnce = true;
      };
      currentWs.onclose = (ev) => {
        if (disposed || ws !== currentWs) return;
        dispatch({ type: 'WS_CONNECTED', connected: false });
        if (ev.code === 4401) {
          timer = window.setTimeout(() => window.location.reload(), 600);
          return;
        }
        timer = window.setTimeout(() => {
          void connect();
        }, 2000);
      };
      currentWs.onerror = () => {
        if (ws === currentWs) currentWs.close();
      };
      currentWs.onmessage = (ev) => {
        if (disposed || ws !== currentWs) return;
        try {
          const msg = JSON.parse(ev.data);
          const p = msg.payload || {};
          switch (msg.type) {
            case 'history_sync':
              dispatch({ type: 'HISTORY_SYNC', payload: p });
              break;
            case 'history_cleared':
              dispatch({ type: 'HISTORY_CLEARED', bucket: p.bucket });
              break;
            case 'config_updated':
              if (p.config) {
                cbRef.current.onConfigUpdated(p.config as AppConfig, p.status);
              }
              break;
            case 'ocr_status':
              dispatch({
                type: 'OCR_STATUS',
                monitoring: p.monitoring,
                scanning: p.scanning,
              });
              break;
            case 'ocr_result':
              dispatch({ type: 'OCR_RESULT', item: p as OcrItem });
              break;
            case 'audio_in_status': {
              const running = Boolean(p.running);
              dispatch({
                type: 'AUDIO_IN_STATUS',
                running,
                vadEngine: p.vad_engine,
              });
              if (!running) {
                setAudioLevelSnapshot({
                  ...DEFAULT_AUDIO_LEVEL,
                  vadEngine: p.vad_engine ?? audioLevelSnapshot.vadEngine,
                  denoiseActive: Boolean(p.denoise_active),
                });
              } else if (typeof p.denoise_active === 'boolean') {
                setAudioLevelSnapshot({
                  ...audioLevelSnapshot,
                  vadEngine: p.vad_engine ?? audioLevelSnapshot.vadEngine,
                  denoiseActive: p.denoise_active,
                });
              }
              break;
            }
            case 'audio_in_level':
              setAudioLevelSnapshot({
                rms: Number(p.rms || 0),
                rawRms: Number(p.raw_rms ?? p.rms ?? 0),
                speaking: Boolean(p.speaking),
                speechProb: typeof p.speech_prob === 'number' ? p.speech_prob : null,
                vadEngine: p.vad_engine ?? audioLevelSnapshot.vadEngine,
                stage: typeof p.stage === 'string' ? p.stage : 'listening',
                denoiseActive: Boolean(p.denoise_active),
                inFlight: Number(p.in_flight || 0),
              });
              break;
            case 'teammate_subtitle':
              dispatch({ type: 'TEAMMATE_SUBTITLE', item: p as TeammateSubtitle });
              break;
            case 'voice_out_status':
              dispatch({
                type: 'VOICE_OUT_STATUS',
                pending: p.pending,
                stage: p.busy_stage,
                state: p.state,
              });
              if (!p.recording) {
                setMicRmsSnapshot(0);
              }
              break;
            case 'voice_out_level':
              setMicRmsSnapshot(Number(p.rms || 0));
              break;
            case 'voice_out_result':
              dispatch({ type: 'VOICE_OUT_RESULT', item: p as VoiceOutItem });
              break;
            case 'quick_text_result':
              dispatch({ type: 'QUICK_TEXT_RESULT', item: p as QuickTextItem });
              break;
            case 'log_entry':
              dispatch({ type: 'LOG_ENTRY', entry: p as LogEntry });
              break;
            case 'logs_cleared':
              dispatch({ type: 'LOGS_CLEARED' });
              break;
            case 'overlay_cycle_panel':
              cbRef.current.onOverlayCycle();
              break;
            case 'toast':
              cbRef.current.onNotify(p.level || 'info', p.message || '');
              break;
          }
        } catch {
          // ignore malformed event
        }
      };
    };

    void connect();
    return () => {
      disposed = true;
      if (timer) window.clearTimeout(timer);
      if (ws) {
        ws.onopen = null;
        ws.onclose = null;
        ws.onerror = null;
        ws.onmessage = null;
        ws.close();
        ws = null;
      }
    };
  }, []);

  return {
    ...state,
    syncFromBootstrap,
    clearUnreadErrors,
  };
}
