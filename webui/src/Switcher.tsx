import { useEffect, useState } from 'react'
import { Check, ChevronsUpDown, Clock3, Plus, Settings2, X } from 'lucide-react'
import { ApiError, call } from './client'
import { messages, useMessages } from './i18n'
import { accountLabels, homeOf, openAccount, takeNext, useAccountList, usernameIn, type Accounts, type Wanted } from './lib/accounts'
import { useErrorText } from './lib/data'
import { Avatar, Button, Dialog, Field, IconButton, Input, Popover, useFeedback } from './ui'

const M = messages({
  en: {
    title: 'Accounts', now: (name: string, messenger: string) => `Account ${name}, ${messenger}. Choose another account`,
    asks: 'Each account will ask for its own key. A key that works in all accounts opens them at once.',
    manage: 'Manage accounts', add: 'Add an account', addTitle: 'Add an Instagram account', nick: 'Instagram username', nickHint: 'You can also paste a link to the profile.',
    addText: 'We will connect the account to the bot, and then it opens from this menu. The Instagram password is not needed.',
    send: 'Send the request', wrong: 'This does not look like a username. Example: @my.shop', here: 'This account is already in the list.',
    sent: (name: string) => `The request for @${name} is saved`, waits: 'Waiting to be connected', cancel: (name: string) => `Cancel the request for @${name}`,
    cancelled: (name: string) => `The request for @${name} is cancelled`,
  },
  ru: {
    title: 'Аккаунты', now: (name: string, messenger: string) => `Аккаунт ${name}, ${messenger}. Выбрать другой аккаунт`,
    asks: 'Каждый аккаунт спросит свой ключ. Если войти с ключом, который работает во всех аккаунтах, они откроются сразу.',
    manage: 'Управлять аккаунтами', add: 'Добавить аккаунт', addTitle: 'Добавить аккаунт Instagram', nick: 'Ник в Instagram', nickHint: 'Можно вставить и ссылку на профиль.',
    addText: 'Мы подключим аккаунт к боту, и после этого он будет открываться из этого меню. Пароль от Instagram не нужен.',
    send: 'Отправить заявку', wrong: 'Это не похоже на ник. Пример: @my.shop', here: 'Этот аккаунт уже есть в списке.',
    sent: (name: string) => `Заявка на @${name} сохранена`, waits: 'Ждёт подключения', cancel: (name: string) => `Отменить заявку на @${name}`,
    cancelled: (name: string) => `Заявка на @${name} отменена`,
  },
})

/** The first thing in the menu: which account this is, and the way to the others. Nothing when there is only one. */
export function Switcher() {
  const { here, setHere } = useAccountList()
  return here && (here.accounts.length || here.can_add || here.profile)
    ? <Choice here={here} onWanted={(wanted) => setHere((current) => current && { ...current, wanted })} /> : null
}

