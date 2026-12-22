/** Forms for the two steps about bookings: offer free times, show the bookings a person has. */
import type { ReactNode } from 'react'
import { ChevronDown } from 'lucide-react'
import { useMessages } from '../../i18n'
import { href } from '../../lib/router'
import { Notice } from '../../ui'
import { LIMIT } from './checks'
import { Combo, Duration, RichText } from './controls'
import { Counter, StepSelect, useVariables } from './message'
import { useRegistry } from './registry'
import type { FormProps } from './sheet'
import { withService, type StepOf } from './spec'
import { M } from './text'

type BookingStep = StepOf<'booking'>
type TextKey = 'day_text' | 'time_text' | 'confirmed_text' | 'pending_text' | 'none_text' | 'manage_text' | 'cancelled_text'
const ROOMY: TextKey[] = ['confirmed_text', 'pending_text', 'cancelled_text']

export function BookingForm(form: FormProps & { step: BookingStep }) {
  const { step } = form
  const t = useMessages(M)
  const { names, describe } = useRegistry()
  const variables = useVariables()
  const set = (change: (step: BookingStep) => BookingStep, key?: string) => form.set((current) => current.type === 'booking' ? change(current) : current, key)
  const text = (key: TextKey, label: string, hint?: string) => {
    const value = step[key] ?? ''
    const left = (ROOMY.includes(key) ? LIMIT.bytes : LIMIT.listBytes) - new TextEncoder().encode(value).length
    return <RichText key={key} label={label} value={value} onChange={(next) => set((current) => ({ ...current, [key]: next }), key)} variables={variables} name={describe.variable} compact invalid={!value.trim()}
      note={<>{hint && <p className="field__hint">{hint}</p>}{left < 200 && <Counter left={left} hint={t.bytesHint} />}</>} />
  }
  const exit = (slot: 'booked' | 'none' | 'timeout', label: string) => <StepSelect label={label} form={form} value={step[slot] ?? ''} onChange={(target) => form.lead(slot, target)} />
  const more = (children: ReactNode) => <details className="extras"><summary>{t.more}<ChevronDown size={15} aria-hidden /></summary><div className="form">{children}</div></details>
  const patience = <Duration label={t.waitFor} min={60} max={86400} value={step.timeout_s ?? 82800} onChange={(timeout_s) => set((current) => ({ ...current, timeout_s }), 'timeout')} />

  if (step.manage) return <>
    <p className="sheet__lead">{t.bAllServices}</p>
    {text('manage_text', t.bManage, t.bManageHint)}
    {text('cancelled_text', t.bCancelledLabel)}
    {text('none_text', t.bNoBookings)}
    {exit('none', t.bWhenCancelled)}
    {exit('booked', t.bWhenKept)}
    {exit('timeout', t.bWhenSilent)}
    {more(patience)}
  </>

  const service = names.services.find(({ key }) => key === step.service)
  const pending = text('pending_text', t.bPending, t.bPendingHint)
  return <>
    {!names.services.length && <Notice action={<a className="btn btn--secondary btn--s" href={href('settings', 'bookings', 'new')}>{t.bAddService}</a>}>{t.bNoServices}</Notice>}
    {(names.services.length > 0 || step.service) && <div className="field">
      <Combo label={t.bService} value={step.service ?? ''} options={names.services.map(({ key, name }) => ({ value: key, label: name }))} onChange={(key) => set((current) => withService(current, key))} placeholder={t.pService} />
      {service && <a className="field__hint" href={href('settings', 'bookings', service.key)}>{t.bOpenService}</a>}
    </div>}
    {text('day_text', t.bDay, t.bDayHint)}
    {text('time_text', t.bTime, t.bTimeHint)}
    {text('confirmed_text', t.bConfirmed)}
    {service?.confirm && pending}
    {text('none_text', t.bNothing)}
    {exit('booked', t.bWhenBooked)}
    {exit('none', t.bWhenNone)}
    {exit('timeout', t.bWhenSilent)}
    {more(<>{!service?.confirm && pending}{patience}</>)}
  </>
}
