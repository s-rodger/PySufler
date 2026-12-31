import { useState } from 'react'
import { ClipboardPaste, FileText, ListChecks, MessageSquare, Paperclip, Plus, Search, Trash2 } from 'lucide-react'
import { Button, Confirm, Dialog, IconButton } from './components'
import type { Send, State } from './types'

export function Workspace({state,send}: {state:State;send:Send}) {
  const [dialog,setDialog]=useState<'conversation'|'documents'|null>(null)
  const [query,setQuery]=useState('')
  const [documentQuery,setDocumentQuery]=useState('')
  const [vision,setVision]=useState(false)
  const [authorizePlan,setAuthorizePlan]=useState(false)
  const docs=state.documents
  const turns=state.conversation??[]
  const locked=state.generating||state.audio.recording||state.dialogue
  const preview=docs?.preview
  const browse=(index:number)=>void send('document:preview',{id:preview?.id,index})
  const close=()=>void send('document:previewClose')
  const open=(id:string,index=0)=>void send('document:preview',{id,index})
  const activeProfile=state.profiles.find(profile=>profile.id===state.activeProfile)
  const heading=turns.find(turn=>turn.speaker==='user')?.text.trim().slice(0,100)
  return <>
    <div className="stage3-actions workspace-actions">
      <IconButton label="Новый разговор" disabled={locked} onClick={()=>{setQuery('');void send('conversation:new')}}><Plus size={16}/></IconButton>
      <Button title={heading} onClick={()=>setDialog('conversation')}><MessageSquare size={15}/>Разговор{turns.length?' · '+turns.length:''}</Button>
      {docs&&<Button onClick={()=>setDialog('documents')}><Paperclip size={15}/>Документы{docs.items.length?' · '+docs.items.length:''}</Button>}
      <Button aria-pressed={!!state.workspacePlan} disabled={locked||state.answerSource!=='llm'||activeProfile?.provider==='hub'}
        onClick={()=>state.workspacePlan?void send('workspace:plan',{enabled:false}):setAuthorizePlan(true)}>
        <ListChecks size={15}/>{state.workspacePlan?'Многоэтапный режим включён':'Многоэтапный запрос'}
      </Button>
      {docs?.approved&&<small>Фрагменты разрешены для этой модели</small>}
    </div>
    {authorizePlan&&<Confirm title="Включить многоэтапные запросы?" onCancel={()=>setAuthorizePlan(false)} onConfirm={()=>{
      setAuthorizePlan(false);void send('workspace:plan',{enabled:true})
    }} confirm="Включить"><p>По явному запросу текущая модель получит подтверждённые фрагменты памяти или события сохранённого календаря этого профиля. Перед вызовом MCP будет показано подтверждение. Для вложений действует отдельное разрешение.</p></Confirm>}
    {dialog==='conversation'&&<Dialog title="Текущий разговор" onClose={()=>setDialog(null)}>
      <div className="modal-content">
        {heading&&<strong className="workspace-title">{heading}</strong>}
        <div className="search"><Search size={16}/><input aria-label="Поиск по текущему разговору" value={query} onChange={e=>setQuery(e.target.value)}/></div>
        <div className="workspace-list">
          {turns.map((turn,i)=>({...turn,i})).filter(t=>t.text.toLowerCase().includes(query.toLowerCase())).map(turn=>
            <article key={turn.i}><strong>{turn.speaker==='assistant'?'Помощник':turn.channel==='voice'?'Голосовой вопрос':'Вы'}</strong>
              <p>{turn.text}</p></article>)}
          {!turns.length&&<p className="hint">В текущем разговоре пока нет сообщений.</p>}
        </div>
      </div>
    </Dialog>}
    {dialog==='documents'&&docs&&<Dialog title="Документы разговора" onClose={()=>{setDialog(null);if(preview)close()}}>
      <div className="modal-content" onPaste={e=>{
        if(!locked&&!docs.busy&&[...e.clipboardData.items].some(item=>item.kind==='file')){
          e.preventDefault();void send('document:paste')
        }
      }}>
        <div className="voice-actions">
          <Button disabled={locked||docs.busy||docs.items.length>=5} onClick={()=>void send('document:add')}><Paperclip size={15}/>Добавить документы</Button>
          <Button disabled={locked||docs.busy||docs.items.length>=5} onClick={()=>void send('document:paste')}><ClipboardPaste size={15}/>Вставить файл или снимок</Button>
          {!!docs.items.length&&<Button disabled={locked||docs.busy||(!docs.approved&&
            (!['llm','auto'].includes(state.answerSource??'llm')||!docs.items.some(item=>item.selected!==false)))}
            onClick={()=>void send(docs.approved?'document:revoke':'document:allow',docs.approved||!vision?undefined:{vision:true})}>
            {docs.approved?'Отозвать передачу':'Разрешить фрагменты для AI'}
          </Button>}
        </div>
        <p className="hint" role="status">{docs.message||'Перетащите файл из Проводника или добавьте его кнопкой. Просмотр выполняется локально.'}</p>
        {docs.items.some(item=>item.image)&&<label className="workspace-check"><input type="checkbox" checked={docs.approved?!!docs.vision:vision}
          disabled={locked||docs.approved||!docs.visionAvailable} onChange={e=>setVision(e.target.checked)}/>Использовать выбранную vision-модель для изображений</label>}
        {!!docs.items.some(item=>item.count>0)&&<form className="workspace-search" onSubmit={e=>{e.preventDefault();void send('document:search',{query:documentQuery})}}>
          <input aria-label="Поиск внутри документов" placeholder="Поиск внутри документов" value={documentQuery} onChange={e=>{
            setDocumentQuery(e.target.value);if(!e.target.value)void send('document:search',{query:''})
          }}/><Button type="submit"><Search size={15}/>Найти</Button>
        </form>}
        {!!docs.matches?.length&&<div className="workspace-list workspace-matches">{docs.matches.map(row=>
          <button key={row.docId+'-'+row.index} type="button" className="time-link" onClick={()=>open(row.docId,row.index)}>{row.name} · {row.location}</button>
        )}</div>}
        <div className="workspace-list">
          {docs.items.map(item=><article key={item.id} className="document-card"><div className="setting-row"><div><strong>{item.name}</strong>
            <p>{[item.format,item.size!=null?(item.size/1024).toFixed(1)+' КБ':'',item.image?'Изображение':item.count+' фрагм.'].filter(Boolean).join(' · ')}
              {item.limited?' · достигнут предел извлечения':''}</p></div>
            <div className="voice-actions">
              <IconButton label={'Просмотреть '+item.name} onClick={()=>open(item.id)}><FileText size={16}/></IconButton>
              <IconButton label={'Убрать '+item.name} disabled={locked||docs.busy} onClick={()=>void send('document:remove',{id:item.id})}><Trash2 size={16}/></IconButton>
            </div></div>
            <DocumentScope key={item.id+':'+item.project+':'+item.selected} item={item} disabled={!!(locked||docs.busy)}
              approved={docs.approved} send={send}/>
          </article>)}
        </div>
        {preview&&<Preview preview={preview} browse={browse}/>}
      </div>
    </Dialog>}
    {preview&&dialog!=='documents'&&<Dialog title={preview.name} onClose={close}>
      <div className="modal-content"><Preview preview={preview} browse={browse}/></div>
    </Dialog>}
  </>
}

