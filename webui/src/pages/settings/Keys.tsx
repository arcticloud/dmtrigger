import { useRef, useState } from 'react'
import { KeyRound, Plus } from 'lucide-react'
import { API_BASE, ApiError, call, request } from '../../client'
import { messages, useCommon, useFormat, useMessages } from '../../i18n'
import { accountLabels, accountNames, useAccounts, type Accounts } from '../../lib/accounts'
import { COMMAND } from '../../lib/base'
import { useChannel } from '../../lib/channel'
import { useErrorText, useResource } from '../../lib/data'
import { useRole, type Role } from '../../lib/role'
import type { TokenRecord } from '../../types'
import { Button, Dialog, Field, Input, Notice, Segmented, Skeleton, useFeedback } from '../../ui'
import { CopyField } from '../../ui/CopyField'
import { useHeldEscape } from '../../ui/hooks'

const M = messages({
  en: {
    add: 'Create a key', name: 'Who or what is it for?', namePlaceholder: 'My phone, Zapier, assistant', can: 'What may it do?',
    read: 'Only look', readText: 'Sees flows, contacts, conversations and numbers, but changes nothing and writes to nobody.',
    operator: 'Answer people', operatorText: 'Sees everything, answers in conversations, keeps the tags and details of a person and adds that person to a sequence.', operatorSpam: 'Sees everything, answers in conversations, keeps the tags and details of a person, adds that person to a sequence and sorts out the spam that the bot has found.',
    write: 'Change flows and broadcasts', writeText: 'Answers people, creates and publishes flows, sequences and broadcasts, changes settings and can delete a person.',
    admin: 'Owner: everything, including keys and the connection', adminText: 'Can do everything, including connecting the account and closing any key, so keep this key to yourself.',
    draft: 'AI agent', draftText: 'It prepares drafts of flows and code words, only a person publishes them, and it never sees conversations and contacts.',
    where: 'In which accounts does it work?', onlyThis: 'This account only', all: 'All accounts', chosen: 'Chosen accounts',
    elsewhere: 'With this key you can also open those accounts from the menu, and you may do the same there as here.',
    agentElsewhere: 'Through one connection the agent reaches those accounts too, and it may do the same there as here.',
    connect: 'Connect your agent', other: 'Other', runClaude: 'Run in a terminal',
    claudeScope: 'This connects the agent in the folder where you run the command. To have it in every folder, add --scope user at the end.',
    codexFile: 'Add to ~/.codex/config.toml', unix: 'macOS and Linux', windows: 'Windows',
    codexAfter: 'The key goes into a variable. On macOS and Linux add the line to ~/.zshrc or ~/.bashrc, on Windows run the command once. Then open a new terminal window and start Codex there.',
    otherText: 'Choose an MCP server over HTTP (Streamable HTTP) in your agent and give it this address and this header.', address: 'Address', header: 'Header',
    secret: 'The key is a secret, so put it only into the settings of the agent. Make one key for each agent, and close it in the list when it is no longer needed.',
    readyTitle: 'Copy the key now', ready: 'The panel shows it once. If you lose it, close this key and create another one.', done: 'I have saved it', key: 'New access key',
    revoke: 'Close', revokeAction: 'Close the key', revokeTitle: (name: string) => `Close the key “${name}”?`, revokeText: 'Whoever uses it loses access at once. This cannot be undone.',
    mine: 'It was used just now, so it is probably the key you signed in with. You will have to sign in with another one.', revoked: 'The key is closed',
    used: (ago: string) => `last used ${ago}`, unused: 'not used yet', created: (at: string) => `created ${at}`, closedKeys: (n: number) => `Closed keys: ${n}`, closed: (at: string) => `closed ${at}`,
    forbidden: 'Only a key that can do everything shows and creates keys.',
    stale: 'The list could not be loaded again, so it may be out of date.',
    late: 'The server did not confirm the new key. It may have been created, but its value cannot be shown. If it appears in the list, close it there.',
    inAll: 'Works in all accounts', inSome: (names: string) => `Works in the accounts: ${names}`,
    from: (name: string, until: string) => `signed in from the account “${name}”, ends ${until}`,
    revokeAll: 'Whoever opened your other accounts with this key loses access there too.',
    visitor: 'You came here from another account, so you can neither create keys here nor close the keys of this account. To do that, sign in with a key of this account.',
    lastOwner: 'This is the last key of the owner, and without it nobody could manage this account. Create another owner key first, and then close this one.',
    unreached: (names: string[], until: string) => `The key is closed, but these accounts did not answer: ${names.map((name) => `“${name}”`).join(', ')}. Whoever went there with this key can stay signed in until ${until}. You can end this earlier in the list of keys of that account.`,
    tellAgain: 'Tell them again', allTold: 'The key is closed in all accounts now',
    sharedOther: 'To create a key that works in all your accounts, sign in with an owner key that works in all of them.',
    sharedFirst: 'There is no owner key yet that works in all your accounts. It is created on the server with this command, and then you sign in with it:',
    more: 'If you need to do more, ask the owner of this panel for another key.',
  },
  ru: {
    add: 'Создать ключ', name: 'Для кого или для чего?', namePlaceholder: 'Мой телефон, Zapier, помощник', can: 'Что с ним можно делать?',
    read: 'Только смотреть', readText: 'Человек видит сценарии, контакты, диалоги и цифры, но ничего не меняет и никому не пишет.',
    operator: 'Отвечать людям', operatorText: 'Человек всё видит, отвечает в диалогах, правит теги и данные собеседника и добавляет его в цепочку.', operatorSpam: 'Человек всё видит, отвечает в диалогах, правит теги и данные собеседника, добавляет его в цепочку и разбирает комментарии, которые бот принял за спам.',
    write: 'Менять сценарии и рассылки', writeText: 'Человек отвечает людям, создаёт и публикует сценарии, цепочки и рассылки, меняет настройки и может удалить контакт.',
    admin: 'Владелец: всё, включая ключи и подключение', adminText: 'С этим ключом можно всё, в том числе подключить аккаунт и закрыть любой ключ, поэтому держите его только у себя.',
    draft: 'ИИ-агент', draftText: 'Агент готовит черновики сценариев и кодовых слов, публикует их только человек, а диалоги и контакты агенту не видны.',
    where: 'В каких аккаунтах он работает?', onlyThis: 'Только в этом аккаунте', all: 'Во всех аккаунтах', chosen: 'В выбранных аккаунтах',
    elsewhere: 'С этим ключом можно открыть из меню и эти аккаунты, и там будет можно то же самое, что здесь.',
    agentElsewhere: 'Через одно подключение агент попадёт и в эти аккаунты, и там ему будет можно то же самое, что здесь.',
    connect: 'Подключите агента', other: 'Другой', runClaude: 'Выполните в терминале',
    claudeScope: 'Так агент подключится в той папке, где вы выполните команду. Если он нужен во всех папках, добавьте в конце --scope user.',
    codexFile: 'Добавьте в ~/.codex/config.toml', unix: 'macOS и Linux', windows: 'Windows',
    codexAfter: 'Ключ хранится в переменной. В macOS и Linux добавьте эту строку в файл ~/.zshrc или ~/.bashrc, а в Windows выполните команду один раз. Потом откройте новое окно терминала и запустите Codex в нём.',
    otherText: 'Выберите в своём агенте сервер MCP по HTTP (Streamable HTTP) и укажите этот адрес и этот заголовок.', address: 'Адрес', header: 'Заголовок',
    secret: 'Ключ секретный, поэтому вставляйте его только в настройки агента. Сделайте каждому агенту свой ключ, а когда он больше не нужен, закройте его в этом списке.',
    readyTitle: 'Скопируйте ключ сейчас', ready: 'Панель показывает его один раз. Если вы его потеряете, закройте этот ключ и создайте другой.', done: 'Ключ сохранён', key: 'Новый ключ доступа',
    revoke: 'Закрыть', revokeAction: 'Закрыть ключ', revokeTitle: (name: string) => `Закрыть ключ «${name}»?`, revokeText: 'Тот, кто им пользуется, сразу потеряет доступ. Вернуть этот ключ нельзя.',
    mine: 'Им пользовались только что, поэтому, скорее всего, с ним вошли вы. Придётся войти с другим ключом.', revoked: 'Ключ закрыт',
    used: (ago: string) => `последний раз ${ago}`, unused: 'ещё не использовался', created: (at: string) => `создан ${at}`, closedKeys: (n: number) => `Закрытые ключи: ${n}`, closed: (at: string) => `закрыт ${at}`,
    forbidden: 'Список ключей виден только с ключом, которому можно всё.',
    stale: 'Список не удалось загрузить заново, поэтому он мог устареть.',
    late: 'Сервер не подтвердил, что ключ создан. Возможно, он всё же создан, но показать его значение нельзя. Если он появился в списке, закройте его там.',
    inAll: 'Работает во всех аккаунтах', inSome: (names: string) => `Работает в аккаунтах: ${names}`,
    from: (name: string, until: string) => `вход из аккаунта «${name}», закончится ${until}`,
    revokeAll: 'Если с этим ключом открывали другие ваши аккаунты, доступ пропадёт и там.',
    visitor: 'Вы перешли сюда из другого аккаунта, поэтому здесь нельзя ни создавать ключи, ни закрывать ключи этого аккаунта. Для этого войдите с ключом от этого аккаунта.',
    lastOwner: 'Это последний ключ владельца, и без него этим аккаунтом никто не сможет управлять. Сначала создайте другой ключ владельца, а потом закройте этот.',
    unreached: (names: string[], until: string) => `Ключ закрыт, но эти аккаунты не ответили: ${names.map((name) => `«${name}»`).join(', ')}. Тот, кто перешёл туда с этим ключом, может оставаться там до ${until}. Закончить это раньше можно в списке ключей того аккаунта.`,
    tellAgain: 'Сообщить ещё раз', allTold: 'Теперь ключ закрыт во всех аккаунтах',
    sharedOther: 'Чтобы создать ключ, который работает во всех ваших аккаунтах, войдите с ключом владельца, который тоже работает во всех.',
    sharedFirst: 'Ключа владельца, который работает во всех ваших аккаунтах, пока нет. Его создают на сервере этой командой, а потом входят с ним в панель:',
    more: 'Если вам нужно больше, попросите у владельца панели другой ключ.',
  },
})

