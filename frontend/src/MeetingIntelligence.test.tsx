import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ArchivedIntelligence, LiveIntelligence } from './MeetingIntelligence'
import type { MeetingEvent, MeetingFile } from './types'

const event:MeetingEvent={id:'review-1',kind:'decision',text:'Решили сохранить журнал.',confirmed:false,
  ref:{id:'1:mic:0',index:0,quote:'Решили сохранить журнал.',at:18.4,source:'mic'}}

describe('Meeting intelligence',()=>{
  it('runs a quick question locally and requires an explicit confirmation for fresh status',()=>{
    const send=vi.fn().mockResolvedValue(true)
    render(<LiveIntelligence digest={{events:[event],tasks:['DEMO-12'],selected:'DEMO-12',highlights:[event],turns:1}}
      compact={true} recording={true} processing={false} busy={false} send={send} onMic={vi.fn()}/>)
    fireEvent.click(screen.getByRole('button',{name:'Сводка встречи'}))
    const dialog=screen.getByRole('dialog',{name:'Сводка текущей встречи'})
    fireEvent.click(within(dialog).getByRole('button',{name:'Какие решения приняли?'}))
    expect(send).toHaveBeenLastCalledWith('intelligence:ask',{question:'Какие решения приняли?'})
    fireEvent.click(screen.getByRole('button',{name:'Сводка встречи'}))
    fireEvent.click(screen.getByRole('button',{name:'Актуальный статус'}))
    expect(send).toHaveBeenCalledTimes(1)
    fireEvent.click(within(screen.getByRole('dialog',{name:'Запросить статус задачи?'})).getByRole('button',{name:'Проверить'}))
    expect(send).toHaveBeenLastCalledWith('intelligence:status',{confirmed:true})
  })

  it('publishes only explicitly selected archived evidence and links to the original segment',()=>{
    const action=vi.fn().mockResolvedValue(true),play=vi.fn()
    const item:MeetingFile={id:'demo',title:'Тест',status:'ready',date:'2026-01-01',duration:30,tracks:{mic:'mic.wav'},
      participants:[],segments:[{text:event.text,speaker:'',at:18.4,start:18.4,end:21}],warnings:[],
      diarized:false,selection:'mic',intelligence:[event,{...event,id:'already',confirmed:true}]}
    render(<ArchivedIntelligence item={item} action={action} play={play} busy={false} canPlay={true}/>)
    fireEvent.click(screen.getByText('Итоговая сводка и проверка сведений'))
    const initial=screen.getByRole('button',{name:'Подтвердить в памяти'})
    expect(initial).toHaveProperty('disabled',true)
    fireEvent.click(screen.getByRole('switch',{name:'Выбрать: Решили сохранить журнал.'}))
    fireEvent.click(screen.getAllByText('Реплика · 00:18 · MIC')[0])
    fireEvent.click(screen.getAllByRole('button',{name:'К месту в записи'})[0])
    expect(play).toHaveBeenCalledWith(0)
    fireEvent.click(screen.getByRole('button',{name:/Подтвердить в памяти/}))
    expect(action).not.toHaveBeenCalled()
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Добавить'}))
    expect(action).toHaveBeenLastCalledWith('intelligencePublish',{ids:['review-1'],confirmed:true})
  })
})
