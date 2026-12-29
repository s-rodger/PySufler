import { useState } from 'react'
import { FileText, MessageSquare, Paperclip, Plus, Search, Trash2 } from 'lucide-react'
import { Button, Dialog, IconButton } from './components'
import type { Send, State } from './types'

export function Workspace({state,send}: {state:State;send:Send}) {
  const [dialog,setDialog]=useState<'conversation'|'documents'|null>(null)
  const [query,setQuery]=useState('')
  const docs=state.documents
  const turns=state.conversation??[]
  const locked=state.generating||state.audio.recording||state.dialogue
  const preview=docs?.preview
  const browse=(index:number)=>void send('document:preview',{id:preview?.id,index})
  const close=()=>void send('document:previewClose')
  return <>
    <div className="stage3-actions workspace-actions">
      <IconButton label="Новый разговор" disabled={locked} onClick={()=>{setQuery('');void send('conversation:new')}}><Plus size={16}/></IconButton>
      <Button onClick={()=>setDialog('conversation')}><MessageSquare size={15}/>Разговор{turns.length?' · '+turns.length:''}</Button>
      {docs&&<Button onClick={()=>setDialog('documents')}><Paperclip size={15}/>Документы{docs.items.length?' · '+docs.items.length:''}</Button>}
      {docs?.approved&&<small>Фрагменты разрешены для этой модели</small>}
    </div>
    {dialog==='conversation'&&<Dialog title="Текущий разговор" onClose={()=>setDialog(null)}>
      <div className="modal-content">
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
      <div className="modal-content">
        <div className="voice-actions">
          <Button disabled={locked||docs.busy||docs.items.length>=5} onClick={()=>void send('document:add')}><Paperclip size={15}/>Добавить документы</Button>
          {!!docs.items.length&&<Button disabled={locked||docs.busy||(!docs.approved&&state.answerSource!=='llm')}
            onClick={()=>void send(docs.approved?'document:revoke':'document:allow')}>
            {docs.approved?'Отозвать передачу':'Разрешить фрагменты для AI'}
          </Button>}
        </div>
        <p className="hint" role="status">{docs.message||'До подтверждения файлы доступны только для локального просмотра.'}</p>
        <div className="workspace-list">
          {docs.items.map(item=><article key={item.id} className="setting-row"><div><strong>{item.name}</strong>
            <p>{item.count} фрагм.{item.limited?' · достигнут предел извлечения':''}</p></div>
            <div className="voice-actions">
              <IconButton label={'Просмотреть '+item.name} onClick={()=>void send('document:preview',{id:item.id})}><FileText size={16}/></IconButton>
              <IconButton label={'Убрать '+item.name} disabled={locked||docs.busy} onClick={()=>void send('document:remove',{id:item.id})}><Trash2 size={16}/></IconButton>
            </div></article>)}
        </div>
        {preview&&<Preview preview={preview} browse={browse}/>}
      </div>
    </Dialog>}
    {preview&&dialog!=='documents'&&<Dialog title={preview.name} onClose={close}>
      <div className="modal-content"><Preview preview={preview} browse={browse}/></div>
    </Dialog>}
  </>
}

function Preview({preview,browse}: {preview:NonNullable<NonNullable<State['documents']>['preview']>;browse:(index:number)=>void}) {
  return <section className="workspace-preview" aria-label="Исходный фрагмент документа">
    <div className="voice-actions">
      <strong>{preview.location} · {preview.index+1}/{preview.count}</strong>
      <Button disabled={!preview.index} onClick={()=>browse(preview.index-1)}>Назад</Button>
      <Button disabled={preview.index+1>=preview.count} onClick={()=>browse(preview.index+1)}>Далее</Button>
    </div>
    <pre tabIndex={0}>{preview.text}</pre>
  </section>
}
