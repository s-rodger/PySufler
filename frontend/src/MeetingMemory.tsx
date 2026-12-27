import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, BookOpen, Download, History, Search, Sparkles } from 'lucide-react'
import { Button, Combo, Confirm, Field, Toggle } from './components'
import type { MemoryFact, Send, State } from './types'
import './memory.css'

const tabs=[['overview','Обзор'],['search','Поиск'],['task','Поручения'],['decision','Решения'],['question','Открытые вопросы']] as const
type Tab=typeof tabs[number][0]
const statuses={pending:'Ожидает подтверждения',open:'Открыто',progress:'В работе',done:'Выполнено',cancelled:'Отменено'}
const kinds={task:'Поручение',decision:'Решение',question:'Вопрос',jira:'Задача',system:'Система',fragment:'Фрагмент'}
const groups=[['open','Незавершённые поручения'],['deadlines','Ближайшие сроки'],['questions','Открытые вопросы'],
  ['decisions','Последние решения'],['changes','Изменения договорённостей']] as const
const empty={query:'',since:'',until:'',meeting:'',project:'',owner:'',task:'',status:'',mine:false,offset:0}
const time=(at:number)=>[at/3600,at/60%60,at%60].map(x=>String(Math.floor(x)).padStart(2,'0')).join(':')

