import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import type { VoiceProfile, SpeechState } from './types'
import { Voice } from './Voice'
import { ownerURL, demoURL, tuning } from './HomeVoice'

const base:VoiceProfile={id:'owner',name:'Образец',engine:'xtts',url:ownerURL,model:'xtts-v2',voice:'',device:'',
  volume:60,speed:1,auto:false,virtual:false,pcm_stream:true,pcm_rate:24000,samples:2,...tuning}
const state:SpeechState={active:'owner',profiles:[base],message:'Готово',state:'idle',devices:[],
  sampleIds:['x','y'],sampleInfo:[{id:'x',seconds:8},{id:'y',seconds:7.5}],
  home:{state:'online',managed:true,checking:false,device:'GPU',pcm:true,voices:['demo-ruslan'],message:'XTTS-v2 готов'}}

function openWizard(){
  fireEvent.click(screen.getByRole('button',{name:'Мастер голоса'}))
  fireEvent.click(screen.getByRole('button',{name:/Продолжить/}))
}

describe('XTTS через SSH',()=>{
  it('uses native SSH actions and never asks for passwords in the renderer',()=>{
    const send=vi.fn(async()=>true)
    const {rerender}=render(<Voice speech={{...state,home:{state:'offline',managed:false,message:'Отключён',checking:false}}} send={send}/>)
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Дополнительные параметры'}),{button:0})
    fireEvent.change(screen.getByLabelText('Профиль OpenSSH'),{target:{value:'speech-fixture'}})
    fireEvent.click(screen.getByRole('button',{name:'Подключить SSH'}))
    expect(send).toHaveBeenLastCalledWith('speech:connect',{alias:'speech-fixture',port:8019})
    expect(document.querySelector('input[type=password]')).toBeNull()
    rerender(<Voice speech={state} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Проверить состояние XTTS'}))
    expect(send).toHaveBeenLastCalledWith('speech:health')
    fireEvent.click(screen.getByRole('button',{name:'Отключить'}))
    expect(send).toHaveBeenLastCalledWith('speech:disconnect')
  })
  it('does not expose home actions in work mode',()=>{
    render(<Voice speech={{...state,work:true}} send={vi.fn(async()=>true)}/>)
    expect(screen.queryByText('Мастер голоса')).toBeNull()
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Дополнительные параметры'}),{button:0})
    expect(screen.queryByText('Подключить SSH')).toBeNull()
    expect((screen.getByRole('button',{name:'Прослушать'}) as HTMLButtonElement).disabled).toBe(true)
  })
  it('creates a personal profile without switching on auto playback or virtual output',async()=>{
    const send=vi.fn(async()=>true)
    render(<Voice speech={state} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Мастер голоса'}))
    fireEvent.change(screen.getByLabelText('Название голосового профиля'),{target:{value:'Голос для теста'}})
    fireEvent.click(screen.getByRole('button',{name:'Создать профиль'}))
    await waitFor(()=>expect(send).toHaveBeenCalledWith('speech:save',expect.objectContaining({
      name:'Голос для теста',engine:'xtts',url:ownerURL,auto:false,virtual:false,pcm_stream:true,
    })))
  })
  it('requires consent, allows replacement and cancels recording on navigation',async()=>{
    const send=vi.fn(async()=>true)
    const {rerender,unmount}=render(<Voice speech={state} send={send}/>)
    openWizard()
    fireEvent.click(screen.getByRole('button',{name:'Перезаписать образец 2'}))
    const record=screen.getByRole('button',{name:'Записать фразу'})
    expect((record as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole('switch',{name:'Согласие на использование своего голоса'}))
    fireEvent.click(record)
    await waitFor(()=>expect(send).toHaveBeenCalledWith('speech:recordStart',{consent:true,guided:true,device:null,replace:'y'}))
    rerender(<Voice speech={{...state,recordingSample:true,recordingSeconds:4}} send={send}/>)
    expect((screen.getByRole('button',{name:'Сохранить запись'}) as HTMLButtonElement).disabled).toBe(true)
    rerender(<Voice speech={{...state,recordingSample:true,recordingSeconds:7}} send={send}/>)
    expect((screen.getByRole('button',{name:'Сохранить запись'}) as HTMLButtonElement).disabled).toBe(false)
    expect(send).not.toHaveBeenCalledWith('speech:recordCancel')
    unmount()
    expect(send).toHaveBeenCalledWith('speech:recordCancel')
  })
  it('guides the second recording without replacing the first sample',async()=>{
    const send=vi.fn(async()=>true)
    render(<Voice speech={{...state,profiles:[{...base,samples:1}],sampleIds:['x']}} send={send}/>)
    openWizard()
    expect(screen.getByText(/Сохранена одна фраза/)).toBeTruthy()
    expect((screen.getByRole('button',{name:'Сравнить голос'}) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole('switch',{name:'Согласие на использование своего голоса'}))
    fireEvent.click(screen.getByRole('button',{name:'Записать фразу'}))
    await waitFor(()=>expect(send).toHaveBeenLastCalledWith('speech:recordStart',{consent:true,guided:true,device:null}))
  })
  it('compares A and B on demand, without triggering automatic synthesis',()=>{
    const send=vi.fn(async()=>true)
    render(<Voice speech={state} send={send}/>)
    openWizard()
    fireEvent.click(screen.getByRole('button',{name:'Сравнить голос'}))
    expect(send).not.toHaveBeenCalledWith('speech:test',expect.anything())
    fireEvent.click(screen.getByRole('button',{name:'А · Моя запись'}))
    expect(send).toHaveBeenLastCalledWith('speech:samplePlay',{id:'x'})
    fireEvent.change(screen.getByLabelText('Текст для сравнения'),{target:{value:'Другой текст'}})
    fireEvent.click(screen.getByRole('button',{name:'Б · Синтез XTTS'}))
    expect(send).toHaveBeenLastCalledWith('speech:test',{text:'Другой текст'})
  })
  it('uses demo API with selected parameters, no owner sample',()=>{
    const send=vi.fn(async()=>true)
    render(<Voice speech={state} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Демо XTTS'}))
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Дополнительные параметры'}),{button:0})
    fireEvent.change(screen.getByLabelText('Пауза между предложениями'),{target:{value:'350'}})
    fireEvent.click(screen.getByRole('button',{name:'Прослушать'}))
    expect(send).toHaveBeenLastCalledWith('speech:test',expect.objectContaining({profile:expect.objectContaining({
      engine:'http',url:demoURL,voice:'demo-ruslan',samples:0,model:'xtts-v2',pause_ms:350
    })}))
  })
})
