import { useEffect, useRef, useState } from 'react'
import { FileCheck2, ListChecks, Mic, Play, Search } from 'lucide-react'
import { Button, Combo, Confirm, Field, Toggle } from './components'
import type { Library, MeetingEvent, MeetingFile, MeetingIntelligence as Digest, MeetingReference, Send, State } from './types'
import { SafeMarkdown } from './Markdown'
import './intelligence.css'

const labels:Record<string,string> = {
  topic:'Тема', task:'Задача', proposal:'Предложение', decision:'Решение', action:'Поручение',
  deadline:'Срок', question:'Открытый вопрос', blocker:'Блокер',
}
const quick = ['Что поручили мне?', 'Какие решения приняли?', 'Что осталось сделать?',
  'Какие вопросы остались открытыми?', 'Кто предложил это решение?', 'Какие сроки были названы?',
  'О чём говорили последние пять минут?']
const reviewable = new Set(['decision','action','deadline','question'])
const count = 24

export function evidenceTime(at:number|null|undefined) {
  if(at==null)return 'Нет временной метки'
  const mins=Math.floor(at/60), secs=Math.floor(at%60)
  return `${String(mins).padStart(2,'0')}:${String(secs).padStart(2,'0')}`
}

function Reference({evidence,listen,approximate=false}:{
  evidence:MeetingReference; listen?:()=>void; approximate?:boolean
}) {
  return <details className="intelligence-source">
    <summary>Реплика · {approximate&&evidence.at!=null?'≈ ':''}{evidenceTime(evidence.at)}
      {evidence.source&&` · ${({mic:'MIC',sys:'SYS',mixed:'Смешано'} as Record<string,string>)[evidence.source]||evidence.source}`}</summary>
    <blockquote>{evidence.quote}</blockquote>
    {evidence.speaker&&<small>{evidence.speaker}</small>}
    {listen&&<Button variant="ghost" onClick={listen}><Play size={14}/>К месту в записи</Button>}
  </details>
}

function Event({event,children,listen,live=false}:{
  event:MeetingEvent; children?:React.ReactNode; listen?:()=>void; live?:boolean
}) {
  return <article className="intelligence-event">
    <div className="intelligence-labels"><strong>{labels[event.kind]||event.kind}</strong>
      <span className={event.confirmed?'intelligence-confirmed':''}>
        {event.confirmed?'Подтверждено':reviewable.has(event.kind)?'Требует проверки':'По расшифровке'}</span></div>
    <p>{event.text}</p>
    {(event.owner||event.due)&&<small>{[event.owner,event.due].filter(Boolean).join(' · ')}</small>}
    <Reference evidence={event.ref} listen={listen} approximate={live}/>
    {children}
  </article>
}

const smartQuestions = ['Что мы уже обсудили?', 'Какие решения приняли?', 'Какие поручения назначены мне?',
  'Что осталось нерешённым?']

