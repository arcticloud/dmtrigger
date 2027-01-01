/** What people can book: the list in the settings, the form of one service and the calendar address. */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ArrowLeft, CalendarCheck, ChevronRight, Plus, RefreshCw, X } from 'lucide-react'
import { ApiError } from '../../client'
import { messages, plural, useCommon, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useChannel } from '../../lib/channel'
import { useRole } from '../../lib/role'
import { go, href } from '../../lib/router'
import type { BookingFeed, BookingService, BookingServiceInput, Hours } from '../../types'
import { Button, Empty, Field, IconButton, Input, Notice, PageHead, Segmented, Select, Skeleton, Switch, useFeedback } from '../../ui'
import { CopyField } from '../../ui/CopyField'
import { dropKeptDraft, useKeptDraft } from '../../ui/hooks'
import { deleteService, dropFeed, loadFeed, newFeed, saveService, useServices } from '../bookings/model'
import { RichText } from '../flows/controls'
import { M as FlowText } from '../flows/text'
import { blockers } from '../sequences/model'
import { AddSpan, Spans, Week } from './Hours'
import { DAYS, dayProblem, fresh, loadHours, toForm, toInput, toPairs, toSpans, usual, type Draft as WeekDraft, type Span } from './schedule'
import '../flows/flows.css'
import './services.css'

