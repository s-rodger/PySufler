import { useEffect, useState } from 'react'
import { Button, Confirm, Field, Section, Toggle } from './components'
import type { Send, UpdateState } from './types'

export function Updates({state, send}: {state: UpdateState; send: Send}) {
  const [repo, setRepo] = useState(state.repo)
  const [key, setKey] = useState(state.key)
  const [channel, setChannel] = useState(state.channel||'stable')
  const [automatic, setAutomatic] = useState(state.automatic??true)
  const [autoDownload, setAutoDownload] = useState(!!state.autoDownload)
  const [interval, setIntervalValue] = useState(state.interval??30)
  const [stage, confirmStage] = useState(false)
  useEffect(() => {
    setRepo(state.repo); setKey(state.key); setChannel(state.channel||'stable')
    setAutomatic(state.automatic??true); setIntervalValue(state.interval??30); setAutoDownload(!!state.autoDownload)
  }, [state.repo, state.key, state.channel, state.automatic, state.interval, state.autoDownload])
  const changed = repo.trim() !== state.repo || key.trim() !== state.key || channel !== (state.channel||'stable')
    || automatic !== (state.automatic??true) || interval !== (state.interval??30)
    || autoDownload !== !!state.autoDownload
  const validInterval = Number.isInteger(interval)&&interval>=5&&interval<=1440
  const busy = !!state.busy
  const transfer = state.transfer
  const throttled=!!state.retryAt&&state.retryAt*1000>Date.now()
  return <div id="update-center" tabIndex={-1}><Section title="Центр обновлений">
    {state.current&&<p className="hint">Запущенная версия · {state.current}</p>}
    <div className="form-grid">
      <Field label="Репозиторий GitHub"><input placeholder="владелец/репозиторий" value={repo} disabled={busy} onChange={e=>setRepo(e.target.value)}/></Field>
      <Field label="Доверенный открытый ключ Ed25519"><input maxLength={64} value={key} disabled={busy} onChange={e=>setKey(e.target.value)}/></Field>
      <Field label="Канал обновлений"><select value={channel} disabled={busy} onChange={e=>setChannel(e.target.value as 'stable'|'preview')}>
        <option value="stable">Stable</option><option value="preview">Preview</option></select></Field>
      <Field label="Интервал проверки, мин"><input type="number" min={5} max={1440} step={1} value={interval}
        disabled={busy||!automatic} onChange={e=>setIntervalValue(Number(e.target.value))}/></Field>
    </div>
    <div className="setting-row"><span>Проверять при запуске и в фоне</span><Toggle label="Автоматическая проверка обновлений"
      checked={automatic} disabled={busy} onChange={setAutomatic}/></div>
    <div className="setting-row"><div><strong>Скачивать пакеты в фоне</strong><p>Подготовка и запуск требуют подтверждения.</p></div>
      <Toggle label="Автоматическое скачивание" checked={autoDownload} disabled={busy||!automatic} onChange={setAutoDownload}/></div>
    <div className="voice-actions">
      <Button disabled={busy||!changed||!validInterval} onClick={()=>void send('update:save',{repo:repo.trim(),key:key.trim(),channel,automatic,interval,autoDownload})}>Сохранить</Button>
      <Button disabled={busy||changed||!state.repo} onClick={()=>void send('update:token')}>{state.hasToken?'Изменить токен':'Ввести токен'}</Button>
      <Button disabled={busy} onClick={()=>void send(state.local?'update:github':'update:local')}>{state.local?'Использовать GitHub':'Выбрать локальный каталог'}</Button>
      <Button disabled={busy||changed||!state.key||(!state.local&&!state.repo)} onClick={()=>void send('update:check')}>Проверить обновления</Button>
      {!!state.available&&!state.prepared&&<Button variant="primary" disabled={busy||changed||throttled} onClick={()=>confirmStage(true)}>
        {state.downloaded?'Подготовить':'Скачать'} {state.available}</Button>}
      {(state.busy==='stage'||state.busy==='download')&&<Button onClick={()=>void send('update:cancel')}>{state.busy==='download'?'Отменить загрузку':'Отменить подготовку'}</Button>}
    </div>
    <p role="status">{state.message}</p>
    {!!state.lastChecked&&<p className="hint">Последняя успешная проверка · {new Date(state.lastChecked*1000).toLocaleString('ru-RU')}</p>}
    {throttled&&<p className="hint">GitHub разрешит повтор после {new Date(state.retryAt!*1000).toLocaleString('ru-RU')}</p>}
    {transfer&&transfer.received!==null&&<div className="voice-actions" aria-label="Загрузка обновления">
      {transfer.total&&<progress value={transfer.received} max={transfer.total}/>}
      <span>{(transfer.received/1024/1024).toFixed(1)} МБ{transfer.total?' / '+(transfer.total/1024/1024).toFixed(1)+' МБ':''}
        {transfer.attempt>1?' · попытка '+transfer.attempt:''}</span>
    </div>}
    {transfer&&transfer.received===null&&<p className="hint">Проверяю пакет и сохраняю резервную копию.</p>}
    {!!state.notes&&<details open><summary>Изменения в {state.available}</summary><p style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{state.notes}</p></details>}
    {!!state.versions.length&&<details><summary>Сохранённые версии</summary>
      {state.versions.map(version=><div key={version} className="setting-row"><span>{version}</span>
        <Button disabled={busy} onClick={()=>void send('update:launch',{version})}>Запустить {version}</Button></div>)}</details>}
    {!!state.history.length&&<details><summary>История обновлений</summary>
      <ul>{state.history.map((entry,i)=><li key={i}>{new Date(entry.time).toLocaleString()} · {entry.version} · {entry.action==='staged'?'Сохранена':'Выбрана для запуска'}</li>)}</ul></details>}
    {stage&&<Confirm title="Подготовить обновление?" confirm="Подготовить" onCancel={()=>confirmStage(false)} onConfirm={()=>{
      confirmStage(false);void send('update:stage')
    }}><p>PySufler проверит SHA256, затем сохранит новую версию рядом с текущей и создаст локальную резервную копию. Запуск подтверждается отдельно.</p></Confirm>}
  </Section></div>
}
