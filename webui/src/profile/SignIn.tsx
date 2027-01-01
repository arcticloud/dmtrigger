/** Sign-in by e-mail: the address, then the six digits from the letter. */
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { messages, useLang, useMessages } from '../i18n'
import { Button, Field, Input, useFeedback } from '../ui'
import { Mark } from '../ui/Mark'
import { ask } from './api'
import { useProblem } from './texts'

const M = messages({
  en: {
    title: 'Sign in to DM Trigger', text: 'Enter your e-mail and we will send you a code to sign in.', email: 'E-mail', get: 'Get a code', byKey: 'Sign in with an access key',
    wrong: 'This does not look like an e-mail address. Example: name@example.com',
    codeTitle: 'Enter the code', codeText: 'If this e-mail is in DM Trigger, the code will arrive within a minute. Check the Spam folder too.',
    sentTo: (email: string) => `E-mail: ${email}`, code: 'Code from the letter', enter: 'Sign in',
    again: 'Send again', againIn: (seconds: number) => `Send again in ${seconds} s`, other: 'Another e-mail',
    resent: 'If this e-mail is in DM Trigger, a new code will arrive within a minute. No more than five letters are sent in an hour.',
  },
  ru: {
    title: 'Вход в DM Trigger', text: 'Введите свою почту, и мы пришлём на неё код для входа.', email: 'Почта', get: 'Получить код', byKey: 'Войти с ключом доступа',
    wrong: 'Это не похоже на адрес почты. Пример: name@example.com',
    codeTitle: 'Введите код', codeText: 'Если эта почта есть в DM Trigger, код придёт в течение минуты. Проверьте и папку «Спам».',
    sentTo: (email: string) => `Почта: ${email}`, code: 'Код из письма', enter: 'Войти',
    again: 'Отправить ещё раз', againIn: (seconds: number) => `Отправить ещё раз через ${seconds} с`, other: 'Другая почта',
    resent: 'Если эта почта есть в DM Trigger, новый код придёт в течение минуты. За час отправляется не больше пяти писем.',
  },
})

export const RESEND_AFTER_S = 30
/** What is typed or pasted into the field of the code: its digits, six at most. */
export const digitsOf = (text: string): string => text.replace(/\D/g, '').slice(0, 6)

export function SignIn({ keyForm, onSignedIn }: { keyForm?: string; onSignedIn: () => void }) {
  const [email, setEmail] = useState('')
  const [sent, setSent] = useState(false)
  return sent ? <CodeStep email={email} onBack={() => setSent(false)} onSignedIn={onSignedIn} />
    : <EmailStep email={email} keyForm={keyForm} onChange={setEmail} onSent={() => setSent(true)} />
}

function EmailStep({ email, keyForm, onChange, onSent }: { email: string; keyForm?: string; onChange: (email: string) => void; onSent: () => void }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const problem = useProblem()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    const address = email.trim()
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) { setError(t.wrong); return }
    setBusy(true)
    setError(null)
    onChange(address)
    ask('/code', { body: { email: address, lang } }).then(onSent, (reason: unknown) => { setError(problem(reason)); setBusy(false) })
  }
  return (
    <form className="profile__main" noValidate onSubmit={submit}>
      <Mark size={72} />
      <div><h1>{t.title}</h1><p className="muted">{t.text}</p></div>
      <Field label={t.email} error={error}>
        {(props) => <Input {...props} type="email" autoComplete="email" inputMode="email" autoCapitalize="none" autoFocus maxLength={254} readOnly={busy}
          value={email} onChange={(event) => { onChange(event.target.value); setError(null) }} />}
      </Field>
      <Button variant="primary" type="submit" busy={busy} disabled={!email.trim()}>{t.get}</Button>
      {keyForm && <div className="profile__more"><a className="btn btn--ghost btn--s" href={keyForm}>{t.byKey}</a></div>}
    </form>
  )
}

function CodeStep({ email, onBack, onSignedIn }: { email: string; onBack: () => void; onSignedIn: () => void }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const { toast } = useFeedback()
  const problem = useProblem()
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [wait, setWait] = useState(RESEND_AFTER_S)
  const sending = useRef(false)
  const field = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (wait <= 0) return
    const timer = window.setTimeout(() => setWait(wait - 1), 1000)
    return () => window.clearTimeout(timer)
  }, [wait])
  const enter = (digits: string) => {
    if (sending.current || digits.length !== 6) return
    sending.current = true
    setBusy(true)
    ask('/enter', { body: { email, code: digits } }).then(onSignedIn, (reason: unknown) => {
      sending.current = false
      setBusy(false)
      // Empty, so that the next six digits go off by themselves again.
      setCode('')
      setError(problem(reason))
      field.current?.querySelector('input')?.focus()
    })
  }
  const again = () => {
    setWait(RESEND_AFTER_S)
    setError(null)
    ask('/code', { body: { email, lang } }).then(() => toast(t.resent), (reason: unknown) => { setWait(0); setError(problem(reason)) })
  }
  return (
    <form className="profile__main" noValidate onSubmit={(event) => { event.preventDefault(); enter(code) }}>
      <Mark size={72} />
      <div><h1>{t.codeTitle}</h1><p className="muted">{t.codeText}</p></div>
      <p className="faint profile__sent">{t.sentTo(email)}</p>
      <div ref={field}>
        <Field label={t.code} error={error}>
          {(props) => <Input {...props} className="profile__code" inputMode="numeric" autoComplete="one-time-code" autoFocus value={code}
            onChange={(event) => { const digits = digitsOf(event.target.value); setCode(digits); if (digits) setError(null); enter(digits) }} />}
        </Field>
      </div>
      <Button variant="primary" type="submit" busy={busy} disabled={code.length !== 6}>{t.enter}</Button>
      <div className="profile__more">
        <Button variant="ghost" size="s" disabled={wait > 0 || busy} onClick={again}>{wait > 0 ? t.againIn(wait) : t.again}</Button>
        <Button variant="ghost" size="s" onClick={onBack}>{t.other}</Button>
      </div>
    </form>
  )
}
