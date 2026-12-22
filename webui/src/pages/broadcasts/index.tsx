import { useState } from 'react'
import { Megaphone, Plus } from 'lucide-react'
import { ApiError, call } from '../../client'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { go, href, useRoute } from '../../lib/router'
import type { Broadcast } from '../../types'
import { Badge, Button, Dialog, Empty, Field, Input, Notice, PageHead, Skeleton, useFeedback } from '../../ui'
import { usePolling } from '../../ui/hooks'
import { Editor } from './Editor'
import { create, isPlanned, loadOne, loadRegistries, newInput, PATH, results, toForm, TONE, useAudienceText, useStatusWords } from './model'
import { BackLink, Meter } from './parts'
import { Results } from './Results'
import './broadcasts.css'

const M = messages({
  en: {
    title: 'Broadcasts', hint: 'One message to many people who have talked to you recently.', add: 'New broadcast',
    emptyTitle: 'Tell everyone at once', emptyText: 'A new lesson, a discount, a free spot tomorrow. Write one message, choose who gets it, and see who received it here.',
    nameTitle: 'New broadcast', name: 'What is it about?', nameHint: 'Only you see this name.', namePlaceholder: 'New lesson is out', next: 'Continue',
    sentAt: (at: string) => `Started ${at}`, planned: (at: string) => `Goes out ${at}`, draft: 'Not sent yet', cancelledAt: (at: string) => `Cancelled ${at}`, pausedPlan: (at: string) => `Was planned for ${at}`,
    of: (n: string, total: string, count: number) => `${n} of ${total} ${count === 1 ? 'person' : 'people'} got it`, nobody: 'Nobody could be reached', latest: 'Showing the latest 200 broadcasts.', none: 'There are no broadcasts yet',
    missing: 'This broadcast does not exist', missingText: 'It may belong to another account, or the link is wrong.',
  },
  ru: {
    title: 'Рассылки', hint: 'Одно сообщение сразу многим людям, которые недавно с вами общались.', add: 'Новая рассылка',
    emptyTitle: 'Расскажите всем сразу', emptyText: 'Вышел урок, началась скидка, освободилось место на завтра. Напишите одно сообщение, выберите, кому оно придёт, и посмотрите здесь, кто его получил.',
    nameTitle: 'Новая рассылка', name: 'О чём она?', nameHint: 'Это название видите только вы.', namePlaceholder: 'Вышел новый урок', next: 'Продолжить',
    sentAt: (at: string) => `Началась ${at}`, planned: (at: string) => `Уйдёт ${at}`, draft: 'Ещё не отправлена', cancelledAt: (at: string) => `Отменена ${at}`, pausedPlan: (at: string) => `Планировалась на ${at}`,
    of: (n: string, total: string, count: number) => `${plural(count, 'Получил', 'Получили', 'Получили')} ${n} из ${total}`, nobody: 'Написать было некому', latest: 'Показаны последние 200 рассылок.', none: 'Рассылок пока нет',
    missing: 'Такой рассылки нет', missingText: 'Возможно, она из другого аккаунта или в ссылке ошибка.',
  },
})

export default function BroadcastsPage() {
  const { path } = useRoute()
  return path[1] ? <One key={path[1]} id={path[1]} editing={path[2] === 'edit'} /> : <List />
}