type Scope = TokenRecord['scopes'][number]
const LEVELS: Scope[] = ['read', 'operator', 'write', 'admin']
/** `draft` is no level: the key of an agent has nothing else. */
const KINDS: Scope[] = [...LEVELS, 'draft']
const strongest = (record: TokenRecord): Scope => record.scopes.includes('draft') ? 'draft' : [...LEVELS].reverse().find((scope) => record.scopes.includes(scope)) ?? 'read'

export type Where = 'this' | 'all' | 'chosen'
/** The body of POST /tokens. A list of accounts goes only with `shared`, and always names this one (`own`). */
export function newKey(name: string, scope: Scope, where: Where, own: string | null, chosen: string[]) {
  return { name: name.trim(), scopes: [scope], ...(where !== 'this' && { shared: true }), ...(where === 'chosen' && { accounts: [own!, ...chosen] }) }
}

const VARIABLE = `${COMMAND.toUpperCase()}_TOKEN`
/** What an agent's program takes: the command of Claude Code, the lines of Codex and the header for any other. */
export function agentSetup(address: string, key: string) {
  return {
    claude: `claude mcp add --transport http ${COMMAND} ${address} --header "Authorization: Bearer ${key}"`,
    codex: `[mcp_servers.${COMMAND}]\nurl = "${address}"\nbearer_token_env_var = "${VARIABLE}"`,
    unix: `export ${VARIABLE}="${key}"`,
    windows: `setx ${VARIABLE} "${key}"`,
    header: `Authorization: Bearer ${key}`,
  }
}

