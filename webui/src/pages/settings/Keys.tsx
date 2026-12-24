import { useState } from 'react'
import { KeyRound, Plus } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { messages, useCommon, useFormat, useMessages } from '../../i18n'
import { useAccounts } from '../../lib/accounts'
import { COMMAND } from '../../lib/base'
import { useChannel } from '../../lib/channel'
import { useErrorText, useResource } from '../../lib/data'
import { useRole, type RoleName } from '../../lib/role'
import type { TokenRecord } from '../../types'
import { Button, Dialog, Field, Input, Notice, Skeleton, useFeedback } from '../../ui'
import { CopyField } from '../../ui/CopyField'

const M = messages({
  en: {
    add: 'Create a key', name: 'Who or what is it for?', namePlaceholder: 'My phone, Zapier, assistant', can: 'What may it do?',
    read: 'Only look', readText: 'Sees flows, contacts, conversations and numbers, but changes nothing and writes to nobody.',
    operator: 'Answer people', operatorText: 'Sees everything, answers in conversations, keeps the tags and details of a person and adds that person to a sequence.', operatorSpam: 'Sees everything, answers in conversations, keeps the tags and details of a person, adds that person to a sequence and sorts out the spam that the bot has found.',
    write: 'Change flows and broadcasts', writeText: 'Answers people, creates and publishes flows, sequences and broadcasts, changes settings and can delete a person.',
    admin: 'Owner: everything, including keys and the connection', adminText: 'Can do everything, including connecting the account and closing any key, so keep this key to yourself.',
    readyTitle: 'Copy the key now', ready: 'The panel shows it once. If you lose it, close this key and create another one.', done: 'I have saved it', key: 'New access key',
    revoke: 'Close', revokeAction: 'Close the key', revokeTitle: (name: string) => `Close the key “${name}”?`, revokeText: 'Whoever uses it loses access at once. This cannot be undone.',
    mine: 'It was used just now, so it is probably the key you signed in with. You will have to sign in with another one.', revoked: 'The key is closed',
    used: (ago: string) => `last used ${ago}`, unused: 'not used yet', created: (at: string) => `created ${at}`, closedKeys: (n: number) => `Closed keys: ${n}`, closed: (at: string) => `closed ${at}`,
    forbidden: 'Only a key that can do everything shows and creates keys.',
    all: 'Works in all accounts', allText: 'With this key you can also open your other accounts from the menu, and you may do the same there as here.', inAll: 'works in all accounts',
    from: (name: string, until: string) => `signed in from the account “${name}”, ends ${until}`,
    revokeAll: 'Whoever opened your other accounts with this key loses access there too.',
    visitor: 'You came here from another account, so you can neither create keys here nor close the keys of this account. To do that, sign in with a key of this account.',
    lastOwner: 'This is the last key of the owner, and without it nobody could manage this account. Create another owner key first, and then close this one.',
    unreached: (names: string[], until: string) => `The key is closed, but these accounts did not answer: ${names.map((name) => `“${name}”`).join(', ')}. Whoever went there with this key can stay signed in until ${until}. You can end this earlier in the list of keys of that account.`,
    tellAgain: 'Tell them again', allTold: 'The key is closed in all accounts now',
    sharedOther: 'To create a key that works in all your accounts, sign in with an owner key that works in all of them.',
    sharedFirst: 'There is no owner key yet that works in all your accounts. It is created on the server with this command, and then you sign in with it:',
    more: 'If you need to do more, ask the owner of this panel for another key.', unknown: 'The panel could not find out what your key allows, so for now you can only look. It keeps asking.',
  },
  ru: {
    add: 'Создать ключ', name: 'Для кого или для чего?', namePlaceholder: 'Мой телефон, Zapier, помощник', can: 'Что с ним можно делать?',
    read: 'Только смотреть', readText: 'Человек видит сценарии, контакты, диалоги и цифры, но ничего не меняет и никому не пишет.',
    operator: 'Отвечать людям', operatorText: 'Человек всё видит, отвечает в диалогах, правит теги и данные собеседника и добавляет его в цепочку.', operatorSpam: 'Человек всё видит, отвечает в диалогах, правит теги и данные собеседника, добавляет его в цепочку и разбирает комментарии, которые бот принял за спам.',
    write: 'Менять сценарии и рассылки', writeText: 'Человек отвечает людям, создаёт и публикует сценарии, цепочки и рассылки, меняет настройки и может удалить контакт.',
    admin: 'Владелец: всё, включая ключи и подключение', adminText: 'С этим ключом можно всё, в том числе подключить аккаунт и закрыть любой ключ, поэтому держите его только у себя.',
    readyTitle: 'Скопируйте ключ сейчас', ready: 'Панель показывает его один раз. Если вы его потеряете, закройте этот ключ и создайте другой.', done: 'Ключ сохранён', key: 'Новый ключ доступа',
    revoke: 'Закрыть', revokeAction: 'Закрыть ключ', revokeTitle: (name: string) => `Закрыть ключ «${name}»?`, revokeText: 'Тот, кто им пользуется, сразу потеряет доступ. Вернуть этот ключ нельзя.',
    mine: 'Им пользовались только что, поэтому, скорее всего, с ним вошли вы. Придётся войти с другим ключом.', revoked: 'Ключ закрыт',
    used: (ago: string) => `последний раз ${ago}`, unused: 'ещё не использовался', created: (at: string) => `создан ${at}`, closedKeys: (n: number) => `Закрытые ключи: ${n}`, closed: (at: string) => `закрыт ${at}`,
    forbidden: 'Список ключей виден только с ключом, которому можно всё.',
    all: 'Работает во всех аккаунтах', allText: 'С этим ключом можно открыть из меню и другие ваши аккаунты, и там будет можно то же самое, что здесь.', inAll: 'работает во всех аккаунтах',
    from: (name: string, until: string) => `вход из аккаунта «${name}», закончится ${until}`,
    revokeAll: 'Если с этим ключом открывали другие ваши аккаунты, доступ пропадёт и там.',
    visitor: 'Вы перешли сюда из другого аккаунта, поэтому здесь нельзя ни создавать ключи, ни закрывать ключи этого аккаунта. Для этого войдите с ключом от этого аккаунта.',
    lastOwner: 'Это последний ключ владельца, и без него этим аккаунтом никто не сможет управлять. Сначала создайте другой ключ владельца, а потом закройте этот.',
    unreached: (names: string[], until: string) => `Ключ закрыт, но эти аккаунты не ответили: ${names.map((name) => `«${name}»`).join(', ')}. Тот, кто перешёл туда с этим ключом, может оставаться там до ${until}. Закончить это раньше можно в списке ключей того аккаунта.`,
    tellAgain: 'Сообщить ещё раз', allTold: 'Теперь ключ закрыт во всех аккаунтах',
    sharedOther: 'Чтобы создать ключ, который работает во всех ваших аккаунтах, войдите с ключом владельца, который тоже работает во всех.',
    sharedFirst: 'Ключа владельца, который работает во всех ваших аккаунтах, пока нет. Его создают на сервере этой командой, а потом входят с ним в панель:',
    more: 'Если вам нужно больше, попросите у владельца панели другой ключ.', unknown: 'Панель не смогла узнать, что разрешает ваш ключ, поэтому пока можно только смотреть. Она спросит сервер ещё раз.',
  },
})

