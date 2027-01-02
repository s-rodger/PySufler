import { EditorTabs, EditorTabList, EditorTab, EditorPanel } from './EditorTabs'
import { useEffect, useRef, useState } from 'react'
import { Network, RefreshCw, Server, ShieldCheck, Terminal, Trash2 } from 'lucide-react'
import { Button, Combo, Confirm, Dialog, Field, Section, Toggle } from './components'
import type { MCPConnection, Send, State } from './types'
import { ProviderTile } from './ProviderTile'

const scopes = [{id:'personal',label:'Личный'},{id:'work',label:'Рабочий'}]
const kinds = [{id:'http',label:'HTTP MCP'},{id:'stdio',label:'Локальный stdio'},{id:'hub',label:'Agent Hub'}]
const editable = (c: MCPConnection) => JSON.stringify([c.id,c.name,c.kind,c.url,c.command,c.args,c.workspace,c.enabled,c.scope])
const statusName = (value: string) => ({online:'Подключено',ready:'Готово',busy:'Проверяется…',checking:'Проверяется…',offline:'Недоступно',error:'Ошибка',blocked:'BLOCKED',unknown:'Не проверено',disconnected:'Не подключено',disabled:'Выключено'}[value] || value)

export function Integrations({state, send}: {state: State; send: Send}) {
  const [draft, setDraft] = useState<MCPConnection | null>(null), [args, setArgs] = useState('[]')
  const [catalog, setCatalog] = useState(false)
  const [pending, setPending] = useState(false), [error, setError] = useState('')
  const [confirm, setConfirm] = useState<{title: string; message?: string; run: () => void} | null>(null)
  const [tool, setTool] = useState(''), [argumentsText, setArgumentsText] = useState('{}')
  const data = state.integrations
  const refreshed = data?.connections.find(c => c.id === draft?.id)
  const previous = useRef<MCPConnection | undefined>(undefined)
  useEffect(() => {
    const old = previous.current
    if (refreshed && old && draft?.id === refreshed.id && old.id === refreshed.id &&
        editable(draft) === editable(old) && args === JSON.stringify(old.args || [])) {
      setDraft(structuredClone(refreshed)); setArgs(JSON.stringify(refreshed.args || []))
    }
    previous.current = refreshed
  }, [refreshed])
  if (!data) return <div className="settings-content"><Section title="MCP и Agent Hub"><p className="hint">Интеграции недоступны в текущей версии backend.</p></Section></div>
  const scope = state.profiles.find(p => p.id === state.activeProfile)?.scope || 'personal'
  const connections = data.connections.filter(c => c.scope === scope)
  const original = connections.find(c => c.id === draft?.id)
  const config = (value?: MCPConnection) => value && [value.id,value.name,value.kind,value.url,value.command,value.workspace,value.enabled,value.scope]
  const dirty = !!draft && (JSON.stringify(config(draft)) !== JSON.stringify(config(original)) || args !== JSON.stringify(original?.args || []))
  const active = original || draft
  const patch = (value: Partial<MCPConnection>) => setDraft(previous => previous && {...previous, ...value})
  const edit = (connection: MCPConnection | null) => {
    const run = () => {setDraft(connection ? structuredClone(connection) : null); setArgs(JSON.stringify(connection?.args || [])); setError(''); setConfirm(null)}
    if (dirty) setConfirm({title:'Отменить изменения подключения?',run}); else run()
  }
  const perform = async (action: string, payload: object, close = false) => {
    setPending(true); setError('')
    try {if (await send(action, payload)) {if (close) setDraft(null)} else setError('Действие не выполнено. Проверьте состояние подключения и повторите.')}
    catch {setError('Нет ответа от сервиса интеграций.')}
    finally {setPending(false)}
  }
  const create = (kind:MCPConnection['kind']) => edit({id:'',name:'Новое подключение',kind,url:'',command:'',args:[],workspace:'',enabled:true,scope,hasKey:false,state:'unknown',tools:[]})
  const readTools = connections.filter(c => c.enabled).flatMap(c => c.tools.filter(t => t.enabled && t.readOnly).map(t => ({id:JSON.stringify([c.id,t.name]),label:`${c.name} · ${t.name}`,name:t.name})))
  const localConfirm = (connection: MCPConnection, run: () => void) => setConfirm({title:'Разрешить запуск локальной программы?',message:`stdio запускает настроенную программу на этом компьютере при проверке и вызове инструментов. Команда: ${connection.command} ${connection.args.join(' ')}. Разрешайте запуск только доверенной программы.`,run:() => {setConfirm(null); run()}})
  const save = () => {
    if (!draft || pending || draft.scope !== scope) return
    let parsed: unknown
    try {parsed = JSON.parse(args)} catch {setError('Аргументы команды должны быть JSON-массивом строк.'); return}
    if (!Array.isArray(parsed) || parsed.some(a => typeof a !== 'string')) {setError('Аргументы команды должны быть JSON-массивом строк.'); return}
    const {id,name,kind,url,command,workspace,enabled} = draft
    const run = () => void perform('mcp:save', {id,name,kind,url,command,args:parsed,workspace,enabled,scope}, true)
    if (kind === 'stdio' && enabled) localConfirm({...draft,args:parsed as string[]},run); else run()
  }
  const search = () => {
    const selected = readTools.find(t => t.id === tool)
    if (!selected || pending) return
    try {
      const value: unknown = JSON.parse(argumentsText)
      if (!value || Array.isArray(value) || typeof value !== 'object') {setError('Параметры инструмента должны быть JSON-объектом.'); return}
      const [connectionId,toolName] = JSON.parse(selected.id) as [string,string]
      const run = () => void perform('agent:search', {connectionId,tool:toolName,arguments:value})
      const connection = connections.find(c => c.id === connectionId)
      if (connection?.kind === 'stdio') localConfirm(connection,run); else run()
    } catch {setError('Параметры инструмента должны быть корректным JSON-объектом.')}
  }
  return <div className="settings-content integrations-page">
    <EditorTabs defaultValue="connections">
      <EditorTabList aria-label="Интеграции MCP">
        <EditorTab value="connections">Подключения</EditorTab>
        <EditorTab value="search">Ручной поиск</EditorTab>
        <EditorTab value="agent">Agent и журнал</EditorTab>
      </EditorTabList>
      <EditorPanel value="connections">
    {catalog&&<Dialog title="Добавить подключение MCP" onClose={()=>setCatalog(false)}><div className="modal-content provider-options">
    <div className="provider-grid">
      <ProviderTile icon={Server} title="HTTP MCP" detail="Сервер с адресом и защищёнными реквизитами" disabled={pending} onClick={()=>{setCatalog(false);create('http')}}/>
      <ProviderTile icon={Terminal} title="Локальный stdio" detail="Доверенная программа на этом компьютере" disabled={pending} onClick={()=>{setCatalog(false);create('stdio')}}/>
      <ProviderTile icon={Network} title="Agent Hub через MCP" detail="Инструменты настроенного пространства" disabled={pending} onClick={()=>{setCatalog(false);create('hub')}}/>
    </div>
    </div></Dialog>}
    <Section title="Подключения MCP" action={<Button variant="primary" disabled={pending} onClick={()=>setCatalog(true)}>Добавить подключение</Button>}>
      {!connections.length && <p className="hint">Подключений пока нет. Добавьте сервер и выберите доступные инструменты.</p>}
      <div className="stage3-tools">{connections.map(c => <article key={c.id}><div className="setting-row"><div><strong>{c.name}</strong><p>{kinds.find(k => k.id === c.kind)?.label} · {c.scope === 'work' ? 'Рабочий' : 'Личный'} · {c.enabled ? statusName(c.state) : 'Выключено'} · {c.tools.filter(t => t.enabled).length}/{c.tools.length} инструментов</p></div><Button disabled={pending} onClick={() => edit(c)}>Настроить {c.name}</Button></div>{c.error && <p role="alert" className="failed">{c.error}</p>}</article>)}</div>
      {draft && <form className="stage3-editor" onSubmit={e => {e.preventDefault(); save()}}><fieldset disabled={pending}><legend>{draft.id ? 'Настройки MCP' : 'Новое MCP-подключение'}</legend>
        <div className="form-grid"><Field label="Название подключения"><input required maxLength={80} value={draft.name} onChange={e => patch({name:e.target.value})}/></Field><Field label="Область подключения" hint="Определяется активным AI-профилем."><Combo label="Область подключения" disabled value={scope} options={scopes} onChange={() => {}}/></Field></div>
        <Field label="Тип подключения"><Combo label="Тип подключения" disabled={pending} value={draft.kind} options={kinds} onChange={kind => patch({kind:kind as MCPConnection['kind']})}/></Field>
        {draft.kind === 'stdio' ? <><p className="notice">Включённое stdio-подключение запускает настроенную локальную программу при проверке и вызове инструментов.</p><Field label="Команда stdio"><input required value={draft.command} onChange={e => patch({command:e.target.value})}/></Field><Field label="Аргументы команды (JSON-массив строк)"><textarea value={args} onChange={e => setArgs(e.target.value)}/></Field></> : <Field label={draft.kind === 'hub' ? 'Базовый URL workspace' : 'URL MCP'} hint={draft.kind === 'hub' ? 'Подключение через /mcp/pysufler относительно базового URL.' : 'Ключ вводится отдельно в нативном диалоге.'}><input type="url" required value={draft.url} onChange={e => patch({url:e.target.value})}/></Field>}
        {draft.kind === 'hub' && <><Field label="Метка workspace" hint="Название задаётся вручную для этого адреса."><input aria-label="Метка workspace" required value={draft.workspace} onChange={e => patch({workspace:e.target.value})}/></Field><p className="inline-note">Проверьте доступ настроенного пространства к MCP.</p></>}
        <div className="setting-row"><strong>Подключение включено</strong><Toggle label="Подключение включено" disabled={pending} checked={draft.enabled} onChange={enabled => patch({enabled})}/></div>
        <div className="stage3-actions"><Button variant="primary" type="submit" disabled={!dirty || !draft.name.trim()}>Сохранить подключение</Button><Button type="button" onClick={() => edit(null)}>Закрыть</Button>{draft.id && <Button type="button" variant="danger" onClick={() => setConfirm({title:'Удалить MCP-подключение?',run:() => {setConfirm(null); void perform('mcp:delete',{id:draft.id},true)}})}><Trash2 size={14}/>Удалить подключение</Button>}</div>
      </fieldset></form>}
      {draft?.id && active && <div className="stage3-editor"><div className="stage3-status"><ShieldCheck size={15}/><span>{active.hasKey ? 'Ключ сохранён в защищённом хранилище' : 'Ключ не задан'}</span><span>{statusName(active.state)}</span></div>
        <div className="stage3-actions"><Button disabled={pending || dirty} onClick={() => void perform('mcp:key',{id:draft.id})}>Настроить ключ</Button><Button disabled={pending || dirty || active.state === 'checking' || active.state === 'busy'} onClick={() => {const run = () => void perform('mcp:check',{id:draft.id}); if (active.kind === 'stdio') localConfirm(active,run); else run()}}><RefreshCw size={14}/>Проверить MCP</Button>{draft.kind === 'hub' && <Button disabled={pending || dirty} onClick={() => void perform('mcp:workspaces',{id:draft.id})}>Проверить настроенный workspace</Button>}</div>
        {dirty && <p className="hint">Сохраните изменения перед проверкой подключения и выбором инструментов.</p>}
        {draft.kind === 'hub' && active.workspaces?.map(w => <p className="hint" key={w.id}>Настроенный workspace: {w.name}</p>)}
        <h3>Инструменты</h3>{!active.tools.length && <p className="hint">Проверьте подключение, чтобы получить инструменты.</p>}
        <div className="stage3-tools">{active.tools.map(t => <article key={t.name}>
          <div className="setting-row"><div><strong>{t.name}</strong><p>{t.readOnly ? 'Только чтение' : 'Изменение данных · требуется подтверждение'}</p></div><Toggle label={`Инструмент ${t.name}`} checked={t.enabled} disabled={pending || dirty} onChange={enabled => void perform('mcp:select-tools',{id:active.id,tools:active.tools.map(item => ({name:item.name,enabled:item.name === t.name ? enabled : item.enabled}))})}/></div>
          {t.enabled && t.readOnly && <div className="setting-row mcp-auto-read">
            <span>Разрешить автопоиск</span>
            <Toggle label="Разрешить автопоиск" checked={t.autoRead ?? false} disabled={!active.enabled || pending || dirty}
              title="Включайте только для доверенных инструментов. Автоматический режим сможет вызывать инструмент без подтверждения для каждого ответа."
              onChange={enabled => void perform('mcp:auto-read',{id:active.id,tool:t.name,enabled})}/>
          </div>}
          <p>{t.description}</p><details><summary>Параметры инструмента</summary><pre>{JSON.stringify(t.inputSchema,null,2)}</pre></details>
        </article>)}</div>
      </div>}
    </Section>
    </EditorPanel>
    <EditorPanel value="search"><Section title="Ручной поиск по источникам">
      <p className="hint">Выберите разрешённый инструмент чтения и укажите параметры.</p>
      <Field label="Инструмент чтения"><Combo label="Инструмент чтения" disabled={pending || !readTools.length} value={tool} options={readTools} onChange={setTool}/></Field>
      {!readTools.length && <p className="hint">Включите подключение и разрешите хотя бы один инструмент чтения.</p>}
      <div className="stage3-editor"><Field label="Параметры поиска (JSON)"><textarea value={argumentsText} disabled={pending} onChange={e => setArgumentsText(e.target.value)}/></Field></div><Button disabled={pending || !readTools.some(t => t.id === tool)} onClick={search}>Выполнить поиск</Button><AgentContext state={state}/>
    </Section></EditorPanel>
    <EditorPanel value="agent">
    <Section title="Agent" description="Инструменты подключаются явно. Изменения требуют подтверждения.">
      <div className="setting-row"><div><strong>Использовать Agent</strong><p>Источники и этапы работы видны в помощнике.</p></div><Toggle label="Использовать Agent" checked={data.agentEnabled} disabled={pending} onChange={enabled => void perform('agent:toggle',{enabled})}/></div>
      <section className="editor-group"><h3>Журнал действий</h3>
        {data.journal?.length ? <ul>{[...data.journal].reverse().map((entry,i)=><li key={i}>
          {new Date(entry.time).toLocaleString()} · {entry.tool} · {
            ({submitted:'Отправлено', completed:'Выполнено', declined:'Отклонено', unknown:'Результат не подтверждён'} as Record<string,string>)[entry.state]
          }</li>)}</ul> : <p className="hint">Действий пока нет.</p>}
      </section>
    </Section>
    </EditorPanel></EditorTabs>
    {error && <p role="alert" className="failed">{error}</p>}
    {confirm && <Confirm title={confirm.title} onCancel={() => setConfirm(null)} onConfirm={confirm.run}><p>{confirm.message || 'Подтвердите изменение настроек интеграции.'}</p></Confirm>}
  </div>
}

