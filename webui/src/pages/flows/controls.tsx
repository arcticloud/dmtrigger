/** Form controls that only the flow builder needs. */
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react'
import { flushSync } from 'react-dom'
import { Check, ChevronDown, LoaderCircle, Plus, Search, X } from 'lucide-react'
import { useErrorText } from '../../lib/data'
import { useMessages } from '../../i18n'
import type { Field as FieldRecord } from '../../types'
import { Field, Input, Select, useFeedback } from '../../ui'
import { pieces } from './spec'
import { M } from './text'

/** Places a `popover` next to a box and keeps it inside the window. */
export function place(node: HTMLElement, box: { left: number; top: number; bottom: number; width?: number }, gap = 6) {
  const left = Math.max(12, Math.min(box.left, window.innerWidth - node.offsetWidth - 12))
  const fits = box.bottom + gap + node.offsetHeight <= window.innerHeight - 12
  node.style.left = `${left}px`
  node.style.top = `${fits ? box.bottom + gap : Math.max(12, box.top - gap - node.offsetHeight > 12 ? box.top - gap - node.offsetHeight : window.innerHeight - 12 - node.offsetHeight)}px`
}

function arrows(event: KeyboardEvent<HTMLElement>) {
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  event.preventDefault()
  const all = [...event.currentTarget.querySelectorAll<HTMLElement>('input, [role=option]')]
  const at = all.indexOf(document.activeElement as HTMLElement)
  all[(at + (event.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length]?.focus()
}

export interface Option { value: string; label: string; hint?: string; icon?: ReactNode }

/** A select with search that can create what is missing. */
export function Combo({ label, value, options, onChange, onCreate, placeholder, empty, hideLabel, createExtra }: {
  label: string; value: string; options: Option[]; onChange: (value: string) => void; onCreate?: (name: string) => Promise<string>
  placeholder?: string; empty?: string; hideLabel?: boolean; createExtra?: ReactNode
}) {
  const t = useMessages(M)
  const { toast } = useFeedback()
  const errorText = useErrorText()
  const popup = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const [shown, setShown] = useState(false)
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const id = useId()
  const current = options.find((option) => option.value === value)
  const needle = query.trim().toLowerCase()
  const found = options.filter((option) => option.label.toLowerCase().includes(needle))
  const canCreate = !!onCreate && !!needle && !options.some((option) => option.label.toLowerCase() === needle)
  const close = () => { popup.current?.hidePopover(); button.current?.focus() }
  const toggle = () => {
    const node = popup.current
    if (!node || !button.current) return
    flushSync(() => { setQuery(''); setShown(true) })
    node.style.width = `${Math.max(240, button.current.offsetWidth)}px`
    node.showPopover()
    place(node, button.current.getBoundingClientRect())
    node.querySelector('input')?.focus()
  }
  const create = async () => {
    if (!onCreate || busy) return
    setBusy(true)
    try { onChange(await onCreate(query.trim())); close() } catch (error) { toast(errorText(error), 'danger') } finally { setBusy(false) }
  }
  return (
    <div className="field">
      <label className={hideLabel ? 'sr-only' : 'field__label'} htmlFor={id}>{label}</label>
      <button ref={button} id={id} type="button" className="input combo" aria-haspopup="listbox" aria-expanded={shown} onClick={toggle}>
        <span className={`truncate${value ? '' : ' faint'}`}>{current ? current.label : value ? t.unknownItem(value) : placeholder ?? t.choose}</span><ChevronDown size={16} aria-hidden />
      </button>
      <div ref={popup} popover="auto" className="menu combo__popup" onToggle={(event) => { if (event.newState === 'closed') setShown(false) }} onKeyDown={arrows}>
        {shown && <>
          {(options.length > 6 || onCreate) && (
            <div className="combo__search"><Input icon={Search} value={query} placeholder={onCreate ? t.find : t.findOnly} aria-label={onCreate ? t.find : t.findOnly} onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); if (found.length && !canCreate) { onChange(found[0].value); close() } else if (canCreate) void create() } }} /></div>
          )}
          <div role="listbox" aria-label={label} className="combo__list">
            {found.map((option) => (
              <button key={option.value} type="button" role="option" aria-selected={option.value === value} className="menu__item" onClick={() => { onChange(option.value); close() }}>
                {option.icon}<span className="combo__text"><span className="truncate">{option.label}</span>{option.hint && <small>{option.hint}</small>}</span>{option.value === value && <Check size={16} aria-hidden />}
              </button>
            ))}
            {!found.length && !canCreate && <p className="combo__empty">{needle ? t.nothing : empty ?? t.nothing}</p>}
          </div>
          {canCreate && <div className="combo__create">{createExtra}
            <button type="button" className="menu__item" role="option" aria-selected={false} onClick={() => void create()}>{busy ? <LoaderCircle size={16} className="spin" aria-hidden /> : <Plus size={16} aria-hidden />}<span className="truncate">{t.create(query.trim())}</span></button></div>}
        </>}
      </div>
    </div>
  )
}

