import { useState } from 'react'
import { Play, Users } from 'lucide-react'
import { Button, Combo, Confirm, Field } from './components'

export function SpeakerBadge({name}:{name:string}){
  let hash=0
  for(const char of name)hash=(Math.imul(31,hash)+char.charCodeAt(0))>>>0
  return <span className="speaker-badge" data-color={hash%8}>{name}</span>
}

type Item={speaker:string; first:number; intervals:number; seconds?:number|null}
type Props={
  speakers:Item[]; filter:string; setFilter:(value:string)=>void; canPlay:boolean; disabled:boolean
  play:(at:number)=>void; rename:(source:string,target:string)=>Promise<boolean>; stamp:(n:number)=>string
  split:(source:string)=>void; undo?:()=>void
}
export function MeetingSpeakers({speakers,filter,setFilter,canPlay,disabled,play,rename,stamp,split,undo}:Props){
  const [from,setFrom]=useState(''),[name,setName]=useState(''),[group,setGroup]=useState('')
  const [approve,setApprove]=useState('')
  const options=speakers.map(s=>({id:s.speaker,label:s.speaker}))
  const selected=speakers.some(s=>s.speaker===from)?from:''
  if(!speakers.length)return null
  return <details className="processing-card speaker-list">
    <summary><Users size={16}/> Спикеры <span>{speakers.length}</span></summary>
    <div className="speaker-items">
      {speakers.map(item=><div key={item.speaker} className="speaker-item">
        <SpeakerBadge name={item.speaker}/>
        <small title="Сумма интервалов подписанных реплик, без двойного подсчёта">{item.seconds==null?'Без точных меток':stamp(item.seconds)}</small>
        <Button type="button" className="time-link" disabled={!canPlay} title={'К первому интервалу '+item.speaker}
          onClick={()=>play(item.first)}><Play size={12}/>{stamp(item.first)}</Button>
      </div>)}
    </div>
    <Field label="Показать реплики"><Combo label="Фильтр по спикеру" value={filter}
      options={[{id:'',label:'Все спикеры'},{id:'$unknown',label:'Спикер не определён'},...options]}
      onChange={setFilter}/></Field>
    <div className="form-grid">
      <Field label="Изменить подпись"><Combo label="Исходный спикер" value={selected}
        options={[{id:'',label:'Выберите спикера'},...options]} onChange={value=>{setFrom(value);setGroup('');setName('')}}/></Field>
      {selected&&<>
        <Field label="Новое имя"><input aria-label="Новое имя спикера" maxLength={120} value={name} onChange={e=>setName(e.target.value)}/></Field>
        <Field label="Объединить со спикером"><Combo label="Объединить со спикером" value={group}
          options={[{id:'',label:'Выберите получателя'},...options.filter(n=>n.id!==selected)]} onChange={setGroup}/></Field>
      </>}
    </div>
    {(selected||undo)&&<div className="rec-buttons">
      {selected&&<>
        <Button disabled={disabled||!name.trim()||name.trim()===selected} onClick={()=>setApprove(name.trim())}>Переименовать</Button>
        <Button disabled={disabled||!group} onClick={()=>setApprove(group)}>Объединить</Button>
        <Button disabled={disabled} onClick={()=>split(selected)}>Разделить</Button>
      </>}
      {undo&&<Button disabled={disabled} onClick={undo}>Отменить правку спикеров</Button>}
    </div>}
    {approve&&<Confirm title={options.some(o=>o.id===approve)?'Объединить спикеров?':'Изменить имя спикера?'}
      onCancel={()=>setApprove('')} confirm="Применить" variant="primary"
      onConfirm={()=>{const target=approve;setApprove('');void rename(selected,target).then(ok=>{if(ok){setFrom('');setName('');setGroup('');if(filter===selected)setFilter('')}})}}>
      <p>Подпись {selected} изменится на {approve} во всех её репликах. Исходная расшифровка сохранится. Протокол можно сформировать заново.</p>
    </Confirm>}
  </details>
}