export function SmartMeetingPanel({state,lib,send}:{state:State;lib:Library;send:Send}){
  const [question,setQuestion]=useState(''),[asked,setAsked]=useState(''),[details,setDetails]=useState(false)
  const [external,setExternal]=useState(false),[approve,setApprove]=useState<{text:string;details:boolean}|null>(null)
  const [reference,setReference]=useState('')
  const transcript=useRef<HTMLDetailsElement>(null)
  const digest=state.meeting?.intelligence, rows=digest?.recent||[]
  const smart=!!state.capture?.smart
  const busy=!!lib.busy||!!state.generating
  const speakers=lib.liveSpeakers
  const engine=lib.processing?.engine
  const canDiarize=engine==='sherpa'||engine==='nemo'
  const recentEvents=(digest?.events||[]).filter(row=>reviewable.has(row.kind)).slice(-8).reverse()
  const result=state.question===asked ? state.memoryAnswer : undefined
  const history=Boolean(/прошл|предыдущ|раньше|ранее|в памяти/i.test(question))
  const ask=(text:string,more=false,fromSources=false,past=false)=>{
    const value=text.trim()
    if(!value)return
    setAsked(value);setDetails(more)
    void send('library:smartAsk',{question:value,details:more,sources:fromSources,history:past,confirmed:fromSources})
  }
  useEffect(()=>{
    if(!reference||!transcript.current)return
    const row=[...transcript.current.querySelectorAll<HTMLElement>('[data-live-reference]')]
      .find(node=>node.dataset.liveReference===reference)
    if(row){
      transcript.current.open=true
      row.scrollIntoView?.({block:'nearest'})
      row.focus({preventScroll:true})
    }
  },[reference])
  const memoryQuestion=()=>{
    const topic=digest?.selected||digest?.topic?.text
    ask(question.trim()||(topic?`Что обсуждали раньше по теме «${topic}»?`:'Что обсуждали на предыдущих встречах?'),
      false,false,true)
  }
  return <section className="smart-meeting" aria-label="Smart Meeting">
    {smart&&<>
      <details className="smart-meeting-section" ref={transcript}>
        <summary>Оперативная расшифровка{rows.length?` · ${rows.length} реплик`:''}</summary>
        {rows.length ? <ol className="smart-turns">{rows.map(row=><li tabIndex={-1}
          data-live-reference={row.id} key={row.id} className={reference===row.id?'smart-turn-selected':undefined}>
          <small>{evidenceTime(row.at)} · {row.source?.toUpperCase()}</small><p>{row.quote}</p>
        </li>)}</ol> : <p>{state.capture?.smartListening?'Ожидаю завершённых реплик.':'Live STT приостановлен или недоступен.'}</p>}
      </details>
      <details className="smart-meeting-section">
        <summary>Оперативная сводка{recentEvents.length?` · ${recentEvents.length}`:''}</summary>
        {digest?.topic&&<p><strong>{digest.topic.text}</strong></p>}
        {recentEvents.map(event=><Event key={event.id} event={event} live/>)}
        {!recentEvents.length&&<p>Пока нет решений, поручений, сроков или открытых вопросов.</p>}
      </details>
    </>}
    <details className="smart-meeting-section">
      <summary>Спикеры{speakers?` · ${speakers.names.length}`:''}</summary>
      {speakers&&<><p>{speakers.source.toUpperCase()} · {evidenceTime(speakers.from)}–{evidenceTime(speakers.to)}</p>
        <ul>{speakers.names.map(name=><li key={name}>{name}</li>)}</ul>
        <small>Номера относятся к этому фрагменту. Имена не определяются.</small></>}
      {canDiarize ? <Button variant="ghost" disabled={busy||state.capture?.paused} onClick={()=>void send('library:liveSpeakers')}>
        {speakers?'Обновить список':'Определить спикеров'}</Button> :
        <p>Выберите Sherpa-ONNX или Nemotron в настройках обработки встреч.</p>}
    </details>
    {smart&&<details className="smart-meeting-section">
      <summary>Помощник встречи</summary>
      <div className="intelligence-actions">{smartQuestions.map(value=><Button variant="ghost" disabled={busy} key={value}
        onClick={()=>ask(value)}>{value}</Button>)}</div>
      <form className="smart-question" onSubmit={event=>{event.preventDefault();if(external)setApprove({text:question,details:false});else ask(question,false,false,history)}}>
        <Field label="Вопрос по встрече"><input value={question} maxLength={1600} onChange={event=>setQuestion(event.target.value)}/></Field>
        <Button type="submit" disabled={busy||!question.trim()}>Спросить</Button>
      </form>
      <div className="intelligence-actions">
        <Button variant="ghost" disabled={busy} onClick={memoryQuestion}>Поиск в предыдущих встречах</Button>
        <label><input type="checkbox" checked={external} onChange={e=>setExternal(e.target.checked)}/> Разрешённые инструменты</label>
      </div>
      {result&&state.answer&&<div className="smart-answer">
        <SafeMarkdown text={state.answer}/>
        <Button variant="ghost" disabled={busy||details} onClick={()=>{
          const usesTools=!!result.copilotSources?.some(row=>row.kind==='external')
          if(usesTools){setApprove({text:asked,details:true})}else ask(asked,true,false,Boolean(result.sources.length))
        }}>Подробнее</Button>
        {!!(result.sources.length||result.copilotSources?.length)&&<details>
          <summary>Исходные реплики</summary>
          {result.copilotSources?.map((row,index)=><div className="smart-citation" key={index}>
            <small>{row.title}{row.at!=null?` · ${evidenceTime(row.at)}`:''}</small><blockquote>{row.text}</blockquote>
            {rows.some(turn=>turn.id===row.ref)&&<Button variant="ghost" onClick={()=>setReference(row.ref||'')}>Открыть реплику</Button>}
            {row.url&&<Button variant="ghost" onClick={()=>void send('copilot:open',{index})}>Открыть источник</Button>}
          </div>)}
          {result.sources.map(fact=><div className="smart-citation" key={fact.id}>
            <small>{fact.title} · {fact.day}</small>
            {fact.refs.map(ref=><blockquote key={ref.ref}>{ref.quote}</blockquote>)}
          </div>)}
        </details>}
      </div>}
      {approve&&<Confirm title="Запросить разрешённые источники?" confirm="Проверить" variant="primary"
        onCancel={()=>setApprove(null)} onConfirm={()=>{setApprove(null);ask(approve.text,approve.details,true)}}>
        <p>Copilot может передать параметры запроса выбранным инструментам чтения активного профиля. Используется только подтверждённая память встреч.</p>
      </Confirm>}
    </details>}
  </section>
}

