import { useEffect, useState, type CSSProperties } from 'react'
import { Plus, RefreshCw, Square, Trash2, Volume2 } from 'lucide-react'
import { Button, Combo, Confirm, Field, IconButton, Section, Toggle } from './components'
import type { Send, SpeechState, VoiceProfile } from './types'

const engines = [
  {id:'windows', label:'Windows TTS'},
  {id:'piper', label:'Piper через HTTP'},
  {id:'silero', label:'Silero через HTTP'},
  {id:'kokoro', label:'Kokoro через HTTP'},
  {id:'xtts', label:'Локальный XTTS'},
  {id:'http', label:'Совместимый TTS API'},
]
const defaults: VoiceProfile = {
  id:'', name:'Новый голос', engine:'windows', url:'', model:'', voice:'', device:'',
  volume:70, speed:1, auto:false, virtual:false, pcm_stream:false, pcm_rate:24000, samples:0,
}

export function SpeechControls({speech, send, disabled}: {speech?:SpeechState;send:Send;disabled:boolean}) {
  if (!speech) return null
  const active = ['synthesizing','playing'].includes(speech.state)
  return <div className="speech-controls">
    <span className="speech-inline-status" role="status">{speech.state==='idle'?'':speech.message}</span>
    <IconButton label="Озвучить ответ" disabled={disabled} onClick={()=>void send('speech:answer')}><Volume2 size={16}/></IconButton>
    {active&&<IconButton label="Остановить озвучивание" onClick={()=>void send('speech:stop')}><Square size={15}/></IconButton>}
  </div>
}

