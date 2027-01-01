/** Adding an account to the profile, and who else may open one. */
import { Fragment, useEffect, useState, type FormEvent } from 'react'
import { X } from 'lucide-react'
import { messages, useCommon, useMessages } from '../i18n'
import { useResource } from '../lib/data'
import { BASE } from '../lib/base'
import { usernameIn } from '../lib/names'
import { Button, Dialog, Field, IconButton, Input, Notice, Segmented, Select, Skeleton, useFeedback } from '../ui'
import { CopyField } from '../ui/CopyField'
import { ask, ROLES, type Account, type Me, type Person, type Role } from './api'
import { ROLE_TEXT, roleOf, signedOut, useProblem } from './texts'

/** A long username or e-mail goes to the next line after a dot, an underscore or before `@`, not in the middle of a word. */
export const breakable = (name: string) => name.split(/(?<=[._/])|(?<=.)(?=@)/).map((part, at) => <Fragment key={at}>{at > 0 && <wbr />}{part}</Fragment>)

const ADD = messages({
  en: {
    title: 'Add an account', how: 'How to add it', byName: 'Instagram username', byKey: 'Access key',
    nameText: 'We will connect the account to the bot, and then it appears in your list. The Instagram password is not needed.',
    nick: 'Instagram username', nickHint: 'You can also paste a link to the profile.', send: 'Send the request',
    wrong: 'This does not look like a username. Example: @my.shop', sent: (name: string) => `The request for @${name} is saved`,
    keyText: 'Paste the access key of an account that the bot already works in. A key for several accounts adds all of them at once.',
    key: 'Access key', keyHint: 'The panel of the account shows a key when it is created in the settings.', add: 'Add',
    added: 'The account is added', addedMany: 'The accounts are added', had: 'This account was already in your list.',
  },
  ru: {
    title: 'Добавить аккаунт', how: 'Как добавить', byName: 'По нику в Instagram', byKey: 'По ключу доступа',
    nameText: 'Мы подключим аккаунт к боту, и после этого он появится в вашем списке. Пароль от Instagram не нужен.',
    nick: 'Ник в Instagram', nickHint: 'Можно вставить и ссылку на профиль.', send: 'Отправить заявку',
    wrong: 'Это не похоже на ник. Пример: @my.shop', sent: (name: string) => `Заявка на @${name} сохранена`,
    keyText: 'Вставьте ключ доступа от аккаунта, в котором бот уже работает. Если ключ подходит к нескольким аккаунтам, они добавятся все сразу.',
    key: 'Ключ доступа', keyHint: 'Ключ показывает панель аккаунта, когда его создают в настройках.', add: 'Добавить',
    added: 'Аккаунт добавлен', addedMany: 'Аккаунты добавлены', had: 'Этот аккаунт уже был в вашем списке.',
  },
})

export function AddAccount({ open, me, onClose, onMe, onEnded }: {
  open: boolean; me: Me; onClose: () => void; onMe: (me: Me) => void; onEnded: () => void
}) {
  const t = useMessages(ADD)
  const problem = useProblem()
  const { toast } = useFeedback()
  // Who owns no account can add one only with a key: the server refuses the request of anybody else.
  const owner = me.accounts.some(({ role }) => role === 'owner')
  const first = owner ? 'name' : 'key'
  const [way, setWay] = useState<'name' | 'key'>(first)
  const [nick, setNick] = useState('')
  const [key, setKey] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (open) { setWay(first); setNick(''); setKey(''); setError(null) } }, [open, first])
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    const username = way === 'name' ? usernameIn(nick) : null
    if (way === 'name' && !username) { setError(t.wrong); return }
    if (way === 'key' && !key.trim()) return
    setBusy(true)
    setError(null)
    try {
      if (username) {
        onMe(await ask<Me>('/wanted', { body: { username } }))
        toast(t.sent(username))
      } else {
        // The server asks every account whether it knows the key.
        const next = await ask<Me>('/accounts', { body: { key: key.trim() }, ms: 30_000 })
        const more = next.accounts.filter(({ url }) => !me.accounts.some((one) => one.url === url)).length
        onMe(next)
        toast(more > 1 ? t.addedMany : more ? t.added : t.had)
      }
      onClose()
    } catch (reason) {
      if (signedOut(reason)) onEnded()
      else setError(problem(reason))
    }
    setBusy(false)
  }
  return (
    <Dialog open={open} onClose={onClose} title={t.title}
      footer={<Button variant="primary" type="submit" form="add-account" busy={busy} disabled={way === 'name' ? !nick.trim() : !key.trim()}>{way === 'name' ? t.send : t.add}</Button>}>
      {owner && <div className="profile-ways">
        <Segmented label={t.how} value={way} onChange={(next) => { setWay(next); setError(null) }}
          options={[{ value: 'name', label: t.byName }, { value: 'key', label: t.byKey }]} />
      </div>}
      <form id="add-account" className="profile-form" noValidate onSubmit={(event) => void submit(event)}>
        <p className="muted">{way === 'name' ? t.nameText : t.keyText}</p>
        {way === 'name' ? <Field key="name" label={t.nick} hint={t.nickHint} error={error}>
          {(props) => <Input {...props} value={nick} onChange={(event) => { setNick(event.target.value); setError(null) }} placeholder="@my.shop"
            autoCapitalize="none" autoCorrect="off" autoComplete="off" spellCheck={false} maxLength={200} />}
        </Field> : <Field key="key" label={t.key} hint={t.keyHint} error={error}>
          {(props) => <Input {...props} type="password" autoComplete="off" value={key} onChange={(event) => { setKey(event.target.value); setError(null) }} />}
        </Field>}
      </form>
    </Dialog>
  )
}

