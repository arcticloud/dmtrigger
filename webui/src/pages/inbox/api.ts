/** Data helpers shared by the inbox and contacts pages. */
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { ApiError, call, request } from '../../client'
import { useLang, useMessages } from '../../i18n'
import { ownName } from '../../lib/base'
import { useErrorText, useResource } from '../../lib/data'
import type { Contact, Event, FailureReason, Field, Message, Tag, Thread, MediaKind } from '../../types'
import { T } from './texts'

type Query = Record<string, string | number | undefined>
type Named = Pick<Contact, 'username' | 'first_name'>

/** Every row of a paged list, up to `cap`. */
export async function loadAll<R>(path: string, signal?: AbortSignal, query: Query = {}, cap = 2000): Promise<R[]> {
  const rows: R[] = []
  while (rows.length < cap) {
    const page = await call<R[]>(path, { query: { ...query, limit: 200, offset: rows.length }, signal })
    rows.push(...page)
    if (page.length < 200) break
  }
  return rows
}

/** Runs `job` over `items`, a few at a time. */
export async function pool<A, B>(items: A[], job: (item: A) => Promise<B>, width = 4): Promise<B[]> {
  const out: B[] = new Array(items.length)
  let next = 0
  await Promise.all(Array.from({ length: Math.min(width, items.length) }, async () => {
    while (next < items.length) { const at = next++; out[at] = await job(items[at]) }
  }))
  return out
}

/** The name to show for a person. Ids are never names. */
export function usePersonName(): (person: Named | null | undefined) => string {
  const t = useMessages(T)
  return useCallback((person) => person?.first_name?.trim() || (person?.username ? `@${person.username}` : t.unnamed), [t])
}

/** Known refusals in the words of the panel; anything else goes to the shared texts. */
export function useProblem(): (error: unknown) => string {
  const t = useMessages(T)
  const fallback = useErrorText()
  return useCallback((error: unknown) => {
    if (error instanceof ApiError) {
      if (/window is closed/.test(error.message)) return t.errWindow
      if (/opted out/.test(error.message)) return t.errStop
      if (/has not agreed/.test(error.message)) return t.errConsent
      if (/has stopped the bot/.test(error.message)) return t.errBotStopped
      if (error.status === 404) return t.gone
      if (error.status === 409 && /already exists/.test(error.message)) return t.nameTaken
      if (error.status === 422) return t.errValue
    }
    return fallback(error)
  }, [t, fallback])
}

export interface Registry {
  tags: Tag[]
  fields: Field[]
  ready: boolean
  error: unknown
  tagName: (key: string) => string
  /** `known` replaces the loaded list when several tags are created in a row. */
  createTag: (name: string, known?: Tag[]) => Promise<Tag>
  reload: () => void
}

const LATIN: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z', и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p',
  р: 'r', с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'ts', ч: 'ch', ш: 'sh', щ: 'sch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
}
/** The server wants a latin key; the person only ever types a name. */
export function keyFor(name: string, taken: string[], fallback: string): string {
  const base = [...name.toLowerCase()].map((char) => LATIN[char] ?? char).join('').normalize('NFKD')
    .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32) || fallback
  let key = base
  for (let n = 2; taken.includes(key); n++) key = `${base}-${n}`
  return key
}

export function useRegistry(): Registry {
  const tags = useResource('tags', (signal) => loadAll<Tag>('/tags', signal))
  const fields = useResource('fields', (signal) => loadAll<Field>('/fields', signal))
  const { data: tagList, setData: setTags, reload: reloadTags } = tags
  const { data: fieldList, reload: reloadFields } = fields
  return useMemo(() => ({
    tags: tagList ?? [], fields: fieldList ?? [], ready: !!tagList && !!fieldList, error: tags.error ?? fields.error,
    tagName: (key) => tagList?.find((tag) => tag.key === key)?.name ?? key,
    createTag: async (name, known = tagList ?? []) => {
      const tag = await request<Tag>('POST', '/tags', { body: { key: keyFor(name, known.map((item) => item.key), 'tag'), name } })
      setTags((all) => [...(all ?? []), tag])
      return tag
    },
    reload: () => { reloadTags(); reloadFields() },
  }), [tagList, fieldList, tags.error, fields.error, setTags, reloadTags, reloadFields])
}

/** The conversation of a person; starts one when there is none. */
export async function threadOf(contactId: string): Promise<Thread> {
  const [found] = await call<Thread[]>('/inbox/threads', { query: { contact_id: contactId } })
  return found ?? request<Thread>('POST', '/inbox/threads', { body: { contact_id: contactId } })
}

