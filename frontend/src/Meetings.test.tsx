import {fireEvent, render, screen, within, waitFor} from '@testing-library/react'
import {describe, it, expect, vi} from 'vitest'
import type {State, MeetingFile, Recording} from './types'
import {Meetings, RecordingBar} from './Meetings'
import {Combo} from './components'
import {STTProfiles} from './STTProfiles'
import {MeetingMemory} from './MeetingMemory'

const fixture = ():State => ({
  question:'',transcript:'',answer:'',questionEdited:false,status:'Готов',error:null,
  profiles:[{id:'one',name:'Test profile',scope:'personal',provider:'openai',hasKey:true,models:['any-model'],checks:{},settings:{llm_api_type:'openai',llm_url:'http://127.0.0.1:8000/v1',llm_model:'any-model',temperature:0.2,max_tokens:300,llm_timeout:90,connect_timeout:10,stream_answers:true}}],activeProfile:'one',
  config:{whisper_url:'http://127.0.0.1:8001/v1/audio/transcriptions',language:'ru',input_device:null,system_audio_device:null,auto_system_loopback:true,mic_enabled:true,system_audio_enabled:false,live_transcription:true,live_chunk_seconds:2,save_history:false,diagnostic_mode:false,hotkey:'ctrl+alt+a',buffer_minutes:10,chunk_seconds:8},
  connection:{state:'unknown',checks:{}},generating:false,audio:{recording:false,seconds:0,micOpen:false,sysOpen:false,micLevel:0,sysLevel:0},devices:{inputs:[],loopbacks:[]},history:[],ui:{theme:'dark',collapsed:false,mode:'full',topmost:false,split:43},
})

const entry = (timed = true):MeetingFile => ({
  id:'a', status:'ready', title:'Фотокурс', duration:19, date:'2026-03-21T10:00:00Z',
  tracks:{file:'file.wav'}, selection:'file', transcribed:true, warnings:[], participants:[],
  diarized:false, segments:[{speaker:'', text:'Что решили?', at:6, start:timed?6:null, end:timed?9:null}],
})
function setup(current:MeetingFile|null=null) {
  const state=fixture(),send=vi.fn().mockResolvedValue(true)
  state.library={items:[entry(), {...entry(),id:'b',title:'Прошлая встреча',status:'recording',transcribed:false}],
    current, error:'', message:'', busy:'', query:'', codecs:{mp4:false,flac:true}, folder:'test'}
  render(<Meetings visible state={state} send={send}/>)
  return send
}
function button(name:string) {return screen.getByRole('button',{name})}
function press(name:string) {
  const tab = screen.queryByRole('tab', {name})
  if (tab) fireEvent.mouseDown(tab,{button:0})
  else fireEvent.click(button(name))
}

it('передаёт вопрос к памяти только после подтверждения выбранного профиля',()=>{
  const state=fixture(), send=vi.fn().mockResolvedValue(true)
  state.library={items:[],current:null,error:'',message:'',busy:'',query:'',folder:'qa',codecs:{flac:true,mp4:false}}
  render(<MeetingMemory state={state} send={send} visit={vi.fn()}/>)
  press('Поиск')
  fireEvent.change(screen.getByLabelText('Поиск по памяти'),{target:{value:'Что решили по DEMO-12?'}})
  press('Поиск с AI')
  expect(send.mock.calls.some(([name])=>name==='library:memoryAsk')).toBe(false)
  const dialog=within(screen.getByRole('dialog'))
  expect(dialog.getByText(/Test profile · any-model/)).toBeTruthy()
  fireEvent.click(dialog.getByRole('button',{name:'Подтвердить'}))
  expect(send).toHaveBeenLastCalledWith('library:memoryAsk',expect.objectContaining({
    confirmed:true,question:'Что решили по DEMO-12?',
  }))
})

