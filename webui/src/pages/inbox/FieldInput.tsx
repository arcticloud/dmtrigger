import { useState } from 'react'
import { useMessages } from '../../i18n'
import type { Field } from '../../types'
import { Input, Select } from '../../ui'
import { T } from './texts'

export type FieldValue = string | number | boolean

/** What was typed, as the server stores it. `null` clears the field, `undefined` means it does not fit. */
export function parseValue(field: Pick<Field, 'type' | 'options'>, raw: string): FieldValue | null | undefined {
  const text = raw.trim()
  if (!text) return null
  switch (field.type) {
    case 'number': { const value = Number(text.replace(/[\s\u00a0]/g, '').replace(',', '.')); return Number.isFinite(value) ? value : undefined }
    case 'bool': return /^(true|yes|1|да)$/i.test(text) ? true : /^(false|no|0|нет)$/i.test(text) ? false : undefined
    case 'date': {
      const dotted = /^(\d{1,2})\.(\d{1,2})\.(\d{4})$/.exec(text)
      const iso = dotted ? `${dotted[3]}-${dotted[2].padStart(2, '0')}-${dotted[1].padStart(2, '0')}` : text
      const parsed = /^\d{4}-\d{2}-\d{2}$/.test(iso) ? new Date(`${iso}T00:00:00Z`) : null
      return parsed && !Number.isNaN(parsed.getTime()) && parsed.toISOString().startsWith(iso) ? iso : undefined
    }
    case 'enum': return field.options?.includes(text) ? text : undefined
    default: return raw
  }
}

export function useShowValue() {
  const t = useMessages(T)
  return (field: Field, value: unknown): string => {
    if (value === undefined || value === null || value === '') return ''
    if (field.type === 'bool') return value ? t.yes : t.no
    if (field.type === 'date') { const at = new Date(`${String(value)}T12:00:00`); return Number.isNaN(at.getTime()) ? String(value) : at.toLocaleDateString(document.documentElement.lang) }
    if (field.type === 'number' && typeof value === 'number') return value.toLocaleString(document.documentElement.lang)
    return typeof value === 'object' ? JSON.stringify(value) : String(value)
  }
}

/** One value of any type. Choices save at once, typed text saves on Enter or on leaving the field; Escape puts the old value back. */
export function FieldInput({ field, value, onSave, id, label, placeholder, className = '', check }: {
  field: Pick<Field, 'type' | 'options'>; value: unknown; id?: string; label: string; placeholder?: string; className?: string
  onSave: (value: FieldValue | null) => void; check?: (text: string) => string | null
}) {
  const t = useMessages(T)
  const shown = value === undefined || value === null ? '' : String(value)
  const [text, setText] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const common = { id, 'aria-label': label, className }
  if (field.type === 'bool' || field.type === 'enum') {
    const options = field.type === 'bool' ? [['true', t.yes], ['false', t.no]] : (field.options ?? []).map((option) => [option, option])
    return (
      <Select {...common} value={shown} data-empty={!shown || undefined} onChange={(event) => onSave(parseValue(field, event.target.value) ?? null)}>
        <option value="">{placeholder ?? t.notSet}</option>
        {options.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
      </Select>
    )
  }
  const commit = () => {
    if (text === null || text === shown) { setText(null); setError(null); return }
    const next = parseValue(field, text)
    const problem = next === undefined ? (field.type === 'number' ? t.badNumber : t.errValue) : next !== null ? check?.(text.trim()) ?? null : null
    if (problem) { setError(problem); return }
    setText(null)
    setError(null)
    onSave(next ?? null)
  }
  return <>
    <Input {...common} type={field.type === 'date' ? 'date' : 'text'} inputMode={field.type === 'number' ? 'decimal' : undefined}
      value={text ?? shown} placeholder={placeholder ?? t.notSet} aria-invalid={error ? true : undefined}
      onChange={(event) => { setText(event.target.value); setError(null) }} onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === 'Enter') commit()
        if (event.key === 'Escape' && text !== null) { event.stopPropagation(); setText(null); setError(null) }
      }} />
    {error && <p className="field__error" role="alert">{error}</p>}
  </>
}
