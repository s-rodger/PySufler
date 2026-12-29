import { useState } from 'react'
import { ArrowUpRight, Copy, Search, Trash2 } from 'lucide-react'
import type { State, Send } from './types'
import { Button, Confirm, IconButton } from './components'
import { SafeMarkdown } from './Markdown'

export function HistoryPanel({state,send,onOpen}:{state:State;send:Send;onOpen:()=>void}) {
  const [query,setQuery]=useState(''),[remove,setRemove]=useState<string|null>(null)
  const profile=state.profiles.find(p=>p.id===state.activeProfile)
  const normalize=(text:string)=>text.toLocaleLowerCase('ru').replace(/ё/g,'е')
  const terms=normalize(query.trim()).split(/\s+/).filter(Boolean)
  const titles=new Map<string,string>()
  for(const entry of [...state.history].reverse()){
    if(entry.session&&!titles.has(entry.session))titles.set(entry.session,(entry.question||entry.text).slice(0,100))
  }
  const entries=state.history.filter(entry=>{
    const text=normalize([entry.text,entry.question,entry.rawQuestion,entry.model,titles.get(entry.session||'')].filter(Boolean).join(' '))
    return terms.every(term=>text.includes(term))
  })
  return <div className="settings-content">
    <p className="history-profile">Активный профиль: <strong>{profile?.name}</strong></p>
    <div className="history-toolbar"><div className="search"><Search size={17}/><input aria-label="Поиск истории" placeholder="Поиск в этом профиле" value={query} onChange={e=>setQuery(e.target.value)}/></div><Button disabled={!state.history.length} onClick={()=>setRemove('all')}><Trash2 size={16}/>Очистить историю</Button></div>
    {!state.config.save_history&&<p className="notice">Сохранение выключено. Существующие записи сохранены.</p>}
    <div className="history-list">{entries.map(entry=><article key={entry.id} className="history-entry">
      <header><span className="badge">{entry.kind==='answer'?'Ответ':entry.channel==='voice'?'Голосовой вопрос':'Вопрос'}</span><time>{new Date(entry.time).toLocaleString('ru-RU')}</time><span className="spacer"/>
        <IconButton label="Копировать запись" onClick={()=>void send('history:copy',{id:entry.id})}><Copy size={16}/></IconButton>
        <IconButton label="Продолжить разговор" onClick={async()=>{if(await send('history:open',{id:entry.id}))onOpen()}}><ArrowUpRight size={16}/></IconButton>
        <IconButton label="Удалить запись" onClick={()=>setRemove(entry.id)}><Trash2 size={16}/></IconButton>
      </header>
      <div className="entry-metadata">{entry.model&&<span title={entry.model}>{entry.model}</span>}{typeof entry.seconds==='number'&&<span>{entry.seconds.toLocaleString('ru-RU')} с</span>}</div>
      {entry.session&&titles.get(entry.session)!==(entry.question||entry.text).slice(0,100)&&
        <p className="hint workspace-title">Разговор · {titles.get(entry.session)}</p>}
      <details><summary>{(entry.question||entry.text).slice(0,140)}{(entry.question||entry.text).length>140?'…':''}</summary>
        {entry.question&&(entry.kind==='answer'||entry.rawQuestion)&&<div className="history-question">
          <h3>{entry.rawQuestion?'Исправленный вопрос':'Вопрос'}</h3><p className="prose">{entry.question}</p></div>}
        {entry.rawQuestion&&<div className="history-question"><h3>Исходное распознавание</h3><p className="prose">{entry.rawQuestion}</p></div>}
        <div className="prose">{entry.kind==='answer'?<><h3>Ответ</h3><SafeMarkdown text={entry.text}/></>:entry.text}</div>
        {Array.isArray(entry.sources)&&entry.sources.map(source=><p className="hint" key={source.ref}>[{source.ref}] {source.name} · {source.location}</p>)}
      </details>
    </article>)}</div>
    {!entries.length&&<p className="detail-empty">{query?'Ничего не найдено':'В этом профиле пока нет записей'}</p>}
    {remove&&<Confirm title={remove==='all'?'Удалить историю этого профиля?':'Удалить выбранную запись?'} onCancel={()=>setRemove(null)} onConfirm={()=>{void send(remove==='all'?'history:clear':'history:delete',remove==='all'?{}:{id:remove});setRemove(null)}}>Остальные профили и прежние файлы v0.1.2 не затрагиваются.</Confirm>}
  </div>
}
