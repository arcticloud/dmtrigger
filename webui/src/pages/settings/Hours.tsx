/** When the account is open. Flows ask about it with the condition "You are open now". */
import { Fragment, useState } from 'react'
import { Copy, Plus, X } from 'lucide-react'
import { ApiError } from '../../client'
import { messages, useCommon, useLang, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import type { Hours as Saved, Weekday } from '../../types'
import { Badge, Button, Field, IconButton, Input, Notice, Select, Skeleton, Switch, useFeedback } from '../../ui'
import { hasKeptDraft, useKeptDraft, usePolling } from '../../ui/hooks'
import { browserZone, DAYS, dayProblem, deleteHours, DRAFT, fresh, loadHours, reach, sameHours, saveHours, SPANS_MAX, timeIn, toForm, usual, zonesWith, type DayProblem, type Draft, type Span } from './schedule'
import './hours.css'

const M = messages({
  en: {
    none: 'Working hours are not set yet.', start: 'Set working hours',
    openNow: 'Open right now', closedNow: 'Closed right now', lost: 'The server does not know this time zone any more, so flows cannot tell whether you are open. Choose another one.',
    how: 'To use the hours, add the step “Condition” to a flow and choose “You are open now”.',
    zone: 'Time zone', zoneNow: (time: string) => `It is ${time} there now.`, zoneBad: 'The server does not know this time zone. Choose a city nearby with the same time.',
    mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday',
    closed: 'Closed', from: (day: string) => `${day}, opens at`, to: (day: string) => `${day}, closes at`, next: 'until the next morning', whole: 'the whole day',
    addSpan: 'Add hours after a break', removeSpan: 'Remove these hours', copy: 'Copy these hours to all open days', copied: 'Copied to all open days',
    needTime: 'Fill in both times.', sameTime: 'The start and the end are the same. For the whole day enter midnight in both fields.', overlap: 'These hours overlap.',
    unsaved: 'You have unsaved changes.', undo: 'Undo the changes', remove: 'Delete the hours', removeTitle: 'Delete the working hours?',
    removeText: 'Flows that ask whether you are open will send everybody down the “Otherwise” line.', removed: 'The working hours are deleted',
  },
  ru: {
    none: 'Рабочие часы пока не заданы.', start: 'Задать рабочие часы',
    openNow: 'Сейчас открыто', closedNow: 'Сейчас закрыто', lost: 'Сервер больше не знает этот часовой пояс, поэтому сценарии не понимают, открыты ли вы. Выберите другой.',
    how: 'Чтобы сценарий учитывал эти часы, добавьте в него шаг «Условие» и выберите «Сейчас рабочее время».',
    zone: 'Часовой пояс', zoneNow: (time: string) => `Сейчас там ${time}.`, zoneBad: 'Сервер не знает этот часовой пояс. Выберите соседний город, где столько же времени.',
    mon: 'Понедельник', tue: 'Вторник', wed: 'Среда', thu: 'Четверг', fri: 'Пятница', sat: 'Суббота', sun: 'Воскресенье',
    closed: 'Закрыто', from: (day: string) => `${day}, начало работы`, to: (day: string) => `${day}, конец работы`, next: 'до утра следующего дня', whole: 'весь день',
    addSpan: 'Добавить часы после перерыва', removeSpan: 'Убрать эти часы', copy: 'Скопировать эти часы на все рабочие дни', copied: 'Часы скопированы на все рабочие дни',
    needTime: 'Заполните оба времени.', sameTime: 'Начало и конец совпадают. Если вы работаете весь день, поставьте в обоих полях полночь.', overlap: 'Эти часы пересекаются.',
    unsaved: 'Есть несохранённые изменения.', undo: 'Отменить изменения', remove: 'Удалить часы', removeTitle: 'Удалить рабочие часы?',
    removeText: 'Сценарии, которые проверяют рабочее время, отправят всех по линии «Иначе».', removed: 'Рабочие часы удалены',
  },
})

export function Hours() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { canEdit } = useRole()
  const { data, error, reload, setData } = useResource('hours', loadHours)
  const [started, setStarted] = useState(() => hasKeptDraft(DRAFT))
  // Only the answer "open or closed" ages. Hours changed in another window must not replace the form under one's hands.
  usePolling(() => { loadHours().then((next) => setData((now) => now && next && sameHours(now, next) ? next : now), () => {}) }, 30_000)
  if (data === undefined) return error === undefined ? <Skeleton height={96} /> : <Notice tone="danger" action={<Button size="s" onClick={reload}>{common.retry}</Button>}>{errorText(error)}</Notice>
  if (!canEdit) return data ? <Reading hours={data} /> : <p>{t.none}</p>
  if (!data && !started) return <><p>{t.none}</p><div className="settings__actions"><Button onClick={() => setStarted(true)}>{t.start}</Button></div></>
  return <Form saved={data} onSaved={setData} onGone={() => { setStarted(false); setData(null) }} />
}

