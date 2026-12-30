import { Activity, RefreshCw } from 'lucide-react'
import { Button } from './components'
import type { State, Send } from './types'

export function sourceState(selected:boolean,opened:boolean,level:number,recording:boolean) {
  return opened?(level>0?'Есть сигнал':'Поток открыт'):selected?(recording?'Нет потока':'Выбран'):'Выключен'
}
export function ServiceStatus({state,send,check=false}:{state:State;send:Send;check?:boolean}) {
  const stt=state.stt||{state:'idle',message:'Не проверено',seconds:null}
  const ai=state.ai
  const message=state.generating&&ai?.state!=='processing'&&ai?.state!=='generating'?'Генерация':ai?.message||'Готов'
  return <div className="service-status"><span className={stt.state==='error'?'failed':''}><Activity size={14}/><b>STT</b> {stt.message}{stt.seconds!=null&&` · ${stt.seconds.toLocaleString('ru-RU')} с`}</span><span><b>AI</b> {message}{!state.generating&&ai?.seconds!=null&&` · ${ai.seconds.toLocaleString('ru-RU')} с`}</span>{check&&<Button disabled={state.audio.recording||stt.state==='checking'} onClick={()=>void send('stt:check')}><RefreshCw size={14} className={stt.state==='checking'?'spin':''}/>Проверить STT</Button>}</div>
}