/** A new key is waited for this long; then the dialog can be closed again. */
export const CREATE_WITHIN_MS = 30_000

interface Creation { busy: boolean; late: boolean; made: { token: string; agent: boolean } | null; error?: unknown }
const IDLE: Creation = { busy: false, late: false, made: null }

/** The creation of one key. It is never sent again and not cancelled. Only a refusal proves that there is no key, so `late`
 *  says that it may have been made: no answer has come in time, or the request has failed in another way. A key which comes
 *  late is still shown while the dialog is open. The secret stays in this state and goes nowhere else. */
export function useCreation(onRecord: (record: TokenRecord) => void, onLate: () => void, ms = CREATE_WITHIN_MS) {
  const [state, setState] = useState(IDLE)
  const round = useRef(0)
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  const reset = () => { round.current++; clearTimeout(timer.current); setState(IDLE) }
  const submit = async (body: ReturnType<typeof newKey>) => {
    const mine = ++round.current
    setState({ ...IDLE, busy: true })
    // the deadline and a failed request both come to this, and the list is loaded again only once
    let warned = false
    const doubt = () => { warned = true; setState({ ...IDLE, late: true }); onLate() }
    timer.current = setTimeout(doubt, ms)
    try {
      const { token, record } = await request<{ token: string; record: TokenRecord }>('POST', '/tokens', { body })
      onRecord(record)
      if (mine === round.current) setState({ ...IDLE, made: { token, agent: body.scopes[0] === 'draft' } })
    } catch (error) {
      // The server can make the key and then lose the connection or fail, at any moment.
      const refused = error instanceof ApiError && error.status >= 400 && error.status < 500
      if (mine === round.current) {
        clearTimeout(timer.current)
        if (refused) setState({ ...IDLE, error })
        else if (!warned) doubt()
      }
    }
    if (mine === round.current) clearTimeout(timer.current)
  }
  return { ...state, submit, reset }
}

