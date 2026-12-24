/** Addresses of other services that receive events (docs/event-hooks.md). */
import { useEffect, useId, useState } from 'react'
import { BookOpen, Ellipsis, KeyRound, Pencil, Plus, Power, Send, Trash2 } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { Badge, Button, Dialog, Field, IconButton, Input, Menu, Notice, Skeleton, useFeedback } from '../../ui'
import { CopyField } from '../../ui/CopyField'
import { usePolling } from '../../ui/hooks'
import { SOURCE_URL } from './source'
import './eventhooks.css'

const M = messages({
  en: {
    ownerOnly: 'Only the owner of this panel can add or change addresses, because they receive personal data. Ask the owner to do it with their key.',
    none: 'No address has been added yet.', add: 'Add an address', most: 'You have 10 addresses, and this is the limit. Delete one to add another.', guide: 'What the service receives',
    on: 'On', off: 'Off', sends: (list: string) => `Sends: ${list}.`, andData: (list: string) => ` Includes ${list}.`,
    contact_created: 'new contacts', answer_received: 'answers', flow_completed: 'finished flows', link_clicked: 'opened links', payment_paid: 'payments', email: 'the email', phone: 'the phone number', answer: 'the text of answers',
    fresh: 'Nothing has been sent yet.', lastOk: (ago: string) => `The last event was accepted ${ago}.`,
    lastError: (why: string, ago: string) => `The last attempt failed ${ago}: ${why}`, offFailures: 'The address switched itself off, because 20 events in a row were not accepted. Fix the service, send a test and switch the address on again.',
    offGone: 'The address switched itself off, because the service answered that it no longer exists. Enter a new address and switch it on again.',
    waiting: (n: number) => `${n === 1 ? '1 event is' : `${n} events are`} waiting to be sent.`, failed: (n: number) => `${n === 1 ? '1 event was' : `${n} events were`} not accepted in the last days, even after several attempts.`,
    dropped: (n: number) => `${n === 1 ? '1 old event was' : `${n} old events were`} removed, because too many were waiting.`,
    eTimeout: 'the service did not answer within 8 seconds.', eConnect: 'the service could not be reached.', eInternal: 'the address leads into a private network.', eMissing: 'the service has nothing at this address (404).',
    eDenied: (n: number) => `the service refused access (${n}).`, eGone: 'the service says that this address no longer exists (410).', eMoved: (n: number) => `the service sends to another address (${n}). Enter the final one.`,
    eServer: (n: number) => `the service has an error of its own (${n}).`, eStatus: (n: number) => `the service did not accept the event (${n}).`, eOther: 'the event could not be sent.',
    test: 'Send a test', testOk: 'The service has accepted the test', testFailed: (why: string) => `The test did not arrive: ${why}`, testLate: 'There is no answer yet. The result will appear here.',
    turnOn: 'Switch on', turnOff: 'Switch off', offTitle: 'Switch this address off?', offText: 'Events that are waiting now, and those that happen while it is off, will not be sent later.', newSecret: 'New signing secret', actions: (name: string) => `Actions for ${name}`,
    secretTitle: 'Create a new signing secret?', secretText: 'The old secret stops working at once. Until you enter the new one in your service, it will not recognise the events.', secretAction: 'Create a new secret',
    deleteTitle: (name: string) => `Delete the address ${name}?`, deleteText: 'It will receive no more events. What it already has stays there.', deleted: 'The address is deleted',
    editTitle: 'Edit the address', url: 'Address', urlHint: 'Copy it from n8n, Make or your own service. It starts with https://.', badUrl: 'This address does not fit. It must start with https:// and be open to the internet.', innerUrl: 'This address is inside a private network. Enter one that is open to the internet.',
    events: 'What to send', c_contact: 'New contact', c_contactText: 'Somebody wrote for the first time or was added by you.', c_answer: 'Answer to a question', c_answerText: 'A person answered a question in a flow.',
    c_flow: 'Flow finished', c_flowText: 'A person reached the last step of a flow.', c_link: 'Link opened', c_linkText: 'A person opened a link from a message.', c_payment: 'Payment', c_paymentText: 'A person paid for a product through a link from a message.',
    data: 'Personal data', dataText: 'The service always gets the id and the username of the person. Add more only if it needs this data.', d_email: 'Email', d_phone: 'Phone number', d_answer: 'Text of the answer', d_answerText: 'If an answer contains an email or a phone number, its text is sent only when you tick that one as well.',
    readyTitle: 'Copy the secret now', ready: 'With this secret your service can check that an event really came from here. The panel shows it once. If you do not check signatures, you can skip it.', secret: 'Signing secret', done: 'Done',
  },
  ru: {
    ownerOnly: 'Добавлять и менять адреса может только владелец панели, потому что туда уходят личные данные. Попросите его сделать это со своим ключом.',
    none: 'Вы пока не добавили ни одного адреса.', add: 'Добавить адрес', most: 'У вас уже 10 адресов, больше добавить нельзя. Удалите один, чтобы добавить новый.', guide: 'Что получает сервис',
    on: 'Включён', off: 'Выключен', sends: (list: string) => `Отправляем: ${list}.`, andData: (list: string) => ` Вместе с ними передаём ${list}.`,
    contact_created: 'новые контакты', answer_received: 'ответы', flow_completed: 'пройденные сценарии', link_clicked: 'переходы по ссылкам', payment_paid: 'оплаты', email: 'почту', phone: 'телефон', answer: 'текст ответов',
    fresh: 'Пока ничего не отправляли.', lastOk: (ago: string) => `Последнее событие сервис принял ${ago}.`,
    lastError: (why: string, ago: string) => `Последняя попытка не удалась ${ago}: ${why}`, offFailures: 'Адрес выключился сам, потому что сервис не принял 20 событий подряд. Исправьте сервис, отправьте проверку и снова включите адрес.',
    offGone: 'Адрес выключился сам, потому что сервис ответил, что такого адреса больше нет. Укажите новый адрес и снова включите его.',
    waiting: (n: number) => `${n} ${plural(n, 'событие ждёт', 'события ждут', 'событий ждут')} отправки.`, failed: (n: number) => `За последние дни сервис не принял ${n} ${plural(n, 'событие', 'события', 'событий')}, хотя мы пробовали несколько раз.`,
    dropped: (n: number) => `Мы удалили ${n} ${plural(n, 'старое событие', 'старых события', 'старых событий')}, потому что их накопилось слишком много.`,
    eTimeout: 'сервис не ответил за 8 секунд.', eConnect: 'не получилось связаться с сервисом.', eInternal: 'адрес ведёт во внутреннюю сеть.', eMissing: 'по этому адресу у сервиса ничего нет (404).',
    eDenied: (n: number) => `сервис отказал в доступе (${n}).`, eGone: 'сервис ответил, что такого адреса больше нет (410).', eMoved: (n: number) => `сервис отправляет на другой адрес (${n}). Укажите сразу конечный.`,
    eServer: (n: number) => `у самого сервиса произошла ошибка (${n}).`, eStatus: (n: number) => `сервис не принял событие (${n}).`, eOther: 'не получилось отправить событие.',
    test: 'Отправить проверку', testOk: 'Сервис принял проверку', testFailed: (why: string) => `Проверка не дошла: ${why}`, testLate: 'Ответа пока нет. Результат появится здесь.',
    turnOn: 'Включить', turnOff: 'Выключить', offTitle: 'Выключить этот адрес?', offText: 'События, которые сейчас ждут отправки, и те, что случатся за это время, потом не придут.', newSecret: 'Новый секрет для подписи', actions: (name: string) => `Действия с адресом ${name}`,
    secretTitle: 'Создать новый секрет для подписи?', secretText: 'Старый секрет сразу перестанет работать. Пока вы не укажете в своём сервисе новый, сервис не будет узнавать события.', secretAction: 'Создать новый секрет',
    deleteTitle: (name: string) => `Удалить адрес ${name}?`, deleteText: 'События туда больше не придут. То, что сервис уже получил, останется у него.', deleted: 'Адрес удалён',
    editTitle: 'Изменить адрес', url: 'Адрес', urlHint: 'Скопируйте его в n8n, в Make или в своём сервисе. Он начинается с https://.', badUrl: 'Этот адрес не подходит. Он должен начинаться с https:// и открываться из интернета.', innerUrl: 'Этот адрес находится во внутренней сети. Укажите адрес, который открывается из интернета.',
    events: 'Что отправлять', c_contact: 'Новый контакт', c_contactText: 'Человек написал впервые или вы добавили его сами.', c_answer: 'Ответ на вопрос', c_answerText: 'Человек ответил на вопрос в сценарии.',
    c_flow: 'Сценарий пройден', c_flowText: 'Человек дошёл до последнего шага сценария.', c_link: 'Переход по ссылке', c_linkText: 'Человек открыл ссылку из сообщения.', c_payment: 'Оплата', c_paymentText: 'Человек оплатил товар по ссылке из сообщения.',
    data: 'Личные данные', dataText: 'Сервис всегда получает номер контакта и ник человека. Остальное отмечайте, только если эти данные там нужны.', d_email: 'Почта', d_phone: 'Телефон', d_answer: 'Текст ответа', d_answerText: 'Если в ответе есть почта или телефон, мы отправим его текст, только когда вы отметите и их.',
    readyTitle: 'Скопируйте секрет сейчас', ready: 'По этому секрету ваш сервис проверит, что событие пришло действительно отсюда. Панель показывает его один раз. Если вы не проверяете подпись, секрет можно не сохранять.', secret: 'Секрет для подписи', done: 'Готово',
  },
})

