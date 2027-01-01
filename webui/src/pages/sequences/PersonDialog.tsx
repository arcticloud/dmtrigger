/** Pick a person, see whether the sequence would reach them and when, then put them in or take them out. */
import { useState } from 'react'
import { ArrowLeft, Search } from 'lucide-react'
import { call } from '../../client'
import { messages, useCommon, useFormat, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useDebounced, useErrorText, useResource } from '../../lib/data'
import type { Contact, Sequence } from '../../types'
import { Avatar, Button, Dialog, Empty, Input, Notice, Skeleton, useFeedback } from '../../ui'
import { useLast } from '../../ui/hooks'
import { check, join, lastPass, leave } from './model'

const M = messages({
  en: {
    title: 'Try it on a person', search: 'Name or username', none: 'Nobody found', noneText: 'People appear here after they write to you or comment.', noName: 'No name',
    yes: 'This person will get the messages', yesText: 'If they join now, the messages arrive at these times:',
    no: 'This person will not get anything now', off: 'The sequence is switched off.', out: 'They asked not to write to them.',
    old: 'They last wrote or tapped a button more than 24 hours ago. Instagram allows messages only within 24 hours.', paused: 'The bot is paused in this conversation because you answer it yourself.',
    late: 'only if they write or tap a button before that', add: 'Add to the sequence', drop: 'Take out', someoneElse: 'Someone else', dirty: 'This checks the saved version. Your last changes are not in it yet.',
    added: (name: string, at: string) => `${name} is in. The first message goes out ${at}.`, dropped: (name: string) => `${name} will not get further messages`, notIn: (name: string) => `${name} is not in this sequence`,
    failed: (at: string) => `Last time this person did not get all the messages. They joined on ${at}.`,
    window_closed: 'More than 24 hours had passed since they last wrote or tapped a button, and Instagram did not allow another message.', rejected: 'Instagram refused to deliver a message to them.',
    unconfirmed: 'Instagram did not say whether a message arrived. The bot did not send it again, so that they would not get it twice.', not_connected: 'Instagram no longer accepted the access of your account. Check the connection in Settings.',
    opted_out: 'They asked not to write to them, or their contact was deleted.', sequence_off: 'The sequence was switched off or deleted while they were in it.', mailings_not_allowed: 'Instagram allows sequences only under a contract, and it was not confirmed on the server at that time.', not_sent: 'A message could not be sent from the server.',
  },
  ru: {
    title: 'Проверка на человеке', search: 'Имя или ник', none: 'Никого не нашлось', noneText: 'Люди появляются здесь, когда пишут вам или оставляют комментарий.', noName: 'Без имени',
    yes: 'Этот человек получит сообщения', yesText: 'Если добавить его сейчас, сообщения придут в такое время:',
    no: 'Сейчас этот человек ничего не получит', off: 'Цепочка выключена.', out: 'Он попросил ему не писать.',
    old: 'Он писал или нажимал на кнопку больше 24 часов назад, а Instagram разрешает писать только в течение 24 часов.', paused: 'В этом диалоге бот на паузе, потому что вы отвечаете сами.',
    late: 'только если он до этого напишет или нажмёт на кнопку', add: 'Добавить в цепочку', drop: 'Убрать из цепочки', someoneElse: 'Другой человек', dirty: 'Проверяется сохранённая версия. Последних изменений в ней ещё нет.',
    added: (name: string, at: string) => `${name} теперь в цепочке. Первое сообщение уйдёт ${at}.`, dropped: (name: string) => `Больше сообщений из цепочки не будет: ${name}`, notIn: (name: string) => `В этой цепочке нет такого человека: ${name}`,
    failed: (at: string) => `В прошлый раз человек получил не все сообщения. В цепочку он попал ${at}.`,
    window_closed: 'С его последнего сообщения или нажатия на кнопку прошло больше 24 часов, и Instagram не разрешил писать дальше.', rejected: 'Instagram отказался доставить ему сообщение.',
    unconfirmed: 'Instagram не ответил, дошло ли сообщение. Бот не стал отправлять его снова, чтобы оно не пришло дважды.', not_connected: 'Instagram перестал принимать доступ вашего аккаунта. Проверьте подключение в настройках.',
    opted_out: 'Он попросил ему не писать, или его контакт удалили.', sequence_off: 'Цепочку выключили или удалили, пока он её проходил.', mailings_not_allowed: 'Instagram разрешает цепочки только по договору, а на сервере он тогда не был отмечен.', not_sent: 'Серверу не удалось отправить сообщение.',
  },
})

