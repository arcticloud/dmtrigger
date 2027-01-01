import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Check, Copy } from 'lucide-react'
import { messages, useMessages } from '../i18n'
import { Button } from './index'
import './copy.css'

const M = messages({ en: { copy: 'Copy', copied: 'Copied' }, ru: { copy: 'Скопировать', copied: 'Скопировано' } })

/** A value to take elsewhere: selected on focus, copied by the button. Works on plain HTTP too. `children` are more buttons.
 *  `block`: a command or a few lines of settings, wrapped and read in full under their label. */
export function CopyField({ value, label, block, children }: { value: string; label: string; block?: boolean; children?: ReactNode }) {
  const t = useMessages(M)
  const input = useRef<HTMLInputElement>(null)
  const code = useRef<HTMLPreElement>(null)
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
      if (code.current) window.getSelection()?.selectAllChildren(code.current)
      else input.current?.select()
      setCopied(document.execCommand('copy'))
    }
  }
  const button = <Button size={block ? 's' : 'm'} icon={copied ? Check : Copy} onClick={() => void copy()}>{copied ? t.copied : t.copy}</Button>
  if (block) {
    return <div className="copy-block"><div className="copy-block__head"><span>{label}</span>{button}</div><pre ref={code} tabIndex={0}>
      {/* a word moves to the next line whole, so that "--header" is never torn at its hyphens */}
      {value.split(/([ \n])/).map((part, at) => at % 2 ? part : <span key={at}>{part}</span>)}
    </pre></div>
  }
  return (
    <div className="copy-field">
      <input ref={input} className="input" readOnly value={value} aria-label={label} onFocus={(event) => event.target.select()} />
      {button}
      {children}
    </div>
  )
}
