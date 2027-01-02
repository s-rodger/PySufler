import { EditorTabs, EditorTabList, EditorTab, EditorPanel } from './EditorTabs'
import { useEffect, useRef, useState } from 'react'
import { AudioLines, Download, Globe, Plus, Server, Trash2, Upload } from 'lucide-react'
import { Button, Combo, Confirm, Dialog, Field, Section, Toggle } from './components'
import type { LocalSTTModel, Send, State, STTProfile, STTSettings } from './types'
import { ServiceStatus } from './Status'
import { ProviderTile } from './ProviderTile'

const builtIn='tinyasr-en-ru-uk'
const names:Record<string,string>={ru:'Русский',en:'Английский',uk:'Украинский',es:'Испанский',it:'Итальянский',
  pt:'Португальский',fr:'Французский',de:'Немецкий'}
const languages=(model?:LocalSTTModel)=>(model?.languages||['ru','en','uk']).map(id=>({id,label:names[id]||id}))
const transferText:Record<string,string>={downloading:'Загружается',verifying:'Проверяются SHA256 и C API',
  cancelling:'Отменяется',installed:'Установлена',cancelled:'Загрузка отменена',error:'Ошибка загрузки',removed:'Удалена'}

export function STTProfiles({state, send}: {state: State; send: Send}) {
  const [draft, setDraft] = useState<STTProfile | null>(null)
  const [editorTab, setEditorTab] = useState('connection')
  const [modelsOpen,setModelsOpen]=useState(false)
  const [catalog,setCatalog]=useState(false)
  const [pending, setPending] = useState(false), [error, setError] = useState('')
  const [key, setKey] = useState<string|null>(null)
  const [confirm, setConfirm] = useState<{title: string; run: () => void} | null>(null)
  const [sample, setSample] = useState('')
  const [preview, setPreview] = useState<{raw:string; corrected:string; conflicts?:string[]}|null>(null)
  const request = useRef('')
  useEffect(() => {
    const result = state.sttDictionary
    if (!result || result.request !== request.current) return
    if (result.rules !== undefined) {
      setDraft(previous => previous && {...previous, settings:{...previous.settings,stt_corrections:result.rules}})
      setPreview(null)
    } else if (result.corrected !== undefined) setPreview({raw:result.raw??'',corrected:result.corrected,conflicts:result.conflicts})
  }, [state.sttDictionary])
  const data = state.sttProfiles
  if (!data) return null
  const profile = state.profiles.find(p => p.id === state.activeProfile)
  const scope = profile?.scope || 'personal'
  const idp = draft?.settings.stt_api_type === 'idp'
  const tiny = draft?.settings.stt_api_type === 'tinyasr'
  const local = draft?.settings.stt_api_type === 'tinyasr_local'
  const localLive = !!draft?.settings.stt_live_local
  const dictionary = local || localLive || (scope === 'personal' && (tiny || !!draft?.settings.stt_live_tiny_url))
  const activeSettings=data.profiles.find(p=>p.id===data.activeId)?.settings
  const models=data.models||[], transfer=data.transfer
  const transferring=!!transfer&&['downloading','verifying','cancelling'].includes(transfer.state)
  const selectedModel=models.find(m=>m.id===(draft?.settings.stt_local_model||builtIn))
  const installed=models.filter(m=>m.installed||m.id===selectedModel?.id)
  const modelOptions=installed.length?installed.map(m=>({id:m.id,label:m.id,description:m.bundled?'Встроенная':m.installed?'Установлена':'Отсутствует'})):
    [{id:builtIn,label:builtIn}]
  const localState=state.stt?.state==='checking'&&activeSettings?.stt_api_type==='tinyasr_local'?'Проверка модели':
    ({cold:'Модель доступна · загрузка по требованию',loading:'Модель загружается',health_ok:'Модель готова',unreachable:'Выбранная модель недоступна'} as Record<string,string>)[data.localStatus||'']
  const profiles = data.profiles.filter(p => p.scope === scope)
  const original = profiles.find(p => p.id === draft?.id)
  const dirty = !!draft && (key!==null || JSON.stringify(draft) !== JSON.stringify(original))
  const locked = pending || state.audio.recording || !!state.capture?.active
  const edit = (value: STTProfile | null) => {
    const run = () => {
      request.current=''; setPreview(null); setEditorTab('connection')
      setDraft(value ? structuredClone(value) : null); setKey(null); setError(''); setConfirm(null)
    }
    if (dirty) setConfirm({title: 'Отменить изменения STT-профиля?', run}); else run()
  }
  const create = (engine:STTSettings['stt_api_type'],name:string) => edit({id:'',name,scope,settings:{
    stt_api_type:engine, stt_local_threads:4, stt_local_model:builtIn,
    whisper_url: '', language: 'ru', stt_model: engine==='whisper'?'whisper-1':engine==='idp'?'':builtIn, stt_timeout: 120,
    live_chunk_seconds: state.config.live_chunk_seconds, live_transcription: state.config.live_transcription,
    chunk_seconds: state.config.chunk_seconds, stt_connect_timeout: 10,
    stt_processing_mode: state.config.live_transcription ? 'live' : 'final', stt_vad: null, stt_buffer_seconds: 120,
  }})
  const update = (settings: Partial<STTSettings>) => setDraft(draft && {...draft, settings: {...draft.settings, ...settings}})
  const perform = async (action: string, payload: object, close = false) => {
    setPending(true); setError('')
    try {if (await send(action, payload)) {if (close) {setDraft(null);setKey(null)}} else setError('Не удалось применить STT-профиль. Повторите действие.')}
    catch {setError('Нет ответа от сервиса STT.')}
    finally {setPending(false)}
  }
  const useDictionary = (action: 'Preview'|'Import'|'Export') => {
    request.current=crypto.randomUUID()
    setPreview(null)
    void perform('stt:dictionary'+action,{request:request.current,rules:draft?.settings.stt_corrections??'',text:sample})
  }
  return <div className="stt-workspace">
    <section className="surface-card engine-hero">
      <div className="surface-heading with-icon"><span className="surface-icon"><AudioLines size={23}/></span><div>
        <h2>{profiles.find(p=>p.id===data.activeId)?.name||'Активный движок'}</h2>
        <p>{activeSettings?.stt_api_type==='tinyasr_local'?'Встроенное распознавание без интернета':'Распознавание речи'}</p>
      </div></div>
    {activeSettings&&<p className="hint" role="status">{activeSettings.stt_api_type==='tinyasr_local'?
      `TinyASR Local · ${activeSettings.stt_local_model||builtIn} · аудио остаётся на устройстве · ${localState||'Не проверено'}`:
      activeSettings.stt_live_local?`Live на устройстве · ${activeSettings.stt_local_model||builtIn} · финальный проход через сеть · ${activeSettings.stt_model}`:
      `${activeSettings.stt_api_type==='tinyasr'?'TinyASR Remote':activeSettings.stt_api_type==='idp'?'STT по HTTPS':'Whisper / совместимый API'} · ${activeSettings.stt_model} · аудио передаётся серверу`}</p>}
    {!activeSettings&&<p role="status" className="hint">Движок не выбран. Для распознавания без интернета рекомендуется встроенный TinyASR Local.</p>}
    <ServiceStatus state={state} send={send} check/>
    <Field label="Активный STT-профиль"><Combo label="Активный STT-профиль" disabled={locked || !profiles.length} value={data.activeId} options={profiles.map(p => ({id: p.id, label: p.name, description: p.scope === 'work' ? 'Рабочий' : 'Личный'}))} onChange={id => {
      const run = () => {setConfirm(null); setDraft(null); void perform('stt:select', {id})}
      if (dirty) setConfirm({title: 'Отменить изменения и выбрать STT-профиль?', run}); else run()
    }}/></Field>
    </section>
    <div className="rec-buttons"><Button variant="primary" disabled={locked} onClick={()=>setCatalog(true)}><Plus size={16}/>Добавить подключение</Button></div>
    {catalog&&<Dialog title="Добавить подключение STT" onClose={()=>setCatalog(false)}><div className="modal-content provider-options">
    <div className="provider-grid">
      <ProviderTile icon={AudioLines} title="TinyASR Local" detail="Встроенная модель на устройстве" status="Встроен" tone="ready"
        disabled={locked} onClick={()=>{setCatalog(false);create('tinyasr_local','TinyASR Local')}}/>
      <ProviderTile icon={Server} title="Whisper" detail="Подключение к серверу распознавания" disabled={locked}
        onClick={()=>{setCatalog(false);create('whisper','Whisper')}}/>
      <ProviderTile icon={Globe} title={scope==='work'?'STT по HTTPS':'TinyASR Remote'} detail="Внешний сервис с заданным адресом"
        disabled={locked} onClick={()=>{setCatalog(false);create(scope==='work'?'idp':'tinyasr',scope==='work'?'STT по HTTPS':'TinyASR Remote')}}/>
    </div>
    </div></Dialog>}
    {!!models.length&&<div className="rec-buttons"><Button onClick={()=>setModelsOpen(true)}>Управление моделями</Button></div>}
    {modelsOpen&&<Dialog title="Локальные модели TinyASR" onClose={()=>setModelsOpen(false)}><div className="modal-content">
      {models.map(m=>{
        const job=transfer?.id===m.id?transfer:null
        const working=transferring&&!!job
        return <div key={m.id} className="stt-model-row">
          <div><strong>{m.id}</strong>
            <p className="hint" role={job?.state==='error'?'alert':undefined}>{m.bundled&&m.installed?'Встроенная':m.installed?'Установлена':'Доступна для загрузки'}
              {job&&!(m.installed&&job.state==='installed')&&` · ${transferText[job.state]} ${job.message||''}`}</p>
            <details><summary>Параметры модели</summary>
              <p className="hint">{languages(m).map(x=>x.label).join(', ')} · {(m.size/1048576).toFixed(1)} МиБ ·
                <a href={m.licenseUrl} target="_blank" rel="noreferrer"> {m.license}</a> · C API {m.abi} · {m.revision.slice(0,8)}</p>
            </details>
            {job?.state==='downloading'&&<progress aria-label={`Загрузка ${m.id}`} max={m.size} value={job.received||0}/>}
          </div>
          {!m.bundled&&(working?<Button disabled={job?.state==='cancelling'} onClick={()=>void perform('stt:modelCancel',{})}>Отменить загрузку</Button>:
            m.installed?<Button disabled={locked||transferring} onClick={()=>setConfirm({title:`Удалить ${m.id}?`,run:()=>{setConfirm(null);void perform('stt:modelRemove',{id:m.id})}})}>Удалить модель</Button>:
            <Button disabled={locked||transferring} onClick={()=>void perform('stt:modelDownload',{id:m.id})}>{job?.state==='error'||job?.state==='cancelled'?'Повторить загрузку':'Скачать модель'}</Button>)}
        </div>
      })}
    </div></Dialog>}
    {!profiles.length && <p className="hint">Профилей пока нет. Создайте профиль распознавания.</p>}
    <div className="stage3-actions">{profiles.map(p => <Button key={p.id} disabled={locked} onClick={() => edit(p)}>{p.name}{p.id === data.activeId ? ' · Активный' : ''}</Button>)}</div>
    {draft && <Dialog title={draft.id?draft.name:'Новый профиль распознавания'} onClose={()=>edit(null)} className="editor-dialog"><form className="stage3-editor"
      onInvalidCapture={e=>{
        const field = e.target
        if (!(field instanceof HTMLElement)) return
        const panel = field.closest<HTMLElement>('[data-editor-panel]')
        if(panel?.dataset.editorPanel && panel.dataset.state==='inactive'){
          setEditorTab(panel.dataset.editorPanel)
          requestAnimationFrame(()=>field.focus())
        }
      }} onSubmit={e => {e.preventDefault(); if (!locked && draft.scope === scope) void perform('stt:save', {...draft,scope,...(idp&&key!==null?{key}:{})}, true)}}>
      <EditorTabs value={editorTab} onValueChange={setEditorTab} className="tabbed-editor">
        <EditorTabList aria-label="Настройки STT">
          <EditorTab value="connection">Подключение</EditorTab>
          <EditorTab value="recognition">Распознавание</EditorTab>
          <EditorTab value="performance">Производительность</EditorTab>
        </EditorTabList>
        <div className="editor-scroll">
        <EditorPanel value="connection"><fieldset disabled={locked} className="editor-fields">
        <div className="form-grid"><Field label="Название STT-профиля"><input required maxLength={80} value={draft.name} onChange={e => setDraft({...draft, name: e.target.value})}/></Field><Field label="Область STT-профиля" help="Определяется активным AI-профилем."><Combo label="Область STT-профиля" value={scope} disabled options={[{id:'personal',label:'Личный'},{id:'work',label:'Рабочий'}]} onChange={() => {}}/></Field></div>
        <Field label="Сервис STT" hint={idp?'Укажите разрешённую модель и выделенный ключ. Файл отправляется по HTTPS целиком.':undefined}>
          <Combo label="Сервис STT" value={draft.settings.stt_api_type||'whisper'} options={[{id:'tinyasr_local',label:'TinyASR Local · встроенный'},{id:'whisper',label:'Whisper / совместимый API'},scope==='work'?{id:'idp',label:'STT по HTTPS с токеном'}:{id:'tinyasr',label:'TinyASR Remote · сетевой API'}]}
            onChange={value=>{
              if(value==='idp'){
                const url=profile?.settings.llm_url||''
                const origin=profile?.gateway&&URL.canParse(url)?new URL(url).origin:''
                update({stt_api_type:'idp',whisper_url:origin?origin+'/audio/transcriptions':'',stt_model:'',stt_vad:null,live_transcription:false,stt_processing_mode:'final',stt_live_local:false,stt_live_tiny_url:''})
              }else if(value==='tinyasr_local'){
                update({stt_api_type:'tinyasr_local',whisper_url:'',language:'ru',stt_model:builtIn,stt_local_model:builtIn,
                  stt_diarize:false,stt_vad:null,stt_hint:'',stt_word_times:true,stt_live_local:false,stt_live_tiny_url:''})
              }else if(value==='tinyasr') update({stt_api_type:'tinyasr',stt_diarize:false,whisper_url:'',stt_model:'tinyasr-en-ru-uk',stt_vad:null,stt_hint:''})
              else update({stt_api_type:'whisper',stt_diarize:false,whisper_url:'',stt_model:'whisper-1'})
            }}/>
        </Field>
        {!local&&<Field label="Адрес сервера" help="Полный адрес маршрута распознавания вашего сервера, например https://speech.example.com/v1/audio/transcriptions."><input required type="url" value={draft.settings.whisper_url} onChange={e => update({whisper_url: e.target.value})}/></Field>}
        {idp&&<Field label="Выделенный ключ STT" hint={draft.hasKey?'Ключ сохранён. Поле пустое до замены.':'Ключ сохранится через DPAPI. Прежняя привязка совместима с ключом того же рабочего шлюза.'}>
          <div className="profile-secret"><input aria-label="Выделенный ключ STT" type="password" autoComplete="new-password" value={key??''} onChange={e=>setKey(e.target.value)}/>
          {!!draft.hasKey&&<Button type="button" onClick={()=>setKey('')}>Очистить ключ</Button>}</div>
        </Field>}
        <p className="inline-note">{local?'Аудио остаётся на устройстве.':'Аудио отправляется на сервер, указанный в профиле.'}</p>
      </fieldset></EditorPanel>
      <EditorPanel value="recognition"><fieldset disabled={locked} className="editor-fields">
        <div className="form-grid">
          {!local&&<Field label="Модель STT"><input required value={draft.settings.stt_model} onChange={e => update({stt_model: e.target.value})}/></Field>}
          {(local||localLive)&&<Field label="Локальная модель"><Combo label="Локальная модель" value={draft.settings.stt_local_model||builtIn} options={modelOptions}
            onChange={stt_local_model=>{const next=models.find(m=>m.id===stt_local_model);if(next&&!next.installed)return
              const langs=languages(next);update({stt_local_model,language:langs.some(x=>x.id===draft.settings.language)?draft.settings.language:langs[0].id})}}/></Field>}
          <Field label="Язык STT">
          {local||localLive?<Combo label="Язык STT" value={draft.settings.language} options={languages(selectedModel)} onChange={language=>update({language})}/>:<input disabled={idp} required value={idp?'Авто':draft.settings.language} onChange={e => update({language:e.target.value})}/>}
        </Field>
        </div>
        <div className="setting-row"><div><strong>Распознавание во время записи</strong><p>{draft.settings.live_transcription ? 'Промежуточный текст появляется во время записи. После «Стоп» обрабатывается остаток речи.' : `Суфлёр остановится через ${draft.settings.stt_buffer_seconds} с. На запись встречи в библиотеке этот лимит не действует.`}</p></div><Toggle label="Распознавание во время записи" checked={draft.settings.live_transcription} disabled={locked} onChange={live_transcription => update({live_transcription,stt_processing_mode:live_transcription ? 'live' : 'final'})}/></div>
        {!tiny&&!local&&<div className="setting-row"><div><strong>Разделять спикеров</strong><p>{idp?'Аудио отправляется на настроенный сервер.':'При включении аудио отправляется на сервер одним файлом.'}</p></div><Toggle title="Требуется модель, которая возвращает метки участников. При выключенной настройке запись обрабатывается частями." label="Разделять спикеров" checked={!!draft.settings.stt_diarize} onChange={stt_diarize=>update({stt_diarize})}/></div>}
        {!idp&&!tiny&&!local&&<Field label="Определение речи" help="Детектор голосовой активности (VAD) на сервере Whisper."><Combo label="Определение речи" value={draft.settings.stt_vad == null ? 'default' : String(draft.settings.stt_vad)} disabled={locked} options={[{id:'default',label:'По умолчанию на сервере'},{id:'true',label:'Включён'},{id:'false',label:'Выключен'}]} onChange={value => update({stt_vad:value === 'default' ? null : value === 'true'})}/></Field>}
        {!idp&&!tiny&&!local&&<div className="form-grid">
          <Field label="Передача словаря для встреч" hint="Включайте только для документированного параметра вашего STT. Отправка подтверждается в карточке встречи.">
            <Combo label="Подсказки словаря" value={draft.settings.stt_hint||''} options={[{id:'',label:'Локальные предложения'},{id:'prompt',label:'Подсказка prompt'},{id:'hotwords',label:'Список hotwords'}]}
              onChange={value=>update({stt_hint:value as STTSettings['stt_hint']})}/>
          </Field>
          <div className="setting-row"><div><strong>Временные метки слов</strong></div>
            <Toggle title="Требуется поддержка timestamp_granularities со стороны API." label="Временные метки слов" checked={!!draft.settings.stt_word_times} onChange={v=>update({stt_word_times:v})}/></div>
        </div>}
        {(local||localLive)&&<div className="setting-row"><div><strong>Подсказывать термины распознаванию</strong><p>Передаёт однозначные термины декодеру TinyASR на этом устройстве. Идентификаторы задач остаются правилами постобработки.</p></div>
          <Toggle label="Подсказывать термины распознаванию" checked={!!draft.settings.stt_local_context} onChange={stt_local_context=>update({stt_local_context})}/></div>}
        {dictionary&&<section className="editor-group">
          <h3>Словарь коррекции TinyASR</h3>
          <Field label="Правила TinyASR" help="Формат «как распознано = верный термин | контекст». Для неоднозначных слов и номеров нужен контекст в той же фразе.">
            <textarea rows={4} maxLength={6000} value={draft.settings.stt_corrections||''}
              onChange={e=>{setPreview(null);update({stt_corrections:e.target.value})}} placeholder={'докер = Docker | контейнер\nпостриск юэль = PostgreSQL | обновите\nдемо сорок два = DEMO-42 | задача'}/>
          </Field>
          <Field label="Фраза для проверки"><input type="text" maxLength={800} value={sample}
            onChange={e=>{setSample(e.target.value);setPreview(null)}}/></Field>
          <div className="stage3-actions">
            <Button type="button" disabled={!sample.trim()} onClick={()=>useDictionary('Preview')}>Проверить правила</Button>
            <Button type="button" onClick={()=>setConfirm({title:'Заменить правила в черновике?',run:()=>{setConfirm(null);useDictionary('Import')}})}><Upload size={15}/>Импорт</Button>
            <Button type="button" onClick={()=>useDictionary('Export')}><Download size={15}/>Экспорт</Button>
          </div>
          {preview&&<div className="form-grid" role="status"><div><strong>Исходный текст</strong><p>{preview.raw}</p></div>
            <div><strong>Исправленный текст</strong><p>{preview.raw===preview.corrected?'Без изменений':preview.corrected}</p>{!!preview.conflicts?.length&&<p>Уточните: {preview.conflicts.join(', ')}</p>}</div></div>}
        </section>}
      </fieldset></EditorPanel>
      <EditorPanel value="performance"><fieldset disabled={locked} className="editor-fields">
        <div className="form-grid">
          {(local||localLive)&&<Field label="Потоки CPU"><input required type="number" min={1} max={8} value={draft.settings.stt_local_threads??4} onChange={e=>update({stt_local_threads:Number(e.target.value)})}/></Field>}
          {([
            {key:'stt_connect_timeout',label:'Подключение, сек',help:'Сколько ждать установления соединения с сервером.',max:120,initial:10},
            {key:'stt_timeout',label:'Ожидание распознавания, с',help:'Максимальное ожидание ответа движка распознавания.',max:3600,initial:120},
            {key:'chunk_seconds',label:'Длительность фразы, с',help:'Размер фрагмента, передаваемого на распознавание.',max:120,initial:8},
            {key:'live_chunk_seconds',label:'Обновление текста во время записи, с',help:'Размер фрагмента для промежуточного распознавания.',max:30,initial:2},
            {key:'stt_buffer_seconds',label:'Хранить звук, с',help:'Продолжительность аудиобуфера суфлёра. Не ограничивает запись встречи в библиотеке.',max:3600,initial:120}
          ] as const).filter(f=>!local||f.key!=='stt_connect_timeout').map(f => <Field key={f.key} label={f.label} help={f.help}>
            <input required type="number" min={f.key === 'stt_buffer_seconds' ? 10 : 1} max={f.max}
              value={draft.settings[f.key] ?? f.initial} onChange={e => update({[f.key]: Number(e.target.value)})}/>
          </Field>)}
        </div>
        {!idp&&draft.settings.live_transcription&&<div className="setting-row">
          <div><strong>Финальный проход по всей записи</strong></div>
          <Toggle title="Запись ограничена размером буфера. Обычный Live обрабатывает после остановки только остаток." label="Финальный проход по всей записи" checked={!!draft.settings.stt_full_repass||!!draft.settings.stt_live_tiny_url||localLive}
            disabled={locked||!!draft.settings.stt_live_tiny_url||localLive} onChange={stt_full_repass=>update({stt_full_repass})}/>
        </div>}
        {!local&&!idp&&draft.settings.live_transcription&&<div className="setting-row"><div><strong>Встроенный TinyASR для Live</strong><p>Финальный проход использует настроенный сетевой API. При отказе локального Live автоматическая отправка прекращается.</p></div>
          <Toggle label="Встроенный TinyASR для Live" checked={localLive} onChange={stt_live_local=>update({stt_live_local,stt_live_tiny_url:'',stt_local_model:builtIn,language:stt_live_local?'ru':draft.settings.language})}/></div>}
        {!local&&!localLive&&scope==='personal'&&draft.settings.live_transcription&&<Field label="Отдельный сервер для записываемой речи" hint="Необязательно. Live использует этот TinyASR, а после остановки весь буфер обрабатывает основной STT-профиль. Длительность ограничена настройкой буфера. Оба адреса получают аудио.">
          <input type="url" value={draft.settings.stt_live_tiny_url||''} onChange={e=>update({stt_live_tiny_url:e.target.value})}/>
        </Field>}
      </fieldset></EditorPanel>
      </div>
      </EditorTabs>
      {error && <p role="alert" className="failed editor-error">{error}</p>}
      <footer className="editor-actions">
        {draft.id && <Button type="button" variant="danger" disabled={locked} onClick={() => setConfirm({title: 'Удалить STT-профиль?', run: () => {setConfirm(null); void perform('stt:delete', {id: draft.id}, true)}})}><Trash2 size={14}/>Удалить STT-профиль</Button>}
        <Button type="button" onClick={() => edit(null)}>Закрыть</Button>
        <Button type="submit" variant="primary" disabled={locked || !dirty || !draft.name.trim()}>Сохранить STT-профиль</Button>
      </footer>
    </form></Dialog>}
    {state.audio.recording && <p className="hint">Остановите запись, чтобы изменить профиль распознавания.</p>}
    {!draft && error && <p role="alert" className="failed">{error}</p>}
    {confirm && <Confirm title={confirm.title} onCancel={() => setConfirm(null)} onConfirm={confirm.run}><p>Настройки распознавания будут изменены.</p></Confirm>}
  </div>
}
