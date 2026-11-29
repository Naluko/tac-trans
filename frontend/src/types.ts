export interface ProviderPreset {
  name: string;
  badge: string;
  description: string;
  base_url: string;
  llm_model: string;
  vlm_model: string;
  stt_mode: 'deepseek_asr' | 'chat_audio' | 'transcriptions';
  stt_model: string;
  docs_url: string;
}

export interface GameProfile {
  name: string;
  glossary: string;
}

export interface TtsVoice {
  id: string;
  name: string;
}

export interface QuickPhrase {
  id: string;
  category: string;
  zh: string;
  en: string;
  ru?: string;
}

export interface LogEntry {
  id: string;
  ts: string;
  level: 'info' | 'warn' | 'error';
  module: string;
  message: string;
  detail?: string;
}

export interface ScreenRegion {
  id: string;
  name: string;
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface ModuleApiOverride {
  enabled: boolean;
  base_url: string;
  api_key: string;
  model: string;
  stt_mode?: '' | 'deepseek_asr' | 'chat_audio' | 'transcriptions';
}

export interface AppConfig {
  game_profile: string;
  target_language: 'en' | 'ru';
  api: {
    preset: string;
    base_url: string;
    api_key: string;
    llm_model: string;
    vlm_model: string;
    stt_mode: 'deepseek_asr' | 'chat_audio' | 'transcriptions';
    stt_model: string;
    vlm_override: ModuleApiOverride;
    stt_override: ModuleApiOverride;
    llm_override: ModuleApiOverride;
  };
  screen_ocr: {
    ocr_engine: 'local_ocr' | 'vlm';
    monitor_interval_ms: number;
    diff_threshold: number;
    active_region_id: string | null;
    regions: ScreenRegion[];
  };
  audio_in: {
    loopback_device_index: number | null;
    loopback_device_name: string;
    vad_mode: 'silero' | 'rms';
    denoise_enabled: boolean;
    agc_enabled: boolean;
    silero_threshold: number;
    vad_threshold: number;
    silence_ms: number;
    min_chunk_sec: number;
    max_chunk_sec: number;
  };
  voice_out: {
    mic_device_index: number | null;
    mic_device_name: string;
    virtual_mic_device_index: number | null;
    virtual_mic_device_name: string;
    monitor_device_index: number | null;
    monitor_device_name: string;
    enable_local_monitor: boolean;
    tts_engine: 'deepseek_tts' | 'edge_tts';
    deepseek_tts_voice: 'tide' | 'stella';
    tts_voice: string;
    tts_voice_ru: string;
    tts_rate: string;
    tts_pitch: string;
    speech_style: 'callout' | 'casual' | 'friendly';
    game_ptt_mode: 'off' | 'channel_1' | 'channel_2';
    game_ptt_key_1: string;
    game_ptt_label_1: string;
    game_ptt_key_2: string;
    game_ptt_label_2: string;
    game_ptt_lead_ms: number;
    game_ptt_tail_ms: number;
  };
  hotkeys: {
    enabled: boolean;
    ocr_snip: string;
    ocr_rescan: string;
    ptt: string;
    ptt_channel_2: string;
    clip_translate: string;
    overlay_cycle: string;
  };
}

export interface MonitorInfo {
  index: number;
  label: string;
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface LoopbackDevice {
  index: number;
  name: string;
  channels: number;
  sample_rate: number;
  is_default: boolean;
  is_communications?: boolean;
  recommended_chat: boolean;
}

export interface AudioProbeSession {
  pid: number;
  process_name: string;
  state: 'active' | 'inactive';
  peak: number;
}

export interface AudioProbeEndpoint {
  name: string;
  loopback_index: number | null;
  loopback_name: string;
  channels: number | null;
  sample_rate: number | null;
  is_default_multimedia: boolean;
  is_default_communications: boolean;
  peak: number;
  has_audible: boolean;
  sessions: AudioProbeSession[];
}

export interface AudioProbeResponse {
  available: boolean;
  error?: string;
  endpoints: AudioProbeEndpoint[];
}

export interface AudioIoDevice {
  index: number;
  name: string;
  raw_name: string;
  hostapi: string;
  channels: number;
  sample_rate: number;
  is_default: boolean;
  is_virtual_mic?: boolean;
}

export interface BootstrapData {
  config: AppConfig;
  presets: Record<string, ProviderPreset>;
  game_profiles: Record<string, GameProfile>;
  game_quick_phrases: Record<string, QuickPhrase[]>;
  tts_voices: TtsVoice[];
  tts_voices_ru: TtsVoice[];
  deepseek_tts_voices: TtsVoice[];
  logs: LogEntry[];
  status: {
    ocr_monitoring: boolean;
    audio_in_running: boolean;
    voice_out_recording: boolean;
    has_api_key: boolean;
  };
  monitors: MonitorInfo[];
  loopback_devices: LoopbackDevice[];
  io_devices: {
    inputs: AudioIoDevice[];
    outputs: AudioIoDevice[];
  };
}

export interface OcrEntry {
  speaker: string;
  orig?: string;
  en: string;
  zh: string;
}

export interface OcrItem {
  id: string;
  ts: string;
  mode: string;
  label: string;
  entries: OcrEntry[];
  latency_ms: number;
  model: string;
  preview?: string;
}

export interface TeammateSubtitle {
  id: string;
  ts: string;
  original: string;
  translated: string;
  latency_ms: number;
  model: string;
}

export interface VoiceOutItem {
  id: string;
  ts: string;
  zh: string;
  target_text: string;
  source: string;
  channel?: string;
  latency_ms: number;
  tts_ms: number;
}

export interface QuickTextItem {
  id: string;
  ts: string;
  direction: 'zh_to_target' | 'foreign_to_zh';
  source: string;
  translated: string;
  style: string;
  latency_ms: number;
  copied: boolean;
}

export interface ToastMessage {
  id: string;
  level: 'info' | 'success' | 'warn' | 'error';
  message: string;
}