const M = messages({
  en: {
    none: 'There are no services yet. A service is something people come for, such as a haircut or a call.', add: 'Add a service', openPage: 'Open the bookings',
    about: (minutes: string, ahead: number) => `${minutes}, ${ahead === 0 ? 'nobody has booked yet' : ahead === 1 ? '1 booking ahead' : `${ahead} bookings ahead`}`, noHours: 'There are no hours yet, so nobody can book',
    calendar: 'Your bookings in a calendar', calendarText: 'Add this address to Google Calendar, Apple Calendar or Outlook as a subscription. The calendar shows only the times and the services, never the names of people.', calendarNew: 'Create a calendar address',
    calendarHow: 'Anybody who has the address can see your times, so do not publish it. A calendar loads new bookings by itself, Google can take several hours.', calendarLabel: 'Calendar address', replace: 'Replace', off: 'Turn off',
    replaceTitle: 'Replace the calendar address?', replaceText: 'The old address will stop working at once. Add the new one to your calendar again.', offTitle: 'Turn off the calendar address?', offText: 'Calendars that use it will no longer see your bookings.', offDone: 'The calendar address is turned off',
    calendarNo: 'To show bookings in a calendar, the bot needs its public address. Add the line public_url to account.toml and restart the bot.',
    back: 'Settings', newTitle: 'New service', look: 'Your access key cannot change services', lookText: 'Ask the owner of the panel to do it.', missing: 'This service does not exist', missingText: 'It may have been deleted, or the link is wrong.',
    what: 'The service', whatText: 'People see its name in the list of their bookings.', title: 'Name', titleExample: 'Haircut', needTitle: 'Give the service a name.',
    duration: 'How long it lasts', durationHint: 'From 10 minutes to 8 hours.', pause: 'Break afterwards', pauseHint: 'This time stays free after every visit.', seats: 'People at the same time', seatsHint: 'Leave 1 if you see people one by one.',
    when: 'When people can come', whenText: 'The bot offers only the free times inside these hours.', hours: 'Hours', same: 'Same as working hours', own: 'Own hours', sameNone: 'Your working hours are not set yet, so nothing would be free. Set them in the settings or give this service its own hours.', sameHint: 'If you change the working hours, the free times change too.', needDay: 'Open at least one day.',
    exceptions: 'Other days', exceptionsText: 'Holidays, a day off or a day with other hours.', addException: 'Add a date', date: 'Date', closed: 'Closed', open: 'Other hours', onDate: 'What happens on this date', removeException: 'Remove this date', needDate: 'Choose a date.', twice: 'This date is already in the list.',
    how: 'How people book', howText: 'Limits that keep the schedule comfortable for you.', notice: 'Not later than', noticeHint: 'Nobody can book a time that starts sooner than this.', ahead: 'Days ahead', aheadHint: 'How far ahead people can book, up to 60 days.',
    step: 'Offer a start', stepAuto: 'right after the previous visit', stepEvery: (time: string) => `every ${time}`, confirm: 'I confirm every booking myself', confirmHint: 'The time is held for the person until you decide.',
    texts: 'Messages', textsText: 'The bot sends them by itself. The texts for choosing a time are in the flow.', reminders: 'Reminders', addReminder: 'Add a reminder', removeReminder: 'Remove this reminder', reminder: (n: number) => `Reminder ${n}, before the visit`,
    reminderWindow: 'Instagram lets the bot write only within 24 hours after the person last wrote. If a reminder falls later, it will not be sent, and you will see that next to the booking.',
    reminderText: 'Text of the reminder', confirmedText: 'When you confirm', cancelledText: 'When you cancel', textOptional: 'If you leave it empty, the person gets no message.', sample: (text: string) => `The person will see: ${text}`, sampleTime: 'Fri, 25 December, 14:00 (Berlin)',
    needText: 'A reminder needs a text.', long: 'The text is too long for one Instagram message. Shorten it a little.', badPlace: 'The bot does not know what to put in place of the curly brackets. Delete them or use the button.',
    confirmedStart: (at: string) => `Your booking is confirmed: ${at}. See you!`, cancelledStart: (at: string) => `Sorry, your booking has to be cancelled: ${at}. Write to me, and we will find another time.`, reminderStart: (at: string) => `A reminder about your booking: ${at}. If your plans have changed, write to me.`,
    create: 'Create the service', created: 'The service is ready', next: 'To let people book, add the step “Booking” to a flow.', toFlows: 'Open flows', unsaved: 'You have unsaved changes.', undo: 'Undo the changes', check: 'Check the marked fields.', kept: 'What people have already booked stays, also outside the new hours.',
    remove: 'Delete the service', removeTitle: 'Delete this service?', removeText: 'Its past bookings stay in the list.', usedBy: 'Published flows still use this service. Choose another one there or switch the flows off, and then delete it:', removed: 'The service is deleted', inUse: 'People still have bookings for this service. Cancel them first, then delete the service.',
    minutes: (n: number): string => n === 1 ? 'minute' : 'minutes', hoursUnit: (n: number): string => n === 1 ? 'hour' : 'hours', days: (n: number): string => n === 1 ? 'day' : 'days', unit: 'Unit', minutesN: (n: number): string => n === 1 ? '1 minute' : `${n} minutes`, hoursN: (n: number): string => n === 1 ? '1 hour' : `${n} hours`,
  },
  ru: {
    none: 'Услуг пока нет. Услуга – это то, на что к вам записываются, например стрижка или созвон.', add: 'Добавить услугу', openPage: 'Открыть записи',
    about: (minutes: string, ahead: number) => `${minutes}, ${ahead === 0 ? 'пока никто не записан' : `впереди ${ahead} ${plural(ahead, 'запись', 'записи', 'записей')}`}`, noHours: 'Часы ещё не заданы, поэтому записаться нельзя',
    calendar: 'Записи в вашем календаре', calendarText: 'Добавьте этот адрес в Google Календарь, Apple Календарь или Outlook как подписку. Календарь покажет только время и услуги, имён людей в нём не будет.', calendarNew: 'Создать адрес для календаря',
    calendarHow: 'Ваше время увидит любой, у кого есть этот адрес, поэтому не публикуйте его. Новые записи календарь загружает сам, у Google это может занять несколько часов.', calendarLabel: 'Адрес для календаря', replace: 'Заменить', off: 'Отключить',
    replaceTitle: 'Заменить адрес для календаря?', replaceText: 'Старый адрес сразу перестанет работать. Новый нужно будет снова добавить в календарь.', offTitle: 'Отключить адрес для календаря?', offText: 'Календари, в которые он добавлен, больше не увидят ваши записи.', offDone: 'Адрес для календаря отключён',
    calendarNo: 'Чтобы записи были видны в календаре, боту нужен публичный адрес. Добавьте в account.toml строку public_url и перезапустите бота.',
    back: 'Настройки', newTitle: 'Новая услуга', look: 'Ваш ключ доступа не позволяет менять услуги', lookText: 'Попросите об этом владельца панели.', missing: 'Такой услуги нет', missingText: 'Возможно, её удалили или в ссылке ошибка.',
    what: 'Услуга', whatText: 'Название люди видят в списке своих записей.', title: 'Название', titleExample: 'Стрижка', needTitle: 'Назовите услугу.',
    duration: 'Сколько длится', durationHint: 'От 10 минут до 8 часов.', pause: 'Перерыв после неё', pauseHint: 'Это время остаётся свободным после каждого визита.', seats: 'Сколько человек одновременно', seatsHint: 'Оставьте 1, если принимаете людей по одному.',
    when: 'Когда можно прийти', whenText: 'Бот предлагает только свободное время внутри этих часов.', hours: 'Часы', same: 'Как рабочие часы', own: 'Свои часы', sameNone: 'Рабочие часы ещё не заданы, поэтому свободного времени не будет. Задайте их в настройках или укажите для услуги свои часы.', sameHint: 'Если вы поменяете рабочие часы, свободное время тоже поменяется.', needDay: 'Откройте хотя бы один день.',
    exceptions: 'Особые дни', exceptionsText: 'Праздники, выходной или день с другими часами.', addException: 'Добавить дату', date: 'Дата', closed: 'Закрыто', open: 'Другие часы', onDate: 'Что будет в этот день', removeException: 'Убрать эту дату', needDate: 'Выберите дату.', twice: 'Эта дата уже есть в списке.',
    how: 'Как записываются', howText: 'Ограничения, с которыми вам удобно работать.', notice: 'Не позже чем за', noticeHint: 'Записаться на время, до которого осталось меньше, нельзя.', ahead: 'На сколько дней вперёд', aheadHint: 'Можно открыть запись не больше чем на 60 дней.',
    step: 'Предлагать начало', stepAuto: 'сразу после предыдущего визита', stepEvery: (time: string) => `каждые ${time}`, confirm: 'Я сам подтверждаю каждую запись', confirmHint: 'Пока вы не решили, время остаётся за человеком.',
    texts: 'Сообщения', textsText: 'Бот отправляет их сам. Тексты для выбора времени находятся в сценарии.', reminders: 'Напоминания', addReminder: 'Добавить напоминание', removeReminder: 'Убрать это напоминание', reminder: (n: number) => `Напоминание ${n}, до визита`,
    reminderWindow: 'Instagram разрешает боту писать только в течение 24 часов после последнего сообщения человека. Если напоминание приходится на более позднее время, оно не уйдёт, и вы увидите это рядом с записью.',
    reminderText: 'Текст напоминания', confirmedText: 'Когда вы подтвердили запись', cancelledText: 'Когда вы отменили запись', textOptional: 'Если оставить поле пустым, человеку ничего не придёт.', sample: (text: string) => `Человек увидит: ${text}`, sampleTime: 'пт, 25 декабря, 14:00 (Москва)',
    needText: 'Для напоминания нужен текст.', long: 'Текст не помещается в одно сообщение Instagram. Сократите его немного.', badPlace: 'Бот не знает, что подставить вместо фигурных скобок. Удалите их или вставьте время кнопкой.',
    confirmedStart: (at: string) => `Запись подтверждена: ${at}. До встречи!`, cancelledStart: (at: string) => `К сожалению, запись пришлось отменить: ${at}. Напишите мне, и мы подберём другое время.`, reminderStart: (at: string) => `Напоминаю о вашей записи: ${at}. Если планы изменились, напишите мне.`,
    create: 'Создать услугу', created: 'Услуга готова', next: 'Чтобы люди могли записаться, добавьте в сценарий шаг «Запись на время».', toFlows: 'Открыть сценарии', unsaved: 'Есть несохранённые изменения.', undo: 'Отменить изменения', check: 'Проверьте отмеченные поля.', kept: 'Записи, которые уже есть, останутся, даже если они не попадают в новые часы.',
    remove: 'Удалить услугу', removeTitle: 'Удалить эту услугу?', removeText: 'Прошедшие записи останутся в списке.', usedBy: 'Этой услугой ещё пользуются включённые сценарии. Выберите в них другую услугу или выключите их, а потом удалите её:', removed: 'Услуга удалена', inUse: 'На эту услугу ещё есть записи. Сначала отмените их, а потом удалите услугу.',
    minutes: (n: number) => plural(n, 'минута', 'минуты', 'минут'), hoursUnit: (n: number) => plural(n, 'час', 'часа', 'часов'), days: (n: number) => plural(n, 'день', 'дня', 'дней'), unit: 'Единица', minutesN: (n: number) => `${n} ${plural(n, 'минута', 'минуты', 'минут')}`, hoursN: (n: number) => `${n} ${plural(n, 'час', 'часа', 'часов')}`,
  },
})

