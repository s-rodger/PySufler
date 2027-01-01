import { EditorTabs, EditorTabList, EditorTab, EditorPanel } from './EditorTabs'
import { GenerationLimit, validGenerationLimit } from './GenerationLimit'
import { useEffect, useRef, useState } from 'react'
import { Activity, ArrowLeft, ArrowUpRight, AudioLines, Check, CheckCircle2, ChevronRight, Circle, Copy, Expand,
  Headphones, History, Layers3, LoaderCircle, MessageSquare, Mic, Monitor, Moon, PanelLeftClose,
  PanelLeftOpen, Pin, Plus, RefreshCw, Search, Settings2, ShieldCheck, Sparkles, Square, Sun, Trash2, Volume2,
  CalendarDays, CodeXml, Cpu, Globe, Info, Network, Paperclip, Plug, X, XCircle, SlidersHorizontal, Pencil, Send as SendIcon, ArrowDownToLine } from 'lucide-react'
import type { Config, Page, Profile, Send, State } from './types'
import { Button, Combo, Confirm, Dialog, Field, IconButton, Section, Toggle, TooltipButton } from './components'
import { availabilityLabels, blockedModel, chatOptions, ModelCatalog, ProfileCard, throughHub } from './ModelCatalog'
import { HistoryPanel } from './HistoryPanel'
import { STTProfiles } from './STTProfiles'
import { Integrations, AgentContext, AgentConfirmation } from './Integrations'
import { Meetings, RecordingBar } from './Meetings'
import { MeetingMemory } from './MeetingMemory'
import { CalendarAccounts } from './CalendarAccounts'
import './preview2.css'
import './preview3.css'
import { ProviderTile } from './ProviderTile'
import { FirstRun } from './FirstRun'
import { MeetingControls } from './MeetingControls'
import { SpeechControls, Voice, voiceModes } from './Voice'
import './stage3.css'
import { useNative } from './useNative'
import { SafeMarkdown } from './Markdown'
import { CopilotSources } from './CopilotSources'
import { evidenceTime, LiveIntelligence } from './MeetingIntelligence'
import { DiagnosticsSummary } from './DiagnosticsSummary'
import { ServiceStatus, sourceState } from './Status'
import brandMark from '../../assets/brand/pysufler-mark.svg'
import { AboutDialog, AboutDetails } from './About'
import { Updates } from './Updates'
import { Workspace as ConversationWorkspace } from './Workspace'

const pages: {id: Page; title: string; icon: typeof Activity; subtitle: string}[] = [
  {id: 'assistant', title: 'Помощник', icon: MessageSquare, subtitle: 'Запись, вопрос и ответ AI'},
  {id: 'meetings', title: 'Совещания', icon: CalendarDays, subtitle: 'Записи, расшифровки и протоколы'},
  {id: 'connections', title: 'Подключения', icon: Plug, subtitle: 'Сервисы, модели и инструменты'},
  {id: 'calendar-connections', title: 'Календари', icon: CalendarDays, subtitle: 'Учётные записи и подписки'},
  {id: 'hub', title: 'Agent Hub', icon: Network, subtitle: 'Сопряжение и назначенные модели'},
  {id: 'profiles', title: 'AI-профили и модели', icon: Layers3, subtitle: 'Подключения и параметры генерации'},
  {id: 'audio', title: 'STT и аудио', icon: AudioLines, subtitle: 'Источники звука и распознавание'},
  {id: 'voice', title: 'Голос и TTS', icon: Volume2, subtitle: 'Синтез речи и устройство воспроизведения'},
  {id: 'mcp', title: 'MCP', icon: ShieldCheck, subtitle: 'Подключения, инструменты и источники Agent'},
  {id: 'history', title: 'История', icon: History, subtitle: 'Только записи выбранного профиля'},
  {id: 'settings', title: 'Настройки', icon: Settings2, subtitle: 'Оформление и приватность'},
  {id: 'diagnostics', title: 'Диагностика', icon: Activity, subtitle: 'Подключения и состояние сервисов'},
  {id: 'memory', title: 'Память', icon: Layers3, subtitle: 'Решения, поручения и источники'},
]
const mainOrder: Page[] = ['assistant','meetings','memory','history','connections','settings']
const mainPages = mainOrder.map(id=>pages.find(item=>item.id===id)!)
const connectionOrder: Page[] = ['profiles','audio','voice','calendar-connections','mcp','hub']
const connectionCategories = [
  {id:'profiles', label:'AI'}, {id:'audio', label:'Распознавание речи'}, {id:'voice', label:'Озвучивание'},
  {id:'calendar-connections', label:'Календари'}, {id:'mcp', label:'MCP'}, {id:'hub', label:'Agent Hub'},
] as const

const providers = [{id:'openwebui',label:'Open WebUI'}, {id:'ollama',label:'Ollama'}, {id:'openai',label:'OpenAI-compatible'},
  {id:'corporate',label:'LiteLLM · OpenAI API'}, {id:'rustingstrata',label:'RustingStrata'}, {id:'ollama_generate',label:'Ollama Generate'}]
const authTypes = [{id:'bearer', label:'Bearer'}, {id:'litellm', label:'X-LiteLLM-API-Key'},
  {id:'x-api-key', label:'X-API-Key'}, {id:'api-key', label:'API-Key'}]
const accessTypes = [{id:'direct', label:'Напрямую'}, {id:'hub', label:'AI Agent Hub v1'}]
const checkNames: Record<string,string> = {server:'Сервер',authorization:'Авторизация',models:'Модель',generation:'Обычный ответ',streaming:'Streaming',tools:'Tool calling'}
const clock = (seconds: number) => `${Math.floor(seconds / 60).toString().padStart(2,'0')}:${(seconds % 60).toString().padStart(2,'0')}`
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T
const providerName = (id: string) => id === 'hub' ? 'AI Agent Hub' : providers.find(p => p.id === id)?.label || id

const aiCards=[
  {id:'ollama',label:'Ollama',icon:Cpu,detail:'Локальная или удалённая модель'},
  {id:'openai',label:'OpenAI-compatible',icon:CodeXml,detail:'API OpenAI или совместимый сервис'},
  {id:'openwebui',label:'Open WebUI',icon:Globe,detail:'Модели из вашего Open WebUI'},
  {id:'hub',label:'AI Agent Hub',icon:Network,detail:'Назначенные модели и инструменты'},
  {id:'corporate',label:'LiteLLM',icon:Network,detail:'Модели через прокси LiteLLM'},
  {id:'rustingstrata',label:'RustingStrata',icon:Layers3,detail:'Совместимый клиент моделей'},
  {id:'ollama_generate',label:'Ollama Generate',icon:Cpu,detail:'Подключение через API генерации'},
] as const

function Connections({state, visit, pickAI}: {state:State;visit:(page:Page)=>void;pickAI:(id:string)=>void}) {
  const local = state.sttProfiles?.profiles.find(p=>p.id===state.sttProfiles?.activeId)
  const voice = state.speech?.profiles.find(p=>p.id===state.speech?.active)
  return <div className="connection-overview">
    <nav className="section-navigation overview-nav" aria-label="Категории подключений">
      {connectionCategories.map(category=><Button key={category.id} variant="ghost" onClick={()=>visit(category.id)}>{category.label}</Button>)}
    </nav>
    <section className="catalog-section"><header className="catalog-heading"><h2>Активные сервисы</h2></header>
    <div className="provider-grid configured-services">
      <ProviderTile icon={AudioLines} title={local?.name||'Распознавание речи'}
        detail={local?.settings.stt_api_type==='tinyasr_local'?'Встроенное распознавание без интернета':'Настройки движка и аудиовхода'}
        status={local?'Выбран':'Не настроено'} tone={local?'ready':'neutral'} onClick={()=>visit('audio')}/>
      <ProviderTile icon={Volume2} title={voice?.name||'Озвучивание'}
        detail={voice?.engine==='windows'?'Системный синтез Windows':'Голосовые профили и устройства'}
        status={voice?'Выбран':'Не настроено'} tone={voice?'ready':'neutral'} onClick={()=>visit('voice')}/>
      {!!state.profiles.length&&<ProviderTile icon={Sparkles} title="AI-подключения"
        detail={'Настроенные профили · '+state.profiles.length} onClick={()=>visit('profiles')}/>}
    </div></section>
    <section className="catalog-section"><header className="catalog-heading"><h2>Добавить AI-подключение</h2></header>
    <div className="provider-grid" aria-label="Каталог AI-провайдеров">
      {aiCards.map(card=><ProviderTile key={card.id} icon={card.icon} title={card.label} detail={card.detail}
        onClick={()=>card.id==='hub'?visit('hub'):pickAI(card.id)}/>)}
    </div></section>
  </div>
}

function CalendarConnections({state, send}: {state:State;send:Send}) {
  const sync=state.library?.calendarSync
  const [dialog,setDialog]=useState<Parameters<Parameters<typeof CalendarAccounts>[0]['confirm']>[0]>()
  return <div className="settings-content">
    <Section title="Учётные записи календаря">
      {sync?<CalendarAccounts view={sync} send={send} confirm={setDialog}/>:<p className="hint">Синхронизация недоступна.</p>}
    </Section>
    {dialog&&<Confirm title={dialog.title} variant={dialog.destructive?'danger':'primary'} confirm={dialog.action}
      onCancel={()=>setDialog(undefined)} onConfirm={()=>{setDialog(undefined);dialog.run()}}>{dialog.body}</Confirm>}
  </div>
}

function HubConnections({state,send,visit}: {state:State;send:Send;visit:(page:Page)=>void}) {
  const profiles=state.profiles.filter(p=>throughHub(p))
  return <div className="settings-content">
    <Section title="AI Agent Hub" action={<Button variant="primary" disabled={state.audio.recording||state.generating}
      onClick={()=>void send('hub:pair')}><Network size={16}/>Сопрячь</Button>}>
      {profiles.length?profiles.map(profile=><div key={profile.id} className="setting-row"><div>
        <strong>{profile.name}</strong><p>{profile.settings.llm_model||'Модель не выбрана'} · {availabilityLabels[profile.availability||'unknown']}</p>
      </div><Button onClick={()=>visit('profiles')}>Модели и параметры</Button></div>):
        <p className="hint">Hub не подключён. Прямые подключения к моделям доступны в категории AI.</p>}
    </Section>
  </div>
}

