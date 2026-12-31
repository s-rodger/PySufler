export type Availability = 'unknown' | 'busy' | 'online' | 'offline' | 'auth' | 'reachable'
export type ModelKind = 'chat' | 'unknown' | 'embedding' | 'rerank' | 'speech' | 'image' | 'other'
export interface ModelEntry { id: string; kind: ModelKind; stream?: boolean }
export interface Profile {
  id: string; name: string; scope: 'personal' | 'work'; provider: string; hasKey: boolean
  settings: { llm_api_type: string; llm_url: string; llm_model: string; temperature: number; max_tokens: number;
    llm_timeout: number; connect_timeout: number; stream_answers: boolean; auth_method?: string; spoken_answers?: boolean; ollama_think?: boolean; openwebui_chat_id?: string
    openai_reasoning?: '' | 'none' | 'low'
    meeting_owner?:string; meeting_role?:string; meeting_task_prefixes?:string }
  checks: Record<string, string>; models: string[]; gateway?:boolean; pairedHub?:boolean
  availability?: Availability; route?: 'direct' | 'hub'
  catalog?: ModelEntry[]; catalogKnown?: boolean; legacyCatalog?: boolean; modelError?: number | 'generation' | null
}
export interface Config {
  whisper_url: string; language: string; input_device: number | null; system_audio_device: number | null
  auto_system_loopback: boolean; mic_enabled: boolean; system_audio_enabled: boolean
  live_transcription: boolean; live_chunk_seconds: number; save_history: boolean; diagnostic_mode: boolean
  hotkey: string; buffer_minutes: number; chunk_seconds: number
}
export interface Entry { id: string; session: string; time: string; kind: 'question' | 'answer'; text: string; question?:string;rawQuestion?:string;model?:string;seconds?:number|string|null;channel?:string;sources?:{ref:string;name:string;location:string}[] }
export type MeetingMode = 'manual' | 'assisted' | 'automatic'
export interface MeetingQuestion {
  id: number | string; text: string; source: string; status: string
  answer?: string; sources?: (ToolSource | string)[]
}
export interface MeetingReference { id:string; quote:string; at:number|null; index?:number; source?:string; speaker?:string }
export interface MeetingEvent {
  id:string; kind:string; text:string; confirmed:boolean; ref:MeetingReference
  owner?:string; due?:string; tasks?:string[]
}
export interface MeetingIntelligence {
  events:MeetingEvent[]; tasks:string[]; selected:string; mentions?:MeetingReference[]
  topic?:MeetingEvent|null; highlights:MeetingEvent[]; turns:number
  recent?:MeetingReference[]
}
export interface MeetingState { mode: MeetingMode; status: string; questions: MeetingQuestion[]; summary: string; turns?:number; intelligence?:MeetingIntelligence }
export interface VoiceProfile {
  id: string; name: string; engine: string; url: string; model: string; voice: string; device: string
  volume: number; speed: number; auto: boolean; virtual: boolean; pcm_stream: boolean; pcm_rate: number; samples: number
  temperature?:number; top_p?:number; top_k?:number; repetition_penalty?:number; stream_chunk_size?:number
  seed?:number|null; pause_ms?:number; pronounce?:boolean; dictionary?:string
  piper_exe?:string; piper_model?:string; piper_warm?:boolean
}
export interface PronunciationRule {term:string; reading:string; context:string; stress:number; enabled:boolean}
export interface PronunciationSettings {
  enabled:boolean; accents:boolean; ipa:boolean; style:string; answer_style:string; ruaccent_url?:string; rules:PronunciationRule[]
  pause_style?:'preserve'|'deliberate'; silero_marks?:boolean
  expressive?:boolean; expressive_strength?:number; schema_compatible?:boolean
}
export type VoiceMode = 'brief'|'natural'|'owner'|'custom'
export interface SpeechState {
  active: string; profiles: VoiceProfile[]; state: string; message: string; devices: {id: string; name: string}[]
  queued?: number; synthesisSeconds?: number | null
  piperPick?: {kind:'piper_exe'|'piper_model'; path:string; request:string}
  pronunciation?:PronunciationSettings; pronunciationProfile?:string
  modes?:{active:VoiceMode;voices:Partial<Record<VoiceMode,string>>}
  sampleIds?: string[]; recordingSample?: boolean; recordingSeconds?: number
  work?:boolean; samplePeak?:number; sampleInfo?:{id:string;seconds:number}[]
  home?:{state:string;message:string;managed:boolean;checking:boolean;alias?:string;port?:number;pcm?:boolean;voices?:string[];device?:string;busy?:boolean;waiting?:number}
  catalog?: {engine:string;url:string;state:'checking'|'online'|'offline'|'unsupported';voices:string[];message?:string} | null
}
export interface Recording {
  active:boolean; paused:boolean; title:string; seconds:number; sources:string[]; micLevel:number; sysLevel:number
  playing:boolean; position:number; previewTrack:string
  application?:string
  smart?:boolean; smartListening?:boolean
}
export interface MeetingEntry {
  id:string; title:string; status:string; date:string; duration:number; tracks:Record<string,string>
  transcribed?:boolean; analyzed?:boolean
}
export interface CalendarSyncView {
  accounts:{id:string;name:string;provider:string;authorized:boolean;auto:boolean;interval:number;selected:string[];
    calendars:{id:string;name:string}[];checked:string;success:string;error:string;count:number}[]
  busy:string
  stage:string
  available:boolean
  error:string
}
export interface CalendarEvent {
  id:string; title:string; start:string; end:string; allDay:boolean; timeZone:string
  timeUncertain:boolean; invitees:string[]; platform:string; host:string
  sources?:string[]; series?:string
}
export interface Segment {text:string; speaker:string; start:number|null; end:number|null; at:number; overlap?:string[]; speaker_manual?:boolean; speaker_change?:boolean; stt_correction?:{raw:string;text:string}}
export interface Evidence {text:string;ref:number;refs?:number[];owner?:string;due?:string;at?:number}
export type MeetingStage = 'transcribe'|'diarize'|'align'|'dictionary'|'analyze'
export interface MeetingWorkflow {
  track:string; detail:string
  steps:Record<MeetingStage,{status:'pending'|'running'|'done'|'skipped'|'error'|'cancelled'|'review'|'interrupted';seconds?:number;reason?:string}>
}
export interface Minutes {
  summary:string; intro?:string; detail:string; model:string; discarded:number
  details:Evidence[]; decisions:Evidence[]; actions:Evidence[]; questions:Evidence[]; jira:Evidence[]; highlights?:Evidence[]
  milestones?:Evidence[]
}
export interface MeetingFile extends MeetingEntry {
  calendar?:CalendarEvent|null
  participants:string[]; segments:Segment[]; minutes?:Minutes|null; warnings:string[]; diarized:boolean; selection:string
  hasOriginal?:boolean; speakerCounts?:{speaker:string; first:number; intervals:number; seconds?:number|null}[]
  diarization_engine?:string; canUndoSpeaker?:boolean
  workflow?:MeetingWorkflow|null
  intelligence?:MeetingEvent[]
}
export interface MeetingProcessing {
  engine:''|'off'|'stt'|'sherpa'|'endpoint'|'pyannote'|'nemo'; speakers:number; threads:number; timeout:number
  min_speakers?:number; max_speakers?:number; threshold?:number; min_reaction?:number
  pyannote_python?:string; pyannote_model?:string; device?:'cpu'|'cuda'; overlap_policy?:'dominant'|'unknown'
  nemo_cli?:string; nemo_model?:string; nemo_onset?:number
  resource_mode?:'auto'|'quality'|'performance'|'economy'|'manual'
  gpu_reserve_mib?:number; allow_cpu_fallback?:boolean
  url:string; model:string; segmentation:string; embedding:string
  stt:string; llm:string; tts:string; hasKey:boolean; runtime:boolean
  modelStatus?:Partial<Record<'embedding'|'segmentation','unset'|'invalid'|'missing'|'selected'>>
}
export interface DictionaryEntry {term:string; kind:string; variants:string[]}
export interface MemoryDocument {id:string;name:string;location:string;text:string}
export interface MemoryFact {
  id:string; meeting:string; kind:string; title:string; day:string; text:string; owner:string; due:string
  due_date:string; task:string; project:string; status:string; confirmed:number; active:number; revision:number
  refs:{ref:number;at:number|null;quote:string;speaker?:string}[]; superseded_by?:string|null; proposed?:string
  documents?:MemoryDocument[]; conflict_fields?:string[]
  origins?:Pick<MemoryFact,'id'|'title'|'day'|'refs'>[]
  previous?:{text:string;owner:string;due:string;status:string}
  event?:string
}
export interface CalendarPreparation {
  event:string
  discussions:{id:string;title:string;date:string;match:'series'|'title'|'terms';excerpt?:string}[]
  groups:Record<string,MemoryFact[]>
  ai?:{text:string;items:MemoryFact[];status:string}
}
export interface MemoryView {
  items:MemoryFact[]; more:boolean; owner:string; fts:boolean; meetings:{id:string;title:string}[]
  overview?:Record<string,MemoryFact[]>
  preparationSources?:{name:string;location:string;text:string;kind:string;url?:string|null}[]
  counts?:Record<string,number>
  embeddings?:{url:string;model:string;api:string;enabled:boolean;hasKey:boolean}
  embeddingIndex?:{indexed:number;total:number}|null
  report?:{groups:Record<string,MemoryFact[]>;period:[string,string]}
  answer?:{text:string;items:MemoryFact[];local?:MemoryFact[];status?:string;candidates?:number;
    retrievalMs?:number;contextBytes?:number;firstMs?:number|null;elapsedMs?:number}
  detail?:{id:string;history:{revision:number;changed:string;snapshot:MemoryFact}[];
    related:MemoryFact[];linked:MemoryFact[];statusProposals:MemoryFact[];
    conflicts?:{item:MemoryFact;fields:string[]}[]}
}
export interface BatchJob {
  id:string; kind:string; title:string; meeting:string; status:string; message:string; seconds:number; stage?:string; engine?:string
}
export interface MeetingQueueState {
  running:boolean; items:BatchJob[]
  waitReason?:string
  active:{id:string;meeting:string;stage:string;message:string;seconds:number;
    engine?:string;waiting?:boolean;progress?:number|null}|null
  gpu:{freeMiB:number;totalMiB:number;loadPercent:number}|{unavailable:true}|null
}
export interface Library {
  items:MeetingEntry[]; current:MeetingFile|null; message:string; error:string; busy:string; folder:string
  codecs:{mp4:boolean;flac:boolean}; query:string
  processing?:MeetingProcessing|null
  applicationAudio?:boolean
  audioApplications?:{id:string;name:string;pid:number;active:boolean;browser:boolean;conference?:boolean}[]
  liveSpeakers?:{names:string[];source:string;from:number;to:number}|null
  calendarEvents?:CalendarEvent[]
  calendarSync?:CalendarSyncView
  calendarPreparation?:CalendarPreparation|null
  noticeScope?:string
  queue?:MeetingQueueState
  dictionary?:DictionaryEntry[]
  suggestions?:{index:number; before:string; after:string}[]
  speakerVoices?:{id:string; name:string; samples:number}[]
  voiceSuggestion?:{id:string; name:string; source:string; similarity:number}|null
  memory?:MemoryView|null
  memorySeek?:{index:number;at:number|null;nonce:number}|null
  answer?:{text:string;partial:boolean;sources:{id:string;title:string;at:number;ref:string;time:string;text:string}[];titles:{title:string;number:number;date:string}[]}|null
}
export interface UpdateState {
  repo:string; key:string; hasToken:boolean; local:boolean; busy:string; message:string; available:string
  versions:string[]; history:{action:string;version:string;time:string}[]
  current?:string; notes?:string; channel?:'stable'|'preview'
  automatic?:boolean; interval?:number; notify?:boolean
  autoDownload?:boolean; downloaded?:boolean; prepared?:boolean
  transfer?:{received:number|null;total:number|null;attempt:number}|null
  lastChecked?:number; retryAt?:number
}
export interface State {
  updates?:UpdateState
  conversation?:{speaker:string;text:string;channel:string}[]
  workspacePlan?:boolean
  generationUsage?:{limit?:number|null;completion?:number;estimatedVisible?:number;reasoning?:number;visible?:number;reasoningSeen?:boolean;limitReached?:boolean}|null
  answerCanContinue?:boolean
  documents?:{items:{id:string;name:string;count:number;limited:boolean;format?:string;size?:number;image?:boolean;project?:string;selected?:boolean}[];approved:boolean;busy:boolean;message:string;
    preview?:{id:string;index:number;count:number;name:string;location:string;text:string;image?:string}|null
    matches?:{docId:string;index:number;name:string;location:string}[];vision?:boolean;visionAvailable?:boolean
    sources:{docId:string;index:number;ref:string;name:string;location:string;text:string}[]}
  lookupStatus?:string
  dialogue?: boolean
  dialoguePhase?: string
  sttCorrection?: {raw:string; corrected:string; conflicts?:string[]}|null
  sttDictionary?: {request:string; rules?:string; raw?:string; corrected?:string; conflicts?:string[]}
  sttRetry?: boolean
  library?:Library
  diagnostics?:{
    version:string;commit:string;uptimeSeconds:number;profile:{scope:string;route:string}
    services:{ai:string;stt:string;tts:string;sourcesByState:Record<string,number>}
    capture:{assistant:boolean;meeting:boolean;paused:boolean;mic:boolean;sys:boolean;assistantSeconds:number|null;meetingSeconds:number|null}
    queue:{running:boolean;stage:string;counts:Record<string,number>}
    resources:{cpuThreads:number|null;audioBufferBytes:number|null;localGpu?:{freeMiB?:number;totalMiB?:number;loadPercent?:number}|null}
    latencySeconds:Record<string,number>;recentErrors:{code:string;at:number}[]
  }
  answerSource?:'llm'|'auto'|'memory'|'mixed'|'current'|'sources'|'copilot'|'calendar'
  memoryAuto?:boolean
  memoryAnswer?:{status:string;sources:MemoryFact[];degraded?:boolean;details?:boolean;copilot?:boolean;
    unavailable?:string[];copilotSources?:{kind:'external'|'current'|'calendar'|'history';title:string;text:string;historyId?:string;eventId?:string;
      received?:string;url?:string;source?:string;turn?:number;viaHub?:boolean;at?:number|null;ref?:string}[]}|null
  copilotAvailability?:{external:string[];turns:number;sources?:CopilotSource[]}
  preparation?:string[]|null
  firstRun?:boolean
  voiceQuestion?:boolean
  capture?:Recording
  gatewaySetup?: {id:string;revision:string}
  speech?: SpeechState
  meeting?: MeetingState
  sttProfiles?: {activeId: string; profiles: STTProfile[]; localStatus?: string; models?: LocalSTTModel[];
    transfer?: {id:string; state:string; received?:number; message?:string}|null}
  integrations?: {connections: MCPConnection[]; agentEnabled: boolean; events: AgentEvent[]; sources: ToolSource[]
    journal?:{time:string;tool:string;state:string}[]}
  about?: {version:string;commit:string;built_at:string}
  question: string; transcript: string; answer: string; questionEdited: boolean; status: string
  error: { message: string; retry: boolean } | null
  profiles: Profile[]; activeProfile: string; config: Config
  connection: { state: Availability; checks: Record<string, string> }
  generating: boolean
  stt?: {state:string;message:string;seconds:number|null}
  ai?: {state:string;message:string;seconds:number|null}
  audio: { recording: boolean; seconds: number; micOpen: boolean; sysOpen: boolean; micLevel: number; sysLevel: number }
  devices: { inputs: {id: number; name: string}[]; loopbacks: {id: number; name: string}[] }
  history: Entry[]
  ui: { theme: 'dark' | 'light' | 'system'; collapsed: boolean; mode: 'full' | 'compact'; topmost: boolean; split: number;questionFont?:number;answerFont?:number;compactQuestionCollapsed?:boolean;quickAnswers?:boolean;onboardingDone?:boolean;dialogueBarge?:boolean }
}
export interface CopilotSource {
  name:string; profile:string; state:string; checked?:string|null; reason:string
  tools:{id:string;name:string;selected:boolean;granted:boolean;canGrant:boolean}[]
}
export type Send = (action: string, payload?: object) => Promise<boolean>
export type Page = 'assistant' | 'meetings' | 'profiles' | 'audio' | 'voice' | 'mcp' | 'history' | 'settings' | 'diagnostics' | 'memory'