it('показывает обзор сразу и открывает дополнительные фильтры по запросу',()=>{
  const state=fixture(), send=vi.fn().mockResolvedValue(true)
  state.library={items:[],current:null,error:'',message:'',busy:'',query:'',folder:'qa',codecs:{flac:true,mp4:false},
    memory:{items:[],owner:'',meetings:[],more:false,fts:true,counts:{meetings:108,pending:12}}}
  render(<MeetingMemory state={state} send={send} visit={vi.fn()}/>)
  expect(screen.getByText('108')).toBeTruthy()
  expect(screen.queryByLabelText('Встреча памяти')).toBeNull()
  press('Фильтры')
  fireEvent.change(screen.getByLabelText('Проект'),{target:{value:'DEMO'}})
  press('Применить')
  expect(button('Снять фильтр Проект · DEMO')).toBeTruthy()
  expect(send).toHaveBeenLastCalledWith('library:memoryOverview',expect.objectContaining({
    filters:expect.objectContaining({project:'DEMO'}),
  }))
})

describe('Локальные совещания',()=>{
  it('готовит встречу по источникам текущего профиля и открывает реплику без воспроизведения',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    const event={id:'demo',title:'Приёмка Маяка',start:'2035-04-04T10:00:00+03:00',end:'2035-04-04T10:45:00+03:00',
      allDay:false,timeZone:'Europe/Moscow',timeUncertain:false,platform:'Zoom',host:'zoom.us',invitees:[],sources:['local']}
    const row={id:'demo-fact',meeting:'prev',kind:'task',title:'Предыдущая приёмка',day:'2035-03-28',
      text:'Подготовить отчёт',owner:'Ирина',due:'2035-04-04',due_date:'2035-04-04',task:'DEMO-1',project:'',
      status:'open',confirmed:1,active:1,revision:1,refs:[{ref:1,at:0,quote:'Подготовить отчёт'}]}
    state.library={items:[],current:null,error:'',message:'',busy:'',query:'',folder:'qa',codecs:{flac:true,mp4:false},calendarEvents:[event],
      calendarPreparation:{event:event.id,discussions:[{id:'prev',title:'Предыдущая приёмка',date:'2035-03-28T10:00:00+03:00',match:'series'}],
        groups:{open:[row]}}}
    render(<Meetings visible state={state} send={send}/>)
    press('Календарь')
    press('Подготовиться к совещанию')
    expect(send).toHaveBeenLastCalledWith('library:calendarPrepare',{id:'demo'})
    expect(screen.getByText('45 мин · Zoom',{exact:false})).toBeTruthy()
    press('Предыдущая приёмка · реплика 1')
    expect(send).toHaveBeenLastCalledWith('library:memorySource',{id:'demo-fact',ref:1,play:false})
    expect(send.mock.calls.some(([action])=>['library:start','library:calendarOpen','library:calendarPrepareAI'].includes(action))).toBe(false)
  })

  it('подготавливает карточку из календаря без захвата и открытия ссылки',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.library={items:[],current:null,error:'',message:'',busy:'',query:'',folder:'qa',
      codecs:{flac:true,mp4:false},calendarEvents:[{id:'event-one',title:'Планирование QA',
        start:'2030-01-02T09:00:00+03:00',end:'',allDay:false,timeZone:'Europe/Moscow',timeUncertain:false,
        platform:'Microsoft Teams',host:'teams.microsoft.com',invitees:['Вера']}]}
    render(<Meetings visible state={state} send={send}/>)
    press('Календарь')
    press('Открыть конференцию')
    expect(send.mock.calls.some(([name])=>name==='library:calendarOpen')).toBe(false)
    press('Отмена')
    press('Подготовить запись')
    expect((screen.getByDisplayValue('Планирование QA') as HTMLInputElement).value).toBe('Планирование QA')
    expect(send.mock.calls.some(([name])=>name==='library:start')).toBe(false)
    press('Начать запись')
    expect(send).toHaveBeenLastCalledWith('library:start',expect.objectContaining({calendarEvent:'event-one',title:'Планирование QA'}))
  })

  it('просит отдельно подтвердить отправку фрагментов в Live STT',()=>{
    const send=setup()
    fireEvent.click(screen.getByRole('switch',{name:'Оперативная расшифровка встречи'}))
    press('Начать запись')
    expect(send.mock.calls.some(([name])=>name==='library:start')).toBe(false)
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Начать запись'}))
    expect(send).toHaveBeenLastCalledWith('library:start',expect.objectContaining({live:true,liveConfirmed:true}))
  })

  it('предлагает активное приложение, сохраняя явный запуск записи',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.library={items:[],current:null,error:'',message:'',busy:'',query:'',folder:'qa',
      codecs:{flac:true,mp4:false},applicationAudio:true,
      audioApplications:[{id:'4:1',name:'Teams',pid:4,active:true,browser:false,conference:true}]}
    render(<Meetings visible state={state} send={send}/>)
    press('Выбрать Teams')
    expect(send.mock.calls.some(([name])=>name==='library:start')).toBe(false)
    press('Начать запись')
    expect(send).toHaveBeenLastCalledWith('library:start',expect.objectContaining({sys:true,application:'4:1'}))
  })

  it('shows queued progress and keeps queue controls separate from foreground actions',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.library={items:[entry()],current:null,error:'',message:'',busy:'',query:'',folder:'qa',
      codecs:{flac:true,mp4:false},queue:{running:true,gpu:null,
        items:[{id:'job',kind:'processMeeting',title:'Учебный вопрос',meeting:'a',status:'running',message:'',seconds:0}],
        active:{id:'job',meeting:'a',stage:'diarize',message:'Жду свободную VRAM',seconds:12,engine:'Nemotron',waiting:true}}}
    render(<Meetings visible state={state} send={send}/>)
    press('Обработка · 1')
    expect(screen.getByText('Жду свободную VRAM')).toBeTruthy()
    expect(screen.getByText(/Ожидание.*Диаризация.*12 с/)).toBeTruthy()
    expect(screen.getByText('Nemotron')).toBeTruthy()
    expect(screen.getByText('Удалённый GPU · Нет данных')).toBeTruthy()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(screen.queryByText(/0 МиБ/)).toBeNull()
    press('Отменить Учебный вопрос')
    expect(send).toHaveBeenLastCalledWith('library:queueCancel',{jobId:'job'})
    press('Приостановить')
    expect(send).toHaveBeenLastCalledWith('library:queueRun',{enabled:false})
    press('Добавить импорт')
    expect(send).toHaveBeenLastCalledWith('library:queueAdd',{kind:'import',format:'wav'})
  })

  it('paginates a long library without losing access to its last meeting',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.library={items:Array.from({length:92},(_,i)=>({...entry(),id:String(i),title:'Запись '+i})),current:null,
      error:'',message:'',busy:'',query:'',folder:'qa',codecs:{flac:true,mp4:false}}
    render(<Meetings visible state={state} send={send}/>)
    press('Мои встречи')
    expect(screen.queryByText('Запись 91')).toBeNull()
    press('Следующие встречи')
    press('Следующие встречи')
    expect(screen.getByText('Запись 91')).toBeTruthy()
    expect(screen.getByText('Страница 3 из 3')).toBeTruthy()
  })

  it('splits selected turns without renaming all turns and plays one excerpt',()=>{
    const current=entry()
    current.diarized=true
    current.segments=[{...current.segments[0],speaker:'Общая подпись'},
      {speaker:'Общая подпись',text:'Вторая реплика.',at:10,start:10,end:13}]
    const send=setup(current)
    fireEvent.click(screen.getAllByTitle('Воспроизвести с этой реплики')[0])
    expect(send).toHaveBeenLastCalledWith('library:play',{id:'a',at:6,track:'file',excerpt:0})
    press('Исходный спикер')
    fireEvent.click(screen.getByRole('option',{name:'Общая подпись'}))
    press('Разделить')
    fireEvent.change(screen.getByLabelText('Имя нового спикера'),{target:{value:'Сергей'}})
    fireEvent.click(screen.getByRole('checkbox',{name:'Выбрать реплику 2'}))
    press('Переназначить выбранные')
    expect(send).toHaveBeenLastCalledWith('library:splitSpeaker',{id:'a',source:'Общая подпись',target:'Сергей',indices:[1]})
  })

  it('requires explicit consent before opening an enrollment file',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.library={items:[entry()],current:entry(),error:'',message:'',busy:'',query:'',folder:'qa',
      codecs:{flac:true,mp4:false},processing:{engine:'sherpa',speakers:0,threads:4,timeout:600,url:'',model:'',
        segmentation:'first.onnx',embedding:'second.onnx',stt:'',llm:'',tts:'',hasKey:false,runtime:true,modelStatus:{embedding:'selected'}}}
    render(<Meetings visible state={state} send={send}/>)
    fireEvent.change(screen.getByLabelText('Имя для голосового профиля'),{target:{value:'Сергей'}})
    press('Добавить WAV')
    expect(send).toHaveBeenLastCalledWith('library:refresh')
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Согласие получено · выбрать WAV'}))
    expect(send).toHaveBeenLastCalledWith('library:voiceEnroll',{id:'a',name:'Сергей',confirmed:true})
  })

  it('confirms the saved routes before starting the unified workflow',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.sttProfiles={activeId:'speech',profiles:[{id:'speech',name:'Учебный STT',scope:'personal',settings:{
      whisper_url:'http://127.0.0.1:8001/v1/audio/transcriptions',stt_api_type:'whisper',stt_model:'whisper-1',
      language:'ru',stt_vad:null,stt_timeout:120,stt_connect_timeout:10,stt_diarize:false,
      live_transcription:false,live_chunk_seconds:2,stt_buffer_seconds:120}}]}
    state.library={items:[entry()],current:entry(),error:'',message:'',busy:'',query:'',folder:'qa',
      codecs:{flac:true,mp4:false},processing:{engine:'sherpa',speakers:0,threads:4,timeout:600,url:'',model:'',
        segmentation:'first.onnx',embedding:'second.onnx',stt:'',llm:'',tts:'',hasKey:false,runtime:true}}
    render(<Meetings visible state={state} send={send}/>)
    press('Обработать совещание')
    const dialog=within(screen.getByRole('dialog'))
    expect(dialog.getByText(/Учебный STT.*Test profile/s)).toBeTruthy()
    expect(send.mock.calls).toEqual([['library:refresh']])
    fireEvent.click(dialog.getByRole('button',{name:'Обработать совещание'}))
    expect(send).toHaveBeenLastCalledWith('library:processMeeting',{
      id:'a',track:'file',detail:'standard',withTerms:false,stage:undefined,confirmed:true})
  })

  it('starts separate diarization only after consent and keeps the original track',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.library={items:[entry()],current:entry(),error:'',message:'',busy:'',query:'',folder:'qa',
      codecs:{flac:true,mp4:false},processing:{engine:'sherpa',speakers:0,threads:4,timeout:600,url:'',model:'',
        segmentation:'first.onnx',embedding:'second.onnx',stt:'',llm:'',tts:'',hasKey:false,runtime:true}}
    render(<Meetings visible state={state} send={send}/>)
    press('Определить спикеров')
    expect(send.mock.calls).toEqual([['library:refresh']])
    fireEvent.click(within(screen.getByRole('dialog')).getByText('Определить спикеров'))
    expect(send).toHaveBeenLastCalledWith('library:diarize',{id:'a',track:'file',confirmed:true})
  })

  it('filters by speaker and requires confirmation to merge speakers',async()=>{
    const current=entry()
    current.diarized=true
    current.segments=[{...current.segments[0],speaker:'Спикер 1',text:'Первая реплика.'},
      {speaker:'Спикер 2',text:'Другая реплика.',at:10,start:10,end:13}]
    const send=setup(current)
    press('Фильтр по спикеру')
    fireEvent.click(screen.getByRole('option',{name:'Спикер 2'}))
    expect(screen.queryByText('Первая реплика.')).toBeNull()
    expect(screen.getByText('Другая реплика.')).toBeTruthy()
    press('Исходный спикер')
    fireEvent.click(screen.getByRole('option',{name:'Спикер 1'}))
    press('Объединить со спикером')
    fireEvent.click(screen.getByRole('option',{name:'Спикер 2'}))
    press('Объединить')
    fireEvent.click(within(screen.getByRole('dialog')).getByText('Применить'))
    await waitFor(()=>expect(send).toHaveBeenLastCalledWith('library:renameSpeaker',{id:'a',source:'Спикер 1',target:'Спикер 2'}))
  })

  it('confirms one suggested term without issuing another STT request',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.library={items:[entry()],current:entry(),error:'',message:'',busy:'',query:'',folder:'qa',
      codecs:{flac:true,mp4:false},suggestions:[{index:0,before:'Пай Суфлёр',after:'PySufler'}]}
    render(<Meetings visible state={state} send={send}/>)
    press('Принять в реплике 1')
    expect(send.mock.calls).toEqual([['library:refresh'],['library:acceptTerm',{id:'a',index:0}]])
  })

  it('only refreshes the library on entry and records exactly the selected sources',()=>{
    const send=setup()
    expect(send.mock.calls).toEqual([['library:refresh']])
    fireEvent.click(screen.getByRole('switch',{name:'Микрофон для встречи'}))
    expect(button('Начать запись').hasAttribute('disabled')).toBe(true)
    fireEvent.click(screen.getByRole('switch',{name:'Системный звук для встречи'}))
    fireEvent.change(screen.getByPlaceholderText(/планирование недели/),{target:{value:'Проверка'}})
    press('Настройки записи');press('Формат записи')
    fireEvent.click(screen.getByRole('option',{name:/FLAC/}));press('Готово')
    press('Начать запись')
    expect(send).toHaveBeenLastCalledWith('library:start',{title:'Проверка',mic:false,sys:true,format:'flac'})
    expect(screen.queryByRole('listbox')).toBeNull()
  })
  it('keeps global controls usable outside the library and on pause',()=>{
    const send=vi.fn().mockResolvedValue(true),visit=vi.fn()
    const c:Recording={active:true,paused:false,title:'Лекция',seconds:3712,sources:['sys'],micLevel:0,
      sysLevel:0.2,playing:false,position:0,previewTrack:''}
    const view=render(<RecordingBar send={send} visit={visit} capture={c}/>)
    fireEvent.click(screen.getByText('01:01:52'))
    expect(visit).toHaveBeenCalledOnce()
    press('Пауза записи встречи')
    expect(send).toHaveBeenLastCalledWith('library:pause')
    view.rerender(<RecordingBar send={send} visit={visit} capture={{...c,paused:true}}/>)
    press('Продолжить запись встречи')
    expect(send).toHaveBeenLastCalledWith('library:resume')
    press('Завершить')
    expect(send).toHaveBeenLastCalledWith('library:finish')
  })
  it('offers recovery and local search by task key',()=>{
    const send=setup()
    press('Мои встречи')
    fireEvent.change(screen.getByLabelText('Поиск по встречам'),{target:{value:'DEMO-12'}})
    press('Найти встречи')
    expect(send).toHaveBeenLastCalledWith('library:search',{query:'DEMO-12'})
    press('Восстановить')
    expect(send).toHaveBeenLastCalledWith('library:recover',{id:'b'})
  })
  it('asks only after confirmation and only about selected records',()=>{
    const send=setup()
    press('Мои встречи');press('Вопрос по встречам')
    expect(screen.getByRole('checkbox',{name:'Выбрать Прошлая встреча'}).hasAttribute('disabled')).toBe(true)
    fireEvent.click(screen.getByRole('checkbox',{name:'Выбрать Фотокурс'}))
    const input=screen.getByRole('textbox',{name:'Вопрос по встречам'})
    fireEvent.change(input,{target:{value:'Когда?' }})
    fireEvent.keyDown(input,{key:'Enter'})
    expect(send).toHaveBeenCalledTimes(1)
    fireEvent.click(within(screen.getByRole('dialog')).getByText('Отправить'))
    expect(send).toHaveBeenLastCalledWith('library:ask',{ids:['a'],question:'Когда?',confirmed:true})
  })
  it('forgets drafts and pending consent when the active library changes',()=>{
    const s=fixture(),send=vi.fn().mockResolvedValue(true)
    s.library={items:[entry()],current:null,error:'',message:'',busy:'',query:'',folder:'work',codecs:{flac:true,mp4:false}}
    const view=render(<Meetings visible state={s} send={send}/>)
    press('Мои встречи');press('Вопрос по встречам')
    fireEvent.click(screen.getByRole('checkbox',{name:'Выбрать Фотокурс'}))
    const field=()=>screen.getByRole('textbox',{name:'Вопрос по встречам'}) as HTMLInputElement
    fireEvent.change(field(),{target:{value:'Рабочий вопрос'}})
    fireEvent.keyDown(field(),{key:'Enter'})
    expect(screen.queryByRole('dialog')).toBeTruthy()
    view.rerender(<Meetings visible state={{...s,library:{...s.library,folder:'personal'}}} send={send}/>)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(field().value).toBe('')
    expect(screen.getByRole('checkbox').getAttribute('aria-checked')).toBe('false')
    expect(send.mock.calls).toEqual([['library:refresh']])
  })
  it('does not present a source or a chunk start as diarization or subtitle timing',()=>{
    const send=setup(entry(false))
    expect(screen.getByText(/Сервис не вернул метки спикеров/)).toBeTruthy()
    expect(button('Распознать заново').hasAttribute('disabled')).toBe(true)
    fireEvent.click(screen.getByTitle('Начало аудиофрагмента'))
    expect(send).toHaveBeenLastCalledWith('library:play',{id:'a',track:'file',at:6})
    press('Экспорт')
    press('Тип файла')
    expect(screen.queryByRole('option',{name:'VTT'})).toBeNull()
    expect(screen.getByText(/доступен с временными метками/)).toBeTruthy()
  })
  it('exports subtitles only from timed transcript',()=>{
    const send=setup(entry())
    press('Экспорт')
    press('Тип файла')
    fireEvent.click(screen.getByRole('option',{name:'SRT'}))
    press('Сохранить как…')
    expect(send).toHaveBeenLastCalledWith('library:export',{id:'a',kind:'transcript',ext:'srt',track:'file'})
  })
  it('edits the participant and the line, without losing the source time',async()=>{
    const send=setup(entry())
    press('Изменить')
    fireEvent.change(screen.getByLabelText('Спикер 1'),{target:{value:'Анна'}})
    fireEvent.change(screen.getByLabelText('Реплика 1'),{target:{value:'Начнём?'}})
    press('Сохранить')
    await waitFor(()=>expect(send).toHaveBeenCalledWith('library:edit',expect.objectContaining({
      changes:{0:{speaker:'Анна',text:'Начнём?',at:6,start:6,end:9}}})))
  })
  it('requires explicit consent for protocol extraction and allows Escape',()=>{
    const send=setup(entry())
    press('Протокол')
    press('Детализация протокола')
    fireEvent.click(screen.getByRole('option',{name:'Подробный'}))
    press('Сформировать')
    const dialog=screen.getByRole('dialog')
    fireEvent.keyDown(dialog,{key:'Escape'})
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(send).toHaveBeenCalledTimes(1)
    press('Сформировать')
    fireEvent.click(within(screen.getByRole('dialog')).getByText('Сформировать'))
    expect(send).toHaveBeenLastCalledWith('library:analyze',{id:'a',detail:'detailed',confirmed:true})
  })
})

