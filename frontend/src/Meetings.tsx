import { EditorTabs, EditorTabList, EditorTab, EditorPanel } from './EditorTabs'
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ArrowLeft, ArrowUpRight, AudioLines, BookOpen, CalendarDays, Check, ChevronRight, Circle, Clock3, Download, FileAudio,
  FileText, FolderOpen, Headphones, ListChecks, LoaderCircle, LockKeyhole, MessageSquare, Mic, Monitor,
  Pause, Pencil, Play, RotateCcw, Save, Search, Send as SendIcon, Sparkles, Square, Upload, Users, X, AppWindow, Globe, RefreshCw, SlidersHorizontal } from 'lucide-react'
import { Button, Combo, Confirm, Dialog as Modal, Field, IconButton, Toggle } from './components'
import type { CalendarEvent, Evidence, Library, MeetingFile, MeetingStage, Recording, Segment, Send, State } from './types'
import { SafeMarkdown } from './Markdown'
import { MeetingDictionary, ProcessingOptions } from './MeetingProcessing'
import { MeetingSpeakers, SpeakerBadge } from './MeetingSpeakers'
import { MeetingVoices } from './MeetingVoices'
import { MeetingQueue } from './MeetingQueue'
import { ArchivedIntelligence, SmartMeetingPanel } from './MeetingIntelligence'
import { CalendarPanel, MeetingBrief, planned } from './MeetingCalendar'

type Props = {state:State; send:Send}
type Tab = 'record'|'library'|'calendar'
type Seek = {at:number; index:number}
type Dialog = {title:string; body:string; action:string; run:()=>void; destructive?:boolean}
const time = (value:number) => {
  const n=Math.max(Math.floor(value),0)
  return [Math.floor(n/3600), Math.floor(n/60)%60,n%60].map(x=>String(x).padStart(2,'0')).join(':')
}
const date = (value:string)=>new Date(value).toLocaleString('ru-RU',{day:'numeric', month:'long',year:'numeric',hour:'2-digit', minute:'2-digit'})
const trackName:Record<string,string>={mic:'Микрофон',sys:'Системный звук',file:'Аудиофайл',mix:'Обе дорожки'}
const detailOptions=[{id:'brief',label:'Краткий'},{id:'standard',label:'Стандартный'},{id:'detailed',label:'Подробный'}]
const detailPurpose:Record<string,string>={brief:'Главные итоги',standard:'Решения, поручения и открытые вопросы',detailed:'Хронология, причины и технические подробности'}
const stages:[MeetingStage,string][]=[
  ['transcribe','Расшифровка'],['diarize','Диаризация'],['align','Сопоставление'],
  ['dictionary','Словарь'],['analyze','Протокол'],
]
const stepLabel={pending:'Ожидает',running:'В работе',done:'Готово',skipped:'Пропущено',error:'Ошибка',cancelled:'Отменено',review:'Подтвердите правки',interrupted:'Прервано'}
const trackOptions=(item:MeetingFile, mix=true)=>{
  const tracks=Object.keys(item.tracks)
  return (mix&&tracks.length>1?['mix',...tracks]:tracks).map(id=>({id,label:trackName[id]}))
}

export function RecordingBar({capture:c,send,visit}:{capture:Recording;send:Send;visit:()=>void}){
  if(!c.active)return null
  return <section className={'archive-indicator'+(c.paused?' paused':'')} aria-label="Состояние записи встречи">
    <button className="archive-jump" onClick={visit} title={c.application?`${c.title} · ${c.application}`:c.title}><span className="dot recording"/>
      <b>{c.paused?'Пауза':'Запись встречи'}</b><span>{time(c.seconds)}</span><small>{c.sources.join(' + ').toUpperCase()}</small></button>
    <div><IconButton label={c.paused?'Продолжить запись встречи':'Пауза записи встречи'} onClick={()=>void send(c.paused?'library:resume':'library:pause')}>
      {c.paused?<Play size={16}/>:<Pause size={16}/>}</IconButton>
      <Button variant="danger" onClick={()=>void send('library:finish')}><Square size={13} fill="currentColor"/>Завершить</Button></div>
  </section>
}

function Track({label,sys,checked,toggle,level,locked,paused}:{label:string;sys:boolean;checked:boolean;toggle:(v:boolean)=>void;level:number;locked:boolean;paused:boolean}){
  const Glyph = sys ? Monitor : Mic
  return <div className={'rec-track'+(checked?' on':'')}>
    <div><Glyph size={18}/><strong>{label}</strong><Toggle label={label+' для встречи'} checked={checked} disabled={locked} onChange={toggle}/></div>
    <div className="track-level" role="meter" aria-label={'Уровень '+label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(level*100)}>
      {Array.from({length:32},(_,i)=><i key={i} className={level*32>i?'lit':''}/>)}
    </div>
    <small>{!checked?'Выключен':paused?'На паузе':locked?(level>0?'Есть сигнал':'Тишина'):(sys?'Звук приложений через WASAPI':'Ваш голос')}</small>
  </div>
}

