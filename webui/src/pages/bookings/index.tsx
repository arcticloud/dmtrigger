import { useMemo, useState } from 'react'
import { Ban, BellOff, BellRing, CalendarCheck, CalendarOff, Check, Plus, Settings, UserRound, X } from 'lucide-react'
import { messages, useCommon, useLang, useMessages } from '../../i18n'
import { useRole } from '../../lib/role'
import { useErrorText, useResource } from '../../lib/data'
import { useLive } from '../../lib/live'
import { href } from '../../lib/router'
import type { Booking, BookingNotice, BookingService } from '../../types'
import { Avatar, Badge, Button, Empty, IconButton, Notice, PageHead, Segmented, Select, Skeleton, useFeedback } from '../../ui'
import { usePolling } from '../../ui/hooks'
import { useDuration } from '../sequences/model'
import { useNameOf } from '../sequences/PersonDialog'
import { BlockDialog, VisitDialog } from './dialogs'
import { countWaiting, DAY, dayOf, decide, LATEST, loadBookings, PAGE, shortDay, timeAt, useServices, zoneName } from './model'
import './bookings.css'

const M = messages({
  en: {
    title: 'Bookings', hint: 'Who comes and when. People choose the time themselves in the conversation.', services: 'Services and hours', block: 'Close a time', add: 'Add a booking',
    ahead: 'Ahead', waiting: 'To confirm', past: 'Past', cancelled: 'Cancelled', filter: 'Which bookings to show', service: 'Service', allServices: 'All services',
    zone: (zone: string) => `Times are shown for ${zone}.`, today: 'Today', tomorrow: 'Tomorrow', yesterday: 'Yesterday',
    noServices: 'Let people book a time', noServicesText: 'Say what people can book and when you are free. The bot will offer the free times in the conversation, and nobody gets a time that is already taken.', addService: 'Add a service',
    noAhead: 'Nobody has booked yet', noAheadText: 'Add the step “Booking” to a flow, and people will choose a free time there.', noWaiting: 'Nothing is waiting for you', noWaitingText: 'Bookings appear here when you confirm them yourself.',
    noPast: 'There have been no visits yet', noCancelled: 'Nothing has been cancelled yet', openFlows: 'Open flows', earlier: 'Show earlier ones', later: 'Show later ones',
    pending: 'To confirm', confirmed: 'Confirmed', isCancelled: 'Cancelled', done: 'Over', blocked: 'Closed time', nobody: 'The person was deleted', until: (at: string) => `until ${at}`, from: (at: string) => `since ${at}`,
    confirm: 'Confirm', cancel: 'Cancel the booking', open: 'Open this time again',
    cancelTitle: (name: string) => `Cancel the booking of ${name}?`, cancelTold: 'The person will get your text about the cancellation. If Instagram does not allow writing to them now, you will see it here.', cancelSilent: 'The person will not hear about it, because this service has no text for a cancellation. You can write one in the settings.', cancelNobody: 'The time will be free again.',
    cancelAction: 'Cancel the booking', keep: 'Keep it', openTitle: 'Open this time again?', openText: 'People will be able to book it.', openAction: 'Open the time', opened: 'The time is open again',
    confirmedToast: 'The booking is confirmed', cancelledToast: 'The booking is cancelled', told: 'The person will get your message.',
    window_closed: (name: string) => `The bot could not tell ${name} about it. More than 24 hours have passed since they last wrote, and Instagram does not allow a message now. Reach them in another way.`,
    stopped: (name: string) => `The bot did not tell ${name} about it, because they asked not to write to them.`, no_text: 'The person got no message, because this service has no text for it.', not_sendable: 'The person got no message, because your text is empty or too long once the details are filled in. Correct it in the settings of the service.', dismiss: 'Hide this message',
    planned: (before: string, at: string) => `Reminder ${before} before, on ${at}`, sent: (before: string) => `The reminder ${before} before has been sent`, unconfirmed: (before: string) => `It is not known whether the reminder ${before} before arrived`, not_sent: (before: string) => `The reminder ${before} before was not sent`, badText: (before: string) => `The reminder ${before} before will not be sent: its text is empty or too long once the details of the person are filled in`,
    willClose: (before: string) => `The reminder ${before} before will not be sent`, whyClose: 'By then more than 24 hours will have passed since the person last wrote, and Instagram does not allow a message. If they write again before that, the reminder will go out.', didClose: (before: string) => `The reminder ${before} before was not sent: more than 24 hours had passed since the person last wrote.`,
  },
  ru: {
    title: 'Записи', hint: 'Кто и когда к вам придёт. Время люди выбирают сами, прямо в переписке.', services: 'Услуги и часы', block: 'Закрыть время', add: 'Записать человека',
    ahead: 'Впереди', waiting: 'Ждут решения', past: 'Прошедшие', cancelled: 'Отменённые', filter: 'Какие записи показать', service: 'Услуга', allServices: 'Все услуги',
    zone: (zone: string) => `Время указано для часового пояса ${zone}.`, today: 'Сегодня', tomorrow: 'Завтра', yesterday: 'Вчера',
    noServices: 'Пусть люди записываются сами', noServicesText: 'Укажите, на что можно записаться и когда вы свободны. Бот предложит свободное время в переписке, и никто не займёт время, которое уже занято.', addService: 'Добавить услугу',
    noAhead: 'Пока никто не записался', noAheadText: 'Добавьте в сценарий шаг «Запись на время», и люди смогут выбирать там свободное время.', noWaiting: 'Решать пока нечего', noWaitingText: 'Записи появляются здесь, если вы подтверждаете их сами.',
    noPast: 'Пока ещё никто не приходил', noCancelled: 'Пока никто ничего не отменял', openFlows: 'Открыть сценарии', earlier: 'Показать более ранние', later: 'Показать более поздние',
    pending: 'Ждёт решения', confirmed: 'Подтверждена', isCancelled: 'Отменена', done: 'Прошла', blocked: 'Закрытое время', nobody: 'Человек удалён', until: (at: string) => `до ${at}`, from: (at: string) => `с ${at}`,
    confirm: 'Подтвердить', cancel: 'Отменить запись', open: 'Снова открыть это время',
    cancelTitle: (name: string) => `Отменить запись: ${name}?`, cancelTold: 'Человек получит ваш текст об отмене. Если Instagram сейчас не разрешает ему писать, вы увидите это здесь.', cancelSilent: 'Человек об этом не узнает, потому что у услуги нет текста об отмене. Его можно написать в настройках.', cancelNobody: 'Это время снова станет свободным.',
    cancelAction: 'Отменить запись', keep: 'Не отменять', openTitle: 'Снова открыть это время?', openText: 'На него опять можно будет записаться.', openAction: 'Открыть время', opened: 'Это время снова открыто',
    confirmedToast: 'Запись подтверждена', cancelledToast: 'Запись отменена', told: 'Человек получит ваше сообщение.',
    window_closed: (name: string) => `Бот не смог сообщить об этом человеку: ${name}. С его последнего сообщения прошло больше 24 часов, и Instagram сейчас не разрешает ему писать. Свяжитесь с ним другим способом.`,
    stopped: (name: string) => `Бот не сообщил об этом человеку: ${name}. Он просил ему не писать.`, no_text: 'Человек не получил сообщения, потому что у услуги нет для этого текста.', not_sendable: 'Человек не получил сообщения, потому что с его данными ваш текст получился пустым или слишком длинным. Поправьте текст в настройках услуги.', dismiss: 'Скрыть это сообщение',
    planned: (before: string, at: string) => `Напоминание за ${before} до визита, ${at}`, sent: (before: string) => `Напоминание за ${before} отправлено`, unconfirmed: (before: string) => `Неизвестно, дошло ли напоминание за ${before}`, not_sent: (before: string) => `Напоминание за ${before} не отправлено`, badText: (before: string) => `Напоминание за ${before} не уйдёт: с данными человека его текст получился пустым или слишком длинным`,
    willClose: (before: string) => `Напоминание за ${before} не уйдёт`, whyClose: 'К тому времени с последнего сообщения человека пройдёт больше 24 часов, и Instagram не разрешит ему писать. Если человек до этого напишет сам, напоминание придёт.', didClose: (before: string) => `Напоминание за ${before} не отправлено: с последнего сообщения человека прошло больше 24 часов.`,
  },
})