/* ---------- the group in the settings ---------- */

function useLength() {
  const t = useMessages(M)
  return (minutes: number) => [minutes >= 60 && t.hoursN(Math.floor(minutes / 60)), minutes % 60 > 0 && t.minutesN(minutes % 60)].filter(Boolean).join(' ')
}

export function Services() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const length = useLength()
  const { canEdit } = useRole()
  const { data, history, error, reload } = useServices()
  if (!data) return error === undefined ? <Skeleton height={96} /> : <Notice tone="danger" action={<Button size="s" onClick={reload}>{common.retry}</Button>}>{errorText(error)}</Notice>
  return <>
    {!data.length ? <p>{t.none}</p> : <ul className="services">{data.map(({ id, title, duration, upcoming, timezone }) => {
      const about = <span><strong className="truncate">{title}</strong><span>{timezone ? t.about(length(duration), upcoming) : t.noHours}</span></span>
      return <li key={id}>{canEdit ? <a href={href('settings', 'bookings', id)}>{about}<ChevronRight size={17} aria-hidden /></a> : about}</li>
    })}</ul>}
    <div className="settings__actions">
      {canEdit && <a className="btn btn--secondary" href={href('settings', 'bookings', 'new')}><Plus size={17} aria-hidden />{t.add}</a>}
      {(data.length > 0 || history) && <a className={`btn btn--${canEdit ? 'ghost' : 'secondary'}`} href={href('bookings')}>{t.openPage}</a>}
    </div>
    {canEdit && data.length > 0 && <Calendar />}
  </>
}