describe('Переносимое меню',()=>{
  it('escapes a scrolling parent and supports filtered Enter, Escape, Tab and outside click',()=>{
    const select=vi.fn()
    render(<div style={{overflow:'hidden'}} data-testid="clip"><Combo searchable label="Выбор" value="a"
      onChange={select} options={[{id:'a',label:'Локальная'},{id:'b',label:'Очень длинное имя модели'.repeat(12)}]}/></div>)
    const trigger=button('Выбор')
    fireEvent.keyDown(trigger,{key:'ArrowDown'})
    expect(screen.getByTestId('clip').contains(screen.getByRole('listbox'))).toBe(false)
    const search=screen.getByLabelText('Поиск: Выбор')
    fireEvent.change(search,{target:{value:'длинное'}})
    fireEvent.keyDown(search,{key:'Enter'})
    expect(select).toHaveBeenCalledWith('b')
    for(const key of ['Escape','Tab','outside']){
      press('Выбор')
      if(key==='outside')fireEvent.pointerDown(document.body)
      else fireEvent.keyDown(screen.getByRole('listbox'),{key})
      expect(trigger.getAttribute('aria-expanded')).toBe('false')
      expect(screen.queryByRole('listbox')).toBeNull()
    }
  })
})

describe('Связь встреч с профилями',()=>{
  it('only offers IDP on a work gateway and never puts a token in the payload',async()=>{
    const s=fixture(),send=vi.fn().mockResolvedValue(true)
    s.sttProfiles={activeId:'',profiles:[]}
    const view=render(<STTProfiles state={s} send={send}/>)
    press('Добавить подключение');press('TinyASR Local')
    press('Сервис STT')
    expect(screen.queryByRole('option',{name:/STT по HTTPS с токеном/})).toBeNull()
    expect(screen.getByRole('option',{name:/TinyASR Local/})).toBeTruthy()
    expect(screen.getByRole('option',{name:/TinyASR Remote/})).toBeTruthy()
    view.unmount()
    s.profiles[0].scope='work'
    s.profiles[0].gateway=true
    s.profiles[0].settings.llm_url='https://gateway.invalid/v1'
    render(<STTProfiles state={s} send={send}/>)
    press('Добавить подключение');press('TinyASR Local')
    expect(screen.queryByLabelText('Адрес сервера')).toBeNull()
    press('Сервис STT')
    expect(screen.getByRole('option',{name:/TinyASR Local/})).toBeTruthy()
    expect(screen.queryByRole('option',{name:/TinyASR Remote/})).toBeNull()
    fireEvent.click(screen.getByRole('option',{name:/STT по HTTPS с токеном/}))
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Распознавание'}),{button:0})
    fireEvent.change(screen.getByLabelText('Модель STT'),{target:{value:'supported-model'}})
    fireEvent.click(screen.getByRole('switch',{name:'Разделять спикеров'}))
    press('Сохранить STT-профиль')
    await waitFor(()=>expect(send).toHaveBeenCalledWith('stt:save',expect.objectContaining({scope:'work',
      settings:expect.objectContaining({stt_api_type:'idp',stt_diarize:true,live_transcription:false,
        whisper_url:'https://gateway.invalid/audio/transcriptions'})})))
    expect(JSON.stringify(send.mock.calls)).not.toMatch(/api_key|Authorization|Bearer/)
  })
  it('does not silently recognize a personal audio file using a work profile',()=>{
    const s=fixture(),send=vi.fn().mockResolvedValue(true)
    s.sttProfiles={activeId:'corp',profiles:[{id:'corp',name:'Work',scope:'work',settings:{
      stt_api_type:'idp',stt_model:'asr',whisper_url:'https://gateway.invalid/audio/transcriptions',
      language:'auto',stt_timeout:40,live_transcription:false,live_chunk_seconds:2,stt_vad:null,stt_buffer_seconds:120}}]}
    s.library={items:[entry()],current:entry(),error:'',message:'',busy:'',query:'',folder:'demo',codecs:{flac:true,mp4:false}}
    render(<Meetings visible state={s} send={send}/>)
    expect(button('Распознать заново').hasAttribute('disabled')).toBe(true)
    expect(send.mock.calls).toEqual([['library:refresh']])
  })
  it('jumps to a cited utterance beyond the first page without autoplay',async()=>{
    const s=fixture(),send=vi.fn().mockResolvedValue(true)
    const item=entry()
    item.duration=105
    item.segments=Array.from({length:92},(_,i)=>({at:i,start:i,end:i+1,speaker:'',text:'Реплика '+(i+1)}))
    s.library={items:[item],current:null,error:'',message:'',busy:'',query:'',folder:'demo',codecs:{flac:true,mp4:true},
      answer:{text:'Пример',partial:false,titles:[{number:1,title:'Фотокурс',date:''}],
        sources:[{id:'a',title:'Фотокурс',text:'Реплика 90',time:'00:01:29',ref:'1:90',at:89}]}}
    const view=render(<Meetings visible state={s} send={send}/>)
    press('Мои встречи');press('Вопрос по встречам')
    fireEvent.click(screen.getByText('Реплика 90'))
    expect(send).toHaveBeenLastCalledWith('library:open',{id:'a'})
    view.rerender(<Meetings visible state={{...s,library:{...s.library,current:item}}} send={send}/>)
    await waitFor(()=>expect(document.querySelector('.segment-row.highlighted')?.textContent).toContain('Реплика 90'))
    expect((screen.getByRole('slider') as HTMLInputElement).value).toBe('89')
    expect(send.mock.calls.flat()).not.toContain('library:play')
  })
})