type View = 'ahead' | 'waiting' | 'past' | 'cancelled'
const TONE = { pending: 'warn', confirmed: 'ok', done: undefined, cancelled: undefined } as const
const STATES = { ahead: 'pending,confirmed', waiting: 'pending', past: 'pending,confirmed,done', cancelled: 'cancelled' } as const

export default function BookingsPage() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const services = useServices()
  const failed = services.error !== undefined && !services.data
  return (
    <div className="page">
      {services.data?.length || services.history ? <Schedule services={services.data ?? []} /> : <>
        <PageHead title={t.title} hint={t.hint} />
        {failed ? <Notice tone="danger" action={<Button size="s" onClick={services.reload}>{common.retry}</Button>}>{errorText(services.error)}</Notice>
          : !services.data ? <Waiting />
            : <NoServices />}
      </>}
    </div>
  )
}

function NoServices() {
  const t = useMessages(M)
  const { canEdit } = useRole()
  return <div className="panel"><Empty icon={CalendarCheck} title={t.noServices} text={canEdit ? t.noServicesText : undefined}>{canEdit && <a className="btn btn--primary" href={href('settings', 'bookings', 'new')}><Plus size={17} aria-hidden />{t.addService}</a>}</Empty></div>
}

const Waiting = () => <div className="panel visits">{[0, 1, 2].map((row) => <div className="visit" key={row}><Skeleton height={42} /></div>)}</div>