export const isPaused = (thread: Thread, now: number) => !!thread.automation_paused_forever || (thread.automation_paused_until ?? 0) > now

/** Seconds, refreshed often enough for "5 more hours". */
export function useNow(every = 20_000): number {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now() / 1000), every)
    return () => window.clearInterval(timer)
  }, [every])
  return now
}

export function useMedia(query: string): boolean {
  const list = useMemo(() => window.matchMedia(query), [query])
  return useSyncExternalStore(useCallback((changed) => {
    list.addEventListener('change', changed)
    return () => list.removeEventListener('change', changed)
  }, [list]), () => list.matches)
}

/** Dates as messengers write them. */
export function useWhen() {
  const { lang } = useLang()
  const t = useMessages(T)
  return useMemo(() => {
    const days = (at: number) => Math.round((new Date().setHours(0, 0, 0, 0) - new Date(at * 1000).setHours(0, 0, 0, 0)) / 86_400_000)
    const show = (at: number, options: Intl.DateTimeFormatOptions) => new Date(at * 1000).toLocaleString(lang, options)
    const time = (at: number) => show(at, { hour: lang === 'ru' ? '2-digit' : 'numeric', minute: '2-digit' })
    const year = (at: number) => new Date(at * 1000).getFullYear() === new Date().getFullYear() ? undefined : 'numeric' as const
    return {
      time,
      /** For lists: 14:02, Yesterday, Mon, 3 Dec. */
      short: (at: number) => {
        const ago = days(at)
        return ago <= 0 ? time(at) : ago === 1 ? t.yesterday : ago < 7 ? show(at, { weekday: 'short' }) : show(at, { day: 'numeric', month: 'short', year: year(at) })
      },
      day: (at: number) => {
        const ago = days(at)
        return ago === 0 ? t.today : ago === 1 ? t.yesterday : show(at, { weekday: 'long', day: 'numeric', month: 'long', year: year(at) })
      },
    }
  }, [lang, t])
}

/** A message that has not reached the server yet. `key` stays the same for every attempt, so it can never arrive twice. */
export interface Outgoing { key: string; text: string; afterId: number; at: number; state: 'sending' | 'failed'; reason?: string; final?: boolean }

const OUTBOX = ownName('dmtrigger-outbox')
const DRAFTS = ownName('dmtrigger-drafts')
const read = <V,>(name: string): Record<string, V> => { try { return JSON.parse(sessionStorage.getItem(name) ?? '{}') as Record<string, V> } catch { return {} } }
const keep = (name: string, value: unknown) => { try { sessionStorage.setItem(name, JSON.stringify(value)) } catch { /* storage is full or off */ } }

// A reload in the middle of sending leaves the answer unknown: offer the safe retry.
let outbox: Record<string, Outgoing[]> = Object.fromEntries(Object.entries(read<Outgoing[]>(OUTBOX))
  .map(([id, list]) => [id, list.map((item) => ({ ...item, state: 'failed' as const }))]))
const watchers = new Set<() => void>()
const NONE: Outgoing[] = []
function change(threadId: number, edit: (list: Outgoing[]) => Outgoing[]) {
  outbox = { ...outbox, [threadId]: edit(outbox[threadId] ?? NONE) }
  keep(OUTBOX, outbox)
  watchers.forEach((watcher) => watcher())
}
export function useOutbox(threadId: number) {
  const list = useSyncExternalStore((changed) => { watchers.add(changed); return () => { watchers.delete(changed) } }, () => outbox[threadId] ?? NONE)
  return {
    list,
    put: (item: Outgoing) => change(threadId, (all) => all.some((one) => one.key === item.key) ? all.map((one) => one.key === item.key ? item : one) : [...all, item]),
    drop: (key: string) => change(threadId, (all) => all.filter((one) => one.key !== key)),
  }
}

const drafts = read<string>(DRAFTS)
export const draft = {
  get: (name: string) => drafts[name] ?? '',
  set: (name: string, text: string) => { if (text) drafts[name] = text; else delete drafts[name]; keep(DRAFTS, drafts) },
}

export function newKey(): string {
  return [...crypto.getRandomValues(new Uint8Array(16))].map((byte) => byte.toString(16).padStart(2, '0')).join('')
}

