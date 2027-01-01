/** Who changed what, newest first and by day: changes made in the panel, through the API and on the server. */
import { useRef, useState } from 'react'
import { call } from '../../client'
import { messages, plural, useCommon, useFormat, useLang, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { href } from '../../lib/router'
import type { AuditEntry, AuditPage, Flow, TokenRecord, WordSummary } from '../../types'
import { Button, Notice, Skeleton, useFeedback } from '../../ui'
import { usePolling } from '../../ui/hooks'

const M = messages({
  en: {
    none: 'Nothing yet. When somebody publishes a flow or changes a setting, you will see it here.', more: 'Show more',
    today: 'Today', yesterday: 'Yesterday', open: '“', close: '”', number: (id: string) => `#${id}`,
    key: 'key', from: 'from the account', server: 'on the server', unknown: 'Action',
    times: (n: number, since: string) => `${n} times since ${since}`,
  },
  ru: {
    none: 'Пока здесь пусто. Когда кто-нибудь опубликует сценарий или изменит настройки, это появится в списке.', more: 'Показать ещё',
    today: 'Сегодня', yesterday: 'Вчера', open: '«', close: '»', number: (id: string) => `№ ${id}`,
    key: 'ключ', from: 'из аккаунта', server: 'на сервере', unknown: 'Действие',
    times: (n: number, since: string) => `${n} ${plural(n, 'раз', 'раза', 'раз')} с ${since}`,
  },
})

/** What was done, in words. The Russian sentences agree with the thing, so they fit anybody. */
const ACTIONS = messages({
  en: {
    'flow.save': (x: string) => `Saved the flow ${x}`, 'flow.publish': (x: string) => `Published the flow ${x}`,
    'flow.stop': (x: string) => `Stopped the flow ${x}`, 'flow.delete': (x: string) => `Deleted the flow ${x}`,
    'flow.import': (x: string) => `Added the flow ${x} from a file`,
    'word.save': (x: string) => `Saved a draft of the code word ${x}`, 'word.publish': (x: string) => `Published the code word ${x}`,
    'word.switch': (x: string) => `Switched the code word ${x} on or off`, 'word.discard': (x: string) => `Discarded the draft of the code word ${x}`,
    'key.create': (x: string) => `Created the key ${x}`, 'key.close': (x: string) => `Closed the key ${x}`,
    connection: 'Changed the Instagram connection', accounts: 'Changed the requests for new accounts', broadcast: 'Made changes to broadcasts', sequence: 'Made changes to sequences',
    settings: 'Changed the settings', contacts: 'Added or deleted contacts',
  },
  ru: {
    'flow.save': (x: string) => `Сценарий ${x} сохранён`, 'flow.publish': (x: string) => `Сценарий ${x} опубликован`,
    'flow.stop': (x: string) => `Сценарий ${x} остановлен`, 'flow.delete': (x: string) => `Сценарий ${x} удалён`,
    'flow.import': (x: string) => `Сценарий ${x} загружен из файла`,
    'word.save': (x: string) => `Черновик кодового слова ${x} сохранён`, 'word.publish': (x: string) => `Кодовое слово ${x} опубликовано`,
    'word.switch': (x: string) => `Кодовое слово ${x} включено или выключено`, 'word.discard': (x: string) => `Черновик кодового слова ${x} удалён`,
    'key.create': (x: string) => `Ключ ${x} создан`, 'key.close': (x: string) => `Ключ ${x} закрыт`,
    connection: 'Подключение к Instagram изменено', accounts: 'Изменения в заявках на новые аккаунты', broadcast: 'Изменения в рассылках', sequence: 'Изменения в цепочках',
    settings: 'Настройки изменены', contacts: 'Контакты добавлены или удалены',
  },
})

type Kind = 'flow' | 'word' | 'key'
/** Names by id for each kind of thing; null when that list was not needed or could not be read. `born` tells by the
 *  key of a code word since when the word of today is there, and whether it was ever published. */
export type Names = Record<Kind, Map<string, string> | null> & { born?: Map<string, { at?: number; live: boolean }> }
interface Shown extends AuditPage { names: Names }

const PAGE = 30
const HOLE = '\u0000'

/** The page after the rows already shown, with names for all of them. The journal itself holds ids only,
 *  and a list that cannot be read leaves the id in place of the name. */
export async function loadJournal(shown: AuditEntry[] = [], signal?: AbortSignal): Promise<Shown> {
  const page = await call<AuditPage>('/audit', { query: { limit: PAGE, before: shown[shown.length - 1]?.id }, signal })
  // A row whose time was raised meanwhile comes again: it is shown once, as it came last. The page stays at the end, so
  // that its last row is where the next one starts.
  const again = new Set(page.items.map((entry) => entry.id))
  const items = [...shown.filter((entry) => !again.has(entry.id)), ...page.items]
  const lookup = async <T,>(kind: Kind, path: string, pair: (row: T) => [string, string], query?: Record<string, number>) =>
    items.some((entry) => entry.action.startsWith(`${kind}.`))
      ? call<T[]>(path, { query, signal }).then((rows) => new Map(rows.map(pair)), () => null) : null
  const born: NonNullable<Names['born']> = new Map()
  const [flow, word, key] = await Promise.all([
    lookup<Flow>('flow', '/flows', (row) => [row.id, row.name.trim()], { limit: 200 }),
    lookup<WordSummary>('word', '/words', (row) => {
      born.set(row.key, { at: row.created_at, live: row.live })
      return [row.key, row.words[0] ?? '']
    }),
    lookup<TokenRecord>('key', '/tokens', (row) => [String(row.id), row.name]),
  ])
  return { items, more: page.more, names: { flow, word, key, born } }
}

/** The first page again. `asked` counts "Show more": a page requested before the last one would take the older rows away. */
export async function firstPage(asked: { current: number }, signal?: AbortSignal): Promise<Shown> {
  const before = asked.current
  const page = await loadJournal([], signal)
  // The data on the screen stays when a load fails, and nothing says so.
  if (asked.current !== before) throw new Error('late first page')
  return page
}

export function Journal() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const asked = useRef(0)
  const list = useResource('audit', (signal) => firstPage(asked, signal))
  const [busy, setBusy] = useState(false)
  // Not once older rows are open: a reload would take them away from under the reader.
  // Nor while a page is on its way: the next request would cut off a slow first one.
  usePolling(list.reload, 30_000, !busy && !list.loading && (list.data?.items.length ?? 0) <= PAGE)
  if (!list.data) {
    const retry = <Button size="s" className="journal__retry" onClick={list.reload}>{common.retry}</Button>
    return list.error === undefined ? <Skeleton height={160} /> : <Notice tone="danger" action={retry}>{errorText(list.error)}</Notice>
  }
  const { items, more, names } = list.data
  if (!items.length) return <p className="muted">{t.none}</p>
  const showMore = async () => {
    setBusy(true)
    asked.current += 1
    try {
      list.setData(await loadJournal(items))
    } catch (error) { toast(errorText(error), 'danger') }
    setBusy(false)
  }
  return <>
    <Days items={items} names={names} />
    {more && <div className="journal__more"><Button busy={busy} onClick={() => void showMore()}>{t.more}</Button></div>}
  </>
}

