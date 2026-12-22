import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Check, Copy } from 'lucide-react'
import { messages, useMessages } from '../i18n'
import { Button } from './index'
import './copy.css'

const M = messages({ en: { copy: 'Copy', copied: 'Copied' }, ru: { copy: 'Скопировать', copied: 'Скопировано' } })

/** A value to take elsewhere: selected on focus, copied by the button. Works on plain HTTP too. `children` are more buttons. */
export function CopyField({ value, label, children }: { value: string; label: string; children?: ReactNode }) {
  const t = useMessages(M)
  const input = useRef<HTMLInputElement>(null)
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const timer = window.setTimeout(() => setCopied(false), 2000)
    return () => window.clearTimeout(timer)
  }, [copied])
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
    } catch {
      // The clipboard API needs HTTPS; the old command works on a bare server address.
      input.current?.select()
      setCopied(document.execCommand('copy'))
    }
  }
  return (
    <div className="copy-field">
      <input ref={input} className="input" readOnly value={value} aria-label={label} onFocus={(event) => event.target.select()} />
      <Button icon={copied ? Check : Copy} onClick={() => void copy()}>{copied ? t.copied : t.copy}</Button>
      {children}
    </div>
  )
}