function Brand({collapsed = false, version}: {collapsed?: boolean;version?:string}) {
  const series=version?.match(/^\d+\.\d+/)?.[0]
  return <div className="brand"><img className="brand-symbol" src={brandMark} alt={collapsed?'PySufler':''}/>{!collapsed&&<div><strong><span className="brand-word">Py<span>Sufler</span></span>{series&&<span className="version">{series}</span>}</strong><small>Персональный помощник</small></div>}</div>
}
function Connection({state}: {state: State}) {
  const label = availabilityLabels[state.connection.state]
  return <span className={`connection ${state.connection.state}`} aria-live="polite" aria-atomic="true" title={label}><i/>{label}</span>
}
function Meter({value}: {value: number}) { return <span className="meter" aria-label={`Уровень ${Math.round(value * 100)}%`}>{Array.from({length:12},(_,i) => <i key={i} className={value * 12 > i ? 'lit' : ''}/>)}</span> }

function Assistant({state,send,question,setQuestion,request,openMemory,openCalendar}: {state:State;send:Send;question:string;
  setQuestion:(v:string)=>void;request:(details?:boolean)=>void;openMemory:()=>void;openCalendar:(id:string)=>void}) {
  const panel = useRef<HTMLDivElement>(null), answer = useRef<HTMLDivElement>(null), questionArea = useRef<HTMLTextAreaElement>(null)
  const [dialogConfirm,setDialogConfirm]=useState(false)
  const [dialogSources,setDialogSources]=useState(false)
  const [split,setSplit] = useState(state.ui.split)
  const compact=state.ui.mode==='compact', folded=compact&&!!state.ui.compactQuestionCollapsed
  const [tight,setTight]=useState(false)
  const [toolsOpen,setToolsOpen]=useState(false)
  useEffect(()=>{
    const media=window.matchMedia?.('(max-width: 740px), (max-height: 760px)')
    if(!media)return
    const update=()=>setTight(media.matches)
    update()
    media.addEventListener('change',update)
    return ()=>media.removeEventListener('change',update)
  },[])
  const source=state.answerSource||'llm'
  const [approveAuto,setApproveAuto]=useState(false)
  const [prepare,setPrepare]=useState(false)
  const [warm,setWarm]=useState(false)
  const copilot=source==='copilot'||source==='current'||source==='sources'
  const external=state.copilotAvailability?.external||[]
  const localTurns=state.meeting?.turns??state.copilotAvailability?.turns??0
  useEffect(()=>{setApproveAuto(false);setPrepare(false);setWarm(false)},[state.activeProfile])
  const recordHint=state.capture?.active?(state.audio.recording?
    'Остановить только суфлёр. Записью встречи можно управлять выше.':
    'Включить суфлёр и обработку звука через активный STT.'):undefined
  const splitRef=useRef(split)
  splitRef.current=split
  const followAnswer=useRef(true), wasGenerating=useRef(state.generating)
  useEffect(()=>setSplit(state.ui.split),[state.ui.split])
  useEffect(() => {
    if(state.generating&&!wasGenerating.current)followAnswer.current=true
    if(!state.generating&&(state.memoryAnswer||!wasGenerating.current))answer.current?.scrollTo({top:0,behavior:'instant'})
    else if(followAnswer.current)answer.current?.scrollTo({top:answer.current.scrollHeight,behavior:'instant'})
    wasGenerating.current=state.generating
  },[state.answer,state.generating,state.memoryAnswer])
  useEffect(() => { if(!state.questionEdited&&state.transcript)questionArea.current?.scrollTo({top:questionArea.current.scrollHeight,behavior:'instant'}) },[state.transcript])
  const updateSource = (key: 'mic_enabled' | 'system_audio_enabled', value: boolean) => void send('settings:save',{[key]:value})
  const captureLabel = (name:'mic'|'sys',fallback:string) =>
    state.capture?.active&&state.capture.sources.includes(name)?(state.capture.paused?'Пауза встречи':'Запись встречи'):fallback
  const deviceOptions = (sys:boolean) => [{id:'auto',label:sys?'Авто WASAPI':'По умолчанию'}, ...(sys?state.devices.loopbacks:state.devices.inputs).map(d=>({id:String(d.id),label:d.name}))]
  const moveSplit = (event: React.PointerEvent) => {
    event.currentTarget.setPointerCapture(event.pointerId)
    const target = event.currentTarget as HTMLElement
    const move = (e: PointerEvent) => { const r=panel.current!.getBoundingClientRect();splitRef.current=Math.max(25,Math.min(70,(e.clientY-r.top)/r.height*100));setSplit(splitRef.current) }
    const up = () => { target.removeEventListener('pointermove',move);target.removeEventListener('pointerup',up);void send('ui:update',{split:splitRef.current}) }
    target.addEventListener('pointermove',move);target.addEventListener('pointerup',up)
  }
  const questionActions=<div className="question-actions">{!state.dialogue&&<Button disabled={state.generating||(state.audio.recording&&!state.voiceQuestion&&(!state.audio.micOpen||source==='llm'))}
        onClick={async()=>{
          if(state.audio.recording&&!state.voiceQuestion){
            if(await send('intelligence:mic')&&folded)void send('ui:update',{compactQuestionCollapsed:false})
          }else void send('record:voiceQuestion')
        }}><Mic size={15}/>{state.audio.recording?(state.voiceQuestion?'Остановить вопрос':'Последняя реплика MIC'):'Голосовой вопрос'}</Button>}{state.generating?<Button variant="danger" onClick={()=>void send('answer:cancel')}>
        <Square size={14}/>Остановить AI <kbd>Esc</kbd></Button>:<Button variant="primary" disabled={!question.trim()||source==='llm'&&!state.profiles.find(p=>p.id===state.activeProfile)?.settings.llm_model.trim()}
        onClick={()=>request()}><Sparkles size={17}/>Получить ответ <kbd>Ctrl ↵</kbd></Button>}</div>
  return <div className={`assistant-page ${folded?'question-folded':''} ${tight||compact?'assistant-layout-tight':''}`} style={{'--question-font':`${state.ui.questionFont||17}px`,'--answer-font':`${state.ui.answerFont||17}px`} as React.CSSProperties}>
    <div className="assistant-body">
    <div className="assistant-tools-bar">
      <Button variant="ghost" aria-expanded={toolsOpen} aria-controls="assistant-tools"
        onClick={()=>setToolsOpen(!toolsOpen)}><ChevronRight size={15}/>Панели и устройства</Button>
      {state.documents&&<IconButton label="Прикрепить документ" disabled={state.generating||state.documents.busy||state.documents.items.length>=5}
        onClick={()=>{setToolsOpen(true);void send('document:add')}}><Paperclip size={16}/></IconButton>}
      {tight&&!compact&&<Button variant="ghost" onClick={()=>void send('window:mode')}><Expand size={15}/>Компактный режим</Button>}
      {!toolsOpen&&state.stt?.state==='error'&&<span className="failed" role="status">{state.stt.message}</span>}
      {!toolsOpen&&state.ai?.state==='error'&&<span className="failed" role="status">{state.ai.message}</span>}
      {!toolsOpen&&state.generating&&<span role="status">{state.ai?.state==='generating'?state.ai.message:'Генерация'}</span>}
    </div>
    <div className="assistant-voice-shortcuts" role="group" aria-label="Голосовые действия">
      {state.dialogue?<span role="status">{state.dialoguePhase||'Слушаю'}</span>:
        <Button disabled={state.audio.recording||!state.profiles.find(p=>p.id===state.activeProfile)?.settings.llm_model.trim()} title="Для живого диалога нужна модель AI" onClick={()=>setDialogConfirm(true)}><Headphones size={15}/>Живой диалог</Button>}
      {(!toolsOpen||compact)&&<div className="compact-sources" aria-label="Состояние источников звука">
        <span>MIC: {captureLabel('mic',sourceState(state.config.mic_enabled,state.audio.micOpen,state.audio.micLevel,state.audio.recording))}</span>
        <span>SYS: {captureLabel('sys',sourceState(state.config.system_audio_enabled,state.audio.sysOpen,state.audio.sysLevel,state.audio.recording))}</span>
      </div>}
    </div>
    <div id="assistant-tools" className="assistant-tools" hidden={!toolsOpen} onKeyDown={event=>{
      if(event.key==='Escape'&&!event.defaultPrevented&&!(event.target as HTMLElement).closest('[role=dialog]')){
        event.stopPropagation();setToolsOpen(false)
      }
    }}>
    <ServiceStatus state={state} send={send}/>
    <ConversationWorkspace key={'workspace:'+state.activeProfile} state={state} send={send}/>
    <AgentContext state={state}/>
    {state.meeting?.intelligence&&<LiveIntelligence key={'live:'+state.activeProfile} digest={state.meeting.intelligence}
      send={send} recording={state.audio.recording} processing={state.stt?.state==='processing'}
      busy={state.generating} compact={compact}
      owner={state.profiles.find(p=>p.id===state.activeProfile)?.settings.meeting_owner}
      role={state.profiles.find(p=>p.id===state.activeProfile)?.settings.meeting_role}
      onMic={async()=>{if(await send('intelligence:mic')&&folded)void send('ui:update',{compactQuestionCollapsed:false})}}/>}
    <div className="assistant-memory-controls" role="group" aria-label="Режим ответа">
      <Combo label="Источник ответа" value={source} disabled={state.generating}
        options={[{id:'llm',label:'Обычный ответ'},{id:'auto',label:'Автоматический ответ'},{id:'memory',label:'Память встреч'},
          {id:'current',label:'Текущее совещание'},{id:'calendar',label:'Календарь · локально'},{id:'sources',label:'Подключённые источники'},
          {id:'copilot',label:'Copilot'},{id:'mixed',label:'Память и знания модели'}]}
        onChange={mode=>void send('answer:source',{mode})}/>
      {(source==='memory'||source==='mixed')&&!compact&&<Button aria-pressed={!!state.memoryAuto} disabled={state.generating}
        onClick={()=>state.memoryAuto?void send('answer:memoryAuto',{enabled:false}):setApproveAuto(true)}>
        {state.memoryAuto?'Память по ходу встречи · вкл.':'Включить память по ходу встречи'}</Button>}
      {(state.library?.busy==='assistantMemory'||state.memoryAnswer)&&<small role="status">
        {state.library?.busy==='assistantMemory'?state.library.message:state.memoryAnswer?.status==='ready'?
          (state.generating?'Источники найдены':'Ответ получен'):state.memoryAnswer?.status==='cancelled'?'Операция отменена':
          state.memoryAnswer?.status==='error'?'Ошибка поиска':'Контекст недоступен'}
        {state.memoryAnswer?.degraded?' · доступен текстовый поиск':''}
      </small>}
      {copilot&&<IconButton label="Подготовить помощника" disabled={state.generating}
        onClick={()=>{setWarm(false);setPrepare(true)}}><RefreshCw size={16}/></IconButton>}
    </div>
    {(copilot||state.dialogue)&&<details className="copilot-availability">
      <summary>Доступные источники</summary>
      {source!=='sources'&&<small>Текущее совещание · {localTurns?localTurns+' реплик':'нет завершённых реплик'}</small>}
      {source==='copilot'&&<small>Локальная память · подтверждённые записи текущего профиля</small>}
      {source!=='current'&&<small>Разрешённые подключения · {external.length?external.join(', '):'нет подходящих инструментов'}</small>}
      {source==='copilot'&&<small>Общие знания · выбранная прямая модель, когда не требуются данные встречи</small>}
      {source!=='current'&&<CopilotSources key={state.activeProfile} sources={state.copilotAvailability?.sources||[]}
        busy={state.generating} send={send}/>}
    </details>}
    {copilot&&!!state.preparation?.length&&<ul className="copilot-checks" aria-label="Подготовка помощника">
      {state.preparation.map(check=><li key={check}>{check}</li>)}
    </ul>}
    {prepare&&<Confirm title="Подготовить помощника к совещанию?" variant="primary"
      onCancel={()=>setPrepare(false)} onConfirm={()=>{setPrepare(false);void send('copilot:prepare',{confirmed:true,warm})}}>
      <p>Проверяются STT, выбранная модель и каталоги первых трёх разрешённых подключений. Инструменты не вызываются.</p>
      <div className="setting-row"><span>Прогреть модель коротким тестовым запросом</span>
        <Toggle label="Прогреть LLM" checked={warm} onChange={setWarm}/></div>
    </Confirm>}
    {approveAuto&&<Confirm title="Использовать память по ходу встречи?" variant="primary"
      onCancel={()=>setApproveAuto(false)} onConfirm={()=>{setApproveAuto(false);void send('answer:memoryAuto',{enabled:true,confirmed:true})}}>
      <p>Если включено обнаружение вопросов, подтверждённые записи могут передаваться выбранному AI-профилю, а фрагменты для поиска по смыслу — настроенному сервису embeddings. Разрешение действует до смены профиля или режима ответа.</p>
    </Confirm>}
    {state.ui.mode !== 'compact' && <div className="source-toolbar">
      <div className="source-card"><div className="source-title"><Mic size={16}/><strong>MIC</strong><small>{sourceState(state.config.mic_enabled,state.audio.micOpen,state.audio.micLevel,state.audio.recording)}</small><Meter value={state.audio.micLevel}/><Toggle label="Включить MIC" checked={state.config.mic_enabled} disabled={state.audio.recording||state.capture?.active} onChange={v=>updateSource('mic_enabled',v)}/></div><Combo searchable label="Устройство микрофона" value={String(state.config.input_device ?? 'auto')} options={deviceOptions(false)} disabled={state.audio.recording||state.capture?.active} onChange={id=>void send('settings:save',{input_device:id==='auto'?null:Number(id)})}/></div>
      <div className="source-card"><div className="source-title"><Monitor size={16}/><strong>SYS</strong><small>{sourceState(state.config.system_audio_enabled,state.audio.sysOpen,state.audio.sysLevel,state.audio.recording)}</small><Meter value={state.audio.sysLevel}/><Toggle label="Включить SYS" checked={state.config.system_audio_enabled} disabled={state.audio.recording||state.capture?.active} onChange={v=>updateSource('system_audio_enabled',v)}/></div><Combo searchable label="Устройство системного звука" value={String(state.config.system_audio_device ?? 'auto')} options={deviceOptions(true)} disabled={state.audio.recording||state.capture?.active} onChange={id=>void send('settings:save',{system_audio_device:id==='auto'?null:Number(id)})}/></div>
    </div>}
    {(state.dialogue||state.sttRetry&&!state.audio.recording||state.generating&&state.lookupStatus)&&<div className="stage3-actions dialogue-controls">
      {state.dialogue&&<>
        <IconButton label="Повторить последний ответ" disabled={!state.answer||state.generating}
          onClick={()=>void send('dialogue:repeat')}><Volume2 size={15}/></IconButton>
        <IconButton label="Объяснить подробнее" disabled={!state.answer||state.generating||['playing','synthesizing'].includes(state.speech?.state||'')}
          onClick={()=>void send('dialogue:detail')}><MessageSquare size={15}/></IconButton>
        <IconButton label="Остановить ответ" disabled={!state.generating&&!['playing','synthesizing'].includes(state.speech?.state||'')}
          onClick={()=>void send('speech:stop')}><Square size={15}/></IconButton>
        {state.speech?.modes&&<Combo label="Голосовой режим диалога" value={state.speech.modes.active}
          options={voiceModes.filter(x=>x.id!=='owner'||!!state.speech?.modes?.voices.owner)}
          disabled={state.generating||['playing','synthesizing'].includes(state.speech.state)}
          onChange={active=>void send('speech:voiceModes',{...state.speech?.modes,active})}/>}
      </>}
      {!state.dialogue&&state.generating&&state.lookupStatus&&<span role="status">{state.lookupStatus}</span>}
      {state.sttRetry&&!state.audio.recording&&<>
        <Button onClick={()=>void send('stt:retry')}>Повторить распознавание</Button>
        <Button onClick={()=>void send('stt:exportRetryAudio')}>Сохранить WAV</Button>
      </>}
    </div>}
    {dialogConfirm&&<Confirm title="Начать живой диалог?" onCancel={()=>{setDialogConfirm(false);setDialogSources(false)}}
      onConfirm={()=>{setDialogConfirm(false);void send('record:dialogue',{confirmed:true,sources:dialogSources});setDialogSources(false)}}>
      <p>MIC будет записываться. Активный AI-профиль получает вопросы и ограниченный контекст этой сессии. Ответы озвучиваются выбранным голосом.</p>
      <div className="setting-row"><span>Перебивать ответ голосом</span>
        <Toggle label="Перебивать ответ голосом" checked={!!state.ui.dialogueBarge}
          onChange={dialogueBarge=>void send('ui:update',{dialogueBarge})}/></div>
      <div className="setting-row"><span>Память встреч и разрешённые MCP для этого диалога</span>
        <Toggle label="Разрешить память и MCP" checked={dialogSources} onChange={setDialogSources}/></div>
      {dialogSources&&<p>По соответствующему вопросу найденные сведения передаются активной прямой модели. MCP вызывает только операции с выданным разрешением на конкретный объект.</p>}
    </Confirm>}
    {state.meeting&&<MeetingControls key={'meeting:'+state.activeProfile} quick={!!state.ui.quickAnswers} meeting={state.meeting} recording={state.audio.recording}
      generating={state.generating} send={send} onSelect={async id=>{
        if(await send('meeting:select',{id})&&folded)void send('ui:update',{compactQuestionCollapsed:false})
      }}/>}
    </div>
    <div ref={panel} className="work-panels" style={{gridTemplateRows:folded?'44px 0 minmax(var(--afloor,160px),1fr)':compact?`minmax(var(--qfloor,95px),${split}fr) 10px minmax(var(--afloor,200px),${100-split}fr)`:`minmax(var(--qfloor,110px),${split}fr) 10px minmax(var(--afloor,160px),${100-split}fr)`}}>
      <section className="text-panel question-panel"><header><div><span className="panel-icon"><MessageSquare size={16}/></span><h2>Вопрос</h2>{compact&&<IconButton label={folded?'Развернуть вопрос':'Свернуть вопрос'} onClick={()=>void send('ui:update',{compactQuestionCollapsed:!folded})}><ChevronRight size={16}/></IconButton>}{state.audio.recording&&<span className="badge live">LIVE</span>}</div><div>{state.questionEdited&&state.transcript&&state.transcript!==question&&<IconButton label="Вставить распознанный текст" onClick={()=>void send('question:transcript')}><ArrowDownToLine size={16}/></IconButton>}<IconButton label="Копировать вопрос" disabled={!question} onClick={()=>void send('clipboard:copy',{field:'question'})}><Copy size={16}/></IconButton></div></header>
        <textarea ref={questionArea} aria-label="Вопрос помощнику" placeholder="Напишите вопрос или включите запись…" value={question} onChange={e=>{setQuestion(e.target.value);void send('question:set',{text:e.target.value})}}/>
        {state.sttCorrection&&!folded&&<details className="transcript-preview">
          <summary>{state.sttCorrection.conflicts?.length?'Уточните термин в вопросе':'Исправлено по словарю STT'}</summary>
          {!!state.sttCorrection.conflicts?.length&&<p role="status">Совпали разные правила для «{state.sttCorrection.conflicts.join('», «')}». Отредактируйте вопрос перед отправкой.</p>}
          <div><strong>Как распознано</strong><p>{state.sttCorrection.raw}</p><strong>После правки</strong><p>{state.sttCorrection.corrected}</p></div>
        </details>}
        {state.questionEdited&&state.transcript&&state.transcript!==question&&<details className="transcript-preview"><summary>Распознанная речь · ручной вопрос сохранён</summary><div>{state.transcript}</div></details>}
        {!folded&&questionActions}
      </section>
      <div className="split-handle" role="separator" aria-label="Изменить размеры панелей" aria-orientation="horizontal" aria-valuenow={Math.round(split)} tabIndex={0} data-split={split} onPointerDown={moveSplit} onKeyDown={e=>{if(['ArrowUp','ArrowDown'].includes(e.key)){e.preventDefault();const n=Math.max(25,Math.min(70,split+(e.key==='ArrowDown'?3:-3)));setSplit(n);void send('ui:update',{split:n})}}}><span/></div>
      <section className="text-panel answer-panel"><header><div><span className="panel-icon accent"><Sparkles size={16}/></span><h2>Ответ</h2>{state.generating&&<span className="badge"><LoaderCircle className="spin" size={12}/> Формируется</span>}</div><div className="speech-controls"><SpeechControls speech={state.speech} send={send} disabled={!state.answer||state.generating} compact={state.ui.mode==='compact'}/><IconButton label="Копировать ответ" disabled={!state.answer} onClick={()=>void send('clipboard:copy',{field:'answer'})}><Copy size={16}/></IconButton></div></header>
        <div ref={answer} onScroll={e=>{const el=e.currentTarget;followAnswer.current=el.scrollHeight-el.scrollTop-el.clientHeight<60}} className="answer-content" tabIndex={0} aria-label="Ответ помощника" aria-busy={state.generating} aria-live={state.generating?'off':'polite'}>{state.answer?<div className="prose"><SafeMarkdown text={state.answer} onCopy={text=>void send('clipboard:code',{text})}/>{state.generating&&<span className="cursor"/>}</div>:state.generating?<p className="hint" role="status">Ожидаю первый фрагмент ответа…</p>:<div className="answer-empty"><h3>{source==='llm'&&!state.profiles.find(p=>p.id===state.activeProfile)?.settings.llm_model?'Подключите AI, чтобы получать ответы.':'Ответ появится здесь'}</h3></div>}
          {state.generationUsage&&<details className="assistant-citations">
            <summary>Бюджет генерации{state.generationUsage.limitReached?' · исчерпан':''}</summary>
            <p>{[
              state.generationUsage.limit!=null?'Бюджет запроса: '+state.generationUsage.limit+' токенов':'Бюджет задаёт провайдер',
              state.generationUsage.completion!=null?'По данным провайдера: '+state.generationUsage.completion+' токенов':
                state.generationUsage.estimatedVisible!=null?'Видимый текст: ≈ '+state.generationUsage.estimatedVisible+' токенов (оценка по длине текста)':'',
              state.generationUsage.reasoning!=null?'Рассуждения '+state.generationUsage.reasoning:
                state.generationUsage.reasoningSeen?'Провайдер прислал рассуждения без счётчика':'',
              state.generationUsage.visible!=null?'Видимых токенов '+state.generationUsage.visible:'',
            ].filter(Boolean).join(' · ')}</p>
          </details>}
          {!!state.documents?.sources.length&&<details className="assistant-citations" open={!compact}>
            <summary>Фрагменты документов · {state.documents.sources.length}</summary>
            {state.documents.sources.map(row=><div key={row.ref}><button title={row.text} className="time-link"
              onClick={()=>void send('document:preview',{id:row.docId,index:row.index})}>
              [{row.ref}] {row.name} · {row.location}</button></div>)}
          </details>}
          {!!state.memoryAnswer?.sources.length&&<details className="assistant-citations" open={!compact}>
            <summary>Источники совещаний · {state.memoryAnswer.sources.length}</summary>
            {state.memoryAnswer.sources.map((row,index)=><div key={row.id}>{(row.origins||[row]).map(origin=>
              origin.refs.map(ref=><button type="button" className="time-link" key={origin.id+':'+ref.ref}
                title={ref.quote} disabled={state.generating} onClick={async()=>{if(await send('library:memorySource',{id:origin.id,ref:ref.ref}))openMemory()}}>
                {state.workspacePlan||state.answerSource==='auto'?'[M'+(index+1)+'] ':''}{origin.day.slice(0,10)} · {origin.title} · {ref.at===null?'реплика '+ref.ref:clock(Math.floor(ref.at))}
              </button>))}</div>)}
          </details>}
          {!!state.memoryAnswer?.copilotSources?.length&&<details className="assistant-citations copilot-evidence">
            <summary>Подробнее и источники · {state.memoryAnswer.copilotSources.length}</summary>
            {state.memoryAnswer.copilotSources.map((row,index)=><article key={index}>
              <strong>{row.title}{row.turn?' · реплика '+row.turn:''}{row.source?' · '+row.source.toUpperCase():''}
                {row.ref?' · '+(row.at==null?'':'≈ ')+evidenceTime(row.at):''}</strong>
              {row.received&&<small>Получено {new Date(row.received).toLocaleString('ru-RU')}{row.viaHub?' · через Hub, свежесть источника не подтверждена':''}</small>}
              <p>{row.text}</p>
              {row.historyId&&<button type="button" className="time-link"
                onClick={()=>void send('history:open',{id:row.historyId})}>Открыть разговор</button>}
              {row.eventId&&<button type="button" className="time-link" disabled={!!state.capture?.active}
                onClick={()=>openCalendar(row.eventId!)}>Открыть событие в календаре</button>}
              {row.url&&<button type="button" className="time-link" title={row.url}
                onClick={()=>void send('copilot:open',{index})}>Открыть источник <ArrowUpRight size={14}/></button>}
            </article>)}
          </details>}
          {!!state.memoryAnswer?.unavailable?.length&&<p className="copilot-unavailable" role="status">
            {state.memoryAnswer.status==='ready'?'Неполный результат':'Проверка недоступна'} · {state.memoryAnswer.unavailable.join(', ')}
          </p>}
        </div>
        <footer>{state.answerCanContinue&&!state.generating?<button className="time-link" type="button" onClick={()=>void send('answer:continue')}>Продолжить ответ</button>:
          (copilot||state.memoryAnswer?.copilot)&&state.answer&&!state.generating?<div className="copilot-answer-actions">
          <button type="button" className="time-link" onClick={()=>{
            const node=answer.current?.querySelector<HTMLDetailsElement>('.copilot-evidence,.assistant-citations')
            if(node){node.open=true;node.scrollIntoView({block:'nearest'})}
          }} disabled={!(state.memoryAnswer?.copilotSources?.length||state.memoryAnswer?.sources.length)}>Источники</button>
          <button type="button" className="time-link" disabled={!question.trim()} onClick={()=>request(true)}>Обновить</button>
          <button type="button" className="time-link" onClick={()=>{
            if(folded)void send('ui:update',{compactQuestionCollapsed:false})
            questionArea.current?.focus();questionArea.current?.select()
          }}>Уточнить</button>
        </div>:state.answer&&!state.generating&&(source==='llm'?state.ui.quickAnswers:state.memoryAnswer?.status==='ready'&&!state.memoryAnswer?.details)?
          <button className="time-link" disabled={!question.trim()} onClick={()=>request(true)}>Подробнее и источники<ArrowUpRight size={14}/></button>:
          <span>{state.generating?'Можно остановить в любой момент':'Проверьте ответ перед использованием'}</span>}
          <span>{state.answer.length.toLocaleString('ru-RU')} зн.</span></footer>
      </section>
    </div>
    </div>
    <div className="assistant-actions">
      <Button title={recordHint} variant={state.audio.recording||state.dialogue?'danger':''}
        disabled={!state.dialogue&&!state.audio.recording&&!state.config.mic_enabled&&!state.config.system_audio_enabled}
        onClick={()=>void send(state.dialogue?'record:dialogue':'record:toggle')}>
        {state.audio.recording?<Square size={14}/>:<Mic size={15}/>}
        {state.dialogue?'Завершить диалог':state.audio.recording?'Стоп записи':state.capture?.active?'Суфлёр':'Запись'} {clock(state.audio.seconds)}
      </Button>
      <IconButton label="Очистить" onClick={()=>{setQuestion('');void send('session:clear')}}
        disabled={!question&&!state.answer&&!state.generating}><Trash2 size={16}/></IconButton>
      <div className="spacer"/>
      {folded&&questionActions}
    </div>
  </div>
}

