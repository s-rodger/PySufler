import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { AboutDialog } from './About'
import { IconButton } from './components'

it('shows public build identity and closes using Escape',()=>{
  const close=vi.fn();render(<AboutDialog info={{version:'2.0.0.23 preview',commit:'abc123def456',built_at:'2026-01-01T00:00:00Z'}} onClose={close}/>);
  expect(screen.getByRole('dialog',{name:'О программе PySufler'})).toBeTruthy();
  expect(screen.getByText('abc123def456')).toBeTruthy();expect(screen.getByText('2.0.0.23 preview')).toBeTruthy();
  fireEvent.keyDown(document,{key:'Escape'});expect(close).toHaveBeenCalledOnce();
});
it('renders local themed tooltip instead of native title popup',()=>{
  render(<IconButton label="Закрепить окно">P</IconButton>);
  const button=screen.getByRole('button',{name:'Закрепить окно'});expect(button.getAttribute('title')).toBeNull();
  fireEvent.mouseEnter(button);expect(screen.getByRole('tooltip').textContent).toBe('Закрепить окно');
  fireEvent.mouseLeave(button);expect(screen.queryByRole('tooltip')).toBeNull();
});
