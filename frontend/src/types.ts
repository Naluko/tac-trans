export interface RecommendedSttOption {
  model: string;
  mode: 'deepseek_asr' | 'doubao_asr' | 'chat_audio' | 'transcriptions';
  note?: string;
}

export interface ProviderPreset {
  name: string;
  badge: string;
  description: string;
  base_url: string;
  llm_model: string;
  vlm_model: string;
  stt_mode: 'deepseek_asr' | 'doubao_asr' | 'chat_audio' | 'transcriptions';
  stt_model: string;
  supports_llm?: boolean;
  supports_vlm?: boolean;
  supports_stt?: boolean;
  supports_tts?: boolean;
  recommended_llm?: string[];
  recommended_vlm?: string[];
  recommended_stt?: RecommendedSttOption[];
  model_notes?: Record<string, string>;
  docs_url: string;
}

export interface ProviderCredential {
  base_url: string;
  api_key: string;
}

export interface ComboPreset {
  id: string;
  name: string;
  badge: string;
  description: string;
  llm_provider: string;
  llm_model: string;
  vlm_provider: string;
  vlm_model: string;
  stt_provider: string;
  stt_mode: 'deepseek_asr' | 'doubao_asr' | 'chat_audio' | 'transcriptions';
  stt_model: string;
  tts_engine: 'deepseek_tts' | 'doubao_tts' | 'fish_tts' | 'edge_tts';
  ocr_engine: 'local_ocr' | 'vlm';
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
  stt_mode?: '' | 'deepseek_asr' | 'doubao_asr' | 'chat_audio' | 'transcriptions';
}

export interface AppConfig {
  game_profile: string;
  target_language: 'en' | 'ru';
  api: {
    preset: string;
    base_url: string;
    api_key: string;
    llm_provider: string;
    vlm_provider: string;
    stt_provider: string;
    llm_model: string;
    vlm_model: string;
    stt_mode: 'deepseek_asr' | 'doubao_asr' | 'chat_audio' | 'transcriptions';
    stt_model: string;
    providers: Record<string, ProviderCredential>;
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
    tts_engine: 'deepseek_tts' | 'doubao_tts' | 'fish_tts' | 'edge_tts';
    deepseek_tts_voice: 'tide' | 'stella';
    doubao_tts_resource_id: string;
    doubao_tts_voice: string;
    doubao_tts_voice_ru: string;
    doubao_tts_language: 'auto' | 'en' | 'ru' | 'zh-cn';
    doubao_tts_similarity: 'natural' | 'high_fidelity';
    doubao_tts_speech_rate: number;
    doubao_tts_loudness_rate: number;
    doubao_tts_pitch: number;
    fish_tts_base_url: string;
    fish_tts_api_key: string;
    fish_tts_model: string;
    fish_tts_reference_id: string;
    fish_tts_reference_id_ru: string;
    fish_tts_emotion: string;
    fish_tts_speed: number;
    fish_tts_volume: number;
    fish_tts_temperature: number;
    fish_tts_top_p: number;
    fish_tts_latency: 'balanced' | 'normal';
    fish_tts_chunk_length: number;
    fish_tts_normalize: boolean;
    fish_tts_mp3_bitrate: 64 | 128 | 192;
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
  combo_presets?: ComboPreset[];
  game_profiles: Record<string, GameProfile>;
  game_quick_phrases: Record<string, QuickPhrase[]>;
  tts_voices: TtsVoice[];
  tts_voices_ru: TtsVoice[];
  deepseek_tts_voices: TtsVoice[];
  doubao_tts_voices?: TtsVoice[];
  doubao_tts_voices_v3?: TtsVoice[];
  doubao_tts_voices_v2?: TtsVoice[];
  doubao_tts_resources?: TtsVoice[];
  fish_tts_models?: TtsVoice[];
  fish_tts_voices_en?: TtsVoice[];
  fish_tts_voices_ru?: TtsVoice[];
  logs: LogEntry[];
  status: {
    ocr_monitoring: boolean;
    audio_in_running: boolean;
    voice_out_recording: boolean;
    voice_out?: { state: 'idle' | 'recording' | 'translating' | 'speaking'; pending: number; busy_stage: string };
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
  copy_error?: string;
}

export interface ToastMessage {
  id: string;
  level: 'info' | 'success' | 'warn' | 'error';
  message: string;
}

export interface EnvCheckItem {
  id: string;
  name: string;
  status: 'ok' | 'warn' | 'error';
  summary: string;
  detail: string;
  action_hint?: string | null;
  action_tab?: 'api' | 'audio' | 'game' | null;
  action_subtab?: 'presets' | 'keys' | 'llm' | 'vlm' | 'stt' | 'tts' | null;
  action_url?: string | null;
  latency_ms?: number | null;
}

export interface EnvCheckGroup {
  id: string;
  title: string;
  items: EnvCheckItem[];
}

export interface EnvCheckReport {
  checked_at: string;
  network_checked: boolean;
  summary: {
    ok: number;
    warn: number;
    error: number;
    total: number;
  };
  system: {
    os: string;
    python: string;
    runtime_mode: string;
    auth_mode: string;
    data_dir: string;
    log_dir: string;
    proxy_summary: string;
  };
  groups: EnvCheckGroup[];
}
