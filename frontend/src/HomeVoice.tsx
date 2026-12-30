import { useState } from 'react'
import { AudioLines, Check, ChevronRight, CircleStop, Headphones, LockKeyhole, Mic, Play, RefreshCw, RotateCcw, ShieldCheck, Trash2, Unplug, Volume2, X } from 'lucide-react'
import { Button, Combo, Confirm, Field, IconButton, Section, Toggle } from './components'
import type { Send, SpeechState, VoiceProfile } from './types'
import './voice.css'

export const ownerURL='http://127.0.0.1:8019/tts'
export const demoURL='http://127.0.0.1:8019/v1/audio/speech'
export const tuning = {temperature:.65,top_p:.85,top_k:50,repetition_penalty:5,stream_chunk_size:12,seed:null,pause_ms:0,pronounce:true,dictionary:''}
type Common={speech:SpeechState;send:Send}
type Input={id:number;name:string}
export type Microphones={inputs?:Input[];mic?:number|null;meeting?:boolean}

export function HomeConnection({speech,send}:Common){
  const home=speech.home
  const [alias,setAlias]=useState<string>()
  const [port,setPort]=useState<string>()
  if(!home)return null
  const on=home.state==='online', wait=home.state==='connecting', disabled=!!speech.recordingSample
  const host=alias??home.alias??''
  const remotePort=port??String(home.port??8019)
  const valid=/^[a-z0-9][a-z0-9._-]{0,62}$/i.test(host.trim())
    && /^\d+$/.test(remotePort) && Number(remotePort)>0 && Number(remotePort)<=65535
  return <section className="home-link" aria-label="XTTS через SSH">
    <i className={'voice-glyph '+(on?'ok':'')}><LockKeyhole size={19}/></i>
    <div className="home-info"><strong>{speech.work?'Озвучивание на этом ПК':'XTTS через SSH'}</strong>
      <p role="status">{speech.work?'В рабочем профиле доступен только голос Windows.':home.message}
        {!speech.work&&on&&` · ${home.device} · ${home.busy?'Синтез':'Готов к запросам'} · Очередь ${home.waiting||0}`}
      </p>
      {!speech.work&&on&&home.device==='CPU'&&<small>На процессоре возможны паузы. Для непрерывного звучания выберите WAV, отключив потоковый PCM.</small>}
    </div>
    {!speech.work&&!home.managed&&!home.checking&&<div className="form-grid">
      <Field label="Профиль OpenSSH" hint="Имя Host из конфигурации OpenSSH.">
        <input aria-label="Профиль OpenSSH" value={host} disabled={disabled} onChange={e=>setAlias(e.target.value)}/>
      </Field>
      <Field label="Порт XTTS на сервере">
        <input type="number" min={1} max={65535} value={remotePort} disabled={disabled} onChange={e=>setPort(e.target.value)}/>
      </Field>
    </div>}
    {!speech.work&&<div className="voice-actions">
      {home.managed&&<IconButton label="Проверить состояние XTTS" disabled={disabled||home.checking} onClick={()=>void send('speech:health')}><RefreshCw size={16}/></IconButton>}
      {home.managed||wait?<Button disabled={disabled} onClick={()=>void send('speech:disconnect')}><Unplug size={15}/>{wait?'Отмена':'Отключить'}</Button>:
        <Button variant="primary" disabled={disabled||home.checking||!valid} onClick={()=>void send('speech:connect',{alias:host.trim(),port:Number(remotePort)})} title="Открыть туннель через Windows OpenSSH"><LockKeyhole size={15}/>Подключить SSH</Button>}
    </div>}
  </section>
}

