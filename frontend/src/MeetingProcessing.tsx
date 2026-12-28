import { useEffect, useMemo, useState } from 'react'
import { BookOpen, Cog, Download, FolderOpen, Plus, Save, Trash2 } from 'lucide-react'
import { Button, Combo, Confirm, Field, IconButton, Toggle } from './components'
import type { DictionaryEntry, Library, MeetingProcessing, Send, State } from './types'

const engines=[
  {id:'',label:'По профилю STT'}, {id:'off',label:'Выключена'},
  {id:'stt',label:'Встроенная в STT',description:'Спикеров возвращает выбранный сервис распознавания.'},
  {id:'sherpa',label:'Sherpa-ONNX · CPU',description:'Подходит, если число участников уже известно.'},
  {id:'pyannote',label:'Pyannote Community-1 · экспериментально',description:'Нужны отдельная среда и локальные веса.'},
  {id:'nemo',label:'NVIDIA Nemotron · CPU или CUDA',description:'Рекомендуется для длинных записей и автоматического подсчёта до восьми спикеров.'},
  {id:'endpoint',label:'Отдельный API · Pyannote / совместимый'},
]
const kinds=[
  {id:'term',label:'Термин'}, {id:'abbr',label:'Аббревиатура'},
  {id:'system',label:'Название системы'}, {id:'name',label:'Имя'},
  {id:'task',label:'Номер задачи'}, {id:'version',label:'Версия'},
]
const modes=[
  {id:'auto',label:'Автоматический',description:'Очередь уступает голосовому помощнику. Проверяется свободная VRAM.'},
  {id:'quality',label:'Максимальное качество',description:'Сохраняет выбранный CUDA-режим и ждёт свободную VRAM.'},
  {id:'performance',label:'Максимальная производительность',description:'Больше потоков для локальной диаризации. Новые этапы ждут завершения голосового действия.'},
  {id:'economy',label:'Экономия ресурсов',description:'Локальная диаризация на CPU, до двух потоков там, где это поддерживается.'},
  {id:'manual',label:'Ручная настройка',description:'Устройство и число потоков определяет пользователь.'},
]
type Props={state:State; lib:Library; action:(what:string,data?:object)=>ReturnType<Send>}

export function ProcessingOptions({state,lib,action}:Props){
  const settings=lib.processing
  if(!settings)return null
  return <ProcessingEditor state={state} lib={lib} action={action} settings={settings}/>
}

