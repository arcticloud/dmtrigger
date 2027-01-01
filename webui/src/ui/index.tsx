/** Shared controls. Pages compose these and add layout only; new colours or radii belong in tokens.css. */
import {
  createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState,
  type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactElement, type ReactNode,
  type SelectHTMLAttributes, type TextareaHTMLAttributes,
} from 'react'
import { CircleAlert, CircleCheck, Info, LoaderCircle, X, type LucideIcon } from 'lucide-react'
import { useCommon } from '../i18n'
import { useFace, type Face } from '../lib/faces'

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger'

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant
  size?: 's' | 'm'
  icon?: LucideIcon
  busy?: boolean
}

export function Button({ variant = 'secondary', size = 'm', icon: Icon, busy, children, className = '', disabled, ...rest }: ButtonProps) {
  const Shown = busy ? LoaderCircle : Icon
  return (
    <button type="button" {...rest} disabled={disabled || busy} aria-busy={busy || undefined}
      className={`btn btn--${variant}${size === 's' ? ' btn--s' : ''} ${className}`}>
      {Shown && <Shown size={size === 's' ? 15 : 17} className={busy ? 'spin' : undefined} aria-hidden />}
      {children}
    </button>
  )
}

/** Icon-only button; `label` is its accessible name and tooltip. */
export function IconButton({ label, icon: Icon, variant = 'ghost', size = 'm', className = '', ...rest }:
  Omit<ButtonProps, 'icon' | 'busy' | 'children'> & { label: string; icon: LucideIcon }) {
  return (
    <button type="button" {...rest} aria-label={label} title={label}
      className={`btn btn--${variant} btn--icon${size === 's' ? ' btn--s' : ''} ${className}`}>
      <Icon size={size === 's' ? 16 : 18} aria-hidden />
    </button>
  )
}

/** Label, hint and error around one control. The render prop receives ids to spread on the control. */
export function Field({ label, hint, error, children }: {
  label: string; hint?: ReactNode; error?: string | null
  children: (props: { id: string; 'aria-describedby'?: string; 'aria-invalid'?: true }) => ReactElement
}) {
  const id = useId()
  const note = error || hint ? `${id}-note` : undefined
  return (
    <div className="field">
      <label className="field__label" htmlFor={id}>{label}</label>
      {children({ id, 'aria-describedby': note, 'aria-invalid': error ? true : undefined })}
      {error ? <p id={note} className="field__error">{error}</p> : hint ? <p id={note} className="field__hint">{hint}</p> : null}
    </div>
  )
}

export function Input({ icon: Icon, className = '', ...rest }: InputHTMLAttributes<HTMLInputElement> & { icon?: LucideIcon }) {
  const input = <input {...rest} className={`input ${className}`} />
  return Icon ? <div className="input-wrap"><Icon size={16} aria-hidden />{input}</div> : input
}
export function Textarea({ className = '', ...rest }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea {...rest} className={`input ${className}`} />
}
export function Select({ className = '', ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select {...rest} className={`input ${className}`} />
}

export function Switch({ checked, onChange, label, disabled }: {
  checked: boolean; onChange: (next: boolean) => void; label: ReactNode; disabled?: boolean
}) {
  return (
    <button type="button" role="switch" aria-checked={checked} disabled={disabled} className="switch" onClick={() => onChange(!checked)}>
      <span className="switch__track" aria-hidden /><span>{label}</span>
    </button>
  )
}

export function Segmented<T extends string>({ value, onChange, options, label }: {
  value: T; onChange: (next: T) => void; options: { value: T; label: ReactNode }[]; label: string
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((option) => (
        <button key={option.value} type="button" aria-pressed={option.value === value} onClick={() => onChange(option.value)}>
          {option.label}
        </button>
      ))}
    </div>
  )
}

export function Badge({ tone, children }: { tone?: 'ok' | 'warn' | 'danger' | 'info'; children: ReactNode }) {
  return <span className="badge" data-tone={tone}>{children}</span>
}

const AVATAR = ['#f5b83d', '#5ea2ff', '#ff8f6b', '#b99cff', '#4fcbbd', '#7fd069', '#e6a0c4', '#c9c2b2']
/** The photo from Instagram when `face` says whose it is and there is one, otherwise the first letter. */
export function Avatar({ name, size = 34, face }: { name: string; size?: number; face?: Face }) {
  const { ref, photo } = useFace(face)
  let hash = 0
  for (const char of name) hash = (hash * 31 + char.charCodeAt(0)) >>> 0
  const letter = name.replace(/[^\p{L}\p{N}]/gu, '').charAt(0).toUpperCase() || '?'
  return (
    <span ref={ref} className="avatar" aria-hidden style={{ width: size, height: size, fontSize: size * .42, background: AVATAR[hash % AVATAR.length] }}>
      {letter}{photo && <img src={photo} alt="" />}
    </span>
  )
}