function DocumentScope({item,disabled,approved,send}: {
  item:NonNullable<State['documents']>['items'][number];disabled:boolean;approved:boolean;send:Send
}) {
  const [project,setProject]=useState(item.project??'')
  const [selected,setSelected]=useState(item.selected!==false)
  const dirty=project.trim()!==(item.project??'')||selected!==(item.selected!==false)
  return <form className="workspace-search document-scope" onSubmit={e=>{
    e.preventDefault();if(!disabled&&dirty)void send('document:configure',{id:item.id,project:project.trim(),selected})
  }}>
    <input aria-label={'Проект или тема: '+item.name} placeholder="Проект или тема" maxLength={120}
      value={project} disabled={disabled} onChange={e=>setProject(e.target.value)}/>
    <label className="workspace-check"><input type="checkbox" checked={selected} disabled={disabled}
      onChange={e=>setSelected(e.target.checked)}/>Учитывать</label>
    <Button type="submit" disabled={disabled||!dirty} title={approved?'Изменение потребует подтверждения передачи':''}>Применить</Button>
  </form>
}

function Preview({preview,browse}: {preview:NonNullable<NonNullable<State['documents']>['preview']>;browse:(index:number)=>void}) {
  return <section className="workspace-preview" aria-label="Исходный фрагмент документа">
    <div className="voice-actions">
      <strong>{preview.location} · {preview.index+1}/{preview.count}</strong>
      <Button disabled={!preview.index} onClick={()=>browse(preview.index-1)}>Назад</Button>
      <Button disabled={preview.index+1>=preview.count} onClick={()=>browse(preview.index+1)}>Далее</Button>
    </div>
    {preview.image?<img className="workspace-image" src={'data:image/jpeg;base64,'+preview.image} alt={preview.name}/>:<pre tabIndex={0}>{preview.text}</pre>}
  </section>
}
