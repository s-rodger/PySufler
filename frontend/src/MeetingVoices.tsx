import { useState } from 'react'
import { AudioLines, Trash2 } from 'lucide-react'
import { Button, Combo, Confirm, Field, IconButton } from './components'
import type { Library, Send } from './types'

type Props={library:Library; names:string[]; action:(what:string,data?:object)=>ReturnType<Send>}
type Consent={title:string; text:string; button:string; submit:()=>void; destructive?:boolean}

export function MeetingVoices({library,names,action}:Props){
  const [name,setName]=useState(''),[source,setSource]=useState('')
  const [confirm,setConfirm]=useState<Consent|null>(null)
  const profiles=library.speakerVoices||[], candidate=library.voiceSuggestion
  const busy=!!library.busy, ready=library.processing?.runtime&&library.processing.modelStatus?.embedding==='selected'
  return <details className="processing-card speaker-voices">
    <summary><AudioLines size={16}/> Голосовые профили участников <span>{profiles.length}</span></summary>
    <p>Экспериментальная локальная идентификация. Для предложения имени нужны два чистых образца участника. Сохраняются только защищённые голосовые шаблоны.</p>
    {!ready&&<p role="status">Для сравнения выберите модель эмбеддингов Sherpa-ONNX в движках встречи.</p>}
    <div className="form-grid">
      <Field label="Имя для голосового профиля"><input maxLength={120} value={name} onChange={e=>setName(e.target.value)}/></Field>
      <Field label="Голос для сравнения"><Combo label="Спикер для сравнения" value={source}
        options={[{id:'',label:'Выберите спикера'},...names.map(id=>({id,label:id}))]} onChange={setSource}/></Field>
    </div>
    <div className="rec-buttons">
      <Button disabled={busy||!ready||!name.trim()} onClick={()=>setConfirm({title:'Участник дал согласие на добавление образца?',
        text:'Подтвердите явное согласие участника на локальное создание и хранение шаблона. Выберите добровольно предоставленный WAV длительностью 3–30 секунд.',
        button:'Согласие получено · выбрать WAV',submit:()=>void action('voiceEnroll',{name,confirmed:true})})}>Добавить WAV</Button>
      <Button disabled={busy||!ready||!names.includes(source)||!profiles.length} onClick={()=>setConfirm({title:'Сравнить голос локально?',
        text:'Используйте распознавание личности только с согласия участника. Будет обработана реплика выбранного спикера.',
        button:'Согласие получено · сравнить',submit:()=>void action('voiceMatch',{source,confirmed:true})})}>Предложить имя</Button>
    </div>
    {!!profiles.length&&<ul className="speaker-profile-list">{profiles.map(profile=><li key={profile.id}>
      <div><strong>{profile.name}</strong><small>Образцов: {profile.samples}</small></div>
      <IconButton label={'Удалить голосовой профиль '+profile.name} disabled={busy} onClick={()=>setConfirm({
        title:'Удалить голосовой профиль?',text:profile.name+' · Защищённые шаблоны будут удалены из этой библиотеки. Ранее изменённые подписи реплик сохранятся.',
        button:'Удалить шаблоны',destructive:true,submit:()=>void action('voiceRemove',{voiceId:profile.id,confirmed:true})})}><Trash2 size={16}/></IconButton>
    </li>)}</ul>}
    {candidate&&<div className="dictionary-proposal">
      <strong>{candidate.source} · возможное имя {candidate.name}</strong>
      <p>Сходство {candidate.similarity.toLocaleString('ru-RU')}. Прослушайте реплики и подтвердите имя только после проверки.</p>
      <div className="rec-buttons">
        <Button disabled={busy} onClick={()=>void action('voiceApply',{voiceId:candidate.id,confirmed:true})}>Подтвердить имя</Button>
        <Button disabled={busy} onClick={()=>void action('voiceDismiss')}>Оставить текущую подпись</Button>
      </div>
    </div>}
    {confirm&&<Confirm title={confirm.title} confirm={confirm.button} variant={confirm.destructive?'danger':'primary'}
      onCancel={()=>setConfirm(null)} onConfirm={()=>{setConfirm(null);confirm.submit()}}><p>{confirm.text}</p></Confirm>}
  </details>
}
