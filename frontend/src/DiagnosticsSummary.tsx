import { Download, Gauge } from 'lucide-react'
import { Button, Section } from './components'
import type { Send, State } from './types'

const states:Record<string,string> = {
  idle:'Ожидает', listening:'Слушает', processing:'Обрабатывает', ready:'Готов',
  error:'Ошибка', completed:'Готов', generating:'Отвечает', playing:'Воспроизводит',
  synthesizing:'Синтезирует', online:'Доступен', offline:'Недоступен', busy:'Проверяется',
  auth:'Требуется авторизация', reachable:'Сервер доступен', unknown:'Не проверен',
  blocked:'Нет доступа', disconnected:'Не подключён', checking:'Проверяется', cancelled:'Отменено',
}
const codes:Record<string,string> = {
  stt:'Распознавание', llm:'Генерация', tts:'Озвучивание', source:'Поиск по источникам',
  meeting:'Обработка встречи', command:'Действие приложения', connection:'Подключение',
}
const stages:Record<string,string> = {
  transcribe:'Распознавание', diarize:'Диаризация', align:'Сопоставление реплик',
  dictionary:'Словарь', analyze:'Протокол', import:'Импорт', memory:'Индекс памяти',
}
const latency:Record<string,string> = {
  stt:'Распознавание', firstText:'Первый текст', generation:'Генерация', copilot:'Поиск', synthesis:'Первый звук',
}
const asTime=(value:number)=>`${value.toLocaleString('ru-RU',{maximumFractionDigits:2})} с`

export function DiagnosticsSummary({state,send}:{state:State;send:Send}) {
  const d=state.diagnostics
  if(!d)return null
  const active=state.profiles.find(row=>row.id===state.activeProfile)
  const gpu=d.resources.localGpu
  const counts=d.queue.counts
  const connections=Object.values(d.services.sourcesByState).reduce((a,b)=>a+b,0)
  const queue=state.library?.queue
  const archive=state.capture
  return <Section title="Диагностика сессии"
      action={<Button onClick={()=>void send('diagnostics:export')}><Download size={16}/>Экспорт JSON</Button>}>
    <dl className="diagnostic-summary">
      <div><dt>Приложение</dt><dd>{d.version||state.about?.version||'Версия неизвестна'} {d.commit&&<small>· {d.commit}</small>}</dd></div>
      <div><dt>Активный профиль</dt><dd>{active?.name} · {d.profile.scope==='work'?'Рабочий':'Личный'}</dd></div>
      <div><dt>Сервисы</dt><dd>AI · {states[d.services.ai]}<br/>STT · {states[d.services.stt]}<br/>TTS · {states[d.services.tts]}<br/>
        MCP · {connections? `${d.services.sourcesByState.ready||0} из ${connections} доступны`:'Нет подключений'}</dd></div>
      <div><dt>Запись</dt><dd>{archive?.active?archive.paused?'На паузе':'На диск':state.audio.recording?'Суфлёр активен':'Выключена'}
        <br/>MIC · {d.capture.mic?'Открыт':'Выключен'}
        {' · '}SYS · {d.capture.sys?'Открыт':'Выключен'}</dd></div>
      <div><dt>Фоновая очередь</dt><dd>{stages[queue?.active?.stage||d.queue.stage]||(d.queue.running?'Ожидает':'Остановлена')}
        {!!counts.queued&&` · ожидают ${counts.queued}`}
        {!!((counts.failed||0)+(counts.error||0))&&` · ошибки ${(counts.failed||0)+(counts.error||0)}`}</dd></div>
      <div><dt>Ресурсы</dt><dd>{d.resources.cpuThreads&&`Логические CPU · ${d.resources.cpuThreads}`}
        {d.resources.audioBufferBytes!=null&&<><br/>Буферы STT · {(d.resources.audioBufferBytes/1048576).toFixed(1)} МиБ</>}
        <br/>{gpu?.freeMiB!=null&&gpu.totalMiB!=null?`Локальная VRAM · свободно ${gpu.freeMiB} из ${gpu.totalMiB} МиБ`:'Локальная VRAM · нет измерения'}</dd>
        <Button variant="ghost" disabled={!!state.library?.busy} onClick={()=>void send('library:resourceProbe')}><Gauge size={14}/>Проверить GPU</Button></div>
      <div><dt>Последние задержки</dt><dd>{Object.entries(d.latencySeconds).length?
        Object.entries(latency).filter(([id])=>d.latencySeconds[id]!==undefined).map(([id,label])=><span key={id}>{label} · {asTime(d.latencySeconds[id])}</span>):
        'Нет измерений'}</dd></div>
      <div><dt>Последние ошибки</dt><dd>{d.recentErrors.length?
        d.recentErrors.slice(-3).reverse().map(({code,at},i)=><span key={i}>{codes[code]||code} · {asTime(at)} от запуска</span>):
        'Нет зафиксированных ошибок'}</dd></div>
    </dl>
    <p className="hint">В JSON входят только технические состояния, числа и коды ошибок. Имена профилей, адреса сервисов и содержимое встреч исключены.</p>
  </Section>
}
