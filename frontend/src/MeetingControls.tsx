import { useEffect, useId, useState } from 'react'
import { ChevronRight, Plus, Square } from 'lucide-react'
import { Button, Combo, IconButton } from './components'
import type { MeetingMode, MeetingQuestion, MeetingState, Send } from './types'
import './meeting.css'

const modes: {id: MeetingMode; label: string; description: string}[] = [
  {id: 'manual', label: 'Ручной', description: 'Вы формулируете вопрос и запрашиваете ответ'},
  {id: 'assisted', label: 'С подсказками', description: 'Активная модель автоматически готовит черновик по контексту встречи, без автопоиска MCP'},
  {id: 'automatic', label: 'Автоматический', description: 'Активная модель готовит черновик и может искать по разрешённым MCP-инструментам'},
]
const meetingStatuses = new Map([
  ['running', 'Готовится ответ'], ['pending', 'Есть вопросы в очереди'], ['listening', 'Слушаю встречу'],
  ['idle', 'Готово'], ['paused', 'Автоответы на паузе'],
])
const questionStatuses = new Map([
  ['pending', 'В очереди'], ['running', 'Готовится ответ'], ['answered', 'Отвечено'],
  ['cancelled', 'Отменён'], ['error', 'Ошибка ответа'],
])
const trackNames = new Map([['mic', 'Микрофон'], ['sys', 'Системный звук'], ['mixed', 'Смешанный звук']])

export function MeetingControls({meeting, recording, generating, send, onSelect,quick}: {
  quick?:boolean;
  meeting: MeetingState; recording: boolean; generating: boolean; send: Send; onSelect: (id: MeetingQuestion['id']) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const [switchBlocked, setSwitchBlocked] = useState(false)
  const detailsId = useId()
  const manual = meeting.mode === 'manual'
  const requiresStop = manual && recording
  const stopPrompt = requiresStop && switchBlocked
  const status = meetingStatuses.get(meeting.status) ?? meeting.status

  useEffect(() => {
    if (!requiresStop) setSwitchBlocked(false)
  }, [requiresStop])

  const changeMode = (mode: string) => {
    if (mode === meeting.mode) return
    setSwitchBlocked(requiresStop)
    if (!requiresStop) void send('meeting:mode', {mode})
  }

  return <section className="meeting-controls" aria-label="Встреча">
    <div className="meeting-toolbar">
      <Combo label="Режим встречи" value={meeting.mode} options={modes} onChange={changeMode}/>
      <Button className="meeting-details-button" variant="ghost" aria-expanded={expanded} aria-controls={detailsId}
        onClick={() => setExpanded(!expanded)}>
        <ChevronRight size={14} aria-hidden="true"/>
        Вопросы и контекст{meeting.questions.length > 0 && ` · ${meeting.questions.length}`}
      </Button>
      <Button className="quick-answer" aria-pressed={quick} title="Сначала 1–3 предложения. Подробности и источники по запросу." onClick={()=>void send('ui:update',{quickAnswers:!quick})}>Кратко</Button>
      <div className="meeting-actions">
        {!manual && <IconButton label="Остановить автоответы и перейти в ручной режим" onClick={() => void send('meeting:stop', {})}>
          <Square size={15} aria-hidden="true"/>
        </IconButton>}
        <IconButton label="Начать новую сессию" onClick={() => void send('meeting:new', {})}>
          <Plus size={17} aria-hidden="true"/>
        </IconButton>
      </div>
      {(status || stopPrompt) && <span className="meeting-status" data-idle={meeting.status === 'idle' && !stopPrompt} role="status" title={stopPrompt ? undefined : status}>
        {stopPrompt ? 'Остановите запись, чтобы переключиться на раздельные дорожки MIC и SYS.' : status}
      </span>}
    </div>
    <div id={detailsId} className="meeting-details" aria-label="Вопросы и контекст" tabIndex={0} hidden={!expanded}>
      {expanded && <>
        <p className="meeting-mode-help">
          {modes.find(mode => mode.id === meeting.mode)?.description}.
          {!manual && ' Обнаруженные вопросы отправляются активной LLM. Ответы выводятся текстом. Редактирование вопроса приостанавливает новые автоответы.'}
          {meeting.mode === 'automatic' && ' Для инструментов, требующих подтверждения, помощник запросит разрешение.'}
        </p>
        <section>
          <h3>Лента вопросов</h3>
          {meeting.questions.length > 0 ? <ul className="meeting-feed">
            {meeting.questions.map(({id, text, source, status, answer, sources}, index) => <li key={id}>
              <button type="button" className="meeting-question" aria-describedby={`${detailsId}-question-${index}`}
                disabled={generating} onClick={() => onSelect(id)}>{text}</button>
              <small id={`${detailsId}-question-${index}`}>
                {[trackNames.get(source) ?? source, questionStatuses.get(status) ?? status].filter(Boolean).join(' · ')}
              </small>
              {(answer || !!sources?.length) && <details className="meeting-question-details">
                <summary>{answer ? 'Ответ' : 'Источники'}{answer && !!sources?.length && ' и источники'}</summary>
                {answer && <p className="meeting-answer">{answer}</p>}
                {!!sources?.length && <ul aria-label="Источники ответа">
                  {sources.map((item, index) => <li key={index}>{typeof item === 'string' ? item :
                    item.title || item.name || [item.connection, item.tool].filter(Boolean).join(' · ') || item.url || 'Источник'}</li>)}
                </ul>}
              </details>}
            </li>)}
          </ul> : <p>Пока нет предложенных вопросов</p>}
        </section>
        <section>
          <h3>Сводка контекста</h3>
          <p className="meeting-summary">{meeting.summary || 'Пока нет сводки'}</p>
        </section>
      </>}
    </div>
  </section>
}
