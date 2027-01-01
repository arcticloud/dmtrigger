import { useState, type FormEvent } from 'react'
import { MessageSquareText, Tags as TagsIcon, Trophy } from 'lucide-react'
import { ApiError, NetworkError, call, callPage, request } from '../../client'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { ownName } from '../../lib/base'
import { useChannel } from '../../lib/channel'
import { useResource } from '../../lib/data'
import { go } from '../../lib/router'
import { Avatar, Badge, Button, Dialog, Empty, Field, Input, Notice, Select, Skeleton, Switch, useFeedback } from '../../ui'
import { threadOf, usePersonName, useProblem, type Registry } from '../inbox/api'

const winnersEn = (n: number) => `${n} ${n === 1 ? 'winner' : 'winners'}`
const winnersRu = (n: number) => `${n} ${plural(n, 'победитель', 'победителя', 'победителей')}`
const peopleEn = (n: number) => `${n} ${n === 1 ? 'person takes' : 'people take'} part`
const peopleRu = (n: number) => `${plural(n, 'Участвует', 'Участвуют', 'Участвуют')} ${n} ${plural(n, 'человек', 'человека', 'человек')}`

const D = messages({
  en: {
    title: 'Pick a winner', tag: 'Who takes part', tagHint: 'Everyone with this tag takes part.', choose: 'Choose a tag',
    count: 'How many winners', badCount: 'Enter a number from 1 to 100.', without: 'Leave out people with this tag', nobodyOut: 'Do not leave anyone out',
    previous: 'Leave out those who have already won with this tag',
    take: (n: number) => peopleEn(n), out: (n: number) => `${n} left out.`,
    nobody: 'Nobody takes part with these settings.', tooFew: 'There are fewer participants than winners. Choose fewer winners.',
    approval: 'MAX has to approve every contest and giveaway separately. Get the approval before you start one.',
    pick: 'Pick winners', result: 'Winners', again: 'New draw',
    took: (n: number) => `Took part: ${n}`, left: (n: number) => `Left out: ${n}`,
    write: 'Conversation', deleted: 'Deleted person', stop: 'Asked not to be written to', open: 'You can write now', closed: 'Cannot be written to yet',
    closedHint: 'A message can be sent only for a while after the person’s last message or tap. Wait until they write to you.',
    history: 'Earlier draws', of: (n: number, all: number) => `${winnersEn(n)} out of ${all}`, show: 'Show', more: 'Show more',
    noTags: 'No tags yet', noTagsText: 'Participants are collected with a tag. The giveaway flow adds it by itself, and you can also tag people in the contacts list.',
    lost: 'The server did not answer. Press the button again: if the winners have already been chosen, you will see the same ones.',
    readOnly: 'With this key you can only look. Sign in with a key that can make changes to pick winners.',
  },
  ru: {
    title: 'Выбрать победителя', tag: 'Кто участвует', tagHint: 'Участвуют все, у кого есть этот тег.', choose: 'Выберите тег',
    count: 'Сколько победителей', badCount: 'Введите число от 1 до 100.', without: 'Не брать людей с этим тегом', nobodyOut: 'Брать всех',
    previous: 'Не брать тех, кто уже выигрывал по этому тегу',
    take: (n: number) => peopleRu(n), out: (n: number) => `Не участвуют: ${n}.`,
    nobody: 'С такими настройками никто не участвует.', tooFew: 'Участников меньше, чем победителей. Уменьшите число победителей.',
    approval: 'Каждый конкурс и розыгрыш в MAX нужно отдельно согласовать с самим мессенджером. Сделайте это до начала розыгрыша.',
    pick: 'Выбрать победителей', result: 'Победители', again: 'Новый розыгрыш',
    took: (n: number) => `Участвовали: ${n}`, left: (n: number) => `Не участвовали: ${n}`,
    write: 'Переписка', deleted: 'Удалённый человек', stop: 'Просил ему не писать', open: 'Можно написать сейчас', closed: 'Написать пока нельзя',
    closedHint: 'Сообщение можно отправить только некоторое время после того, как человек написал или нажал кнопку. Подождите, пока он напишет вам.',
    history: 'Прошлые розыгрыши', of: (n: number, all: number) => `${winnersRu(n)} из ${all}`, show: 'Показать', more: 'Показать ещё',
    noTags: 'Тегов пока нет', noTagsText: 'Участников собирают тегом. Сценарий розыгрыша ставит его сам, а ещё тег можно добавить людям в списке контактов.',
    lost: 'Сервер не ответил. Нажмите кнопку ещё раз: если победители уже выбраны, вы увидите тех же самых.',
    readOnly: 'С этим ключом можно только смотреть. Чтобы выбрать победителей, войдите с ключом, который разрешает изменения.',
  },
})