/** The answer to a closed key, when other accounts could not be told. */
interface Closed { open_elsewhere?: { accounts: string[]; until: number } }

const SCOPE_OF: Record<Role['role'], Scope> = { viewer: 'read', operator: 'operator', editor: 'write', owner: 'admin', agent: 'draft' }

/** Instead of the list of keys, for everybody but the owner. */
export function MyAccess() {
  const t = useMessages(M)
  const { name, role } = useRole()
  return <>
    <ul className="keys"><li><KeyRound size={17} aria-hidden /><div><strong className="truncate">{name}</strong><span>{t[SCOPE_OF[role]]}</span></div></li></ul>
    <p className="muted">{t.more}</p>
  </>
}

/** The list of keys. What this panel has just done shows at once, before the list comes again; `stale` says it did not. */
export function useKeys() {
  const list = useResource('tokens', (signal) => call<TokenRecord[]>('/tokens', { signal }))
  const change = (to: (rows: TokenRecord[]) => TokenRecord[]) => { list.setData((rows) => rows && to(rows)); list.reload() }
  return {
    ...list,
    stale: list.data !== undefined && list.error !== undefined,
    // A record which the list has already is newer than a late answer: the key may have been closed since.
    added: (record: TokenRecord) => change((rows) => rows.some((one) => one.id === record.id) ? rows : [...rows, record]),
    revoked: (id: number) => change((rows) => rows.map((one) => one.id === id ? { ...one, revoked_at: one.revoked_at ?? Date.now() / 1000 } : one)),
  }
}