describe('Полировка совещаний',()=>{
  it('keeps the filtered utterance mounted while editing and returns to it after saving',async()=>{
    const item=entry()
    item.segments=Array.from({length:250},(_,i)=>({speaker:'',text:'Исходный текст '+i,at:i,start:i,end:i+1}))
    const send=setup(item)
    const search=screen.getByRole('searchbox',{name:'Поиск по расшифровке'})
    fireEvent.change(search,{target:{value:'текст 207'}})
    expect(document.querySelectorAll('.segment-row')).toHaveLength(1)
    press('Изменить')
    const row=screen.getByLabelText('Реплика 208')
    row.focus()
    fireEvent.change(row,{target:{value:'Зафиксировали DEMO-42.'}})
    expect(row).toBe(document.activeElement)
    press('Сохранить')
    await waitFor(()=>expect(document.querySelector('.segment-row.highlighted')?.getAttribute('data-index')).toBe('207'))
    expect(send).toHaveBeenLastCalledWith('library:edit',expect.objectContaining({changes:{207:{speaker:'',text:'Зафиксировали DEMO-42.',at:207,start:207,end:208}}}))
  })
  it('provides a way back when transcript search yields no results',()=>{
    const item=entry()
    item.segments=Array.from({length:85},()=>({...item.segments[0]}))
    setup(item)
    const search=screen.getByRole('searchbox',{name:'Поиск по расшифровке'})
    fireEvent.change(search,{target:{value:'нет такой строки'}})
    expect(screen.getByText('Реплик не найдено')).toBeTruthy()
    press('Сбросить поиск')
    press('Далее')
    expect(document.activeElement?.getAttribute('data-index')).toBe('40')
    expect(document.querySelectorAll('.segment-row')).toHaveLength(40)
  })
  it('keeps manual participants separate from speaker labels and deduplicates entries',async()=>{
    const item=entry()
    item.segments[0].speaker='Лектор'
    item.segments[0].text='Нужно получить ответ у Бориса.'
    const send=setup(item)
    expect(screen.getByText(/Спикеры подписаны вручную/)).toBeTruthy()
    press('Изменить')
    const field=document.querySelectorAll('.detail-edit input')[1] as HTMLInputElement
    fireEvent.change(field,{target:{value:'Вера, Вера, Ольга  '}})
    press('Сохранить')
    await waitFor(()=>expect(send).toHaveBeenLastCalledWith('library:edit',expect.objectContaining({
      participants:['Вера','Ольга'],changes:{}
    })))
    expect(screen.queryByRole('button',{name:'Сохранить'})).toBeNull()
  })
  it('shows each outcome once and separates the brief from the report',()=>{
    const item=entry()
    item.minutes={summary:'Утвердили план. Нужно проверить DEMO-4.',intro:'',detail:'standard',model:'test',discarded:0,
      decisions:[{text:'Утвердили план.',ref:1}],actions:[{text:'Нужно проверить DEMO-4.',ref:1}],details:[],jira:[],questions:[]}
    setup(item)
    expect(document.querySelector('.minutes-body')?.textContent?.split('Утвердили план.')).toHaveLength(2)
    expect(screen.getByText(/Ответственный не определён. Срок не установлен/)).toBeTruthy()
    press('Краткое содержание')
    expect(screen.queryByText('Принятые решения')).toBeNull()
    expect(screen.getByText(item.minutes.summary)).toBeTruthy()
    press('По разделам')
    expect(screen.getByText('Принятые решения')).toBeTruthy()
  })
  it('keeps deadlines and questions in the brief, with links to both source times',()=>{
    const item=entry()
    item.segments.push({speaker:'',text:'до 17 марта.',at:9,start:9,end:10})
    item.minutes={summary:'Утвердили план.',intro:'',detail:'brief',model:'test',discarded:0,
      decisions:[{text:'Утвердили план.',ref:1}],actions:[{text:'Анна подготовит журнал до 17 марта.',owner:'Анна',
        due:'до 17 марта',ref:1,refs:[1,2],at:6}],details:[],jira:[],questions:[{text:'Сколько нужно сотрудников?',ref:2}]}
    const send=setup(item)
    expect(screen.getByText('Сколько нужно сотрудников?')).toBeTruthy()
    expect(screen.getByText(/Срок — до 17 марта/)).toBeTruthy()
    const action=screen.getByText('Анна подготовит журнал до 17 марта.').closest('.minute-line') as HTMLElement
    fireEvent.click(within(action).getByRole('button',{name:'К реплике 2'}))
    expect(send).toHaveBeenLastCalledWith('library:play',{id:'a',track:'file',at:9})
  })
})