function One({ id, editing }: { id: string; editing: boolean }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { canEdit } = useRole()
  const item = useResource(`broadcast:${id}`, (signal) => loadOne(id, signal))
  const known = useResource('registries', loadRegistries)
  const { data } = item
  usePolling(item.reload, 3000, data?.status === 'running' || data?.status === 'scheduled')
  const editable = canEdit && !!data && (data.status === 'draft' || (editing && isPlanned(data)))
  if (editable && (known.data || known.error)) {
    return <Editor broadcast={data} known={known.data ?? { segments: [], tags: [], fields: [] }} onSent={(next) => item.setData(next)} />
  }
  if (data && !editable) return <Results broadcast={data} known={known.data} late={editing && !!data.started_at} onChange={(next) => item.setData(next)} />
  const lost = item.error instanceof ApiError && [400, 404].includes(item.error.status)
  return (
    <div className="page">
      <BackLink />
      {lost ? <Empty icon={Megaphone} title={t.missing} text={t.missingText} />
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
  const [naming, setNaming] = useState(false)
  const list = useResource('broadcasts', (signal) => call<Broadcast[]>(PATH, { query: { limit: 200 }, signal }))
  const known = useResource('registries', loadRegistries)
  const shown = list.data
  usePolling(list.reload, 4000, !!shown?.some((item) => item.status === 'running' || item.status === 'scheduled'))
  const add = <Button variant="primary" icon={Plus} onClick={() => setNaming(true)}>{t.add}</Button>
  return (
    <div className="page">
      <PageHead title={t.title} hint={t.hint}>{canEdit && !!shown?.length && add}</PageHead>
      {list.error !== undefined && <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{errorText(list.error)}</Notice>}
      {!shown ? list.error === undefined && <div className="panel casts">{[0, 1, 2].map((row) => <div className="cast" key={row}><Skeleton height={42} /></div>)}</div>
        : shown.length === 0 ? <div className="panel">{canEdit ? <Empty icon={Megaphone} title={t.emptyTitle} text={t.emptyText}>{add}</Empty> : <Empty icon={Megaphone} title={t.none} />}</div>
          : <ul className="panel casts">{shown.map((item) => <li key={item.id}><Row item={item} known={known.data} /></li>)}</ul>}
      {list.data?.length === 200 && <p className="field__hint" style={{ marginTop: 12 }}>{t.latest}</p>}
      <NameDialog open={naming} onClose={() => setNaming(false)} />
    </div>
  )
}

function Row({ item, known }: { item: Broadcast; known?: Parameters<ReturnType<typeof useAudienceText>>[1] }) {
  const t = useMessages(M)
  const status = useStatusWords()
  const format = useFormat()
  const audienceText = useAudienceText()
  const { total, delivered } = results(item)
  const at = item.started_at ?? item.scheduled_at
  const when = item.status === 'draft' || !at ? t.draft
    : item.status === 'cancelled' && item.finished_at ? t.cancelledAt(format.dateTime(item.finished_at))
      : item.started_at ? t.sentAt(format.dateTime(at)) : item.status === 'paused' ? t.pausedPlan(format.dateTime(at)) : t.planned(format.dateTime(at))
  return (
    <a className="cast" href={href('broadcasts', item.id)}>
      <span className="cast__main"><strong className="truncate">{item.name}</strong><span className="truncate">{audienceText(toForm(item).audience, known)}</span></span>
      <span className="cast__when">{when}</span>
      <span className="cast__result">{total > 0 ? <>{t.of(format.number(delivered), format.number(total), delivered)}<Meter share={delivered / total} /></> : item.status === 'done' && t.nobody}</span>
      <Badge tone={TONE[item.status]}>{status[item.status]}</Badge>
    </a>
  )
}

function NameDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async () => {
    setBusy(true)
    try { go('broadcasts', (await create(newInput(name.trim()))).id) } catch (error) { toast(errorText(error), 'danger'); setBusy(false) }
  }
  return (
    <Dialog open={open} onClose={onClose} title={t.nameTitle}
      footer={<><Button variant="ghost" onClick={onClose}>{common.cancel}</Button><Button variant="primary" type="submit" form="cast-name" busy={busy} disabled={!name.trim()}>{t.next}</Button></>}>
      <form id="cast-name" onSubmit={(event) => { event.preventDefault(); if (name.trim()) void submit() }}>
        <Field label={t.name} hint={t.nameHint}>
          {(props) => <Input {...props} autoFocus maxLength={120} value={name} placeholder={t.namePlaceholder} onChange={(event) => setName(event.target.value)} />}
        </Field>
      </form>
    </Dialog>
  )
}