export const FIELD_KINDS = ['text', 'number', 'bool', 'date'] as const
export function FieldKind({ value, onChange }: { value: FieldRecord['type']; onChange: (next: FieldRecord['type']) => void }) {
  const t = useMessages(M)
  return (
    <label className="combo__kind"><span>{t.fieldKind}</span>
      <Select value={value} onChange={(event) => onChange(event.target.value as FieldRecord['type'])}>
        <option value="text">{t.kindText}</option><option value="number">{t.kindNumber}</option><option value="bool">{t.kindBool}</option><option value="date">{t.kindDate}</option>
      </Select></label>
  )
}

/** `value` with the words of `text` added: `value` itself when none is new, null when one of them is not accepted. */
export function withChips(value: string[], text: string, accept?: RegExp, split = /[,;\n]/): string[] | null {
  const words = text.split(split).map((word) => word.trim()).filter(Boolean)
  if (accept && !words.every((word) => accept.test(word))) return null
  const fresh = words.filter((word) => !value.some((item) => accept ? item === word : item.toLowerCase() === word.toLowerCase()))
  return fresh.length ? [...value, ...new Set(fresh)] : value
}

/** Words as chips. A half-typed word is kept when the person clicks away. */
export function Chips({ label, value, onChange, hint, placeholder, error, autoFocus, accept, wrong, split, pending, onPending }: {
  /** `accept`: only such values, and then capital letters matter. `wrong` says what is wrong with the others. */
  accept?: RegExp; wrong?: string; split?: RegExp
  /** For a form that must know what still stands in the field: it is told of every change and holds the text. */
  pending?: string; onPending?: (text: string) => void
  label: string; value: string[]; onChange: (next: string[]) => void; hint?: string; placeholder?: string; error?: string | null; autoFocus?: boolean
}) {
  const [own, setOwn] = useState('')
  const [bad, setBad] = useState(false)
  const draft = pending ?? own
  const setDraft = (text: string) => { setOwn(text); onPending?.(text) }
  const commit = (text: string) => {
    const next = withChips(value, text, accept, split)
    if (!next) { setDraft(text); setBad(true); return }
    if (next !== value) onChange(next)
    setDraft('')
  }
  return (
    <Field label={label} hint={hint} error={bad ? wrong : error}>
      {(props) => (
        <div className="input chips-input" onClick={(event) => event.currentTarget.querySelector('input')?.focus()}>
          {value.map((word) => <span key={word} className="chip">{word}<button type="button" aria-label={`× ${word}`} onClick={() => onChange(value.filter((item) => item !== word))}><X size={13} aria-hidden /></button></span>)}
          <input {...props} autoFocus={autoFocus} value={draft} placeholder={value.length ? '' : placeholder}
            onChange={(event) => { setBad(false); return /[,;\n]$/.test(event.target.value) ? commit(event.target.value) : setDraft(event.target.value) }}
            onBlur={() => commit(draft)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') { event.preventDefault(); commit(draft) }
              if (event.key === 'Backspace' && !draft && value.length) onChange(value.slice(0, -1))
            }} />
        </div>
      )}
    </Field>
  )
}