export function PageHead({ title, hint, children }: { title: string; hint?: ReactNode; children?: ReactNode }) {
  return (
    <header className="page-head">
      <div><h1>{title}</h1>{hint && <p>{hint}</p>}</div>
      {children && <div className="page-head__actions">{children}</div>}
    </header>
  )
}

export function Empty({ icon: Icon, title, text, children }: { icon: LucideIcon; title: string; text?: ReactNode; children?: ReactNode }) {
  return <div className="empty"><Icon size={30} strokeWidth={1.5} aria-hidden /><h3>{title}</h3>{text && <p>{text}</p>}{children}</div>
}

export function Notice({ tone = 'info', children, action }: { tone?: 'info' | 'ok' | 'warn' | 'danger'; children: ReactNode; action?: ReactNode }) {
  const Icon = tone === 'ok' ? CircleCheck : tone === 'info' ? Info : CircleAlert
  return (
    <div className="notice" data-tone={tone} role={tone === 'danger' ? 'alert' : undefined}>
      <Icon size={17} aria-hidden /><div className="notice__body">{children}</div>{action}
    </div>
  )
}

export function Skeleton({ height = 16, width = '100%' }: { height?: number; width?: number | string }) {
  return <div className="skeleton" style={{ height, width }} aria-hidden />
}