export interface STTSettings {
  stt_api_type?: 'whisper'|'idp'|'tinyasr'|'tinyasr_local'; stt_live_tiny_url?: string; stt_full_repass?:boolean; stt_corrections?:string; stt_diarize?:boolean
  stt_live_local?: boolean; stt_local_threads?: number; stt_local_model?: string; stt_local_context?: boolean
  stt_hint?: ''|'prompt'|'hotwords'; stt_word_times?:boolean
  whisper_url: string; stt_model: string; language: string; stt_timeout: number
  stt_connect_timeout?: number; chunk_seconds?: number
  live_chunk_seconds: number; live_transcription: boolean; stt_processing_mode?: 'live' | 'final'; stt_vad: boolean | null; stt_buffer_seconds: number
}
export interface STTProfile {id: string; name: string; scope: 'personal' | 'work'; settings: STTSettings; hasKey?:boolean}
export interface LocalSTTModel {id:string; languages:string[]; size:number; installed:boolean; bundled:boolean;
  revision:string; abi:number; license:string; licenseUrl:string}
export interface MCPTool {name: string; description: string; inputSchema: Record<string, unknown>; enabled: boolean; readOnly: boolean; autoRead?: boolean}
export interface MCPConnection {
  id: string; name: string; kind: 'http' | 'stdio' | 'hub'; url: string; command: string; args: string[]
  workspace: string; enabled: boolean; scope: 'personal' | 'work'; hasKey: boolean; state: string
  tools: MCPTool[]; error?: string; workspaces?: {id: string; name: string}[]
}
export interface AgentEvent {
  id?: string; stage?: string; state?: string; message?: string; requestId?: string
  tool?: string; arguments?: Record<string, unknown>; kind?: string; connection?: string; result?: unknown; readOnly?: boolean
  target?: Record<string,unknown>; digest?:string; description?:string
}
export interface ToolSource {id?: string; name?: string; title?: string; url?: string; tool?: string; connection?: string}