function Calendar() {
  const t = useMessages(M)
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const { data, setData } = useResource<BookingFeed>('booking-feed', loadFeed)
  const [busy, setBusy] = useState(false)
  if (!data) return null
  const change = async (work: () => Promise<BookingFeed>, done?: string) => {
    setBusy(true)
    try { setData(await work()); if (done) toast(done) } catch (error) { toast(errorText(error), 'danger') }
    setBusy(false)
  }
  const replace = async () => { if (await confirm({ title: t.replaceTitle, text: t.replaceText, action: t.replace })) await change(newFeed) }
  const off = async () => { if (await confirm({ title: t.offTitle, text: t.offText, action: t.off, danger: true })) await change(dropFeed, t.offDone) }
  return (
    <section className="calendar">
      <h3>{t.calendar}</h3>
      {!data.available ? <p className="muted">{t.calendarNo}</p> : <>
        <p className="muted">{t.calendarText}</p>
        {data.url ? <>
          <CopyField value={data.url} label={t.calendarLabel} />
          <p className="field__hint">{t.calendarHow}</p>
          <div className="settings__actions"><Button size="s" icon={RefreshCw} disabled={busy} onClick={() => void replace()}>{t.replace}</Button><Button size="s" variant="ghost" disabled={busy} onClick={() => void off()}>{t.off}</Button></div>
        </> : <div><Button busy={busy} onClick={() => void change(newFeed)}>{t.calendarNew}</Button></div>}
      </>}
    </section>
  )
}

/* ---------- one service ---------- */

interface Day { date: string; open: boolean; spans: Span[] }
interface Draft extends Omit<BookingServiceInput, 'hours' | 'exceptions' | 'step'> {
  /** Null: a new start as soon as the visit and the break are over. */
  step: number | null
  own: boolean
  week: WeekDraft
  days: Day[]
}

const TIME = '{{booking.starts_at_text}}'
/** The room the server keeps for the written time. */
const TIME_BYTES = 64
const STEPS = [10, 15, 20, 30, 45, 60, 90, 120]
const MINUTE = 1, HOUR = 60, DAY = 1440
const back = ({ duration, break: pause }: Pick<Draft, 'duration' | 'break'>) => Math.min(480, duration + pause)

