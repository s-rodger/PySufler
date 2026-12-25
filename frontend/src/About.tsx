import { useEffect, useRef } from 'react'
import { X } from 'lucide-react'
import { createPortal } from 'react-dom'
import { Button, IconButton } from './components'
import brand from '../../assets/brand/pysufler-mark.svg'

export interface BuildInfo {version:string;commit:string;built_at:string}
export function AboutDetails({info}:{info?:BuildInfo}) {
  const date=info?.built_at?new Date(info.built_at):null
  return <dl className="about-details"><div><dt>Версия</dt><dd>{info?.version||'2.0 preview'}</dd></div><div><dt>Commit</dt><dd className="build-commit">{info?.commit||'из исходников'}</dd></div><div><dt>Дата сборки</dt><dd>{date&&!Number.isNaN(date.valueOf())?date.toLocaleString('ru-RU',{dateStyle:'medium',timeStyle:'short'}):'—'}</dd></div></dl>
}
export function AboutDialog({info,onClose}:{info?:BuildInfo;onClose:()=>void}) {
  const container=useRef<HTMLDivElement>(null)
  useEffect(()=>{
    const previous=document.activeElement as HTMLElement|null
    container.current?.querySelector<HTMLButtonElement>('button')?.focus()
    const keys=(event:KeyboardEvent)=>{
      if(event.key==='Escape'){event.preventDefault();event.stopPropagation();onClose()}
      if(event.key==='Tab'){
        const buttons=container.current?.querySelectorAll<HTMLButtonElement>('button');if(!buttons?.length)return
        const first=buttons[0],last=buttons[buttons.length-1]
        if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus()}
        else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus()}
      }
    }
    document.addEventListener('keydown',keys,true)
    return()=>{document.removeEventListener('keydown',keys,true);previous?.focus()}
  },[onClose])
  return createPortal(<div className="modal-backdrop"><div ref={container} className="modal about-dialog" role="dialog" aria-modal="true" aria-label="О программе PySufler"><header><h2>О программе</h2><IconButton label="Закрыть сведения о программе" onClick={onClose}><X size={18}/></IconButton></header><div className="about-brand"><img src={brand} alt=""/><div><strong>Py<span>Sufler</span></strong><p>Персональный AI-помощник</p></div></div><AboutDetails info={info}/><p className="hint">Whisper и LLM подключаются отдельно.</p><footer><Button onClick={onClose}>Готово</Button></footer></div></div>,document.body)
}