function Profiles({state,send,initialProvider}: {state:State;send:Send;initialProvider?:string}) {
  const activeProfile=state.profiles.find(p=>p.id===state.activeProfile)
  const [draft,setDraft] = useState<Profile|null>(null)
  const [query,setQuery] = useState(''), [wizard,setWizard] = useState(false)
  const [confirm,setConfirm] = useState<{title:string;action:()=>void}|null>(null)
  const [setup,setSetup]=useState(false)
  const original=state.profiles.find(p=>p.id===draft?.id)
  const gateway=state.profiles.find(p=>p.gateway)
  const prevSetup=useRef(state.gatewaySetup?.revision)
  const pendingNew = useRef<string[] | null>(null)
  useEffect(()=>{
    setDraft(draft=>draft?.id&&activeProfile?clone(activeProfile):draft)
  },[state.activeProfile])
  useEffect(()=>{
    if (draft) document.querySelector('.profile-detail')?.scrollIntoView?.({block:'start'})
  },[draft?.id])
  useEffect(()=>{
    if (!pendingNew.current) return
    const added = state.profiles.find(p => !pendingNew.current!.includes(p.id))
    if (added) {
      pendingNew.current = null
      setDraft(clone(added))
    }
  },[state.profiles])
  useEffect(()=>{
    if (state.gatewaySetup?.revision && prevSetup.current!==state.gatewaySetup.revision){
      prevSetup.current=state.gatewaySetup.revision
      const next=state.profiles.find(p=>p.id===state.gatewaySetup?.id)
      if(next)setDraft(clone(next))
    }
  },[state.gatewaySetup?.revision])
  const dirty=!!draft&&JSON.stringify(draft.settings)!==JSON.stringify(original?.settings)||!!draft&&(draft.name!==original?.name||draft.scope!==original?.scope)
  const edit = (profile:Profile) => {
    const open=()=>{setSetup(false);setDraft(clone(profile));setConfirm(null)}
    if(dirty)setConfirm({title:'Отменить несохранённые изменения?',action:open});else open()
  }
  const patch = (value:Partial<Profile>) => setDraft(previous=>previous?{...previous,...value}:null)
  const settings = (value:Partial<Profile['settings']>) => setDraft(previous=>previous?{...previous,settings:{...previous.settings,...value}}:null)
  const create = (provider:string) => {
    const local: Record<string,string> = {
      openai:'http://127.0.0.1:8000/v1', ollama:'http://127.0.0.1:11434',
      ollama_generate:'http://127.0.0.1:11434', openwebui:'http://127.0.0.1:3000',
      rustingstrata:'http://127.0.0.1:8080/v1',
    }
    const value:Profile={id:'',name:providerName(provider),scope:'personal',provider,hasKey:false,models:[],checks:{},settings:{llm_api_type:provider,llm_url:local[provider]||'',llm_model:'',temperature:0.2,max_tokens:0,llm_timeout:90,connect_timeout:10,stream_answers:true}}
    setSetup(true)
    setDraft(value)
  }
  useEffect(()=>{
    if(initialProvider)create(initialProvider)
  },[initialProvider])
  const add = () => {
    const show = () => {setConfirm(null);setDraft(null);setWizard(true)}
    if(dirty)setConfirm({title:'Отменить несохранённые изменения?',action:show})
    else show()
  }
  const viaHub = !!draft && throughHub(draft)
  const pairedHub = original?.pairedHub === true
  const locked = !!(draft?.gateway || original?.hasKey || pairedHub)
  const sameSource = original && draft && original.scope === draft.scope &&
    original.settings.llm_url === draft.settings.llm_url && original.settings.llm_api_type === draft.settings.llm_api_type &&
    (original.settings.auth_method || 'bearer') === (draft.settings.auth_method || 'bearer')
  const listing = sameSource ? original : undefined
  const unsupported = !!draft && blockedModel(listing, draft.settings.llm_model)
  const save = async () => {
    if (!draft || !validGenerationLimit(draft.settings.max_tokens,viaHub?512:undefined)) return
    if (!draft.id) pendingNew.current = state.profiles.map(p => p.id)
    const ok = await send('profile:save', {id:draft.id||undefined, name:draft.name.trim(), scope:draft.scope,
      settings:{...draft.settings, llm_model:draft.settings.llm_model.trim(), llm_url:draft.settings.llm_url.trim()}})
    if (!ok) pendingNew.current = null
    if (ok && draft.id) {setDraft(null);setSetup(false)}
  }
  return <div className="settings-frame profile-frame redesigned-ai"><div className="settings-scroll"><div className="redesigned-profile-content">{!draft&&<section className="profile-list"><header><h2>Подключения <span className="count">{state.profiles.length}</span></h2></header>
    <Button className="add-profile" variant="primary" onClick={add}><Plus size={16}/>Добавить подключение</Button>
    <div className="search"><Search size={16}/><input aria-label="Поиск профилей" placeholder="Найти профиль" value={query} onChange={e=>setQuery(e.target.value)}/></div>
    <div className="profile-cards">{state.profiles.filter(p =>
      [p.name, p.provider, providerName(p.provider), p.settings.llm_model, throughHub(p) ? 'Hub' : 'напрямую']
        .join(' ').toLowerCase().includes(query.toLowerCase())).map(p =>
      <ProfileCard key={p.id} profile={p} provider={p.gateway ? 'HTTPS-шлюз' : providerName(p.provider)}
        selected={false} active={p.id === state.activeProfile} onClick={() => edit(p)}/>)}</div>
    </section>}
    <div className="profile-detail">{draft?<><div className="editor-heading"><div><h2>{draft.id?draft.name:'Новый AI-профиль'}</h2></div>{dirty&&<span className="badge dirty">Не сохранено</span>}</div>
      {setup&&<div className="connection-progress" role="status">
        {!draft.id?'Укажите адрес и способ авторизации, затем сохраните подключение.':
          !listing?.models.length?'Если провайдер требует ключ, задайте его. Затем проверьте соединение и загрузите модели.':
            'Выберите разговорную модель и сохраните профиль.'}
      </div>}
      <EditorTabs defaultValue="connection" key={draft.id || 'new'} className="ai-editor">
      <EditorTabList aria-label="Настройки AI-профиля">
        <EditorTab value="connection">Подключение</EditorTab>
        <EditorTab value="model">Модель</EditorTab>
        <EditorTab value="answer">Параметры ответа</EditorTab>
      </EditorTabList>
      <EditorPanel value="connection">
      <div className="form-grid"><Field label="Название"><input value={draft.name} maxLength={80} onChange={e=>patch({name:e.target.value})}/></Field><Field label="Область"><Combo label="Область профиля" disabled={locked} value={draft.scope} options={[{id:'personal',label:'Личный'},{id:'work',label:'Рабочий'}]} onChange={scope=>patch({scope:scope as Profile['scope']})}/></Field>
      <Field label="Подключение"><Combo label="Способ подключения" disabled={locked} value={viaHub?'hub':'direct'}
        options={accessTypes} onChange={route=>{
          if ((route === 'hub') === viaHub) return
          patch({route:route as Profile['route']})
          settings({llm_api_type:route==='hub'?'hub':'openai', llm_url:'', auth_method:'bearer', llm_model:'', openwebui_chat_id:''})
        }}/></Field>
      {viaHub ? <Field label="Провайдер"><input value="AI Agent Hub · v1" readOnly/></Field>
        : <Field label="Провайдер"><Combo label="Тип провайдера" disabled={locked} value={draft.settings.llm_api_type}
          options={draft.gateway ? [{id:'corporate', label:'LiteLLM · OpenAI API'}, {id:'openai', label:'OpenAI-compatible'}] : providers}
          onChange={type=>{if(type!==draft.settings.llm_api_type)settings({llm_api_type:type, llm_url:'', llm_model:'', openwebui_chat_id:''})}}/></Field>}
      <Field label={viaHub?'Адрес Hub':'Адрес сервера'} help={viaHub?'Локальный HTTP или защищённый HTTPS.':'Адрес API без ключа и параметров.'}>
        <input aria-label="Адрес AI" readOnly={locked} placeholder={viaHub?'URL AI Agent Hub':'URL провайдера'}
          value={draft.settings.llm_url} onChange={e=>settings({llm_url:e.target.value})}/></Field>
      <Field label="Авторизация"><Combo label="Способ авторизации" value={draft.settings.auth_method||'bearer'}
        options={authTypes} disabled={locked||viaHub} onChange={auth_method=>settings({auth_method})}/></Field>
      </div>
      {pairedHub ? <div className="secret-card"><ShieldCheck size={22}/><div>
        <strong>Локальный допуск защищён Windows DPAPI</strong>
        <p>Профиль подключён через сопряжение. Обновите список после назначения модели в Hub.</p>
      </div><Button disabled={dirty||state.audio.recording||state.generating}
        onClick={()=>void send('hub:pair')}>Сопрячь повторно</Button></div> :
      <>{draft.gateway ? <p className="hint profile-help">Адрес, формат API и авторизация меняются в защищённом окне.</p>
        : locked && <p className="hint profile-help">Ключ привязан к адресу. Для смены провайдера или адреса удалите ключ и задайте его заново.</p>}
      <div className="secret-card"><ShieldCheck size={22}/><div><strong>{(original||draft).hasKey?'Ключ защищён Windows DPAPI':'API-ключ не задан'}</strong><p>Хранение в DPAPI для вашей учётной записи Windows.</p></div><Button disabled={!draft.id||dirty} title={!draft.id?'Сначала сохраните профиль':undefined} onClick={()=>void (draft.gateway?send('gateway:setup'):send('secret:edit',{id:draft.id}))}>{draft.gateway?'Настроить шлюз':(original||draft).hasKey?'Изменить':'Задать ключ'}</Button>{(original||draft).hasKey&&<IconButton label="Удалить ключ" onClick={()=>setConfirm({title:'Удалить ключ этого профиля?',action:()=>{void send('secret:remove',{id:draft.id});setConfirm(null)}})}><Trash2 size={16}/></IconButton>}</div>
      </>}
      <Field label="Подключение, с" help="Сколько ждать установления соединения с сервером."><input type="number" min={1} max={120} value={draft.settings.connect_timeout} onChange={e=>settings({connect_timeout:Number(e.target.value)})}/></Field>
      </EditorPanel>
      <EditorPanel value="model">
      <Section title="Каталог моделей" description={viaHub?'Модель назначается в Hub.':undefined}
        action={<Button disabled={!draft.id||dirty||original?.availability==='busy'} title={dirty?'Сохраните профиль перед запросом моделей':undefined}
          onClick={()=>void send('models:refresh',{id:draft.id})}><RefreshCw size={15}/>{setup?'Проверить и загрузить модели':'Обновить'}</Button>}>
        <div className="form-grid">
          <Field label="Выбрать из списка"><Combo label="Список моделей" searchable value={draft.settings.llm_model}
            options={chatOptions(listing)} onChange={model=>settings({llm_model:model})}/></Field>
          {!pairedHub&&<Field label="Указать модель вручную"><input aria-label="ID модели" placeholder="Точный идентификатор модели"
            value={draft.settings.llm_model} onChange={e=>settings({llm_model:e.target.value})}/></Field>}
        </div>
        <ModelCatalog profile={listing} selected={draft.settings.llm_model} select={model=>settings({llm_model:model})}/>
      </Section>
      {draft.settings.llm_api_type==='openwebui'&&<Field label="ID существующего чата (необязательно)"><input value={draft.settings.openwebui_chat_id||''} onChange={e=>settings({openwebui_chat_id:e.target.value})}/></Field>}
      {draft.id&&<Section title="Проверка возможностей" action={<Button disabled={dirty||unsupported||!draft.settings.llm_model.trim()||original?.availability==='busy'} onClick={()=>void send('connection:check',{id:draft.id})}><Activity size={15}/>Проверить API</Button>}><div className="profile-probes"><Button disabled={dirty} onClick={()=>void send('connection:probe',{id:draft.id})}>Доступность</Button><span>{availabilityLabels[original?.availability||'unknown']}</span></div><Checks checks={original?.checks||{}}/></Section>}
      </EditorPanel>
      <EditorPanel value="answer">
      <Section title="Параметры ответа"><div className="form-grid"><Field label="Разнообразие ответа" help="Температура генерации. Чем выше значение, тем разнообразнее формулировки."><input type="number" min={0} max={2} step={0.1} value={draft.settings.temperature} onChange={e=>settings({temperature:Number(e.target.value)})}/></Field><Field label="Ожидание данных, сек"><input type="number" min={5} max={1200} value={draft.settings.llm_timeout} onChange={e=>settings({llm_timeout:Number(e.target.value)})}/></Field></div><GenerationLimit key={draft.id+':'+draft.settings.llm_api_type} value={draft.settings.max_tokens}
        maximum={viaHub?512:undefined} change={max_tokens=>settings({max_tokens})}/><div className="setting-row"><div><strong>Потоковый ответ</strong></div><Toggle label="Потоковая генерация" checked={draft.settings.stream_answers} onChange={v=>settings({stream_answers:v})}/></div>
      <div className="setting-row"><div><strong>Ответ для устной речи</strong></div><Toggle title="Короткие фразы без сложной разметки. Озвучивание включается отдельно." label="Ответ для устной речи" checked={!!draft.settings.spoken_answers} onChange={spoken_answers=>settings({spoken_answers})}/></div>
      {draft.settings.llm_api_type==='openai'&&<Field label="Глубина рассуждений" help="Режимы none и low требуют поддержки reasoning_effort и max_completion_tokens на сервере.">
        <select value={draft.settings.openai_reasoning||''} onChange={e=>settings({openai_reasoning:e.target.value as ''|'none'|'low'})}>
          <option value="">По умолчанию у провайдера</option><option value="none">Отключить, если поддерживается</option><option value="low">Низкий</option>
        </select></Field>}
      <section className="editor-group"><h3>Профиль участника встречи</h3><div className="form-grid">
        <Field label="Имя для «Что поручили мне?»"><input maxLength={100} value={draft.settings.meeting_owner||''}
          onChange={e=>settings({meeting_owner:e.target.value})}/></Field>
        <Field label="Роль на встрече"><input maxLength={100} value={draft.settings.meeting_role||''}
          onChange={e=>settings({meeting_role:e.target.value})}/></Field>
        <Field label="Префиксы задач" help="Например, DEMO или TEST. Пустое поле принимает все префиксы. Ссылки вида group/project#12 поддерживаются отдельно."><input
          maxLength={400} value={draft.settings.meeting_task_prefixes||''}
          onChange={e=>settings({meeting_task_prefixes:e.target.value})}/></Field>
      </div></section>
      {draft.settings.llm_api_type==='ollama'&&<div className="setting-row"><div><strong>Рассуждения модели</strong><p>Могут увеличить задержку и расход токенов</p></div><Toggle label="Рассуждения Ollama" checked={!!draft.settings.ollama_think} onChange={v=>settings({ollama_think:v})}/></div>}
      </Section>
      </EditorPanel>
      </EditorTabs>
    </>:null}</div></div></div>
    {draft&&<div className="editor-footer">{draft.id&&<>{!pairedHub&&<IconButton label="Копировать профиль" onClick={()=>void send('profile:duplicate',{id:draft.id})}><Copy size={17}/></IconButton>}<IconButton label="Удалить профиль" disabled={state.profiles.length<2} onClick={()=>setConfirm({title:'Удалить профиль и его защищённый ключ?',action:()=>{void send('profile:delete',{id:draft.id});setDraft(null);setConfirm(null)}})}><Trash2 size={17}/></IconButton></>}<span className="spacer"/>{draft.id!==state.activeProfile&&draft.id&&<Button disabled={dirty||unsupported||state.audio.recording||!draft.settings.llm_model.trim()} onClick={()=>void send('profile:activate',{id:draft.id})}><Check size={15}/>Использовать</Button>}<Button onClick={()=>{setDraft(null);setSetup(false)}}>Отмена</Button><Button variant="primary" disabled={!dirty||unsupported||!draft.name.trim()||!draft.settings.llm_url.trim()||!validGenerationLimit(draft.settings.max_tokens,viaHub?512:undefined)} onClick={()=>void save()}>{setup&&!draft.id?'Сохранить подключение':'Сохранить профиль'}</Button></div>}
    {wizard&&<Dialog title="Добавить подключение" onClose={()=>setWizard(false)}>
      <div className="modal-content provider-options">
        <div className="provider-grid">
          {aiCards.filter(card=>card.id!=='hub').map(card=><ProviderTile key={card.id} icon={card.icon} title={card.label}
            detail={card.detail} onClick={()=>{setWizard(false);create(card.id)}}/>)}
          {!gateway&&<ProviderTile icon={ShieldCheck} title="HTTPS-шлюз" detail="Подключение с защищёнными реквизитами"
            onClick={()=>{setWizard(false);void send('gateway:setup')}}/>}
          <ProviderTile icon={Network} title="AI Agent Hub" detail="Подключение через сопряжение"
            disabled={state.audio.recording||state.generating} onClick={()=>{setWizard(false);void send('hub:pair')}}/>
        </div>
      </div>
    </Dialog>}
    {confirm&&<Confirm title={confirm.title} onCancel={()=>setConfirm(null)} onConfirm={confirm.action}>Действие затронет только выбранное подключение.</Confirm>}</div>
}