const toDraft = (service: BookingService, hours: Hours | null): Draft => {
  const { id: _, timezone: _zone, upcoming: _ahead, hours: own, exceptions, step, ...rest } = service
  // A date that is over cannot change anything any more, so the form lets it go.
  const today = new Date(Date.now() - 86_400_000).toISOString().slice(0, 10)
  return {
    ...rest, step: step === back(service) ? null : step, own: own !== null, week: own ? toForm(own) : hours ? toForm(hours) : fresh(),
    days: Object.entries(exceptions).filter(([date]) => date >= today).map(([date, spans]) => ({ date, open: spans.length > 0, spans: spans.length ? toSpans(spans) : usual() })),
  }
}
const toBody = ({ step, own, week, days, ...rest }: Draft): BookingServiceInput => ({
  ...rest, title: rest.title.trim(), step: step ?? back(rest), hours: own ? toInput(week) : null,
  exceptions: Object.fromEntries(days.map(({ date, open, spans }) => [date, open ? toPairs(spans) : []])),
})

export function ServicePage({ id }: { id: string }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { canEdit } = useRole()
  const services = useServices()
  const hours = useResource('hours', loadHours)
  const creating = id === 'new'
  const service = services.data?.find((item) => item.id === id)
  const error = services.error ?? hours.error
  const ready = services.data && hours.data !== undefined
  return (
    <div className="page settings">
      <a className="back" href={href('settings', 'bookings')}><ArrowLeft size={16} aria-hidden />{t.back}</a>
      {!ready ? error !== undefined ? <Notice tone="danger" action={<Button size="s" onClick={() => { services.reload(); hours.reload() }}>{common.retry}</Button>}>{errorText(error)}</Notice> : <><Skeleton height={34} width={280} /><div style={{ marginTop: 28 }}><Skeleton height={420} /></div></>
        : !canEdit ? <Empty icon={CalendarCheck} title={t.look} text={t.lookText} />
          : !service && !creating ? <Empty icon={CalendarCheck} title={t.missing} text={t.missingText} />
          : <ServiceForm key={id} service={service ?? null} hours={hours.data!} />}
    </div>
  )
}

