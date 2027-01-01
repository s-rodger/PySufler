import type { LucideIcon } from 'lucide-react'

export function ProviderTile({icon: Icon, title, detail, status, tone='neutral', onClick, disabled=false}: {
  icon:LucideIcon; title:string; detail:string; status?:string; tone?:'neutral'|'ready'|'warning'
  onClick:()=>void; disabled?:boolean
}) {
  return <button type="button" className="provider-tile" aria-label={title} aria-description={status?`${detail} · ${status}`:detail} disabled={disabled} onClick={onClick}>
    <span className="provider-tile-top"><span className="surface-icon"><Icon size={21}/></span>
      {status&&<span className={`surface-state ${tone}`}>{status}</span>}</span>
    <strong>{title}</strong><small>{detail}</small>
  </button>
}
