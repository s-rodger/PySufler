import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { Workspace } from './App'
import type { State } from './types'
import { Combo } from './components'

const fixture = ():State => ({
  question:'',transcript:'',answer:'',questionEdited:false,status:'Готов',error:null,
  profiles:[{id:'one',name:'Test profile',scope:'personal',provider:'openai',hasKey:true,models:['any-model'],checks:{},settings:{llm_api_type:'openai',llm_url:'http://127.0.0.1:8000/v1',llm_model:'any-model',temperature:0.2,max_tokens:300,llm_timeout:90,connect_timeout:10,stream_answers:true}}],activeProfile:'one',
  config:{whisper_url:'http://127.0.0.1:8001/v1/audio/transcriptions',language:'ru',input_device:null,system_audio_device:null,auto_system_loopback:true,mic_enabled:true,system_audio_enabled:false,live_transcription:true,live_chunk_seconds:2,save_history:false,diagnostic_mode:false,hotkey:'ctrl+alt+a',buffer_minutes:10,chunk_seconds:8},
  connection:{state:'unknown',checks:{}},generating:false,audio:{recording:false,seconds:0,micOpen:false,sysOpen:false,micLevel:0,sysLevel:0},devices:{inputs:[],loopbacks:[]},history:[],ui:{theme:'dark',collapsed:false,mode:'full',topmost:false,split:43},
})
function openAI() {
  fireEvent.click(screen.getByRole('button',{name:'Подключения'}))
  fireEvent.click(screen.getByRole('button',{name:'AI'}))
}

