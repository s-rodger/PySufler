import { useEffect, useRef, useState } from 'react'
import { Download, Plus, Trash2, Upload } from 'lucide-react'
import { Button, Combo, Confirm, Field, Section, Toggle } from './components'
import type { Send, State, STTProfile, STTSettings } from './types'
import { ServiceStatus } from './Status'

export function STTProfiles({state, send}: {state: State; send: Send}) {
  const [draft, setDraft] = useState<STTProfile | null>(null)
  const [pending, setPending] = useState(false), [error, setError] = useState('')
  const [key, setKey] = useState<string|null>(null)
  const [confirm, setConfirm] = useState<{title: string; run: () => void} | null>(null)
  const [sample, setSample] = useState('')
  const [preview, setPreview] = useState<string|null>(null)
  const request = useRef('')
  useEffect(() => {
    const result = state.sttDictionary
    if (!result || result.request !== request.current) return
    if (result.rules !== undefined) {
      setDraft(previous => previous && {...previous, settings:{...previous.settings,stt_corrections:result.rules}})
      setPreview(null)
    } else if (result.corrected !== undefined) setPreview(result.corrected)
  }, [state.sttDictionary])
  const data = state.sttProfiles
  if (!data) return null
  const profile = state.profiles.find(p => p.id === state.activeProfile)
  const scope = profile?.scope || 'personal'
  const idp = draft?.settings.stt_api_type === 'idp'
  const tiny = draft?.settings.stt_api_type === 'tinyasr'
  const dictionary = scope === 'personal' && (tiny || !!draft?.settings.stt_live_tiny_url)
  const profiles = data.profiles.filter(p => p.scope === scope)
  const original = profiles.find(p => p.id === draft?.id)
  const dirty = !!draft && (key!==null || JSON.stringify(draft) !== JSON.stringify(original))
  const locked = pending || state.audio.recording || !!state.capture?.active
  const edit = (value: STTProfile | null) => {
    const run = () => {
      request.current=''; setPreview(null)
      setDraft(value ? structuredClone(value) : null); setKey(null); setError(''); setConfirm(null)
    }
    if (dirty) setConfirm({title: 'Отменить изменения STT-профиля?', run}); else run()
  }
  const boundWork = profiles.find(p=>p.id===data.activeId&&p.settings.stt_api_type!=='idp')
  const create = () => edit({id: '', name: 'Новый STT-профиль', scope, settings: {
    whisper_url: scope==='work'?(boundWork?.settings.whisper_url??''):state.config.whisper_url, language: state.config.language, stt_model: 'whisper-1', stt_timeout: 120,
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
  return <Section title="STT-профили" description="Привяжите STT к активному AI-профилю. Библиотека отправляет аудио только после подтверждения." action={<Button disabled={locked} onClick={create}><Plus size={15}/>Добавить STT-профиль</Button>}>
    <p className="hint">В режиме Live звук поступает в STT во время разговора. Кольцевой буфер в памяти ограничивает объём аудио, запись продолжается. Если STT долго недоступен, возможен пропуск. Без Live отправка начинается после остановки, а длительность записи ограничена буфером.</p>
    <ServiceStatus state={state} send={send} check/>
    <Field label="Активный STT-профиль"><Combo label="Активный STT-профиль" disabled={locked || !profiles.length} value={data.activeId} options={profiles.map(p => ({id: p.id, label: p.name, description: p.scope === 'work' ? 'Рабочий' : 'Личный'}))} onChange={id => {
      const run = () => {setConfirm(null); setDraft(null); void perform('stt:select', {id})}
      if (dirty) setConfirm({title: 'Отменить изменения и выбрать STT-профиль?', run}); else run()
    }}/></Field>
    {!profiles.length && <p className="hint">Профилей пока нет. Создайте профиль распознавания.</p>}
    <div className="stage3-actions">{profiles.map(p => <Button key={p.id} disabled={locked} onClick={() => edit(p)}>{p.name}{p.id === data.activeId ? ' · Активный' : ''}</Button>)}</div>
    {draft && <form className="stage3-editor" onSubmit={e => {e.preventDefault(); if (!locked && draft.scope === scope) void perform('stt:save', {...draft,scope,...(idp&&key!==null?{key}:{})}, true)}}>
      <fieldset disabled={locked}><legend>{draft.id ? 'Редактирование STT-профиля' : 'Новый STT-профиль'}</legend>
        <div className="form-grid"><Field label="Название STT-профиля"><input required maxLength={80} value={draft.name} onChange={e => setDraft({...draft, name: e.target.value})}/></Field><Field label="Область STT-профиля" hint="Определяется активным AI-профилем."><Combo label="Область STT-профиля" value={scope} disabled options={[{id:'personal',label:'Личный'},{id:'work',label:'Рабочий'}]} onChange={() => {}}/></Field></div>
        <Field label="Сервис STT" hint={idp?'Укажите разрешённую модель и выделенный ключ. Файл отправляется по HTTPS целиком.':undefined}>
          <Combo label="Сервис STT" value={draft.settings.stt_api_type||'whisper'} options={[{id:'whisper',label:'Whisper / совместимый API'},scope==='work'?{id:'idp',label:'STT по HTTPS с токеном'}:{id:'tinyasr',label:'TinyASR · эксперимент'}]}
            onChange={value=>{
              if(value==='idp'){
                const url=profile?.settings.llm_url||''
                const origin=profile?.gateway&&URL.canParse(url)?new URL(url).origin:''
                update({stt_api_type:'idp',whisper_url:origin?origin+'/audio/transcriptions':'',stt_model:'',stt_vad:null,live_transcription:false,stt_processing_mode:'final'})
              }else if(value==='tinyasr') update({stt_api_type:'tinyasr',stt_diarize:false,whisper_url:'',stt_model:'tinyasr-en-ru-uk',stt_vad:null,stt_hint:''})
              else update({stt_api_type:'whisper',stt_diarize:false,whisper_url:'',stt_model:'whisper-1'})
            }}/>
        </Field>
        <Field label="Endpoint STT-профиля"><input required type="url" value={draft.settings.whisper_url} onChange={e => update({whisper_url: e.target.value})}/></Field>
        {dictionary&&<details>
          <summary>Словарь коррекции TinyASR</summary>
          <Field label="Правила TinyASR" hint="Одна строка на правило. Формат «как распознано = верный термин | контекст». Для замены русского слова сокращением нужен контекст в той же фразе.">
            <textarea rows={4} maxLength={6000} value={draft.settings.stt_corrections||''}
              onChange={e=>{setPreview(null);update({stt_corrections:e.target.value})}} placeholder={'докер = Docker | контейнер\nпосгрес кью эл = PostgreSQL'}/>
          </Field>
          <Field label="Фраза для проверки"><input type="text" maxLength={800} value={sample}
            onChange={e=>{setSample(e.target.value);setPreview(null)}}/></Field>
          <div className="stage3-actions">
            <Button type="button" disabled={!sample.trim()} onClick={()=>useDictionary('Preview')}>Проверить правила</Button>
            <Button type="button" onClick={()=>setConfirm({title:'Заменить правила в черновике?',run:()=>{setConfirm(null);useDictionary('Import')}})}><Upload size={15}/>Импорт</Button>
            <Button type="button" onClick={()=>useDictionary('Export')}><Download size={15}/>Экспорт</Button>
          </div>
          {preview!==null&&<p role="status">{preview===sample?'Без изменений':preview}</p>}
        </details>}
        {tiny&&<p className="hint">Для TinyASR запустите отдельный сервис на этом ПК или подключите собственный API. TinyASR возвращает метки слов, диаризацию можно выполнить отдельным движком.</p>}
        {!idp&&draft.settings.live_transcription&&<div className="setting-row">
          <div><strong>Финальный проход по всей записи</strong><p>Запись ограничена размером буфера. Обычный Live обрабатывает после остановки только остаток.</p></div>
          <Toggle label="Финальный проход по всей записи" checked={!!draft.settings.stt_full_repass||!!draft.settings.stt_live_tiny_url}
            disabled={locked||!!draft.settings.stt_live_tiny_url} onChange={stt_full_repass=>update({stt_full_repass})}/>
        </div>}
        {scope==='personal'&&draft.settings.live_transcription&&<Field label="TinyASR Live · отдельный endpoint" hint="Необязательно. Live использует этот TinyASR, а после остановки весь буфер обрабатывает основной STT-профиль. Длительность ограничена настройкой буфера. Оба адреса получают аудио.">
          <input type="url" value={draft.settings.stt_live_tiny_url||''} onChange={e=>update({stt_live_tiny_url:e.target.value})}/>
        </Field>}
        {idp&&<Field label="Выделенный ключ STT" hint={draft.hasKey?'Ключ сохранён. Поле пустое до замены.':'Ключ сохранится через DPAPI. Прежняя привязка совместима с ключом того же рабочего шлюза.'}>
          <div className="profile-secret"><input aria-label="Выделенный ключ STT" type="password" autoComplete="new-password" value={key??''} onChange={e=>setKey(e.target.value)}/>
          {!!draft.hasKey&&<Button type="button" onClick={()=>setKey('')}>Очистить ключ</Button>}</div>
        </Field>}
        <div className="form-grid"><Field label="Модель STT"><input required value={draft.settings.stt_model} onChange={e => update({stt_model: e.target.value})}/></Field><Field label="Язык STT"><input disabled={idp} required value={idp?'Авто':draft.settings.language} onChange={e => update({language: e.target.value})}/></Field>
          {([
            {key:'stt_connect_timeout',label:'Подключение, сек',max:120,initial:10},
            {key:'stt_timeout',label:'Таймаут STT, сек',max:3600,initial:120},
            {key:'chunk_seconds',label:'Окно фразы, сек',max:120,initial:8},
            {key:'live_chunk_seconds',label:'Live-фрагмент профиля, сек',max:30,initial:2},
            {key:'stt_buffer_seconds',label:'Буфер STT, сек',max:3600,initial:120}
          ] as const).map(f => <Field key={f.key} label={f.label}>
            <input required type="number" min={f.key === 'stt_buffer_seconds' ? 10 : 1} max={f.max}
              value={draft.settings[f.key] ?? f.initial} onChange={e => update({[f.key]: Number(e.target.value)})}/>
          </Field>)}
        </div>
        <div className="setting-row"><div><strong>Live-распознавание профиля</strong><p>{draft.settings.live_transcription ? 'Непрерывная запись суфлёра. Короткие фрагменты отправляются файлами. После «Стоп» обрабатывается остаток речи.' : `Суфлёр остановится через ${draft.settings.stt_buffer_seconds} с. На запись встречи в библиотеке этот лимит не действует.`}</p></div><Toggle label="Live в STT-профиле" checked={draft.settings.live_transcription} disabled={locked} onChange={live_transcription => update({live_transcription,stt_processing_mode:live_transcription ? 'live' : 'final'})}/></div>
        {!tiny&&<div className="setting-row"><div><strong>Диаризация встреч</strong><p>{idp?'Включайте только для модели с поддержкой diarize.':'Включите, если STT возвращает метки спикеров. Аудио уйдёт одним файлом. При выключенной настройке запись обрабатывается частями.'}</p></div><Toggle label="Диаризация встреч" checked={!!draft.settings.stt_diarize} onChange={stt_diarize=>update({stt_diarize})}/></div>}
        {!idp&&!tiny&&<Field label="Детектор речи VAD"><Combo label="VAD профиля" value={draft.settings.stt_vad == null ? 'default' : String(draft.settings.stt_vad)} disabled={locked} options={[{id:'default',label:'По умолчанию на сервере'},{id:'true',label:'Включён'},{id:'false',label:'Выключен'}]} onChange={value => update({stt_vad:value === 'default' ? null : value === 'true'})}/></Field>}
        {!idp&&!tiny&&<div className="form-grid">
          <Field label="Передача словаря для встреч" hint="Включайте только для документированного параметра вашего STT. Отправка подтверждается в карточке встречи.">
            <Combo label="Подсказки словаря" value={draft.settings.stt_hint||''} options={[{id:'',label:'Локальные предложения'},{id:'prompt',label:'Подсказка prompt'},{id:'hotwords',label:'Список hotwords'}]}
              onChange={value=>update({stt_hint:value as STTSettings['stt_hint']})}/>
          </Field>
          <div className="setting-row"><div><strong>Запрашивать время слов</strong><p>Если API поддерживает timestamp_granularities.</p></div>
            <Toggle label="Временные метки слов" checked={!!draft.settings.stt_word_times} onChange={v=>update({stt_word_times:v})}/></div>
        </div>}
        <div className="stage3-actions"><Button type="submit" variant="primary" disabled={!dirty || !draft.name.trim()}>Сохранить STT-профиль</Button><Button type="button" onClick={() => edit(null)}>Закрыть</Button>{draft.id && <Button type="button" variant="danger" onClick={() => setConfirm({title: 'Удалить STT-профиль?', run: () => {setConfirm(null); void perform('stt:delete', {id: draft.id}, true)}})}><Trash2 size={14}/>Удалить STT-профиль</Button>}</div>
      </fieldset>
    </form>}
    {state.audio.recording && <p className="hint">Остановите запись, чтобы изменить профиль распознавания.</p>}
    {error && <p role="alert" className="failed">{error}</p>}
    {confirm && <Confirm title={confirm.title} onCancel={() => setConfirm(null)} onConfirm={confirm.run}><p>Настройки распознавания будут изменены.</p></Confirm>}
  </Section>
}