export function Keys() {
  const t = useMessages(M)
  const common = useCommon()
  const format = useFormat()
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const list = useKeys()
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
      list.revoked(id)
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
    // nobody is signed in to the panel with the key of an agent
    const fresh = strongest(record) !== 'draft' && record.last_used_at != null && Date.now() / 1000 - record.last_used_at < 120
    const text = [t.revokeText, record.shared && accounts?.can_share && t.revokeAll, fresh && t.mine].filter(Boolean).join(' ')
    if (!await confirm({ title: t.revokeTitle(record.name), text, action: t.revokeAction, danger: true })) return
    await close(record.id, t.revoked)
  }
  return <>
    {list.stale && <Notice tone="warn" action={<Button size="s" busy={list.loading} onClick={list.reload}>{common.retry}</Button>}>{t.stale}</Notice>}
    <ul className="keys">
      {open.map((record) => (
        <li key={record.id}>
          <KeyRound size={17} aria-hidden />
          <div><strong className="truncate">{record.name}</strong><span>{t[strongest(record)]}, {record.last_used_at ? t.used(format.ago(record.last_used_at)) : t.unused}, {record.signed_in_from ? t.from(record.signed_in_from, format.dateTime(record.expires_at ?? 0)) : t.created(format.date(record.created_at))}</span>
            {record.shared && <span className="keys__where">{record.accounts ? t.inSome(accountNames(accounts, record.accounts).join(', ')) : t.inAll}</span>}</div>
          {(!visitor || record.signed_in_from) && <Button size="s" variant="ghost" busy={closing === record.id} onClick={() => void revoke(record)}>{t.revoke}</Button>}
        </li>
      ))}
    </ul>
    {kept && <Notice tone="warn">{t.lastOwner}</Notice>}
    {unreached && <Notice tone="warn" action={<Button size="s" busy={closing === unreached.id} onClick={() => void close(unreached.id, t.allTold)}>{t.tellAgain}</Button>}>{t.unreached(unreached.accounts, format.dateTime(unreached.until))}</Notice>}
    {visitor ? <p className="muted">{t.visitor}</p> : <div><Button icon={Plus} onClick={() => setCreating(true)}>{t.add}</Button></div>}
    {closed.length > 0 && <details className="more-info"><summary>{t.closedKeys(closed.length)}</summary>
      <ul className="keys">{closed.map((record) => <li key={record.id} data-closed><KeyRound size={17} aria-hidden /><div><strong className="truncate">{record.name}</strong><span>{t.closed(format.dateTime(record.revoked_at!))}</span></div></li>)}</ul></details>}
    <CreateKey open={creating} sharing={!accounts?.can_share ? 'no' : accounts.shared ? 'yes' : open.some((record) => record.shared && strongest(record) === 'admin') ? 'other' : 'first'} here={accounts} onClose={() => setCreating(false)} onCreated={list.added} onLate={list.reload} />
  </>
}