export function MeetingMemory({state,send,visit}:{state:State;send:Send;visit:()=>void}){
  const lib=state.library, view=lib?.memory
  const active=state.profiles.find(p=>p.id===state.activeProfile)
  const ai=state.profiles.find(p=>p.id===lib?.processing?.llm&&p.scope===active?.scope)||active
  const [tab,setTab]=useState<Tab>('overview')
  const [filters,setFilters]=useState(empty)
  const [question,setQuestion]=useState('')
  const [edit,setEdit]=useState<MemoryFact|null>(null)
  const [confirm,setConfirm]=useState<{title:string;body:string;run:()=>void}|null>(null)
  const [format,setFormat]=useState('docx')
  const [myName,setMyName]=useState('')
  const busy=!!lib?.busy||!!state.capture?.active
  const initialized=useRef(false)
  const query=(target=tab,options=filters)=>({...options,kind:['task','decision','question'].includes(target)?target:''})
  const execute=(action:string,data:object={},target=tab,options=filters)=>
    send('library:memory'+action,{...data,filters:query(target,options)})
  useEffect(()=>{
    if(lib&&!busy&&!initialized.current){
      initialized.current=true
      void execute('Overview',{},'overview',empty)
    }
  },[lib,busy])
  useEffect(()=>{setMyName(view?.owner||'')},[view?.owner])
  const reset=()=>{
    setFilters(empty);void execute(tab==='overview'?'Overview':'Search',{},tab,empty)
  }
  const select=(value:Tab)=>{
    setTab(value);setEdit(null)
    const next={...filters,offset:0,mine:value==='task'&&filters.mine}
    setFilters(next)
    void execute(value==='overview'?'Overview':'Search',{},value,next)
  }
  const search=()=>{
    const next={...filters,offset:0}
    setFilters(next);void execute(tab==='overview'?'Overview':'Search',{},tab,next)
  }
  const jump=(row:MemoryFact,ref:number)=>{
    visit();void send('library:memorySource',{id:row.id,ref})
  }
  const card=(row:MemoryFact,controls=true)=><article className="memory-card" key={row.id}>
    <header><span>{kinds[row.kind as keyof typeof kinds]||row.kind}</span>
      <small>{row.superseded_by?'Есть более позднее решение':row.kind==='fragment'?'Расшифровка':
        row.confirmed?statuses[row.status as keyof typeof statuses]:'Предложение · ожидает подтверждения'}</small></header>
    <p>{row.text}</p>
    {(row.owner||row.due||row.task||row.project)&&<small>{[row.owner,row.due,row.task,row.project].filter(Boolean).join(' · ')}</small>}
    <div className="memory-sources" aria-label="Источники">
      {row.refs.map(ref=><Button key={ref.ref} variant="ghost" title={ref.quote} disabled={busy||!row.active} onClick={()=>jump(row,ref.ref)}>
        <span>{row.title} · {row.day.slice(0,10)} · {ref.at===null?'Реплика '+ref.ref:time(ref.at)}</span><ArrowUpRight size={14}/></Button>)}
    </div>
    {controls&&row.kind!=='fragment'&&<div className="rec-buttons">
      <Button disabled={busy} onClick={()=>setEdit({...row})}>{row.confirmed?'Изменить':'Проверить и подтвердить'}</Button>
      <Button variant="ghost" disabled={busy} onClick={()=>void execute('Related',{id:row.id})}><History size={15}/>История и связи</Button>
    </div>}
  </article>
  const save=(value:MemoryFact)=>{
    void execute('Update',{id:value.id,revision:value.revision,text:value.text,owner:value.owner,
      due:value.due,task:value.task,project:value.project,status:value.status,confirmed:true})
      .then(ok=>{if(ok)setEdit(null)})
  }
  if(!lib)return <p>Откройте библиотеку профиля.</p>
  return <section className="memory-page">
    <nav className="archive-tabs" aria-label="Разделы памяти">{tabs.map(([id,label])=><button key={id}
      disabled={busy} aria-pressed={tab===id} onClick={()=>select(id)}>{label}</button>)}</nav>
    <div className="archive-note" role={lib.error?'alert':'status'}>{lib.error||lib.message||(view?.fts===false?'Локальный поиск без FTS5':'Данные профиля · '+(active?.name||''))}
      {lib.busy==='memory'&&<Button onClick={()=>void send('library:cancel')}>Отменить</Button>}</div>
    <form className="memory-filters" onSubmit={e=>{e.preventDefault();search()}}>
      <Field label="Поиск по тексту"><input value={filters.query} onChange={e=>setFilters({...filters,query:e.target.value})}/></Field>
      <Field label="Встреча"><Combo label="Встреча памяти" searchable options={[{id:'',label:'Все встречи'},...(view?.meetings||[]).map(x=>({id:x.id,label:x.title}))]}
        value={filters.meeting} onChange={meeting=>setFilters({...filters,meeting})}/></Field>
      {(['since','until','project','owner','task'] as const).map((field,i)=><Field key={field}
        label={['Дата с','Дата по','Проект','Ответственный','Номер задачи'][i]}><input type={i<2?'date':'text'}
          value={filters[field]} onChange={e=>setFilters({...filters,[field]:e.target.value})}/></Field>)}
      <Field label="Статус"><Combo label="Статус памяти" value={filters.status}
        options={[{id:'',label:'Любой'},...Object.entries(statuses).map(([id,label])=>({id,label}))]}
        onChange={status=>setFilters({...filters,status})}/></Field>
      {tab==='task'&&<div className="rec-buttons"><Toggle label="Мои поручения" checked={filters.mine}
        disabled={busy||!view?.owner} onChange={mine=>setFilters({...filters,mine})}/><span>Мои поручения</span></div>}
      <div className="rec-buttons"><Button type="submit" disabled={busy} variant="primary"><Search size={16}/>Применить</Button>
        <Button type="button" disabled={busy} onClick={reset}>Сбросить</Button></div>
    </form>
    {tab==='overview'&&<>
      <details className="processing-card"><summary>Настройки памяти и копии</summary>
        <div className="memory-filters">
          <Field label="Моё имя"><input value={myName} maxLength={120} onChange={e=>setMyName(e.target.value)}/></Field>
          <div className="rec-buttons">
            <Button disabled={busy||myName===(view?.owner||'')} onClick={()=>void execute('Owner',{owner:myName})}>Сохранить имя</Button>
            <Button disabled={busy} onClick={()=>void execute('Backup')}><Download size={15}/>Копия памяти</Button>
            <Button disabled={busy} onClick={()=>setConfirm({title:'Восстановить память?',body:'Выберите копию текущего профиля. Перед заменой текущая память будет сохранена отдельно.',
              run:()=>void execute('Restore',{confirmed:true})})}>Восстановить</Button>
          </div>
        </div>
      </details>
      <div className="rec-buttons"><Combo label="Формат сводки" value={format} onChange={setFormat}
        options={['docx','md','txt'].map(id=>({id,label:id.toUpperCase()}))}/>
        <Button disabled={busy} onClick={()=>void execute('Export',{format})}><Download size={15}/>Экспорт сводки</Button></div>
      {groups.map(([id,title])=><section className="memory-group" key={id}><h3>{title}</h3>
        {view?.overview?.[id]?.length?view.overview[id].slice(0,12).map(row=>card(row,false)):<p>Подтверждённых записей нет.</p>}
      </section>)}
      {!!view?.items.some(row=>!row.confirmed)&&<p>Предложения можно проверить во вкладках поиска, поручений и решений.</p>}
    </>}
    {tab==='search'&&<section className="processing-card">
      <Field label="Вопрос к подтверждённой памяти"><input value={question} maxLength={1000} onChange={e=>setQuestion(e.target.value)}/></Field>
      <Button disabled={busy||!question.trim()} onClick={()=>setConfirm({title:'Отправить вопрос в AI?',
        body:'Будут переданы вопрос и до 8 подтверждённых записей этого профиля в '+ai?.name+' · '+ai?.settings.llm_model+'.',
        run:()=>void execute('Ask',{question,confirmed:true})})}><Sparkles size={16}/>Поиск с AI</Button>
      {view?.answer&&<section><p role="status">{view.answer.text}</p>{view.answer.items.map(row=>card(row,false))}</section>}
    </section>}
    {tab!=='overview'&&<section className="memory-group">
      {view?.items.length?view.items.map(row=>card(row)):<p><BookOpen size={16}/> Записей по этим условиям нет.</p>}
      <div className="rec-buttons">{(filters.offset>0||view?.more)&&<>
        <Button disabled={busy||!filters.offset} onClick={()=>{const next={...filters,offset:Math.max(0,filters.offset-60)};setFilters(next);void execute('Search',{},tab,next)}}>Назад</Button>
        <Button disabled={busy||!view?.more} onClick={()=>{const next={...filters,offset:filters.offset+60};setFilters(next);void execute('Search',{},tab,next)}}>Далее</Button>
      </>}</div>
    </section>}
    {view?.detail&&<section className="memory-group"><h3>История и связанные источники</h3>
      {view.detail.history.map(item=><div className="memory-card" key={item.revision}>
        <small>Версия {item.revision} · {item.changed.slice(0,19).replace('T',' ')} · {statuses[item.snapshot.status as keyof typeof statuses]}</small>
        <p>{item.snapshot.text}</p><small>{[item.snapshot.owner,item.snapshot.due,item.snapshot.task].filter(Boolean).join(' · ')}</small>
      </div>)}
      {view.detail.linked.map(row=>card(row,false))}
      {!!view.detail.related.length&&<p>Связанные записи могут уточнять или противоречить этому решению. Сверьте обе встречи.</p>}
      {view.detail.related.map(row=><div key={row.id}>{card(row,false)}
        {row.kind==='decision'&&!!row.confirmed&&<Button disabled={busy} onClick={()=>setConfirm({
          title:'Связать решения?',body:'Оба источника сохранятся. Выбранная запись должна быть более поздним подтверждённым решением.',
          run:()=>void execute('Supersede',{earlier:view.detail!.id,later:row.id,confirmed:true}),
        })}>Отметить как новое решение</Button>}</div>)}
      {view.detail.statusProposals.map(row=><div key={row.id}><p>Возможное изменение статуса · {statuses[row.proposed as keyof typeof statuses]}</p>
        {card(row,false)}
        <Button disabled={busy} onClick={()=>{const target=view.items.find(item=>item.id===view.detail?.id)
          if(target)setEdit({...target,status:row.proposed||target.status})}}>Проверить изменение</Button></div>)}
    </section>}
    {edit&&<Confirm title={edit.confirmed?'Изменить сведения':'Подтвердить по источнику'} confirm="Сохранить" onCancel={()=>setEdit(null)}
      onConfirm={()=>save(edit)}><div className="memory-editor">
      <Field label="Описание"><textarea value={edit.text} maxLength={2000} onChange={e=>setEdit({...edit,text:e.target.value})}/></Field>
      {(['owner','due','task','project'] as const).map((key,i)=><Field key={key} label={['Ответственный','Срок','Номер задачи','Проект'][i]}>
        <input value={edit[key]} onChange={e=>setEdit({...edit,[key]:e.target.value})}/></Field>)}
      <Field label="Статус"><Combo label="Статус записи" value={edit.status==='pending'?'open':edit.status} onChange={status=>setEdit({...edit,status})}
        options={Object.entries(statuses).filter(([id])=>id!=='pending'&&(edit.kind==='task'||['open','cancelled'].includes(id)))
          .map(([id,label])=>({id,label}))}/></Field>
      <p>Срок вроде «до пятницы» сохранится в исходной формулировке. Проверьте цитаты перед сохранением.</p>
    </div></Confirm>}
    {confirm&&<Confirm title={confirm.title} confirm="Подтвердить" onCancel={()=>setConfirm(null)}
      onConfirm={()=>{setConfirm(null);confirm.run()}}><p>{confirm.body}</p></Confirm>}
  </section>
}