export function AgentContext({state}: {state:State}) {
  const data = state.integrations
  if (!data) return null
  const events = data.events.filter(event=>state.generating||event.kind!=='stage').slice(-3)
  const steps = data.events.filter(event => event.kind === 'plan' || event.kind === 'step')
  const safeURL = (url?:string) => {try {const parsed = new URL(url || ''); return ['http:','https:'].includes(parsed.protocol) && !parsed.username && !parsed.password ? parsed.href : undefined} catch {return undefined}}
  return <div className="stage3-context" aria-label="Этапы Agent и источники"><div className="stage3-status" aria-live="polite"><b>Agent: {data.agentEnabled ? 'включён' : 'выключен'}</b>{events.filter(event=>event.kind!=='plan'&&event.kind!=='step').map((event,i) => <span key={event.id || i} className={event.state === 'error' || event.state === 'blocked' ? 'failed' : ''}>{[event.stage,event.state,event.message].filter(Boolean).join(' · ')}</span>)}</div>
    {!!steps.length&&<details open={state.generating&&state.ui.mode!=='compact'}><summary>План и этапы</summary>
      <ol>{steps.map((event,i)=><li key={i}>{event.message}</li>)}</ol>
    </details>}
    {!!data.sources.length && <details><summary>Источники инструментов · {data.sources.length}</summary><ul>{data.sources.map((source,i) => {const title = source.title || source.name || [source.connection,source.tool].filter(Boolean).join(' · ') || 'Источник'; return <li key={source.id || i}>{safeURL(source.url) ? <a href={safeURL(source.url)} target="_blank" rel="noreferrer">{title}</a> : <span>{title}</span>}</li>})}</ul></details>}
    {data.events.filter(event => event.result !== undefined).slice(-8).map((event,i) => <details key={event.id || i}><summary>Результат · {event.tool || 'Инструмент'}</summary><pre>{typeof event.result === 'string' ? event.result : JSON.stringify(event.result,null,2)}</pre></details>)}
  </div>
}