describe('Desktop workspace',()=>{
  it('omits model search for a single option and shows one stop action for a voice question',()=>{
    const state=fixture(), send=vi.fn().mockResolvedValue(true)
    const view=render(<Workspace state={state} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Активная модель'}))
    expect(screen.queryByRole('textbox',{name:'Поиск: Активная модель'})).toBeNull()
    fireEvent.keyDown(document,{key:'Escape'})
    view.rerender(<Workspace state={{...state,voiceQuestion:true,audio:{...state.audio,recording:true,micOpen:true}}} send={send}/>)
    expect(screen.queryByRole('button',{name:/Стоп записи/})).toBeNull()
    fireEvent.click(screen.getByRole('button',{name:'Остановить вопрос'}))
    expect(send).toHaveBeenLastCalledWith('record:voiceQuestion')
  })

  it('keeps chat selection separate from specialized models and errors',()=>{
    const state=fixture(), send=vi.fn().mockResolvedValue(true)
    state.profiles[0]={...state.profiles[0], route:'direct', availability:'online', modelError:500,
      models:['any-model','chat-b'],catalogKnown:true,catalog:[
        {id:'any-model',kind:'unknown'},{id:'chat-b',kind:'chat'},
        {id:'vector',kind:'embedding'},{id:'rank',kind:'rerank'}]}
    state.connection.state='online'
    render(<Workspace state={state} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Активная модель'}))
    expect(screen.queryByRole('option',{name:'vector'})).toBeNull()
    fireEvent.click(screen.getByRole('option',{name:'chat-b'}))
    expect(send).toHaveBeenLastCalledWith('model:select',{model:'chat-b'})
    openAI()
    const card=screen.getByRole('button',{name:/Test profile/})
    expect(card.textContent).toContain('Напрямую')
    expect(card.textContent).toContain('Подключено')
    expect(card.textContent).toContain('HTTP 500')
    fireEvent.click(card)
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Модель'}),{button:0})
    fireEvent.click(screen.getByText('Модели профиля'))
    expect(screen.getByText('Эмбеддинги')).toBeTruthy()
    expect(screen.getByText('Ранжирование')).toBeTruthy()
    expect(screen.getByText('vector').closest('button')).toBeNull()
    fireEvent.change(screen.getByLabelText('ID модели'),{target:{value:'rank'}})
    expect(screen.getByRole('alert').textContent).toContain('не поддерживает чат')
    expect(screen.getByRole('button',{name:'Сохранить профиль'})).toHaveProperty('disabled',true)
    fireEvent.click(screen.getByRole('button',{name:'chat-b'}))
    expect(screen.getByLabelText('ID модели')).toHaveProperty('value','chat-b')
    expect(screen.getByRole('button',{name:'Сохранить профиль'})).toHaveProperty('disabled',false)
  })
  it('saves an empty direct profile before protected key entry or listing models',async()=>{
    const state=fixture(), send=vi.fn().mockResolvedValue(true)
    const {rerender}=render(<Workspace state={state} send={send}/>)
    openAI()
    expect(screen.getByRole('button',{name:/Test profile/})).toBeTruthy()
    fireEvent.click(screen.getByRole('button',{name:'Добавить подключение'}))
    fireEvent.click(screen.getByRole('button',{name:'OpenAI-compatible'}))
    expect(screen.getByRole('button',{name:'Способ подключения'}).textContent).toContain('Напрямую')
    fireEvent.click(screen.getByRole('button',{name:'Способ авторизации'}))
    fireEvent.click(screen.getByRole('option',{name:'X-API-Key'}))
    fireEvent.click(screen.getByRole('button',{name:'Сохранить подключение'}))
    const [action,draft]=send.mock.calls.at(-1)!
    expect(action).toBe('profile:save')
    expect(draft.settings).toMatchObject({auth_method:'x-api-key',llm_model:'',llm_api_type:'openai'})
    const p={...state.profiles[0],...draft,id:'fresh',hasKey:false}
    rerender(<Workspace state={{...state,profiles:[...state.profiles,p]}} send={send}/>)
    await waitFor(()=>expect(screen.getByRole('button',{name:'Задать ключ'})).toHaveProperty('disabled',false))
    fireEvent.click(screen.getByRole('button',{name:'Задать ключ'}))
    expect(send).toHaveBeenLastCalledWith('secret:edit',{id:'fresh'})
    expect(document.querySelector('input[type=password]')).toBeNull()
  })
  it('makes Hub an explicit choice and resets the previous destination',()=>{
    const state=fixture(), send=vi.fn().mockResolvedValue(true)
    const {rerender}=render(<Workspace state={state} send={send}/>)
    openAI()
    fireEvent.click(screen.getByRole('button',{name:/Test profile/}))
    expect(screen.getByRole('button',{name:'Способ подключения'})).toHaveProperty('disabled',true)
    expect(screen.getByLabelText('Адрес AI')).toHaveProperty('readOnly',true)
    state.profiles[0]={...state.profiles[0],hasKey:false,availability:'auth'}
    rerender(<Workspace state={{...state,profiles:[...state.profiles]}} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Отмена'}))
    const card=screen.getByRole('button',{name:/Test profile/})
    expect(card.textContent).toContain('Доступ отклонён')
    fireEvent.click(card)
    fireEvent.click(screen.getByRole('button',{name:'Способ подключения'}))
    fireEvent.click(screen.getByRole('option',{name:'AI Agent Hub v1'}))
    expect(screen.getByLabelText('Адрес AI')).toHaveProperty('value','')
    expect(screen.getByRole('button',{name:'Способ авторизации'})).toHaveProperty('disabled',true)
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Модель'}),{button:0})
    expect(screen.getByLabelText('ID модели')).toHaveProperty('value','')
    expect(send).not.toHaveBeenCalledWith('connection:probe')
  })
  it('keeps only native window controls and opens compact About',()=>{
    render(<Workspace state={fixture()} send={vi.fn().mockResolvedValue(true)}/>);
    expect(screen.queryByRole('button',{name:'Свернуть окно'})).toBeNull();
    expect(screen.queryByRole('button',{name:'Развернуть или восстановить окно'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'О программе'}));
    expect(screen.getByRole('dialog',{name:'О программе PySufler'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Готово'}));expect(screen.queryByRole('dialog')).toBeNull();
  });
  it('uses lightweight availability checks without invoking capability generation',()=>{
    const send=vi.fn().mockResolvedValue(true);render(<Workspace state={fixture()} send={send}/>);
    fireEvent.click(screen.getByRole('button',{name:'Проверить подключение'}));
    expect(send).toHaveBeenCalledWith('connection:probe');expect(send).not.toHaveBeenCalledWith('connection:check');
  });
  it('changes reading fonts and supports compact question collapse',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true);const {unmount}=render(<Workspace state={state} send={send}/>);
    fireEvent.click(screen.getByRole('button',{name:'Настройки'}));
    fireEvent.change(screen.getByLabelText('Размер текста ответа'),{target:{value:'22'}});
    expect(send).toHaveBeenCalledWith('ui:update',{answerFont:22});unmount();
    state.ui.mode='compact';render(<Workspace state={state} send={send}/>);
    fireEvent.click(screen.getByRole('button',{name:'Свернуть вопрос'}));expect(send).toHaveBeenCalledWith('ui:update',{compactQuestionCollapsed:true});
  });
  it('shows STT failure independently from ongoing AI generation',()=>{
    const state=fixture();state.generating=true;state.stt={state:'error',message:'Модель не загружена',seconds:45};state.ai={state:'generating',message:'Генерация',seconds:null};
    const view=render(<Workspace state={state} send={vi.fn().mockResolvedValue(true)}/>);
    const visible=within(view.container.querySelector('.assistant-tools-bar')!)
    expect(visible.getByText('Модель не загружена')).toBeTruthy();expect(visible.getByText('Генерация')).toBeTruthy();
  });
  it('navigates through all six real screens',()=>{
    render(<Workspace state={fixture()} send={vi.fn().mockResolvedValue(true)}/>);
    for(const name of ['Совещания','Память','История','Подключения','Настройки','Помощник']){
      fireEvent.click(screen.getByRole('button',{name}));
      expect(screen.getByRole('heading',{name,level:1})).toBeTruthy();
    }
  });
  it('edits question, requests answer and supports Ctrl Enter',()=>{
    const send=vi.fn().mockResolvedValue(true);render(<Workspace state={fixture()} send={send}/>);
    fireEvent.change(screen.getByRole('textbox',{name:'Вопрос помощнику'}),{target:{value:'My full question'}});
    fireEvent.click(screen.getByRole('button',{name:/Получить ответ/}));
    expect(send).toHaveBeenCalledWith('answer:request',{question:'My full question'});
    fireEvent.keyDown(window,{key:'Enter',ctrlKey:true});expect(send.mock.calls.filter(v=>v[0]==='answer:request')).toHaveLength(2);
  });
  it('renders full streaming text and cancels via Esc',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true);state.generating=true;state.answer='full long answer '.repeat(400);
    render(<Workspace state={state} send={send}/>);
    expect(screen.getByLabelText('Ответ помощника').textContent?.trim()).toBe(state.answer.trim());
    fireEvent.keyDown(window,{key:'Escape'});expect(send).toHaveBeenCalledWith('answer:cancel');
  });
  it('toggles independent audio sources',()=>{
    const send=vi.fn().mockResolvedValue(true);render(<Workspace state={fixture()} send={send}/>);
    fireEvent.click(screen.getByRole('button',{name:'Панели и устройства'}));
    fireEvent.click(screen.getByRole('switch',{name:'Включить SYS'}));
    expect(send).toHaveBeenCalledWith('settings:save',{system_audio_enabled:true});
  });
  it('keeps voice actions and audio status reachable while auxiliary panels are folded',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    state.ui.mode='compact'
    render(<Workspace state={state} send={send}/>)
    expect(screen.getByRole('button',{name:'Панели и устройства'}).getAttribute('aria-expanded')).toBe('false')
    expect(screen.getByText('MIC: Выбран')).toBeTruthy()
    expect(screen.getByText('SYS: Выключен')).toBeTruthy()
    fireEvent.click(screen.getByRole('button',{name:'Голосовой вопрос'}))
    expect(send).toHaveBeenLastCalledWith('record:voiceQuestion')
    fireEvent.click(screen.getByRole('button',{name:'Живой диалог'}))
    expect(screen.getByRole('dialog',{name:'Начать живой диалог?'})).toBeTruthy()
    expect(send).not.toHaveBeenCalledWith('record:dialogue',expect.anything())
  })
  it('keeps the full names of a long active profile, model and audio device accessible',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true)
    const profile='Синтетический профиль интеграционных испытаний · контроль сборки'
    const model='synthetic-research/demo-meeting-assistant-language-model-with-a-long-descriptive-version'
    const device='Учебное устройство записи · виртуальный вход для проверки длинных подписей'
    state.profiles[0].name=profile
    state.profiles[0].models=[model]
    state.profiles[0].settings.llm_model=model
    state.config.input_device=42
    state.devices.inputs=[{id:42,name:device}]
    render(<Workspace state={state} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Панели и устройства'}))
    for(const [label,name] of [['Активный AI-профиль',profile],['Активная модель',model],['Устройство микрофона',device]]){
      expect(screen.getByRole('button',{name:label}).getAttribute('aria-description')).toBe(name)
    }
    fireEvent.click(screen.getByRole('button',{name:'Устройство микрофона'}))
    expect(screen.getByRole('option',{name:device})).toBeTruthy()
    expect(send.mock.calls.some(([action])=>action==='record:toggle')).toBe(false)
  })
  it('exposes native secret entry without a key input',()=>{
    const send=vi.fn().mockResolvedValue(true);render(<Workspace state={fixture()} send={send}/>);
    openAI();fireEvent.click(screen.getByRole('button',{name:/Test profile/}));
    fireEvent.click(screen.getByRole('button',{name:'Изменить'}));
    expect(send).toHaveBeenCalledWith('secret:edit',{id:'one'});expect(document.querySelector('input[type=password]')).toBeNull();
  });
  it('opens the native workplace editor again without cancelling its model lookup',()=>{
    const send=vi.fn().mockResolvedValue(true)
    const state=fixture()
    const {rerender}=render(<Workspace state={state} send={send}/>)
    openAI()
    fireEvent.click(screen.getByRole('button',{name:'Добавить подключение'}))
    fireEvent.click(screen.getByRole('button',{name:'HTTPS-шлюз'}))
    expect(send).toHaveBeenLastCalledWith('gateway:setup')
    const entry={...state.profiles[0],name:'HTTPS-шлюз',id:'work',gateway:true,scope:'work' as const,
      settings:{...state.profiles[0].settings,llm_url:'https://gateway.invalid/v1',llm_model:''}}
    rerender(<Workspace state={{...state,profiles:[...state.profiles,entry],gatewaySetup:{id:'work',revision:'new'}}} send={send}/>)
    expect(screen.getByDisplayValue(entry.settings.llm_url)).toHaveProperty('readOnly',true)
    fireEvent.click(screen.getByRole('button',{name:'Отмена'}))
    fireEvent.click(screen.getByRole('button',{name:'Добавить подключение'}))
    expect(screen.queryByRole('button',{name:'HTTPS-шлюз'})).toBeNull()
    fireEvent.keyDown(document,{key:'Escape'})
    fireEvent.click(screen.getByRole('button',{name:/HTTPS-шлюз/}))
    expect(document.querySelector('input[type=password]')).toBeNull()
    fireEvent.click(screen.getByRole('button',{name:'Настроить шлюз'}))
    expect(send).toHaveBeenLastCalledWith('gateway:setup')
  })
  it('filters settings and shows dirty state',()=>{
    render(<Workspace state={fixture()} send={vi.fn().mockResolvedValue(true)}/>);
    fireEvent.click(screen.getByRole('button',{name:'Настройки'}));fireEvent.change(screen.getByLabelText('Поиск настроек'),{target:{value:'история'}});
    expect(screen.queryByRole('heading',{name:'Оформление'})).toBeNull();
    fireEvent.click(screen.getByRole('switch',{name:/Сохранять/}));expect(screen.getByText('Есть несохранённые изменения')).toBeTruthy();
  });
  it('preserves session in compact mode and changes theme natively',()=>{
    const state=fixture(),send=vi.fn().mockResolvedValue(true);state.ui.mode='compact';state.question='same session';
    render(<Workspace state={state} send={send}/>);expect(screen.queryByRole('navigation')).toBeNull();
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('same session');
    fireEvent.click(screen.getByRole('button',{name:'Переключить тему'}));expect(send).toHaveBeenCalledWith('ui:update',{theme:'light'});
  });
  it('resets edited question on profile change',()=>{
    const send=vi.fn().mockResolvedValue(true),state=fixture();const {rerender}=render(<Workspace state={state} send={send}/>);
    fireEvent.focus(screen.getByRole('textbox'));fireEvent.change(screen.getByRole('textbox'),{target:{value:'private'}});
    const next={...state,activeProfile:'two',profiles:[{...state.profiles[0],id:'two'}]};rerender(<Workspace state={next} send={send}/>);
    expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('');
  });
  it('searches model names and selects with keyboard',()=>{
    const change=vi.fn();render(<Combo label="Model" value="one" options={[{id:'one',label:'First'},{id:'two',label:'Second'}]} searchable onChange={change}/>);
    fireEvent.click(screen.getByRole('button',{name:'Model'}));fireEvent.change(screen.getByRole('textbox'),{target:{value:'Second'}});
    expect(screen.queryByRole('option',{name:'First'})).toBeNull();fireEvent.click(screen.getByRole('option',{name:'Second'}));expect(change).toHaveBeenCalledWith('two');
  });
})