const PEOPLE = messages({
  en: {
    title: 'Who has access', account: (name: string) => `Account ${name}`, you: 'this is you', byKey: 'added the account with an access key', role: (email: string) => `What ${email} may do`,
    take: (email: string) => `Take access away from ${email}`, takeTitle: (email: string) => `Take access away from ${email}?`,
    takeText: 'This person will not be able to open the account any more.', takeAction: 'Take access away', taken: 'Access is taken away',
    selfTitle: 'Take away your own access?', selfText: 'The account will leave your list. To return, you will need another owner or an access key.',
    lowerTitle: 'Stop being an owner?', lowerText: 'You will not be able to manage who has access to this account.', lower: 'Change my role',
    changed: 'Saved', give: 'Give access to one more person', email: 'E-mail of the person', may: 'What this person may do', add: 'Give access', added: 'Access is given',
    wrong: 'This does not look like an e-mail address. Example: name@example.com',
    address: 'Address of the sign-in page', invite: 'We do not send an invitation, so send this address to the person. They sign in with their e-mail and see the account.',
  },
  ru: {
    title: 'Кому открыт доступ', account: (name: string) => `Аккаунт ${name}`, you: 'это вы', byKey: 'доступ получен по ключу', role: (email: string) => `Что можно человеку ${email}`,
    take: (email: string) => `Забрать доступ у ${email}`, takeTitle: (email: string) => `Забрать доступ у ${email}?`,
    takeText: 'Этот человек больше не сможет открывать аккаунт.', takeAction: 'Забрать доступ', taken: 'Доступ забран',
    selfTitle: 'Забрать доступ у себя?', selfText: 'Аккаунт исчезнет из вашего списка. Чтобы вернуться, понадобится другой владелец или ключ доступа.',
    lowerTitle: 'Перестать быть владельцем?', lowerText: 'Вы больше не сможете управлять тем, кому открыт этот аккаунт.', lower: 'Изменить мою роль',
    changed: 'Сохранено', give: 'Открыть доступ ещё одному человеку', email: 'Почта этого человека', may: 'Что ему можно', add: 'Дать доступ', added: 'Доступ открыт',
    wrong: 'Это не похоже на адрес почты. Пример: name@example.com',
    address: 'Адрес страницы входа', invite: 'Приглашение мы не отправляем, поэтому пришлите этот адрес человеку сами. Он войдёт по своей почте и увидит аккаунт.',
  },
})

/** Open while `account` is given; only its owner gets here. `onSelf`: the person's own access has changed. */
export function People({ account, name, onClose, onEnded, onSelf }: {
  account: Account | null; name: string; onClose: () => void; onEnded: () => void; onSelf: () => void
}) {
  const t = useMessages(PEOPLE)
  return (
    <Dialog open={account !== null} onClose={onClose} title={t.title}>
      {account && <Sharing url={account.url} name={name} onEnded={onEnded} onSelf={onSelf} />}
    </Dialog>
  )
}

