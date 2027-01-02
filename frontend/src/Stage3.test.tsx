import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { Workspace } from './App'
import { STTProfiles } from './STTProfiles'
import { AgentConfirmation, AgentContext, Integrations } from './Integrations'
import type { State } from './types'

const fixture = (): State => ({
  question:'',transcript:'',answer:'',questionEdited:false,status:'Готов',error:null,
  profiles:[{id:'ai',name:'AI',scope:'work',provider:'openai',hasKey:false,models:[],checks:{},settings:{llm_api_type:'openai',llm_url:'http://localhost/v1',llm_model:'model',temperature:0.2,max_tokens:300,llm_timeout:90,connect_timeout:10,stream_answers:true}}],activeProfile:'ai',
  config:{whisper_url:'http://localhost/stt',language:'ru',input_device:null,system_audio_device:null,auto_system_loopback:true,mic_enabled:true,system_audio_enabled:false,live_transcription:true,live_chunk_seconds:2,save_history:false,diagnostic_mode:false,hotkey:'ctrl+alt+a',buffer_minutes:10,chunk_seconds:8},
  connection:{state:'unknown',checks:{}},generating:false,audio:{recording:false,seconds:0,micOpen:false,sysOpen:false,micLevel:0,sysLevel:0},devices:{inputs:[],loopbacks:[]},history:[],ui:{theme:'dark',collapsed:false,mode:'full',topmost:false,split:43},
  sttProfiles:{activeId:'speech',profiles:[{id:'speech',name:'Рабочая речь',scope:'work',settings:{whisper_url:'http://localhost/stt',stt_model:'large-v3',language:'ru',stt_timeout:120,live_chunk_seconds:3,live_transcription:true,stt_vad:true,stt_buffer_seconds:60}},{id:'other',name:'Личная речь',scope:'personal',settings:{whisper_url:'http://localhost/personal',stt_model:'small',language:'en',stt_timeout:60,live_chunk_seconds:2,live_transcription:false,stt_vad:false,stt_buffer_seconds:30}}]},
  integrations:{agentEnabled:false,events:[],sources:[],connections:[{id:'docs',name:'Документы',kind:'http',url:'http://localhost/mcp',command:'',args:[],workspace:'',enabled:true,scope:'work',hasKey:true,state:'online',tools:[{name:'read_docs',description:'Найти документы',inputSchema:{type:'object',properties:{query:{type:'string'}}},enabled:true,readOnly:true},{name:'write_docs',description:'Изменить документ',inputSchema:{type:'object'},enabled:false,readOnly:false}]}]},
})
const sender = () => vi.fn().mockResolvedValue(true)
const click = (name:string | RegExp) => fireEvent.click(screen.getByRole('button',{name}))

it('keeps generation details collapsed and offers continuation only for an available answer', async () => {
  const state={...fixture(),answer:'Первая часть.',answerCanContinue:true,
    generationUsage:{limit:24,estimatedVisible:5,limitReached:true}}
  const send=sender()
  const {rerender}=render(<Workspace state={state} send={send}/>)
  const details=screen.getByText('Бюджет генерации · исчерпан').closest('details')
  expect(details?.open).toBe(false)
  expect(within(details!).getByText(/≈ 5 токенов/)).toBeTruthy()
  click('Продолжить ответ')
  await waitFor(()=>expect(send).toHaveBeenCalledWith('answer:continue'))
  rerender(<Workspace state={{...state,answer:'Встреча в среду.',answerSource:'calendar',
    generationUsage:null,answerCanContinue:false}} send={send}/>)
  expect(screen.queryByText(/Бюджет генерации/)).toBeNull()
  expect(screen.queryByRole('button',{name:'Продолжить ответ'})).toBeNull()
})