function RecorderView({state,send,lib,visible,schedule,clearSchedule}:{state:State;send:Send;lib:Library;
  visible:boolean;schedule:CalendarEvent|null;clearSchedule:()=>void}){
  const c=state.capture
  const [title,setTitle]=useState(schedule?.title||''),[format,setFormat]=useState('wav')
  const [mic,setMic]=useState(state.config.mic_enabled), [sys,setSys]=useState(state.config.system_audio_enabled)
  const [mode,setMode]=useState('system'), [application,setApplication]=useState('')
  const [live,setLive]=useState(false),[approveLive,setApproveLive]=useState(false),[showSettings,setShowSettings]=useState(false)
  const scanned=useRef(false)
  const apps=lib.audioApplications||[]
  const selected=apps.find(source=>source.id===application)
  const scoped=sys&&mode==='application'
  const active=!!c?.active, disabled=!!lib.busy||active
  const suggested=apps.find(source=>source.active&&source.conference&&source.name===schedule?.platform)
    ||apps.find(source=>source.active&&source.conference)
  const stt=state.sttProfiles?.profiles.find(p=>p.id===(lib.processing?.stt||state.sttProfiles?.activeId))
  const start=(liveConfirmed=false)=>send('library:start',{title,mic,sys,format,...(live?{live,liveConfirmed}:{}),
    ...(schedule?{calendarEvent:schedule.id}:{}),
    ...(scoped?{application:selected?.id}:{})})
  useEffect(()=>{
    if(visible&&lib.applicationAudio&&!scanned.current&&!active&&!lib.busy){
      scanned.current=true
      void send('library:audioApplications')
    }
  },[visible,lib.applicationAudio,active,lib.busy,send])
  const formats=[{id:'wav',label:'WAV',description:'Без сжатия, около 115 МБ/ч на дорожку'}]
  if(lib.codecs.flac)formats.push({id:'flac',label:'FLAC',description:'Сжатие без потерь после завершения'})
  return <>
    <div className="record-workspace-toolbar"><Button variant="ghost" disabled={disabled}
      onClick={()=>setShowSettings(true)}><SlidersHorizontal size={16}/>Настройки записи</Button></div>
    <div className={`meeting-start-grid ${active?'is-recording':''}`}>
    <section className="recorder-box surface-card">
    {!active&&<div className="surface-heading with-icon"><span className="surface-icon"><Mic size={22}/></span>
      <div><h2>Записать встречу</h2><p>Микрофон и звук приложения или устройства</p></div></div>}
    {active?<div className="live-title"><h2>{c.title}</h2><strong>{time(c.seconds)}</strong></div>:
      <div className="rec-name"><Field label="Название встречи"><input maxLength={180} value={title} onChange={e=>setTitle(e.target.value)} placeholder="Например, планирование недели"/></Field></div>}
    {!active&&schedule&&<div className="rec-buttons">
      <CalendarDays size={16}/><small>{planned(schedule)}{schedule.platform&&` · ${schedule.platform}`}</small>
      <Button variant="ghost" disabled={disabled} onClick={clearSchedule}>Отвязать событие</Button>
    </div>}
    <div className="rec-tracks">
      <Track label="Микрофон" sys={false} checked={active?c.sources.includes('mic'):mic} toggle={setMic} locked={active} paused={!!c?.paused} level={c?.micLevel||0}/>
      <Track label={active&&c.application?'Звук приложения':'Системный звук'} sys checked={active?c.sources.includes('sys'):sys} toggle={setSys} locked={active} paused={!!c?.paused} level={c?.sysLevel||0}/>
    </div>
    {!active&&!scoped&&suggested&&<div className="rec-buttons">
      <Button variant="ghost" disabled={disabled} onClick={()=>{setSys(true);setMode('application');setApplication(suggested.id)}}>
        <AppWindow size={16}/>Выбрать {suggested.name}
      </Button>
      <small>Активная аудиосессия</small>
    </div>}
    {!active&&sys&&<div className="meeting-connect">
      <Field label="Источник дорожки SYS">
        <Combo label="Источник дорожки SYS" value={mode} disabled={disabled}
          options={[{id:'system',label:'Весь звук устройства'},...(lib.applicationAudio?[{id:'application',label:'Выбранное приложение'}]:[])]}
          onChange={value=>{setMode(value);if(value==='application')void send('library:audioApplications')}}/>
      </Field>
      {scoped&&<div className="meeting-app-picker">
        <AppWindow size={18} aria-hidden="true"/>
        <Combo label="Приложение для записи" value={selected?.id||''} disabled={disabled} searchable
          options={apps.map(source=>({id:source.id,label:source.name,
            description:`${source.active?'Активная аудиосессия':'Нет активной аудиосессии'} · PID ${source.pid}`,
            icon:source.browser?<Globe size={16} aria-hidden="true"/>:<AppWindow size={16} aria-hidden="true"/>}))} onChange={setApplication}/>
        <IconButton label="Обновить список приложений" disabled={disabled} onClick={()=>void send('library:audioApplications')}><RefreshCw size={17}/></IconButton>
      </div>}
      {scoped&&<small>{selected?.browser?'Захватывается звук дерева процессов браузера. Выбор отдельной вкладки недоступен.':
        apps.length?'Записывается звук выбранного процесса и его дочерних процессов.':'Откройте приложение или запустите в нём звук, затем обновите список.'}</small>}
      {scoped&&selected&&<small>{selected.active?'Аудиосессия активна при последней проверке':'Аудиосессия неактивна при последней проверке'}</small>}
    </div>}
    {active?<p>{c.application&&<span>Источник SYS · {c.application}. </span>}{c.paused?'Запись встречи приостановлена.':'Каждая дорожка сохраняется отдельно.'} {state.audio.recording?'Суфлёр продолжает слушать.':'Суфлёр выключен.'}</p>:
      <div className="setting-row recording-live-option"><div><strong>Расшифровка во время записи</strong></div>
        <Toggle label="Оперативная расшифровка встречи" checked={live} disabled={disabled} onChange={setLive}/></div>}
    {!active&&<div className="record-start-actions">
      <span className={`surface-state ${stt?.settings.stt_api_type==='tinyasr_local'?'ready':'neutral'}`}>
        {stt?.name||'STT не выбран'}</span>
      <Button variant="primary" disabled={disabled||(!mic&&!sys)||(scoped&&!selected)} onClick={()=>live?setApproveLive(true):void start()}>
        <Circle size={14} fill="currentColor"/>Начать запись</Button>
    </div>}
    {approveLive&&<Confirm title="Записать встречу с Live STT?" variant="primary" confirm="Начать запись"
      onCancel={()=>setApproveLive(false)} onConfirm={()=>{setApproveLive(false);void start(true)}}>
      <p>Выбранные аудиодорожки будут сохраняться на этом ПК. По ходу встречи фрагменты будут отправляться в настроенный Live STT{stt?.name?` · ${stt.name}`:''}.</p>
    </Confirm>}
    {active&&<SmartMeetingPanel state={state} lib={lib} send={send}/>}
    </section>
    {!active&&<section className="surface-card meeting-import-card">
      <div className="surface-heading with-icon"><span className="surface-icon"><Upload size={23}/></span>
        <div><h2>Импортировать запись</h2><p>WAV, MP3, M4A, FLAC, MP4</p></div></div>
      <div className="meeting-import-area"><FileAudio size={36}/>
        <strong>Аудио или видео с компьютера</strong>
        <Button variant="primary" disabled={disabled} onClick={()=>void send('library:import',{title,format})}>Выбрать файл</Button>
      </div>
      <p className="hint">После импорта в карточке встречи можно запустить расшифровку.</p>
    </section>}
    </div>
    <p className="hint recording-consent">Предупредите участников о записи. Отправка записи сетевому STT требует подтверждения.</p>
    {showSettings&&<Modal title="Настройки записи" onClose={()=>setShowSettings(false)}>
      <div className="modal-content recording-settings">
        <Field label="Формат"><Combo label="Формат записи" disabled={disabled} options={formats} value={format} onChange={setFormat}/></Field>
        <div className="setting-row"><FolderOpen size={19}/><div><strong>Папка встреч</strong><p dir="ltr">{lib.folder}</p></div>
          <Button disabled={disabled} onClick={()=>void send('library:folder')}>Изменить</Button></div>
        {lib.queue&&<div className="rec-buttons">
          <Button disabled={disabled} onClick={()=>void send('library:queueAdd',{kind:'import',format})}>Добавить импорт в очередь</Button>
          <Button disabled={disabled} onClick={()=>void send('library:queueAdd',{kind:'memory'})}>Обновить индекс памяти</Button>
        </div>}
      </div><footer><Button onClick={()=>setShowSettings(false)}>Готово</Button></footer>
    </Modal>}
  </>
}