type EventName = 'contact.created' | 'answer.received' | 'flow.completed' | 'link.clicked' | 'payment.paid'
type DataField = 'email' | 'phone' | 'answer'
interface HookError { code: string; status: number | null; at: number }
interface HookTest { state: 'waiting' | 'delivered' | 'failed'; error: HookError | null }
interface EventHook {
  id: number; host: string; events: EventName[]; fields: DataField[]; active: boolean
  off_reason: 'failures' | 'gone' | null; created_at: number; last_ok_at: number | null; last_error: HookError | null
  waiting: number; failed: number; dropped: number
}
type Created = EventHook & { url: string; secret: string }

const PATH = '/event-hooks'
const MOST = 10
const EVENTS = [
  { id: 'contact.created', short: 'contact_created', name: 'c_contact', text: 'c_contactText' },
  { id: 'answer.received', short: 'answer_received', name: 'c_answer', text: 'c_answerText' },
  { id: 'flow.completed', short: 'flow_completed', name: 'c_flow', text: 'c_flowText' },
  { id: 'link.clicked', short: 'link_clicked', name: 'c_link', text: 'c_linkText' },
  { id: 'payment.paid', short: 'payment_paid', name: 'c_payment', text: 'c_paymentText' },
] as const
const FIELDS = ['email', 'phone', 'answer'] as const
const toggled = <T,>(list: T[], item: T) => list.includes(item) ? list.filter((other) => other !== item) : [...list, item]

