import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { SafeMarkdown } from './Markdown'

it('renders headings, lists, tables, emphasis and copies full code',()=>{
  const copy=vi.fn()
  render(<SafeMarkdown onCopy={copy} text={'# Plan\n\n- **First**\n- Second\n\n| Key | Value |\n| --- | --- |\n| one | two |\n\n```python\nprint("ok")\n```'}/>);
  expect(screen.getByRole('heading',{name:'Plan'})).toBeTruthy();expect(screen.getByRole('table')).toBeTruthy();
  expect(document.querySelector('strong')?.textContent).toBe('First');expect(screen.getAllByRole('listitem')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button',{name:'Копировать код'}));expect(copy).toHaveBeenCalledWith('print("ok")\n');
});
it('does not execute HTML or load images or navigable URLs',()=>{
  render(<SafeMarkdown text={'<script>window.pwned=1</script>\n\n<img src="https://example.invalid/a">\n\n![image](https://example.invalid/private)\n\n[link](javascript:alert(1))'}/>);
  expect(document.querySelector('script,img,iframe,a[href]')).toBeNull();
  expect((window as unknown as {pwned?:number}).pwned).toBeUndefined();
});