const PAGE = 100
/** Messages of one conversation: the latest ones first, earlier ones on demand, news by message id. */
export function useTranscript(threadId: number) {
  const path = `/inbox/threads/${threadId}/messages`
  const [state, setState] = useState<{ items: Message[]; hasOlder: boolean } | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [turn, setTurn] = useState(0)
  const current = useRef(state)
  current.current = state
  const alive = useRef<AbortSignal | null>(null)

  const merge = useCallback((news: Message[], hasOlder?: boolean) => setState((now) => {
    const byId = new Map(now?.items.map((item) => [item.id, item]))
    news.forEach((item) => byId.set(item.id, item))
    return { items: [...byId.values()].sort((a, b) => a.id - b.id), hasOlder: hasOlder ?? now?.hasOlder ?? false }
  }), [])
  /** One page back from the message `before`, or from the newest one. */
  const back = useCallback(async (before: number | undefined, signal: AbortSignal | undefined) => {
    const page = await call<Message[]>(path, { query: { order: 'desc', limit: PAGE, before }, signal })
    if (!signal?.aborted) merge(page, page.length === PAGE)
  }, [path, merge])

  useEffect(() => {
    const controller = new AbortController()
    alive.current = controller.signal
    setError(null)
    back(undefined, controller.signal).catch((reason: unknown) => { if (!controller.signal.aborted) setError(reason) })
    return () => controller.abort()
  }, [back, turn])

  const older = useCallback(async () => {
    const now = current.current
    if (now?.hasOlder) await back(now.items[0].id, alive.current ?? undefined)
  }, [back])

  /** Loads what came after the last known message and refreshes the ones still on their way. */
  const sync = useCallback(async () => {
    const now = current.current
    if (!now) return
    const pending = now.items.find((item) => item.status === 'queued')
    let after = Math.max(0, pending ? pending.id - 1 : now.items.at(-1)?.id ?? 0)
    for (;;) {
      const page = await call<Message[]>(path, { query: { after, limit: 200 }, signal: alive.current ?? undefined })
      merge(page)
      if (page.length < 200) return
      after = page.at(-1)!.id
    }
  }, [path, merge])

  return { items: state?.items, hasOlder: !!state?.hasOlder, error, retry: () => setTurn((value) => value + 1), older, sync, merge }
}

type Failure = Pick<Event, 'at'> & { meta: { reason?: FailureReason } }
/**
 * Which failure belongs to which message. An event names the person and the time but not the message, so a reason is given
 * only when it cannot be another one: a message cannot fail before it was written, and one event is one message.
 */
export function matchReasons(failed: Pick<Message, 'id' | 'created_at'>[], events: Failure[]): Map<number, FailureReason> {
  const known = new Map<number, FailureReason>()
  const left = new Map(failed.map((message) => [message.id, events.filter((event) => event.at >= message.created_at)]))
  for (let settled = true; settled;) {
    settled = false
    for (const [id, fits] of left) {
      const reasons = new Set(fits.map((event) => event.meta.reason))
      const [reason] = reasons
      if (reasons.size === 1 && reason) known.set(id, reason)
      if (fits.length !== 1) continue
      left.delete(id)
      left.forEach((others, other) => left.set(other, others.filter((event) => event !== fits[0])))
      settled = true
    }
  }
  return known
}

const NO_REASONS = new Map<number, FailureReason>()
/** Why messages of this person were not delivered, by message id. */
export function useReasons(contactId: string, items: Message[] | undefined): Map<number, FailureReason> {
  const failed = (items ?? []).filter((item) => item.direction === 'out' && item.status === 'failed')
  const found = useResource(failed.length ? `reasons:${contactId}:${failed.map((item) => item.id).join()}` : null, async (signal) => {
    const events: (Failure & Pick<Event, 'id' | 'contact_id'>)[] = []
    // A message waits for a week at most, then it expires instead of failing.
    const query = { type: 'message_failed', limit: 200, from: failed[0].created_at, to: failed.at(-1)!.created_at + 7 * 86400 }
    for (let after = 0, pages = 0; ; pages++) {
      // Thousands of failures at once: without all of them a reason would be a guess.
      if (pages === 10) return NO_REASONS
      const page = await call<typeof events>('/events', { query: { ...query, after }, signal })
      events.push(...page.filter((event) => event.contact_id === contactId))
      if (page.length < 200) return matchReasons(failed, events)
      after = page.at(-1)!.id
    }
  })
  const last = useRef(NO_REASONS)
  if (found.data) last.current = found.data
  return last.current
}

const MEDIA_WORDS = { image: 'mImage', audio: 'mAudio', video: 'mVideo', file: 'mFile' } as const

/** What came instead of words: one entry per kind, «Photo, 3» for several of them. */
export function mediaWords(t: Record<(typeof MEDIA_WORDS)[MediaKind], string>, media: MediaKind[]) {
  return [...new Set(media)].map((kind) => {
    const count = media.filter((one) => one === kind).length
    return { kind, words: count > 1 ? `${t[MEDIA_WORDS[kind]]}, ${count}` : t[MEDIA_WORDS[kind]] }
  })
}