function Schedule({ services }: { services: BookingService[] }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { lang } = useLang()
  const { canAnswer, canEdit } = useRole()
  const [view, setView] = useState<View>(services.length ? 'ahead' : 'past')
  const [count, setCount] = useState(PAGE)
  const [service, setService] = useState('')
  const [dialog, setDialog] = useState<'block' | 'visit' | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  const chosen = services.some(({ id }) => id === service) ? service : ''
  const historic = view === 'past' || view === 'cancelled'
  const list = useResource(`bookings:${view}:${chosen}`, (signal) => {
    const now = Math.floor(Date.now() / 1000)
    return loadBookings({ from: historic ? 0 : now, to: view === 'past' ? now : LATEST, state: STATES[view], ...(chosen && { service: chosen }), ...(historic && { order: 'desc' }) }, count, signal)
  })
  const waiting = useResource('bookings-waiting', countWaiting)
  const refresh = () => { list.reload(); waiting.reload() }
  usePolling(refresh, 30_000)
  useLive(refresh)

  const days = useMemo(() => {
    const now = Date.now() / 1000
    const rows = (list.data?.rows ?? []).filter((row) => view !== 'past' || row.ends_at <= now)
    const groups = new Map<string, Booking[]>()
    for (const row of rows) {
      // Something that has begun on an earlier day and still goes on belongs to today.
      const day = dayOf(view === 'ahead' ? Math.max(row.starts_at, now) : row.starts_at, row.timezone)
      groups.set(day, [...groups.get(day) ?? [], row])
    }
    return [...groups]
  }, [list.data, view])
  const zones = [...new Set([...services.filter(({ id }) => !chosen || id === chosen).flatMap(({ timezone }) => timezone ?? []), ...(list.data?.rows ?? []).map(({ timezone }) => timezone)])]
  const dayTitle = (day: string) => {
    const shift = Math.round((Date.parse(day) - Date.parse(dayOf(Date.now() / 1000, zones[0] ?? 'UTC'))) / 86_400_000)
    const date = new Date(`${day}T12:00:00Z`).toLocaleDateString(lang, { timeZone: 'UTC', weekday: 'long', day: 'numeric', month: 'long', ...(!day.startsWith(`${new Date().getFullYear()}-`) && Math.abs(shift) > 180 && { year: 'numeric' }) })
    const near = shift === 0 ? t.today : shift === 1 ? t.tomorrow : shift === -1 ? t.yesterday : null
    return near ? `${near}, ${date}` : `${date[0].toUpperCase()}${date.slice(1)}`
  }
  const empty = view === 'ahead' ? [t.noAhead, t.noAheadText] : view === 'waiting' ? [t.noWaiting, t.noWaitingText] : [view === 'past' ? t.noPast : t.noCancelled]
  return <>
    <PageHead title={t.title} hint={t.hint}>
      {canAnswer && services.length > 0 && <><Button icon={CalendarOff} onClick={() => setDialog('block')}>{t.block}</Button>
        <Button variant="primary" icon={Plus} onClick={() => setDialog('visit')}>{t.add}</Button></>}
    </PageHead>
    <div className="visits-bar">
      <div className="visits-bar__views"><Segmented<View> label={t.filter} value={view} onChange={(next) => { setView(next); setCount(PAGE) }} options={[
        { value: 'ahead', label: t.ahead }, { value: 'waiting', label: <>{t.waiting}{!!waiting.data && <span className="visits-bar__count num">{waiting.data}</span>}</> }, { value: 'past', label: t.past }, { value: 'cancelled', label: t.cancelled }]} /></div>
      {services.length > 1 && <Select aria-label={t.service} value={chosen} onChange={(event) => { setService(event.target.value); setCount(PAGE) }}><option value="">{t.allServices}</option>{services.map(({ id, title }) => <option key={id} value={id}>{title}</option>)}</Select>}
      {canEdit && <a className="btn btn--ghost visits-bar__settings" href={href('settings', 'bookings')}><Settings size={16} aria-hidden />{t.services}</a>}
    </div>
    {said && <div className="visits-said"><Notice tone="warn" action={<IconButton size="s" label={t.dismiss} icon={X} onClick={() => setSaid(null)} />}>{said}</Notice></div>}
    {list.error !== undefined && <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{errorText(list.error)}</Notice>}
    {!list.data ? list.error === undefined && <Waiting />
      : !days.length ? view === 'ahead' && !services.length ? <NoServices /> : <div className="panel"><Empty icon={CalendarCheck} title={empty[0]} text={empty[1]}>{view === 'ahead' && !chosen && <a className="btn btn--secondary" href={href('flows')}>{t.openFlows}</a>}</Empty></div>
        : days.map(([day, rows]) => (
          <section className="visits-day" key={day} data-day={day}>
            <h2>{dayTitle(day)}</h2>
            <ul className="panel visits">{rows.map((row) => <li key={row.id}><Row row={row} day={day} services={services} zone={zones.length > 1} onDone={(text) => { setSaid(text); refresh() }} /></li>)}</ul>
          </section>))}
    <footer className="visits-foot">
      {list.data?.more && <Button onClick={() => { setCount(count + PAGE); list.reload() }} busy={list.loading}>{historic ? t.earlier : t.later}</Button>}
      {zones.length === 1 && days.length > 0 && <p className="field__hint">{t.zone(zoneName(zones[0]))}</p>}
    </footer>
    {services.length > 0 && <><BlockDialog open={dialog === 'block'} onClose={() => setDialog(null)} services={services} chosen={chosen} onDone={refresh} />
    <VisitDialog open={dialog === 'visit'} onClose={() => setDialog(null)} services={services} chosen={chosen} onDone={refresh} /></>}
  </>
}