export function Tuning({profile,update,pcm}: {profile:VoiceProfile;update:(p:Partial<VoiceProfile>)=>void;pcm?:boolean}){
  return <Section title="Звучание XTTS" action={<Button onClick={()=>update({...tuning,dictionary:profile.dictionary||''})}>Сбросить параметры</Button>}>
    <div className="setting-row"><div><strong>Потоковый PCM</strong><p>24 кГц, моно. Воспроизведение с первого фрагмента.</p></div>
      <Toggle label="Потоковый PCM" checked={profile.pcm_stream} disabled={pcm===false&&!profile.pcm_stream} onChange={pcm_stream=>update({pcm_stream,pcm_rate:24000})}/></div>
    <div className="setting-row"><div><strong>Произношение терминов</strong><p>Раскрывать сокращения и применять личный словарь перед озвучиванием.</p></div>
      <Toggle label="Произношение терминов" checked={!!profile.pronounce} onChange={pronounce=>update({pronounce})}/></div>
    {profile.pronounce&&<Field label="Словарь произношения" hint="Одна замена на строку. Учитывается регистр букв."><textarea rows={2} placeholder="API = эй пи ай" maxLength={2000}
      value={profile.dictionary||''} onChange={e=>update({dictionary:e.target.value})}/></Field>}
    <Field label={`Дополнительная пауза · ${profile.pause_ms||0} мс`} hint="Каждое предложение синтезируется отдельно. Ожидание сети может увеличить паузу.">
      <input aria-label="Пауза между предложениями" type="range" min={0} step={50} max={1500} value={profile.pause_ms||0} onChange={e=>update({pause_ms:Number(e.target.value)})}
        style={{'--range-progress':`${(profile.pause_ms||0)/15}%`} as React.CSSProperties}/></Field>
    <details className="voice-advanced"><summary>Выразительность и качество</summary>
      <div className="form-grid three">
        <Field label="Температура" hint="Выше — больше вариативность."><input type="number" step={.05} min={.1} max={1.2} value={profile.temperature??.65} onChange={e=>update({temperature:Number(e.target.value)})}/></Field>
        <Field label="Top P" hint="Суммарная вероятность."><input type="number" step={.05} min={.1} max={1} value={profile.top_p??.85} onChange={e=>update({top_p:Number(e.target.value)})}/></Field>
        <Field label="Top K" hint="Число вариантов."><input type="number" min={1} max={100} value={profile.top_k??50} onChange={e=>update({top_k:Number(e.target.value)})}/></Field>
        <Field label="Штраф за повторы"><input type="number" step={.5} min={1} max={12} value={profile.repetition_penalty??5} onChange={e=>update({repetition_penalty:Number(e.target.value)})}/></Field>
        {profile.pcm_stream&&<Field label="Размер блока, токенов" hint="Начните с 12. При паузах увеличьте блок или выберите WAV."><input type="number" min={6} max={48} value={profile.stream_chunk_size??12} onChange={e=>update({stream_chunk_size:Number(e.target.value)})}/></Field>}
        <Field label="Seed для сравнения"><input type="number" min={0} max={2147483647} placeholder="Случайный" value={profile.seed??''} onChange={e=>update({seed:e.target.value===''?null:Number(e.target.value)})}/></Field>
      </div>
    </details>
  </Section>
}

