/** Bookings by hand: close a time for everybody, or put a person down for one. */
import { useState, type FormEvent } from 'react'
import { ArrowLeft } from 'lucide-react'
import { ApiError } from '../../client'
import { messages, useCommon, useMessages } from '../../i18n'
import { useErrorText } from '../../lib/data'
import type { BookingService, Contact } from '../../types'
import { Avatar, Button, Dialog, Field, Input, Notice, Select, useFeedback } from '../../ui'
import { Picker, useNameOf } from '../sequences/PersonDialog'
import '../sequences/sequences.css'
import { addBooking, momentOf, wallAt, zoneName } from './model'

const M = messages({
  en: {
    block: 'Close a time', blockText: 'Nobody will be able to book this time. Bookings that people already have stay as they are.', service: 'Service', every: 'All services',
    from: 'From', to: 'Until', note: 'Note for yourself', noteExample: 'Dentist', close: 'Close the time', closed: 'The time is closed',
    partly: (closed: string, open: string) => `The time is closed for ${closed}. It is still open for ${open}. The button closes it only there.`, closeRest: 'Close it for the rest',
    order: 'The end has to be later than the start, at most 31 days, and not over yet.', zone: (zone: string) => `Time zone: ${zone}.`,
    visit: 'Add a booking', at: 'When', other: 'Someone else', put: 'Add the booking', added: 'The booking is added',
    visitText: 'The person gets no message about it now, only the reminders of this service if it has any.', taken: 'This time is already taken.', gone: 'This time is over or does not exist on that day.',
  },
  ru: {
    block: 'Закрыть время', blockText: 'На это время никто не сможет записаться. Записи, которые уже есть, останутся.', service: 'Услуга', every: 'Все услуги',
    from: 'С какого времени', to: 'До какого времени', note: 'Заметка для себя', noteExample: 'Визит к врачу', close: 'Закрыть время', closed: 'Время закрыто',
    partly: (closed: string, open: string) => `Для этих услуг время уже закрыто: ${closed}. А для этих оно пока открыто: ${open}. Кнопка закроет его только у них.`, closeRest: 'Закрыть у остальных',
    order: 'Конец должен быть позже начала, не больше чем на 31 день, и ещё не пройти.', zone: (zone: string) => `Часовой пояс: ${zone}.`,
    visit: 'Записать человека', at: 'Когда', other: 'Другой человек', put: 'Записать', added: 'Человек записан',
    visitText: 'Сейчас человеку ничего не придёт. Он получит только напоминания, если они есть у этой услуги.', taken: 'Это время уже занято.', gone: 'Это время уже прошло, или в этот день его нет.',
  },
})

interface Props { open: boolean; onClose: () => void; services: BookingService[]; chosen: string; onDone: () => void }
const nextHour = () => Math.ceil(Date.now() / 3_600_000) * 3600
const wallOf = (at: number, service: BookingService | undefined) => wallAt(at, service?.timezone ?? 'UTC')

export function BlockDialog(props: Props) {
  const t = useMessages(M)
  return <Dialog open={props.open} onClose={props.onClose} title={t.block}><Block {...props} /></Dialog>
}