const UNITS = [['seconds', 1], ['minutes', 60], ['hours', 3600], ['days', 86400]] as const
export function Duration({ label, value, onChange, max, min = 0, hint, hideLabel }: { label: string; value: number; onChange: (seconds: number) => void; max: number; min?: number; hint?: ReactNode; hideLabel?: boolean }) {
  const t = useMessages(M)
  const natural = [...UNITS].reverse().find(([, size]) => value && value % size === 0)?.[1] ?? 1
  const [unit, setUnit] = useState<number>(natural)
  useEffect(() => { if (value % unit) setUnit(natural) }, [value, unit, natural])
  const id = useId()
  return (
    <div className="field">
      <label className={hideLabel ? 'sr-only' : 'field__label'} htmlFor={id}>{label}</label>
      <div className="duration">
        <NumberInput id={id} min={Math.ceil(min / unit)} max={Math.floor(max / unit)} value={value / unit} onChange={(next) => onChange(Math.min(max, Math.max(min, next * unit)))} />
        <Select aria-label={label} value={unit} onChange={(event) => { const next = Number(event.target.value); const count = value / unit; setUnit(next); onChange(Math.min(Math.floor(max / next) * next, Math.max(min, count * next))) }}>
          {UNITS.filter(([, size]) => size <= max).map(([name, size]) => <option key={name} value={size}>{t[name]}</option>)}
        </Select>
      </div>
      {hint && <p className="field__hint">{hint}</p>}
    </div>
  )
}

/** Lets the person clear the box while typing and falls back to the last good number. */
export function NumberInput({ value, onChange, min, max, id, ...rest }: { value: number; onChange: (next: number) => void; min?: number; max?: number; id?: string; 'aria-label'?: string }) {
  const [draft, setDraft] = useState<string | null>(null)
  return <Input {...rest} id={id} type="number" inputMode="numeric" min={min} max={max} step={1} value={draft ?? String(value)} onBlur={() => setDraft(null)}
    onChange={(event) => { setDraft(event.target.value); const next = Math.round(Number(event.target.value)); if (event.target.value !== '' && Number.isFinite(next)) onChange(Math.min(max ?? next, Math.max(min ?? next, next))) }} />
}

/* ---------- text with details about the person ---------- */

const render = (node: HTMLElement, text: string, name: (path: string) => string) => {
  node.textContent = ''
  for (const piece of pieces(text)) node.append('text' in piece ? document.createTextNode(piece.text) : variableNode(piece.path, name(piece.path)))
  node.append(tailNode())
}
const variableNode = (path: string, label: string) => {
  const node = document.createElement('span')
  node.className = 'var'
  node.contentEditable = 'false'
  node.dataset.path = path
  node.textContent = label
  return node
}
/** A closing line break makes an empty last line visible and clickable. */
const tailNode = () => { const node = document.createElement('br'); node.dataset.tail = ''; return node }
function read(node: Node): string {
  let out = ''
  node.childNodes.forEach((child) => {
    if (child.nodeType === Node.TEXT_NODE) out += child.textContent
    else if (child instanceof HTMLElement) {
      if (child.dataset.path) out += `{{${child.dataset.path}}}`
      else if (child.tagName === 'BR') out += child.dataset.tail === undefined ? '\n' : ''
      else out += (out && /^(DIV|P)$/.test(child.tagName) ? '\n' : '') + read(child)
    }
  })
  return out.replaceAll('\u00a0', ' ')
}

