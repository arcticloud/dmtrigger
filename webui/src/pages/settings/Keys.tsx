import { useState } from 'react'
import { KeyRound, Plus } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { messages, useCommon, useFormat, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import type { TokenRecord } from '../../types'
import { Button, Dialog, Field, Input, Notice, Skeleton, useFeedback } from '../../ui'
import { CopyField } from '../../ui/CopyField'

const M = messages({
  en: {
    add: 'Create a key', name: 'Who or what is it for?', namePlaceholder: 'My phone, Zapier, assistant', can: 'What may it do?',
    read: 'Only look', readText: 'Sees flows, contacts, conversations and numbers. Cannot change or send anything.',
    write: 'Look and change', writeText: 'Also edits flows and contacts, answers people and sends broadcasts.',
    admin: 'Everything', adminText: 'Also connects Instagram and creates or closes keys. For you only.',
    readyTitle: 'Copy the key now', ready: 'The panel shows it once. If you lose it, close this key and create another one.', done: 'I have saved it', key: 'New access key',
    revoke: 'Close', revokeAction: 'Close the key', revokeTitle: (name: string) => `Close the key “${name}”?`, revokeText: 'Whoever uses it loses access at once. This cannot be undone.',
    mine: 'It was used just now, so it is probably the key you signed in with. You will have to sign in with another one.', revoked: 'The key is closed',
    used: (ago: string) => `last used ${ago}`, unused: 'not used yet', created: (at: string) => `created ${at}`, closedKeys: (n: number) => `Closed keys: ${n}`, closed: (at: string) => `closed ${at}`,
    forbidden: 'Only a key that can do everything shows and creates keys.',
  },
  ru: {
    add: 'Создать ключ', name: 'Для кого или для чего?', namePlaceholder: 'Мой телефон, Zapier, помощник', can: 'Что с ним можно делать?',
    read: 'Только смотреть', readText: 'Видны сценарии, контакты, диалоги и цифры. Менять и отправлять ничего нельзя.',
    write: 'Смотреть и менять', writeText: 'Ещё можно менять сценарии и контакты, отвечать людям и отправлять рассылки.',
    admin: 'Всё', adminText: 'Ещё можно подключать Instagram, создавать и закрывать ключи. Только для вас.',
    readyTitle: 'Скопируйте ключ сейчас', ready: 'Панель показывает его один раз. Если вы его потеряете, закройте этот ключ и создайте другой.', done: 'Ключ сохранён', key: 'Новый ключ доступа',
    revoke: 'Закрыть', revokeAction: 'Закрыть ключ', revokeTitle: (name: string) => `Закрыть ключ «${name}»?`, revokeText: 'Тот, кто им пользуется, сразу потеряет доступ. Вернуть этот ключ нельзя.',
    mine: 'Им пользовались только что, поэтому, скорее всего, с ним вошли вы. Придётся войти с другим ключом.', revoked: 'Ключ закрыт',
    used: (ago: string) => `последний раз ${ago}`, unused: 'ещё не использовался', created: (at: string) => `создан ${at}`, closedKeys: (n: number) => `Закрытые ключи: ${n}`, closed: (at: string) => `закрыт ${at}`,
    forbidden: 'Список ключей виден только с ключом, которому можно всё.',
  },
})

type Scope = TokenRecord['scopes'][number]
const SCOPES: Scope[] = ['read', 'write', 'admin']
const strongest = (record: TokenRecord): Scope => [...SCOPES].reverse().find((scope) => record.scopes.includes(scope)) ?? 'read'

export function Keys() {
  const t = useMessages(M)
  const common = useCommon()
  const format = useFormat()
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const list = useResource('tokens', (signal) => call<TokenRecord[]>('/tokens', { signal }))
  const [creating, setCreating] = useState(false)

  if (list.error instanceof ApiError && list.error.status === 403) return <Notice>{t.forbidden}</Notice>
  if (list.error !== undefined && !list.data) return <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{errorText(list.error)}</Notice>
  if (!list.data) return <Skeleton height={120} />

  const open = list.data.filter((record) => record.revoked_at == null)
  const closed = list.data.filter((record) => record.revoked_at != null)
  const revoke = async (record: TokenRecord) => {
    const fresh = record.last_used_at != null && Date.now() / 1000 - record.last_used_at < 120
    if (!await confirm({ title: t.revokeTitle(record.name), text: fresh ? `${t.revokeText} ${t.mine}` : t.revokeText, action: t.revokeAction, danger: true })) return
    try { await request('DELETE', `/tokens/${record.id}`); toast(t.revoked); list.reload() } catch (error) { toast(errorText(error), 'danger') }
  }
  return <>
    <ul className="keys">
      {open.map((record) => (
        <li key={record.id}>
          <KeyRound size={17} aria-hidden />
          <div><strong className="truncate">{record.name}</strong><span>{t[strongest(record)]}, {record.last_used_at ? t.used(format.ago(record.last_used_at)) : t.unused}, {t.created(format.date(record.created_at))}</span></div>
          <Button size="s" variant="ghost" onClick={() => void revoke(record)}>{t.revoke}</Button>
        </li>
      ))}
    </ul>
    <div><Button icon={Plus} onClick={() => setCreating(true)}>{t.add}</Button></div>
    {closed.length > 0 && <details className="more-info"><summary>{t.closedKeys(closed.length)}</summary>
      <ul className="keys">{closed.map((record) => <li key={record.id} data-closed><KeyRound size={17} aria-hidden /><div><strong className="truncate">{record.name}</strong><span>{t.closed(format.dateTime(record.revoked_at!))}</span></div></li>)}</ul></details>}
    <CreateKey open={creating} onClose={() => setCreating(false)} onCreated={list.reload} />
  </>
}

function CreateKey({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const [name, setName] = useState('')
  const [scope, setScope] = useState<Scope>('read')
  const [token, setToken] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const close = () => { setName(''); setScope('read'); setToken(null); setError(null); onClose() }
  const submit = async () => {
    setBusy(true)
    setError(null)
    try { setToken((await request<{ token: string }>('POST', '/tokens', { body: { name: name.trim(), scopes: [scope] } })).token); onCreated() } catch (reason) { setError(errorText(reason)) }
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
            <label key={id} className="scope"><input type="radio" name="scope" checked={scope === id} onChange={() => setScope(id)} /><span><strong>{t[id]}</strong><span>{t[`${id}Text`]}</span></span></label>
          ))}
        </fieldset>
      </form>
    </Dialog>
  )
}