describe('MCP runtime state updates', () => {
  it('lets enabled read-only tools opt in to automatic search independently of the allowlist', async () => {
    const state = fixture(), send = sender()
    const connection = state.integrations!.connections[0]
    connection.tools[1].enabled = true
    connection.tools.push({...connection.tools[0], name: 'disabled_read', enabled: false})
    const {rerender} = render(<Integrations state={state} send={send}/>)
    click('Настроить Документы')
    const autoRead = screen.getByRole('switch', {name: 'Разрешить автопоиск'})
    expect(autoRead.getAttribute('aria-checked')).toBe('false')
    fireEvent.focus(autoRead)
    expect(screen.getByRole('tooltip').textContent).toMatch(/доверенных инструментов/)
    fireEvent.click(autoRead)
    await waitFor(() => expect(send).toHaveBeenLastCalledWith('mcp:auto-read', {id: 'docs', tool: 'read_docs', enabled: true}))
    const updated = structuredClone(state)
    updated.integrations!.connections[0].tools[0].autoRead = true
    rerender(<Integrations state={updated} send={send}/>)
    expect(autoRead.getAttribute('aria-checked')).toBe('true')
    fireEvent.click(autoRead)
    await waitFor(() => expect(send).toHaveBeenLastCalledWith('mcp:auto-read', {id: 'docs', tool: 'read_docs', enabled: false}))
    expect(send.mock.calls.map(([action]) => action)).not.toContain('mcp:select-tools')
    expect(screen.getByRole('switch', {name: 'Инструмент read_docs'}).getAttribute('aria-checked')).toBe('true')
  })

  it('does not turn a clean editor dirty after discovery or key update', async () => {
    const state=fixture(),send=sender();const view=render(<Integrations state={state} send={send}/>);
    click('Настроить Документы');
    const updated=structuredClone(state);updated.integrations!.connections[0].state='ready';updated.integrations!.connections[0].tools.push({name:'new_tool',description:'new',inputSchema:{},enabled:false,readOnly:true});
    view.rerender(<Integrations state={updated} send={send}/>);
    expect((screen.getByRole('button',{name:'Проверить MCP'}) as HTMLButtonElement).disabled).toBe(false);
    const secured=structuredClone(updated);secured.integrations!.connections[0].hasKey=true;secured.integrations!.connections[0].enabled=false;
    view.rerender(<Integrations state={secured} send={send}/>);
    await waitFor(()=>expect(screen.getByRole('switch',{name:'Подключение включено'}).getAttribute('aria-checked')).toBe('false'));
    expect((screen.getByRole('button',{name:'Проверить MCP'}) as HTMLButtonElement).disabled).toBe(false);
  });
})