export function Meetings({state,send,visible,calendarFocus,connectCalendar}:{visible:boolean;calendarFocus?:{id:string};connectCalendar?:()=>void}&Props){
  const lib=state.library
  const [tab,setTab]=useState<Tab>('record'),[query,setQuery]=useState(''),[question,setQuestion]=useState('')
  const [schedule,setSchedule]=useState<CalendarEvent|null>(null)
  const [askOpen,setAskOpen]=useState(false),[queueOpen,setQueueOpen]=useState(false),[filter,setFilter]=useState('all')
  const [brief,setBrief]=useState<CalendarEvent|null>(null)
  const [listPage,setListPage]=useState(0)
  const [chosen,setChosen]=useState<Map<string,string>>(new Map()), [prompt,setPrompt]=useState<Dialog|null>(null)
  const [pendingSeek,setPendingSeek]=useState<Seek|null>(null)
  const [unsaved,setUnsaved]=useState(false)
  const active=state.profiles.find(p=>p.id===state.activeProfile)||{id:'',scope:'personal',name:'Текущий профиль',settings:{llm_model:'',llm_url:''}}
  const meetingAI=state.profiles.find(p=>p.id===lib?.processing?.llm&&p.scope===active.scope)||active
  const initialized=useRef(false), wasRecording=useRef(false)
  const recording=!!state.capture?.active
  useEffect(()=>{
    if(visible && lib && !initialized.current && !lib.busy && !recording){
      initialized.current=true
      if(!lib.memorySeek)void send('library:refresh')
    }
  },[visible,lib,send,recording])
  useEffect(()=>{
    if(recording)setTab('record')
    if(!recording&&wasRecording.current){setTab('library');setQuery('');setSchedule(null)}
    wasRecording.current=recording
  },[recording])
  useEffect(()=>{
    setChosen(new Map());setQuery('');setQuestion('');setPrompt(null);setPendingSeek(null);setUnsaved(false);setSchedule(null);setBrief(null)
  },[lib?.folder])
  useEffect(()=>{if(!visible&&state.capture?.playing)void send('library:stopPreview')},[visible,state.capture?.playing,send])
  useEffect(()=>{if(lib?.current)setTab('library')},[lib?.current?.id])
  useEffect(()=>{
    if(!calendarFocus)return
    setTab('calendar')
    setBrief(lib?.calendarEvents?.find(event=>event.id===calendarFocus.id)??null)
  },[calendarFocus])
  const memorySeek=lib?.memorySeek
  useEffect(()=>{
    if(memorySeek){
      setPendingSeek({index:memorySeek.index,at:memorySeek.at??0})
      setTab('library')
    }
  },[memorySeek?.nonce])
  if(!lib)return null
  const current=lib.current, busy=!!lib.busy
  const notice=lib.noticeScope!=='memory'
  const preparation=brief&&lib.calendarPreparation?.event===brief.id?lib.calendarPreparation:undefined
  const rows=lib.items.filter(item=>filter==='all'||(filter==='minutes'&&item.analyzed)||
    (filter==='transcript'&&item.transcribed&&!item.analyzed)||(filter==='audio'&&!item.transcribed))
  const pageSize=40, page=Math.min(listPage,Math.max(0,Math.ceil(rows.length/pageSize)-1))
  const cancelled=!busy&&lib.message==='Действие отменено'
  const change=(next:Tab)=>{
    const run=()=>{
      if(current)void send('library:clear')
      setPendingSeek(null);setAskOpen(false);setTab(next);setUnsaved(false);setListPage(0)
    }
    if(unsaved)setPrompt({title:'Оставить правки без сохранения?',destructive:true,body:'Версия на диске сохранится без последних исправлений.',action:'Выйти',run})
    else run()
  }
  const go=(id:string)=>{setPendingSeek(null);void send('library:open',{id})}
  const submit=()=>{
    if(!question.trim()||!chosen.size||busy||!meetingAI.settings.llm_model.trim())return
    setPrompt({title:'Задать вопрос по выбранным встречам?',action:'Отправить',
      body:'Текст из выбранных встреч ('+chosen.size+') будет передан в '+meetingAI.name+' · '+meetingAI.settings.llm_model+' ('+meetingAI.settings.llm_url+'). Аудиофайлы останутся на компьютере.',
      run:()=>void send('library:ask',{ids:[...chosen.keys()],question,confirmed:true})})
  }
  const askPanel=<section className="ask-box">
        <h2>Вопрос по расшифровкам</h2>
        <p>Вопрос использует расшифровки выбранных встреч. {active.settings.llm_model.trim()
          ? <>Ответ подготовит модель <strong>{active.settings.llm_model}</strong>.</>
          : 'Чтобы получить ответ, выберите модель в активном AI-профиле.'}</p>
        <div className="chosen-rows">{[...chosen.entries()].map(([id,name])=><button key={id} disabled={busy} aria-label={'Убрать из выбора '+name} title={name} onClick={()=>{const next=new Map(chosen);next.delete(id);setChosen(next)}}><span>{name}</span><X size={14}/></button>)}</div>
        <div className="ask-input"><input maxLength={2500} disabled={busy} aria-label="Вопрос по встречам" placeholder="Например, что решили о сроках?" value={question} onChange={e=>setQuestion(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();submit()}}}/>
          <IconButton label="Задать вопрос" onClick={submit} disabled={busy||!chosen.size||!question.trim()||!meetingAI.settings.llm_model.trim()}><SendIcon size={17}/></IconButton>
        </div>
        {lib.answer&&<div className="ask-response">
          <strong>Ответ по встречам</strong>
          <p>{lib.answer.titles.map(t=>'['+t.number+'] '+t.title).join(', ')}</p>
          {lib.answer.partial&&<p>Для длинной истории использованы подходящие фрагменты. Часть обсуждения могла не попасть в ответ.</p>}
          <SafeMarkdown text={lib.answer.text} onCopy={text=>void send('clipboard:code',{text})}/>
          {!lib.answer.sources.length&&<p>Подтверждённых ссылок на реплики нет. Проверьте ответ.</p>}
          {lib.answer.sources.map(src=><button className="archive-quote" disabled={busy} key={src.ref} onClick={()=>{setAskOpen(false);setPendingSeek({at:src.at,index:Number(src.ref.split(':')[1])-1});void send('library:open',{id:src.id})}}>
            <span>[{src.ref}] {src.title} · {src.time}</span><span>{src.text}</span></button>)}
        </div>}
      </section>
  return <EditorTabs value={tab} onValueChange={value=>change(value as Tab)} className="archive-page meeting-tabs" hidden={!visible}>
    <div className="archive-head">
      <EditorTabList aria-label="Работа со встречами">
        {([['record','Запись',AudioLines],['library','Мои встречи',BookOpen],['calendar','Календарь',CalendarDays]] as const).map(([id,title,Icon])=>
          <EditorTab key={id} value={id} disabled={busy||recording}><Icon size={16}/>{title}</EditorTab>)}
      </EditorTabList>
      {!!lib.queue?.items.length&&<Button onClick={()=>setQueueOpen(true)}><ListChecks size={16}/>
        Обработка · {lib.queue.items.length}</Button>}
    </div>
    {notice&&(lib.message||lib.error||busy)&&<div className={'archive-note'+(lib.error?' failed':cancelled?' cancelled':busy?' pending':'')} role={lib.error?'alert':'status'}>
      {busy?<LoaderCircle className="spin" size={17}/>:lib.error||cancelled?<Circle size={13}/>:<Check size={16}/>}
      <span>{lib.error||lib.message}</span>{busy?<Button onClick={()=>void send('library:cancel')}>Отменить</Button>:
        lib.error&&<IconButton label="Скрыть ошибку раздела" onClick={()=>void send('library:dismissNotice')}><X size={15}/></IconButton>}
    </div>}
    <EditorPanel value={tab}>
    {tab==='record'&&<RecorderView key={schedule?.id||'manual'} state={state} send={send} lib={lib}
      visible={visible&&initialized.current}
      schedule={schedule} clearSchedule={()=>setSchedule(null)}/>}
    {tab==='calendar'?<CalendarPanel events={lib.calendarEvents||[]} sync={lib.calendarSync} busy={busy} send={send} connect={connectCalendar}
      prepare={event=>{setSchedule(event);change('record')}} confirm={setPrompt}
      brief={event=>{setBrief(event);void send('library:calendarPrepare',{id:event.id})}}/>:
    tab==='library'&&current&&!recording?<MeetingDetail key={current.id} visible={visible} state={state} send={send} item={current} lib={lib}
      confirm={setPrompt} back={()=>change('library')} setDirty={setUnsaved}
      ask={()=>{setChosen(new Map([[current.id,current.title]]));setAskOpen(true)}} initialSeek={pendingSeek}/>:!recording&&<>
      <div className="archive-list-head"><h2>{tab==='record'?'Недавние встречи':'Мои встречи'}</h2>
        {tab==='library'&&(lib.items.length>0||!!query||!!lib.query)&&<form className="library-search" onSubmit={e=>{e.preventDefault();if(!busy){setListPage(0);void send('library:search',{query})}}}>
          <input aria-label="Поиск по встречам" placeholder="Название, дата, участники или поручения" value={query} onChange={e=>setQuery(e.target.value)}/>
          {query&&<IconButton label="Сбросить поиск" disabled={busy} onClick={()=>{setQuery('');setListPage(0);void send('library:search',{query:''})}} type="button"><X size={16}/></IconButton>}
          <IconButton label="Найти встречи" type="submit" disabled={busy}><Search size={16}/></IconButton>
        </form>}
        {tab==='library'&&lib.items.length>0&&<div className="rec-buttons meeting-list-tools">
          <Combo label="Фильтр встреч" value={filter} onChange={value=>{setFilter(value);setListPage(0)}}
            options={[{id:'all',label:'Все состояния'},{id:'audio',label:'Аудио'},{id:'transcript',label:'Расшифровано'},{id:'minutes',label:'Есть протокол'}]}/>
          <Button disabled={!lib.items.some(item=>item.transcribed)} aria-pressed={askOpen}
            onClick={()=>{setChosen(new Map());setAskOpen(!askOpen)}}><MessageSquare size={16}/>Вопрос по встречам</Button>
        </div>}
      </div>
      {askOpen&&tab==='library'&&askPanel}
      <div className="meeting-list">{(tab==='record'?lib.items.slice(0,3):rows.slice(page*pageSize,(page+1)*pageSize)).map(item=>{
        const ready=['ready','recovered'].includes(item.status), checked=chosen.has(item.id)
        return <div className="meeting-row" key={item.id}>
          {askOpen&&tab==='library'&&<button className="choose-meeting" role="checkbox" aria-label={'Выбрать '+item.title} disabled={!item.transcribed||busy||(!checked&&chosen.size>=20)}
            aria-checked={checked} onClick={()=>{const m=new Map(chosen);if(checked)m.delete(item.id);else m.set(item.id,item.title);setChosen(m)}}>{checked&&<Check size={14}/>}</button>}
          <button className="open-meeting" disabled={busy||!ready} onClick={()=>go(item.id)}>
            <span className="archive-file"><FileAudio size={19}/></span>
            <span className="meeting-caption"><strong>{item.title}</strong><small>{date(item.date)} · {time(item.duration)} · {Object.keys(item.tracks).map(k=>trackName[k]).join(' + ')}</small>
              {!!item.participants?.length&&<small className="meeting-people"><Users size={13}/>{item.participants.join(', ')}</small>}</span>
            {ready&&<><span className="rec-tag">{item.analyzed?'Протокол':item.transcribed?'Текст':'Аудио'}</span><ChevronRight size={16}/></>}
          </button>
          {!ready&&<Button disabled={busy} onClick={()=>void send('library:recover',{id:item.id})}><RotateCcw size={15}/>Восстановить</Button>}
        </div>})}
        {!busy&&!(tab==='record'?lib.items:rows).length&&<div className="archive-empty library-empty"><BookOpen size={30}/>
          <p>{(lib.query||filter!=='all')?'Подходящих встреч нет.':'В библиотеке пока нет встреч.'}</p>
        </div>}
      </div>
      {tab!=='record'&&rows.length>pageSize&&<div className="rec-buttons">
        <Button disabled={!page||busy} onClick={()=>setListPage(page-1)}>Предыдущие встречи</Button>
        <span>Страница {page+1} из {Math.ceil(rows.length/pageSize)}</span>
        <Button disabled={(page+1)*pageSize>=rows.length||busy} onClick={()=>setListPage(page+1)}>Следующие встречи</Button>
      </div>}
    </>}
    </EditorPanel>
    {visible&&askOpen&&current&&tab==='library'&&<Modal title="Вопрос по встрече" onClose={()=>setAskOpen(false)}>{askPanel}</Modal>}
    {visible&&queueOpen&&lib.queue&&!!lib.queue.items.length&&<Modal className="queue-dialog" title="Обработка встреч" onClose={()=>setQueueOpen(false)}>
      <MeetingQueue queue={lib.queue} send={send} visit={id=>{setQueueOpen(false);go(id)}} disabled={busy}/>
    </Modal>}
    {visible&&brief&&<MeetingBrief event={brief} data={preparation} busy={lib.busy==='calendarPrepare'}
      error={notice?lib.error:undefined} onClose={()=>setBrief(null)} cancel={()=>void send('library:cancel')}
      openMeeting={id=>{setBrief(null);go(id)}} openQuote={(row,ref)=>{
        setBrief(null);void send('library:memorySource',{id:row.id,ref,play:false})
      }}
      analyze={active.settings.llm_model&&preparation&&['decisions','open','blockers','questions','conflicts']
        .some(key=>!!preparation.groups[key]?.length)?()=>setPrompt({
          title:'Передать подтверждённые записи модели?',
          body:`До восьми записей и название встречи будут переданы в профиль «${active.name}», модель «${active.settings.llm_model}». Аудио и неподтверждённые сведения останутся локально.`,
          action:'Отправить',run:()=>void send('library:calendarPrepareAI',{
            id:brief.id,confirmed:true,profileId:active.id,model:active.settings.llm_model
          }),
        }):undefined}/>}
    {visible&&prompt&&<Confirm title={prompt.title} variant={prompt.destructive?'danger':'primary'} onCancel={()=>setPrompt(null)} confirm={prompt.action} onConfirm={()=>{setPrompt(null);prompt.run()}}>{prompt.body}</Confirm>}
  </EditorTabs>
}