function useWhy() {
  const t = useMessages(M)
  return ({ code, status }: HookError) => {
    if (code === 'https_timeout') return t.eTimeout
    if (code === 'https_address_not_public') return t.eInternal
    if (code === 'https_request_failed' || code === 'https_dns_failure') return t.eConnect
    if (!status) return t.eOther
    if (status === 404) return t.eMissing
    if (status === 410) return t.eGone
    if (status === 401 || status === 403) return t.eDenied(status)
    return status < 400 ? t.eMoved(status) : status >= 500 ? t.eServer(status) : t.eStatus(status)
  }
}

export function EventHooks() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { owner } = useRole()
  const list = useResource('event-hooks', (signal) => call<EventHook[]>(PATH, { signal }))
  const [editing, setEditing] = useState<EventHook | 'new' | null>(null)
  const [secret, setSecret] = useState<string | null>(null)
  usePolling(list.reload, 15_000)

  if (list.error !== undefined && !list.data) return <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{errorText(list.error)}</Notice>
  if (!list.data) return <Skeleton height={96} />
  const full = list.data.length >= MOST
  return <>
    {list.data.length ? <ul className="hooks">{list.data.map((hook) => (
      <Row key={hook.id} hook={hook} reload={list.reload} onEdit={() => setEditing(hook)} onSecret={setSecret} />))}</ul> : <p className="muted">{t.none}</p>}
    {owner && full && <p className="muted">{t.most}</p>}
    {!owner && <p className="muted">{t.ownerOnly}</p>}
    <div className="settings__actions">
      {owner && !full && <Button icon={Plus} onClick={() => setEditing('new')}>{t.add}</Button>}
      <a className="btn btn--secondary" href={`${SOURCE_URL}/blob/main/docs/event-hooks.md`} target="_blank" rel="noreferrer"><BookOpen size={17} aria-hidden />{t.guide}</a>
    </div>
    {editing && <Editor hook={editing === 'new' ? null : editing} onClose={() => setEditing(null)}
      onSaved={(created) => { setEditing(null); setSecret(created?.secret ?? null); list.reload() }} />}
    {/* Only the button closes this one: a stray click outside must not lose the secret. */}
    <Dialog open={secret !== null} onClose={() => {}} title={t.readyTitle} footer={<Button variant="primary" onClick={() => setSecret(null)}>{t.done}</Button>}>
      <CopyField label={t.secret} value={secret ?? ''} /><p className="muted hooks__secret">{t.ready}</p>
    </Dialog>
  </>
}