export function Days({ items, names, now = new Date() }: { items: AuditEntry[]; names: Names; now?: Date }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const dayOf = (at: number) => new Date(at * 1000).toDateString()
  const title = (at: number) => {
    if (dayOf(at) === now.toDateString()) return t.today
    if (dayOf(at) === new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1).toDateString()) return t.yesterday
    const date = new Date(at * 1000)
    const year = date.getFullYear() === now.getFullYear() ? undefined : 'numeric'
    return date.toLocaleDateString(lang, { day: 'numeric', month: 'long', year })
  }
  // A repeat raises the time of an older row, so the order of the server is not quite the order of the times.
  const days = new Map<string, AuditEntry[]>()
  for (const entry of [...items].sort((a, b) => b.at - a.at || b.id - a.id)) {
    const day = dayOf(entry.at)
    days.set(day, [...days.get(day) ?? [], entry])
  }
  return (
    <div className="journal">
      {[...days].map(([day, entries]) => (
        <section key={day}>
          <h3>{title(entries[0].at)}</h3>
          <ul>{entries.map((entry) => <Row key={entry.id} entry={entry} names={names} />)}</ul>
        </section>
      ))}
    </div>
  )
}

function Row({ entry, names }: { entry: AuditEntry; names: Names }) {
  const t = useMessages(M)
  const actions = useMessages(ACTIONS)
  const format = useFormat()
  const { action, object, at, first_at, times } = entry
  // Not an entry of the dictionary: what a channel renames there must not rename a flow or a key.
  const quoted = (text: string) => `${t.open}${text}${t.close}`
  const say = Object.hasOwn(actions, action) ? actions[action as keyof typeof actions] : null
  const kind = action.split('.')[0] as Kind
  const known = names[kind]
  // A discarded draft frees its key, so the word under it today may be another one than the row is about. A word never
  // published comes with the time of its last save, not of its creation: that does not tell which draft was discarded.
  const born = kind === 'word' && object !== null ? names.born?.get(object) : undefined
  const another = action === 'word.discard' ? !born?.live || born.at === undefined || born.at > first_at : (born?.at ?? 0) > at
  const name = object === null || another ? undefined : known?.get(object)
  const label = object === null ? '' : name ? quoted(name) : kind === 'key' ? t.number(object) : object
  // Nothing to open after a deletion, for a key, or when the list says the thing is gone.
  const deleted = action === 'flow.delete' || action === 'word.discard'
  const linked = object !== null && (kind === 'flow' || kind === 'word') && !deleted && !another && (!known || known.has(object))
  const thing = linked ? <a href={href(`${kind}s`, object)}>{label}</a> : label
  // The sentence is made around a hole, so that the name can be a link inside it.
  const [before, after = ''] = typeof say === 'function' ? say(HOLE).split(HOLE) : [say ?? '']
  const sameDay = new Date(first_at * 1000).toDateString() === new Date(at * 1000).toDateString()
  const since = sameDay ? format.time(first_at) : format.dateTime(first_at)
  return (
    <li>
      <time dateTime={new Date(at * 1000).toISOString()} title={format.dateTime(at)}>{format.time(at)}</time>
      <p>
        {say === null ? <>{t.unknown} <code>{action}</code> {label}</> : <>{before}{typeof say === 'function' && thing}{after}</>}
        <span>
          {entry.role === 'server' ? `, ${t.server}` : `, ${t.key}\u00a0${quoted(entry.name)}`}
          {entry.issuer && ` ${t.from} ${quoted(entry.issuer)}`}
          {times > 1 && <>, <span>{t.times(times, since)}</span></>}
        </span>
      </p>
    </li>
  )
}