function Row({ row, day, services, zone, onDone }: { row: Booking; day: string; services: BookingService[]; zone: boolean; onDone: (said: string | null) => void }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const errorText = useErrorText()
  const nameOf = useNameOf()
  const { canAnswer } = useRole()
  const { toast, confirm } = useFeedback()
  const [busy, setBusy] = useState<'confirm' | 'cancel' | null>(null)
  const { contact, timezone, state } = row
  const block = row.kind === 'block'
  const name = contact ? nameOf(contact) : block ? t.blocked : t.nobody
  const time = (at: number) => timeAt(at, timezone, lang)
  const [first, last] = [dayOf(row.starts_at, timezone), dayOf(row.ends_at, timezone)]
  const over = row.ends_at * 1000 <= Date.now()

  const act = async (what: 'confirm' | 'cancel') => {
    if (what === 'cancel') {
      const told = services.find(({ id }) => id === row.service)?.cancelled_text
      const yes = await confirm(block ? { title: t.openTitle, text: t.openText, action: t.openAction }
        : { title: t.cancelTitle(name), text: !contact ? t.cancelNobody : told ? t.cancelTold : t.cancelSilent, action: t.cancelAction, keep: t.keep, danger: true })
      if (!yes) return
    }
    setBusy(what)
    try {
      const { notice } = await decide(row.id, what)
      const done = block ? t.opened : what === 'confirm' ? t.confirmedToast : t.cancelledToast
      toast(notice === 'queued' ? `${done}. ${t.told}` : done)
      const quiet: Record<BookingNotice, string | null> = { queued: null, nobody: null, no_text: what === 'confirm' ? t.no_text : null, window_closed: t.window_closed(name), stopped: t.stopped(name), not_sendable: t.not_sendable }
      onDone(quiet[notice])
    } catch (error) { toast(errorText(error), 'danger'); onDone(null) }
    setBusy(null)
  }
  return (
    <article className="visit" data-kind={row.kind} data-off={state === 'cancelled' || undefined}>
      <div className="visit__time num">
        <strong>{first === day ? time(row.starts_at) : t.from(shortDay(row.starts_at, timezone, lang))}</strong>
        <span>{first === last || row.ends_at - row.starts_at < DAY && time(row.ends_at) === time(0) ? `– ${time(row.ends_at)}` : t.until(`${shortDay(row.ends_at, timezone, lang)}, ${time(row.ends_at)}`)}</span>
      </div>
      <div className="visit__who">
        {!contact ? <span className="visit__sign" aria-hidden>{block ? <Ban size={17} /> : <UserRound size={17} />}</span> : <Avatar name={name} face={{ person: contact.id }} />}
        <div>
          {contact ? <a className="visit__name truncate" href={href('contacts', contact.id)}>{name}</a> : <span className="visit__name truncate">{name}</span>}
          <span className="visit__what">{row.title}{zone && <span className="faint">, {zoneName(timezone)}</span>}</span>
          {row.note && <span className="visit__note">{row.note}</span>}
        </div>
      </div>
      {row.reminders.length > 0 && <ul className="visit__reminders">{row.reminders.map((item) => <Reminder key={item.minutes} item={item} timezone={timezone} />)}
        {row.reminders.some(willClose) && <li className="visit__why">{t.whyClose}</li>}</ul>}
      <div className="visit__state">{(!block || state === 'cancelled') && <Badge tone={TONE[state]}>{state === 'cancelled' ? t.isCancelled : t[state]}</Badge>}</div>
      {canAnswer && !over && state !== 'cancelled' && <div className="visit__acts">
        {!over && state === 'pending' && <Button size="s" variant="primary" icon={Check} busy={busy === 'confirm'} disabled={busy !== null} onClick={() => void act('confirm')}>{t.confirm}</Button>}
        {!over && (state === 'pending' || state === 'confirmed') && <Button size="s" variant="ghost" icon={X} className="visit__drop" title={block ? t.open : t.cancel} disabled={busy !== null} onClick={() => void act('cancel')}><span>{block ? t.open : t.cancel}</span></Button>}
      </div>}
    </article>
  )
}

const willClose = ({ state, at }: Booking['reminders'][number]) => state === 'window_closed' && at * 1000 > Date.now()

function Reminder({ item, timezone }: { item: Booking['reminders'][number]; timezone: string }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const { duration } = useDuration()
  const before = duration(item.minutes * 60)
  const closed = item.state === 'window_closed'
  const text = item.state === 'planned' ? t.planned(before, `${shortDay(item.at, timezone, lang)}, ${timeAt(item.at, timezone, lang)}`)
    : closed ? (willClose(item) ? t.willClose(before) : t.didClose(before)) : item.state === 'not_sendable' ? t.badText(before) : t[item.state](before)
  const off = closed || item.state === 'not_sent' || item.state === 'not_sendable'
  const Icon = off ? BellOff : BellRing
  return <li data-off={off || undefined}><Icon size={14} aria-hidden /><span>{text}</span></li>
}
