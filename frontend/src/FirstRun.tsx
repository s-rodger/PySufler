import {useState} from 'react'
import {Button, Combo, Confirm, Dialog, Field, Toggle} from './components'
import {chatOptions} from './ModelCatalog'
import type {Page, Send, State} from './types'
import './first-run.css'

const steps=['Оформление','AI-профиль','Микрофон и звук','Распознавание','Озвучивание','Компоненты','Проверка'] as const
const routes=[{id:'ollama',label:'Ollama'}, {id:'openwebui',label:'Open WebUI'}, {id:'openai',label:'OpenAI-compatible'}]
const examples:Record<string,string>={ollama:'http://127.0.0.1:11434',openwebui:'http://127.0.0.1:3000',openai:'http://127.0.0.1:8000/v1'}
const languages=[{id:'ru',label:'Русский'},{id:'en',label:'Английский'}]

export function FirstRun({state,send,close,visit}:{state:State;send:Send;close:(done:boolean)=>void;visit:(page:Page)=>void}){
  const active=state.profiles.find(row=>row.id===state.activeProfile)
  const currentStt=state.sttProfiles?.profiles.find(row=>row.id===state.sttProfiles?.activeId)
  const [step,setStep]=useState(0)
  const [provider,setProvider]=useState(active?.provider||'ollama')
  const [endpoint,setEndpoint]=useState(active?.settings.llm_url||'')
  const [name,setName]=useState(active?.name||'Личный AI')
  const [language,setLanguage]=useState(state.config.language||'ru')
  const [sttUrl,setSttUrl]=useState(currentStt?.settings.whisper_url||state.config.whisper_url)
  const [sttModel,setSttModel]=useState(currentStt?.settings.stt_model||'whisper-1')
  const [download,setDownload]=useState(false)
  const [news,setNews]=useState('')
  const run=async(action:string,data:object={},success='Сохранено')=>{
    setNews('')
    if(await send(action,data))setNews(success)
  }
  const choose=(page:Page)=>{close(false);visit(page)}
  const go=(next:number)=>{setStep(next);setNews('')}
  const saveAI=()=>active&&run('profile:save',{id:active.id,scope:'personal',name,settings:{
    llm_api_type:provider,llm_url:endpoint,llm_model:provider===active.provider?active.settings.llm_model:''
  }})
  const audio=state.config
  const route=state.connection.state
  const process=state.library?.processing
  return <Dialog title="Первый запуск PySufler" className="first-run-dialog" onClose={()=>close(false)}>
    <div className="modal-content first-run">
      <nav className="first-run-steps" aria-label="Шаги настройки">{steps.map((label,i)=><button key={label} type="button"
        aria-current={i===step?'step':undefined} onClick={()=>go(i)}>{label}</button>)}</nav>
      <section aria-label={steps[step]} className="first-run-panel">
        {step===0&&<>
          <Field label="Тема"><Combo label="Тема мастера" value={state.ui.theme} options={[
            {id:'dark',label:'Тёмная'},{id:'light',label:'Светлая'},{id:'system',label:'Системная'}]}
            onChange={theme=>void run('ui:update',{theme})}/></Field>
          <Field label="Язык распознавания"><Combo label="Язык речи" options={languages} value={language}
            onChange={id=>{setLanguage(id);void run('settings:save',{language:id})}}/></Field>
          <p>Интерфейс PySufler русскоязычный. Для ответа, распознавания и озвучивания можно использовать уже настроенные сервисы.</p>
        </>}
        {step===1&&(active?.scope!=='personal'||active.gateway?<p>Для мастера выберите личный профиль. <Button onClick={()=>choose('profiles')}>Открыть AI-профили</Button></p>:<>
          <Field label="Название личного профиля"><input value={name} onChange={e=>setName(e.target.value)}/></Field>
          <Field label="Провайдер"><Combo label="Провайдер мастера" options={routes} value={provider}
            onChange={id=>{setProvider(id);setEndpoint(examples[id])}}/></Field>
          <Field label="Адрес API"><input value={endpoint} placeholder={examples[provider]} onChange={e=>setEndpoint(e.target.value)}/></Field>
          <div className="rec-buttons">
            <Button disabled={!endpoint.trim()} onClick={saveAI}>Сохранить подключение</Button>
            <Button onClick={()=>void run('secret:edit',{id:active.id},'Ключ обработан в защищённом окне')}>
              {active.hasKey?'Заменить API-ключ':'Ввести API-ключ'}</Button>
            <Button disabled={route==='busy'} onClick={()=>void run('models:refresh',{id:active.id},'Запрошен список моделей')}>Загрузить модели</Button>
          </div>
          <Field label="Модель"><Combo searchable label="Модель мастера" value={active.settings.llm_model} options={chatOptions(active)}
            onChange={model=>void run('model:select',{model})}/></Field>
          <Button variant="ghost" onClick={()=>choose('profiles')}>Все параметры AI-профиля</Button>
        </>)}
        {step===2&&<>
          <div className="first-run-toggles">
            <label>Микрофон <Toggle label="Микрофон" checked={audio.mic_enabled} onChange={value=>void run('settings:save',{mic_enabled:value})}/></label>
            <label>Системный звук <Toggle label="Системный звук" checked={audio.system_audio_enabled} onChange={value=>void run('settings:save',{system_audio_enabled:value})}/></label>
          </div>
          <Field label="Устройство микрофона"><Combo searchable label="Микрофон мастера" value={String(audio.input_device??'auto')}
            options={[{id:'auto',label:'По умолчанию'},...state.devices.inputs.map(d=>({id:String(d.id),label:d.name}))]}
            onChange={id=>void run('settings:save',{input_device:id==='auto'?null:Number(id)})}/></Field>
          <Field label="Микшер Windows WASAPI"><Combo searchable label="Системный звук мастера" value={String(audio.system_audio_device??'auto')}
            options={[{id:'auto',label:'Авто WASAPI'},...state.devices.loopbacks.map(d=>({id:String(d.id),label:d.name}))]}
            onChange={id=>void run('settings:save',{system_audio_device:id==='auto'?null:Number(id)})}/></Field>
          <Button onClick={()=>void run('devices:refresh',{},'Устройства обновлены')}>Обновить устройства</Button>
        </>}
        {step===3&&<>
          <Field label="Адрес Whisper"><input value={sttUrl} onChange={e=>setSttUrl(e.target.value)}/></Field>
          <Field label="Модель распознавания"><input value={sttModel} onChange={e=>setSttModel(e.target.value)}/></Field>
          <div className="rec-buttons">
            <Button disabled={active?.scope!=='personal'||!sttUrl.trim()||!sttModel.trim()} onClick={()=>void run('stt:save',{
              id:currentStt?.id, name:'Личный STT',activate:true,
              settings:{whisper_url:sttUrl,stt_model:sttModel,language,stt_api_type:'whisper'}
            })}>Сохранить и выбрать STT</Button>
            <Button disabled={!state.sttProfiles?.activeId||state.stt?.state==='processing'} onClick={()=>void run('stt:check',{},'Проверяю синтетический фрагмент')}>Проверить Whisper</Button>
            <Button variant="ghost" onClick={()=>choose('audio')}>Настройки STT</Button>
          </div>
          <p>{state.stt?.message}</p>
        </>}
        {step===4&&<>
          <Field label="Профиль озвучивания"><Combo label="TTS мастера" value={state.speech?.active||''}
            options={state.speech?.profiles.map(p=>({id:p.id,label:p.name}))||[]}
            onChange={id=>void run('speech:select',{id})}/></Field>
          <div className="rec-buttons"><Button disabled={!state.speech?.active} onClick={()=>void run('speech:test',{text:'Это проверка озвучивания PySufler.'},'Запрошено пробное озвучивание')}>Прослушать пример</Button>
            <Button onClick={()=>choose('voice')}>Настроить голоса и TTS</Button></div>
          <p>{state.speech?.message}</p>
        </>}
        {step===5&&<>
          <p>Можно продолжить без embeddings или диаризации. PySufler использует выбранные вами сервисы и файлы моделей.</p>
          <div className="rec-buttons"><Button onClick={()=>choose('memory')}>Настроить embeddings</Button>
            <Button disabled={!!state.library?.busy} onClick={()=>void run('library:chooseModelFolder')}>Папка моделей Sherpa</Button>
            <Button disabled={!!state.library?.busy} onClick={()=>setDownload(true)}>Загрузить сегментацию Sherpa</Button></div>
          <p>Сегментация: {process?.modelStatus?.segmentation==='selected'?'файл выбран':'не выбрана'}. Для диаризации дополнительно нужен файл модели эмбеддингов спикеров.</p>
          {state.library?.busy==='component'&&<Button onClick={()=>void run('library:cancel',{},'Отменяю загрузку')}>Отменить загрузку</Button>}
          {state.library?.message&&<p role="status">{state.library.message}</p>}
        </>}
        {step===6&&<>
          <ul className="first-run-checks">
            <li>AI: {route==='online'?'доступен':route==='busy'?'проверяется':'не подтверждён'} · {active?.settings.llm_model||'модель не выбрана'}</li>
            <li>STT: {state.stt?.message||'не проверен'}</li>
            <li>Аудио: {audio.mic_enabled?'микрофон':'микрофон выключен'} · {audio.system_audio_enabled?'системный звук':'системный звук выключен'}</li>
            <li>TTS: {state.speech?.message||'не проверен'}</li>
          </ul>
          <Button variant="ghost" onClick={()=>choose('diagnostics')}>Открыть диагностику</Button>
        </>}
        {(news||state.error)&&<p role={state.error?'alert':'status'} className="first-run-feedback">{state.error?.message||news}</p>}
      </section>
    </div>
    <footer><Button onClick={()=>close(true)}>Пропустить настройку</Button><div className="spacer"/>
      {step>0&&<Button onClick={()=>go(step-1)}>Назад</Button>}
      <Button variant="primary" onClick={()=>step===steps.length-1?close(true):go(step+1)}>{step===steps.length-1?'Готово':'Далее'}</Button>
    </footer>
    {download&&<Confirm title="Скачать модель сегментации?" variant="primary" confirm="Скачать" onCancel={()=>setDownload(false)}
      onConfirm={()=>{setDownload(false);void run('library:downloadSegmentation',{confirmed:true},'Загрузка началась')}}>
      <p>Pyannote Segmentation 3.0 в ONNX · 6,96 МБ · MIT, CNRS. Источник: официальный релиз Sherpa-ONNX на GitHub. PySufler проверит SHA256 архива и файла ONNX.</p>
    </Confirm>}
  </Dialog>
}
