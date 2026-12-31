import { Button, Section, Toggle } from './components'
import type { Send, UpdateState } from './types'

const mib = (bytes: number) => (bytes / (1024 * 1024)).toFixed(1)

export function Updates({state, send}: {state: UpdateState; send: Send}) {
  const busy = !!state.busy
  const transfer = state.transfer
  const throttled = !!state.retryAt && state.retryAt * 1000 > Date.now()
  const error = state.status === 'connection-error' || state.status === 'authenticity-error' || state.status === 'error'
  return <div id="update-center" tabIndex={-1}><Section title="Центр обновлений">
    <p className="hint">Текущая версия · {state.current}</p>
    <p role={error ? 'alert' : 'status'}>{state.message}</p>
    <div className="setting-row">
      <span>Проверять при запуске и в фоне</span>
      <Toggle label="Автоматическая проверка обновлений" checked={state.automatic} disabled={busy}
        onChange={automatic=>void send('update:save',{automatic})}/>
    </div>
    <div className="voice-actions">
      <Button disabled={busy||throttled} onClick={()=>void send('update:check')}>Проверить обновления</Button>
      {!!state.available && <Button variant="primary" disabled={busy||(!state.prepared&&throttled)}
        onClick={()=>void (state.prepared ? send('update:launch',{version:state.available}) : send('update:stage'))}>
        {state.prepared ? 'Установить' : 'Скачать'} {state.available}
      </Button>}
      {state.busy === 'stage' && <Button onClick={()=>void send('update:cancel')}>Отменить</Button>}
    </div>
    {state.status === 'downloading' && transfer && transfer.received !== null && <div className="voice-actions">
      {transfer.total ? <progress aria-label="Загрузка обновления" value={transfer.received} max={transfer.total}/>
        : <progress aria-label="Загрузка обновления"/>}
      <span>{mib(transfer.received)} МБ{transfer.total ? ' / '+mib(transfer.total)+' МБ' : ''}
        {transfer.attempt > 1 ? ' · попытка '+transfer.attempt : ''}</span>
    </div>}
    {!!state.notes && !!state.available && <details>
      <summary>Что нового в {state.available}</summary>
      <p style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{state.notes}</p>
    </details>}
    {!!state.versions.length && <details>
      <summary>Откат к предыдущей версии</summary>
      {state.versions.map(version=><div key={version} className="setting-row"><span>{version}</span>
        <Button disabled={busy} onClick={()=>void send('update:launch',{version})}>Вернуться к {version}</Button></div>)}
    </details>}
  </Section></div>
}
