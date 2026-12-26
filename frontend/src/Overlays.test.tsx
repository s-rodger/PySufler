import { useState } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { Combo, Confirm, Dialog, TooltipButton } from './components'

const choices=Array.from({length:10},(_,i)=>({id:'in-'+i,label:'Вход '+i,description:'Канал '+i}))

describe('Доступные всплывающие элементы',()=>{
  it('searches devices by label, id or description and restores the trigger on Escape',async()=>{
    const pick=vi.fn()
    render(<Combo label="Источник" value="in-0" options={choices} onChange={pick}/>)
    const button=screen.getByRole('button')
    fireEvent.keyDown(button,{key:'ArrowDown'})
    const box=screen.getByRole('textbox')
    await waitFor(()=>expect(document.activeElement).toBe(box))
    for(const text of ['Вход 6','IN-6','канал 6']){
      fireEvent.change(box,{target:{value:text}})
      expect(screen.getAllByRole('option')).toHaveLength(1)
      expect(screen.getByRole('option').textContent).toContain('Вход 6')
    }
    fireEvent.change(box,{target:{value:'нет такого'}})
    expect(screen.getByRole('status').textContent).toContain('не найдено')
    fireEvent.keyDown(box,{key:'Enter'})
    expect(pick).not.toHaveBeenCalled()
    fireEvent.keyDown(box,{key:'Escape'})
    expect(document.activeElement).toBe(button)
    expect(screen.queryByRole('listbox')).toBeNull()
  })
  it('uses the upward portal at the bottom and repositions after a resize',()=>{
    render(<div style={{overflow:'hidden'}}><Combo label="Модель" value="in-1" options={choices} onChange={vi.fn()}/></div>)
    const button=screen.getByRole('button')
    const bounds=vi.spyOn(button,'getBoundingClientRect')
    bounds.mockReturnValue(new DOMRect(window.innerWidth-50,window.innerHeight-50,50,40))
    fireEvent.click(button)
    const popup=screen.getByRole('listbox').parentElement!
    expect(popup.parentElement).toBe(document.body)
    expect(popup.dataset.side).toBe('top')
    expect(parseFloat(popup.style.width)+parseFloat(popup.style.left)).toBeLessThan(window.innerWidth)
    bounds.mockReturnValue(new DOMRect(8,10,120,40))
    fireEvent(window,new Event('resize'))
    expect(popup.dataset.side).toBe('bottom')
    expect(parseFloat(popup.style.left)).toBeGreaterThanOrEqual(8)
  })
  it('dismisses the list before closing an enclosing dialog',()=>{
    const dismiss=vi.fn()
    render(<Dialog title="Диалог" onClose={dismiss}>
      <Combo label="Дорожка" value="in-1" options={choices} onChange={vi.fn()}/></Dialog>)
    fireEvent.click(screen.getByRole('button',{name:'Дорожка'}))
    fireEvent.keyDown(screen.getByRole('textbox'),{key:'Escape'})
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(dismiss).not.toHaveBeenCalled()
    fireEvent.keyDown(document,{key:'Escape'})
    expect(dismiss).toHaveBeenCalledTimes(1)
  })
  it('keeps focus inside and cancels without sending on a backdrop click',()=>{
    const submit=vi.fn()
    function Host(){
      const [open,setOpen]=useState(false)
      return <><button onClick={()=>setOpen(true)}>Открыть</button>
        {open&&<Confirm title="Отправить?" onConfirm={submit} onCancel={()=>setOpen(false)}>Текст</Confirm>}</>
    }
    render(<Host/>)
    const open=screen.getByText('Открыть')
    open.focus();fireEvent.click(open)
    expect(document.activeElement).toBe(screen.getByText('Отмена'))
    const last=screen.getByText('Подтвердить')
    last.focus()
    fireEvent.keyDown(last,{key:'Tab'})
    const first=screen.getByLabelText('Закрыть диалог')
    expect(document.activeElement).toBe(first)
    fireEvent.keyDown(first,{key:'Tab',shiftKey:true})
    expect(document.activeElement).toBe(last)
    fireEvent.click(screen.getByRole('dialog').parentElement!)
    expect(submit).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.activeElement).toBe(open)
  })
  it('hides the tooltip on Escape or scroll without changing the action',()=>{
    const click=vi.fn()
    render(<TooltipButton title="Весь заголовок" onClick={click}>Действие</TooltipButton>)
    const button=screen.getByRole('button')
    fireEvent.mouseEnter(button)
    expect(button.getAttribute('aria-describedby')).toBe(screen.getByRole('tooltip').id)
    fireEvent.keyDown(window,{key:'Escape'})
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.mouseEnter(button)
    fireEvent.scroll(document)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(button)
    expect(click).toHaveBeenCalledTimes(1)
  })
})