export function PersonDialog({ open, onClose, sequence, dirty }: { open: boolean; onClose: () => void; sequence: Sequence; dirty: boolean }) {
  const t = useMessages(M)
  const [person, setPerson] = useState<Contact | null>(null)
  const close = () => { setPerson(null); onClose() }
  return (
    <Dialog open={open} onClose={close} title={t.title}>
      {dirty && <Notice>{t.dirty}</Notice>}
      {person ? <Verdict key={person.id} person={person} sequence={sequence} onBack={() => setPerson(null)} onDone={close} /> : <Picker onPick={setPerson} />}
    </Dialog>
  )
}

export function useNameOf() {
  const t = useMessages(M)
  return (person: Pick<Contact, 'first_name' | 'username'>) => person.first_name || (person.username ? `@${person.username}` : t.noName)
}

export function Picker({ onPick }: { onPick: (person: Contact) => void }) {
  const t = useMessages(M)
  const errorText = useErrorText()
  const nameOf = useNameOf()
  const [query, setQuery] = useState('')
  const q = useDebounced(query.trim())
  const found = useResource(`people:${q}`, (signal) => call<Contact[]>('/contacts', { query: { limit: 30, q: q || null }, signal }))
  const people = useLast(found.data)
  return <>
    <Input icon={Search} autoFocus type="search" aria-label={t.search} placeholder={t.search} value={query} onChange={(event) => setQuery(event.target.value)} />
    <div className="people">
      {found.error !== undefined ? <Notice tone="danger">{errorText(found.error)}</Notice>
        : !people ? [0, 1, 2, 3].map((row) => <Skeleton key={row} height={46} />)
          : people.length === 0 ? <Empty icon={Search} title={t.none} text={t.noneText} />
            : people.map((person) => (
              <button key={person.id} type="button" className="person people__item" onClick={() => onPick(person)}>
                <Avatar name={nameOf(person)} face={{ person: person.id }} /><span className="truncate"><span className="person__name">{nameOf(person)}</span>{person.first_name && person.username && <span className="muted"> @{person.username}</span>}</span>
              </button>
            ))}
    </div>
  </>
}

function Verdict({ person, sequence, onBack, onDone }: { person: Contact; sequence: Sequence; onBack: () => void; onDone: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const format = useFormat()
  const errorText = useErrorText()
  const name = useNameOf()(person)
  const { toast } = useFeedback()
  const [busy, setBusy] = useState<'add' | 'drop' | null>(null)
  const verdict = useResource('verdict', (signal) => check(sequence.key, person.id, signal))
  // Only an addition to the answer above: when it does not load, the dialog works without it.
  const last = useResource('last-pass', (signal) => lastPass(sequence.key, person.id, signal)).data
  const now = Date.now() / 1000
  const { window_hours } = useChannel()
  const closes = window_hours ? (person.last_user_action_at ?? 0) + window_hours * 3600 : Infinity
  const reason = sequence.active === false ? t.off : person.optin === 'out' ? t.out : closes <= now ? t.old : t.paused
  const act = async (kind: 'add' | 'drop') => {
    setBusy(kind)
    try {
      if (kind === 'add') { const { next_due_at: at } = await join(sequence.key, person.id); toast(t.added(name, format.dateTime(at ?? now))) }
      else toast((await leave(sequence.key, person.id)).deleted ? t.dropped(name) : t.notIn(name))
      onDone()
    } catch (error) { toast(errorText(error), 'danger') }
    setBusy(null)
  }
  let at = now
  return <>
    <div className="verdict__who"><div className="person"><Avatar name={name} size={40} face={{ person: person.id }} /><span className="person__name">{name}</span></div>
      <Button size="s" variant="ghost" icon={ArrowLeft} onClick={onBack}>{t.someoneElse}</Button></div>
    {verdict.error !== undefined ? <Notice tone="danger" action={<Button size="s" onClick={verdict.reload}>{common.retry}</Button>}>{errorText(verdict.error)}</Notice>
      : !verdict.data ? <Skeleton height={120} />
        : verdict.data.eligible ? (
          <div><h3 className="verdict__title">{t.yes}</h3><p className="muted">{t.yesText}</p>
            <ol className="verdict">{verdict.data.steps.map((step, index) => {
              at += step.delay_s
              return <li key={index}><span className="num">{format.dateTime(at)}</span><span><span className="truncate">{step.message.text}</span>{at >= closes && <small>{t.late}</small>}</span></li>
            })}</ol></div>
        ) : <Notice tone="warn"><strong>{t.no}</strong><p>{reason}</p></Notice>}
    {last?.state === 'failed' && last.reason && <Notice><strong>{t.failed(format.dateTime(last.created_at))}</strong><p className="muted">{t[last.reason]}</p></Notice>}
    <div className="verdict__actions">
      <Button variant="primary" busy={busy === 'add'} disabled={!verdict.data?.eligible} onClick={() => void act('add')}>{t.add}</Button>
      <Button variant="ghost" busy={busy === 'drop'} onClick={() => void act('drop')}>{t.drop}</Button>
    </div>
  </>
}
