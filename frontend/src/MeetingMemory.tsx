import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, BookOpen, Download, History, Search, Settings2, SlidersHorizontal, Sparkles, X } from 'lucide-react'
import { Button, Combo, Confirm, Field, Toggle } from './components'
import type { MemoryFact, Send, State } from './types'
import './memory.css'

const tabs=[['overview','Обзор'],['search','Поиск'],['task','Поручения'],['decision','Решения'],['question','Открытые вопросы'],
  ['review','Проверка'],['report','Отчёт за период']] as const
type Tab=typeof tabs[number][0]
const statuses={pending:'Ожидает подтверждения',open:'Открыто',progress:'В работе',done:'Выполнено',cancelled:'Отменено',clarify:'Требует уточнения'}
const kinds={task:'Поручение',decision:'Решение',question:'Вопрос',jira:'Задача',system:'Система',fragment:'Фрагмент',
  milestone:'Дата события',blocker:'Блокер',project:'Проект'}
const groups=[['open','Незавершённые поручения'],['deadlines','Ближайшие сроки'],['overdue','Просроченные поручения'],
  ['questions','Открытые вопросы'],['blockers','Известные блокеры'],['decisions','Последние решения'],
  ['changes','Изменения договорённостей'],['topics','Темы для обсуждения']] as const
const reportGroups=[['completed','Выполненные поручения'],['open','Текущие задачи'],['decisions','Принятые решения'],
  ['questions','Оставшиеся проблемы'],['planned','Запланированные действия']] as const
const metrics=[['meetings','Совещаний'],['open','Открытых поручений'],['decisions','Подтверждённых решений'],
  ['questions','Открытых вопросов'],['deadlines','Ближайших сроков'],['overdue','Просрочено'],['pending','К проверке']] as const
const empty={query:'',since:'',until:'',meeting:'',project:'',owner:'',task:'',status:'',deadline:'',mine:false,offset:0,category:''}
const taskViews=[['','Все'],['open','Открытые'],['progress','В работе'],['done','Выполненные'],
  ['overdue','Просроченные'],['cancelled','Отменённые'],['clarify','Требуют уточнения']] as const
const categories=[{id:'',label:'Все категории'},{id:'decision',label:'Решения'},{id:'task',label:'Поручения'},
  {id:'question',label:'Открытые вопросы'},{id:'milestone',label:'Даты событий'},{id:'support',label:'Вспомогательные сведения'}]
const time=(at:number)=>[at/3600,at/60%60,at%60].map(x=>String(Math.floor(x)).padStart(2,'0')).join(':')
const changeLabels:Record<string,string>={document_linked:'Связан документ',document_removed:'Снята связь с документом',
  superseded:'Заменено новой записью',supersedes:'Уточняет прежнюю запись'}