function Choice({ here, onWanted }: { here: Accounts; onWanted: (wanted: Wanted[]) => void }) {
  const t = useMessages(M)
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const [going, setGoing] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const go = (url: string, replace = false) => {
    setGoing(url)
    openAccount(here, url, replace).catch((error: unknown) => toast(errorText(error), 'danger')).finally(() => setGoing(null))
  }
  useEffect(() => {
    const next = takeNext()
    if (next) go(next, true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const cancel = async (username: string) => {
    try {
      onWanted((await call<{ wanted: Wanted[] }>('/accounts/wanted/cancel', { body: { username } })).wanted)
      toast(t.cancelled(username))
    } catch (error) { toast(errorText(error), 'danger') }
  }
  const { current } = here
  return <>
    <Popover label={t.title} width={280} trigger={(props) => (
      <button {...props} type="button" className="rail__item switcher" aria-label={t.now(current.name, current.title)} title={current.name}>
        <Avatar name={current.name} size={26} face="own" />
        <span className="switcher__name">{current.name}</span>
        <span className="switcher__kind">{current.title}<ChevronsUpDown size={11} aria-hidden /></span>
      </button>
    )}>
      {(close) => <Rows here={here} going={going} onGo={(url) => { close(); go(url) }} onAdd={() => { close(); setAdding(true) }} onCancel={(name) => void cancel(name)} />}
    </Popover>
    <AddAccount open={adding} onClose={() => setAdding(false)} onWanted={onWanted} />
  </>
}

/** What the menu lists. A name wraps whole: the address behind it may differ only at its very end. */
export function Rows({ here, going, onGo, onAdd, onCancel }: {
  here: Accounts; going: string | null; onGo: (url: string) => void; onAdd?: () => void; onCancel?: (username: string) => void
}) {
  const t = useMessages(M)
  const { current } = here
  const labels = accountLabels(here)
  return <>
    <div className="menu__item switcher__row" aria-current="true"><Avatar name={current.name} size={28} face="own" /><span><strong>{labels.get(current.url)}</strong><small>{current.title}</small></span><Check size={16} aria-hidden /></div>
    {here.accounts.map(({ name, url }) => (
      <button key={url} type="button" className="menu__item switcher__row" disabled={going !== null} onClick={() => onGo(url)}>
        <Avatar name={name} size={28} face={{ panel: url }} /><span><strong>{labels.get(url)}</strong></span>
      </button>
    ))}
    {here.wanted?.map(({ username }) => (
      <div key={username} className="menu__item switcher__row" data-waits>
        <span className="switcher__ghost" aria-hidden><Clock3 size={15} /></span><span><strong>@{username}</strong><small>{t.waits}</small></span>
        {onCancel && <IconButton label={t.cancel(username)} icon={X} size="s" onClick={() => onCancel(username)} />}
      </div>
    ))}
    {here.profile ? <a className="menu__item switcher__row switcher__add" href={`${here.profile}/`}>
      <span className="switcher__ghost" aria-hidden><Settings2 size={15} /></span><span><strong>{t.manage}</strong></span>
    </a> : here.can_add && <button type="button" className="menu__item switcher__row switcher__add" onClick={onAdd}>
      <span className="switcher__ghost" aria-hidden><Plus size={16} /></span><span><strong>{t.add}</strong></span>
    </button>}
    {!here.profile && !here.shared && !homeOf(here) && here.accounts.length > 0 && <p className="switcher__note">{t.asks}</p>}
  </>
}

function AddAccount({ open, onClose, onWanted }: { open: boolean; onClose: () => void; onWanted: (wanted: Wanted[]) => void }) {
  const t = useMessages(M)
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const [nick, setNick] = useState('')
  const [problem, setProblem] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (open) { setNick(''); setProblem(null) } }, [open])
  const submit = async () => {
    const username = usernameIn(nick)
    if (!username) { setProblem(t.wrong); return }
    setBusy(true)
    try {
      onWanted((await call<{ wanted: Wanted[] }>('/accounts/wanted', { body: { username } })).wanted)
      toast(t.sent(username))
      onClose()
    } catch (error) { setProblem(error instanceof ApiError && error.code === 'already_here' ? t.here : errorText(error)) }
    setBusy(false)
  }
  return (
    <Dialog open={open} onClose={onClose} title={t.addTitle} footer={<Button variant="primary" type="submit" form="add-account" busy={busy}>{t.send}</Button>}>
      <form id="add-account" className="switcher__form" onSubmit={(event) => { event.preventDefault(); if (!busy) void submit() }}>
        <p className="muted">{t.addText}</p>
        <Field label={t.nick} hint={t.nickHint} error={problem}>
          {(props) => <Input {...props} value={nick} onChange={(event) => { setNick(event.target.value); setProblem(null) }} placeholder="@my.shop"
            autoCapitalize="none" autoCorrect="off" autoComplete="off" spellCheck={false} maxLength={200} />}
        </Field>
      </form>
    </Dialog>
  )
}