function Row({ hook, reload, onEdit, onSecret }: { hook: EventHook; reload: () => void; onEdit: () => void; onSecret: (secret: string) => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const format = useFormat()
  const errorText = useErrorText()
  const why = useWhy()
  const { canEdit, owner } = useRole()
  const { toast, confirm } = useFeedback()
  const [testing, setTesting] = useState(false)
  const item = `${PATH}/${hook.id}`
  const name = `${hook.host} #${hook.id}`          // two addresses of one service have the same host

  const run = async (work: () => Promise<unknown>) => { try { await work() } catch (error) { toast(errorText(error), 'danger') } reload() }
  const test = async () => {
    setTesting(true)
    await run(async () => {
      const { id } = await request<{ id: string }>('POST', `${item}/test`)
      for (let turn = 0; turn < 14; turn++) {
        await new Promise((done) => window.setTimeout(done, 1000))
        const { state, error } = await call<HookTest>(`${item}/test/${id}`)
        if (state === 'delivered') return toast(t.testOk)
        if (state === 'failed' && error) return toast(t.testFailed(why(error)), 'danger')
      }
      toast(t.testLate)
    })
    setTesting(false)
  }
  const turn = async () => {
    if (hook.active && !await confirm({ title: t.offTitle, text: t.offText, action: t.turnOff })) return
    await run(() => request('PATCH', item, { body: { active: !hook.active } }))
  }
  const rotate = async () => {
    if (!await confirm({ title: t.secretTitle, text: t.secretText, action: t.secretAction })) return
    await run(async () => onSecret((await request<{ secret: string }>('POST', `${item}/rotate-secret`)).secret))
  }
  const remove = async () => {
    if (!await confirm({ title: t.deleteTitle(name), text: t.deleteText, action: common.delete, danger: true })) return
    await run(async () => { await request('DELETE', item); toast(t.deleted) })
  }
  const sends = EVENTS.filter(({ id }) => hook.events.includes(id)).map(({ short }) => t[short]).join(', ')
  const data = FIELDS.filter((id) => hook.fields.includes(id)).map((id) => t[id]).join(', ')
  return (
    <li className="hook">
      <div className="hook__head"><strong className="truncate" title={hook.host}>{hook.host}</strong><span className="hook__id">#{hook.id}</span><Badge tone={hook.active ? 'ok' : hook.off_reason ? 'danger' : undefined}>{hook.active ? t.on : t.off}</Badge></div>
      <p className="hook__line">{t.sends(sends)}{data && t.andData(data)}</p>
      {hook.off_reason && <Notice tone="danger">{hook.off_reason === 'gone' ? t.offGone : t.offFailures}</Notice>}
      {hook.last_error && <p className="hook__line" data-bad>{t.lastError(why(hook.last_error), format.ago(hook.last_error.at))}</p>}
      {(hook.last_ok_at !== null || !hook.last_error) && <p className="hook__line">{hook.last_ok_at === null ? t.fresh : t.lastOk(format.ago(hook.last_ok_at))}</p>}
      {hook.waiting > 0 && <p className="hook__line">{t.waiting(hook.waiting)}</p>}
      {hook.failed > 0 && <p className="hook__line">{t.failed(hook.failed)}</p>}
      {hook.dropped > 0 && <p className="hook__line">{t.dropped(hook.dropped)}</p>}
      {canEdit && <div className="hook__actions">
        <Button size="s" icon={Send} busy={testing} onClick={() => void test()}>{t.test}</Button>
        {owner && <Button size="s" icon={Pencil} variant="ghost" onClick={onEdit}>{common.edit}</Button>}
        {owner && <Menu trigger={(props) => <IconButton {...props} size="s" icon={Ellipsis} label={t.actions(name)} />} items={[
          { label: hook.active ? t.turnOff : t.turnOn, icon: Power, onSelect: () => void turn() },
          { label: t.newSecret, icon: KeyRound, onSelect: () => void rotate() },
          { label: common.delete, icon: Trash2, danger: true, onSelect: () => void remove() },
        ]} />}
      </div>}
    </li>
  )
}

function Editor({ hook, onClose, onSaved }: { hook: EventHook | null; onClose: () => void; onSaved: (created?: Created) => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const formId = useId()
  // The list hides the address: it may contain a key. Only this form asks for the whole one.
  const whole = useResource(hook ? `event-hook:${hook.id}` : null, (signal) => call<EventHook & { url: string }>(`${PATH}/${hook!.id}`, { signal }))
  const [url, setUrl] = useState('')
  const [events, setEvents] = useState<EventName[]>(hook?.events ?? ['contact.created', 'answer.received', 'flow.completed'])
  const [fields, setFields] = useState<DataField[]>(hook?.fields ?? [])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const loaded = whole.data?.url
  useEffect(() => { if (loaded) setUrl(loaded) }, [loaded])

  const code = error instanceof ApiError ? error.code : ''
  const urlError = code === 'internal_url' ? t.innerUrl : code === 'invalid_url' ? t.badUrl : null
  const problem = error && !urlError ? errorText(error) : whole.error ? errorText(whole.error) : null
  const ready = !!url.trim() && events.length > 0 && (!hook || !!whole.data)
  const save = async () => {
    setBusy(true)
    setError(null)
    const body = { url: url.trim(), events, fields }
    try {
      if (hook) { await request('PATCH', `${PATH}/${hook.id}`, { body }); onSaved() } else onSaved(await request<Created>('POST', PATH, { body }))
    } catch (failure) { setError(failure); setBusy(false) }
  }
  return (
    <Dialog open onClose={onClose} title={hook ? t.editTitle : t.add} footer={<>
      <Button variant="ghost" onClick={onClose}>{common.cancel}</Button>
      <Button variant="primary" type="submit" form={formId} busy={busy} disabled={!ready}>{hook ? common.save : common.add}</Button></>}>
      <form id={formId} className="new-key" noValidate onSubmit={(event) => { event.preventDefault(); if (ready && !busy) void save() }}>
        {problem && <Notice tone="danger">{problem}</Notice>}
        <Field label={t.url} hint={t.urlHint} error={urlError}>{(props) => <Input {...props} type="url" inputMode="url" autoComplete="off" spellCheck={false} maxLength={2048}
          disabled={!!hook && !whole.data} value={url} placeholder="https://" onChange={(event) => { setUrl(event.target.value); setError(null) }} />}</Field>
        <fieldset><legend className="field__label">{t.events}</legend>
          {EVENTS.map(({ id, name, text }) => (
            <label key={id} className="hook__choice"><input type="checkbox" className="check" checked={events.includes(id)} onChange={() => setEvents(toggled(events, id))} /><span>{t[name]}<small>{t[text]}</small></span></label>))}
        </fieldset>
        <fieldset><legend className="field__label">{t.data}</legend><p className="hook__line">{t.dataText}</p>
          {FIELDS.map((id) => (
            <label key={id} className="hook__choice"><input type="checkbox" className="check" checked={fields.includes(id)} onChange={() => setFields(toggled(fields, id))} /><span>{t[`d_${id}`]}{id === 'answer' && <small>{t.d_answerText}</small>}</span></label>))}
        </fieldset>
      </form>
    </Dialog>
  )
}
