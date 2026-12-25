import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown, Search, X } from 'lucide-react'

function TooltipButton({title,children,...props}:React.ButtonHTMLAttributes<HTMLButtonElement>){
  const reference=useRef<HTMLButtonElement>(null),id=useId()
  const [position,setPosition]=useState<{left:number;top:number}|null>(null)
  const show=()=>{const r=reference.current?.getBoundingClientRect();if(title&&r)setPosition({left:Math.max(10,Math.min(r.left,window.innerWidth-260)),top:Math.min(r.bottom+7,window.innerHeight-48)})}
  return <><button {...props} ref={reference} aria-describedby={position&&title?id:undefined} onMouseEnter={e=>{props.onMouseEnter?.(e);show()}} onFocus={e=>{props.onFocus?.(e);show()}} onMouseLeave={e=>{props.onMouseLeave?.(e);setPosition(null)}} onBlur={e=>{props.onBlur?.(e);setPosition(null)}}>{children}</button>{position&&title&&createPortal(<div className="app-tooltip" role="tooltip" id={id} style={position}>{title}</div>,document.body)}</>
}
export function Button({ children, variant = '', className = '', ...props }: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: string }) {
  return <TooltipButton className={`button ${variant} ${className}`} {...props}>{children}</TooltipButton>
}
export function IconButton({ label, children, ...props }: React.ButtonHTMLAttributes<HTMLButtonElement> & {label: string}) {
  return <TooltipButton className="icon-button" title={label} aria-label={label} {...props}>{children}</TooltipButton>
}
export function Toggle({ checked, onChange, label, title, disabled = false }: {checked: boolean; onChange: (v: boolean) => void; label: string; title?: string; disabled?: boolean}) {
  return <TooltipButton type="button" className={`toggle ${checked ? 'on' : ''}`} role="switch" aria-checked={checked} aria-label={label} title={title} disabled={disabled} onClick={() => onChange(!checked)}><span /></TooltipButton>
}
export function Field({ label, hint, children }: {label: string; hint?: string; children: ReactNode}) {
  return <label className="field"><span className="field-label">{label}</span>{children}{hint && <span className="hint">{hint}</span>}</label>
}
export function Section({ title, description, children, action }: { title: string; description?: string; children: ReactNode; action?: ReactNode }) {
  return <section className="section-card"><header className="section-heading"><div><h2>{title}</h2>{description && <p>{description}</p>}</div>{action}</header>{children}</section>
}
export function Confirm({ title, children, onCancel, onConfirm, confirm = 'Подтвердить' }: {title: string; children: ReactNode; onCancel: () => void; onConfirm: () => void; confirm?: string}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    ref.current?.querySelector<HTMLButtonElement>('button')?.focus()
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.stopPropagation(); onCancel() }
      if (e.key === 'Tab') {
        const controls = ref.current?.querySelectorAll<HTMLButtonElement>('button')
        if (!controls?.length) return
        const first = controls[0], last = controls[controls.length - 1]
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus() }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus() }
      }
    }
    document.addEventListener('keydown', handler, true)
    return () => { document.removeEventListener('keydown', handler, true); previous?.focus() }
  }, [onCancel])
  return createPortal(<div className="modal-backdrop"><div ref={ref} className="modal" role="dialog" aria-modal="true" aria-label={title}><header><h2>{title}</h2><IconButton label="Закрыть диалог" onClick={onCancel}><X size={18}/></IconButton></header><div className="modal-content">{children}</div><footer><Button onClick={onCancel}>Отмена</Button><Button variant="danger" onClick={onConfirm}>{confirm}</Button></footer></div></div>, document.body)
}
export interface Option { id: string; label: string; description?: string }
export function Combo({ value, options, onChange, label, searchable = false, disabled = false }: {value: string; options: Option[]; onChange: (v: string) => void; label: string; searchable?: boolean; disabled?: boolean}) {
  const [open, setOpen] = useState(false), [query, setQuery] = useState('')
  const trigger = useRef<HTMLButtonElement>(null), popover = useRef<HTMLDivElement>(null)
  const selected = options.find(o => o.id === value)
  const filtered = options.filter(o => `${o.label} ${o.description || ''}`.toLowerCase().includes(query.toLowerCase()))
  const rect = trigger.current?.getBoundingClientRect()
  const width = Math.min(Math.max(rect?.width || 260, 260), window.innerWidth - 24)
  useEffect(() => {
    if (!open) return
    setQuery('')
    const timer = setTimeout(() => popover.current?.querySelector<HTMLInputElement | HTMLButtonElement>('input,button')?.focus(), 0)
    const outside = (e: PointerEvent) => { if (!popover.current?.contains(e.target as Node) && !trigger.current?.contains(e.target as Node)) setOpen(false) }
    const keyboard = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); trigger.current?.focus() }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault()
        const items = Array.from(popover.current?.querySelectorAll<HTMLButtonElement>('[role=option]') || [])
        const index = items.indexOf(document.activeElement as HTMLButtonElement)
        items[(index + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus()
      }
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('keydown', keyboard, true)
    return () => { clearTimeout(timer); document.removeEventListener('pointerdown', outside); document.removeEventListener('keydown', keyboard, true) }
  }, [open])
  return <><button ref={trigger} className="combo" type="button" aria-label={label} aria-haspopup="listbox" aria-expanded={open} disabled={disabled} title={selected?.label || value} onClick={() => setOpen(!open)} onKeyDown={e => { if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true) } }}><span>{selected?.label || value || 'Выберите'}</span><ChevronDown size={15}/></button>{open && rect && createPortal(<div ref={popover} className="popover" style={{width, left: Math.max(12, Math.min(rect.left, window.innerWidth - width - 12)), top: Math.min(rect.bottom + 5, Math.max(12, window.innerHeight - 320))}}>
    {searchable && <div className="search small"><Search size={16}/><input aria-label={`Поиск: ${label}`} placeholder="Поиск…" value={query} onChange={e => setQuery(e.target.value)}/></div>}
    <div role="listbox" aria-label={label} className="options">{filtered.map(option => <button key={option.id} role="option" aria-selected={value === option.id} title={option.label} onClick={() => { onChange(option.id); setOpen(false); trigger.current?.focus() }}><span><strong>{option.label}</strong>{option.description && <small>{option.description}</small>}</span>{value === option.id && <Check size={15}/>}</button>)}{!filtered.length && <p className="empty-inline">Ничего не найдено</p>}</div>
    </div>, document.body)}</>
}
