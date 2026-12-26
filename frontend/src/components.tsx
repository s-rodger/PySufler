import { useEffect, useLayoutEffect, useId, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown, Search, X } from 'lucide-react'

function TooltipButton({title,children,...props}:React.ButtonHTMLAttributes<HTMLButtonElement>){
  const reference=useRef<HTMLButtonElement>(null),id=useId()
  const [visible,setVisible]=useState(false)
  const tip=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    if(!visible || !title || !tip.current || !reference.current) return
    const box=reference.current.getBoundingClientRect(), node=tip.current
    const x=box.left+(box.width-node.offsetWidth)/2, h=node.offsetHeight
    node.style.left=Math.max(8,Math.min(x,innerWidth-node.offsetWidth-8))+'px'
    node.style.top=Math.max(8,box.bottom+h+15<=innerHeight?box.bottom+7:box.top-h-7)+'px'
    const hide=()=>setVisible(false)
    const keys=(event: KeyboardEvent)=>{if(event.key==='Escape')hide()}
    window.addEventListener('scroll',hide,true)
    window.addEventListener('resize',hide)
    window.addEventListener('keydown',keys,true)
    return ()=>{window.removeEventListener('scroll',hide,true);window.removeEventListener('resize',hide);window.removeEventListener('keydown',keys,true)}
  },[visible,title])
  return <><button {...props} ref={reference} aria-describedby={visible&&title?id:undefined}
    onMouseEnter={e=>{props.onMouseEnter?.(e);if(title)setVisible(true)}}
    onFocus={e=>{props.onFocus?.(e);if(title)setVisible(true)}}
    onClick={e=>{setVisible(false);props.onClick?.(e)}}
    onMouseLeave={e=>{props.onMouseLeave?.(e);setVisible(false)}}
    onBlur={e=>{props.onBlur?.(e);setVisible(false)}}>{children}</button>
    {visible&&title&&createPortal(<div ref={tip} className="app-tooltip" role="tooltip" id={id}>{title}</div>,document.body)}</>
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
export function Confirm({ title, children, onCancel, onConfirm, confirm = 'Подтвердить', variant = 'danger' }: {title: string; children: ReactNode; onCancel: () => void; onConfirm: () => void; confirm?: string; variant?:'primary'|'danger'}) {
  const ref = useRef<HTMLDivElement>(null), cancel = useRef(onCancel)
  cancel.current = onCancel
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    ref.current?.querySelector<HTMLButtonElement>('footer button')?.focus()
    const handler = (e: KeyboardEvent) => {
      if (document.querySelector('.popover'))return
      if (e.key === 'Escape') { e.stopPropagation(); cancel.current() }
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
  }, [])
  return createPortal(<div className="modal-backdrop"><div ref={ref} className="modal" role="dialog" aria-modal="true" aria-label={title}><header><h2>{title}</h2><IconButton label="Закрыть диалог" onClick={onCancel}><X size={18}/></IconButton></header><div className="modal-content">{children}</div><footer><Button onClick={onCancel}>Отмена</Button><Button variant={variant} onClick={onConfirm}>{confirm}</Button></footer></div></div>, document.body)
}
export interface Option { id: string; label: string; description?: string }
export function Combo({ value, options, onChange, label, searchable = false, disabled = false }: {value: string; options: Option[]; onChange: (v: string) => void; label: string; searchable?: boolean; disabled?: boolean}) {
  const [open, setOpen] = useState(false), [query, setQuery] = useState('')
  const trigger = useRef<HTMLButtonElement>(null), popover = useRef<HTMLDivElement>(null)
  const selected = options.find(o => o.id === value)
  const filtered = options.filter(o => `${o.label} ${o.description || ''}`.toLowerCase().includes(query.toLowerCase()))
  const listId = useId()
  const close = (focus=true) => {
    setOpen(false)
    if(focus) trigger.current?.focus({preventScroll:true})
  }
  useLayoutEffect(() => {
    if (!open || disabled) return
    const anchor=trigger.current, node=popover.current
    if(!anchor || !node)return
    function position() {
      if(!anchor || !node)return
      const rect=anchor.getBoundingClientRect(), gap=6, inset=10
      const below=innerHeight-rect.bottom-gap-inset, above=rect.top-gap-inset
      const upwards=below<Math.min(315,node.scrollHeight+14) && above>below
      const width=Math.min(Math.max(rect.width,280), innerWidth-2*inset)
      const left=Math.max(inset, Math.min(rect.left,innerWidth-width-inset))
      Object.assign(node.style, {
        left:left+'px', width:width+'px',
        maxHeight:Math.max(1,upwards?above:below)+'px',
        top:upwards?'auto':(rect.bottom+gap)+'px',
        bottom:upwards?(innerHeight-rect.top+gap)+'px':'auto',
      })
      node.dataset.side=upwards?'top':'bottom'
    }
    const scroll=(e:Event)=>{
      if(e.target instanceof Node && node.contains(e.target))return
      if(e.target instanceof Element && e.target.contains(anchor)) {
        const a=anchor.getBoundingClientRect(), viewport=e.target.getBoundingClientRect()
        if(a.bottom<=viewport.top||a.top>=viewport.bottom) {close(false);return}
      }
      position()
    }
    position()
    const observer = typeof ResizeObserver==='undefined'?null:new ResizeObserver(position)
    observer?.observe(anchor)
    window.addEventListener('resize',position)
    window.addEventListener('scroll',scroll,true)
    return ()=>{observer?.disconnect();window.removeEventListener('resize',position);window.removeEventListener('scroll',scroll,true)}
  }, [open, disabled, options.length])
  useEffect(() => {
    if (!open) return
    if(disabled){close(false);return}
    const node=popover.current
    const items=()=>Array.from(node?.querySelectorAll<HTMLButtonElement>('[role=option]') || [])
    const focus=(item?:HTMLElement|null)=>{
      item?.focus({preventScroll:true})
      item?.scrollIntoView?.({block:'nearest'})
    }
    const timer=setTimeout(()=>{
      focus(node?.querySelector<HTMLInputElement>('input') || node?.querySelector<HTMLElement>('[aria-selected=true]') || items()[0])
    },0)
    const outside = (e:Event) => {
      if(!node?.contains(e.target as Node)&&!trigger.current?.contains(e.target as Node))close(false)
    }
    const keyboard=(e:KeyboardEvent)=>{
      const list=items(), at=list.indexOf(document.activeElement as HTMLButtonElement)
      if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();return}
      if(e.key==='Tab'){close();return}
      if(e.key==='Enter'&&at<0){e.preventDefault();list[0]?.click();return}
      if(e.key==='ArrowDown'||e.key==='ArrowUp'){
        e.preventDefault()
        focus(list[at<0?(e.key==='ArrowDown'?0:list.length-1):(at+(e.key==='ArrowDown'?1:-1)+list.length)%list.length])
      }
      if(at>=0&&(e.key==='Home'||e.key==='End')){e.preventDefault();focus(e.key==='Home'?list[0]:list[list.length-1])}
    }
    document.addEventListener('pointerdown',outside,true)
    document.addEventListener('focusin',outside,true)
    document.addEventListener('keydown',keyboard,true)
    return ()=>{clearTimeout(timer);document.removeEventListener('pointerdown',outside,true);document.removeEventListener('focusin',outside,true);document.removeEventListener('keydown',keyboard,true)}
  },[open,disabled])
  const expand=()=>{setQuery('');setOpen(true)}
  return <><button ref={trigger} className="combo" type="button" aria-label={label} aria-haspopup="listbox"
    aria-expanded={open} aria-controls={open?listId:undefined} disabled={disabled} title={selected?.label || value}
    onClick={()=>open?close():expand()} onKeyDown={e=>{if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();expand()}}}>
    <span>{selected?.label || value || 'Выберите'}</span><ChevronDown size={15}/></button>
    {open && !disabled && createPortal(<div ref={popover} className="popover" onClick={e=>e.stopPropagation()}>
      {searchable&&<div className="search small"><Search size={16}/><input aria-label={`Поиск: ${label}`} aria-controls={listId} placeholder="Поиск…" value={query} onChange={e=>setQuery(e.target.value)}/></div>}
      <div id={listId} role="listbox" aria-label={label} className="options">
        {filtered.map(option=><button type="button" key={option.id} role="option" aria-selected={value===option.id} title={option.label}
          onClick={()=>{onChange(option.id);close()}}>
          <span><strong>{option.label}</strong>{option.description&&<small>{option.description}</small>}</span>
          {value===option.id&&<Check size={15}/>}</button>)}
        {!filtered.length&&<p className="empty-inline" role="status">Ничего не найдено</p>}
      </div>
    </div>,document.body)}</>
}
