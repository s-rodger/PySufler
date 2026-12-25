import { fireEvent, render, screen } from '@testing-library/react'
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
describe('Desktop workspace',()=>{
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
    const state=fixture();state.stt={state:'error',message:'Модель не загружена',seconds:45};state.ai={state:'generating',message:'Генерация',seconds:null};
    render(<Workspace state={state} send={vi.fn().mockResolvedValue(true)}/>);
    expect(screen.getByText(/Модель не загружена/)).toBeTruthy();expect(screen.getByText(/Генерация/)).toBeTruthy();
  });
  it('navigates through all six real screens',()=>{
    render(<Workspace state={fixture()} send={vi.fn().mockResolvedValue(true)}/>);
    for(const name of ['AI-профили и модели','STT и аудио','История','Настройки','Диагностика','Помощник']){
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
    fireEvent.click(screen.getByRole('switch',{name:'Включить SYS'}));
    expect(send).toHaveBeenCalledWith('settings:save',{system_audio_enabled:true});
  });
  it('exposes native secret entry without a key input',()=>{
    const send=vi.fn().mockResolvedValue(true);render(<Workspace state={fixture()} send={send}/>);
    fireEvent.click(screen.getByRole('button',{name:'AI-профили и модели'}));fireEvent.click(screen.getByRole('button',{name:/Test profile/}));
    fireEvent.click(screen.getByRole('button',{name:'Изменить'}));
    expect(send).toHaveBeenCalledWith('secret:edit',{id:'one'});expect(document.querySelector('input[type=password]')).toBeNull();
  });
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
