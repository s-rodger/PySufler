import { useEffect, useLayoutEffect, useId, useRef, useState, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown, CircleHelp, Search, X } from 'lucide-react'

export function TooltipButton({title,children,buttonRef,clippedOnly,...props}:React.ButtonHTMLAttributes<HTMLButtonElement> & {
  buttonRef?:RefObject<HTMLButtonElement|null>; clippedOnly?:boolean
}){
  const local=useRef<HTMLButtonElement>(null),id=useId()
  const reference=buttonRef||local
  const [visible,setVisible]=useState(false)
  const tip=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    if(!visible || !title || !tip.current || !reference.current) return
    if(document.querySelector('.popover') || (document.querySelector('.modal')&&!reference.current.closest('.modal'))){setVisible(false);return}
    const caption=reference.current.querySelector('span')
    if(clippedOnly && caption && caption.scrollWidth<=caption.clientWidth){setVisible(false);return}
    const box=reference.current.getBoundingClientRect(), node=tip.current
    const x=box.left+(box.width-node.offsetWidth)/2, h=node.offsetHeight
    const bottom=innerHeight-h-8
    node.style.left=Math.max(8,Math.min(x,innerWidth-node.offsetWidth-8))+'px'
    node.style.top=Math.max(8,Math.min(bottom,box.bottom+7<=bottom?box.bottom+7:box.top-h-7))+'px'
    const hide=()=>setVisible(false)
    const keys=(event: KeyboardEvent)=>{if(event.key==='Escape')hide()}
    window.addEventListener('scroll',hide,true)
    window.addEventListener('resize',hide)
    window.addEventListener('keydown',keys,true)
    window.addEventListener('pointerdown',hide,true)
    return ()=>{window.removeEventListener('scroll',hide,true);window.removeEventListener('resize',hide);window.removeEventListener('keydown',keys,true);window.removeEventListener('pointerdown',hide,true)}
  },[visible,title,reference,clippedOnly])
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
export function IconButton({ label, children, className = '', ...props }: React.ButtonHTMLAttributes<HTMLButtonElement> & {label: string}) {
  return <TooltipButton className={`icon-button ${className}`} title={label} aria-label={label} {...props}>{children}</TooltipButton>
}
export function Toggle({ checked, onChange, label, title, disabled = false }: {checked: boolean; onChange: (v: boolean) => void; label: string; title?: string; disabled?: boolean}) {
  return <TooltipButton type="button" className={`toggle ${checked ? 'on' : ''}`} role="switch" aria-checked={checked} aria-label={label} title={title||label} disabled={disabled} onClick={() => onChange(!checked)}><span /></TooltipButton>
}
export function Field({ label, hint, help, children }: {label: string; hint?: string; help?: string; children: ReactNode}) {
  const field = <label className="field"><span className="field-label">{label}</span>{children}{hint && <span className="hint">{hint}</span>}</label>
  return help ? <div className="field-with-help">{field}
    <TooltipButton type="button" className="field-help" title={help} aria-label={`Справка: ${label}`}><CircleHelp size={15}/></TooltipButton>
  </div> : field
}
export function Section({ title, description, children, action }: { title: string; description?: string; children: ReactNode; action?: ReactNode }) {
  return <section className="section-card"><header className="section-heading"><div><h2>{title}</h2>{description && <p>{description}</p>}</div>{action}</header>{children}</section>
}
type DialogProps = {
  title:string; children:ReactNode; onClose:()=>void
  label?:string; closeLabel?:string; className?:string
}

export function Dialog({title,children,onClose,label=title,closeLabel='Закрыть диалог',className=''}:DialogProps) {
  const ref = useRef<HTMLDivElement>(null), cancel = useRef(onClose)
  cancel.current = onClose
  useLayoutEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    const node = ref.current!
    const controls = () => Array.from(node.querySelectorAll<HTMLElement>(
      'button:enabled,input:enabled,select:enabled,textarea:enabled,a[href],[tabindex="0"]'))
      .filter(control => !control.closest('[hidden]') && control.getAttribute('tabindex') !== '-1')
    const isTop = () => Array.from(document.querySelectorAll('[aria-modal=true]')).at(-1) === node
    const primary = node.querySelector<HTMLElement>('footer button:enabled')
    // Keep a long confirmation at its beginning, with the cancel action first.
    if (node.scrollHeight > node.clientHeight) node.focus({preventScroll:true})
    else (primary ?? node).focus({preventScroll:true})
    const handler = (e: KeyboardEvent) => {
      if (!isTop() || document.querySelector('.popover'))return
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        cancel.current()
      } else if (e.key === 'Tab') {
        const buttons = controls()
        const first = buttons[0], last = buttons[buttons.length - 1]
        const current = document.activeElement
        if (!buttons.length || !node.contains(current) || current === node ||
            (e.shiftKey ? current===first : current===last)) {
          e.preventDefault()
          const next = e.shiftKey ? last : first
          next?.focus()
        }
      }
    }
    document.addEventListener('keydown', handler, true)
    return () => {
      document.removeEventListener('keydown', handler, true)
      if (previous?.isConnected) previous.focus({preventScroll:true})
    }
  }, [])
  return createPortal(<div className="modal-backdrop" onClick={e=>{
    if(e.currentTarget===e.target)onClose()
  }}>
    <div ref={ref} className={('modal '+className).trim()} tabIndex={-1}
      role="dialog" aria-modal="true" aria-label={label}>
      <header><h2>{title}</h2><IconButton label={closeLabel} onClick={onClose}><X size={18}/></IconButton></header>
      {children}
    </div>
  </div>, document.body)
}