function ProcessingEditor({state,lib,action,settings}:Props&{settings:MeetingProcessing}){
  const [values,setValues]=useState(settings),[key,setKey]=useState<string|null>(null)
  const [pending,setPending]=useState(false)
  const busy=pending||!!lib.busy||!!state.capture?.active
  useEffect(()=>{
    setValues(settings);setKey(null)
  },[settings])
  const scope=state.profiles.find(p=>p.id===state.activeProfile)?.scope||'personal'
  const stt=(state.sttProfiles?.profiles||[]).filter(p=>p.scope===scope)
  const llm=state.profiles.filter(p=>p.scope===scope)
  const tts=state.speech?.profiles||[]
  const dirty=JSON.stringify(values)!==JSON.stringify(settings)||key!==null
  const local=values.engine==='sherpa'||values.engine==='pyannote'
  const mode=values.resource_mode||'manual'
  const gpuCheck=(values.engine==='nemo'||values.engine==='pyannote')&&values.device==='cuda'&&mode!=='manual'&&mode!=='economy'
  const assign=(updates:Partial<MeetingProcessing>)=>setValues(prev=>({...prev,...updates}))
  const save=async()=>{
    setPending(true)
    try{
      return await action('processing',{...values,...(values.engine==='endpoint'&&key!==null?{key}:{})})
    } finally {setPending(false)}
  }
  const choose=async(field?:'embedding'|'segmentation'|'pyannote_python'|'pyannote_model'|'nemo_cli'|'nemo_model')=>{
    setPending(true)
    try {
      if(dirty&&!(await save()))return
      await (field ? action(field==='embedding'||field==='segmentation'?'chooseModel':'chooseDiarizationFiles',{field}) : action('chooseModelFolder'))
    } finally {setPending(false)}
  }
  return <details className="processing-card">
    <summary><Cog size={16}/> Движки встречи</summary>
    <p>Профили действуют в библиотеке текущего контура. Аудио, текст и озвучивание подтверждаются отдельно.</p>
    <form onSubmit={e=>{e.preventDefault();if(!busy&&dirty)void save()}}>
      <fieldset disabled={busy}>
        <div className="form-grid">
          <Field label="Распознавание"><Combo label="STT встречи" value={values.stt} options={[
            {id:'',label:'Привязанный STT'}, ...stt.map(p=>({id:p.id,label:p.name,description:p.settings.stt_model})),
          ]} onChange={stt=>assign({stt})}/></Field>
          <Field label="Модель протокола"><Combo label="LLM встречи" value={values.llm} options={[
            {id:'',label:'Текущий AI-профиль'}, ...llm.map(p=>({id:p.id,label:p.name,description:p.settings.llm_model})),
          ]} onChange={llm=>assign({llm})}/></Field>
          <Field label="Голос краткого содержания"><Combo label="TTS встречи" value={values.tts} options={[
            {id:'',label:'Текущий голосовой профиль'}, ...tts.map(p=>({id:p.id,label:p.name})),
          ]} onChange={tts=>assign({tts})}/></Field>
          <Field label="Диаризация" hint={engines.find(item=>item.id===values.engine)?.description}><Combo label="Движок диаризации" value={values.engine} options={engines}
            onChange={engine=>assign({engine:engine as MeetingProcessing['engine']})}/></Field>
          <Field label="Режим ресурсов" hint={modes.find(item=>item.id===mode)?.description}>
            <Combo label="Режим ресурсов" value={mode} options={modes}
              onChange={resource_mode=>assign({resource_mode:resource_mode as MeetingProcessing['resource_mode']})}/>
          </Field>
        </div>
        {gpuCheck&&<div className="form-grid">
          <Field label="Запас свободной VRAM, МиБ"><input aria-label="Запас свободной VRAM" type="number" min={256} max={49152}
            step={1} required value={values.gpu_reserve_mib??2048} onChange={e=>assign({gpu_reserve_mib:e.target.valueAsNumber})}/></Field>
          {mode!=='quality'&&<div className="setting-row"><span>Разрешить тот же движок на CPU</span>
            <Toggle label="Разрешить перенос диаризации на CPU" checked={!!values.allow_cpu_fallback}
              onChange={allow_cpu_fallback=>assign({allow_cpu_fallback})}/></div>}
        </div>}
        {(local||values.engine==='endpoint')&&<div className="form-grid">
          <Field label="Число спикеров" hint="0 — авто"><input aria-label="Число спикеров" type="number" min={0} max={40} required value={values.speakers} onChange={e=>assign({speakers:e.target.valueAsNumber})}/></Field>
          {local?<Field label="Потоки CPU" hint="Снизьте до 1–2, если одновременно работают другие приложения."><input aria-label="Потоки CPU" type="number" min={1} max={16} required value={values.threads} onChange={e=>assign({threads:e.target.valueAsNumber})}/></Field>:
          <Field label="Таймаут обработки, с"><input aria-label="Таймаут диаризации" type="number" min={10} max={3600} required value={values.timeout} onChange={e=>assign({timeout:e.target.valueAsNumber})}/></Field>}
        </div>}
        {(local||values.engine==='endpoint'||values.engine==='nemo')&&<Field label="Перекрывающаяся речь"><Combo label="Перекрывающаяся речь" value={values.overlap_policy||'dominant'}
            options={[{id:'dominant',label:'Показывать основной голос при уверенном совпадении'},{id:'unknown',label:'Оставлять авторство открытым'}]}
            onChange={value=>assign({overlap_policy:value as MeetingProcessing['overlap_policy']})}/></Field>}
        {local&&values.speakers===0&&<div className="form-grid">
          <Field label="Минимум спикеров" hint="0 — без ограничения"><input aria-label="Минимум спикеров" type="number" min={0} max={40} required value={values.min_speakers??0} onChange={e=>assign({min_speakers:e.target.valueAsNumber})}/></Field>
          <Field label="Максимум спикеров" hint={values.engine==='sherpa'?'При выходе за диапазон будет повторный проход.':undefined}><input aria-label="Максимум спикеров" type="number" min={values.min_speakers??0} max={40} value={(values.max_speakers??0)||''} placeholder="Без ограничения" onChange={e=>assign({max_speakers:e.target.value===''?0:e.target.valueAsNumber})}/></Field>
        </div>}
        {values.engine==='sherpa'&&<>
          {!settings.runtime&&<p role="status">Библиотека Sherpa-ONNX недоступна. См. инструкцию рядом с приложением.</p>}
          <div className="form-grid">
            {values.speakers===0&&<Field label="Порог объединения" hint="Выше — меньше отдельных групп."><input aria-label="Порог объединения" type="number" min={0.1} max={1} step={0.01} required value={values.threshold??0.5} onChange={e=>assign({threshold:e.target.valueAsNumber})}/></Field>}
            <Field label="Минимальный фрагмент речи, с" hint="Меньшее значение учитывает более короткие реплики."><input aria-label="Минимальный фрагмент речи" type="number" min={0.1} max={1} step={0.01} required value={values.min_reaction??0.25} onChange={e=>assign({min_reaction:e.target.valueAsNumber})}/></Field>
          </div>
          <div className="rec-buttons"><Button type="button" onClick={()=>void choose()}><FolderOpen size={15}/>Выбрать папку моделей</Button></div>
          <div className="form-grid">
            {(['segmentation','embedding'] as const).map(field=><Field key={field}
              label={field==='segmentation'?'Модель сегментации ONNX':'Модель эмбеддингов ONNX'}
              hint={settings.modelStatus?.[field]==='missing'?'Файл отсутствует или пуст.':settings.modelStatus?.[field]==='invalid'?'Выберите файл .onnx.':settings.modelStatus?.[field]==='selected'?'Совместимость проверяется при обработке.':undefined}>
              <Button type="button" className="processing-file" title={values[field]} onClick={()=>void choose(field)}>
                <FolderOpen size={15}/><span>{values[field].split(/[\\/]/).at(-1)||'Выбрать файл'}</span>
              </Button>
            </Field>)}
          </div>
        </>}
        {values.engine==='pyannote'&&<div className="form-grid">
          <Field label="Устройство Pyannote"><Combo label="Устройство Pyannote" value={values.device||'cpu'}
            options={[{id:'cpu',label:'CPU'},{id:'cuda',label:'NVIDIA CUDA'}]} onChange={device=>assign({device:device as MeetingProcessing['device']})}/></Field>
          {(['pyannote_python','pyannote_model'] as const).map(field=><Field key={field}
            label={field==='pyannote_python'?'Python окружения Pyannote':'Папка локальной Community-1'}
            hint="Указывайте доверенные локальные файлы. Подключение проверяется при обработке.">
            <Button type="button" className="processing-file" title={values[field]} onClick={()=>void choose(field)}>
              <FolderOpen size={15}/><span>{values[field]?.split(/[\\/]/).at(-1)||'Выбрать'}</span>
            </Button>
          </Field>)}
        </div>}
        {values.engine==='nemo'&&<>
          <p>Nemotron 3 автоматически различает до восьми спикеров. Точное число и диапазон для этого движка недоступны.</p>
          <div className="form-grid">
            <Field label="Устройство NeMo"><Combo label="Устройство NeMo" value={values.device||'cpu'}
              options={[{id:'cpu',label:'CPU'},{id:'cuda',label:'NVIDIA CUDA'}]} onChange={device=>assign({device:device as MeetingProcessing['device']})}/></Field>
            <Field label="Порог активации NeMo" hint="0 — настройка модели. Более высокий порог требует более уверенного сигнала.">
              <input aria-label="Порог активации NeMo" type="number" step={0.01} min={0} max={1} required value={values.nemo_onset??0} onChange={e=>assign({nemo_onset:e.target.valueAsNumber})}/>
            </Field>
            {(['nemo_cli','nemo_model'] as const).map(field=><Field key={field}
              label={field==='nemo_cli'?'Windows CLI NVIDIA':'Модель Nemotron 3 GGUF'}>
              <Button type="button" className="processing-file" title={values[field]} onClick={()=>void choose(field)}>
                <FolderOpen size={15}/><span>{values[field]?.split(/[\\/]/).at(-1)||'Выбрать'}</span>
              </Button>
            </Field>)}
          </div>
        </>}
        {values.engine==='endpoint'&&<div className="form-grid">
          <Field label="URL диаризации" hint={scope==='work'?'Полный HTTPS-адрес.':'Полный адрес маршрута POST.'}><input aria-label="URL диаризации" type="url" required value={values.url} onChange={e=>assign({url:e.target.value})}/></Field>
          <Field label="Модель диаризации"><input aria-label="Модель диаризации" required value={values.model} onChange={e=>assign({model:e.target.value})}/></Field>
          <Field label="Выделенный ключ" hint={settings.hasKey?'Ключ сохранён через DPAPI. При смене URL понадобится повторный ввод.':'Используется только для этого HTTPS-сервиса.'}>
            <div className="profile-secret"><input aria-label="Ключ диаризации" type="password" autoComplete="new-password" value={key??''} onChange={e=>setKey(e.target.value)}/>
            {settings.hasKey&&<Button type="button" onClick={()=>setKey('')}>Очистить ключ</Button>}</div>
          </Field>
        </div>}
        <div className="rec-buttons"><Button type="submit" variant="primary" disabled={!dirty||busy}><Save size={15}/>Сохранить движки</Button>
          {dirty&&<Button type="button" onClick={()=>{setValues(settings);setKey(null)}}>Отменить правки</Button>}
        </div>
      </fieldset>
    </form>
  </details>
}

