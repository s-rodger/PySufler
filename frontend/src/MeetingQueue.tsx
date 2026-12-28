import { ListChecks, RotateCcw, Square, Trash2 } from 'lucide-react'
import { Button, IconButton } from './components'
import type { MeetingQueueState, Send } from './types'

const stages:Record<string,string>={import:'Импорт',memory:'Индекс памяти',transcribe:'Распознавание',
  diarize:'Диаризация',align:'Сопоставление',dictionary:'Словарь',analyze:'Протокол'}
const status:Record<string,string>={queued:'В очереди',running:'Выполняется',review:'Нужно проверить правки',
  done:'Завершено',error:'Ошибка',cancelled:'Отменено',interrupted:'Прервано'}
const duration=(seconds:number)=>new Intl.NumberFormat('ru-RU',{maximumFractionDigits:0}).format(seconds)+' с'

export function MeetingQueue({queue,send,visit,disabled}:{queue:MeetingQueueState;send:Send;visit:(id:string)=>void;disabled:boolean}){
  const gpu=queue.gpu
  return <section className="processing-card meeting-queue" aria-label="Очередь обработки">
    <header className="archive-list-head"><h2><ListChecks size={18}/> Очередь обработки</h2>
      <Button variant="primary" onClick={()=>void send('library:queueRun',{enabled:!queue.running})}>
        {queue.running?'Приостановить':'Запустить'}
      </Button>
    </header>
    <div className="rec-buttons">
      <Button disabled={disabled} onClick={()=>void send('library:queueAdd',{kind:'import',format:'wav'})}>Добавить импорт</Button>
      <Button disabled={disabled} onClick={()=>void send('library:queueAdd',{kind:'memory'})}>Обновить индекс памяти</Button>
      <Button disabled={disabled} onClick={()=>void send('library:resourceProbe')}>Проверить локальную GPU</Button>
    </div>
    <div className="queue-telemetry">
      <small>Локальный GPU · {gpu&&'freeMiB' in gpu?
        'свободно '+gpu.freeMiB+' из '+gpu.totalMiB+' МиБ · загрузка '+gpu.loadPercent+'%':'Нет данных'}</small>
      <small>Удалённый GPU · Нет данных</small>
    </div>
    {queue.waitReason&&<p role="status">{queue.waitReason}</p>}
    {!queue.items.length&&<p>Задач пока нет. Обработку встречи можно добавить из её карточки.</p>}
    <ul className="queue-rows">{queue.items.map(row=>{
      const active=queue.active?.id===row.id?queue.active:null
      const stage=active?.stage||row.stage||(row.kind==='import'||row.kind==='memory'?row.kind:'')
      const engine=active?.engine||row.engine
      return <li key={row.id}>
        <div><strong>{row.title}</strong><p>{active?.waiting?'Ожидание':status[row.status]||row.status}{stage?' · '+(stages[stage]||stage):''}
          {(active||row.seconds>0)?' · '+duration(row.seconds+(active?.seconds||0)):''}</p>
          {engine&&<p className="queue-engine">{engine}</p>}
          {typeof active?.progress==='number'&&<progress value={active.progress} max={100} aria-label="Обработанная часть аудио"/>}
          {(active?.message||row.message)&&<small>{active?.message||row.message}</small>}</div>
        <div className="queue-actions">
          {!!row.meeting&&row.status!=='queued'&&<Button disabled={disabled} onClick={()=>visit(row.meeting)}>Открыть</Button>}
          {['error','cancelled','interrupted'].includes(row.status)&&<IconButton label={row.stage?'Повторить этап · '+row.title:'Вернуть в очередь · '+row.title}
            onClick={()=>void send('library:queueResume',{jobId:row.id})}><RotateCcw size={15}/></IconButton>}
          {(active||row.status==='queued')&&<IconButton label={'Отменить '+row.title}
            onClick={()=>void send('library:queueCancel',{jobId:row.id})}><Square size={15}/></IconButton>}
          {row.status!=='running'&&<IconButton label={'Убрать из очереди '+row.title}
            onClick={()=>void send('library:queueRemove',{jobId:row.id})}><Trash2 size={15}/></IconButton>}
        </div>
      </li>
    })}</ul>
  </section>
}