function Sharing({ url, name, onEnded, onSelf }: { url: string; name: string; onEnded: () => void; onSelf: () => void }) {
  const t = useMessages(PEOPLE)
  const roles = useMessages(ROLE_TEXT)
  const common = useCommon()
  const problem = useProblem()
  const { toast, confirm } = useFeedback()
  const list = useResource(url, () => ask<{ people: Person[] }>(`/people?url=${encodeURIComponent(url)}`).catch((reason: unknown) => {
    if (signedOut(reason)) onEnded()
    throw reason
  }))
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<Role>('operator')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [wrong, setWrong] = useState<string | null>(null)

  /** One change at a time; the server answers with the list as it is now. */
  const change = async (request: Promise<{ people: Person[] }>, done: string, self: boolean) => {
    setBusy(true)
    setError(null)
    try {
      const next = await request
      toast(done)
      if (self) { onSelf(); return true }
      list.setData(next)
      return true
    } catch (reason) {
      if (signedOut(reason)) onEnded()
      else setError(problem(reason))
      return false
    } finally { setBusy(false) }
  }
  const give = (address: string, next: Role, done: string, self = false) => change(ask('/people', { body: { url, email: address, role: next } }), done, self)
  const setRoleOf = async (person: Person, next: Role) => {
    if (person.you && !await confirm({ title: t.lowerTitle, text: t.lowerText, action: t.lower, danger: true })) return
    await give(person.email, next, t.changed, person.you)
  }
  const take = async (person: Person) => {
    if (!await confirm({ title: person.you ? t.selfTitle : t.takeTitle(person.email), text: person.you ? t.selfText : t.takeText, action: t.takeAction, danger: true })) return
    await change(ask('/people', { method: 'DELETE', body: { url, email: person.email } }), t.taken, person.you)
  }
  const add = async (event: FormEvent) => {
    event.preventDefault()
    const address = email.trim().toLowerCase()
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) { setWrong(t.wrong); return }
    const own = !!list.data?.people.some((person) => person.you && person.email.toLowerCase() === address)
    if (own && role !== 'owner' && !await confirm({ title: t.lowerTitle, text: t.lowerText, action: t.lower, danger: true })) return
    if (await give(address, role, t.added, own && role !== 'owner')) setEmail('')
  }

  return <>
    <p className="muted profile__sent">{t.account(name)}</p>
    {list.data ? <ul className="people">
      {list.data.people.map((person) => (
        <li key={person.email}>
          <span className="people__mail">{breakable(person.email)}{person.you && <small>{t.you}</small>}{person.by_key && <small>{t.byKey}</small>}</span>
          <Select aria-label={t.role(person.email)} disabled={busy} value={roleOf(person.role)} onChange={(event) => void setRoleOf(person, event.target.value as Role)}>
            {ROLES.map((id) => <option key={id} value={id}>{roles[id]}</option>)}
          </Select>
          <IconButton label={t.take(person.email)} icon={X} size="s" disabled={busy} onClick={() => void take(person)} />
        </li>
      ))}
    </ul> : list.error !== undefined ? <Notice tone="danger" action={<Button size="s" busy={list.loading} onClick={list.reload}>{common.retry}</Button>}>{problem(list.error)}</Notice>
      : <Skeleton height={96} />}
    {error && <Notice tone="danger">{error}</Notice>}
    {list.data && <form className="people-add" noValidate onSubmit={(event) => void add(event)}>
      <h3>{t.give}</h3>
      <Field label={t.email} error={wrong}>
        {(props) => <Input {...props} type="email" inputMode="email" autoCapitalize="none" autoComplete="off" maxLength={254} value={email}
          onChange={(event) => { setEmail(event.target.value); setWrong(null) }} />}
      </Field>
      <Field label={t.may} hint={roles[`${role}Text`]}>
        {(props) => <Select {...props} value={role} onChange={(event) => setRole(event.target.value as Role)}>
          {ROLES.map((id) => <option key={id} value={id}>{roles[id]}</option>)}
        </Select>}
      </Field>
      <Button variant="primary" type="submit" busy={busy} disabled={!email.trim()}>{t.add}</Button>
      <p className="field__hint">{t.invite}</p>
      <CopyField block label={t.address} value={`${window.location.origin}${BASE}`.replace(/\/+$/, '')} />
    </form>}
  </>
}