export const drawTitle = messages({ en: { pick: D.en.title }, ru: { pick: D.ru.title } })

interface Draw {
  id: number; tag: string; title: string | null; created_at: number; winners_wanted: number; participants: number; excluded: number
}
interface Winner {
  place: number; id: string | null; username: string | null; first_name: string | null; opted_out: boolean; window_open: boolean
}
type DrawResult = Draw & { winners: Winner[] }

const PENDING = ownName('draw:pending')
const HISTORY = 10

/** The key of a request stays until the server answers, so that pressing again after a lost answer draws nothing new. */
function requestKey(intent: string): string {
  try {
    const kept = JSON.parse(sessionStorage.getItem(PENDING) ?? 'null') as { intent: string; key: string } | null
    if (kept?.intent === intent) return kept.key
  } catch { /* a broken record is replaced below */ }
  const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('')
  sessionStorage.setItem(PENDING, JSON.stringify({ intent, key }))
  return key
}

export function DrawDialog({ registry, onClose }: { registry: Registry; onClose: () => void }) {
  const t = useMessages(D)
  const common = useCommon()
  const format = useFormat()
  const problem = useProblem()
  const { channel } = useChannel()
  const { toast } = useFeedback()
  const [picked, setPicked] = useState('')
  const [count, setCount] = useState('1')
  const [without, setWithout] = useState('')
  const [previous, setPrevious] = useState(true)
  const [shown, setShown] = useState<DrawResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<unknown>(null)
  const [limit, setLimit] = useState(HISTORY)

  const tag = picked || (registry.tags.find((item) => item.key === 'giveaway') ?? registry.tags[0])?.key || ''
  const wanted = /^\d+$/.test(count) && Number(count) >= 1 && Number(count) <= 100 ? Number(count) : null
  const preview = useResource(tag ? `draw-preview:${tag}:${without}:${previous}` : null, (signal) =>
    call<{ participants: number; excluded: number }>('/draws/preview', {
      query: { tag, exclude_tag: without || null, exclude_previous: String(previous) }, signal,
    }))
  const history = useResource(`draws:${limit}`, (signal) => callPage<Draw>('/draws', { query: { limit }, signal }))
  const part = preview.data?.participants
  const forbidden = failure instanceof ApiError && failure.status === 403
  const ready = !!tag && wanted !== null && part !== undefined && !preview.loading && part >= wanted && !forbidden

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!ready || busy) return
    const body = { tag, count: wanted, exclude_previous: previous, ...(without ? { exclude_tag: without } : {}) }
    setBusy(true)
    setFailure(null)
    try {
      const made = await request<DrawResult>('POST', '/draws', { body, headers: { 'Idempotency-Key': requestKey(JSON.stringify(body)) } })
      sessionStorage.removeItem(PENDING)
      setShown(made)
      preview.reload()
      history.reload()
    } catch (error) {
      // An answer of the server means nothing was drawn; without an answer the key is kept.
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) sessionStorage.removeItem(PENDING)
      setFailure(error)
      preview.reload()
      history.reload()
    }
    setBusy(false)
  }
  const open = async (id: number) => {
    try { setShown(await call<DrawResult>(`/draws/${id}`)) } catch (error) { toast(problem(error), 'danger') }
  }
  const noTags = registry.ready && !registry.tags.length
  const nameOfDraw = (item: Draw) => item.title ?? registry.tagName(item.tag)

  return (
    <Dialog open onClose={onClose} title={shown ? t.result : t.title} footer={shown
      ? <><Button variant="ghost" onClick={() => { setShown(null); setFailure(null) }}>{t.again}</Button><Button onClick={onClose}>{common.close}</Button></>
      : <><Button variant="ghost" onClick={onClose}>{common.cancel}</Button>
        {!noTags && <Button variant="primary" type="submit" form="draw-form" icon={Trophy} busy={busy} disabled={!ready}>{t.pick}</Button>}</>}>
      {shown ? (
        <div className="draw draw--result" key={shown.id}>
          <p className="draw__facts muted">
            <span>{nameOfDraw(shown)}</span><span>{format.dateTime(shown.created_at)}</span>
            <span>{t.took(shown.participants)}</span>{shown.excluded > 0 && <span>{t.left(shown.excluded)}</span>}
          </p>
          <ol className="draw__winners">{shown.winners.map((winner) => <WinnerRow key={winner.place} winner={winner} />)}</ol>
          {shown.winners.some((winner) => winner.id && !winner.opted_out && !winner.window_open) && <p className="field__hint">{t.closedHint}</p>}
        </div>
      ) : (
        <div className="draw">
          {channel === 'max' && <Notice>{t.approval}</Notice>}
          {registry.error ? <Notice tone="danger" action={<Button size="s" onClick={registry.reload}>{common.retry}</Button>}>{problem(registry.error)}</Notice>
            : !registry.ready ? <Skeleton height={180} />
              : noTags ? <Empty icon={TagsIcon} title={t.noTags} text={t.noTagsText} />
                : (
                  <form id="draw-form" className="draw__form" onSubmit={(event) => void submit(event)}>
                    <Field label={t.tag} hint={t.tagHint}>{(props) => (
                      <Select {...props} value={tag} onChange={(event) => { setPicked(event.target.value); setFailure(null) }}>
                        {registry.tags.map((item) => <option key={item.key} value={item.key}>{item.name}</option>)}
                      </Select>
                    )}</Field>
                    <Field label={t.count} error={wanted === null ? t.badCount : null}>{(props) => (
                      <Input {...props} type="number" inputMode="numeric" min={1} max={100} value={count} onChange={(event) => { setCount(event.target.value); setFailure(null) }} />
                    )}</Field>
                    <Field label={t.without}>{(props) => (
                      <Select {...props} value={without} onChange={(event) => { setWithout(event.target.value); setFailure(null) }}>
                        <option value="">{t.nobodyOut}</option>
                        {registry.tags.filter((item) => item.key !== tag).map((item) => <option key={item.key} value={item.key}>{item.name}</option>)}
                      </Select>
                    )}</Field>
                    <Switch checked={previous} onChange={(next) => { setPrevious(next); setFailure(null) }} label={t.previous} />
                    <div aria-live="polite">
                      {preview.error ? <Notice tone="danger" action={<Button size="s" onClick={preview.reload}>{common.retry}</Button>}>{problem(preview.error)}</Notice>
                        : preview.data === undefined ? <Skeleton height={20} width={180} />
                          : <>
                            <p className="draw__count num"><b>{t.take(preview.data.participants)}</b>{preview.data.excluded > 0 && <span className="muted draw__out">{t.out(preview.data.excluded)}</span>}</p>
                            {preview.data.participants === 0 ? <Notice tone="warn">{t.nobody}</Notice>
                              : wanted !== null && preview.data.participants < wanted && <Notice tone="warn">{t.tooFew}</Notice>}
                          </>}
                    </div>
                    {!!failure && <Notice tone="danger">{forbidden ? t.readOnly : failure instanceof NetworkError ? t.lost : problem(failure)}</Notice>}
                  </form>
                )}
          {!!history.error && !preview.error && <Notice tone="danger" action={<Button size="s" onClick={history.reload}>{common.retry}</Button>}>{problem(history.error)}</Notice>}
          {!!history.data?.total && (
            <section className="draw__history">
              <h3>{t.history}</h3>
              <ul>{history.data.rows.map((item) => (
                <li key={item.id}>
                  <div className="truncate"><div className="truncate">{nameOfDraw(item)}</div><div className="faint num">{format.dateTime(item.created_at)} · {t.of(item.winners_wanted, item.participants)}</div></div>
                  <Button size="s" onClick={() => void open(item.id)}>{t.show}</Button>
                </li>
              ))}</ul>
              {history.data.total > history.data.rows.length && limit < 200 && <Button size="s" variant="ghost" onClick={() => setLimit(Math.min(200, limit + HISTORY * 5))}>{t.more}</Button>}
            </section>
          )}
        </div>
      )}
    </Dialog>
  )
}