describe('Stage4 meeting controls', () => {
  const meeting = (mode: NonNullable<State['meeting']>['mode'] = 'manual'): State => ({
    ...fixture(), meeting: {mode, status: 'idle', questions: [], summary: ''},
  })
  const chooseMode = (name: RegExp) => {
    const panel=screen.getByRole('button',{name:'Панели и устройства'})
    if(panel.getAttribute('aria-expanded')==='false')fireEvent.click(panel)
    fireEvent.click(screen.getByRole('button', {name: 'Режим встречи'}))
    fireEvent.click(screen.getByRole('option', {name}))
  }

  it('keeps the existing question editor for older native state', () => {
    render(<Workspace state={fixture()} send={vi.fn()}/>)
    expect(screen.queryByRole('region', {name: 'Встреча'})).toBeNull()
    expect(screen.getByRole('textbox', {name: 'Вопрос помощнику'})).toBeTruthy()
  })

  it('dispatches mode, stop and new commands and displays native mode updates', () => {
    const state = meeting()
    const send = vi.fn().mockResolvedValue(true)
    const {rerender} = render(<Workspace state={state} send={send}/>)
    chooseMode(/С подсказками.*без автопоиска MCP/)
    expect(send).toHaveBeenLastCalledWith('meeting:mode', {mode: 'assisted'})
    rerender(<Workspace state={meeting('assisted')} send={send}/>)
    fireEvent.click(screen.getByRole('button', {name: 'Вопросы и контекст'}))
    expect(screen.getByText(/Обнаруженные вопросы отправляются активной LLM. Ответы выводятся текстом/)).toBeTruthy()
    chooseMode(/Автоматический.*MCP/)
    expect(send).toHaveBeenLastCalledWith('meeting:mode', {mode: 'automatic'})
    rerender(<Workspace state={meeting('automatic')} send={send}/>)
    expect(screen.getByText(/помощник запросит разрешение/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', {name: 'Остановить автоответы и перейти в ручной режим'}))
    expect(send).toHaveBeenLastCalledWith('meeting:stop', {})
    rerender(<Workspace state={state} send={send}/>)
    expect(screen.queryByRole('button', {name: /Остановить автоответы/})).toBeNull()
    fireEvent.click(screen.getByRole('button', {name: 'Начать новую сессию'}))
    expect(send).toHaveBeenLastCalledWith('meeting:new', {})
  })

  it('asks to stop manual recording before changing to split tracks', () => {
    const state = meeting()
    const send = vi.fn().mockResolvedValue(true)
    const {rerender} = render(<Workspace state={{...state, audio: {...state.audio, recording: true}}} send={send}/>)
    chooseMode(/Автоматический/)
    expect(screen.getByRole('status').textContent).toMatch(/Остановите запись.*MIC и SYS/)
    expect(send).not.toHaveBeenCalled()
    rerender(<Workspace state={state} send={send}/>)
    chooseMode(/Автоматический/)
    expect(send).toHaveBeenCalledWith('meeting:mode', {mode: 'automatic'})
  })

  it('reviews a compact session and edits a selected numeric question in the original textarea', async () => {
    const state = meeting('automatic')
    const send = vi.fn().mockResolvedValue(true)
    state.ui = {...state.ui, mode: 'compact', compactQuestionCollapsed: true}
    state.meeting = {mode: 'automatic', status: 'paused', summary: 'Обсуждался график работ', questions: [{
      id: 12, text: 'Какой срок?', source: 'sys', status: 'answered', answer: 'Поставка в июле',
      sources: [{connection: 'Документы', tool: 'read_docs'}, 'Протокол встречи'],
    }]}
    const {rerender} = render(<Workspace state={state} send={send}/>)
    fireEvent.click(screen.getByRole('button',{name:'Панели и устройства'}))
    const controls = within(screen.getByRole('region', {name: 'Встреча'}))
    expect(controls.getByRole('status').textContent).toBe('Автоответы на паузе')
    const disclosure = controls.getByRole('button', {name: /Вопросы и контекст/})
    expect(disclosure.getAttribute('aria-expanded')).toBe('false')
    expect(controls.queryByRole('button', {name: 'Какой срок?'})).toBeNull()
    fireEvent.click(disclosure)
    const select = controls.getByRole('button', {name: 'Какой срок?', description: 'Системный звук · Отвечено'})
    expect(controls.getByText('Обсуждался график работ')).toBeTruthy()
    expect(controls.getByText('Ответ и источники').closest('details')?.open).toBe(false)
    expect(controls.getByText('Поставка в июле')).toBeTruthy()
    expect(controls.getByText('Документы · read_docs')).toBeTruthy()
    expect(controls.getByText('Протокол встречи')).toBeTruthy()
    fireEvent.click(select)
    expect(send).toHaveBeenCalledWith('meeting:select', {id: 12})
    await waitFor(() => expect(send).toHaveBeenCalledWith('ui:update', {compactQuestionCollapsed: false}))
    rerender(<Workspace state={{...state, question: 'Какой срок?', questionEdited: true, ui: {...state.ui, compactQuestionCollapsed: false}}} send={send}/>)
    const editor = screen.getByRole<HTMLTextAreaElement>('textbox', {name: 'Вопрос помощнику'})
    expect(editor.value).toBe('Какой срок?')
    fireEvent.change(editor, {target: {value: 'Какой срок поставки?'}})
    expect(send).toHaveBeenLastCalledWith('question:set', {text: 'Какой срок поставки?'})
    expect(send.mock.calls.map(([action]) => action)).not.toContain('answer:request')
  })
})