export function LiveIntelligence({digest,send,recording,processing,busy,compact,owner,role,onMic}:{
  digest:Digest; send:Send; recording:boolean; processing:boolean; busy:boolean; compact:boolean
  owner?:string;role?:string;onMic:()=>void
}) {
  const [open,setOpen]=useState(false),[approve,setApprove]=useState('')
  const [filter,setFilter]=useState(''),[page,setPage]=useState(0)
  const status=processing?'Распознавание':recording?'Слушаю':digest.turns?'Сводка готова':'Нет реплик'
  const terms=digest.events.filter(row=>(!filter||row.kind===filter)&&(!digest.selected||
    row.text===digest.selected||row.tasks?.includes(digest.selected))).slice().reverse()
  const last=Math.max(0,Math.ceil(terms.length/count)-1), position=Math.min(page,last)
  const close=()=>{setOpen(false);setApprove('')}
  return <div className="intelligence-bar">
    <Button variant="ghost" aria-haspopup="dialog" onClick={()=>setOpen(true)}><ListChecks size={16}/>Сводка встречи</Button>
    {!compact&&<span className="intelligence-bar-topic" title={digest.topic?.text}>{digest.topic?.text||status}</span>}
    {!!digest.events.length&&<small>{digest.events.length}</small>}
    {open&&<Confirm title={approve?'Запросить статус задачи?':'Сводка текущей встречи'}
      variant="primary" confirm={approve?'Проверить':'Готово'} onCancel={()=>approve?setApprove(''):close()}
      onConfirm={()=>{if(approve){setApprove('');void send('intelligence:status',{confirmed:true});close()}else close()}}>
      {approve?<p>В разрешённый инструмент текущего профиля будет передан ключ <strong>{approve}</strong> для чтения статуса.</p>:
      <div className="intelligence-dialog">
        <div className="intelligence-labels"><strong>{digest.topic?.text||'Тема пока не выделена'}</strong>
          <span role="status">{status}</span></div>
        {(owner||role)&&<small>{[owner,role].filter(Boolean).join(' · ')}</small>}
        {!!digest.highlights.length&&<section aria-label="Краткое содержание">
          <h3>Краткое содержание</h3>
          <ul>{digest.highlights.map(row=><li key={row.id}><strong>{labels[row.kind]}</strong> · {row.text}</li>)}</ul>
        </section>}
        <section>
          <h3>Быстрые вопросы</h3>
          <div className="intelligence-actions">{quick.map(question=><Button key={question} variant="ghost" disabled={busy}
            onClick={()=>{void send('intelligence:ask',{question});close()}}>{question}</Button>)}
            {recording&&<Button variant="ghost" disabled={busy} onClick={()=>{onMic();close()}}><Mic size={14}/>Взять последнюю реплику MIC</Button>}
          </div>
        </section>
        {!!digest.tasks.length&&<section>
          <h3>Упомянутые задачи</h3>
          <Field label="Задача"><Combo label="Задача" searchable value={digest.selected}
            options={[{id:'',label:'Все задачи'},...digest.tasks.map(id=>({id,label:id}))]}
            onChange={task=>{setPage(0);void send('intelligence:select',{task})}}/></Field>
          {digest.selected&&<>
            <div className="intelligence-actions">
              <Button variant="ghost" disabled={busy} onClick={()=>{void send('intelligence:history');close()}}><Search size={14}/>Предыдущие встречи</Button>
              <Button variant="ghost" disabled={busy} onClick={()=>setApprove(digest.selected)}>Актуальный статус</Button>
            </div>
            {digest.mentions?.map(ref=><Reference key={ref.id} evidence={ref} approximate/>)}
          </>}
        </section>}
        {!!digest.events.length&&<section>
          <Field label="Тип события"><Combo label="Тип события" value={filter}
            options={[{id:'',label:'Все события'},...Object.entries(labels).map(([id,label])=>({id,label}))]}
            onChange={value=>{setFilter(value);setPage(0)}}/></Field>
          {terms.slice(position*count,(position+1)*count).map(event=><Event key={event.id} event={event} live>
            {reviewable.has(event.kind)&&<Button variant="ghost" onClick={()=>void send('intelligence:confirm',
              {id:event.id,confirmed:!event.confirmed})}>{event.confirmed?'Снять подтверждение':'Подтвердить для встречи'}</Button>}
          </Event>)}
          {!terms.length&&<p>По выбранному фильтру событий нет.</p>}
          <Pages position={position} last={last} setPage={setPage}/>
        </section>}
        {!digest.turns&&<p>Включите суфлёр с Live STT, чтобы получать сводку по ходу записи. После остановки можно проверить итоговую расшифровку в «Совещаниях».</p>}
      </div>}
    </Confirm>}
  </div>
}