type DetailTab='transcript'|'minutes'|'export'
interface DetailProps extends Props {
  visible:boolean; item:MeetingFile; lib:Library; confirm:(v:Dialog)=>void; back:()=>void; ask:()=>void; setDirty:(v:boolean)=>void; initialSeek:Seek|null
}
function MeetingDetail({visible,item,lib,state,send,confirm,back,ask,setDirty,initialSeek}:DetailProps){
  const [page,setPage]=useState<DetailTab>('transcript'),[edit,setEdit]=useState(false)
  const [title,setTitle]=useState(item.title),[people,setPeople]=useState(item.participants.join(', '))
  const [changes,setChanges]=useState<Record<number,Segment>>({})
  const [track,setTrack]=useState(trackOptions(item).some(option=>option.id===item.selection)?item.selection:trackOptions(item)[0].id)
  const [position,setPosition]=useState(initialSeek?.at||0)
  const [selection,setSelection]=useState(item.selection in item.tracks?item.selection:trackOptions(item)[0].id)
  const [detail,setDetail]=useState(item.minutes?.detail||'standard')
  const [askOpen,setAskOpen]=useState(false),[queueOpen,setQueueOpen]=useState(false),[filter,setFilter]=useState('all')
  const [brief,setBrief]=useState(false)
  const [chunk,setChunk]=useState(initialSeek?Math.floor(initialSeek.index/40):0),[find,setFind]=useState('')
  const [kind,setKind]=useState(item.minutes?'minutes':item.segments.length?'transcript':'audio')
  const [ext,setExt]=useState(kind==='audio'?'wav':'docx')
  const [highlight,setHighlight]=useState(initialSeek?.index??-1)
  const [speakerFilter,setSpeakerFilter]=useState('')
  const [split,setSplit]=useState<{source:string; target:string; indices:number[]}|null>(null)
  const [sendTerms,setSendTerms]=useState(false)
  const active=state.profiles.find(p=>p.id===state.activeProfile)||{id:'',scope:'personal',name:'Текущий профиль',settings:{llm_model:'',llm_url:''}}
  const config=lib.processing
  const stt=state.sttProfiles?.profiles.find(x=>x.id===(config?.stt||state.sttProfiles?.activeId)&&x.scope===active.scope)
  const llm=state.profiles.find(p=>p.id===config?.llm&&p.scope===active.scope)||active
  const tts=state.speech?.profiles.find(p=>p.id===(config?.tts||state.speech?.active))
  const separate=config?.engine==='sherpa'||config?.engine==='endpoint'||config?.engine==='pyannote'||config?.engine==='nemo'
  const onQueue=lib.queue?.active?.meeting===item.id
  const busy=!!lib.busy||onQueue, playing=!!state.capture?.playing, current=playing?state.capture!.position:position
  const canPlay=!busy&&!state.audio.recording
  const count=item.segments.length, dirty=title!==item.title||people!==item.participants.join(', ')||!!Object.keys(changes).length
  const viewRef=useRef<HTMLDivElement>(null)
  const scroll=useRef<Partial<Record<DetailTab,number>>>({})
  const nextRow=useRef(false)
  useLayoutEffect(()=>{
    const parent=viewRef.current?.closest('.page-content')
    if(!visible||!parent)return
    parent.scrollTop=scroll.current[page]??0
    const remember=()=>{scroll.current[page]=parent.scrollTop}
    parent.addEventListener('scroll',remember,{passive:true})
    return ()=>parent.removeEventListener('scroll',remember)
  },[visible,page])
  useLayoutEffect(()=>{
    if(!nextRow.current)return
    nextRow.current=false
    const first=viewRef.current?.querySelector<HTMLElement>('.segment-row')
    first?.scrollIntoView?.({block:'start'})
    first?.focus({preventScroll:true})
  },[chunk])
  const turnPage=(to:number)=>{
    nextRow.current=true
    setHighlight(-1)
    setChunk(to)
  }
  useEffect(()=>{setDirty(dirty)},[dirty,setDirty])
  useEffect(()=>{
    if(page==='transcript'&&highlight>=0&&viewRef.current?.querySelector('.highlighted')){
      viewRef.current?.querySelector('[data-index="'+highlight+'"]')?.scrollIntoView?.({block:'nearest'})
    }
  },[page,highlight,chunk])
  useEffect(()=>{
    if(item.minutes&&initialSeek===null)setPage('minutes')
    else if(!count)setPage('transcript')
  },[item.minutes?.summary])
  useEffect(()=>{
    if(initialSeek){
      setPage('transcript');setFind('');setSpeakerFilter('')
      setChunk(Math.floor(initialSeek.index/40));setHighlight(initialSeek.index);setPosition(initialSeek.at)
    }
  },[initialSeek])
  const action=(what:string,data={})=>send('library:'+what,{id:item.id,...data})
  const changeTab=(next:DetailTab)=>{
    if(next==='export'){
      const prefer=item.minutes?'minutes':count?'transcript':'audio'
      setKind(prefer);setExt(prefer==='audio'?'wav':'docx')
    }
    setPage(next)
  }
  const jump=(t:number,excerpt?:number)=>{
    setPosition(t)
    if(canPlay)void action('play',{track,at:t,...(excerpt===undefined?{}:{excerpt})})
  }
  const reference=(row:Evidence)=>{
    const index=row.ref-1
    if(!item.segments[index])return
    setFind('');setSpeakerFilter('');setPage('transcript');setChunk(Math.floor(index/40));setHighlight(index)
    const at=row.at??item.segments[index].at
    const source=item.selection in item.tracks || item.selection==='mix' ? item.selection : track
    setPosition(at)
    if(canPlay){setTrack(source);void action('play',{track:source,at})}
  }
  const evidenceLinks=(row:Evidence)=>{
    const refs=[...new Set([row.ref,...(row.refs||[])])].filter(ref=>!!item.segments[ref-1])
    return <span className="evidence-links">{refs.map(ref=>{
      const seg=item.segments[ref-1],at=ref===row.ref?row.at:undefined
      return <button key={ref} type="button" className="time-link" aria-label={'К реплике '+ref} title="К месту в записи"
        onClick={()=>reference({...row,ref,at})}>
        {at!=null||seg.start!=null?time(at??seg.at):'Реплика '+ref}<ArrowUpRight size={14}/>
      </button>
    })}</span>
  }
  const update=(index:number,row:Segment)=>{
    const copy={...changes,[index]:row}
    if(item.segments[index].speaker===row.speaker&&item.segments[index].text===row.text)delete copy[index]
    setChanges(copy)
  }
  const rename=(name:string,value:string)=>{
    const copy={...changes}
    item.segments.forEach((s,i)=>{
      if(s.speaker!==name)return
      const row={...(copy[i]||s),speaker:value}
      if(row.speaker===s.speaker&&row.text===s.text)delete copy[i]
      else copy[i]=row
    })
    setChanges(copy)
  }
  const save=async()=>{
    const participants=[...new Set(people.split(',').map(p=>p.trim()).filter(Boolean))]
    if(await action('edit',{title,participants,changes})){
      setPeople(participants.join(', '))
      setTitle(title.trim());setEdit(false)
      if (find && Object.keys(changes).length) {
        const first=Object.keys(changes).map(Number)[0]
        setFind('');setSpeakerFilter('');setHighlight(first);setChunk(Math.floor(first/40))
      }
      setChanges({})
    }
  }
  // Match saved text while editing. A keystroke must not unmount the active
  // editor, even when the new text no longer matches the original search.
  const {groups,timed,index}=useMemo(()=>{
    const speakers=new Map<string,number>()
    let timed=item.segments.length>0
    const index=item.segments.map((seg,i)=>{
      if(seg.speaker&&!speakers.has(seg.speaker))speakers.set(seg.speaker,i)
      timed &&= seg.start!==null&&seg.end!==null&&seg.start>=0&&seg.end>seg.start
      return {i,speaker:seg.speaker,overlap:seg.overlap||[],key:(seg.speaker+' '+(seg.overlap||[]).join(' ')+' '+seg.text).toLowerCase()}
    })
    return {groups:[...speakers],timed,index}
  },[item.segments])
  const speakerItems=useMemo(()=>{
    const map=new Map((item.speakerCounts||[]).map(x=>[x.speaker,x]))
    for (const [speaker,i] of groups) if(!map.has(speaker))map.set(speaker,{speaker,first:item.segments[i].at,intervals:0})
    return [...map.values()]
  },[groups,item.speakerCounts,item.segments])
  const term=find.trim().toLowerCase()
  const rows=useMemo(()=>index.filter(row=>(!term||row.key.includes(term))&&
    (!speakerFilter||(speakerFilter==='$unknown'?!row.speaker:row.speaker===speakerFilter||row.overlap.includes(speakerFilter)))),
  [index,term,speakerFilter])
  const visibleRows=rows.slice(chunk*40,chunk*40+40).map(({i})=>({i,seg:changes[i]||item.segments[i]}))
  const formats=kind==='audio'?['wav',...(lib.codecs.flac?['flac']:[]),...(lib.codecs.mp4?['mp4']:[])]:
    ['docx','md','txt','json',...((kind==='transcript'||kind==='original')&&timed?['srt','vtt']:[])]
  const dialect=stt?.settings.stt_api_type==='idp'?'STT по HTTPS':'STT'
  const setup=item.workflow
  const confirmProcessing=(name:'processMeeting'|'continueProcessing'|'retryProcessing',stage?:MeetingStage,queue=false)=>{
    const start=name==='processMeeting'
    const label=queue?'Добавить в очередь':start?'Обработать совещание':stage?'Повторить этап':'Продолжить обработку'
    const route=[
      'Аудио → '+(stt?.name||dialect)+' · '+(stt?.settings.whisper_url||''),
      config?.engine==='endpoint'?'Аудио для диаризации → '+config.url:'',
      'Текст → '+llm.name+' · '+llm.settings.llm_model+' · '+llm.settings.llm_url,
    ].filter(Boolean).join('\n')
    confirm({title:label+'?',body:route+(queue?'\nВыполняется в очереди после её запуска.':start&&count?'\nЗавершённые этапы для тех же настроек используются повторно.':''),action:label,
      run:()=>{setFind('');setSpeakerFilter('');setChunk(0);const data={track:start?selection:setup?.track,detail,withTerms:sendTerms,stage,confirmed:true}
        void (queue?action('queueAdd',{...data,kind:name}):action(name,data))}})
  }
  const noteGroups:[string,Evidence[]][]=item.minutes?[
    ['Ход обсуждения',item.minutes.details||[]],['Принятые решения',item.minutes.decisions||[]],
    ['Поручения',item.minutes.actions||[]],['Даты событий',item.minutes.milestones||[]],
    ['Открытые вопросы',item.minutes.questions||[]],['Упомянутые задачи',item.minutes.jira||[]]]:[]
  const briefView=item.minutes?.detail==='brief'
  const hasOutcomes=noteGroups.slice(1,-1).some(([,group])=>group.length>0)
  return <section className="meeting-detail" ref={viewRef}>
    <div className="detail-caption">
      <IconButton label="К списку встреч" disabled={!!lib.busy} onClick={back}><ArrowLeft size={18}/></IconButton>
      <div><h2>{item.title}</h2><p>{date(item.date)} · {time(item.duration)}</p></div>
      {!edit&&<><Button disabled={busy} variant="ghost" onClick={()=>{setPage('transcript');setEdit(true)}}><Pencil size={15}/>Изменить</Button><Button variant="ghost" disabled={!count||busy} onClick={ask}><MessageSquare size={16}/>Задать вопрос по встрече</Button></>}
      {!edit&&<IconButton label="Удалить встречу из библиотеки" disabled={busy} onClick={()=>confirm({
        title:'Удалить встречу из библиотеки?',body:'Связанные сведения исчезнут из памяти. Исходные файлы сохранятся на диске.',
        action:'Удалить',destructive:true,run:()=>void action('delete',{confirmed:true}),
      })}><X size={15}/></IconButton>}
    </div>
    {!edit&&item.calendar&&<section className="calendar-meeting-card" aria-label="Сведения из календаря">
      <small>{[planned(item.calendar),item.calendar.platform].filter(Boolean).join(' · ')}</small>
      {!!item.calendar.invitees.length&&<details><summary>Приглашены по календарю · {item.calendar.invitees.length}</summary>
        <ul>{item.calendar.invitees.map(name=><li key={name}>{name}</li>)}</ul></details>}
    </section>}
    {!edit&&!!item.participants.length&&<details className="meeting-participants">
      <summary>Участники · {item.participants.length}</summary>
      <ul>{[...new Set(item.participants)].map(name=><li key={name}><SpeakerBadge name={name}/></li>)}</ul>
    </details>}
    {!!item.warnings.length&&<p>{item.warnings.join(' ')}</p>}
    {edit&&<div className="detail-edit">
      <div className="form-grid"><Field label="Название"><input maxLength={180} value={title} onChange={e=>setTitle(e.target.value)}/></Field>
        <Field label="Участники через запятую" hint="Укажите тех, кто участвовал в разговоре. Упоминание имени или поручение не подтверждает присутствие."><input value={people} onChange={e=>setPeople(e.target.value)}/></Field></div>
      {!!groups.length&&<details><summary>Переименовать спикера во всех репликах</summary>
        <div className="form-grid">{groups.map(([g,first])=><Field label={g} key={g}><input maxLength={120} value={changes[first]?.speaker??g} onChange={e=>rename(g,e.target.value)}/></Field>)}</div></details>}
      <div className="rec-buttons"><Button variant="primary" disabled={!dirty||!title.trim()||busy} onClick={()=>{
        if(item.minutes&&Object.keys(changes).length)confirm({title:'Сохранить новую расшифровку?',body:'Протокол составлен по предыдущему тексту. После сохранения его нужно сформировать заново.',action:'Сохранить',run:()=>void save()})
        else void save()
      }}><Save size={16}/>Сохранить</Button>
        <Button onClick={()=>{setEdit(false);setChanges({});setTitle(item.title);setPeople(item.participants.join(', '))}}>Отмена</Button></div>
    </div>}
    <div className="track-player">
      <IconButton label={playing?'Остановить прослушивание':'Прослушать запись'} disabled={!canPlay}
        onClick={()=>{if(playing){setPosition(current);void action('stopPreview')}else jump(position>=item.duration?0:position)}}>
        {playing?<Square size={15} fill="currentColor"/>:<Play size={16} fill="currentColor"/>}</IconButton>
      <span>{time(current)}</span>
      <input type="range" min={0} step={0.1} style={{'--range-progress':Math.min(100,current*100/(item.duration||1))+'%'} as React.CSSProperties} max={item.duration||1} value={Math.min(current,item.duration)} aria-label="Позиция в записи"
        onChange={e=>{const t=Number(e.target.value);if(playing)jump(t);else setPosition(t)}}/>
      <span>{time(item.duration)}</span>
      <Combo label="Прослушиваемая дорожка" value={track} options={trackOptions(item)} onChange={s=>{setTrack(s);setPosition(current);if(playing)void action('stopPreview')}}/>
    </div>
    {state.audio.recording&&<p>Для прослушивания остановите захват суфлёра.</p>}
    <div className="detail-nav" role="group" aria-label="Материалы встречи">
      {([['transcript','Расшифровка',FileText],['minutes','Протокол',ListChecks],['export','Экспорт',Download]] as const).map(([id,label,Icon])=>
        <button key={id} disabled={edit||!!lib.busy} aria-pressed={page===id} onClick={()=>changeTab(id)}><Icon size={16}/>{label}</button>)}
    </div>
    {page==='transcript'&&<>
      {!edit&&<ArchivedIntelligence key={item.id} item={item} busy={busy} canPlay={canPlay} action={action}
        play={index=>reference({ref:index+1,text:item.segments[index].text})}/>}
      {!edit&&config&&<section className="processing-card meeting-workflow" aria-label="Обработка совещания">
        <div className="rec-buttons">
          <Button variant="primary" disabled={busy||!stt} onClick={()=>confirmProcessing('processMeeting')}>
            <Sparkles size={16}/>Обработать совещание
          </Button>
          {!!lib.queue&&<Button disabled={busy||!stt} onClick={()=>confirmProcessing('processMeeting',undefined,true)}>Добавить в очередь</Button>}
          {!!setup&&Object.values(setup.steps).some(s=>s.status!=='done'&&s.status!=='skipped')&&
            <Button disabled={busy||!stt} onClick={()=>confirmProcessing('continueProcessing')}>
              {setup.steps.dictionary.status==='review'?'Продолжить с текущим текстом':'Продолжить обработку'}
            </Button>}
        </div>
        <div className="form-grid">
          {Object.keys(item.tracks).length>1&&<Field label="Звук для распознавания"><Combo label="Звук для распознавания" disabled={busy} value={selection} options={trackOptions(item)} onChange={setSelection}/></Field>}
          <Field label="Детализация обработки"><Combo label="Детализация обработки" disabled={busy} value={detail} options={detailOptions} onChange={setDetail}/></Field>
        </div>
        {!!setup&&<ol className="workflow-steps">
          {stages.map(([id,label],i)=>{
            const step=setup.steps[id]
            const canRepeat=stages.slice(0,i).every(([before])=>['done','skipped'].includes(setup.steps[before].status))
            return <li key={id}><span>{label}</span><small>{stepLabel[step.status]}{step.seconds!==undefined?' · '+step.seconds.toLocaleString('ru-RU')+' с':''}
              {step.reason&&<span className="workflow-reason"> · {step.reason}</span>}</small>
              {canRepeat&&step.status!=='pending'&&<IconButton label={'Повторить этап «'+label+'»'} disabled={busy} onClick={()=>confirmProcessing('retryProcessing',id)}><RotateCcw size={14}/></IconButton>}
            </li>
          })}
        </ol>}
        {setup?.steps.dictionary.status==='review'&&!!lib.suggestions?.length&&
          <Button variant="ghost" onClick={()=>viewRef.current?.querySelector('.workflow-proposals')?.scrollIntoView?.({block:'start'})}>Проверить правки</Button>}
      </section>}
      {!edit&&<details className="processing-card" open={!setup}>
      <summary>Расширенная обработка</summary>
      {!edit&&config&&<ProcessingOptions state={state} lib={lib} action={action}/>}
      {!edit&&config&&<MeetingDictionary lib={lib} action={action}/>}
      {!edit&&<div className="material-tools"><div><strong>{stt?.name||'STT не выбран'}</strong>
        <p>{stt?stt.settings.stt_model+' · '+dialect:'Привяжите профиль в разделе «STT и аудио»'}</p></div>
        <Button variant="primary" disabled={busy||!stt} onClick={()=>confirm({title:'Передать аудио в '+dialect+'?',
          body:trackName[selection]+' · '+stt?.name+' · '+stt?.settings.whisper_url+'. '+(sendTerms&&stt?.settings.stt_hint?'Будут отправлены подсказки словаря. ':'')+(count?'Текущая расшифровка и протокол обновятся после успешного запроса. Исходный текст доступен через экспорт. ':'')+'Убедитесь, что передача разрешена.',
          action:'Распознать',run:()=>{setChunk(0);setFind('');setSpeakerFilter('');setSendTerms(false);void action('transcribe',{
            track:selection,confirmed:true,...(sendTerms&&stt?.settings.stt_hint?{withTerms:true}:{})
          })}})}>
          <AudioLines size={17}/>{count?'Распознать заново':'Распознать'}</Button>
        {separate&&<Button disabled={busy||!count} onClick={()=>confirm({
          title:config.engine==='endpoint'?'Передать аудио для диаризации?':'Разметить спикеров локально?',
          body:(config.engine==='endpoint'?config.url+' · '+config.model+'. ':'Обработка выполняется на этом компьютере. ')+
            'Будет использована дорожка распознавания. Текст и ручные подписи сохранятся. Протокол можно сформировать заново.',
          action:'Определить спикеров',run:()=>{setSpeakerFilter('');setChunk(0);void action('diarize',{track:item.selection,confirmed:true})}
        })}><Users size={15}/>{item.diarized?'Повторить диаризацию':'Определить спикеров'}</Button>}
      </div>}
      {!edit&&!!stt?.settings.stt_hint&&!!lib.dictionary?.length&&<div className="setting-row"><div><strong>Подсказки словаря для STT</strong><p>Только для следующего подтверждённого запроса распознавания.</p></div>
        <Toggle label="Отправить подсказки словаря" checked={sendTerms} onChange={setSendTerms}/></div>}
      </details>}
      <p className="archive-info"><Users size={15}/><span>{item.diarized?'Интервалы спикеров готовы. Проверьте подписи и перекрытия.':groups.length?'Спикеры подписаны вручную.':count?'Сервис не вернул метки спикеров. Можно добавить подписи к отдельным репликам.':'Спикеры появятся после диаризации. MIC и SYS обозначают источники звука.'}
        {!!count&&!timed&&' Точных временных меток нет. Доступен переход к началу аудиофрагмента.'}</span></p>
      {!edit&&<MeetingVoices library={lib} names={groups.map(([name])=>name)} action={action}/>}
      {!!count&&<>
        {!edit&&<MeetingSpeakers speakers={speakerItems} filter={speakerFilter} setFilter={value=>{setSplit(null);setSpeakerFilter(value);setChunk(0);setHighlight(-1)}}
          play={at=>jump(at)} stamp={time} canPlay={canPlay} disabled={busy}
          rename={(source,target)=>action('renameSpeaker',{source,target})}
          split={source=>{setSplit({source,target:'',indices:[]});setSpeakerFilter(source);setFind('');setChunk(0)}}
          undo={item.canUndoSpeaker?()=>{setSplit(null);void action('undoSpeaker').then(ok=>{if(ok){setSpeakerFilter('');setChunk(0)}})}:undefined}/>}
        {!edit&&split&&<div className="processing-card speaker-split">
          <strong>Разделить спикера {split.source}</strong>
          <Field label="Имя нового спикера"><input maxLength={120} value={split.target} onChange={e=>setSplit({...split,target:e.target.value})}/></Field>
          <div className="rec-buttons"><span>Выбрано реплик: {split.indices.length}</span>
            <Button disabled={busy||!split.target.trim()||!split.indices.length} onClick={()=>void action('splitSpeaker',split).then(ok=>{if(ok){setSplit(null);setSpeakerFilter('');setChunk(0)}})}>Переназначить выбранные</Button>
            <Button onClick={()=>setSplit(null)}>Отмена</Button>
          </div>
        </div>}
        {!edit&&!!lib.dictionary?.length&&<Button disabled={busy} onClick={()=>void action('suggest')}>Найти термины для правки</Button>}
        {!edit&&!!lib.suggestions?.length&&<details className="processing-card workflow-proposals" open>
          <summary>Предлагаемые правки · {lib.suggestions.length}</summary>
          {lib.suggestions.slice(0,20).map(s=><div className="dictionary-proposal" key={s.index}>
            <p>{s.before}</p><p><strong>{s.after}</strong></p>
            <Button disabled={busy} onClick={()=>void action('acceptTerm',{index:s.index})}>Принять в реплике {s.index+1}</Button>
          </div>)}
        </details>}
        <input type="search" aria-label="Поиск по расшифровке" placeholder="Найти реплику или спикера" value={find} onChange={e=>{setFind(e.target.value);setChunk(0);setHighlight(-1)}}/>
        {(term||speakerFilter)&&<div className="segment-search-result">
          <span role="status">{rows.length?'Найдено реплик: '+rows.length:'Реплик не найдено'}</span>
          <Button variant="ghost" onClick={()=>{setFind('');setSpeakerFilter('');setChunk(0);setHighlight(-1)}}>Сбросить поиск</Button>
        </div>}
        <div className="segment-list">
          {visibleRows.map(({seg,i})=><div key={i} tabIndex={-1} data-index={i} className={'segment-row'+(highlight===i?' highlighted':'')}>
            <button type="button" className="time-link" disabled={!canPlay} title={seg.start===null?'Начало аудиофрагмента':'Воспроизвести с этой реплики'}
              onClick={()=>{setHighlight(i);jump(seg.at,seg.start===null?undefined:i)}}><Play size={12}/>{seg.start===null?'≈ ':''}{time(seg.at)}</button>
            {edit?<div className="segment-editor">
              <input aria-label={'Спикер '+(i+1)} maxLength={120} placeholder="Спикер" value={seg.speaker} onChange={e=>update(i,{...seg,speaker:e.target.value})}/>
              {!!speakerItems.length&&<Combo label={'Выбрать спикера для реплики '+(i+1)} value={seg.speaker}
                options={[{id:'',label:'Спикер не указан'},...speakerItems.map(s=>({id:s.speaker,label:s.speaker}))]}
                onChange={speaker=>update(i,{...seg,speaker})}/>}
              <textarea aria-label={'Реплика '+(i+1)} rows={Math.min(10,Math.max(2,Math.ceil(seg.text.length/55)))} value={seg.text} onChange={e=>update(i,{...seg,text:e.target.value})}/>
            </div>:<div>{seg.speaker&&<SpeakerBadge name={seg.speaker}/>}
              {split?.source===seg.speaker&&<label className="speaker-pick"><input type="checkbox" checked={split.indices.includes(i)} onChange={e=>setSplit({...split,indices:e.target.checked?[...split.indices,i]:split.indices.filter(index=>index!==i)})}/>Выбрать реплику {i+1}</label>}
              {!!seg.overlap?.length&&<small className="speaker-overlap">Перекрытие · {seg.overlap.join(', ')}</small>}
              {seg.speaker_change&&!seg.speaker&&<small className="speaker-overlap">Смена спикера внутри реплики</small>}<p>{seg.text}</p>
              {seg.stt_correction?.raw===seg.text&&<details><summary>Версия со словарём STT</summary><p>{seg.stt_correction.text}</p></details>}</div>}
          </div>)}
        </div>
        {rows.length>40&&<div className="rec-buttons"><Button disabled={!chunk} onClick={()=>turnPage(chunk-1)}>Назад</Button>
          <span>{chunk+1} из {Math.ceil(rows.length/40)}</span><Button disabled={chunk+1>=Math.ceil(rows.length/40)} onClick={()=>turnPage(chunk+1)}>Далее</Button></div>}
      </>}
    </>}
    {page==='minutes'&&<>
      <div className="material-tools"><div><strong>{llm.name}</strong><p>{llm.settings.llm_model}</p></div>
        <Combo label="Детализация протокола" value={detail} options={detailOptions} onChange={setDetail}/>
        <Button variant="primary" disabled={busy||!count} onClick={()=>confirm({title:'Сформировать протокол?',
          body:'Текст встречи будет передан в '+llm.name+' · '+llm.settings.llm_model+' ('+llm.settings.llm_url+'). '+(item.minutes?'Предыдущий протокол заменится после успешного анализа.':'Аудио останется на компьютере.'),
          action:'Сформировать',run:()=>void action('analyze',{detail,confirmed:true})})}>
          <Sparkles size={16}/>{item.minutes?'Обновить':'Сформировать'}</Button>
        {!!item.minutes&&!!tts&&<Button disabled={busy||state.audio.recording} onClick={()=>confirm({title:'Озвучить итоги встречи?',
          body:'Голосовой профиль · '+tts.name+' ('+tts.engine+(tts.url?' · '+tts.url:'')+'). Будет озвучено только краткое содержание.',
          action:'Озвучить',run:()=>void action('speakMinutes',{confirmed:true})
        })}><Headphones size={15}/>Озвучить итоги</Button>}
      </div>
      <p className="hint">{detailPurpose[detail]}</p>
      {!count&&<p>Сначала получите расшифровку встречи.</p>}
      {item.minutes?<article className="minutes-body">
        <p className="archive-info">{detailOptions.find(o=>o.id===item.minutes?.detail)?.label} протокол · {item.minutes.model}. Проверьте выводы AI по репликам.{item.minutes.discarded?' Неподтверждённые поля пропущены.':''}</p>
        {item.minutes.detail!=='brief'&&<div className="minute-switch">
          <Button variant="ghost" aria-pressed={!brief} onClick={()=>setBrief(false)}>По разделам</Button>
          <Button variant="ghost" aria-pressed={brief} onClick={()=>setBrief(true)}>Краткое содержание</Button>
        </div>}
        {((brief&&!briefView)||(briefView&&!hasOutcomes))&&item.minutes.highlights?.length?<div className="minutes-highlights">
          {item.minutes.highlights.map((row,i)=><div className="minute-line" key={i}><span>{row.text}</span>
            {evidenceLinks(row)}
          </div>)}</div>:brief&&!briefView?<p>{item.minutes.summary}</p>:<>
        {(!briefView||!hasOutcomes)&&!!(item.minutes.intro??item.minutes.summary)&&<p>{item.minutes.intro??item.minutes.summary}</p>}
        {noteGroups.filter(([name,group])=>briefView?name!=='Ход обсуждения'&&group.length>0:
          (name!=='Ход обсуждения'&&name!=='Даты событий')||group.length>0).map(([name,group])=><section key={name}><h3>{name}</h3>
          {!group.length&&<p className="nothing">AI не выделил сведений для этого раздела</p>}
          {group.map((row,i)=><div className="minute-line" key={i}><div>{row.text}
            {name==='Поручения'&&<small>{row.owner?'Ответственный — '+row.owner:'Ответственный не определён'}. {row.due?'Срок — '+row.due:'Срок не установлен'}.</small>}</div>
            {evidenceLinks(row)}
          </div>)}</section>)}</>}
      </article>:!!count&&<p className="archive-info">AI выделит решения, поручения, сроки, открытые вопросы и упомянутые задачи.</p>}
    </>}
    {page==='export'&&<div className="export-grid">
      <Field label="Материал"><Combo label="Материал для экспорта" value={kind} options={[...(item.minutes?[{id:'minutes',label:'Протокол'}]:[]),...(count?[{id:'transcript',label:'Полная расшифровка'}]:[]),...(item.hasOriginal?[{id:'original',label:'Исходный текст STT'}]:[]),{id:'audio',label:'Аудио'}]}
        onChange={value=>{setKind(value);setExt(value==='audio'?'wav':'docx')}}/></Field>
      <Field label="Тип файла"><Combo label="Тип файла" value={ext} options={formats.map(id=>({id,label:({docx:'Word (.docx)',md:'Markdown (.md)',mp4:'MP4 · аудио AAC'} as Record<string,string>)[id]||id.toUpperCase()}))} onChange={setExt}/></Field>
      {kind==='audio'&&<Field label="Дорожка"><Combo label="Дорожка экспорта" value={selection} options={trackOptions(item)} onChange={setSelection}/></Field>}
      <div className="rec-buttons"><Button variant="primary" disabled={busy} onClick={()=>void action('export',{kind,ext,track:selection})}><Download size={16}/>Сохранить как…</Button></div>
      {kind==='transcript'&&!timed&&<p>Экспорт SRT и VTT доступен с временными метками STT.</p>}
      <p>Выберите имя и папку в окне сохранения. Файл вне библиотеки доступен без переключения профиля.</p>
    </div>}
  </section>
}