export function AgentConfirmation({state,send}: {state:State;send:Send}) {
  const [handled,setHandled] = useState<string[]>([]), [pending,setPending] = useState(false), [error,setError] = useState('')
  const request = state.integrations?.events.find(e => e.requestId && e.state === 'confirmation_required' && !handled.includes(e.requestId))
  if (!request?.requestId) return null
  const respond = async (approved:boolean) => {
    if (pending) return
    const requestId = request.requestId!
    setPending(true); setError('')
    try {if (await send('agent:confirm',{approved,requestId,digest:request.digest})) setHandled(previous => [...previous,requestId]); else setError('Подтверждение устарело или недоступно.')}
    catch {setError('Нет ответа от Agent.')}
    finally {setPending(false)}
  }
  return <Confirm title={request.readOnly ? 'Разрешить чтение инструментом?' : 'Подтвердить изменение данных?'} confirm={pending ? 'Отправка…' : request.readOnly ? 'Разрешить чтение' : 'Разрешить изменение'} onCancel={() => void respond(false)} onConfirm={() => void respond(true)}>
    <p><strong>{request.connection} · {request.tool}</strong></p>
    <p>{request.description||request.message}</p>
    <p>{request.readOnly?'Ожидается чтение указанного ресурса.':'Инструмент может изменить внешний ресурс. PySufler отправит один вызов с показанными параметрами.'}</p>
    {!!Object.keys(request.target??{}).length&&<p>Ресурс · {Object.values(request.target??{}).join(' · ')}</p>}
    <pre>{JSON.stringify(request.arguments || {},null,2)}</pre>
    {error && <p role="alert" className="failed">{error}</p>}
  </Confirm>
}
