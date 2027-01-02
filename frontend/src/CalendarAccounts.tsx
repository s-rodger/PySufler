import { useState } from 'react'
import { CalendarDays, Cloud, Globe, Mail, RefreshCw, Rss, Server, X } from 'lucide-react'
import { Button, Combo, Dialog, Field } from './components'
import type { CalendarSyncView, Send } from './types'
import { ProviderTile } from './ProviderTile'

const providers = [
  {id:'microsoft',label:'Outlook / Microsoft 365',icon:Mail,detail:'Календарь Exchange Online через Microsoft Graph',status:'Требуется доступ'},
  {id:'google',label:'Google Calendar',icon:CalendarDays,detail:'Вход через браузер и разрешение на чтение',status:'Требуется доступ'},
  {id:'nextcloud',label:'Nextcloud',icon:Cloud,detail:'Подключение по CalDAV'},
  {id:'icloud',label:'Apple iCloud',icon:Cloud,detail:'Подключение через CalDAV при совместимости',status:'Не проверено'},
  {id:'yandex',label:'Яндекс Календарь',icon:Globe,detail:'Подключение через CalDAV при совместимости',status:'Не проверено'},
  {id:'caldav',label:'Универсальный CalDAV',icon:Server,detail:'Календарь по адресу сервера'},
  {id:'ics',label:'Подписка ICS',icon:Rss,detail:'Обновляемая подписка по защищённому URL'},
] as const
type Provider = typeof providers[number]['id']
const date = (value:string)=>new Date(value).toLocaleString('ru-RU',{dateStyle:'short',timeStyle:'short'})
const intervals = [15,30,60,120,360,1440].map(value=>({id:String(value),label:value===1440?'24 часа':value>=60?value/60+' ч':value+' мин'}))
const empty = {name:'',url:'',user:'',clientId:''}
type Prompt = {title:string;body:string;action:string;run:()=>void;destructive?:boolean}

export function CalendarAccounts({view,send,confirm,startCatalog=false}:{view:CalendarSyncView;send:Send;confirm:(value:Prompt)=>void;startCatalog?:boolean}){
  const [catalog,setCatalog]=useState(startCatalog&&view.available&&!view.busy&&view.accounts.length<8)
  const [provider,setProvider]=useState<Provider|null>(null)
  const [form,setForm]=useState(empty)
  const [withClientSecret,setWithClientSecret]=useState(false)
  const cloud=provider==='google'||provider==='microsoft'
  const experimental=provider==='icloud'||provider==='yandex'
  const dav=provider==='caldav'||provider==='nextcloud'||experimental
  const locked=!!view.busy
  const value=(key:keyof typeof empty,value:string)=>setForm(previous=>({...previous,[key]:value}))
  const sendSync=(action:string,data?:object)=>send('library:calendarSync'+action,data)
  const close=()=>{setForm(empty);setWithClientSecret(false);setProvider(null)}
  const submit=async(e:React.FormEvent)=>{
    e.preventDefault()
    if(provider&&await sendSync('Add',{...form,provider:experimental?'caldav':provider,withClientSecret}))close()
  }
  return <section className="calendar-accounts">
    <Button variant="primary" disabled={locked||!view.available||view.accounts.length>=8} onClick={()=>setCatalog(true)}>Добавить подключение</Button>
    {catalog&&<Dialog title="Подключить календарь" onClose={()=>setCatalog(false)}>
      <div className="modal-content provider-options">
        <p>PySufler получает события с разрешением на чтение.</p>
    <div className="provider-grid" aria-label="Провайдеры календаря">
      {providers.map(item=><ProviderTile key={item.id} icon={item.icon} title={item.label} detail={item.detail}
        status={'status' in item?item.status:undefined} disabled={locked||!view.available||view.accounts.length>=8}
        onClick={()=>{setCatalog(false);setForm({...empty,name:item.label});setWithClientSecret(false);setProvider(item.id)}}/>)}
    </div>
      </div>
    </Dialog>}
    {!view.available&&<p className="hint" role="status">Синхронизация недоступна для активного профиля.</p>}
    <h2 className="surface-subheading">Подключённые календари</h2>
    {!view.accounts.length&&<p className="hint">Подключений пока нет. Можно также импортировать файл ICS в разделе «Совещания».</p>}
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
            {account.authorized&&account.error&&['google','microsoft'].includes(account.provider)&&
              <Button disabled={locked} onClick={()=>confirm({
                title:'Повторить вход в календарь?',body:'PySufler откроет страницу входа провайдера.',
                action:'Открыть браузер',run:()=>void sendSync('Authorize',{id:account.id,confirmed:true})
              })}>Повторить вход</Button>}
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
    {provider&&<Dialog title={'Подключить '+providers.find(item=>item.id===provider)?.label} onClose={close}>
      <form className="modal-content calendar-wizard" onSubmit={submit}>
      {provider==='microsoft'&&<p className="hint">Для рабочего ящика Exchange Online используйте зарегистрированное приложение и разрешение вашей организации. Локальный Exchange и профиль Outlook на ПК не подключаются через этот мастер. Если организация разрешает экспорт, импортируйте файл ICS.</p>}
      {experimental&&<p className="hint">Отдельный адаптер не проверен. Мастер использует универсальный CalDAV и требует адрес и реквизиты, разрешённые провайдером.</p>}
      <Field label="Название"><input aria-label="Название подключения" value={form.name} required maxLength={100}
        onChange={e=>value('name',e.target.value)}/></Field>
      {dav&&<Field label="Адрес CalDAV" hint={provider==='nextcloud'?'Используйте DAV-адрес из настроек календаря Nextcloud.':undefined}>
        <input aria-label="Адрес CalDAV" type="url" required maxLength={4000}
          autoComplete="off" value={form.url} onChange={e=>value('url',e.target.value)}/></Field>}
      {dav&&<Field label="Имя пользователя"><input aria-label="Имя пользователя" required autoComplete="off" value={form.user}
        onChange={e=>value('user',e.target.value)}/></Field>}
      {(dav||provider==='ics')&&<p className="hint">{dav?'Введите пароль приложения в защищённом окне.':
        'Вставьте URL подписки ICS в защищённом окне.'}</p>}
      {cloud&&<Field label="Client ID" hint="Укажите Client ID своего зарегистрированного настольного OAuth-приложения. Вход завершится в браузере.">
        <input aria-label="Client ID" autoComplete="off" required maxLength={250} value={form.clientId}
          onChange={e=>value('clientId',e.target.value)}/></Field>}
      {provider==='google'&&<label><input type="checkbox" checked={withClientSecret}
        onChange={e=>setWithClientSecret(e.target.checked)}/> Запросить Client secret</label>}
      <div className="rec-buttons"><Button variant="primary" type="submit" disabled={locked}>{dav||provider==='ics'||withClientSecret?'Продолжить':'Сохранить'}</Button>
        <Button type="button" onClick={close}><X size={14}/>Отмена</Button></div>
    </form></Dialog>}
  </section>
}
