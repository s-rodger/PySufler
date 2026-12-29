import { useEffect, useState } from 'react'
import { Button, Confirm, Field, Section } from './components'
import type { Send, UpdateState } from './types'

export function Updates({state, send}: {state: UpdateState; send: Send}) {
  const [repo, setRepo] = useState(state.repo)
  const [key, setKey] = useState(state.key)
  const [stage, confirmStage] = useState(false)
  useEffect(() => {setRepo(state.repo); setKey(state.key)}, [state.repo, state.key])
  const changed = repo.trim() !== state.repo || key.trim() !== state.key
  const busy = !!state.busy
  return <Section title="Центр обновлений">
    <div className="form-grid">
      <Field label="Репозиторий GitHub"><input placeholder="владелец/репозиторий" value={repo} disabled={busy} onChange={e=>setRepo(e.target.value)}/></Field>
      <Field label="Доверенный открытый ключ Ed25519"><input maxLength={64} value={key} disabled={busy} onChange={e=>setKey(e.target.value)}/></Field>
    </div>
    <div className="voice-actions">
      <Button disabled={busy||!changed} onClick={()=>void send('update:save',{repo:repo.trim(),key:key.trim()})}>Сохранить</Button>
      <Button disabled={busy||changed||!state.repo} onClick={()=>void send('update:token')}>{state.hasToken?'Изменить токен':'Ввести токен'}</Button>
      <Button disabled={busy} onClick={()=>void send(state.local?'update:github':'update:local')}>{state.local?'Использовать GitHub':'Выбрать локальный каталог'}</Button>
      <Button disabled={busy||changed||!state.key||(!state.local&&!state.repo)} onClick={()=>void send('update:check')}>Проверить обновления</Button>
      {!!state.available&&<Button variant="primary" disabled={busy||changed} onClick={()=>confirmStage(true)}>Скачать {state.available}</Button>}
    </div>
    <p role="status">{state.message}</p>
    {!!state.versions.length&&<details><summary>Сохранённые версии</summary>
      {state.versions.map(version=><div key={version} className="setting-row"><span>{version}</span>
        <Button disabled={busy} onClick={()=>void send('update:launch',{version})}>Запустить {version}</Button></div>)}</details>}
    {!!state.history.length&&<details><summary>История обновлений</summary>
      <ul>{state.history.map((entry,i)=><li key={i}>{new Date(entry.time).toLocaleString()} · {entry.version} · {entry.action==='staged'?'Сохранена':'Выбрана для запуска'}</li>)}</ul></details>}
    {stage&&<Confirm title="Скачать и сохранить обновление?" confirm="Скачать" onCancel={()=>confirmStage(false)} onConfirm={()=>{
      confirmStage(false);void send('update:stage')
    }}><p>PySufler проверит подпись и SHA256, затем сохранит новую версию рядом с текущей и создаст локальную резервную копию.</p></Confirm>}
  </Section>
}
