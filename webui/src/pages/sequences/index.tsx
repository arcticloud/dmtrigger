import { useState } from 'react'
import { Clock3, Plus } from 'lucide-react'
import { ApiError, call } from '../../client'
import { messages, useCommon, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { href, useRoute } from '../../lib/router'
import type { Flow, Sequence } from '../../types'
import { Badge, Button, Empty, Notice, PageHead, Skeleton, Switch, useFeedback } from '../../ui'
import { hasKeptDraft } from '../../ui/hooks'
import { BackLink, Editor, Reader } from './Editor'
import { feeders, loadAll, loadOne, update, useDuration } from './model'
import './sequences.css'

const M = messages({
  en: {
    title: 'Sequences', hint: 'Several messages that arrive by themselves, one after another, with pauses you choose.', add: 'New sequence',
    emptyTitle: 'Keep the conversation going', emptyText: 'Someone got your guide. Three hours later the bot asks if it helped, and the next day it offers a call. Write such messages once, and every new person gets them.',
    on: 'On', off: 'Off', length: (count: string, time: string) => `${count} over ${time}`, unsaved: 'Unsaved changes',
    from: (names: string) => `People come from: ${names}`, noSource: 'No flow brings people here yet',
    offTitle: 'Switch this sequence off?', offText: 'New people will not get in. Those who are in the middle leave the sequence when their next message is due, unless you switch it on again before that.', offAction: 'Switch off',
    missing: 'This sequence does not exist', missingText: 'The link may be wrong, or it belongs to another account.', turnedOn: 'The sequence is on', turnedOff: 'The sequence is off', none: 'There are no sequences yet',
  },
  ru: {
    title: 'Цепочки', hint: 'Несколько сообщений, которые приходят сами, одно за другим, с паузами на ваш выбор.', add: 'Новая цепочка',
    emptyTitle: 'Продолжайте разговор', emptyText: 'Человек получил ваш гайд. Через три часа бот спрашивает, помог ли он, а на следующий день предлагает созвониться. Вы пишете такие сообщения один раз, и их получает каждый новый человек.',
    on: 'Работает', off: 'Выключена', length: (count: string, time: string) => `${count} за ${time}`, unsaved: 'Есть несохранённые изменения',
    from: (names: string) => `Люди попадают сюда из: ${names}`, noSource: 'Пока ни один сценарий не ведёт сюда людей',
    offTitle: 'Выключить эту цепочку?', offText: 'Новые люди в неё не попадут. Те, кто сейчас на полпути, выйдут из неё, когда подойдёт время следующего сообщения, если до этого вы не включите её снова.', offAction: 'Выключить',
    missing: 'Такой цепочки нет', missingText: 'Возможно, в ссылке ошибка или цепочка из другого аккаунта.', turnedOn: 'Цепочка работает', turnedOff: 'Цепочка выключена', none: 'Цепочек пока нет',
  },
})

const loadFlows = (signal: AbortSignal) => call<Flow[]>('/flows', { query: { limit: 200 }, signal })

export default function SequencesPage() {
  const { path } = useRoute()
  const { canEdit } = useRole()
  if (!path[1] || (path[1] === 'new' && !canEdit)) return <List />
  return path[1] === 'new' ? <Editor key="new" sequence={null} flows={[]} /> : <One key={path[1]} id={path[1]} />
}

/** Switching off is asked about, because people in the middle lose the rest. */
export function useToggle(): (sequence: Sequence, active: boolean) => Promise<Sequence | null> {
  const t = useMessages(M)
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  return async (sequence, active) => {
    if (!active && !await confirm({ title: t.offTitle, text: t.offText, action: t.offAction, danger: true })) return null
    try {
      const next = await update({ ...sequence, active })
      toast(active ? t.turnedOn : t.turnedOff)
      return next
    } catch (error) { toast(errorText(error), 'danger'); return null }
  }
}

function One({ id }: { id: string }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const toggle = useToggle()
  const { canEdit } = useRole()
  const item = useResource(`sequence:${id}`, (signal) => loadOne(id, signal))
  const flows = useResource('flows', loadFlows)
  if (item.data) {
    const { data } = item
    if (!canEdit) return <Reader sequence={data} flows={flows.data} />
    return <Editor sequence={data} flows={flows.data} onSaved={item.setData} onToggle={async (active) => { const next = await toggle(data, active); if (next) item.setData(next) }} />
  }
  const lost = item.error instanceof ApiError && [400, 404, 422].includes(item.error.status)
  return (
    <div className="page">
      <BackLink />
      {lost ? <Empty icon={Clock3} title={t.missing} text={t.missingText} />
        : item.error !== undefined ? <Notice tone="danger" action={<Button size="s" onClick={item.reload}>{common.retry}</Button>}>{errorText(item.error)}</Notice>
          : <><Skeleton height={34} width={280} /><div className="compose" style={{ marginTop: 28 }}><Skeleton height={420} /><Skeleton height={300} /></div></>}
    </div>
  )
}

function List() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { canEdit } = useRole()
  const list = useResource('sequences', loadAll)
  const flows = useResource('flows', loadFlows)
  const replace = (next: Sequence) => list.setData((all) => all?.map((item) => item.key === next.key ? next : item))
  const add = <a className="btn btn--primary" href={href('sequences', 'new')}><Plus size={17} aria-hidden />{t.add}</a>
  return (
    <div className="page">
      <PageHead title={t.title} hint={t.hint}>{canEdit && !!list.data?.length && add}</PageHead>
      {list.error !== undefined && <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{errorText(list.error)}</Notice>}
      {!list.data ? list.error === undefined && <div className="panel chains">{[0, 1].map((row) => <div className="chain" key={row}><Skeleton height={42} /></div>)}</div>
        : list.data.length === 0 ? <div className="panel">{canEdit ? <Empty icon={Clock3} title={t.emptyTitle} text={t.emptyText}>{add}</Empty> : <Empty icon={Clock3} title={t.none} />}</div>
          : <ul className="panel chains">{list.data.map((item) => <Row key={item.key} item={item} flows={flows.data} onChange={replace} />)}</ul>}
    </div>
  )
}

function Row({ item, flows, onChange }: { item: Sequence; flows?: Flow[]; onChange: (next: Sequence) => void }) {
  const t = useMessages(M)
  const { duration, count } = useDuration()
  const toggle = useToggle()
  const { canEdit } = useRole()
  const [busy, setBusy] = useState(false)
  const active = item.active !== false
  const sources = flows && feeders(flows, item.key)
  const change = async (next: boolean) => { setBusy(true); const saved = await toggle(item, next); if (saved) onChange(saved); setBusy(false) }
  return (
    <li className="chain">
      <a href={href('sequences', item.key)}>
        <strong className="truncate">{item.name}</strong>
        <span>{t.length(count(item.steps.length), duration(item.steps.reduce((sum, step) => sum + step.delay_s, 0)))}{sources && <><br />{sources.length ? t.from(sources.map((flow) => flow.name).join(', ')) : t.noSource}</>}</span>
      </a>
      {canEdit ? <>
        {hasKeptDraft(`sequence:${item.key}`) && <Badge tone="warn">{t.unsaved}</Badge>}
        <Switch checked={active} disabled={busy} onChange={(next) => void change(next)} label={<span className="chain__state">{active ? t.on : t.off}</span>} />
      </> : <Badge tone={active ? 'ok' : undefined}>{active ? t.on : t.off}</Badge>}
    </li>
  )
}
