import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { SpeechState, VoiceProfile } from './types'
import { SpeechControls, Voice } from './Voice'

const profile: VoiceProfile = {
  id:'windows', name:'Голос Windows', engine:'windows', url:'', model:'', voice:'',
  device:'', volume:70, speed:1, auto:false, virtual:false, pcm_stream:false, pcm_rate:24000, samples:0,
}
const speech: SpeechState = {active:'windows', profiles:[profile], message:'Готово', state:'idle',devices:[]}

describe('Voice workspace',()=>{
  it('saves explicit automatic playback and virtual output choices',()=>{
    const send = vi.fn(async()=>true)
    render(<Voice speech={speech} send={send}/>)
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Воспроизведение'}),{button:0})
    fireEvent.click(screen.getByRole('switch',{name:'Автоматическое озвучивание'}))
    expect(screen.getByRole('switch',{name:'Разрешить виртуальный выход'}).getAttribute('aria-checked')).toBe('false')
    fireEvent.click(screen.getByRole('button',{name:'Сохранить'}))
    expect(send).toHaveBeenLastCalledWith('speech:save',expect.objectContaining({auto:true,virtual:false}))
  })

  it('allows stopping an answer while speech is playing',()=>{
    const send = vi.fn(async()=>true)
    render(<SpeechControls speech={{...speech,state:'playing'}} send={send} disabled={false}/>)
    fireEvent.click(screen.getByRole('button',{name:'Остановить озвучивание'}))
    expect(send).toHaveBeenCalledWith('speech:stop')
  })

  it('requires explicit consent before starting microphone sample capture',()=>{
    const send = vi.fn(async()=>true)
    const owner = {...profile,id:'owner',engine:'xtts',url:'http://127.0.0.1:8019/tts'}
    render(<Voice speech={{...speech,active:'owner',profiles:[owner]}} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Записать'}))
    expect(send).not.toHaveBeenCalledWith('speech:recordStart',expect.anything())
    fireEvent.click(screen.getByRole('button',{name:'Согласен, записать'}))
    expect(send).toHaveBeenLastCalledWith('speech:recordStart',{consent:true})
  })

  it('sends the preview text with the current unsaved voice settings',()=>{
    const send = vi.fn(async()=>true)
    render(<Voice speech={speech} send={send}/>)
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Воспроизведение'}),{button:0})
    fireEvent.change(screen.getByLabelText('Громкость TTS'),{target:{value:'45'}})
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Дополнительные параметры'}),{button:0})
    fireEvent.change(screen.getByLabelText('Тестовый текст'),{target:{value:'Проверка выбранного голоса'}})
    fireEvent.click(screen.getByRole('button',{name:'Прослушать'}))
    expect(send).toHaveBeenLastCalledWith('speech:test',{
      text:'Проверка выбранного голоса',profile:expect.objectContaining({volume:45}),
    })
  })
})