function Pages({position,last,setPage}:{position:number;last:number;setPage:(v:number)=>void}) {
  return last>0&&<div className="intelligence-actions">
    <Button disabled={!position} onClick={()=>setPage(position-1)}>Назад</Button>
    <small>{position+1} / {last+1}</small>
    <Button disabled={position===last} onClick={()=>setPage(position+1)}>Далее</Button>
  </div>
}

export function ArchivedIntelligence({item,busy,canPlay,action,play}:{
  item:MeetingFile;busy:boolean;canPlay:boolean;action:Send;play:(index:number)=>void
}) {
  const [selected,setSelected]=useState<string[]>([]),[page,setPage]=useState(0),[confirm,setConfirm]=useState(false)
  const events=item.intelligence?.filter(row=>reviewable.has(row.kind)),last=Math.max(0,Math.ceil((events?.length||0)/count)-1)
  const position=Math.min(last,page)
  const allowed=selected.filter(id=>events?.some(row=>row.id===id&&!row.confirmed))
  return <details className="processing-card intelligence-archive">
    <summary>Итоговая сводка и проверка сведений</summary>
    {!item.segments.length?<p>Распознайте сохранённую запись. Затем проверьте реплики и сформируйте протокол.</p>:<>
      <div className="intelligence-actions">
        <Button disabled={busy} onClick={()=>{setSelected([]);setPage(0);void action('intelligenceReview')}}>
          <ListChecks size={16}/>{events?'Обновить сводку':'Выделить события'}
        </Button>
        <Button variant="primary" disabled={busy||!allowed.length} onClick={()=>setConfirm(true)}>
          <FileCheck2 size={16}/>Подтвердить в памяти{allowed.length? ` · ${allowed.length}`:''}
        </Button>
      </div>
      {item.intelligence&&<div className="intelligence-labels">{item.intelligence.filter(row=>row.kind==='topic').slice(-2)
        .map(row=><span key={row.id}>{row.text}</span>)}</div>}
      {!!events&&!events.length&&<p>В расшифровке не выделены решения, поручения, сроки или вопросы.</p>}
      {events?.slice(position*count,(position+1)*count).map(event=><Event key={event.id} event={event}
        listen={canPlay&&event.ref.index!==undefined?()=>play(event.ref.index!):undefined}>
        {!event.confirmed&&<div className="intelligence-actions"><Toggle label={`Выбрать: ${event.text}`}
          disabled={busy||(!allowed.includes(event.id)&&allowed.length>=320)} checked={allowed.includes(event.id)}
          onChange={value=>setSelected(value?[...allowed,event.id]:allowed.filter(id=>id!==event.id))}/>В память</div>}
      </Event>)}
      <Pages position={position} last={last} setPage={setPage}/>
    </>}
    {confirm&&<Confirm title="Добавить проверенные сведения в память?" variant="primary" confirm="Добавить"
      onCancel={()=>setConfirm(false)} onConfirm={async()=>{setConfirm(false)
        if(await action('intelligencePublish',{ids:allowed,confirmed:true}))setSelected([])
      }}><p>Будут добавлены выбранные пункты с исходными цитатами в библиотеку текущего профиля.</p></Confirm>}
  </details>
}