function ServiceForm({ service, hours }: { service: BookingService | null; hours: Hours | null }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const length = useLength()
  const { window_hours } = useChannel()
  const { toast, confirm } = useFeedback()
  const [blank] = useState<Draft>(() => ({
    title: '', duration: 60, step: null, break: 0, notice: 120, days_ahead: 14, seats: 1, confirm: false, reminders: [], own: !hours, week: hours ? toForm(hours) : fresh(), days: [],
    confirmed_text: t.confirmedStart(TIME), cancelled_text: t.cancelledStart(TIME), reminder_text: t.reminderStart(TIME),
  }))
  const saved = service ? toDraft(service, hours) : blank
  const { draft, setDraft, dirty, reset } = useKeptDraft<Draft>(`service:${service?.id ?? 'new'}`, saved, true)
  const [busy, setBusy] = useState(false)
  const [tried, setTried] = useState(false)
  const [refused, setRefused] = useState<string | null>(null)
  const [users, setUsers] = useState<ReturnType<typeof blockers>>([])
  const form = useRef<HTMLFormElement>(null)
  const set = (change: Partial<Draft>) => setDraft((now) => ({ ...now, ...change }))

  const dayError = ({ date, open, spans }: Day, index: number) => !date ? t.needDate : draft.days.some((day, at) => at < index && day.date === date) ? t.twice : open && dayProblem({ on: true, spans }) ? '' : null
  const textError = (text: string, needed = false) => needed && !text.trim() ? t.needText : new TextEncoder().encode(text.replace(/\{\{\s*booking\.starts_at_text\s*\}\}/g, '0'.repeat(TIME_BYTES))).length > 1000 ? t.long
    : /\{\{|\}\}/.test(text.replace(/\{\{\s*(booking\.starts_at_text|contact\.[a-z_]+|field\.[\w-]+|now)\s*\}\}/g, '')) ? t.badPlace : null
  const noDay = draft.own && DAYS.every((day) => !draft.week.days[day].on) && !draft.days.some(({ open }) => open)
  const bad = !draft.title.trim() || noDay || (draft.own && DAYS.some((day) => dayProblem(draft.week.days[day]))) || draft.days.some((day, index) => dayError(day, index) !== null)
    || (draft.confirm && !!textError(draft.confirmed_text)) || !!textError(draft.cancelled_text) || (draft.reminders.length > 0 && !!textError(draft.reminder_text, true))

  useEffect(() => { if (tried && bad) form.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus() }, [tried])

  const store = async () => {
    if (bad) { setTried(false); window.setTimeout(() => setTried(true)); toast(t.check, 'danger'); return }
    setBusy(true)
    try {
      const next = await saveService(service?.id ?? null, toBody(draft))
      dropKeptDraft(`service:${service?.id ?? 'new'}`)
      reset(service ? toDraft(next, hours) : blank)
      setTried(false)
      toast(service ? common.saved : t.created)
      if (!service) go('settings', 'bookings', next.id)
    } catch (error) {
      if (error instanceof ApiError && error.details.some(({ path }) => path === '/hours/timezone')) setRefused(draft.week.timezone)
      else toast(errorText(error), 'danger')
    }
    setBusy(false)
  }
  const remove = async () => {
    if (!service || !await confirm({ title: t.removeTitle, text: t.removeText, action: common.delete, danger: true })) return
    setBusy(true)
    try {
      await deleteService(service.id)
      dropKeptDraft(`service:${service.id}`)
      toast(t.removed)
      go('settings', 'bookings')
    } catch (error) {
      const flows = blockers(error)
      setUsers(flows)
      if (!flows.length) toast(error instanceof ApiError && error.code === 'in_use' ? t.inUse : errorText(error), 'danger')
      setBusy(false)
    }
  }
  const text = (key: 'confirmed_text' | 'cancelled_text' | 'reminder_text', label: string, needed = false) =>
    <Template key={key} label={label} value={draft[key]} onChange={(value) => set({ [key]: value })} error={textError(draft[key], needed && tried)} hint={needed ? undefined : t.textOptional} />
  const setDay = (index: number, change: Partial<Day>) => set({ days: draft.days.map((day, at) => at === index ? { ...day, ...change } : day) })
  const steps = [...new Set([...STEPS, ...(draft.step ? [draft.step] : [])])].sort((a, b) => a - b)

  return (
    <form ref={form} onSubmit={(event) => { event.preventDefault(); void store() }}>
      <PageHead title={service ? service.title : t.newTitle} />
      {service && !service.upcoming && <Notice action={<a className="btn btn--secondary btn--s" href={href('flows')}>{t.toFlows}</a>}>{t.next}</Notice>}
      <div className="service">
        <Part title={t.what} text={t.whatText}>
          <Field label={t.title} error={tried && !draft.title.trim() ? t.needTitle : null}>{(props) => <Input {...props} value={draft.title} maxLength={60} placeholder={t.titleExample} autoFocus={!service} onChange={(event) => set({ title: event.target.value })} />}</Field>
          <div className="service__pair">
            <Amount label={t.duration} value={draft.duration} min={10} max={480} units={[MINUTE, HOUR]} first={MINUTE} hint={t.durationHint} onChange={(duration) => set({ duration })} />
            <Amount label={t.pause} value={draft.break} min={0} max={240} units={[MINUTE, HOUR]} hint={t.pauseHint} onChange={(pause) => set({ break: pause })} />
          </div>
          <div className="service__pair"><Count label={t.seats} value={draft.seats} min={1} max={100} hint={t.seatsHint} onChange={(seats) => set({ seats })} /></div>
        </Part>
        <Part title={t.when} text={t.whenText}>
          <div><Segmented label={t.hours} value={draft.own ? 'own' : 'same'} onChange={(next) => set({ own: next === 'own' })} options={[{ value: 'same', label: t.same }, { value: 'own', label: t.own }]} /></div>
          {draft.own ? <Week draft={draft.week} setDraft={(change) => setDraft((now) => ({ ...now, week: change(now.week) }))} busy={busy} refused={refused} />
            : hours ? <p className="muted">{t.sameHint}</p> : <Notice tone="warn">{t.sameNone}</Notice>}
          {tried && noDay && <p className="field__error">{t.needDay}</p>}
          <section className="service__days">
            <h3>{t.exceptions}</h3><p className="muted">{t.exceptionsText}</p>
            {draft.days.length > 0 && <div className="hours__days">{draft.days.map((day, index) => {
              const error = tried || day.date ? dayError(day, index) : null
              return (
                <div className="service__day" key={index} role="group" aria-label={day.date || t.date}>
                  <Input type="date" className="num" aria-label={t.date} aria-invalid={error ? true : undefined} value={day.date} onChange={(event) => setDay(index, { date: event.target.value })} />
                  <Select aria-label={t.onDate} value={day.open ? 'open' : 'closed'} onChange={(event) => setDay(index, { open: event.target.value === 'open' })}><option value="closed">{t.closed}</option><option value="open">{t.open}</option></Select>
                  <div className="hours__tools">{day.open && <AddSpan spans={day.spans} onChange={(spans) => setDay(index, { spans })} />}<IconButton size="s" label={t.removeException} icon={X} onClick={() => set({ days: draft.days.filter((_, at) => at !== index) })} /></div>
                  {day.open && <Spans name={day.date || t.date} spans={day.spans} problem={dayProblem({ on: true, spans: day.spans })} onChange={(spans) => setDay(index, { spans })} />}
                  {error && <p className="field__error">{error}</p>}
                </div>)
            })}</div>}
            {draft.days.length < 100 && <div><Button size="s" icon={Plus} onClick={() => set({ days: [...draft.days, { date: '', open: false, spans: usual() }] })}>{t.addException}</Button></div>}
          </section>
        </Part>
        <Part title={t.how} text={t.howText}>
          <div className="service__pair">
            <Amount label={t.notice} value={draft.notice} min={0} max={43_200} units={[MINUTE, HOUR, DAY]} hint={t.noticeHint} onChange={(notice) => set({ notice })} />
            <Count label={t.ahead} value={draft.days_ahead} min={1} max={60} hint={t.aheadHint} onChange={(days_ahead) => set({ days_ahead })} />
          </div>
          <Field label={t.step}>{(props) => <Select {...props} value={draft.step ?? ''} onChange={(event) => set({ step: Number(event.target.value) || null })}><option value="">{t.stepAuto}</option>{steps.map((minutes) => <option key={minutes} value={minutes}>{t.stepEvery(length(minutes))}</option>)}</Select>}</Field>
          <div className="service__switch"><Switch checked={draft.confirm} label={t.confirm} onChange={(next) => set({ confirm: next })} /><p>{t.confirmHint}</p></div>
        </Part>
        <Part title={t.texts} text={t.textsText}>
          {draft.confirm && text('confirmed_text', t.confirmedText)}
          {text('cancelled_text', t.cancelledText)}
          <section className="service__days">
            <h3>{t.reminders}</h3>
            {window_hours !== null && <p className="muted">{t.reminderWindow}</p>}
            {draft.reminders.map((minutes, index) => <div className="service__reminder" key={index}>
              <Amount label={t.reminder(index + 1)} value={minutes} min={5} max={43_200} units={[MINUTE, HOUR, DAY]} onChange={(next) => set({ reminders: draft.reminders.map((old, at) => at === index ? next : old) })} />
              <IconButton label={t.removeReminder} icon={X} onClick={() => set({ reminders: draft.reminders.filter((_, at) => at !== index) })} /></div>)}
            {draft.reminders.length < 3 && <div><Button size="s" icon={Plus} onClick={() => set({ reminders: [...draft.reminders, [DAY, HOUR, 3 * HOUR].find((minutes) => !draft.reminders.includes(minutes)) ?? 30] })}>{t.addReminder}</Button></div>}
            {draft.reminders.length > 0 && text('reminder_text', t.reminderText, true)}
          </section>
        </Part>
      </div>
      <div className="service__foot">
        {users.length > 0 && <Notice tone="warn">{t.usedBy} {users.map(({ id, name }, index) => <span key={id}>{index > 0 && ', '}<a href={href('flows', id)}>{name}</a></span>)}</Notice>}
        {service && dirty && <p className="muted">{t.unsaved}{service.upcoming > 0 && ` ${t.kept}`}</p>}
        <div className="settings__actions">
          <Button variant="primary" type="submit" busy={busy} disabled={service !== null && !dirty}>{service ? common.save : t.create}</Button>
          {service ? dirty ? <Button variant="ghost" disabled={busy} onClick={() => { reset(saved); setTried(false) }}>{t.undo}</Button> : <Button variant="ghost" disabled={busy} onClick={() => void remove()}>{t.remove}</Button>
            : <Button variant="ghost" disabled={busy} onClick={() => { reset(blank); go('settings', 'bookings') }}>{common.cancel}</Button>}
        </div>
      </div>
    </form>
  )
}