export function Voice({speech,send}: {speech:SpeechState;send:Send}) {
  const current = speech.profiles.find(p=>p.id===speech.active)
  const [draft,setDraft] = useState<VoiceProfile>(current||defaults)
  const [text,setText] = useState('')
  const [confirm,setConfirm] = useState<'import'|'clear'|'delete'|null>(null)
  useEffect(()=>{void send('speech:devices')},[send])
  useEffect(()=>{setDraft(current||defaults)},[current?.id,current?.samples])
  const update = (patch:Partial<VoiceProfile>)=>setDraft(p=>({...p,...patch}))
  const changed = JSON.stringify(draft)!==JSON.stringify(current)
  const active = ['synthesizing','playing'].includes(speech.state)
  const remote = draft.engine!=='windows'
  const owner = draft.engine==='xtts'
  const actions = {import:'speech:samples', clear:'speech:clearSamples', delete:'speech:delete'}
  return <>
    <Section title="Профиль озвучивания" action={<Button onClick={()=>setDraft({...defaults})}><Plus size={16}/>Добавить</Button>}>
      <div className="form-grid">
        <div className="field"><span className="field-label">Активный профиль</span><Combo label="Активный профиль TTS"
          value={speech.active} options={speech.profiles.map(p=>({id:p.id,label:p.name}))} onChange={id=>{setDraft(speech.profiles.find(p=>p.id===id)||defaults);void send('speech:select',{id})}}/></div>
        <Field label="Название"><input value={draft.name} onChange={e=>update({name:e.target.value})} maxLength={100}/></Field>
        <div className="field"><span className="field-label">Движок</span><Combo label="Движок TTS" options={engines} disabled={draft.id==='windows'}
          value={draft.engine} onChange={engine=>update({engine,pcm_stream:false,url:'',voice:'',model:''})}/></div>
        {!owner&&<Field label={draft.engine==='piper'?'Диктор Piper':remote?'Голос (ID)':'Голос Windows'} hint={remote?undefined:'Пустое поле — установленный русский голос по умолчанию.'}><input value={draft.voice} onChange={e=>update({voice:e.target.value})}/></Field>}
        {remote&&<Field label="Адрес TTS" hint={owner?'Адрес локального сервера XTTS на 127.0.0.1 или ::1.':'Текст озвучивания передаётся по этому адресу.'}><input value={draft.url} onChange={e=>update({url:e.target.value})}/></Field>}
        {remote&&!owner&&<Field label={draft.engine==='piper'?'Голос Piper (ID)':'Модель (ID)'}><input value={draft.model} onChange={e=>update({model:e.target.value})}/></Field>}
      </div>
      {remote&&!owner&&draft.engine!=='piper'&&<div className="setting-row"><div><strong>Потоковый PCM</strong><p>Требуется ответ в формате mono PCM 16 бит.</p></div><Toggle label="Потоковый PCM" checked={draft.pcm_stream} onChange={pcm_stream=>update({pcm_stream})}/></div>}
      {remote&&!owner&&draft.pcm_stream&&<Field label="Частота PCM, Гц"><input type="number" min={8000} max={96000} value={draft.pcm_rate} onChange={e=>update({pcm_rate:Number(e.target.value)})}/></Field>}
    </Section>
    <Section title="Воспроизведение">
      <div className="form-grid">
        <div className="field"><span className="field-label">Устройство вывода</span><div className="voice-output"><Combo searchable label="Устройство вывода" value={draft.device}
          options={[{id:'',label:'Вывод Windows по умолчанию'},...speech.devices.map(d=>({id:d.id,label:d.name}))]} onChange={device=>update({device})}/>
          <IconButton label="Обновить список устройств" onClick={()=>void send('speech:devices')}><RefreshCw size={15}/></IconButton></div></div>
        <Field label={`Громкость · ${draft.volume}%`}><input aria-label="Громкость TTS" type="range" min={0} max={100}
          style={{'--range-progress':`${draft.volume}%`} as CSSProperties}
          value={draft.volume} onChange={e=>update({volume:Number(e.target.value)})}/></Field>
        <Field label={`Скорость · ${draft.speed.toFixed(1)}×`}><input aria-label="Скорость TTS" type="range" min={0.6} max={1.8}
          style={{'--range-progress':`${(draft.speed - .6) / 1.2 * 100}%`} as CSSProperties}
          step={0.1} value={draft.speed} onChange={e=>update({speed:Number(e.target.value)})}/></Field>
      </div>
      <div className="setting-row"><div><strong>Озвучивать готовые ответы автоматически</strong></div><Toggle label="Автоматическое озвучивание" checked={draft.auto} onChange={auto=>update({auto})}/></div>
      <div className="setting-row"><div><strong>Разрешить виртуальный выход</strong><p>Используйте только если хотите передавать синтетический голос в совещание.</p></div><Toggle label="Разрешить виртуальный выход" checked={draft.virtual} onChange={virtual=>update({virtual})}/></div>
    </Section>
    {owner&&<Section title="Образцы вашего голоса" description="До пяти WAV-файлов по 3–30 секунд. Образцы хранятся на этом ПК.">
      <div className="setting-row"><span>Добавлено: {draft.samples}</span><div className="speech-controls"><Button disabled={changed} onClick={()=>setConfirm('import')}>Добавить WAV</Button><Button disabled={changed||!draft.samples} onClick={()=>setConfirm('clear')}>Удалить образцы</Button></div></div>
    </Section>}
    <Section title="Диагностика и прослушивание">
      <Field label="Тестовый текст"><textarea rows={2} placeholder="Проверка голоса. Помощник готов озвучить ответ." maxLength={8000} value={text} onChange={e=>setText(e.target.value)}/></Field>
      <div className="setting-row"><span role="status">{speech.message}</span><div className="speech-controls"><Button disabled={changed||active} onClick={()=>void send('speech:test',{text})}><Volume2 size={15}/>Прослушать</Button><Button disabled={!active} onClick={()=>void send('speech:stop')}><Square size={14}/>Стоп</Button></div></div>
    </Section>
    <div className="save-bar"><span>{changed?'Есть несохранённые изменения':'Профиль сохранён'}</span><div>
      <Button disabled={changed||current?.id==='windows'} onClick={()=>setConfirm('delete')}><Trash2 size={16}/>Удалить профиль</Button>
      <Button variant="primary" disabled={!changed||!draft.name.trim()||(remote&&!draft.url.trim())} onClick={()=>void send('speech:save',draft)}>Сохранить</Button>
    </div></div>
    {confirm&&<Confirm title={confirm==='import'?'Ваш голос':confirm==='clear'?'Удалить образцы?':'Удалить профиль?'}
      confirm={confirm==='import'?'Согласен, выбрать WAV':'Удалить'} onCancel={()=>setConfirm(null)}
      onConfirm={()=>{void send(actions[confirm],confirm==='import'?{consent:true}:{});setConfirm(null)}}>
      <p>{confirm==='import'?'Подтверждаю, что это мой голос и я разрешаю использовать выбранные образцы для локального синтеза.':confirm==='clear'?'PySufler удалит свои копии образцов. Исходные файлы останутся на месте.':'Настройки профиля и копии его образцов будут удалены.'}</p>
    </Confirm>}
  </>
}
