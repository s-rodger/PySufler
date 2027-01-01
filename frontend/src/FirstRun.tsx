import { AudioLines, Sparkles, Volume2 } from 'lucide-react'
import { Button, Dialog } from './components'
import type { Page, State } from './types'
import './first-run.css'

export function FirstRun({state, close, visit}: {state:State;close:(done:boolean)=>void;visit:(page:Page)=>void}) {
  const stt = state.sttProfiles?.profiles.find(row=>row.id===state.sttProfiles?.activeId)
  const local = stt?.settings.stt_api_type === 'tinyasr_local'
  const voice = state.speech?.profiles.find(row=>row.id===state.speech?.active)
  const hasModel = state.profiles.some(row=>row.id===state.activeProfile && !!row.settings.llm_model)
  return <Dialog title="Добро пожаловать в PySufler" className="first-run-dialog" onClose={()=>close(true)}>
    <div className="modal-content first-run">
      <p className="hint">Запишите речь или импортируйте аудиофайл. Для ответов и живого диалога подключите AI.</p>
      <div className="first-run-panel">
        <div className="setting-row"><div><strong><AudioLines size={17} aria-hidden/> Распознавание речи</strong>
          <p>{local ? 'TinyASR Local работает на компьютере без сети' : stt?.name || 'Выберите движок в настройках'}</p></div></div>
        <div className="setting-row"><div><strong><Volume2 size={17} aria-hidden/> Озвучивание</strong>
          <p>{voice?.name || 'Системный голос Windows при наличии'}</p></div></div>
        <div className="setting-row"><div><strong><Sparkles size={17} aria-hidden/> AI</strong>
          <p>{hasModel ? 'Модель выбрана' : 'Не настроен. Запись и локальное распознавание доступны.'}</p></div></div>
      </div>
    </div>
    <footer><Button onClick={()=>close(true)}>Продолжить без AI</Button><div className="spacer"/>
      <Button variant="primary" onClick={()=>{close(true);visit('profiles')}}>Подключить AI</Button></footer>
  </Dialog>
}