function Block({ onClose, services, chosen, onDone }: Props) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const [service, setService] = useState(chosen || (services.length === 1 ? services[0].id : ''))
  const picked = services.find(({ id }) => id === service)
  const [hour] = useState(nextHour)
  const [from, setFrom] = useState(() => wallOf(hour, picked ?? services[0]))
  const [to, setTo] = useState(() => wallOf(hour + 3600, picked ?? services[0]))
  // Services where the time is closed already when another one has failed: trying again must not close it twice.
  const [done, setDone] = useState<string[]>([])
  const [partly, setPartly] = useState(false)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [wrong, setWrong] = useState(false)
  const rest = (picked ? [picked] : services).filter(({ id }) => !done.includes(id))
  const names = (list: BookingService[]) => list.map(({ title }) => title).join(', ')
  const zones = [...new Set((picked ? [picked] : services).flatMap(({ timezone }) => timezone ?? []))]
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const period = (zone: string | null | undefined) => [momentOf(from, hour, zone), momentOf(to, hour + 3600, zone)] as const
    const [start, end] = period((picked ?? services[0]).timezone)
    if (!from || !to || (typeof start === 'number' && typeof end === 'number' ? end <= start : to <= from)) { setWrong(true); return }
    setBusy(true)
    let some = done.length > 0
    try {
      for (const { id, timezone } of rest) {
        const [starts_at, ends_at] = period(timezone)
        await addBooking({ service: id, starts_at, ends_at, ...(note.trim() && { note: note.trim() }) })
        setDone((all) => [...all, id])
        some = true
      }
      toast(t.closed)
      onClose()
    } catch (error) {
      setPartly(some)
      if (error instanceof ApiError && error.code === 'invalid_booking') setWrong(true)
      else toast(errorText(error), 'danger')
      setBusy(false)
    }
    onDone()
  }
  return (
    <form className="visit-form" onSubmit={(event) => void submit(event)}>
      {partly ? <Notice tone="warn">{t.partly(names(services.filter(({ id }) => done.includes(id))), names(rest))}</Notice> : <p className="muted">{t.blockText}</p>}
      {services.length > 1 && !partly && <Field label={t.service}>{(props) => <Select {...props} value={service} onChange={(event) => setService(event.target.value)}><option value="">{t.every}</option>{services.map(({ id, title }) => <option key={id} value={id}>{title}</option>)}</Select>}</Field>}
      <div className="visit-form__pair">
        <Field label={t.from}>{(props) => <Input {...props} type="datetime-local" className="num" value={from} aria-invalid={wrong || undefined} onChange={(event) => { setFrom(event.target.value); setWrong(false) }} />}</Field>
        <Field label={t.to}>{(props) => <Input {...props} type="datetime-local" className="num" value={to} aria-invalid={wrong || undefined} onChange={(event) => { setTo(event.target.value); setWrong(false) }} />}</Field>
      </div>
      {wrong ? <p className="field__error" role="alert">{t.order}</p> : zones.length === 1 && <p className="field__hint">{t.zone(zoneName(zones[0]))}</p>}
      <Field label={t.note}>{(props) => <Input {...props} value={note} maxLength={500} placeholder={t.noteExample} onChange={(event) => setNote(event.target.value)} />}</Field>
      <div className="visit-form__foot"><Button variant="ghost" onClick={onClose}>{common.cancel}</Button><Button variant="primary" type="submit" busy={busy}>{partly ? t.closeRest : t.close}</Button></div>
    </form>
  )
}

export function VisitDialog(props: Props) {
  const t = useMessages(M)
  const [person, setPerson] = useState<Contact | null>(null)
  const close = () => { setPerson(null); props.onClose() }
  return <Dialog open={props.open} onClose={close} title={t.visit}>{person ? <Visit {...props} onClose={close} person={person} onBack={() => setPerson(null)} /> : <Picker onPick={setPerson} />}</Dialog>
}

function Visit({ onClose, services, chosen, onDone, person, onBack }: Props & { person: Contact; onBack: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const name = useNameOf()(person)
  const { toast } = useFeedback()
  const [service, setService] = useState(chosen || services[0].id)
  const picked = services.find(({ id }) => id === service)
  const [hour] = useState(nextHour)
  const [at, setAt] = useState(() => wallOf(hour, picked))
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!at) { setProblem(t.gone); return }
    setBusy(true)
    try {
      await addBooking({ service, starts_at: momentOf(at, hour, picked?.timezone), contact_id: person.id, ...(note.trim() && { note: note.trim() }) })
      toast(t.added)
      onDone()
      onClose()
    } catch (error) {
      if (error instanceof ApiError && (error.code === 'taken' || error.code === 'invalid_booking')) setProblem(error.code === 'taken' ? t.taken : t.gone)
      else toast(errorText(error), 'danger')
      setBusy(false)
    }
  }
  return (
    <form className="visit-form" onSubmit={(event) => void submit(event)}>
      <div className="verdict__who"><div className="person"><Avatar name={name} size={40} face={{ person: person.id }} /><span className="person__name truncate">{name}</span></div><Button size="s" variant="ghost" icon={ArrowLeft} onClick={onBack}>{t.other}</Button></div>
      {services.length > 1 && <Field label={t.service}>{(props) => <Select {...props} value={service} onChange={(event) => { setService(event.target.value); setProblem(null) }}>{services.map(({ id, title }) => <option key={id} value={id}>{title}</option>)}</Select>}</Field>}
      <Field label={t.at} error={problem} hint={picked?.timezone && t.zone(zoneName(picked.timezone))}>{(props) => <Input {...props} type="datetime-local" className="num" value={at} onChange={(event) => { setAt(event.target.value); setProblem(null) }} />}</Field>
      <Field label={t.note}>{(props) => <Input {...props} value={note} maxLength={500} onChange={(event) => setNote(event.target.value)} />}</Field>
      <p className="muted">{t.visitText}</p>
      <div className="visit-form__foot"><Button variant="ghost" onClick={onClose}>{common.cancel}</Button><Button variant="primary" type="submit" busy={busy}>{t.put}</Button></div>
    </form>
  )
}