const Part = ({ title, text, children }: { title: string; text: string; children: ReactNode }) => (
  <section className="group"><div className="group__about"><h2>{title}</h2><p>{text}</p></div><div className="group__body">{children}</div></section>
)

/** Lets the person clear the box while typing and falls back to the last good number. */
function NumberBox({ value, min, max, onChange, ...rest }: { id?: string; 'aria-describedby'?: string; value: number; min: number; max: number; onChange: (next: number) => void }) {
  const [draft, setDraft] = useState<string | null>(null)
  return <Input {...rest} type="number" inputMode="numeric" className="num" min={min} max={max} step={1} value={draft ?? String(value)} onBlur={() => setDraft(null)}
    onChange={(event) => { setDraft(event.target.value); const next = Math.round(Number(event.target.value)); if (event.target.value !== '' && Number.isFinite(next)) onChange(Math.min(max, Math.max(min, next))) }} />
}

function Count({ label, hint, ...box }: { label: string; hint?: string; value: number; min: number; max: number; onChange: (next: number) => void }) {
  return <Field label={label} hint={hint}>{(props) => <NumberBox {...props} {...box} />}</Field>
}

/** Minutes, shown in the largest unit that gives a whole number, or in `first`. */
function Amount({ label, hint, value, min, max, units, first, onChange }: { label: string; hint?: string; value: number; min: number; max: number; units: number[]; first?: number; onChange: (next: number) => void }) {
  const t = useMessages(M)
  const natural = [...units].reverse().find((size) => value > 0 && value % size === 0) ?? MINUTE
  const [unit, setUnit] = useState(first ?? natural)
  useEffect(() => { if (value % unit) setUnit(natural) }, [value, unit, natural])
  const count = value % unit ? value : value / unit
  const name = (size: number) => (size === DAY ? t.days : size === HOUR ? t.hoursUnit : t.minutes)(count)
  return <Field label={label} hint={hint}>{(props) => (
    <div className="service__amount">
      <NumberBox {...props} value={count} min={Math.ceil(min / unit)} max={Math.floor(max / unit)} onChange={(next) => onChange(next * unit)} />
      <Select aria-label={`${label}: ${t.unit}`} value={unit} onChange={(event) => { const next = Number(event.target.value); setUnit(next); onChange(Math.min(Math.floor(max / next) * next, Math.max(Math.ceil(min / next) * next, count * next))) }}>
        {units.map((size) => <option key={size} value={size}>{name(size)}</option>)}</Select>
    </div>)}</Field>
}

/** A text of the service, drawn like the texts of a flow. */
function Template({ label, value, onChange, error, hint }: { label: string; value: string; onChange: (next: string) => void; error: string | null; hint?: string }) {
  const t = useMessages(M)
  const words = useMessages(FlowText)
  const variables = useMemo(() => [{ path: 'booking.starts_at_text', label: words.vBooking }, { path: 'contact.first_name', label: words.vName }, { path: 'contact.username', label: words.vUsername }], [words])
  const name = useCallback((path: string) => variables.find((item) => item.path === path)?.label ?? path.split('.').pop()!, [variables])
  const shown = value.replace(/\{\{\s*booking\.starts_at_text\s*\}\}/g, t.sampleTime).replace(/\{\{\s*([\w.-]+)\s*\}\}/g, (_, path: string) => `[${name(path)}]`)
  const below = value.trim() ? shown !== value && t.sample(shown) : hint
  return <RichText compact label={label} value={value} onChange={onChange} variables={variables} name={name} invalid={!!error}
    note={error ? <p className="field__error">{error}</p> : below && <p className="field__hint">{below}</p>} />
}