/** Native modal dialog: focus trap, Escape and the top layer come from the browser. */
export function Dialog({ open, onClose, title, children, footer, wide }: {
  open: boolean; onClose: () => void; title: string; children: ReactNode; footer?: ReactNode; wide?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const heading = useId()
  const t = useCommon()
  useEffect(() => {
    const node = ref.current
    if (!node) return
    if (open && !node.open) {
      node.showModal()
      // The browser would focus the close button; a form should start at its first field.
      node.querySelector<HTMLElement>('.dialog__body :is(input:not([type=file], [type=checkbox]), select, textarea)')?.focus()
    }
    if (!open && node.open) node.close()
  }, [open])
  return (
    <dialog ref={ref} className="dialog" data-wide={wide || undefined} aria-labelledby={heading}
      onCancel={(event) => { event.preventDefault(); onClose() }}
      onMouseDown={(event) => { if (event.target === ref.current) onClose() }}>
      {open && <>
        <div className="dialog__head"><h2 id={heading}>{title}</h2><IconButton label={t.close} icon={X} size="s" onClick={onClose} /></div>
        <div className="dialog__body">{children}</div>
        {footer && <div className="dialog__foot">{footer}</div>}
      </>}
    </dialog>
  )
}

export interface MenuItem { label: string; icon?: LucideIcon; danger?: boolean; onSelect: () => void }

/** Popover menu anchored to its trigger; opens in the top layer, so no overflow clips it. */
export function Menu({ items, trigger }: {
  items: MenuItem[]
  trigger: (props: { onClick: (event: React.MouseEvent<HTMLElement>) => void; 'aria-haspopup': 'menu' }) => ReactElement
}) {
  const ref = useRef<HTMLDivElement>(null)
  const open = (event: React.MouseEvent<HTMLElement>) => {
    event.stopPropagation()
    const node = ref.current
    if (!node) return
    const box = event.currentTarget.getBoundingClientRect()
    node.showPopover()
    const left = Math.min(box.left, window.innerWidth - node.offsetWidth - 12)
    const below = box.bottom + 6 + node.offsetHeight < window.innerHeight
    node.style.left = `${Math.max(12, left)}px`
    node.style.top = `${below ? box.bottom + 6 : Math.max(12, box.top - 6 - node.offsetHeight)}px`
    node.querySelector('button')?.focus()
  }
  const move = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
    event.preventDefault()
    const all = [...event.currentTarget.querySelectorAll('button')]
    const at = all.indexOf(document.activeElement as HTMLButtonElement)
    all[(at + (event.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length]?.focus()
  }
  return <>
    {trigger({ onClick: open, 'aria-haspopup': 'menu' })}
    <div ref={ref} popover="auto" role="menu" className="menu" onKeyDown={move} onClick={(event) => event.stopPropagation()}>
      {items.map((item) => (
        <button key={item.label} type="button" role="menuitem" className="menu__item" data-danger={item.danger || undefined}
          onClick={() => { ref.current?.hidePopover(); item.onSelect() }}>
          {item.icon && <item.icon size={16} aria-hidden />}{item.label}
        </button>
      ))}
    </div>
  </>
}

/** Like `Menu`, for any content: pickers, filters, small forms. Content mounts on open, so `autoFocus` works. */
export function Popover({ label, trigger, children, width = 260 }: {
  label: string; width?: number
  trigger: (props: { onClick: (event: React.MouseEvent<HTMLElement>) => void; 'aria-haspopup': 'dialog'; 'aria-expanded': boolean }) => ReactElement
  children: (close: () => void) => ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [anchor, setAnchor] = useState<HTMLElement | null>(null)
  const closedAt = useRef(0)
  useLayoutEffect(() => {
    const node = ref.current
    if (!node || !anchor) return
    const box = anchor.getBoundingClientRect()
    const below = window.innerHeight - box.bottom
    const up = below < 280 && box.top > below
    node.style.left = `${Math.max(12, Math.min(box.left, window.innerWidth - width - 12))}px`
    node.style.top = up ? 'auto' : `${box.bottom + 6}px`
    node.style.bottom = up ? `${window.innerHeight - box.top + 6}px` : 'auto'
    node.style.maxHeight = `${Math.min(420, (up ? box.top : below) - 18)}px`
    node.showPopover()
    node.querySelector<HTMLElement>('[data-autofocus], input, select, button')?.focus()
  }, [anchor, width])
  const close = useCallback(() => ref.current?.hidePopover(), [])
  return <>
    {trigger({
      'aria-haspopup': 'dialog', 'aria-expanded': anchor !== null,
      // The press that dismisses an open popover also clicks its trigger: do not open it again.
      onClick: (event) => { event.stopPropagation(); if (performance.now() - closedAt.current > 250) setAnchor(event.currentTarget) },
    })}
    {anchor && (
      <div ref={ref} popover="auto" role="dialog" aria-label={label} className="menu popover" style={{ width }} onClick={(event) => event.stopPropagation()}
        onToggle={(event) => { if (event.newState === 'closed') { closedAt.current = performance.now(); setAnchor(null); if (document.activeElement === document.body) anchor.focus() } }}>
        {children(close)}
      </div>
    )}
  </>
}

interface Feedback {
  toast: (text: string, tone?: 'ok' | 'danger') => void
  confirm: (options: { title: string; text: ReactNode; action: string; keep?: string; danger?: boolean }) => Promise<boolean>
}
const FeedbackContext = createContext<Feedback | null>(null)

export function useFeedback(): Feedback {
  const value = useContext(FeedbackContext)
  if (!value) throw new Error('FeedbackProvider is missing')
  return value
}

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const t = useCommon()
  const [toasts, setToasts] = useState<{ id: number; text: string; tone: 'ok' | 'danger' }[]>([])
  const [question, setQuestion] = useState<(Parameters<Feedback['confirm']>[0] & { done: (yes: boolean) => void }) | null>(null)
  const nextId = useRef(0)
  const toast = useCallback<Feedback['toast']>((text, tone = 'ok') => {
    const id = ++nextId.current
    setToasts((all) => [...all.slice(-3), { id, text, tone }])
    window.setTimeout(() => setToasts((all) => all.filter((item) => item.id !== id)), tone === 'ok' ? 3500 : 7000)
  }, [])
  const confirm = useCallback<Feedback['confirm']>((options) => new Promise((done) => setQuestion({ ...options, done })), [])
  const answer = (yes: boolean) => { question?.done(yes); setQuestion(null) }
  const value = useMemo(() => ({ toast, confirm }), [toast, confirm])
  return (
    <FeedbackContext.Provider value={value}>
      {children}
      <Dialog open={question !== null} onClose={() => answer(false)} title={question?.title ?? ''}
        footer={<><Button variant="ghost" onClick={() => answer(false)}>{question?.keep ?? t.cancel}</Button>
          <Button variant={question?.danger ? 'danger' : 'primary'} onClick={() => answer(true)}>{question?.action}</Button></>}>
        <p className="muted">{question?.text}</p>
      </Dialog>
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((item) => (
          <div key={item.id} className="toast" data-tone={item.tone}>
            {item.tone === 'ok' ? <CircleCheck size={17} aria-hidden /> : <CircleAlert size={17} aria-hidden />}<span>{item.text}</span>
          </div>
        ))}
      </div>
    </FeedbackContext.Provider>
  )
}
