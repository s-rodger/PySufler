import { useEffect, useState } from 'react'
import { ArrowUpRight, RefreshCw, Sparkles, Upload } from 'lucide-react'
import { Button, Combo, Dialog } from './components'
import { CalendarAccounts } from './CalendarAccounts'
import type { CalendarEvent, CalendarPreparation, CalendarSyncView, MemoryFact, Send } from './types'

type Prompt = {title:string;body:string;action:string;run:()=>void;destructive?:boolean}
type Period = 'today'|'tomorrow'|'upcoming'|'completed'|'uncertain'
const periods:[Period,string][] = [['today','Сегодня'],['tomorrow','Завтра'],['upcoming','Предстоящие'],
  ['completed','Завершённые'],['uncertain','Неопределённое время']]
const fullDate = (stamp:string)=>new Date(stamp).toLocaleString('ru-RU',{dateStyle:'medium',timeStyle:'short'})
const dateOnly = (stamp:string)=>new Date(stamp+'T00:00:00').toLocaleDateString('ru-RU')

export function planned(event:CalendarEvent) {
  if(event.allDay)return dateOnly(event.start)+' · Весь день'
  if(event.timeUncertain)return event.start.replace('T',' ').slice(0,16)+' · '+event.timeZone+' не распознан'
  if(!event.end)return fullDate(event.start)
  const start=new Date(event.start),end=new Date(event.end)
  return fullDate(event.start)+' — '+(start.toDateString()===end.toDateString()
    ?end.toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'}):fullDate(event.end))
}

function boundary(event:CalendarEvent, end=false) {
  const value=end&&event.end?event.end:event.start
  const local=new Date(event.allDay?value+'T00:00:00':value)
  if(end&&event.allDay&&!event.end)local.setDate(local.getDate()+1)
  return local.getTime()
}

export function calendarPeriods(event:CalendarEvent, now:Date):Period[] {
  if(event.timeUncertain)return ['uncertain']
  const midnight=(add:number)=>new Date(now.getFullYear(),now.getMonth(),now.getDate()+add).getTime()
  const start=boundary(event),end=boundary(event,true)
  if(!Number.isFinite(start)||!Number.isFinite(end))return ['uncertain']
  const hits:Period[]=[]
  if(start<midnight(1)&&Math.max(start+1,end)>midnight(0))hits.push('today')
  if(start<midnight(2)&&Math.max(start+1,end)>midnight(1))hits.push('tomorrow')
  if(start>=midnight(2))hits.push('upcoming')
  if(end<=now.getTime())hits.push('completed')
  return hits
}

function duration(event:CalendarEvent) {
  if(!event.end||event.timeUncertain)return ''
  if(event.allDay){
    const days=(Date.parse(event.end)-Date.parse(event.start))/86400000
    return days>1?days+' дн.':''
  }
  const minutes=Math.round((boundary(event,true)-boundary(event))/60000)
  if(minutes<=0)return ''
  return [minutes>=60?Math.floor(minutes/60)+' ч':'',minutes%60?minutes%60+' мин':''].filter(Boolean).join(' ')
}

export function CalendarPanel({events,sync,busy,send,prepare,brief,confirm}:{
  events:CalendarEvent[];sync?:CalendarSyncView;busy:boolean;send:Send;prepare:(event:CalendarEvent)=>void;
  brief:(event:CalendarEvent)=>void;confirm:(dialog:Prompt)=>void
}){
  const [offset,setOffset]=useState(0),[filter,setFilter]=useState('')
  const [now,setNow]=useState(()=>new Date())
  useEffect(()=>{
    const interval=window.setInterval(()=>setNow(new Date()),60000)
    return ()=>window.clearInterval(interval)
  },[])
  const fallback=events.some(e=>calendarPeriods(e,now).includes('today'))?'today':
    events.some(e=>calendarPeriods(e,now).includes('tomorrow'))?'tomorrow':'upcoming'
  const [selection,setPeriod]=useState<Period|null>(null)
  const period=selection??fallback
  const accounts=sync?.accounts||[]
  const local=events.some(event=>!event.sources?.length||event.sources.includes('local'))
  const calendarOptions=[...(local?[{id:'local',label:'Импорт ICS'}]:[]),...accounts.flatMap(account=>[
    {id:account.id,label:account.name},
    ...account.calendars.filter(calendar=>account.provider!=='ics'&&account.selected.includes(calendar.id))
      .map(calendar=>({id:account.id+'/'+calendar.id,label:account.name+' · '+calendar.name})),
  ])]
  const sourceNames=new Map(calendarOptions.map(option=>[option.id,option.label]))
  const activeFilter=sourceNames.has(filter)?filter:''
  const accountId=activeFilter.split('/')[0]
  const relevant=accountId?accounts.filter(account=>account.id===accountId):accounts
  const refresh=relevant.filter(account=>account.authorized)
  const latest=relevant.map(account=>account.success).filter(Boolean).sort().at(-1)
  const failed=relevant.filter(account=>account.error)
  const sources=(event:CalendarEvent)=>event.sources?.length?event.sources:['local']
  const eligible=events.filter(event=>!activeFilter||sources(event).some(id=>id===activeFilter||id.startsWith(activeFilter+'/')))
  const ordered=eligible.filter(event=>calendarPeriods(event,now).includes(period))
    .sort((a,b)=>(period==='completed'?-1:1)*(boundary(a)-boundary(b)))
  const pageSize=12
  const start=Math.min(offset,Math.max(0,Math.floor((ordered.length-1)/pageSize)*pageSize))
  return <section className="calendar-panel" aria-label="Календарь совещаний">
    <div className="calendar-toolbar rec-buttons">
      <Button disabled={busy} onClick={()=>void send('library:calendarImport')}><Upload size={15}/>Импортировать ICS</Button>
      {refresh.length>0&&<Button disabled={!!sync?.busy} onClick={()=>void (refresh.length===1?
        send('library:calendarSyncRefresh',{id:refresh[0].id}):send('library:calendarSyncRefreshAll'))}>
        <RefreshCw size={15}/>{refresh.length===1?'Обновить':'Обновить календари'}</Button>}
      {sync?.busy&&<Button variant="ghost" onClick={()=>void send('library:calendarSyncCancel')}>Отменить синхронизацию</Button>}
      {calendarOptions.length>0&&<Combo searchable label="Фильтр по календарю" value={activeFilter}
        options={[{id:'',label:'Все календари'},...calendarOptions]} onChange={id=>{setFilter(id);setOffset(0)}}/>}
      {local&&<Button variant="ghost" disabled={busy} onClick={()=>confirm({
        title:'Очистить локальный календарь?',body:'Импортированные события будут удалены из приложения. Исходные ICS и записи встреч сохранятся.',
        destructive:true,action:'Очистить',run:()=>{setOffset(0);void send('library:calendarClear',{confirmed:true})}
      })}>Очистить импорт ICS</Button>}
    </div>
    {accounts.length>0&&<div className="calendar-sync-summary" role="status">
      <span>{latest?'Последняя успешная синхронизация · '+fullDate(latest):'Успешных синхронизаций пока нет'}</span>
      {sync?.busy&&<span>Обновление календаря…</span>}
      {failed.length>0&&<span className="failed">Часть подключений недоступна · {failed.some(a=>a.count>0)?
        'показаны события из сохранённой копии':'сохранённых событий нет'}</span>}
    </div>}
    {sync&&<CalendarAccounts view={sync} send={send} confirm={confirm}/>}
    {sync?.error&&<p role="alert" className="calendar-connection-error">{sync.error}</p>}
    <nav className="archive-tabs" aria-label="Период календаря">
      {periods.filter(([id])=>id!=='uncertain'||eligible.some(e=>calendarPeriods(e,now).includes('uncertain')))
        .map(([id,label])=><button key={id} aria-pressed={period===id} onClick={()=>{setPeriod(id);setOffset(0)}}>{label}</button>)}
    </nav>
    {!ordered.length&&<p className="hint">{eligible.length?'В этом разделе пока нет событий.':
      'Импортируйте ICS или добавьте подключение, чтобы подготовить карточку встречи.'}</p>}
    {ordered.slice(start,start+pageSize).map(event=><article key={event.id} className="calendar-event">
      <div>
        <h3>{event.title}</h3>
        <small>{[planned(event),duration(event),event.platform].filter(Boolean).join(' · ')}</small>
        <small className="calendar-origin">{sources(event).map(id=>sourceNames.get(id)||sourceNames.get(id.split('/')[0])).filter(Boolean).join(' · ')}</small>
        {!!event.invitees.length&&<details><summary>Приглашены · {event.invitees.length}</summary>
          <ul>{event.invitees.map(name=><li key={name}>{name}</li>)}</ul></details>}
      </div>
      <div className="rec-buttons">
        <Button variant="primary" disabled={busy} onClick={()=>brief(event)}><Sparkles size={16}/>Подготовиться к совещанию</Button>
        <Button disabled={busy} onClick={()=>prepare(event)}>Подготовить запись</Button>
        {event.host&&<Button variant="ghost" disabled={busy} onClick={()=>confirm({
          title:'Открыть конференцию в браузере?',body:`В браузере откроется ссылка из календаря на ${event.host}. Нажмите «Открыть», чтобы продолжить.`,
          action:'Открыть',run:()=>void send('library:calendarOpen',{id:event.id,confirmed:true})
        })}>Открыть конференцию <ArrowUpRight size={14}/></Button>}
      </div>
    </article>)}
    {ordered.length>pageSize&&<div className="rec-buttons">
      <Button disabled={start===0} onClick={()=>setOffset(start-pageSize)}>Назад</Button>
      <small>{start+1}–{Math.min(start+pageSize,ordered.length)} из {ordered.length}</small>
      <Button disabled={start+pageSize>=ordered.length} onClick={()=>setOffset(start+pageSize)}>Далее</Button>
    </div>}
  </section>
}

const briefGroups=[
  ['decisions','Подтверждённые решения'],['open','Открытые поручения'],['blockers','Блокеры'],
  ['questions','Нерешённые вопросы'],['conflicts','Противоречия'],['pending','Требует подтверждения'],
] as const
const matches={series:'Та же серия',title:'Совпало название',terms:'Похожие названия'}
const briefCounts=[['decisions','Решения'],['open','Поручения'],['blockers','Блокеры'],['conflicts','Противоречия']] as const

function groupBriefFacts(rows:MemoryFact[]){
  const groups=new Map<string,MemoryFact[]>()
  for(const row of rows){
    const signature=JSON.stringify([row.text,row.owner,row.due,row.task,row.status,row.conflict_fields])
    const same=groups.get(signature)
    if(same)same.push(row)
    else groups.set(signature,[row])
  }
  return [...groups.values()]
}

export function MeetingBrief({event,data,busy,error,onClose,openMeeting,openQuote,analyze,cancel}:{
  event:CalendarEvent;data?:CalendarPreparation;busy:boolean;error?:string;onClose:()=>void;
  openMeeting:(id:string)=>void;openQuote:(row:MemoryFact,ref:number)=>void;analyze?:()=>void;cancel:()=>void
}){
  const conflicts=data?.groups.conflicts||[]
  const conflictFields=new Map(conflicts.map(row=>[row.id,row.conflict_fields]))
  function showFacts(rows:MemoryFact[], markConflicts=false){
    return groupBriefFacts(rows).map(([row,...related])=>{
      const fields=[...new Set([row,...related].flatMap(item=>item.conflict_fields??conflictFields.get(item.id)??[]))]
      const marked=markConflicts&&fields.length>0
      return <article className={'meeting-brief-fact'+(marked?' meeting-brief-conflict':'')} key={row.id}>
      {marked&&<strong className="meeting-conflict-label">Расхождение · {fields.join(', ')}</strong>}
      <p>{row.text}</p>
      <small>{[row.owner,row.due,row.task,!marked&&row.conflict_fields?.join(', ')].filter(Boolean).join(' · ')}</small>
      <div className="rec-buttons">{[row,...related].flatMap(source=>source.refs.slice(0,3)
        .map(ref=><Button variant="ghost" key={source.id+'/'+ref.ref} disabled={busy}
          title={ref.quote} onClick={()=>openQuote(source,ref.ref)}>
          {source.title} · реплика {ref.ref}<ArrowUpRight size={14}/></Button>))}</div>
    </article>
    })
  }
  return <Dialog title="Подготовка к совещанию" onClose={onClose} className="meeting-brief">
    <div className="modal-content">
      <h3>{event.title}</h3><p className="hint">{planned(event)}</p>
      {busy&&<p role="status">Подбираю материалы…</p>}
      {error&&<p className="failed" role="alert">{error}</p>}
      {data&&!data.discussions.length&&<p>В памяти этого профиля нет связанных предыдущих встреч.</p>}
      {!!data?.discussions.length&&<dl className="meeting-brief-counts" aria-label="Сводка подготовки">
        {briefCounts.map(([key,label])=><div key={key}><dt>{label}</dt>
          <dd>{key==='conflicts'?new Set(conflicts.map(row=>row.task?row.kind+'/'+row.task.toUpperCase():row.id)).size:
            groupBriefFacts(data.groups[key]||[]).length}</dd></div>)}
      </dl>}
      {!!data?.discussions.length&&<section><h4>Предыдущие обсуждения</h4>
        {data.discussions.map(item=><div key={item.id} className="setting-row">
          <div><strong>{item.title}</strong><p>{fullDate(item.date)} · {matches[item.match]}</p>
            {item.excerpt&&<p>«{item.excerpt}»</p>}</div>
          <Button disabled={busy} onClick={()=>openMeeting(item.id)}>Открыть встречу</Button>
        </div>)}
      </section>}
      {data&&briefGroups.map(([key,label])=>!!data.groups[key]?.length&&<section key={key}>
        <h4>{label}</h4>{showFacts(data.groups[key],key==='open')}
      </section>)}
      {data?.ai&&<section><h4>Подборка AI</h4><p>{data.ai.text}</p>{showFacts(data.ai.items)}</section>}
    </div>
    <footer>
      {busy&&<Button onClick={cancel}>Отменить поиск</Button>}
      {analyze&&!busy&&<Button variant="primary" onClick={analyze}>Уточнить через AI</Button>}
      <Button onClick={onClose}>Готово</Button>
    </footer>
  </Dialog>
}
