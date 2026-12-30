import { useState } from 'react'
import { CalendarPlus, RefreshCw, X } from 'lucide-react'
import { Button, Combo, Field } from './components'
import type { CalendarSyncView, Send } from './types'

const providers = [
  {id:'ics',label:'Подписка по URL ICS'},
  {id:'caldav',label:'CalDAV'},
  {id:'nextcloud',label:'Nextcloud (CalDAV)'},
  {id:'google',label:'Google Calendar'},
  {id:'microsoft',label:'Outlook / Microsoft 365'},
]
const date = (value:string)=>new Date(value).toLocaleString('ru-RU',{dateStyle:'short',timeStyle:'short'})
const intervals = [15,30,60,120,360,1440].map(value=>({id:String(value),label:value===1440?'24 часа':value>=60?value/60+' ч':value+' мин'}))
const empty = {name:'',url:'',user:'',password:'',clientId:'',clientSecret:''}
type Prompt = {title:string;body:string;action:string;run:()=>void;destructive?:boolean}

export function CalendarAccounts({view,send,confirm}:{view:CalendarSyncView;send:Send;confirm:(value:Prompt)=>void}){
  const [adding,setAdding]=useState(false)
  const [provider,setProvider]=useState('ics')
  const [form,setForm]=useState(empty)
  const cloud=provider==='google'||provider==='microsoft'
  const dav=provider==='caldav'||provider==='nextcloud'
  const locked=!!view.busy
  const value=(key:keyof typeof empty,value:string)=>setForm(previous=>({...previous,[key]:value}))
  const sendSync=(action:string,data?:object)=>send('library:calendarSync'+action,data)
  const close=()=>{setForm(empty);setAdding(false)}
  const submit=async(e:React.FormEvent)=>{
    e.preventDefault()
    if(await sendSync('Add',{...form,provider}))close()
  }
  return <details className="calendar-accounts">
    <summary>Подключения календаря{view.accounts.length>0&&' · '+view.accounts.length}</summary>
    <p className="hint">PySufler читает события и хранит последнюю успешную копию для работы без сети.</p>
    {view.error&&<p role="alert" className="calendar-connection-error">{view.error}</p>}
    {view.accounts.map(account=>{
      const current=view.busy===account.id
      return <section className="calendar-connection" key={account.id} aria-label={account.name}>
        <div className="calendar-connection-head">
          <div><strong>{account.name}</strong><small>{providers.find(p=>p.id===account.provider)?.label}</small></div>
          <div className="rec-buttons">
            {!account.authorized?<Button disabled={locked} onClick={()=>confirm({
              title:'Войти в календарь в браузере?',body:'Выберите учётную запись и разрешите PySufler чтение календаря.',
              action:'Открыть браузер',run:()=>void sendSync('Authorize',{id:account.id,confirmed:true})
            })}>Войти в браузере</Button>:
            <Button disabled={locked} onClick={()=>void sendSync('Refresh',{id:account.id})}><RefreshCw size={14}/>Обновить</Button>}
            {current&&<Button onClick={()=>void sendSync('Cancel')}>Отменить</Button>}
            <Button variant="ghost" disabled={locked} onClick={()=>confirm({
              title:'Удалить подключение?',body:'Локальная копия этого календаря и реквизиты подключения будут удалены. Записанные встречи сохранятся.',
              action:'Удалить',destructive:true,run:()=>void sendSync('Remove',{id:account.id,confirmed:true})
            })}>Удалить</Button>
          </div>
        </div>
        {current&&<small role="status">{view.stage==='authorize'?'Ожидаю входа в браузере':'Получаю события…'}</small>}
        <small>{account.success?'Успешное обновление · '+date(account.success):'Успешных обновлений пока нет'}
          {account.success&&' · Событий: '+account.count}</small>
        {account.error&&<small className="calendar-connection-error" role="status">{account.error}
          {account.success?' Доступна сохранённая копия.':''}</small>}
        {account.provider!=='ics'&&account.calendars.length>0&&<fieldset disabled={locked}>
          <legend>Календари для синхронизации</legend>
          {account.calendars.map(option=><label key={option.id}><input type="checkbox" checked={account.selected.includes(option.id)}
            onChange={e=>void sendSync('Settings',{id:account.id,selected:e.target.checked?
              [...account.selected,option.id]:account.selected.filter(id=>id!==option.id)})}/>{option.name}</label>)}
          {account.selected.length===0&&<small>Выберите хотя бы один календарь.</small>}
        </fieldset>}
        <div className="rec-buttons">
          <label><input type="checkbox" checked={account.auto} disabled={locked}
            onChange={e=>void sendSync('Settings',{id:account.id,auto:e.target.checked})}/> Автообновление</label>
          {account.auto&&<Combo label="Интервал автообновления" options={intervals} value={String(account.interval)}
            disabled={locked} onChange={id=>void sendSync('Settings',{id:account.id,interval:Number(id)})}/>}
        </div>
      </section>
    })}
    {!adding&&<Button disabled={locked||!view.available||view.accounts.length>=8}
      onClick={()=>setAdding(true)}><CalendarPlus size={15}/>Добавить подключение</Button>}
    {adding&&<form className="calendar-connection" onSubmit={submit}>
      <Field label="Тип подключения"><Combo label="Тип подключения" value={provider} options={providers}
        disabled={locked} onChange={id=>{setProvider(id);setForm(empty)}}/></Field>
      <Field label="Название"><input aria-label="Название подключения" value={form.name} required maxLength={100}
        onChange={e=>value('name',e.target.value)}/></Field>
      {!cloud&&<Field label={dav?'Адрес CalDAV':'URL подписки ICS'} hint={provider==='nextcloud'?'Используйте DAV-адрес из настроек календаря Nextcloud.':undefined}>
        <input aria-label={dav?'Адрес CalDAV':'URL подписки ICS'} type="url" required maxLength={4000}
          autoComplete="off" value={form.url} onChange={e=>value('url',e.target.value)}/></Field>}
      {dav&&<><Field label="Имя пользователя"><input aria-label="Имя пользователя" required autoComplete="off" value={form.user}
        onChange={e=>value('user',e.target.value)}/></Field>
        <Field label="Пароль приложения"><input aria-label="Пароль приложения" type="password" autoComplete="new-password" required value={form.password}
          onChange={e=>value('password',e.target.value)}/></Field></>}
      {cloud&&<Field label="Client ID" hint="Укажите Client ID своего зарегистрированного настольного OAuth-приложения. Вход завершится в браузере.">
        <input aria-label="Client ID" autoComplete="off" required maxLength={250} value={form.clientId}
          onChange={e=>value('clientId',e.target.value)}/></Field>}
      {provider==='google'&&<Field label="Client secret (если выдан Google)">
        <input aria-label="Client secret" type="password" autoComplete="new-password" maxLength={512} value={form.clientSecret}
          onChange={e=>value('clientSecret',e.target.value)}/></Field>}
      <div className="rec-buttons"><Button variant="primary" type="submit" disabled={locked}>Сохранить</Button>
        <Button type="button" onClick={close}><X size={14}/>Отмена</Button></div>
    </form>}
  </details>
}
