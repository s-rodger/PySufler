export interface Profile {
  id: string; name: string; scope: 'personal' | 'work'; provider: string; hasKey: boolean
  settings: { llm_api_type: string; llm_url: string; llm_model: string; temperature: number; max_tokens: number;
    llm_timeout: number; connect_timeout: number; stream_answers: boolean; ollama_think?: boolean; openwebui_chat_id?: string }
  checks: Record<string, string>; models: string[]
  availability?: 'online' | 'offline' | 'busy' | 'unknown'
}
export interface Config {
  whisper_url: string; language: string; input_device: number | null; system_audio_device: number | null
  auto_system_loopback: boolean; mic_enabled: boolean; system_audio_enabled: boolean
  live_transcription: boolean; live_chunk_seconds: number; save_history: boolean; diagnostic_mode: boolean
  hotkey: string; buffer_minutes: number; chunk_seconds: number
}
export interface Entry { id: string; session: string; time: string; kind: 'question' | 'answer'; text: string; question?:string;model?:string;seconds?:number|string|null }
export interface State {
  about?: {version:string;commit:string;built_at:string}
  question: string; transcript: string; answer: string; questionEdited: boolean; status: string
  error: { message: string; retry: boolean } | null
  profiles: Profile[]; activeProfile: string; config: Config
  connection: { state: 'unknown' | 'busy' | 'online' | 'offline'; checks: Record<string, string> }
  generating: boolean
  stt?: {state:string;message:string;seconds:number|null}
  ai?: {state:string;message:string;seconds:number|null}
  audio: { recording: boolean; seconds: number; micOpen: boolean; sysOpen: boolean; micLevel: number; sysLevel: number }
  devices: { inputs: {id: number; name: string}[]; loopbacks: {id: number; name: string}[] }
  history: Entry[]
  ui: { theme: 'dark' | 'light' | 'system'; collapsed: boolean; mode: 'full' | 'compact'; topmost: boolean; split: number;questionFont?:number;answerFont?:number;compactQuestionCollapsed?:boolean }
}
export type Send = (action: string, payload?: object) => Promise<boolean>
export type Page = 'assistant' | 'profiles' | 'audio' | 'history' | 'settings' | 'diagnostics'
