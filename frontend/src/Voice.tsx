import { EditorTabs, EditorTabList, EditorTab, EditorPanel } from './EditorTabs'
import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { AudioLines, Cpu, Globe, Mic, Monitor, Plus, RefreshCw, Square, Trash2, Volume2 } from 'lucide-react'
import { Button, Combo, Confirm, Dialog, Field, IconButton, Section, Toggle } from './components'
import type { Send, SpeechState, VoiceMode, VoiceProfile } from './types'

import { HomeConnection, VoiceWizard, Tuning, demoURL, ownerURL, tuning, type Microphones } from './HomeVoice'
import { Pronunciation } from './Pronunciation'
import { ProviderTile } from './ProviderTile'

const engines = [
  {id:'windows', label:'Windows TTS'},
  {id:'piper_local', label:'Piper Local'},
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
const phrases = [
  'Сегодня мы проверяем звук. Сначала обсудим повестку, затем распределим задачи и согласуем сроки.',
  'В четверг в девять утра я подготовлю короткий отчёт. Если появятся вопросы, отвечу после встречи.',
  'Подскажите, пожалуйста, кто отвечает за следующий этап? Нам нужно учесть замечания и выбрать удобное время.',
  'За окном тихо шумит дождь. В комнате тепло, и можно спокойно прочитать несколько предложений.',
]
export const voiceModes: {id:VoiceMode;label:string}[] = [
  {id:'brief',label:'Оперативный'},{id:'natural',label:'Живое общение'},
  {id:'owner',label:'Мой голос'},{id:'custom',label:'Пользовательский'},
]

export function SpeechControls({speech, send, disabled, compact=false}: {speech?:SpeechState;send:Send;disabled:boolean;compact?:boolean}) {
  if (!speech) return null
  const active = ['synthesizing','playing'].includes(speech.state)
  return <div className="speech-controls">
    <span className="speech-inline-status" role="status">{speech.state==='idle'?'':speech.message}</span>
    {compact
      ? <Button variant={active?'danger':''} aria-label={active?'Остановить озвучивание':'Озвучить ответ'}
          disabled={!active&&disabled} onClick={()=>void send(active?'speech:stop':'speech:answer')}>
          {active?<Square size={14}/>:<Volume2 size={15}/>} {active?'Стоп':'Озвучить'}
        </Button>
      : <><IconButton label="Озвучить ответ" disabled={disabled} onClick={()=>void send('speech:answer')}><Volume2 size={16}/></IconButton>
          {active&&<IconButton label="Остановить озвучивание" onClick={()=>void send('speech:stop')}><Square size={15}/></IconButton>}</>}
  </div>
}

export function Voice({speech,send,...microphones}: {speech:SpeechState;send:Send}&Microphones) {
  const [wizard,setWizard] = useState(false)
  const [enginePicker,setEnginePicker] = useState(false)
  const current = speech.profiles.find(p=>p.id===speech.active)
  const [draft,setDraft] = useState<VoiceProfile>(current||defaults)
  const [text,setText] = useState('')
  const [confirm,setConfirm] = useState<'import'|'clear'|'delete'|'record'|'sample'|null>(null)
  const [sample,setSample] = useState('')
  const [phrase,setPhrase] = useState(0)
  const recordingRef = useRef(false)
  const pickRequest = useRef('')
  useEffect(()=>{void send('speech:devices')},[send])
  useEffect(()=>{setDraft(current||defaults)},[current?.id,current?.samples])
  useEffect(()=>{if(speech.work)setWizard(false)},[speech.work])
  const update = (patch:Partial<VoiceProfile>)=>setDraft(p=>({...p,...patch}))
  useEffect(()=>{
    const pick=speech.piperPick
    if(!pick||pick.request!==pickRequest.current)return
    pickRequest.current=''
    if(pick.path)setDraft(p=>p.engine==='piper_local'?{...p,[pick.kind]:pick.path}:p)
  },[speech.piperPick])
  const changed = JSON.stringify(draft)!==JSON.stringify(current)
  const active = ['synthesizing','playing'].includes(speech.state)
  const piperLocal = draft.engine==='piper_local'
  const remote = draft.engine!=='windows'&&!piperLocal
  const modelMissing = piperLocal&&!(draft.piper_exe&&draft.piper_model)
  const piperName = (profile?:VoiceProfile)=>profile?.piper_model?.split(/[\\/]/).pop()
  const pickPiper = (kind:'piper_exe'|'piper_model')=>{
    pickRequest.current=crypto.randomUUID()
    void send('speech:piperPick',{kind,request:pickRequest.current})
  }
  const owner = draft.engine==='xtts'
  const home=(owner&&draft.url===ownerURL)||(draft.engine==='http'&&draft.url===demoURL)
  const recording = Boolean(speech.recordingSample)
  const demo = () => setDraft({...defaults,...tuning,name:'XTTS · Демо',engine:'http',url:demoURL,model:'xtts-v2',
    voice:speech.home?.voices?.[0]||'',pcm_stream:true})
  recordingRef.current = recording
  useEffect(()=>()=>{if(recordingRef.current)void send('speech:recordCancel')},[send])
  const catalog = speech.catalog?.engine===draft.engine&&speech.catalog?.url===draft.url?speech.catalog:null
  const catalogStatus = catalog?.state==='online'?'Каталог доступен':catalog?.state==='checking'?'Проверяю подключение…'
    :catalog?.state==='offline'?catalog.message||'Каталог недоступен':catalog?.state==='unsupported'?'Каталог не поддерживается':'Каталог не проверен'
  const actions = {import:'speech:samples', clear:'speech:clearSamples', delete:'speech:delete', record:'speech:recordStart', sample:'speech:sampleDelete'}
  if(wizard&&!speech.work)return <>
    <HomeConnection speech={speech} send={send}/>
    <VoiceWizard speech={speech} send={send} {...microphones} phrases={phrases} base={defaults} onClose={()=>{setDraft(current||defaults);setWizard(false)}}/>
  </>
  return <div className="settings-frame voice-frame">
    <div className="settings-scroll">
    <section className="surface-card engine-hero voice-hero">
      <div className="surface-heading with-icon"><span className="surface-icon"><Volume2 size={24}/></span><div>
        <h2>{current?.name||'Озвучивание'}</h2>
        <p>{engines.find(engine=>engine.id===current?.engine)?.label}{current?.engine==='piper_local'&&` · ${piperName(current)||'Выберите голос'}`}</p>
      </div></div>
      <Field label="Профиль озвучивания"><Combo label="Активный профиль TTS" searchable disabled={recording}
        value={speech.active} options={speech.profiles.map(p=>({id:p.id,label:p.name}))}
        onChange={id=>{setDraft(speech.profiles.find(p=>p.id===id)||defaults);void send('speech:select',{id})}}/></Field>
    </section>
    <EditorTabs defaultValue="profiles" className="voice-editor">
      <EditorTabList aria-label="Голосовые настройки">
        <EditorTab value="profiles">Голос</EditorTab>
        <EditorTab value="playback">Воспроизведение</EditorTab>
        <EditorTab value="advanced">Дополнительные параметры</EditorTab>
      </EditorTabList>
    <EditorPanel value="playback">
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
    </EditorPanel>
    <EditorPanel value="advanced">
    {home&&<Tuning profile={draft} update={update} pcm={speech.home?.pcm}/>}
    {speech.pronunciation&&<Pronunciation
      key={speech.pronunciationProfile}
      work={speech.work} saved={speech.pronunciation} profile={draft} send={send} busy={active||recording}
      canSpeak={!modelMissing&&!(remote&&!draft.url.trim())&&!(home&&speech.home?.state!=='online')&&!(owner&&!draft.samples)&&!(remote&&speech.work)}/>}
    <Section title="Диагностика и прослушивание">
      <Field label="Тестовый текст"><textarea rows={2} placeholder="Проверка голоса. Помощник готов озвучить ответ." maxLength={8000} value={text} onChange={e=>setText(e.target.value)}/></Field>
      <div className="setting-row"><div><strong role="status">{speech.message}</strong>
        <p>В очереди: {speech.queued??0}{speech.synthesisSeconds!=null?` · До первого аудиоблока: ${speech.synthesisSeconds.toLocaleString('ru-RU')} с`:''}</p></div>
        <div className="speech-controls">
          {piperLocal&&<Button disabled={active||recording||modelMissing} onClick={()=>void send('speech:piperCheck',{text,profile:draft})}>Проверить без звука</Button>}
          <Button disabled={active||recording||modelMissing||(remote&&!draft.url.trim())||(home&&speech.home?.state!=='online')||(owner&&!draft.samples)||(remote&&speech.work)} onClick={()=>void send('speech:test',{text,profile:draft})}><Volume2 size={15}/>Прослушать</Button>
          <Button disabled={!active} onClick={()=>void send('speech:stop')}><Square size={14}/>Стоп</Button></div></div>
    </Section>
    {!speech.work&&<HomeConnection speech={speech} send={send}/>}
    </EditorPanel>
    <EditorPanel value="profiles">
    {!speech.work&&<div className="voice-entry"><div><strong>Личный голос</strong><p>Запишите 2–3 короткие фразы или послушайте готовый голос.</p></div>
      <div className="voice-actions"><Button disabled={recording||active||!speech.home?.voices?.length} onClick={demo}><Volume2 size={16}/>Демо XTTS</Button>
        <Button disabled={recording||active} variant="primary" onClick={()=>setWizard(true)}><AudioLines size={16}/>Мастер голоса</Button></div></div>}
    <Section title="Настройки голоса" action={<Button disabled={recording||active} onClick={()=>setEnginePicker(true)}><Plus size={16}/>Добавить подключение</Button>}>
      <div className="form-grid">
        <Field label="Название"><input value={draft.name} onChange={e=>update({name:e.target.value})} maxLength={100}/></Field>
        <div className="field"><span className="field-label">Движок</span><Combo label="Движок TTS" options={speech.work?[engines[0]]:engines} disabled={speech.work||draft.id==='windows'||recording||!!draft.samples}
          value={draft.engine} onChange={engine=>update({engine,pcm_stream:engine==='xtts',url:engine==='xtts'?ownerURL:'',voice:'',model:engine==='xtts'?'xtts-v2':'',pcm_rate:24000})}/></div>
        {!owner&&!piperLocal&&<Field label={draft.engine==='piper'?'Диктор Piper':remote?'Голос (ID)':'Голос Windows'} hint={remote?undefined:'Пустое поле — установленный русский голос по умолчанию.'}><input value={draft.voice} onChange={e=>update({voice:e.target.value})}/></Field>}
        {remote&&<Field label="Адрес TTS" hint={owner?'Образцы передаются в XTTS через SSH.':'Текст озвучивания передаётся по этому адресу.'}><input readOnly={owner} value={draft.url} onChange={e=>update({url:e.target.value})}/></Field>}
        {remote&&!owner&&<Field label={draft.engine==='piper'?'Голос Piper (ID)':'Модель (ID)'}><input value={draft.model} onChange={e=>update({model:e.target.value})}/></Field>}
      </div>
      {piperLocal&&<section className="editor-group"><h3>Локальная модель Piper</h3>
        <div className="stt-model-row">
          <div><strong>{piperName(draft)||'Голос не выбран'}</strong>
            <p className="hint">{modelMissing?'Требуется установка Piper и голоса':'Выбрана с диска · синтез на устройстве'}</p>
            <div className="piper-model-fields">
              <p className="hint">{draft.piper_exe||'Не выбран piper.exe'}</p>
              <p className="hint">{draft.piper_model||'Укажите .onnx. Рядом должен быть файл .onnx.json.'}</p>
              <Field label="Номер диктора"><input inputMode="numeric" maxLength={5} value={draft.voice} onChange={e=>update({voice:e.target.value})}/></Field>
            </div>
          </div>
          <div className="speech-controls"><Button onClick={()=>pickPiper('piper_exe')}>Выбрать Piper</Button>
            <Button onClick={()=>pickPiper('piper_model')}>Выбрать голос</Button></div>
        </div>
        <div className="setting-row"><div><strong>Прогретые WAV-реплики</strong>
          <p>Совместимый CLI держит модель в памяти и может готовить следующее предложение во время озвучки. Выключите для потокового PCM.</p></div>
          <Toggle label="Прогретые WAV-реплики" checked={!!draft.piper_warm} onChange={piper_warm=>update({piper_warm})}/>
        </div>
        <details className="reference-disclosure"><summary>Инструкция по установке Piper</summary>
          <ol className="hint">
            <li>Распакуйте <a href="https://github.com/rhasspy/piper/releases/tag/2023.11.14-2" target="_blank" rel="noreferrer">Windows x64 архив Piper</a> целиком.</li>
            <li>Сохраните .onnx и .onnx.json из <a href="https://huggingface.co/rhasspy/piper-voices/tree/b4e358ffcb232591bf73a540e70f7de528e4174a/ru/ru_RU/denis/medium" target="_blank" rel="noreferrer">проверенной ревизии Denis</a> в одну папку.</li>
            <li>Укажите piper.exe и .onnx. Нажмите «Проверить без звука», дождитесь получения PCM и сохраните профиль.</li>
          </ol>
        </details>
      </section>}
      {owner&&!home&&<Button onClick={()=>update({url:ownerURL,model:'xtts-v2',pcm_rate:24000})}>Подключить профиль к XTTS через SSH</Button>}
      {home&&!owner&&<div className="field"><span className="field-label">Демонстрационные голоса</span>
        <Combo searchable label="Голос XTTS" value={draft.voice} options={(speech.home?.voices||[]).map(id=>({id,label:id}))} onChange={voice=>update({voice})}/></div>}
      {!owner&&!home&&!piperLocal&&<div className="setting-row"><div><strong>{catalogStatus}</strong>{!!catalog?.voices.length&&<Combo searchable label="Выбрать голос из каталога"
        value={draft.voice} options={catalog.voices.map(voice=>({id:voice,label:voice}))} onChange={voice=>update({voice})}/>}</div>
        <Button disabled={recording||catalog?.state==='checking'||(remote&&!draft.url.trim())} onClick={()=>void send('speech:voices',{profile:draft})}>
          <RefreshCw size={15}/>Проверить и загрузить голоса
        </Button></div>}
      {remote&&!owner&&!home&&draft.engine!=='piper'&&<div className="setting-row"><div><strong>Озвучивать по мере поступления звука</strong></div><Toggle title="Для потока требуется ответ в формате mono PCM 16 бит." label="Потоковый PCM" checked={draft.pcm_stream} onChange={pcm_stream=>update({pcm_stream})}/></div>}
      {remote&&!owner&&!home&&draft.pcm_stream&&<Field label="Частота звука, Гц" help="Должна совпадать с частотой аудиопотока сервера."><input type="number" min={8000} max={96000} value={draft.pcm_rate} onChange={e=>update({pcm_rate:Number(e.target.value)})}/></Field>}
    </Section>
    {owner&&<Section title="Образцы вашего голоса" description="До пяти образцов по 3–30 секунд. Записи хранятся на этом ПК.">
      <div className="voice-prompt"><p>{phrases[phrase]}</p><Button disabled={recording} onClick={()=>setPhrase((phrase+1)%phrases.length)}>Другая фраза</Button></div>
      <div className="setting-row"><span role="status">{recording?`Запись образца · ${speech.recordingSeconds||0} с`:`Добавлено: ${draft.samples} из 5`}</span>
        <div className="speech-controls">{recording?<><Button variant="primary" onClick={()=>void send('speech:recordStop')}><Square size={14}/>Сохранить запись</Button>
          <Button onClick={()=>void send('speech:recordCancel')}>Отмена</Button></>:<>
          <Button disabled={changed||active||draft.samples>=5} onClick={()=>setConfirm('record')}><Mic size={15}/>Записать</Button>
          <Button disabled={changed||active||draft.samples>=5} onClick={()=>setConfirm('import')}>Добавить WAV</Button></>}</div></div>
      {!!speech.sampleIds?.length&&<ul className="voice-samples">{speech.sampleIds.map((id,i)=><li key={id}><span>Образец {i+1} {speech.sampleInfo?.[i]?.seconds ? '· '+speech.sampleInfo[i].seconds+' с':''}</span><div className="speech-controls">
        <IconButton label={`Прослушать образец ${i+1}`} disabled={active||recording} onClick={()=>void send('speech:samplePlay',{id,profile:draft})}><Volume2 size={15}/></IconButton>
        <IconButton label={`Удалить образец ${i+1}`} disabled={recording} onClick={()=>{setSample(id);setConfirm('sample')}}><Trash2 size={15}/></IconButton>
        </div></li>)}</ul>}
      {!!draft.samples&&<Button disabled={recording||changed} onClick={()=>setConfirm('clear')}>Удалить все образцы</Button>}
    </Section>}
    {speech.modes&&<Section title="Голосовой режим">
      <Field label="Режим ответов" hint="Модель берётся из текущего AI-профиля. Голос назначается из сохранённых профилей TTS.">
        <Combo label="Режим ответов" disabled={active||recording} value={speech.modes.active}
          options={voiceModes.filter(x=>x.id!=='owner'||(!speech.work&&!!speech.modes?.voices.owner))}
          onChange={id=>void send('speech:voiceModes',{...speech.modes,active:id})}/>
      </Field>
      <section className="editor-group"><h3>Голоса режимов</h3>
        <div className="form-grid">
          {voiceModes.filter(mode=>mode.id!=='owner'||!speech.work).map(mode=><Field key={mode.id} label={mode.label}>
            <Combo label={'Голос · '+mode.label} searchable value={speech.modes?.voices[mode.id]||''} disabled={active||recording}
              options={[...(mode.id==='owner'?[]:[{id:'',label:'Активный профиль TTS'}]),
                ...speech.profiles.filter(p=>mode.id!=='owner'||(p.engine==='xtts'&&p.samples>0&&p.url===ownerURL))
                  .map(p=>({id:p.id,label:p.name}))]}
              onChange={voice=>{
                const voices={...speech.modes?.voices}
                if(voice)voices[mode.id]=voice; else delete voices[mode.id]
                void send('speech:voiceModes',{active:speech.modes?.active||'custom',voices})
              }}/>
          </Field>)}
        </div>
      </section>
    </Section>}
    </EditorPanel>
    </EditorTabs>
    </div>
    <div className="save-bar"><span>{changed?'Есть несохранённые изменения':'Профиль сохранён'}</span><div>
      <Button disabled={recording||changed||current?.id==='windows'} onClick={()=>setConfirm('delete')}><Trash2 size={16}/>Удалить профиль</Button>
      <Button variant="primary" disabled={recording||!changed||!draft.name.trim()||modelMissing||(remote&&!draft.url.trim())} onClick={()=>void send('speech:save',draft)}>Сохранить</Button>
    </div></div>
    {enginePicker&&<Dialog title="Добавить голосовое подключение" onClose={()=>setEnginePicker(false)}>
      <div className="modal-content provider-options">
    <div className="provider-grid">{(speech.work?[engines[0]]:engines).map(engine=><ProviderTile
      key={engine.id} icon={engine.id==='windows'?Monitor:engine.id==='piper_local'?Cpu:Globe} title={engine.label}
      detail={engine.id==='windows'?'Системный синтез':engine.id==='piper_local'?'Локальная модель на CPU':'Подключение через API'}
      status={engine.id===current?.engine?'Текущий движок':undefined} disabled={recording||active}
      onClick={()=>{setEnginePicker(false);setDraft({...defaults,name:engine.label,engine:engine.id,pcm_stream:engine.id==='xtts',
        url:engine.id==='xtts'?ownerURL:'',model:engine.id==='xtts'?'xtts-v2':''})}}/>)}</div>
      </div>
    </Dialog>}
    {confirm&&<Confirm title={confirm==='import'||confirm==='record'?'Ваш голос':confirm==='delete'?'Удалить профиль?':'Удалить образцы?'}
      confirm={confirm==='import'?'Согласен, выбрать WAV':confirm==='record'?'Согласен, записать':'Удалить'} onCancel={()=>setConfirm(null)}
      onConfirm={()=>{void send(actions[confirm],confirm==='import'||confirm==='record'?{consent:true}:confirm==='sample'?{id:sample}:{});setConfirm(null)}}>
      <p>{confirm==='import'||confirm==='record'?'Это мой голос, разрешаю использовать его для синтеза. Записи хранятся на ПК и передаются только XTTS через SSH при синтезе.':confirm==='delete'?'Настройки профиля и копии его образцов будут удалены.':'PySufler удалит свои копии выбранных образцов. Исходные файлы останутся на месте.'}</p>
    </Confirm>}
  </div>
}