/** Multi-line text where `{{contact.username}}` looks like a word chip. The value stays a plain template string. */
export function RichText({ label, value, onChange, variables, name, placeholder, invalid, note, focusRef, compact }: {
  label: string; value: string; onChange: (next: string) => void; variables: { path: string; label: string }[]; name: (path: string) => string
  placeholder?: string; invalid?: boolean; note?: ReactNode; focusRef?: RefObject<HTMLDivElement | null>; compact?: boolean
}) {
  const t = useMessages(M)
  const own = useRef<HTMLDivElement>(null)
  const box = focusRef ?? own
  const last = useRef<string | null>(null)
  const range = useRef<Range | null>(null)
  const id = useId()
  useLayoutEffect(() => {
    const node = box.current
    if (!node || last.current === value) return
    const focused = document.activeElement === node
    render(node, value, name)
    last.current = value
    if (focused) { const end = document.createRange(); end.selectNodeContents(node); end.setEndBefore(node.lastChild!); end.collapse(false); const selection = getSelection(); selection?.removeAllRanges(); selection?.addRange(end) }
  }, [value, name, box])
  // Names of fields arrive later than the text.
  useEffect(() => { box.current?.querySelectorAll<HTMLElement>('.var').forEach((node) => { node.textContent = name(node.dataset.path!) }) }, [name, box])

  const emit = useCallback(() => {
    const node = box.current
    if (!node) return
    if (!node.querySelector('br[data-tail]')) node.append(tailNode())
    const next = read(node)
    last.current = next
    onChange(next)
  }, [box, onChange])
  const remember = () => {
    const selection = getSelection()
    if (selection?.rangeCount && box.current?.contains(selection.anchorNode)) range.current = selection.getRangeAt(0).cloneRange()
  }
  const insert = (node: Node) => {
    const target = box.current
    if (!target) return
    target.focus()
    const selection = getSelection()!
    let at = range.current && target.contains(range.current.startContainer) ? range.current : null
    if (!at) { at = document.createRange(); at.selectNodeContents(target); if (target.lastChild) at.setEndBefore(target.lastChild); at.collapse(false) }
    at.deleteContents()
    at.insertNode(node)
    at.setStartAfter(node)
    at.collapse(true)
    selection.removeAllRanges()
    selection.addRange(at)
    remember()
    emit()
  }
  return (
    <div className="field">
      <div className="rich__head"><span className="field__label" id={id}>{label}</span>
        <Popup label={t.insertVar} button={<><Plus size={14} aria-hidden />{t.insert}</>} className="rich__insert" onBefore={remember}>
          {(close) => variables.map((item) => <button key={item.path} type="button" role="option" aria-selected={false} className="menu__item" onClick={() => { close(); insert(variableNode(item.path, item.label)) }}><span className="var">{item.label}</span></button>)}
        </Popup>
      </div>
      <div ref={box} role="textbox" aria-multiline aria-labelledby={id} aria-invalid={invalid || undefined} contentEditable suppressContentEditableWarning spellCheck
        className={`input rich${compact ? ' rich--compact' : ''}`} data-empty={!value || undefined} data-placeholder={placeholder}
        onInput={emit} onBlur={remember} onKeyUp={remember} onMouseUp={remember}
        onKeyDown={(event) => { if (event.key === 'Enter' && !event.nativeEvent.isComposing) { event.preventDefault(); remember(); insert(document.createTextNode('\n')) } }}
        onPaste={(event) => { event.preventDefault(); remember(); const parts = document.createDocumentFragment(); const text = event.clipboardData.getData('text/plain').replaceAll('\r\n', '\n')
          const holder = document.createElement('div'); render(holder, text, name); holder.lastChild?.remove(); const end = document.createTextNode(''); while (holder.firstChild) parts.append(holder.firstChild); parts.append(end); insertAll(parts, end) }}
        onDrop={(event) => event.preventDefault()} />
      {note}
    </div>
  )
  function insertAll(parts: DocumentFragment, end: Text) {
    const target = box.current!
    const at = range.current && target.contains(range.current.startContainer) ? range.current : null
    if (!at) return
    at.deleteContents(); at.insertNode(parts); at.setStartAfter(end); at.collapse(true)
    const selection = getSelection()!; selection.removeAllRanges(); selection.addRange(at)
    remember(); emit()
  }
}

/** A button with a small list or form under it. */
export function Popup({ label, button, children, className = '', onBefore, wide }: { label: string; button: ReactNode; children: (close: () => void) => ReactNode; className?: string; onBefore?: () => void; wide?: boolean }) {
  const node = useRef<HTMLDivElement>(null)
  const [shown, setShown] = useState(false)
  return <>
    <button type="button" className={className} aria-label={label} title={label} aria-haspopup="true" aria-expanded={shown} onMouseDown={(event) => { onBefore?.(); event.preventDefault() }}
      onClick={(event) => { const box = event.currentTarget.getBoundingClientRect(); flushSync(() => setShown(true)); node.current?.showPopover(); if (node.current) place(node.current, box) }}>{button}</button>
    <div ref={node} popover="auto" className={`menu${wide ? ' menu--form' : ''}`} onKeyDown={arrows} onToggle={(event) => { if (event.newState === 'closed') setShown(false) }}>{shown && children(() => node.current?.hidePopover())}</div>
  </>
}

/** A text where variables are drawn as chips. */
export function Rich({ text, name }: { text: string; name: (path: string) => string }) {
  return <>{pieces(text).map((piece, index) => 'text' in piece ? <span key={index}>{piece.text}</span> : <span key={index} className="var">{name(piece.path)}</span>)}</>
}