function WinnerRow({ winner }: { winner: Winner }) {
  const t = useMessages(D)
  const nameOf = usePersonName()
  const problem = useProblem()
  const { toast } = useFeedback()
  const [busy, setBusy] = useState(false)
  const name = winner.id ? nameOf(winner) : t.deleted
  const write = async (id: string) => {
    setBusy(true)
    try { go('inbox', (await threadOf(id)).id) } catch (error) { toast(problem(error), 'danger'); setBusy(false) }
  }
  return (
    <li>
      <span className="draw__place num">{winner.place}</span>
      <Avatar name={name} face={winner.id ? { person: winner.id } : undefined} />
      <div className="draw__who">
        <div className="truncate">{name}</div>
        {winner.id && winner.first_name && winner.username && <div className="faint truncate">@{winner.username}</div>}
        {winner.id && (winner.opted_out ? <Badge tone="warn">{t.stop}</Badge> : winner.window_open ? <Badge tone="ok">{t.open}</Badge> : <Badge>{t.closed}</Badge>)}
      </div>
      {winner.id && <Button size="s" icon={MessageSquareText} busy={busy} aria-label={`${t.write}: ${name}`} title={t.write} onClick={() => void write(winner.id!)}><span className="draw__write">{t.write}</span></Button>}
    </li>
  )
}
