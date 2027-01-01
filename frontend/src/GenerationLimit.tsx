import { useState } from 'react'
import { Field } from './components'

const presets = [256, 512, 1024, 2048, 4096]

export function validGenerationLimit(value:number, maximum?:number) {
  return Number.isSafeInteger(value) && value >= 0 && (maximum === undefined || value <= maximum)
}

export function GenerationLimit({value, maximum, change}: {value:number;maximum?:number;change:(value:number)=>void}) {
  const [custom,setCustom] = useState(false)
  const own = custom || (value !== 0 && !presets.includes(value))
  const invalid = !validGenerationLimit(value,maximum)
  return <div>
    <Field label="Лимит генерации">
      <select aria-label="Лимит генерации" value={own ? 'custom' : String(value)} onChange={event=>{
        const next = event.target.value
        setCustom(next === 'custom')
        change(next === 'custom' ? NaN : Number(next))
      }}>
        <option value="0">Автоматически (по умолчанию)</option>
        {presets.map(limit=><option key={limit} value={limit} disabled={maximum !== undefined && limit > maximum}>
          {limit.toLocaleString('ru-RU')} токенов
        </option>)}
        <option value="custom">{own && value > 0 ? 'Свой: '+value.toLocaleString('ru-RU') : 'Свой лимит…'}</option>
      </select>
    </Field>
    {own&&<Field label="Свой лимит в токенах">
      <input aria-label="Свой лимит в токенах" type="number" min={1} max={maximum} step={1} aria-invalid={invalid}
        value={Number.isFinite(value) ? value : ''} onChange={event=>{
          const number = event.target.valueAsNumber
          change(number === 0 ? NaN : number)
        }}/>
    </Field>}
    {maximum !== undefined&&<p className="hint">AI Agent Hub принимает до {maximum} токенов.</p>}
    {invalid&&<p className="failed" role="status">Введите целое положительное число{maximum ? ' не больше '+maximum : ''}.</p>}
    <p className="hint">Токены — части текста. Лимит ограничивает объём генерации, а не длину вопроса. Рассуждения некоторых моделей тоже тратят бюджет. Автоматический режим использует ограничения провайдера.</p>
  </div>
}