/** `sharing`: whether this key may create one for all accounts, or who can. */
function CreateKey({ open, sharing, here, onClose, onCreated, onLate }: {
  open: boolean; sharing: 'no' | 'yes' | 'other' | 'first'; here: Accounts | undefined; onClose: () => void
  onCreated: (record: TokenRecord) => void; onLate: () => void
}) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { can_hide_comments } = useChannel()
  const [name, setName] = useState('')
  const [scope, setScope] = useState<Scope>('read')
  const [where, setWhere] = useState<Where>('this')
  const [chosen, setChosen] = useState<string[]>([])
  const creation = useCreation(onCreated, onLate)
  const { busy, late, made, error } = creation
  const others = sharing === 'yes' ? here?.accounts ?? [] : []
  const own = here?.current.url ?? null
  const labels = here && accountLabels(here)
  const places: Where[] = ['this', ...(here?.limited ? [] : ['all' as const]), ...(own ? ['chosen' as const] : [])]
  const close = () => { setName(''); setScope('read'); setWhere('this'); setChosen([]); creation.reset(); onClose() }
  useHeldEscape(open && (busy || made !== null))
  if (made) {
    // Only the button closes this one: a stray click outside must not lose the key. The commands of an agent need the width.
    return <Dialog open={open} onClose={() => {}} title={t.readyTitle} wide={made.agent} footer={<Button variant="primary" onClick={close}>{t.done}</Button>}>
      {/* the body keeps the scroll of the form, and the key is at the top */}
      <span hidden ref={(node) => node?.parentElement?.scrollTo(0, 0)} />
      <CopyField block={made.agent} label={t.key} value={made.token} /><p className="muted">{t.ready}</p>
      {made.agent && <Connect token={made.token} />}
    </Dialog>
  }
  return (
    // Not while the key is being made: it would be lost, or turn up in the next dialog.
    <Dialog open={open} onClose={() => { if (!busy) close() }} title={t.add}
      footer={<><Button variant="ghost" disabled={busy} onClick={close}>{late ? common.close : common.cancel}</Button><Button variant="primary" type="submit" form="new-key" busy={busy} disabled={!name.trim() || late}>{t.add}</Button></>}>
      <form id="new-key" className="new-key" onSubmit={(event) => { event.preventDefault(); if (name.trim() && !busy && !late) void creation.submit(newKey(name, scope, where, own, chosen)) }}>
        <fieldset disabled={busy || late} style={{ display: 'contents' }}>
        <Field label={t.name} error={error === undefined ? null : errorText(error)}>{(props) => <Input {...props} autoFocus maxLength={100} value={name} placeholder={t.namePlaceholder} onChange={(event) => setName(event.target.value)} />}</Field>
        <fieldset><legend className="field__label">{t.can}</legend>
          {KINDS.map((id) => (
            <label key={id} className="scope"><input type="radio" name="scope" checked={scope === id} onChange={() => setScope(id)} /><span><strong>{t[id]}</strong><span>{id === 'operator' && can_hide_comments ? t.operatorSpam : t[`${id}Text`]}</span></span></label>
          ))}
        </fieldset>
        {sharing === 'other' && <p className="field__hint">{t.sharedOther}</p>}
        {sharing === 'first' && <p className="field__hint">{t.sharedFirst}<br /><code style={{ fontFamily: 'var(--mono)', overflowWrap: 'anywhere' }}>{`${COMMAND} --socket /run/${COMMAND}/admin.sock token create me --scope admin --shared`}</code></p>}
        {others.length > 0 && <fieldset className="where"><legend className="field__label">{t.where}</legend>
          {places.map((id) => (
            <label key={id} className="where__choice"><input type="radio" name="where" checked={where === id} onChange={() => setWhere(id)} />{t[id === 'this' ? 'onlyThis' : id]}</label>
          ))}
          {where === 'chosen' && <div className="where__list" role="group" aria-label={t.chosen}>
            <label className="where__choice"><input type="checkbox" checked disabled /><span>{labels!.get(own)}</span></label>
            {others.map(({ url }) => (
              <label key={url} className="where__choice"><input type="checkbox" checked={chosen.includes(url)}
                onChange={(event) => setChosen(event.target.checked ? [...chosen, url] : chosen.filter((one) => one !== url))} /><span>{labels!.get(url)}</span></label>
            ))}
          </div>}
          {where !== 'this' && <p className="field__hint">{scope === 'draft' ? t.agentElsewhere : t.elsewhere}</p>}
        </fieldset>}
        </fieldset>
        {late && <div ref={(node) => node?.scrollIntoView({ block: 'nearest' })}><Notice tone="warn">{t.late}</Notice></div>}
      </form>
    </Dialog>
  )
}

/** Shown once together with the key: what to paste into the program of the agent. */
function Connect({ token }: { token: string }) {
  const t = useMessages(M)
  const [tool, setTool] = useState<'claude' | 'codex' | 'other'>('claude')
  const address = `${window.location.origin}${API_BASE}/mcp`
  const setup = agentSetup(address, token)
  return (
    <section className="connect">
      <h3>{t.connect}</h3>
      <Segmented label={t.connect} value={tool} onChange={setTool} options={[{ value: 'claude', label: 'Claude Code' }, { value: 'codex', label: 'Codex' }, { value: 'other', label: t.other }]} />
      {tool === 'claude' && <><CopyField block label={t.runClaude} value={setup.claude} /><p className="field__hint">{t.claudeScope}</p></>}
      {tool === 'codex' && <><CopyField block label={t.codexFile} value={setup.codex} /><CopyField block label={t.unix} value={setup.unix} />
        <CopyField block label={t.windows} value={setup.windows} /><p className="field__hint">{t.codexAfter}</p></>}
      {tool === 'other' && <><p className="field__hint">{t.otherText}</p><CopyField block label={t.address} value={address} /><CopyField block label={t.header} value={setup.header} /></>}
      <p className="muted">{t.secret}</p>
    </section>
  )
}