type Scope = TokenRecord['scopes'][number]
const SCOPES: Scope[] = ['read', 'operator', 'write', 'admin']
const strongest = (record: TokenRecord): Scope => [...SCOPES].reverse().find((scope) => record.scopes.includes(scope)) ?? 'read'

/** The answer to a closed key, when other accounts could not be told. */
interface Closed { open_elsewhere?: { accounts: string[]; until: number } }

const SCOPE_OF: Record<RoleName, Scope> = { viewer: 'read', operator: 'operator', editor: 'write', owner: 'admin' }

/** Instead of the list of keys, for everybody but the owner. */
export function MyAccess() {
  const t = useMessages(M)
  const { name, role } = useRole()
  if (name === null) return <Notice tone="warn">{t.unknown}</Notice>
  return <>
    <ul className="keys"><li><KeyRound size={17} aria-hidden /><div><strong className="truncate">{name}</strong><span>{t[SCOPE_OF[role]]}</span></div></li></ul>
    <p className="muted">{t.more}</p>
  </>
}

export function Keys() {
  const t = useMessages(M)
  const common = useCommon()
  const format = useFormat()
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const list = useResource('tokens', (signal) => call<TokenRecord[]>('/tokens', { signal }))
  const accounts = useAccounts()
  const [creating, setCreating] = useState(false)
  const [closing, setClosing] = useState<number | null>(null)
  const [kept, setKept] = useState(false)
  const [unreached, setUnreached] = useState<{ id: number; accounts: string[]; until: number } | null>(null)

  if (list.error instanceof ApiError && list.error.status === 403) return <Notice>{t.forbidden}</Notice>
  if (list.error !== undefined && !list.data) return <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{errorText(list.error)}</Notice>
  if (!list.data) return <Skeleton height={120} />

  const open = list.data.filter((record) => record.revoked_at == null)
  const closed = list.data.filter((record) => record.revoked_at != null)
  const visitor = !!accounts?.signed_in_from
  const owners = open.filter((record) => record.expires_at == null && strongest(record) === 'admin')
  const close = async (id: number, done: string) => {
    setClosing(id)
    try {
      const { open_elsewhere } = await request<Closed>('DELETE', `/tokens/${id}`)
      setUnreached(open_elsewhere ? { id, ...open_elsewhere } : null)
      if (!open_elsewhere) toast(done)
      list.reload()
    } catch (error) {
      if (error instanceof ApiError && error.code === 'last_owner_key') setKept(true)
      else toast(errorText(error), 'danger')
    }
    setClosing(null)
  }
  const revoke = async (record: TokenRecord) => {
    const last = owners.length === 1 && owners[0].id === record.id
    setKept(last)
    if (last) return
    const fresh = record.last_used_at != null && Date.now() / 1000 - record.last_used_at < 120
    const text = [t.revokeText, record.shared && accounts?.can_share && t.revokeAll, fresh && t.mine].filter(Boolean).join(' ')
    if (!await confirm({ title: t.revokeTitle(record.name), text, action: t.revokeAction, danger: true })) return
    await close(record.id, t.revoked)
  }
  return <>
    <ul className="keys">
      {open.map((record) => (
        <li key={record.id}>
          <KeyRound size={17} aria-hidden />
          <div><strong className="truncate">{record.name}</strong><span>{t[strongest(record)]}, {record.last_used_at ? t.used(format.ago(record.last_used_at)) : t.unused}, {record.signed_in_from ? t.from(record.signed_in_from, format.dateTime(record.expires_at ?? 0)) : t.created(format.date(record.created_at))}{record.shared && `, ${t.inAll}`}</span></div>
          {(!visitor || record.signed_in_from) && <Button size="s" variant="ghost" busy={closing === record.id} onClick={() => void revoke(record)}>{t.revoke}</Button>}
        </li>
      ))}
    </ul>
    {kept && <Notice tone="warn">{t.lastOwner}</Notice>}
    {unreached && <Notice tone="warn" action={<Button size="s" busy={closing === unreached.id} onClick={() => void close(unreached.id, t.allTold)}>{t.tellAgain}</Button>}>{t.unreached(unreached.accounts, format.dateTime(unreached.until))}</Notice>}
    {visitor ? <p className="muted">{t.visitor}</p> : <div><Button icon={Plus} onClick={() => setCreating(true)}>{t.add}</Button></div>}
    {closed.length > 0 && <details className="more-info"><summary>{t.closedKeys(closed.length)}</summary>
      <ul className="keys">{closed.map((record) => <li key={record.id} data-closed><KeyRound size={17} aria-hidden /><div><strong className="truncate">{record.name}</strong><span>{t.closed(format.dateTime(record.revoked_at!))}</span></div></li>)}</ul></details>}
    <CreateKey open={creating} sharing={!accounts?.can_share ? 'no' : accounts.shared ? 'yes' : open.some((record) => record.shared && strongest(record) === 'admin') ? 'other' : 'first'} onClose={() => setCreating(false)} onCreated={list.reload} />
  </>
}