export function MeetingDictionary({lib,action}:Pick<Props,'lib'|'action'>){
  const original=useMemo(()=>lib.dictionary||[],[lib.dictionary])
  const [rows,setRows]=useState(original),[query,setQuery]=useState(''),[page,setPage]=useState(0)
  const [pending,setPending]=useState(false),[importing,setImporting]=useState(false)
  useEffect(()=>{setRows(original)},[original])
  const dirty=JSON.stringify(original)!==JSON.stringify(rows)
  const matches=rows.map((row,index)=>({row,index})).filter(({row})=>[row.term,...row.variants].some(x=>x.toLowerCase().includes(query.trim().toLowerCase())))
  const pages=Math.max(1,Math.ceil(matches.length/10)),current=Math.min(page,pages-1)
  const busy=!!lib.busy||pending
  const update=(index:number,patch:Partial<DictionaryEntry>)=>setRows(prev=>prev.map((row,i)=>i===index?{...row,...patch}:row))
  const run=async(what:string,data?:object)=>{
    setPending(true)
    try{await action(what,data)}finally{setPending(false)}
  }
  return <details className="processing-card dictionary-card">
    <summary><BookOpen size={16}/> Словарь встречи <span>{original.length}</span></summary>
    <p>Словарь выбранного STT. Для номеров задач и версий укажите эталонное написание и добавьте произносимые варианты. Правки принимаются по одной реплике.</p>
    <div className="rec-buttons">
      <Button disabled={busy||rows.length>=1000} onClick={()=>{setQuery('');setPage(Math.floor(rows.length/10));setRows([...rows,{term:'',kind:'term',variants:[]}])}}><Plus size={15}/>Добавить термин</Button>
      <Button disabled={busy} onClick={()=>setImporting(true)}><FolderOpen size={15}/>Импорт</Button>
      <Button disabled={busy||dirty} onClick={()=>void run('dictionaryExport')}><Download size={15}/>Экспорт</Button>
    </div>
    <Field label="Поиск по словарю"><input aria-label="Поиск по словарю" value={query} onChange={e=>{setQuery(e.target.value);setPage(0)}}/></Field>
    <div className="dictionary-rows">
      {matches.slice(current*10,(current+1)*10).map(({row,index})=><div className="dictionary-row" key={index}>
        <Field label="Термин"><input aria-label={'Термин '+(index+1)} disabled={busy} maxLength={120} value={row.term} onChange={e=>update(index,{term:e.target.value})}/></Field>
        <Field label="Категория"><Combo label={'Категория термина '+(index+1)} disabled={busy} options={kinds} value={row.kind} onChange={kind=>update(index,{kind})}/></Field>
        <Field label="Варианты через |"><input aria-label={'Варианты '+(index+1)} disabled={busy} value={row.variants.join('|')}
          onChange={e=>update(index,{variants:e.target.value.split('|')})}/></Field>
        <IconButton label={'Удалить термин '+(index+1)} disabled={busy} onClick={()=>setRows(rows.filter((_,i)=>i!==index))}><Trash2 size={16}/></IconButton>
      </div>)}
    </div>
    {pages>1&&<div className="rec-buttons"><Button disabled={!current} onClick={()=>setPage(current-1)}>Назад</Button><span>{current+1} из {pages}</span>
      <Button disabled={current+1>=pages} onClick={()=>setPage(current+1)}>Далее</Button></div>}
    <div className="rec-buttons"><Button variant="primary" disabled={!dirty||busy||rows.some(r=>!r.term.trim())} onClick={()=>void run('dictionarySave',{entries:rows})}><Save size={15}/>Сохранить словарь</Button>
      {dirty&&<Button onClick={()=>setRows(original)}>Отменить правки</Button>}</div>
    {importing&&<Confirm title="Импортировать словарь?" confirm="Выбрать файл" variant="primary" onCancel={()=>setImporting(false)}
      onConfirm={()=>{setImporting(false);void run('dictionaryImport')}}><p>Импорт заменит словарь выбранного STT после проверки файла.</p></Confirm>}
  </details>
}