type WizardProps=Common&Microphones&{base:VoiceProfile; phrases:string[]; onClose:()=>void}
export function VoiceWizard({speech,send,base,phrases,inputs=[],mic=null,meeting,onClose}:WizardProps){
  const active=speech.profiles.find(p=>p.id===speech.active)
  const owner=active?.engine==='xtts'&&active.url===ownerURL?active:null
  const [step,setStep]=useState(1)
  const [name,setName]=useState('')
  const [device,setDevice]=useState(mic)
  const [replacing,setReplacing]=useState('')
  const [remove,setRemove]=useState('')
  const [consent,setConsent]=useState(false)
  const [which,setWhich]=useState('')
  const [text,setText]=useState('Добрый день! Давайте уточним сроки и выберем удобное время для следующей встречи.')
  const [busy,setBusy]=useState(false)
  const recording=!!speech.recordingSample,seconds=speech.recordingSeconds||0
  const playing=['synthesizing','playing'].includes(speech.state)
  const ids=speech.sampleIds||[]
  const count=owner?ids.length:0
  const index=replacing&&ids.includes(replacing)?ids.indexOf(replacing):count
  const peak=Math.round(Math.sqrt(speech.samplePeak||0)*100)
  const online=speech.home?.state==='online'
  const selected=ids.includes(which)?which:ids[0]
  const duplicate=speech.profiles.some(p=>p.name.toLowerCase()===name.trim().toLowerCase())
  async function create(){
    setBusy(true)
    if(await send('speech:save',{...base,...tuning,name:name.trim(),engine:'xtts',url:ownerURL,model:'xtts-v2',pcm_stream:true}))setStep(2)
    setBusy(false)
  }
  async function start(){
    setBusy(true)
    if(await send('speech:recordStart',{consent,guided:true,device,...(replacing?{replace:replacing}:{})}))setReplacing('')
    setBusy(false)
  }
  const alert=<div role="status" className={'wizard-status '+(speech.state==='error'?'failed':'')}>
    <span>{recording?'Запись только с микрофона':speech.message}
      {step===3&&speech.synthesisSeconds!=null&&speech.state!=='error'&&
        ' · До первого звука '+speech.synthesisSeconds.toLocaleString('ru-RU')+' с'}</span>
    {playing&&<Button variant="danger" onClick={()=>void send('speech:stop')}><CircleStop size={16}/>Стоп</Button>}
  </div>
  return <section className="section-card wizard" aria-label="Мастер личного голоса">
    <header className="section-heading"><div><h2>Личный голос</h2><p>Шаг {step} из 3 · {['Профиль','Образцы','Сравнение'][step-1]}</p></div>
      <IconButton label="Закрыть мастер" disabled={recording||busy} onClick={onClose}><X size={17}/></IconButton></header>
    <div className="voice-steps">{['Профиль','Запись','Сравнение'].map((v,i)=><div key={v} className={step>i?'lit':''}><span>{step>i+1?<Check size={14}/>:i+1}</span>{v}</div>)}</div>
    {step===1&&<>
      <Field label="Название голосового профиля"><input value={name} onChange={e=>setName(e.target.value)} placeholder="Ваше имя" maxLength={80}/></Field>
      {duplicate&&<p className="hint">Профиль с таким названием уже существует. Выберите другое имя.</p>}
      <p className="voice-notice"><ShieldCheck size={20}/>Запишите 2–3 фразы по 6–10 секунд. WAV хранятся на этом ПК. Для синтеза текст и образцы передаются только на XTTS через SSH. При передаче голоса другим участникам сообщите, что речь синтезирована.</p>
      <div className="voice-actions">{owner&&<Button onClick={()=>setStep(2)}>Продолжить · {owner.name}</Button>}
        <Button variant="primary" disabled={busy||!name.trim()||duplicate||playing} onClick={()=>void create()}>Создать профиль<ChevronRight size={15}/></Button></div>
    </>}
    {step===2&&owner&&<>
      <div className="field"><span className="field-label">Микрофон · {owner.name}</span><Combo searchable label="Микрофон для записи голоса" disabled={recording} value={device==null?'':String(device)}
        options={[{id:'',label:'По умолчанию в Windows'},...inputs.map(d=>({id:String(d.id),label:d.name}))]} onChange={id=>setDevice(id===''?null:Number(id))}/></div>
      {(count<3||replacing||recording)&&<div className="phrase-box">
        <strong>{replacing?'Перезапись':'Пример'} {index+1} · 6–10 секунд</strong>
        <p>{phrases[index%phrases.length]}</p>
        <div className="voice-meter" role="meter" aria-label="Уровень микрофона" aria-valuenow={peak} aria-valuemax={100} aria-valuemin={0}><span style={{width:peak+'%'}}/></div>
        {recording?<div className="voice-actions"><strong className="failed">● {seconds} / 10 с</strong>
          <Button variant="danger" disabled={seconds<6} onClick={()=>void send('speech:recordStop')}><CircleStop size={15}/>Сохранить запись</Button>
          <Button onClick={()=>void send('speech:recordCancel')}>Отмена</Button></div>:<>
          <div className="setting-row"><span>Это мой голос, разрешаю использовать его для синтеза.</span>
            <Toggle checked={consent} label="Согласие на использование своего голоса" onChange={setConsent}/></div>
          <div className="voice-actions"><Button variant="primary" disabled={!consent||playing||busy||meeting} onClick={()=>void start()}><Mic size={16}/>Записать фразу</Button>
          {replacing&&<Button onClick={()=>setReplacing('')}>Отмена замены</Button>}
          <span className="hint">{meeting?'Сначала остановите запись встречи.':'Автостоп через 10 секунд.'}</span></div></>}
      </div>}
      {alert}
      <ul className="voice-samples">{ids.map((id,i)=><li key={id}><span>Образец {i+1} · {speech.sampleInfo?.find(s=>s.id===id)?.seconds??'—'} с</span><div className="voice-actions">
        <IconButton label={`Слушать образец ${i+1}`} disabled={playing||recording||meeting} onClick={()=>void send('speech:samplePlay',{id})}><Play size={16}/></IconButton>
        <IconButton label={`Перезаписать образец ${i+1}`} disabled={playing||recording} onClick={()=>setReplacing(id)}><RotateCcw size={16}/></IconButton>
        <IconButton label={`Удалить образец ${i+1}`} disabled={playing||recording} onClick={()=>setRemove(id)}><Trash2 size={16}/></IconButton></div></li>)}</ul>
      <div className="voice-actions"><Button variant="primary" disabled={count<2||recording||playing} onClick={()=>setStep(3)}>Сравнить голос<ChevronRight size={15}/></Button>
        <span className="hint" role="status">{count===0?'Запишите две разные фразы.':count===1?'Сохранена одна фраза. Нажмите «Записать фразу», чтобы добавить вторую.':'Сохранено образцов — '+count+'. Можно сравнить голос.'}</span></div>
    </>}
    {step===3&&owner&&<>
      <Field label="Текст для сравнения"><textarea rows={3} value={text} maxLength={8000} onChange={e=>setText(e.target.value)}/></Field>
      <Combo label="Исходный образец" value={selected||''} options={ids.map((id,i)=>({id,label:'Образец '+(i+1)}))} onChange={setWhich}/>
      <div className="voice-compare">
        <Button disabled={playing||!selected||meeting} onClick={()=>void send('speech:samplePlay',{id:selected})}><Headphones size={17}/>А · Моя запись</Button>
        <Button variant="primary" disabled={playing||!online||!text.trim()||meeting} onClick={()=>void send('speech:test',{text})}><AudioLines size={17}/>Б · Синтез XTTS</Button>
      </div>
      {!online&&<p className="hint">Подключите SSH вверху страницы. Для сравнения лучше использовать наушники.</p>}
      {alert}
      <div className="voice-actions"><Button disabled={playing} onClick={()=>setStep(2)}>К образцам</Button>
        <Button disabled={playing} onClick={onClose}><Volume2 size={16}/>Перейти к настройке звучания</Button></div>
    </>}
    {remove&&<Confirm title="Удалить образец?" confirm="Удалить" onCancel={()=>setRemove('')} onConfirm={()=>{void send('speech:sampleDelete',{id:remove});setReplacing('');setRemove('')}}>Копия этой записи будет удалена с ПК.</Confirm>}
  </section>
}