/** `sharing`: whether this key may create one for all accounts, or who can. */
function CreateKey({ open, sharing, onClose, onCreated }: { open: boolean; sharing: 'no' | 'yes' | 'other' | 'first'; onClose: () => void; onCreated: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { can_hide_comments } = useChannel()
  const [name, setName] = useState('')
  const [scope, setScope] = useState<Scope>('read')
  const [shared, setShared] = useState(false)
  const [token, setToken] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const close = () => { setName(''); setScope('read'); setShared(false); setToken(null); setError(null); onClose() }
  const submit = async () => {
    setBusy(true)
    setError(null)
    try { setToken((await request<{ token: string }>('POST', '/tokens', { body: { name: name.trim(), scopes: [scope], ...(shared && { shared }) } })).token); onCreated() } catch (reason) { setError(errorText(reason)) }
    setBusy(false)
  }
  if (token) {
    // Only the button closes this one: a stray click outside must not lose the key.
    return <Dialog open={open} onClose={() => {}} title={t.readyTitle} footer={<Button variant="primary" onClick={close}>{t.done}</Button>}>
      <CopyField label={t.key} value={token} /><p className="muted">{t.ready}</p></Dialog>
  }
  return (
    <Dialog open={open} onClose={close} title={t.add}
      footer={<><Button variant="ghost" onClick={close}>{common.cancel}</Button><Button variant="primary" type="submit" form="new-key" busy={busy} disabled={!name.trim()}>{t.add}</Button></>}>
      <form id="new-key" className="new-key" onSubmit={(event) => { event.preventDefault(); if (name.trim()) void submit() }}>
        <Field label={t.name} error={error}>{(props) => <Input {...props} autoFocus maxLength={100} value={name} placeholder={t.namePlaceholder} onChange={(event) => setName(event.target.value)} />}</Field>
        <fieldset><legend className="field__label">{t.can}</legend>
          {SCOPES.map((id) => (
            <label key={id} className="scope"><input type="radio" name="scope" checked={scope === id} onChange={() => setScope(id)} /><span><strong>{t[id]}</strong><span>{id === 'operator' && can_hide_comments ? t.operatorSpam : t[`${id}Text`]}</span></span></label>
          ))}
        </fieldset>
        {sharing === 'other' && <p className="field__hint">{t.sharedOther}</p>}
        {sharing === 'first' && <p className="field__hint">{t.sharedFirst}<br /><code style={{ fontFamily: 'var(--mono)', overflowWrap: 'anywhere' }}>{`${COMMAND} --socket /run/${COMMAND}/admin.sock token create me --scope admin --shared`}</code></p>}
        {sharing === 'yes' && <label className="scope"><input type="checkbox" className="check" checked={shared} onChange={(event) => setShared(event.target.checked)} /><span><strong>{t.all}</strong><span>{t.allText}</span></span></label>}
      </form>
    </Dialog>
  )
}
