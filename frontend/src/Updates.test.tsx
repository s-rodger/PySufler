import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { Updates } from './Updates'
import type { UpdateState } from './types'

const current: UpdateState = {
  busy:'', status:'up-to-date', current:'3.0.1', available:'', notify:false, prepared:false,
  automatic:true, message:'Установлена актуальная версия.', notes:'', versions:['3.0.0'],
}

describe('Update center', () => {
  it('only sends the automatic-check preference and exposes rollback', () => {
    const send = vi.fn().mockResolvedValue(true)
    render(<Updates state={current} send={send}/>)
    expect(screen.getByRole('status').textContent).toBe(current.message)
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(screen.queryByText(/Github|Ed25519|токен|локальный каталог/i)).toBeNull()
    fireEvent.click(screen.getByRole('switch', {name:'Автоматическая проверка обновлений'}))
    expect(send).toHaveBeenLastCalledWith('update:save', {automatic:false})
    fireEvent.click(screen.getByRole('button', {name:'Проверить обновления'}))
    expect(send).toHaveBeenLastCalledWith('update:check')
    fireEvent.click(screen.getByText('Откат к предыдущей версии'))
    fireEvent.click(screen.getByRole('button', {name:'Вернуться к 3.0.0'}))
    expect(send).toHaveBeenLastCalledWith('update:launch', {version:'3.0.0'})
  })

  it('shows transfer progress and distinguishes ready-to-install from failure', () => {
    const send = vi.fn().mockResolvedValue(true)
    const downloading: UpdateState = {...current, status:'downloading', busy:'stage', available:'3.0.2',
      message:'Скачиваю обновление…', transfer:{received:1048576,total:2097152,attempt:1}}
    const {rerender} = render(<Updates state={downloading} send={send}/>)
    expect(screen.getByRole('progressbar').getAttribute('value')).toBe('1048576')
    fireEvent.click(screen.getByRole('button', {name:'Отменить'}))
    expect(send).toHaveBeenLastCalledWith('update:cancel')
    rerender(<Updates state={{...current, status:'ready', available:'3.0.2', prepared:true}} send={send}/>)
    fireEvent.click(screen.getByRole('button', {name:'Установить 3.0.2'}))
    expect(send).toHaveBeenLastCalledWith('update:launch', {version:'3.0.2'})
    rerender(<Updates state={{...current,status:'connection-error',message:'Не удалось подключиться.'}} send={send}/>)
    expect(screen.getByRole('alert').textContent).toBe('Не удалось подключиться.')
    rerender(<Updates state={{...current,status:'authenticity-error',message:'Не удалось проверить подлинность обновления.'}} send={send}/>)
    expect(screen.getByRole('alert').textContent).toContain('подлинность')
    expect(screen.queryByText('Установлена актуальная версия.')).toBeNull()
  })
})
