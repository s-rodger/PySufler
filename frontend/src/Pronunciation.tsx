import { useEffect, useState, type CSSProperties } from 'react'
import { Download, Plus, Trash2, Upload, Volume2 } from 'lucide-react'
import { Button, Combo, Confirm, Field, IconButton, Section, Toggle } from './components'
import type { PronunciationRule, PronunciationSettings, Send, VoiceProfile } from './types'

const styles = [
  {id:'neutral',label:'Нейтральный'}, {id:'natural',label:'Естественный'},
  {id:'business',label:'Деловой'}, {id:'friendly',label:'Дружеский'},
  {id:'brief',label:'Краткий оперативный'},
]
const emptyRule:PronunciationRule={term:'',reading:'',context:'',stress:0,enabled:true}

export function Pronunciation({saved,profile,send,busy,canSpeak,work}: {
  saved:PronunciationSettings; profile:VoiceProfile; send:Send; busy:boolean; canSpeak:boolean; work?:boolean
}) {
  const [draft,setDraft]=useState(saved)
  const [text,setText]=useState('Встреча в 09:05. Проверьте API и замок на двери.')
  const [search,setSearch]=useState('')
  const [importing,setImporting]=useState(false)
  const [open,setOpen]=useState(false)
  const [pending,setPending]=useState(false)
  const savedState=JSON.stringify(saved)
  useEffect(()=>setDraft(JSON.parse(savedState) as PronunciationSettings),[savedState])
  const changed=JSON.stringify(draft)!==savedState
  const editable=!busy&&!pending
  const ready=draft.rules.every(r=>r.term.trim()&&(r.reading.trim()||r.stress>0))
  const patch=(delta:Partial<PronunciationSettings>)=>setDraft(p=>({...p,...delta}))
  const edit=(index:number,delta:Partial<PronunciationRule>)=>setDraft(p=>({
    ...p,rules:p.rules.map((r,i)=>i===index?{...r,...delta}:r)
  }))
  const run=async (action:string,data?:object)=>{
    setPending(true)
    try { return await send(action,data) }
    finally { setPending(false) }
  }
  return <Section title="Произношение" action={<Button aria-expanded={open} onClick={()=>setOpen(!open)}>{open?'Свернуть':'Настроить'}</Button>}>
    {open&&<>
      <div className="form-grid">
        <div className="setting-row"><span>Подготовка текста для озвучивания</span>
          <Toggle label="Подготовка текста для озвучивания" checked={draft.enabled} disabled={!editable} onChange={enabled=>patch({enabled})}/></div>
        <div className="setting-row"><span>«Ё» и ударения по встроенному словарю</span>
          <Toggle label="Контекстные ударения" checked={draft.accents} disabled={!editable} onChange={accents=>patch({accents})}/></div>
        <div className="setting-row"><span>Естественная речь</span>
          <Toggle label="Естественная речь" checked={!!draft.expressive} disabled={!editable}
            onChange={expressive=>patch({expressive})}/></div>
        {draft.expressive&&<Field label="Выразительность" hint="Интонация выбирается по фразе автоматически. Поддержка зависит от голосового движка.">
          <input aria-label="Выразительность" type="range" min={0} max={100} step={5}
            style={{'--range-progress':`${draft.expressive_strength??75}%`} as CSSProperties}
            value={draft.expressive_strength??75} disabled={!editable}
            onChange={e=>patch({expressive_strength:Number(e.target.value)})}/>
          <output>{draft.expressive_strength??75}%</output></Field>}
        {!work&&draft.accents&&<Field label="Локальный RUAccent" hint="Необязательно. Запустите отдельный сервис на этом ПК и укажите адрес /accent.">
          <input type="url" disabled={!editable} value={draft.ruaccent_url||''} onChange={e=>patch({ruaccent_url:e.target.value})}/></Field>}
        {profile.engine==='piper'&&<div className="setting-row"><span>Фонемы Piper</span>
          <Toggle label="Фонемы Piper" checked={draft.ipa} disabled={!editable} onChange={ipa=>patch({ipa})}/></div>}
        {profile.engine==='silero'&&<div className="setting-row"><span>Ударения в формате Silero</span>
          <Toggle label="Ударения в формате Silero" checked={!!draft.silero_marks} disabled={!editable}
            onChange={silero_marks=>patch({silero_marks})}/></div>}
        <div className="field"><span className="field-label">Стиль озвучивания</span>
          <Combo label="Стиль озвучивания" value={draft.style} options={styles} disabled={!editable} onChange={style=>patch({style})}/></div>
        <div className="field"><span className="field-label">Стиль текста для устных ответов</span>
          <Combo label="Стиль текста для устных ответов" value={draft.answer_style} options={styles} disabled={!editable} onChange={answer_style=>patch({answer_style})}/></div>
      </div>
      <section className="editor-group"><h3>Паузы и совместимость</h3>
        {draft.expressive&&<div className="setting-row"><span>JSON Schema у прямого OpenAI-compatible API</span>
          <Toggle label="JSON Schema у прямого OpenAI-compatible API" checked={!!draft.schema_compatible}
            disabled={!editable} onChange={schema_compatible=>patch({schema_compatible})}/></div>}
        <Field label="Паузы между частями фразы">
          <Combo label="Паузы между частями фразы" value={draft.pause_style||'preserve'} disabled={!editable}
            options={[{id:'preserve',label:'Пунктуация ответа'},{id:'deliberate',label:'Длиннее на точке с запятой'}]}
            onChange={value=>patch({pause_style:value==='deliberate'?'deliberate':'preserve'})}/>
        </Field>
        <p className="hint">Стиль задаёт слова и пунктуацию. Паузы зависят от движка.
          Включайте формат Silero только для сервера, который понимает знак ударения перед гласной.</p>
      </section>
      <div className="voice-actions pronunciation-tools">
        <Field label="Поиск по словарю"><input value={search} onChange={e=>setSearch(e.target.value)}/></Field>
        <Button disabled={!editable||draft.rules.length>=120} onClick={()=>{setSearch('');patch({rules:[...draft.rules,{...emptyRule}]})}}><Plus size={15}/>Добавить</Button>
        <Button disabled={!editable} onClick={()=>setImporting(true)}><Upload size={15}/>Импорт</Button>
        <Button disabled={!editable||changed} onClick={()=>void run('speech:pronunciationExport')}><Download size={15}/>Экспорт</Button>
      </div>
      {draft.rules.map((rule,index)=>(!search||[rule.term,rule.reading,rule.context].some(v=>v.toLowerCase().includes(search.toLowerCase())))&&
        <div className="pronunciation-rule" key={index}>
          <Field label="Слово или фраза"><input maxLength={96} disabled={!editable} value={rule.term} onChange={e=>edit(index,{term:e.target.value})}/></Field>
          <Field label="Вариант чтения"><input maxLength={160} disabled={!editable} value={rule.reading} onChange={e=>edit(index,{reading:e.target.value})}/></Field>
          <Field label="Фраза в контексте"><input maxLength={120} disabled={!editable} value={rule.context} onChange={e=>edit(index,{context:e.target.value})}/></Field>
          <Field label="Номер ударной гласной"><input type="number" min={0} max={96} disabled={!editable} value={rule.stress} onChange={e=>edit(index,{stress:Number(e.target.value)})}/></Field>
          <div className="voice-actions">
            <Toggle label={'Включить правило '+(rule.term||index+1)} checked={rule.enabled} disabled={!editable} onChange={enabled=>edit(index,{enabled})}/>
            <IconButton label="Прослушать слово с правилом" disabled={!editable||!ready||!canSpeak||!rule.term.trim()}
              onClick={()=>void run('speech:pronunciationCompare',{variant:'prepared',text:rule.term,profile,options:{
                ...draft,rules:draft.rules.map((entry,i)=>i===index?{...entry,context:''}:entry)
              }})}><Volume2 size={16}/></IconButton>
            <Button disabled={!editable||!rule.term.trim()} onClick={()=>setText(
              rule.context.toLowerCase().includes(rule.term.toLowerCase())?rule.context:
                [rule.context,rule.term].filter(Boolean).join(' ')
            )}>В пример A/B</Button>
            <IconButton label="Удалить правило" disabled={!editable} onClick={()=>patch({rules:draft.rules.filter((_,i)=>i!==index)})}><Trash2 size={16}/></IconButton>
          </div>
        </div>)}
      <Field label="Фраза для сравнения"><input value={text} maxLength={500} disabled={!editable} onChange={e=>setText(e.target.value)}/></Field>
      <div className="voice-actions pronunciation-tools">
        {['raw','prepared','both'].map((variant,i)=><Button key={variant} disabled={!editable||!ready||!canSpeak||!text.trim()}
          onClick={()=>void run('speech:pronunciationCompare',{variant,text,profile,options:draft})}>
          <Volume2 size={15}/>{['A · Исходный','B · С подготовкой','A → B'][i]}</Button>)}
        <Button variant="primary" disabled={!editable||!ready||!changed} onClick={()=>void run('speech:pronunciationSave',draft)}>Сохранить произношение</Button>
      </div>
      {importing&&<Confirm title="Заменить словарь текущего профиля?" confirm="Выбрать JSON" onCancel={()=>setImporting(false)}
        onConfirm={()=>{setImporting(false);void run('speech:pronunciationImport')}}>
        <p>Импорт заменит правила только в выбранном AI-профиле.</p>
      </Confirm>}
    </>}
  </Section>
}