describe('Stage3 STT profiles', () => {
  it('saves all STT settings using a dedicated profile action', async () => {
    const state=fixture(),send=sender();render(<STTProfiles state={state} send={send}/>);
    click('Рабочая речь · Активный'); fireEvent.mouseDown(screen.getByRole('tab',{name:'Распознавание'}),{button:0});
    fireEvent.change(screen.getByLabelText('Модель STT'),{target:{value:'turbo'}});
    click('Определение речи');fireEvent.click(screen.getByRole('option',{name:'Выключен'}));
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Производительность'}),{button:0});
    fireEvent.change(screen.getByLabelText('Ожидание распознавания, с'),{target:{value:'180'}});
    click('Сохранить STT-профиль');
    await waitFor(() => expect(send).toHaveBeenCalledWith('stt:save',{...state.sttProfiles!.profiles[0],settings:{...state.sttProfiles!.profiles[0].settings,stt_model:'turbo',stt_timeout:180,stt_vad:false}}));
    expect(send.mock.calls.some(c => c[0] === 'settings:save')).toBe(false);
  });
  it('creates a profile in the active AI scope and preserves a failed draft', async () => {
    const send=vi.fn().mockResolvedValue(false);render(<STTProfiles state={fixture()} send={send}/>);
    click('Добавить подключение');click('TinyASR Local');click('Сохранить STT-профиль');
    await screen.findByRole('alert');
    expect((screen.getByLabelText('Название STT-профиля') as HTMLInputElement).value).toBe('TinyASR Local');
    expect(screen.queryByLabelText('Адрес сервера')).toBeNull();
    expect(send).toHaveBeenCalledWith('stt:save',expect.objectContaining({id:'',scope:'work',settings:expect.objectContaining({stt_api_type:'tinyasr_local',stt_vad:null,stt_processing_mode:'live'})}));
  });
  it('selects and deletes profiles with explicit delete confirmation', async () => {
    const send=sender(),state=fixture();state.sttProfiles!.profiles[1].scope='work';render(<STTProfiles state={state} send={send}/>);
    click('Активный STT-профиль');fireEvent.click(screen.getByRole('option',{name:/Личная речь/}));
    await waitFor(() => expect(send).toHaveBeenCalledWith('stt:select',{id:'other'}));
    click('Рабочая речь · Активный');click('Удалить STT-профиль');
    expect(send).not.toHaveBeenCalledWith('stt:delete',expect.anything());
    fireEvent.click(within(screen.getByRole('dialog',{name:'Удалить STT-профиль?'})).getByRole('button',{name:'Подтвердить'}));
    await waitFor(() => expect(send).toHaveBeenCalledWith('stt:delete',{id:'speech'}));
  });
  it('protects unsaved drafts and blocks profile changes while recording', () => {
    const state=fixture(),send=sender();state.sttProfiles!.profiles[1].scope='work';const {rerender}=render(<STTProfiles state={state} send={send}/>);
    click('Рабочая речь · Активный');fireEvent.mouseDown(screen.getByRole('tab',{name:'Распознавание'}),{button:0});fireEvent.change(screen.getByLabelText('Язык STT'),{target:{value:'en'}});
    click('Закрыть');expect(screen.getByRole('dialog',{name:'Отменить изменения STT-профиля?'})).toBeTruthy();
    fireEvent.click(within(screen.getByRole('dialog',{name:'Отменить изменения STT-профиля?'})).getByRole('button',{name:'Отмена'}));
    expect((screen.getByLabelText('Язык STT') as HTMLInputElement).value).toBe('en');
    rerender(<STTProfiles state={{...state,audio:{...state.audio,recording:true}}} send={send}/>);
    expect((screen.getByRole('button',{name:'Активный STT-профиль'}) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button',{name:'Добавить подключение'}) as HTMLButtonElement).disabled).toBe(true);
  });
  it('distinguishes live retention from recording limits and saves the real STT timings', async () => {
    const state=fixture(),send=sender()
    render(<STTProfiles state={state} send={send}/>)
    click('Рабочая речь · Активный')
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Распознавание'}),{button:0})
    expect(screen.getByText(/Промежуточный текст появляется во время записи/)).toBeTruthy()
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Производительность'}),{button:0})
    fireEvent.change(screen.getByLabelText('Хранить звук, с'), {target:{value:'30'}})
    fireEvent.change(screen.getByLabelText('Подключение, сек'), {target:{value:'7'}})
    fireEvent.change(screen.getByLabelText('Длительность фразы, с'), {target:{value:'6'}})
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Распознавание'}),{button:0})
    const toggle=screen.getByRole('switch',{name:'Распознавание во время записи'})
    fireEvent.click(toggle)
    expect(screen.getByText(/остановится через 30 с/)).toBeTruthy()
    fireEvent.click(toggle)
    click('Сохранить STT-профиль')
    await waitFor(()=>expect(send).toHaveBeenCalledWith('stt:save',expect.objectContaining({
      settings:expect.objectContaining({stt_buffer_seconds:30,chunk_seconds:6,stt_connect_timeout:7,stt_processing_mode:'live'})
    })))
  })

  it('fixes STT scope, hides other scopes and supports server VAD plus final mode', async () => {
    const state=fixture(),send=sender();render(<STTProfiles state={state} send={send}/>);
    expect(screen.queryByRole('button',{name:'Личная речь'})).toBeNull();
    click('Рабочая речь · Активный');
    expect((screen.getByRole('button',{name:'Область STT-профиля'}) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Распознавание'}),{button:0});
    click('Определение речи');fireEvent.click(screen.getByRole('option',{name:'По умолчанию на сервере'}));
    fireEvent.click(screen.getByRole('switch',{name:'Распознавание во время записи'}));click('Сохранить STT-профиль');
    await waitFor(() => expect(send).toHaveBeenCalledWith('stt:save',expect.objectContaining({scope:'work',settings:expect.objectContaining({stt_vad:null,live_transcription:false,stt_processing_mode:'final'})})));
  });
})

describe('Stage3 MCP and Agent Hub', () => {
  it('navigates to MCP and keeps legacy snapshots functional', () => {
    const state=fixture();delete state.sttProfiles;delete state.integrations;
    render(<Workspace state={state} send={sender()}/>);click('Подключения');click('MCP');
    expect(screen.getByText('Интеграции недоступны в текущей версии backend.')).toBeTruthy();
    click('Распознавание речи');expect(screen.getByLabelText('Whisper endpoint')).toBeTruthy();
  });
  it('saves only public connection configuration and uses native key dialog', async () => {
    const state=fixture(),send=sender();render(<Integrations state={state} send={send}/>);
    click('Настроить Документы');click('Настроить ключ');
    await waitFor(() => expect(send).toHaveBeenCalledWith('mcp:key',{id:'docs'}));
    expect(screen.queryByLabelText(/API.key/i)).toBeNull();
    fireEvent.change(screen.getByLabelText('Название подключения'),{target:{value:'Новые документы'}});
    click('Сохранить подключение');
    await waitFor(() => expect(send).toHaveBeenCalledWith('mcp:save',{id:'docs',name:'Новые документы',kind:'http',url:'http://localhost/mcp',command:'',args:[],workspace:'',enabled:true,scope:'work'}));
  });
  it('validates stdio arguments before dispatch', async () => {
    const send=sender();render(<Integrations state={fixture()} send={send}/>);click('Добавить подключение');click('HTTP MCP');
    click('Тип подключения');fireEvent.click(screen.getByRole('option',{name:'Локальный stdio'}));
    fireEvent.change(screen.getByLabelText('Команда stdio'),{target:{value:'python'}});
    fireEvent.change(screen.getByLabelText('Аргументы команды (JSON-массив строк)'),{target:{value:'[1]'}});
    click('Сохранить подключение');expect(screen.getByRole('alert').textContent).toContain('массивом строк');expect(send).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('Аргументы команды (JSON-массив строк)'),{target:{value:'["server.py","--read-only"]'}});
    click('Сохранить подключение');expect(send).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog').textContent).toContain('python server.py --read-only');
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Подтвердить'}));
    await waitFor(() => expect(send).toHaveBeenCalledWith('mcp:save',expect.objectContaining({kind:'stdio',command:'python',args:['server.py','--read-only'],scope:'work'})));
  });
  it('checks only the manually configured Hub workspace and shows BLOCKED', async () => {
    const state=fixture(),send=sender();Object.assign(state.integrations!.connections[0],{kind:'hub',workspace:'Работа',url:'http://localhost:3000',state:'blocked',error:'BLOCKED 404: pysufler не поддерживается',workspaces:[{id:'manual',name:'Работа'}]});
    render(<Integrations state={state} send={send}/>);click('Настроить Документы');
    expect((screen.getByLabelText('Метка workspace') as HTMLInputElement).value).toBe('Работа');
    expect(screen.getByText('Настроенный workspace: Работа')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('BLOCKED 404');
    click('Проверить настроенный workspace');await waitFor(() => expect(send).toHaveBeenCalledWith('mcp:workspaces',{id:'docs'}));
    expect(screen.queryByRole('button',{name:/обнаружить|зарегистрировать|codex/i})).toBeNull();
  });
  it('checks MCP, selects tools and reflects updated snapshot tools', async () => {
    const state=fixture(),send=sender();const {rerender}=render(<Integrations state={state} send={send}/>);click('Настроить Документы');
    click('Проверить MCP');await waitFor(() => expect(send).toHaveBeenCalledWith('mcp:check',{id:'docs'}));
    await waitFor(() => expect((screen.getByRole('button',{name:'Проверить MCP'}) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('switch',{name:'Инструмент write_docs'}));
    await waitFor(() => expect(send).toHaveBeenCalledWith('mcp:select-tools',{id:'docs',tools:[{name:'read_docs',enabled:true},{name:'write_docs',enabled:true}]}));
    const next=structuredClone(state);next.integrations!.connections[0].tools[1].enabled=true;
    rerender(<Integrations state={next} send={send}/>);
    expect(screen.getByRole('switch',{name:'Инструмент write_docs'}).getAttribute('aria-checked')).toBe('true');
    await waitFor(() => expect((screen.getByRole('button',{name:'Проверить MCP'}) as HTMLButtonElement).disabled).toBe(false));
  });
  it('manually calls only enabled read tools with validated arguments', async () => {
    const state=fixture(),send=sender();state.integrations!.connections[0].tools[1].enabled=true;
    render(<Integrations state={state} send={send}/>);fireEvent.mouseDown(screen.getByRole('tab',{name:'Ручной поиск'}),{button:0});click('Инструмент чтения');
    expect(screen.queryByRole('option',{name:/write_docs/})).toBeNull();
    fireEvent.click(screen.getByRole('option',{name:'Документы · read_docs'}));
    fireEvent.change(screen.getByLabelText('Параметры поиска (JSON)'),{target:{value:'[]'}});click('Выполнить поиск');
    expect(send).not.toHaveBeenCalled();expect(screen.getByRole('alert')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Параметры поиска (JSON)'),{target:{value:'{"query":"Протокол встречи"}'}});click('Выполнить поиск');
    await waitFor(() => expect(send).toHaveBeenCalledWith('agent:search',{connectionId:'docs',tool:'read_docs',arguments:{query:'Протокол встречи'}}));
  });
  it('toggles Agent and confirms connection deletion', async () => {
    const send=sender();render(<Integrations state={fixture()} send={send}/>);
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Agent и журнал'}),{button:0});
    fireEvent.click(screen.getByRole('switch',{name:'Использовать Agent'}));await waitFor(() => expect(send).toHaveBeenCalledWith('agent:toggle',{enabled:true}));
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Подключения'}),{button:0});
    click('Настроить Документы');click('Удалить подключение');
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Подтвердить'}));
    await waitFor(() => expect(send).toHaveBeenCalledWith('mcp:delete',{id:'docs'}));
  });
  it('requires confirmation before stdio checking and manual calls', async () => {
    const state=fixture(),send=sender();Object.assign(state.integrations!.connections[0],{kind:'stdio',command:'python',args:['server.py']});
    render(<Integrations state={state} send={send}/>);click('Настроить Документы');
    click('Проверить MCP');expect(send).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Отмена'}));expect(send).not.toHaveBeenCalled();
    click('Проверить MCP');fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Подтвердить'}));
    await waitFor(() => expect(send).toHaveBeenCalledWith('mcp:check',{id:'docs'}));
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Ручной поиск'}),{button:0});
    await waitFor(() => expect((screen.getByRole('button',{name:'Инструмент чтения'}) as HTMLButtonElement).disabled).toBe(false));
    click('Инструмент чтения');fireEvent.click(screen.getByRole('option',{name:'Документы · read_docs'}));click('Выполнить поиск');
    expect(send.mock.calls.filter(c => c[0] === 'agent:search')).toHaveLength(0);
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Подтвердить'}));
    await waitFor(() => expect(send).toHaveBeenCalledWith('agent:search',{connectionId:'docs',tool:'read_docs',arguments:{}}));
  });
  it('disambiguates identical tool names by connection ID and locks current scope', async () => {
    const state=fixture(),send=sender();state.integrations!.connections.push({...structuredClone(state.integrations!.connections[0]),id:'other-docs',name:'Другие документы'});
    state.integrations!.connections.push({...structuredClone(state.integrations!.connections[0]),id:'private',name:'Личные документы',scope:'personal'});
    render(<Integrations state={state} send={send}/>);expect(screen.queryByRole('button',{name:'Настроить Личные документы'})).toBeNull();
    click('Настроить Документы');expect((screen.getByRole('button',{name:'Область подключения'}) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.mouseDown(screen.getByRole('tab',{name:'Ручной поиск'}),{button:0});
    click('Инструмент чтения');fireEvent.click(screen.getByRole('option',{name:'Другие документы · read_docs'}));click('Выполнить поиск');
    await waitFor(() => expect(send).toHaveBeenCalledWith('agent:search',{connectionId:'other-docs',tool:'read_docs',arguments:{}}));
  });
})

describe('Stage3 assistant context and mutation approval', () => {
  it('shows compact stages and safe tool sources', () => {
    const state=fixture();state.ui.mode='compact';state.integrations!.agentEnabled=true;
    state.integrations!.events=[{stage:'Поиск',state:'running',message:'Чтение документов'}];
    state.integrations!.sources=[{title:'Протокол',url:'https://example.test/meeting'},{title:'Небезопасный URL',url:'javascript:alert(1)'}];
    render(<Workspace state={state} send={sender()}/>);
    click('Панели и устройства');
    expect(screen.getByText(/Поиск · running · Чтение документов/)).toBeTruthy();
    fireEvent.click(screen.getByText('Источники инструментов · 2'));
    expect(screen.getByRole('link',{name:'Протокол'}).getAttribute('href')).toBe('https://example.test/meeting');
    expect(screen.queryByRole('link',{name:'Небезопасный URL'})).toBeNull();
  });
  it.each([true,false])('requires explicit user approval=%s with request ID', async approved => {
    const state=fixture(),send=sender();state.integrations!.events=[{requestId:'request-1',state:'confirmation_required',tool:'write_docs',message:'Обновить протокол?',arguments:{id:'meeting'}}];
    render(<AgentConfirmation state={state} send={send}/>);expect(send).not.toHaveBeenCalled();
    click(approved ? 'Разрешить изменение' : 'Отмена');
    await waitFor(() => expect(send).toHaveBeenCalledWith('agent:confirm',{approved,requestId:'request-1'}));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });
  it('keeps failed approvals reviewable and retries without auto approval', async () => {
    const state=fixture(),send=vi.fn().mockResolvedValue(false);state.integrations!.events=[{requestId:'request-2',state:'confirmation_required',tool:'write_docs'}];
    render(<AgentConfirmation state={state} send={send}/>);click('Разрешить изменение');
    await screen.findByRole('alert');expect(screen.getByRole('dialog')).toBeTruthy();expect(send).toHaveBeenCalledTimes(1);
  });
  it('does not render agent chrome for legacy state', () => {
    const state=fixture();delete state.integrations;const {container}=render(<AgentContext state={state}/>);expect(container.textContent).toBe('');
  });
  it('clears live agent stage text once generation finishes', () => {
    const state=fixture()
    state.integrations!.events=[{kind:'stage',message:'Формирую ответ'}]
    const {rerender}=render(<AgentContext state={{...state,generating:true}}/>)
    expect(screen.getByText('Формирую ответ')).toBeTruthy()
    rerender(<AgentContext state={{...state,generating:false}}/>)
    expect(screen.queryByText('Формирую ответ')).toBeNull()
  })
  it('renders backend tool provenance and manual search result as text', () => {
    const state=fixture();state.integrations!.sources=[{connection:'Документы',tool:'read_docs'}];state.integrations!.events=[{kind:'result',tool:'read_docs',result:{content:[{type:'text',text:'<script>untrusted</script>'}]}}];
    render(<AgentContext state={state}/>);
    fireEvent.click(screen.getByText('Источники инструментов · 1'));expect(screen.getByText('Документы · read_docs')).toBeTruthy();
    fireEvent.click(screen.getByText('Результат · read_docs'));expect(screen.getByText(/<script>untrusted<\/script>/)).toBeTruthy();expect(document.querySelector('script')).toBeNull();
  });
})