function Checks({checks}: {checks:Record<string,string>}) { return <div className="checks">{Object.entries(checkNames).map(([key,title])=><div key={key}><span className={`check-symbol ${checks[key]==='PASS'?'success':checks[key]==='FAIL'?'failed':''}`}>{checks[key]==='PASS'?<Check size={15}/>:checks[key]==='FAIL'?<X size={14}/>:<Circle size={12}/>}</span><span>{title}</span><small className={checks[key]==='PASS'?'success':''}>{checks[key]||'Не проверено'}</small></div>)}</div> }

function Audio({state,draft,setDraft,save,dirty,send}: ConfigPageProps & {send:Send}) {
  const locked=state.audio.recording||!!state.capture?.active
  const tracks=state.capture?.active&&!state.capture.paused?state.capture.sources:[]
  const update=(v:Partial<Config>)=>setDraft({...draft,...v})
  return <div className="settings-content settings-frame"><div className="settings-scroll"><STTProfiles key={state.activeProfile} state={state} send={send}/><div className="audio-device-settings"><Section title="Источники звука" description="Источники включаются независимо. Меняйте устройства до начала записи." action={<Button disabled={locked} onClick={()=>void send('devices:refresh')}><RefreshCw size={15}/>Устройства</Button>}>
    <div className="setting-row"><div><strong><Mic size={16}/> Микрофон</strong><p>{state.audio.micOpen?'Поток открыт':tracks.includes('mic')?'Запись встречи':'Захват выключен'}</p></div><Meter value={tracks.includes('mic')?state.capture!.micLevel:state.audio.micLevel}/><Toggle label="MIC в настройках" checked={draft.mic_enabled} disabled={locked} onChange={v=>update({mic_enabled:v})}/></div>
    <Field label="Устройство микрофона"><Combo searchable label="Аудиовход" value={String(draft.input_device??'auto')} disabled={locked} options={[{id:'auto',label:'Системное устройство по умолчанию'},...state.devices.inputs.map(d=>({id:String(d.id),label:d.name}))]} onChange={id=>update({input_device:id==='auto'?null:Number(id)})}/></Field>
    <div className="setting-row"><div><strong><Monitor size={16}/> Системный звук</strong><p>{state.audio.sysOpen?'WASAPI loopback открыт':tracks.includes('sys')?'Запись встречи':'Захват выключен'}</p></div><Meter value={tracks.includes('sys')?state.capture!.sysLevel:state.audio.sysLevel}/><Toggle label="SYS в настройках" checked={draft.system_audio_enabled} disabled={locked} onChange={v=>update({system_audio_enabled:v})}/></div>
    <Field label="Устройство loopback"><Combo searchable label="Аудиовыход loopback" disabled={locked} value={String(draft.system_audio_device??'auto')} options={[{id:'auto',label:'Автоматический WASAPI loopback'},...state.devices.loopbacks.map(d=>({id:String(d.id),label:d.name}))]} onChange={id=>update({system_audio_device:id==='auto'?null:Number(id)})}/></Field>
    <p className="inline-note"><Headphones size={15}/> SYS слышит выбранное устройство вывода. Предупредите участников о записи.</p></Section>
    </div>
    {!state.sttProfiles&&<Section title="Распознавание речи" description="Whisper работает отдельно от приложения."><ServiceStatus state={state} send={send} check/><Field label="Whisper endpoint"><input value={draft.whisper_url} onChange={e=>update({whisper_url:e.target.value})}/></Field><div className="form-grid"><Field label="Язык"><input value={draft.language} placeholder="ru" onChange={e=>update({language:e.target.value})}/></Field><Field label="Live-фрагмент, сек"><input type="number" min={1} max={30} value={draft.live_chunk_seconds} onChange={e=>update({live_chunk_seconds:Number(e.target.value)})}/></Field></div><div className="setting-row"><div><strong>Live-распознавание</strong><p>Промежуточный текст во время записи; полный результат после остановки</p></div><Toggle label="Live-распознавание" checked={draft.live_transcription} onChange={v=>update({live_transcription:v})}/></div></Section>}
    </div>
    {(dirty||!state.sttProfiles)&&<SaveBar dirty={dirty} disabled={locked} save={save} reset={()=>setDraft(clone(state.config))}/>}</div>
}
interface ConfigPageProps {state:State;draft:Config;setDraft:(c:Config)=>void;dirty:boolean;save:()=>void}
function SaveBar({dirty,save,reset,disabled=false}: {dirty:boolean;save:()=>void;reset:()=>void;disabled?:boolean}) { return <div className="save-bar"><span>{dirty?'Есть несохранённые изменения':'Все изменения сохранены'}</span><div><Button onClick={reset} disabled={!dirty}>Отменить</Button><Button variant="primary" disabled={!dirty||disabled} onClick={save}><Check size={15}/>Сохранить</Button></div></div> }
function Settings({state,draft,setDraft,dirty,save,send}:ConfigPageProps&{send:Send}) {
  const [query,setQuery]=useState('')
  const match=(text:string)=>text.toLowerCase().includes(query.toLowerCase())
  const appearance=match('оформление тема светлая тёмная системная поверх окно размер шрифт текст'), privacy=match('приватность история хранение данные диагностика логи'), interaction=match('горячая клавиша буфер работа поведение'), about=match('о программе версия commit сборка pysufler')
  return <div className="settings-content settings-frame"><div className="settings-scroll"><div className="search setting-search"><Search size={17}/><input aria-label="Поиск настроек" placeholder="Найти настройку…" value={query} onChange={e=>setQuery(e.target.value)}/>{query&&<IconButton label="Очистить поиск" onClick={()=>setQuery('')}><X size={15}/></IconButton>}</div>
    {appearance&&<Section title="Оформление"><div className="form-grid"><Field label={`Текст вопроса: ${state.ui.questionFont||17} px`}><input aria-label="Размер текста вопроса" type="range" style={{'--range-progress':`${((state.ui.questionFont||17)-14)/14*100}%`} as React.CSSProperties} min={14} max={28} value={state.ui.questionFont||17} onChange={e=>void send('ui:update',{questionFont:Number(e.target.value)})}/></Field><Field label={`Текст ответа: ${state.ui.answerFont||17} px`}><input aria-label="Размер текста ответа" type="range" style={{'--range-progress':`${((state.ui.answerFont||17)-14)/14*100}%`} as React.CSSProperties} min={14} max={28} value={state.ui.answerFont||17} onChange={e=>void send('ui:update',{answerFont:Number(e.target.value)})}/></Field></div><div className="theme-grid">{([{id:'dark',label:'Тёмная',icon:Moon},{id:'light',label:'Светлая',icon:Sun},{id:'system',label:'Системная',icon:Monitor}] as const).map(t=><button key={t.id} className={`theme-option ${state.ui.theme===t.id?'selected':''}`} onClick={()=>void send('ui:update',{theme:t.id})}><t.icon size={22}/><span>{t.label}</span>{state.ui.theme===t.id&&<Check size={14}/>}</button>)}</div><div className="setting-row"><div><strong>Всегда поверх окон</strong><p>Работает и в компактном режиме</p></div><Toggle label="Поверх остальных окон" checked={state.ui.topmost} onChange={v=>void send('ui:update',{topmost:v})}/></div></Section>}
    {privacy&&<Section title="Приватность и хранение"><div className="setting-row"><div><strong>Сохранять историю</strong><p>Расшифровки и завершённые ответы — отдельно для каждого профиля</p></div><Toggle label="Сохранять историю" checked={draft.save_history} onChange={v=>setDraft({...draft,save_history:v})}/></div><div className="setting-row"><div><strong>Техническая диагностика</strong><p>Без текста разговоров, ответов и API-ключей</p></div><Toggle label="Техническая диагностика" checked={draft.diagnostic_mode} onChange={v=>setDraft({...draft,diagnostic_mode:v})}/></div><p className="inline-note"><ShieldCheck size={16}/> Ключи остаются в Python/DPAPI. Хранение на стороне AI-сервера настраивается отдельно.</p></Section>}
    {interaction&&<Section title="Работа с приложением"><div className="form-grid"><Field label="Горячая клавиша CLI" hint="В desktop используйте Ctrl+Enter и Esc."><input value={draft.hotkey} onChange={e=>setDraft({...draft,hotkey:e.target.value})}/></Field><Field label="Буфер CLI, минут"><input type="number" min={1} max={120} value={draft.buffer_minutes} onChange={e=>setDraft({...draft,buffer_minutes:Number(e.target.value)})}/></Field></div><div className="shortcut-row"><kbd>Ctrl ↵</kbd><span>Получить ответ</span><kbd>Esc</kbd><span>Остановить AI</span><kbd>Ctrl ,</kbd><span>Настройки</span></div></Section>}
    {state.updates&&match('центр обновлений обновления github токен подпись откат версия')&&<Updates state={state.updates} send={send}/>}
    {!appearance&&!privacy&&!interaction&&!about&&!(state.updates&&match('центр обновлений обновления github токен подпись откат версия'))&&<div className="detail-empty"><Search size={30}/><h3>Таких настроек нет</h3><Button onClick={()=>setQuery('')}>Сбросить поиск</Button></div>}
    {about&&<Section title="О программе"><div className="about-inline"><AboutDetails info={state.about}/></div></Section>}
    </div>
    <SaveBar dirty={dirty} disabled={!!state.capture?.active||state.audio.recording} save={save} reset={()=>setDraft(clone(state.config))}/></div>
}

