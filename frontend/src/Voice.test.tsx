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
})