export function MeetingMemory({state,send,visit}:{state:State;send:Send;visit:()=>void}){
  const lib=state.library, view=lib?.memory
  const active=state.profiles.find(p=>p.id===state.activeProfile)
  const ai=state.profiles.find(p=>p.id===lib?.processing?.llm&&p.scope===active?.scope)||active
  const [tab,setTab]=useState<Tab>('overview')
  const [filters,setFilters]=useState(empty)
  const [applied,setApplied]=useState(empty)
  const [filtersOpen,setFiltersOpen]=useState(false)
  const [settingsOpen,setSettingsOpen]=useState(false)
  const [excluded,setExcluded]=useState<string[]>([])
  const [comment,setComment]=useState('')
  const [advance,setAdvance]=useState<string|null>(null)
  const [edit,setEdit]=useState<MemoryFact|null>(null)
  const [link,setLink]=useState<{row:MemoryFact;id:string;index:number}|null>(null)
  const [prepDocs,setPrepDocs]=useState<string[]>([])
  const [prepMcp,setPrepMcp]=useState(false)
  const [confirm,setConfirm]=useState<{title:string;body:string;run:()=>void}|null>(null)
  const [format,setFormat]=useState('docx')
  const [myName,setMyName]=useState('')
  const [semanticUrl,setSemanticUrl]=useState('')
  const [semanticModel,setSemanticModel]=useState('')
  const [semanticApi,setSemanticApi]=useState('ollama')
  const [semanticEnabled,setSemanticEnabled]=useState(false)
  const busy=!!lib?.busy||!!state.capture?.active
  const attachments=(state.documents?.items||[]).filter(doc=>doc.count>0&&!doc.image)
  const availableMcp=!!state.memoryAnswer?.copilotSources?.some(source=>source.kind==='external')
  const initialized=useRef(false)
  const query=(target=tab,options=applied)=>({...options,kind:['task','decision','question'].includes(target)?target:'',
    queue:target==='review',category:target==='review'?options.category:'',
    current:target==='task'&&['open','progress','clarify'].includes(options.status)})
  const execute=(action:string,data:object={},target=tab,options=filters)=>
    send('library:memory'+action,{...data,view:target,filters:query(target,options)})
  const command=(target:Tab)=>target==='overview'?'Overview':target==='report'?'Report':'Search'
  useEffect(()=>{
    if(lib&&!busy&&!initialized.current){
      initialized.current=true
      void execute('Overview',{},'overview',empty)
    }
  },[lib,busy])
  useEffect(()=>{setMyName(view?.owner||'')},[view?.owner])
  useEffect(()=>{
    setSemanticUrl(view?.embeddings?.url||'http://127.0.0.1:11434')
    setSemanticModel(view?.embeddings?.model||'')
    setSemanticApi(view?.embeddings?.api||'ollama')
    setSemanticEnabled(!!view?.embeddings?.enabled)
  },[view?.embeddings?.url,view?.embeddings?.model,view?.embeddings?.api,view?.embeddings?.enabled])
  useEffect(()=>{
    if(!advance||busy||!view||lib?.error||view.items.some(row=>row.id===advance))return
    setAdvance(null)
    setEdit(view.items[0]?{...view.items[0]}:null)
  },[advance,busy,view,lib?.error])
  const reset=()=>{
    setFilters(empty);setApplied(empty);setExcluded([]);void execute(command(tab),{},tab,empty)
  }
  const select=(value:Tab)=>{
    setTab(value);setEdit(null)
    const next={...applied,query:value==='overview'||value==='report'?'':applied.query,offset:0,
      status:value==='task'?applied.status:'',deadline:value==='task'?applied.deadline:'',mine:value==='task'&&applied.mine}
    setFilters(next);setApplied(next);setExcluded([])
    void execute(command(value),{},value,next)
  }
  const search=()=>{
    const next={...filters,offset:0}
    const target=tab==='overview'&&next.query?'search':tab
    setTab(target);setFilters(next);setApplied(next);setExcluded([]);void execute(command(target),{},target,next)
  }
  const ask=()=>{
    const question=filters.query.trim()
    if(!question)return
    setConfirm({title:'Отправить вопрос в AI?',
      body:'Будут переданы вопрос и до 8 подтверждённых записей этого профиля в '+ai?.name+' · '+ai?.settings.llm_model+'.',
      run:()=>{const next={...filters,offset:0};setTab('search');setApplied(next);void execute('Ask',{question,confirmed:true},'search',next)}})
  }
  const semantic=()=>{
    const next={...filters,offset:0}
    setConfirm({title:'Запустить поиск по смыслу?',
      body:'Запрос и до 48 подтверждённых записей для индексации будут переданы настроенному сервису embeddings этого профиля.',
      run:()=>{setTab('search');setApplied(next);void execute('Semantic',{confirmed:true},'search',next)}})
  }
  const jump=(row:MemoryFact,ref:number)=>{
    visit();void send('library:memorySource',{id:row.id,ref,play:false})
  }
  const card=(row:MemoryFact,controls=true)=><article className="memory-card" key={row.id}>
    <header><span>{kinds[row.kind as keyof typeof kinds]||row.kind}</span>
      <small>{row.superseded_by?'Есть более поздняя запись':row.kind==='fragment'?'Расшифровка':
        row.confirmed?statuses[row.status as keyof typeof statuses]:'Предложение · ожидает подтверждения'}</small></header>
    <p>{row.text}</p>
    {!!row.conflict_fields?.length&&<p role="note">Различаются · {row.conflict_fields.join(', ')}</p>}
    {row.previous&&<details><summary>Предыдущая версия</summary><p>{row.previous.text}</p>
      <small>{[row.previous.owner,row.previous.due,statuses[row.previous.status as keyof typeof statuses]].filter(Boolean).join(' · ')}</small></details>}
    {(row.owner||row.due||row.task||row.project)&&<small>{[row.owner,row.due,row.task,row.project].filter(Boolean).join(' · ')}</small>}
    <div className="memory-sources" aria-label="Источники">
      {row.refs.map(ref=><Button key={ref.ref} variant="ghost" title={ref.quote} disabled={busy||!row.active} onClick={()=>jump(row,ref.ref)}>
        <span>{row.title} · {row.day.slice(0,10)} · {ref.at===null?'Реплика '+ref.ref:time(ref.at)}</span><ArrowUpRight size={14}/></Button>)}
    </div>
    {row.documents?.map(doc=><details key={doc.id}><summary>{doc.name} · {doc.location}</summary>
      <blockquote>{doc.text}</blockquote>
      {controls&&<Button disabled={busy} variant="ghost" onClick={()=>setConfirm({title:'Убрать связь с документом?',
        body:'Цитата останется в истории этой записи.',
        run:()=>void execute('UnlinkDocument',{id:row.id,revision:row.revision,document:doc.id})})}>Убрать связь</Button>}
    </details>)}
    {controls&&row.kind!=='fragment'&&<div className="rec-buttons">
      <Button disabled={busy} onClick={()=>setEdit({...row})}>{row.confirmed?'Изменить':'Проверить и подтвердить'}</Button>
      <Button variant="ghost" disabled={busy} onClick={()=>void execute('Related',{id:row.id})}><History size={15}/>История и связи</Button>
      {!!attachments.length&&<Button variant="ghost" disabled={busy} onClick={()=>setLink({row,id:attachments[0].id,index:1})}>Связать документ</Button>}
      {!!row.confirmed&&<Button variant="ghost" disabled={busy} onClick={()=>setConfirm({title:'Снять подтверждение?',
        body:'Запись вернётся в очередь проверки. История изменений сохранится.',
        run:()=>void execute('Update',{id:row.id,revision:row.revision,status:'pending',confirmed:false,withdraw:true},tab,applied)})}>Снять подтверждение</Button>}
    </div>}
  </article>
  const save=(value:MemoryFact)=>{
    const next=tab==='review'
    void execute('Update',{id:value.id,revision:value.revision,text:value.text,owner:value.owner,
      due:value.due,task:value.task,project:value.project,status:value.status,confirmed:true},tab,applied)
      .then(ok=>{if(ok){setEdit(null);if(next)setAdvance(value.id)}})
  }
  const chips=([
    ['meeting',view?.meetings.find(m=>m.id===applied.meeting)?.title||applied.meeting],
    ['project',applied.project?'Проект · '+applied.project:''],
    ['owner',applied.owner?'Ответственный · '+applied.owner:''],
    ['task',applied.task],['since',applied.since?'с '+applied.since:''],['until',applied.until?'до '+applied.until:''],
    ['status',statuses[applied.status as keyof typeof statuses]],['deadline',applied.deadline?'Просроченные':''],
    ['mine',applied.mine?'Мои поручения':''],
  ] as const).filter(([,label])=>!!label)
  const remove=(key:typeof chips[number][0])=>{
    const next={...applied,[key]:key==='mine'?false:'',offset:0}
    setApplied(next);setFilters(next);setExcluded([]);void execute(command(tab),{},tab,next)
  }
  const exportPeriod=()=>{
    const data=view?.report?.groups
    if(!data)return
    const reviewed=Object.fromEntries(reportGroups.flatMap(([key])=>(data[key]||[])
      .filter(row=>!excluded.includes(key+':'+row.id)).map(row=>[key+':'+row.id,row.revision])))
    setConfirm({title:'Подтвердить отчёт?',
      body:'В файл войдут отмеченные записи с источниками и ваш комментарий.',
      run:()=>void execute('Export',{format,period:true,confirmed:true,reviewed,comment},'report',applied)})
  }
  if(!lib)return <p>Откройте библиотеку профиля.</p>
  return <section className="memory-page">
    <form className="memory-searchbar" onSubmit={e=>{e.preventDefault();search()}}>
      <input aria-label="Поиск по памяти" value={filters.query} maxLength={500}
        placeholder="Термин, номер задачи или вопрос" onChange={e=>setFilters({...filters,query:e.target.value})}/>
      <div className="rec-buttons">
        <Button type="submit" disabled={busy} variant="primary"><Search size={16}/>Найти</Button>
        <Button type="button" disabled={busy||!filters.query.trim()} onClick={ask}><Sparkles size={16}/>Поиск с AI</Button>
        {!!view?.embeddings?.enabled&&<Button type="button" disabled={busy||!filters.query.trim()}
          onClick={semantic}>По смыслу</Button>}
        <Button type="button" aria-expanded={filtersOpen} aria-controls="memory-filters" onClick={()=>setFiltersOpen(!filtersOpen)}>
          <SlidersHorizontal size={16}/>Фильтры{chips.length?' · '+chips.length:''}</Button>
        <Button type="button" aria-label="Настройки памяти" title="Настройки памяти" onClick={()=>setSettingsOpen(true)}><Settings2 size={17}/></Button>
      </div>
    </form>
    <nav className="archive-tabs" aria-label="Разделы памяти">{tabs.map(([id,label])=><button key={id}
      disabled={busy} aria-pressed={tab===id} onClick={()=>select(id)}>{label}</button>)}</nav>
    {tab==='task'&&<nav className="archive-tabs" aria-label="Состояние поручений">
      {taskViews.map(([id,label])=><button key={id} disabled={busy} aria-pressed={(applied.deadline||applied.status)===id}
        onClick={()=>{const next={...applied,status:id==='overdue'?'':id,deadline:id==='overdue'?'overdue':'',offset:0}
          setApplied(next);setFilters(next);void execute('Search',{},tab,next)}}>{label}</button>)}
    </nav>}
    <div className="archive-note" role={lib.noticeScope!=='meetings'&&lib.error?'alert':'status'}>{(lib.noticeScope!=='meetings'&&(lib.error||lib.message))||(view?.fts===false?'Локальный поиск без FTS5':'Данные профиля · '+(active?.name||''))}
      {(lib.busy==='memory'||lib.busy==='memoryIndex')&&<Button onClick={()=>void send('library:cancel')}>Отменить</Button>}</div>
    {!!chips.length&&<div className="memory-chips" aria-label="Активные фильтры">{chips.map(([key,label])=><button type="button" key={key}
      disabled={busy} onClick={()=>remove(key)} aria-label={'Снять фильтр '+label}>{label}<X size={14}/></button>)}</div>}
    {filtersOpen&&<form id="memory-filters" className="memory-filters processing-card" onSubmit={e=>{e.preventDefault();search()}}>
      <Field label="Встреча"><Combo label="Встреча памяти" searchable options={[{id:'',label:'Все встречи'},...(view?.meetings||[]).map(x=>({id:x.id,label:x.title}))]}
        value={filters.meeting} onChange={meeting=>setFilters({...filters,meeting})}/></Field>
      {(['since','until','project','owner','task'] as const).map((field,i)=><Field key={field}
        label={['Дата с','Дата по','Проект','Ответственный','Номер задачи'][i]}><input type={i<2?'date':'text'}
          value={filters[field]} onChange={e=>setFilters({...filters,[field]:e.target.value})}/></Field>)}
      <Field label="Статус"><Combo label="Статус памяти" value={filters.status}
        options={[{id:'',label:'Любой'},...Object.entries(statuses).map(([id,label])=>({id,label}))]}
        onChange={status=>setFilters({...filters,status,deadline:''})}/></Field>
      {tab==='task'&&<div className="rec-buttons"><Toggle label="Мои поручения" checked={filters.mine}
        disabled={busy||!view?.owner} onChange={mine=>setFilters({...filters,mine})}/><span>Мои поручения</span></div>}
      <div className="rec-buttons"><Button type="submit" disabled={busy} variant="primary">Применить</Button>
        <Button type="button" disabled={busy} onClick={reset}>Сбросить</Button></div>
    </form>}
    {settingsOpen&&<Confirm title="Настройки памяти" confirm="Готово" variant="primary"
      onCancel={()=>setSettingsOpen(false)} onConfirm={()=>setSettingsOpen(false)}>
      <div className="memory-editor">
        <p>Индекс SQLite · {view?.fts===false?'локальный поиск':'FTS5'}. Обновляется из встреч этого профиля.</p>
        <Field label="Моё имя"><input value={myName} maxLength={120} onChange={e=>setMyName(e.target.value)}/></Field>
        <div className="rec-buttons">
          <Button disabled={busy||myName===(view?.owner||'')} onClick={()=>void execute('Owner',{owner:myName},tab,applied)}>Сохранить имя</Button>
          <Button disabled={busy} onClick={()=>void execute('Backup',{},tab,applied)}><Download size={15}/>Копия памяти</Button>
          <Button disabled={busy} onClick={()=>{setSettingsOpen(false);setConfirm({
            title:'Восстановить память?',body:'Выберите копию текущего профиля. Перед заменой текущая память будет сохранена отдельно.',
            run:()=>void execute('Restore',{confirmed:true},tab,applied)})}}>Восстановить</Button>
        </div>
        <details><summary>Поиск по смыслу · embeddings</summary>
          <div className="memory-editor">
            <Field label="Тип API"><Combo label="Тип API embeddings" value={semanticApi} onChange={setSemanticApi}
              options={[{id:'ollama',label:'Ollama'},{id:'openai',label:'OpenAI-compatible'}]}/></Field>
            <Field label="Адрес embeddings"><input maxLength={160} value={semanticUrl} onChange={e=>setSemanticUrl(e.target.value)}/></Field>
            <Field label="Embeddings-модель"><input maxLength={120} value={semanticModel} onChange={e=>setSemanticModel(e.target.value)}/></Field>
            <label><input type="checkbox" checked={semanticEnabled} onChange={e=>setSemanticEnabled(e.target.checked)}/> Включить семантический поиск</label>
            {active?.scope==='work'&&<p>Используйте embeddings на разрешённом HTTPS-шлюзе рабочего AI-профиля.</p>}
            {lib.noticeScope!=='meetings'&&(lib.error||lib.message)&&<p role="status">{lib.error||lib.message}</p>}
            <Button disabled={busy} onClick={()=>void execute('Embeddings',{url:semanticUrl,model:semanticModel,api:semanticApi,enabled:semanticEnabled},tab,applied)}>Сохранить параметры embeddings</Button>
            <div className="rec-buttons">
              <Button disabled={busy||!view?.embeddings?.model} onClick={()=>void execute('EmbeddingProbe',{},tab,applied)}>Проверить подключение</Button>
              <Button disabled={busy||!view?.embeddings?.model} onClick={()=>void execute('EmbeddingKey',{},tab,applied)}>
                {view?.embeddings?.hasKey?'Заменить ключ':'Указать ключ'}</Button>
              {view?.embeddings?.hasKey&&<Button disabled={busy} onClick={()=>void execute('EmbeddingUnkey',{},tab,applied)}>Удалить ключ</Button>}
            </div>
            {view?.embeddingIndex&&<p role="status">Проиндексировано {view.embeddingIndex.indexed} из {view.embeddingIndex.total} подтверждённых записей.</p>}
            <Button disabled={busy||!view?.embeddings?.enabled||!view?.embeddingIndex?.total||
              view.embeddingIndex.indexed===view.embeddingIndex.total} onClick={()=>{
                setSettingsOpen(false)
                setConfirm({title:'Индексировать подтверждённые записи?',body:'Необработанные записи этой библиотеки будут переданы выбранному сервису embeddings. Индексацию можно остановить и продолжить с сохранённого места.',
                  run:()=>void execute('EmbeddingIndex',{confirmed:true},tab,applied)})
              }}>{view?.embeddingIndex?.indexed?'Продолжить индексацию':'Построить индекс'}</Button>
          </div>
        </details>
      </div>
    </Confirm>}
    {tab==='overview'&&<>
      <dl className="memory-metrics">{metrics.map(([key,label])=><div key={key}><dt>{label}</dt><dd>{view?.counts?.[key]??'—'}</dd></div>)}</dl>
      <div className="rec-buttons"><div className="memory-export" role="group" aria-label="Экспорт сводки"><Combo label="Формат сводки" value={format} onChange={setFormat}
        options={['docx','md','txt'].map(id=>({id,label:id.toUpperCase()}))}/>
        <Button disabled={busy||!view?.overview} onClick={()=>void execute('Export',{format,documents:prepDocs,includeMcp:prepMcp},tab,applied)}><Download size={15}/>Экспорт сводки</Button></div>
        {!!view?.counts?.pending&&<Button onClick={()=>select('review')} disabled={busy}>Проверить предложения</Button>}</div>
      {(attachments.length>0||availableMcp)&&<details className="processing-card">
        <summary>Материалы к совещанию</summary>
        {attachments.map(doc=><label key={doc.id} className="setting-row"><span>{doc.name}</span>
          <input type="checkbox" checked={prepDocs.includes(doc.id)} onChange={e=>setPrepDocs(
            e.target.checked?[...prepDocs,doc.id]:prepDocs.filter(id=>id!==doc.id))}/></label>)}
        {availableMcp&&<label className="setting-row"><span>Уже полученные источники MCP</span>
          <input type="checkbox" checked={prepMcp} onChange={e=>setPrepMcp(e.target.checked)}/></label>}
        <Button disabled={busy} onClick={()=>void execute('Overview',{documents:prepDocs,includeMcp:prepMcp},tab,applied)}>
          Обновить сводку</Button>
      </details>}
      {!!view?.preparationSources?.length&&<section className="memory-group"><h3>Выбранные материалы</h3>
        {view.preparationSources.map((source,i)=><details className="memory-card" key={i}>
          <summary>{source.name} · {source.location}</summary><p>{source.text}</p>
        </details>)}</section>}
      {view?.overview&&!Object.values(view.overview).some(rows=>rows.length)&&<p>По выбранным условиям нет подтверждённых сведений. Измените фильтры или проверьте предложения.</p>}
      {groups.filter(([id])=>!!view?.overview?.[id]?.length).map(([id,title])=><section className="memory-group" key={id}><h3>{title}</h3>
        {view!.overview![id].slice(0,12).map(row=>card(row,false))}
      </section>)}
    </>}
    {tab==='search'&&view?.answer&&<section className="processing-card">
      <p role="status">{view.answer.text}</p>{view.answer.items.map(row=>card(row,false))}
      {!!view.answer.local?.length&&<details><summary>Исходные результаты поиска · {view.answer.local.length}</summary>
        {view.answer.local.map(row=>card(row))}</details>}
      <details><summary>Показатели поиска</summary><p>
        {[
          view.answer.retrievalMs!==undefined?'Поиск · '+view.answer.retrievalMs+' мс':'',
          view.answer.candidates!==undefined?'Записей в запросе · '+view.answer.candidates:'',
          view.answer.contextBytes!==undefined?'Объём · '+view.answer.contextBytes+' Б':'',
          view.answer.firstMs!=null?'Первый текст · '+view.answer.firstMs+' мс':'',
          view.answer.elapsedMs!==undefined?'Ответ · '+view.answer.elapsedMs+' мс':'',
        ].filter(Boolean).join(' · ')}
      </p></details>
    </section>}
    {tab==='report'&&<section className="memory-group">
      <div className="processing-card">
        <h3>Отчёт за период</h3>
        <div className="memory-filters">
          <Field label="Дата с"><input type="date" value={filters.since} onChange={e=>setFilters({...filters,since:e.target.value})}/></Field>
          <Field label="Дата по"><input type="date" value={filters.until} onChange={e=>setFilters({...filters,until:e.target.value})}/></Field>
          <Field label="Проект"><input value={filters.project} onChange={e=>setFilters({...filters,project:e.target.value})}/></Field>
        </div>
        <Button disabled={busy} onClick={search}>Сформировать отчёт</Button>
        {view?.report&&<><p>{view.report.period.join(' — ')}{applied.project?' · '+applied.project:''}</p>
          {Object.values(view.report.groups).some(rows=>rows.length>=120)&&<p>Показано до 120 записей в разделе. Для детализации уточните фильтры.</p>}</>}
      </div>
      {view?.report&&<>
        {!reportGroups.some(([key])=>view.report!.groups[key]?.length)&&<p>За выбранный период нет подтверждённых сведений по этим условиям.</p>}
        {reportGroups.filter(([key])=>view.report!.groups[key]?.length).map(([key,label])=><section className="memory-group" key={key}><h3>{label}</h3>
          {view.report!.groups[key].map(row=>{
            const id=key+':'+row.id
            return <div key={id} className="memory-report-item">
              <label><input type="checkbox" checked={!excluded.includes(id)}
                onChange={e=>setExcluded(e.target.checked?excluded.filter(x=>x!==id):[...excluded,id])}/>Включить в отчёт</label>
              {card(row)}
            </div>
          })}
        </section>)}
        <Field label="Комментарий к отчёту"><textarea maxLength={4000} value={comment} onChange={e=>setComment(e.target.value)}/></Field>
        <div className="rec-buttons"><Combo label="Формат отчёта" value={format} onChange={setFormat}
          options={['docx','md','txt'].map(id=>({id,label:id.toUpperCase()}))}/>
          <Button disabled={busy} onClick={exportPeriod}><Download size={15}/>Подтвердить и экспортировать</Button></div>
      </>}
    </section>}
    {tab==='review'&&<div className="memory-filters">
      <Combo searchable label="Встреча в очереди" value={applied.meeting} options={[{id:'',label:'Все встречи'},
        ...(view?.meetings||[]).map(row=>({id:row.id,label:row.title}))]} onChange={meeting=>{
        const next={...applied,meeting,offset:0};setApplied(next);setFilters(next);void execute('Search',{},tab,next)
      }}/>
      <Combo label="Категория очереди" value={applied.category} options={categories} onChange={category=>{
        const next={...applied,category,offset:0};setApplied(next);setFilters(next);void execute('Search',{},tab,next)
      }}/>
      {!!view?.items.length&&<Button disabled={busy} variant="primary" onClick={()=>setEdit({...view.items[0]})}>Начать проверку</Button>}
    </div>}
    {tab!=='overview'&&tab!=='report'&&<section className="memory-group">
      {view?.items.length?view.items.map(row=>card(row)):<p><BookOpen size={16}/> Записей по этим условиям нет.</p>}
      <div className="rec-buttons">{(applied.offset>0||view?.more)&&<>
        <Button disabled={busy||!applied.offset} onClick={()=>{const next={...applied,offset:Math.max(0,applied.offset-60)};setApplied(next);void execute('Search',{},tab,next)}}>Назад</Button>
        <Button disabled={busy||!view?.more} onClick={()=>{const next={...applied,offset:applied.offset+60};setApplied(next);void execute('Search',{},tab,next)}}>Далее</Button>
      </>}</div>
    </section>}
    {view?.detail&&<section className="memory-group"><h3>История и связанные источники</h3>
      {view.detail.history.map(item=><div className="memory-card" key={item.revision}>
        <small>Версия {item.revision} · {item.changed.slice(0,19).replace('T',' ')} · {statuses[item.snapshot.status as keyof typeof statuses]}</small>
        <p>{item.snapshot.text}</p><small>{[item.snapshot.owner,item.snapshot.due,item.snapshot.task,
          changeLabels[item.snapshot.event||'']].filter(Boolean).join(' · ')}</small>
      </div>)}
      {view.detail.linked.map(row=>card(row,false))}
      {!!view.detail.conflicts?.length&&<h4>Различия по той же задаче</h4>}
      {view.detail.related.map(row=>{
        const conflict=view.detail!.conflicts?.find(item=>item.item.id===row.id)
        const current=view.detail!.history[0]?.snapshot
        const canReplace=!!current?.confirmed&&!!row.confirmed&&['decision','task'].includes(row.kind)
          &&row.day>current.day&&(!row.task||!current.task||row.task===current.task)
        return <div key={row.id}>{card(conflict?{...row,conflict_fields:conflict.fields}:row,false)}
          {canReplace&&<Button disabled={busy} onClick={()=>setConfirm({
            title:'Подтвердить изменение?',body:'Оба источника сохранятся. Новая запись относится к более поздней встрече.',
            run:()=>void execute('Supersede',{earlier:view.detail!.id,later:row.id,confirmed:true}),
          })}>Отметить как новую версию</Button>}</div>
      })}
      {view.detail.statusProposals.map(row=><div key={row.id}><p>Возможное изменение статуса · {statuses[row.proposed as keyof typeof statuses]}</p>
        {card(row,false)}
        <Button disabled={busy} onClick={()=>{const target=view.items.find(item=>item.id===view.detail?.id)
          if(target)setEdit({...target,status:row.proposed||target.status})}}>Проверить изменение</Button></div>)}
    </section>}
    {edit&&<Confirm title={edit.confirmed?'Изменить сведения':'Подтвердить по источнику'} confirm={tab==='review'?'Подтвердить и далее':'Сохранить'}
      variant="primary" onCancel={()=>{setEdit(null);setAdvance(null)}}
      onConfirm={()=>save(edit)}><div className="memory-editor">
      <div className="memory-citations"><strong>Цитаты из встречи</strong>{edit.refs.map(ref=><blockquote key={ref.ref}>
        {ref.quote}<small>{edit.title} · {ref.at===null?'Реплика '+ref.ref:time(ref.at)}{ref.speaker?' · '+ref.speaker:''}</small>
        <Button type="button" variant="ghost" disabled={busy} onClick={()=>{setEdit(null);jump(edit,ref.ref)}}>Открыть реплику</Button>
      </blockquote>)}</div>
      {tab==='review'&&<Button type="button" onClick={()=>{
        const index=view?.items.findIndex(row=>row.id===edit.id)??-1
        const row=view?.items[index+1];setEdit(row?{...row}:null)
      }}>Пропустить запись</Button>}
      <Field label="Описание"><textarea value={edit.text} maxLength={2000} onChange={e=>setEdit({...edit,text:e.target.value})}/></Field>
      {(['owner','due','task','project'] as const).map((key,i)=><Field key={key} label={['Ответственный','Срок','Номер задачи','Проект'][i]}>
        <input value={edit[key]} onChange={e=>setEdit({...edit,[key]:e.target.value})}/></Field>)}
      <Field label="Статус"><Combo label="Статус записи" value={edit.status==='pending'?'open':edit.status} onChange={status=>setEdit({...edit,status})}
        options={Object.entries(statuses).filter(([id])=>id!=='pending'&&(edit.kind==='task'||['open','cancelled'].includes(id)))
          .map(([id,label])=>({id,label}))}/></Field>
      <p>Срок вроде «до пятницы» сохранится в исходной формулировке. Проверьте цитаты перед сохранением.</p>
    </div></Confirm>}
    {link&&<Confirm title="Связать документ" confirm="Связать" variant="primary" onCancel={()=>setLink(null)}
      onConfirm={()=>{void execute('Document',{id:link.row.id,revision:link.row.revision,document:link.id,index:link.index})
        .then(ok=>{if(ok)setLink(null)})}}>
      <Field label="Документ"><Combo label="Документ из разговора" searchable options={attachments.map(doc=>({id:doc.id,label:doc.name}))}
        value={link.id} onChange={id=>setLink({...link,id,index:1})}/></Field>
      <Field label="Номер фрагмента"><input type="number" min={1} max={attachments.find(doc=>doc.id===link.id)?.count||1}
        value={link.index} onChange={e=>setLink({...link,index:Number(e.target.value)})}/></Field>
      <p>Номер фрагмента доступен в предпросмотре вложения. В памяти сохранится цитата с указателем.</p>
    </Confirm>}
    {confirm&&<Confirm title={confirm.title} confirm="Подтвердить" onCancel={()=>setConfirm(null)}
      onConfirm={()=>{setConfirm(null);confirm.run()}}><p>{confirm.body}</p></Confirm>}
  </section>
}