export function Confirm({ title, children, onCancel, onConfirm, confirm = 'Подтвердить', variant = 'danger' }: {title: string; children: ReactNode; onCancel: () => void; onConfirm: () => void; confirm?: string; variant?:'primary'|'danger'}) {
  return <Dialog title={title} onClose={onCancel}>
    <div className="modal-content">{children}</div>
    <footer><Button onClick={onCancel}>Отмена</Button><Button variant={variant} onClick={onConfirm}>{confirm}</Button></footer>
  </Dialog>
}
export interface Option { id: string; label: string; description?: string; icon?:ReactNode }
export function Combo({ value, options, onChange, label, searchable = false, disabled = false }: {value: string; options: Option[]; onChange: (v: string) => void; label: string; searchable?: boolean; disabled?: boolean}) {
  const [open, setOpen] = useState(false), [query, setQuery] = useState('')
  const trigger = useRef<HTMLButtonElement>(null), popover = useRef<HTMLDivElement>(null)
  const selected = options.find(o => o.id === value)
  const showSearch = options.length > 1 && (searchable || options.length > 7)
  const filter = query.trim().toLocaleLowerCase()
  const filtered = filter ? options.filter(o =>
    [o.id,o.label,o.description].some(v=>v?.toLocaleLowerCase().includes(filter))) : options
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
      const topEdge=inset+gap, bottomEdge=innerHeight-inset-gap
      const clampY=(y:number)=>Math.max(topEdge,Math.min(y,bottomEdge))
      const anchorTop=clampY(rect.top), anchorBottom=clampY(rect.bottom)
      const below=innerHeight-anchorBottom-gap-inset, above=anchorTop-gap-inset
      const desired=Math.min(node.querySelector('.options')?.scrollHeight||0,254)+(showSearch?62:14)
      const upwards=below<desired && above>below
      const width=Math.min(Math.max(rect.width,showSearch?380:280),innerWidth-2*inset)
      const left=Math.max(inset, Math.min(rect.left,innerWidth-width-inset))
      Object.assign(node.style, {
        left:left+'px', width:width+'px',
        maxHeight:Math.max(1,upwards?above:below)+'px',
        top:upwards?'auto':(anchorBottom+gap)+'px',
        bottom:upwards?(innerHeight-anchorTop+gap)+'px':'auto',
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
  }, [open, disabled, options.length,showSearch])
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
      if((e.key==='ArrowDown'||e.key==='ArrowUp')&&list.length){
        e.preventDefault()
        focus(list[at<0?(e.key==='ArrowDown'?0:list.length-1):(at+(e.key==='ArrowDown'?1:-1)+list.length)%list.length])
      }
      if(at>=0&&(e.key==='Home'||e.key==='End')){e.preventDefault();focus(e.key==='Home'?list[0]:list[list.length-1])}
    }
    document.addEventListener('pointerdown',outside,true)
    document.addEventListener('focusin',outside,true)
    document.addEventListener('click',outside,true)
    document.addEventListener('keydown',keyboard,true)
    return ()=>{clearTimeout(timer);document.removeEventListener('pointerdown',outside,true);document.removeEventListener('focusin',outside,true);document.removeEventListener('click',outside,true);document.removeEventListener('keydown',keyboard,true)}
  },[open,disabled])
  const expand=()=>{setQuery('');setOpen(true)}
  return <><TooltipButton buttonRef={trigger} clippedOnly className="combo" type="button" aria-label={label} aria-haspopup="listbox"
    aria-expanded={open} aria-controls={open?listId:undefined} disabled={disabled} title={open?undefined:selected?.label || value} aria-description={selected?.label || value}
    onClick={()=>open?close():expand()} onKeyDown={e=>{if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();expand()}}}>
    <span>{selected?.label || value || 'Выберите'}</span><ChevronDown size={15}/></TooltipButton>
    {open && !disabled && createPortal(<div ref={popover} className="popover" onClick={e=>e.stopPropagation()}>
      {showSearch&&<div className="search small"><Search size={16}/><input aria-label={`Поиск: ${label}`} aria-controls={listId} placeholder="Поиск…" value={query} onChange={e=>{setQuery(e.target.value);const list=popover.current?.querySelector('.options');if(list)list.scrollTop=0}}/></div>}
      <div id={listId} role="listbox" aria-label={label} className="options">
        {filtered.map(option=><button type="button" key={option.id} role="option" aria-selected={value===option.id}
          onClick={()=>{onChange(option.id);close()}}>
          {option.icon}<span><strong>{option.label}</strong>{option.description&&<small>{option.description}</small>}</span>
          {value===option.id&&<Check size={15}/>}</button>)}
        {!filtered.length&&<p className="empty-inline" role="status">Ничего не найдено</p>}
      </div>
    </div>,document.body)}</>
}