function Diagnostics({state,send}: {state:State;send:Send}) {
  const active=state.profiles.find(p=>p.id===state.activeProfile)
  return <div className="settings-content"><DiagnosticsSummary state={state} send={send}/><Section title="Проверка STT"><ServiceStatus state={state} send={send} check/><p className="hint">Отправляется встроенный синтетический фрагмент, без записи микрофона.</p></Section>{active&&<Section title="Проверка AI-подключения" description="«Доступность» запрашивает каталог. Проверка генерации отправляет синтетические вопросы." action={<Button variant="primary" disabled={state.connection.state==='busy'} onClick={()=>void send('connection:probe')}><RefreshCw size={16} className={state.connection.state==='busy'?'spin':''}/>Доступность</Button>}><div className="diagnostic-profile"><span className="provider-symbol"><Layers3 size={24}/></span><div><h3>{active.name}</h3><p>{throughHub(active)?'AI Agent Hub v1':`Напрямую · ${providerName(active.provider)}`} <Connection state={state}/></p></div><span className="model-pill" title={active.settings.llm_model}>{active.settings.llm_model}</span></div><Button onClick={()=>void send('connection:check')}>Проверить генерацию, streaming и tools</Button><Checks checks={active.checks}/></Section>}
    <Section title="Состояние сессии"><div className="diagnostic-grid"><div><Mic size={20}/><span>Микрофон</span><strong>{state.audio.micOpen?'Поток открыт':'Выключен'}</strong><Meter value={state.audio.micLevel}/></div><div><Monitor size={20}/><span>Системный звук</span><strong>{state.audio.sysOpen?'WASAPI открыт':'Выключен'}</strong><Meter value={state.audio.sysLevel}/></div><div><Activity size={20}/><span>Генерация</span><strong>{state.generating?'AI отвечает':'Нет запроса'}</strong></div></div></Section><div className="notice"><ShieldCheck size={18}/><span>Tool calling проверяется без исполнения функций. Доступность модели не означает поддержку streaming или tools.</span></div></div>
}