/** The same hours as text, for a key that may not change them. */
function Reading({ hours }: { hours: Saved }) {
  const t = useMessages(M)
  const { timezone, days } = toForm(hours)
  const say = (span: Span) => {
    const far = reach(span)
    return far === 'whole' ? t.whole : `${span.from}–${span.to}${far ? ` (${t[far]})` : ''}`
  }
  return <>
    <State hours={hours} />
    <dl className="facts">
      <dt>{t.zone}</dt><dd>{timezone.replaceAll('_', ' ')}</dd>
      {DAYS.map((day) => <Fragment key={day}><dt>{t[day]}</dt><dd className="num">{days[day].on ? days[day].spans.map(say).join(', ') : t.closed}</dd></Fragment>)}
    </dl>
  </>
}

function State({ hours }: { hours: Saved }) {
  const t = useMessages(M)
  if (hours.open_now === null) return <Notice tone="warn">{t.lost}</Notice>
  return <div aria-live="polite"><Badge tone={hours.open_now ? 'ok' : undefined}>{hours.open_now ? t.openNow : t.closedNow}</Badge></div>
}

function Form({ saved, onSaved, onGone }: { saved: Saved | null; onSaved: (next: Saved) => void; onGone: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const [blank] = useState(fresh)
  const base = saved ? toForm(saved) : blank
  const { draft, setDraft, dirty, reset } = useKeptDraft<Draft>(DRAFT, base, true)
  const [busy, setBusy] = useState(false)
  const [refused, setRefused] = useState<string | null>(null)
  const bad = DAYS.some((day) => dayProblem(draft.days[day]))
  const store = async () => {
    setBusy(true)
    try {
      const next = await saveHours(draft)
      onSaved(next)
      reset(toForm(next))
      toast(common.saved)
    } catch (error) {
      if (error instanceof ApiError && error.details.some(({ path }) => path === '/timezone')) setRefused(draft.timezone)
      else toast(errorText(error), 'danger')
    }
    setBusy(false)
  }
  const remove = async () => {
    if (!await confirm({ title: t.removeTitle, text: t.removeText, action: common.delete, danger: true })) return
    setBusy(true)
    try {
      await deleteHours()
      reset(base)
      toast(t.removed)
      onGone()
    } catch (error) {
      toast(errorText(error), 'danger')
      setBusy(false)
    }
  }

  return <>
    {saved && <State hours={saved} />}
    <Week draft={draft} setDraft={setDraft} busy={busy} refused={refused} />
    {saved && dirty && <p className="muted">{t.unsaved}</p>}
    <div className="settings__actions">
      <Button variant="primary" busy={busy} disabled={bad || (saved !== null && !dirty)} onClick={() => void store()}>{common.save}</Button>
      {saved && dirty && <Button variant="ghost" disabled={busy} onClick={() => reset(base)}>{t.undo}</Button>}
      {saved ? !dirty && <Button variant="ghost" disabled={busy} onClick={() => void remove()}>{t.remove}</Button>
        : <Button variant="ghost" disabled={busy} onClick={() => { reset(blank); onGone() }}>{common.cancel}</Button>}
    </div>
    <p className="muted">{t.how}</p>
  </>
}

/** The time zone and the hours of every day. A service people book has the same form. */
export function Week({ draft, setDraft, busy, refused }: { draft: Draft; setDraft: (change: (now: Draft) => Draft) => void; busy: boolean; refused: string | null }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const { toast } = useFeedback()
  const [zones] = useState(() => zonesWith(browserZone(), draft.timezone))
  const time = timeIn(draft.timezone, lang)
  const setDay = (day: Weekday, change: Partial<Draft['days'][Weekday]>) => setDraft((now) => ({ ...now, days: { ...now.days, [day]: { ...now.days[day], ...change } } }))
  const copy = (from: Weekday) => {
    setDraft((now) => ({ ...now, days: Object.fromEntries(DAYS.map((day) => [day, now.days[day].on ? { on: true, spans: now.days[from].spans } : now.days[day]])) as Draft['days'] }))
    toast(t.copied)
  }
  return (
    <fieldset className="hours" disabled={busy}>
      <Field label={t.zone} hint={time && t.zoneNow(time)} error={refused === draft.timezone ? t.zoneBad : null}>
        {(props) => <Select {...props} value={draft.timezone} onChange={(event) => setDraft((now) => ({ ...now, timezone: event.target.value }))}>
          {[...new Set([...zones, draft.timezone])].map((zone) => <option key={zone} value={zone}>{zone.replaceAll('_', ' ')}</option>)}</Select>}
      </Field>
      <div className="hours__days">{DAYS.map((day) => {
        const { on, spans } = draft.days[day]
        const problem = dayProblem(draft.days[day])
        return (
          <div className="hours__day" key={day} role="group" aria-label={t[day]}>
            <Switch checked={on} label={t[day]} disabled={busy} onChange={(next) => setDay(day, { on: next })} />
            {!on ? <span className="hours__closed">{t.closed}</span> : <>
              <Spans name={t[day]} spans={spans} problem={problem} onChange={(next) => setDay(day, { spans: next })} />
              <div className="hours__tools">
                <AddSpan spans={spans} onChange={(next) => setDay(day, { spans: next })} />
                <IconButton size="s" label={t.copy} icon={Copy} disabled={!!problem} onClick={() => copy(day)} />
              </div>
            </>}
          </div>
        )
      })}</div>
    </fieldset>
  )
}

export function AddSpan({ spans, onChange }: { spans: Span[]; onChange: (next: Span[]) => void }) {
  const t = useMessages(M)
  return <IconButton size="s" label={t.addSpan} icon={Plus} disabled={spans.length >= SPANS_MAX} onClick={() => onChange([...spans, spans.length ? { from: '', to: '' } : usual()[0]])} />
}

/** The hours of one day. */
export function Spans({ name, spans, problem, onChange }: { name: string; spans: Span[]; problem: DayProblem | null; onChange: (next: Span[]) => void }) {
  const t = useMessages(M)
  const set = (index: number, change: Partial<Span>) => onChange(spans.map((span, i) => i === index ? { ...span, ...change } : span))
  return (
    <div className="hours__spans">
      {spans.map((span, index) => {
        const far = reach(span)
        return <Fragment key={index}>
          <div className="hours__span">
            <Input type="time" className="num" aria-label={t.from(name)} aria-invalid={problem ? true : undefined} value={span.from} onChange={(event) => set(index, { from: event.target.value })} />
            <span aria-hidden>–</span>
            <Input type="time" className="num" aria-label={t.to(name)} aria-invalid={problem ? true : undefined} value={span.to} onChange={(event) => set(index, { to: event.target.value })} />
            {spans.length > 1 && <IconButton size="s" label={t.removeSpan} icon={X} onClick={() => onChange(spans.filter((_, i) => i !== index))} />}
          </div>
          {far && <small>{t[far]}</small>}
        </Fragment>
      })}
      {problem && <p className="field__error">{t[problem]}</p>}
    </div>
  )
}
