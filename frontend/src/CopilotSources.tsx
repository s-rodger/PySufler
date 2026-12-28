import { useState } from 'react'
import { Button, Confirm, Field, Toggle } from './components'
import type { CopilotSource, Send } from './types'

const states:Record<string,string>={ready:'Доступен',checking:'Проверяется',error:'Проверка не удалась',
  blocked:'Недоступен',disconnected:'Не проверен'}

export function CopilotSources({sources,busy,send}:{sources:CopilotSource[];busy:boolean;send:Send}) {
  const [picked,setPicked]=useState<string[]>([])
  const [grant,setGrant]=useState(false)
  const [resource,setResource]=useState('')
  const chosen=sources.flatMap(source=>source.tools).filter(tool=>tool.selected)
  const scoped=chosen.filter(tool=>tool.canGrant)
  const eligible=picked.filter(id=>scoped.some(tool=>tool.id===id))
  const hasGrant=chosen.some(tool=>tool.granted)
  return <div className="copilot-source-list">
    <div className="rec-buttons">
      <Button disabled={busy} onClick={()=>void send('copilot:check',{confirmed:true})}>Проверить источники</Button>
      {scoped.length>0&&<Button disabled={busy} onClick={()=>{setPicked([]);setResource('');setGrant(true)}}>Разрешить на встречу</Button>}
      {hasGrant&&<Button variant="danger" onClick={()=>void send('copilot:revoke')}>Отозвать разрешение</Button>}
    </div>
    {!sources.some(source=>source.tools.length)&&<small>Нет назначенных операций чтения. В «MCP и Agent Hub»
      добавьте разрешённое подключение Jira, Confluence или GitLab либо выполните сопряжение и обновите каталог.</small>}
    {sources.map((source,index)=><details key={source.name+index}>
      <summary>{source.name} · {states[source.state]||source.state}</summary>
      <small>Профиль {source.profile}{source.checked?' · проверка '+new Date(source.checked).toLocaleString('ru-RU'):''}</small>
      {source.reason&&<small>{source.reason}</small>}
      {source.tools.map(tool=><div className="setting-row" key={tool.id}>
        <span title={tool.name}>{tool.name}{tool.granted?' · разрешено на встречу':''}</span>
        <Toggle label={'Использовать '+tool.name} checked={tool.selected} disabled={busy}
          onChange={enabled=>void send('copilot:select',{ids:enabled?
            [...chosen.map(item=>item.id),tool.id]:chosen.filter(item=>item.id!==tool.id).map(item=>item.id)})}/>
      </div>)}
    </details>)}
    {grant&&<Confirm title="Разрешить чтение на текущую встречу?" variant="primary"
      onCancel={()=>setGrant(false)} onConfirm={async()=>{
        if(eligible.length&&resource.trim()&&await send('copilot:grant',{ids:eligible,resource:resource.trim(),confirmed:true}))setGrant(false)
      }}>
      <p>Выберите до трёх точных операций. Разрешение действует до новой встречи, смены профиля или двух часов. Поиск по произвольной фразе подтверждается отдельно.</p>
      <Field label="Ключ Jira, проект GitLab или ID страницы"><input value={resource}
        aria-label="Область разрешения" placeholder="Например, DEMO-42" maxLength={120} onChange={e=>setResource(e.target.value)}/></Field>
      {scoped.map(tool=><div key={tool.id} className="setting-row"><span>{tool.name}</span>
        <Toggle label={'Разрешить '+tool.name} checked={picked.includes(tool.id)}
          disabled={picked.length>=3&&!picked.includes(tool.id)}
          onChange={enabled=>setPicked(previous=>enabled?[...previous,tool.id]:previous.filter(id=>id!==tool.id))}/></div>)}
    </Confirm>}
  </div>
}