export function Workspace({state,send}: {state:State;send:Send}) {
  const active=state.profiles.find(p=>p.id===state.activeProfile)
  const aiReady=!!active?.settings.llm_model.trim() && !!active.settings.llm_url.trim()
  const [providerPick,setProviderPick]=useState<{id:string;serial:number}>()
  const [calendarFocus,setCalendarFocus]=useState<{id:string}>()
  const [aboutOpen,setAboutOpen]=useState(false)
  const [firstRunOpen,setFirstRunOpen]=useState(!!state.firstRun&&!state.ui.onboardingDone)
  const finishOnboarding=(done:boolean)=>{setFirstRunOpen(false);if(done)void send('ui:update',{onboardingDone:true})}

  const [memoryConsent,setMemoryConsent]=useState<{question:string;details:boolean}|null>(null)
  const [visitUpdates,setVisitUpdates]=useState(false)
  const [updatesNavigation,setUpdatesNavigation]=useState(0)
  const [page,setPage]=useState<Page>('assistant'),[question,setQuestion]=useState(state.question),[draft,setDraft]=useState(clone(state.config))
  const welcome=firstRunOpen&&!!state.firstRun&&!state.ui.onboardingDone&&page==='assistant'&&state.ui.mode!=='compact'
  const inConnections=page==='connections'||connectionOrder.includes(page)
  const rootPage=inConnections?'connections':page==='diagnostics'?'settings':page

  const previousConfig=useRef(JSON.stringify(state.config)), editing=useRef(false), questionRef=useRef(question)
  const dirty=JSON.stringify(draft)!==JSON.stringify(state.config), compact=state.ui.mode==='compact'
  questionRef.current=question
  useEffect(()=>{if(!editing.current)setQuestion(state.question)},[state.question])
  useEffect(()=>{editing.current=false;setQuestion(state.question);setMemoryConsent(null)},[state.activeProfile])
  useEffect(()=>{
    if(!visitUpdates||page!=='settings'||compact)return
    const section=document.getElementById('update-center')
    section?.scrollIntoView?.({block:'start'});section?.focus()
    setVisitUpdates(false)
  },[visitUpdates,page,compact])
  useEffect(()=>{const next=JSON.stringify(state.config);if(next!==previousConfig.current){if(JSON.stringify(draft)===previousConfig.current)setDraft(clone(state.config));previousConfig.current=next}},[state.config])
  useEffect(()=>{
    const query=window.matchMedia?.('(prefers-color-scheme: dark)')
    const apply=()=>document.documentElement.dataset.theme=state.ui.theme==='system'?(query?.matches?'dark':'light'):state.ui.theme
    apply();query?.addEventListener('change',apply);return()=>query?.removeEventListener('change',apply)
  },[state.ui.theme])
  const request=(details=false)=>{
    const text=questionRef.current.trim()
    if(!text||state.generating||!aiReady&&(!state.answerSource||state.answerSource==='llm'))return
    if(!state.answerSource||state.answerSource==='llm'||state.answerSource==='auto'||state.answerSource==='current'||state.answerSource==='calendar'){
      void send('answer:request',details?{question:text,details:true}:{question:text})
    }else if((state.answerSource==='sources'||state.answerSource==='copilot')&&
             state.copilotAvailability?.sources?.some(source=>source.tools.some(tool=>tool.granted))){
      void send('answer:request',{question:text,details}).then(ok=>{if(!ok)setMemoryConsent({question:text,details})})
    }else setMemoryConsent({question:text,details})
  }
  useEffect(()=>{const keys=(e:KeyboardEvent)=>{if(document.querySelector('[role=dialog],.popover')||e.defaultPrevented)return;if((page==='assistant'||compact)&&e.ctrlKey&&e.key==='Enter'){e.preventDefault();request()}if(e.key==='Escape'&&state.generating){e.preventDefault();void send('answer:cancel')}if(e.ctrlKey&&e.key===','){e.preventDefault();setPage('settings')}};window.addEventListener('keydown',keys);return()=>window.removeEventListener('keydown',keys)},[state.generating,state.answerSource,send,page,compact,aiReady])
  const archive=state.capture?.active&&!state.capture.paused?state.capture:null
  const updateVersion=state.updates?.available
  const dismissUpdate=()=>{if(updateVersion)void send('update:dismiss',{version:updateVersion})}
  const openUpdates=()=>{dismissUpdate();setPage('settings');setVisitUpdates(true);setUpdatesNavigation(n=>n+1);if(compact)void send('window:mode')}
  const showUpdate=updateVersion&&state.updates?.notify&&!compact&&!state.capture?.active&&!state.audio.recording
    &&!state.generating&&!state.dialogue&&!state.integrations?.events.some(e=>e.state==='confirmation_required')
  const captureStatus=state.audio.recording?
    (archive?'Запись встречи и суфлёр':'Суфлёр слушает'):
    archive?'Запись встречи':state.capture?.paused?'Запись встречи на паузе':state.status
  const current=pages.find(p=>p.id===page)!
  const save=async()=>{if(await send('settings:save',draft))setDraft(clone(draft))}
  return <><div className={`app-shell ${state.ui.collapsed?'collapsed':''} ${compact?'compact':''}`}>
    {!compact&&<aside className="sidebar"><Brand collapsed={state.ui.collapsed} version={state.about?.version}/><nav aria-label="Основная навигация">{mainPages.map(item=><TooltipButton key={item.id} aria-current={rootPage===item.id?'page':undefined} title={item.title} aria-label={item.title} className={rootPage===item.id?'active':''} onClick={()=>setPage(item.id)}><item.icon size={19}/><span>{item.title}</span>{dirty&&['settings','connections'].includes(item.id)&&<i className="dirty-dot"/>}</TooltipButton>)}</nav><div className="sidebar-bottom"><TooltipButton className="collapse-button" title={state.ui.collapsed?'Развернуть навигацию':'Свернуть навигацию'} onClick={()=>void send('ui:update',{collapsed:!state.ui.collapsed})} aria-label={state.ui.collapsed?'Развернуть навигацию':'Свернуть навигацию'}>{state.ui.collapsed?<PanelLeftOpen size={18}/>:<PanelLeftClose size={18}/>}<span>Свернуть панель</span></TooltipButton></div></aside>}
    <main className="main-area">{welcome?<FirstRun inline state={state} visit={setPage} close={finishOnboarding}/>:<><header className="page-header"><div>{compact?<Brand collapsed/>:<><h1>{current.title}</h1><p>{current.subtitle}</p></>}</div><div className="header-actions">{!compact&&(page==='settings'||(state.firstRun&&!state.ui.onboardingDone))&&<IconButton label="Мастер настройки" onClick={()=>setFirstRunOpen(true)}><Settings2 size={18}/></IconButton>}
      {state.updates&&<IconButton label={updateVersion?'Центр обновлений. Доступна '+updateVersion:'Центр обновлений'} onClick={openUpdates}
        className="update-icon"><ArrowDownToLine size={17}/>{updateVersion&&<i className="update-dot" aria-hidden="true"/>}</IconButton>}
      <IconButton label="О программе" onClick={()=>setAboutOpen(true)}><Info size={18}/></IconButton><IconButton label={compact?'Развернуть рабочее окно':'Компактный суфлёр'} onClick={()=>void send('window:mode')}><Expand size={18}/></IconButton><IconButton label="Поверх других окон" onClick={()=>void send('ui:update',{topmost:!state.ui.topmost})}><Pin size={17} className={state.ui.topmost?'accent-text':''}/></IconButton><IconButton label="Переключить тему" onClick={()=>void send('ui:update',{theme:state.ui.theme==='light'?'dark':'light'})}>{state.ui.theme==='light'?<Moon size={18}/>:<Sun size={18}/>}</IconButton></div></header>
      {showUpdate&&<div className="update-notice"><span role="status">Доступна версия {updateVersion}</span><div className="voice-actions">
        <Button onClick={openUpdates}>Что нового</Button><Button onClick={dismissUpdate}>Позже</Button>
      </div></div>}
      {state.capture?.active&&<RecordingBar capture={state.capture} send={send} visit={()=>{setPage('meetings');if(compact)void send('window:mode')}}/>}
      {(page==='assistant'||compact)&&(!active?<div className="connection-bar assistant-ai-empty"><span className="surface-icon"><Sparkles size={20}/></span><div><strong>AI не настроен</strong><small>Запись и распознавание доступны.</small></div><Button variant="primary" onClick={()=>{setProviderPick(undefined);setPage('profiles');if(compact)void send('window:mode')}}>Подключить AI</Button></div>:<div className="connection-bar"><Combo label="Активный AI-профиль" value={state.activeProfile} disabled={state.audio.recording||state.capture?.active} options={[{id:'',label:'Без AI'},...state.profiles.filter(p=>p.id===state.activeProfile||(p.settings.llm_model.trim()&&!blockedModel(p,p.settings.llm_model))).map(p=>({id:p.id,label:p.name,description:`${throughHub(p)?'AI Agent Hub':providerName(p.provider)} · ${p.scope==='work'?'рабочий':'личный'} · ${availabilityLabels[p.availability||'unknown']}`}))]} onChange={id=>void send('profile:activate',{id})}/><Combo label="Активная модель" searchable value={active.settings.llm_model} disabled={state.audio.recording||state.capture?.active} options={chatOptions(active)} onChange={model=>void send('model:select',{model})}/>{aiReady?<Connection state={state}/>:<Button variant="ghost" onClick={()=>{setProviderPick(undefined);setPage('profiles');if(compact)void send('window:mode')}}>Выбрать модель</Button>}<IconButton label="Проверить подключение" onClick={()=>void send('connection:probe')} disabled={state.connection.state==='busy'}><RefreshCw size={16} className={state.connection.state==='busy'?'spin':''}/></IconButton></div>)}
      {state.error&&<div className="error-banner" role="alert"><XCircle size={18}/><span>{state.error.message}</span><Button variant="ghost" onClick={()=>{setPage('diagnostics');if(compact)void send('window:mode')}}>Диагностика</Button>{state.error.retry&&<Button onClick={()=>void send('error:retry')}>Повторить</Button>}<IconButton label="Скрыть ошибку" onClick={()=>void send('error:dismiss')}><X size={16}/></IconButton></div>}
      {!compact&&inConnections&&page!=='connections'&&<nav className="section-navigation" aria-label="Категории подключений">
        <IconButton label="Все подключения" onClick={()=>setPage('connections')}><ArrowLeft size={17}/></IconButton>
        {connectionCategories.map(category=><Button key={category.id} aria-current={page===category.id?'page':undefined}
          variant={page===category.id?'primary':'ghost'} onClick={()=>{setProviderPick(undefined);setPage(category.id)}}>{category.label}</Button>)}
      </nav>}
      {!compact&&rootPage==='settings'&&<nav className="section-navigation" aria-label="Разделы настроек">
        <Button variant={page==='settings'?'primary':'ghost'} onClick={()=>setPage('settings')}>Общие</Button>
        <Button variant={page==='diagnostics'?'primary':'ghost'} onClick={()=>setPage('diagnostics')}>Диагностика</Button>
      </nav>}
      <div className={`page-content ${page==='assistant'||compact?'is-assistant':''}`} onFocusCapture={e=>{if((e.target as HTMLElement).tagName==='TEXTAREA')editing.current=true}} onBlurCapture={e=>{if((e.target as HTMLElement).tagName==='TEXTAREA')editing.current=false}}>
        {state.library&&<Meetings key={state.activeProfile} visible={page==='meetings'&&!compact} calendarFocus={calendarFocus} state={state} send={send}/>}
        {(page==='assistant'||compact)?<Assistant state={state} send={send} question={question} setQuestion={setQuestion} request={request} openMemory={()=>{setPage('meetings');if(compact)void send('window:mode')}} openCalendar={id=>{setCalendarFocus({id});setPage('meetings');if(compact)void send('window:mode');void send('library:calendarPrepare',{id})}}/>:page==='meetings'?null:page==='memory'?<MeetingMemory key={state.activeProfile} state={state} send={send} visit={()=>setPage('meetings')}/>:page==='connections'?<Connections state={state} visit={p=>{setProviderPick(undefined);setPage(p)}} pickAI={id=>{setProviderPick({id,serial:Date.now()});setPage('profiles')}}/>:page==='calendar-connections'?<CalendarConnections key={state.activeProfile} state={state} send={send}/>:page==='hub'?<HubConnections state={state} send={send} visit={setPage}/>:page==='profiles'?<Profiles key={providerPick?.serial||'profiles'} initialProvider={providerPick?.id} state={state} send={send}/>:page==='audio'?<Audio state={state} draft={draft} setDraft={setDraft} dirty={dirty} save={()=>void save()} send={send}/>:page==='settings'?<Settings key={updatesNavigation} state={state} draft={draft} setDraft={setDraft} dirty={dirty} save={()=>void save()} send={send}/>:page==='voice'&&state.speech?<Voice key={state.activeProfile} speech={state.speech} send={send} inputs={state.devices.inputs} mic={state.config.input_device} meeting={state.audio.recording||!!state.capture?.active}/>:page==='mcp'?<Integrations key={state.activeProfile} state={state} send={send}/>:page==='history'?<HistoryPanel state={state} send={send} onOpen={()=>setPage('assistant')}/>:<Diagnostics state={state} send={send}/>}
      </div><footer className="status-bar"><span className={`dot ${state.audio.recording||archive?'recording':''}`}/><span title={captureStatus}>{captureStatus}</span><div className="spacer"/><span className={state.audio.micOpen||archive?.sources.includes('mic')?'source-active':''}>MIC</span><span className={state.audio.sysOpen||archive?.sources.includes('sys')?'source-active':''}>SYS</span></footer></>}</main>
  </div>{firstRunOpen&&!welcome&&<FirstRun state={state} visit={setPage} close={finishOnboarding}/>}
  {memoryConsent&&<Confirm title={state.answerSource==='sources'||state.answerSource==='copilot'?
      'Выполнить поиск Copilot?':'Использовать память встреч?'} variant="primary" onCancel={()=>setMemoryConsent(null)}
    onConfirm={()=>{void send('answer:request',{...memoryConsent,confirmed:true});setMemoryConsent(null)}}>
    {state.answerSource==='sources'||state.answerSource==='copilot'?
      <p>До трёх разрешённых подключений текущего профиля могут получить поисковую фразу или точный идентификатор из вопроса либо недавней реплики. Расшифровка и результаты инструментов остаются в приложении.</p>:
      <p>В выбранный AI-профиль может уйти вопрос и до восьми подтверждённых записей. При включённых embeddings запрос и индексируемые фрагменты передаются настроенному сервису. Общие знания модели будут показаны отдельно.</p>}
  </Confirm>}<AgentConfirmation key={state.activeProfile} state={state} send={send}/>{aboutOpen&&<AboutDialog info={state.about} onClose={()=>setAboutOpen(false)}/>}</>
}
export default function App() {
  const {state,send,unavailable}=useNative()
  if(!state)return <div className="boot-screen"><Brand/><div className="boot-card">{unavailable?<><Monitor size={28}/><h1>Откройте PySufler на рабочем столе</h1><p>Этот интерфейс подключается к Python через Qt WebChannel.</p><Button onClick={()=>location.reload()}><RefreshCw size={16}/>Повторить подключение</Button></>:<><LoaderCircle className="spin" size={26}/><p>Подключаю локальные сервисы…</p></>}</div></div>
  return <Workspace state={state} send={send}/>
}
