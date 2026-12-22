/** Everything the broadcast screens share: API calls, audience, numbers and the words for a status. */
import { call, request } from '../../client'
import { messages, plural, useFormat, useMessages } from '../../i18n'
import type { Broadcast, BroadcastInput, BroadcastStatus, Field, Segment, Tag } from '../../types'
import { buttonReady, fromDraft, textProblem, toDraft, type MessageDraft } from '../../ui/Message'

export interface DryRun { matched: number; eligible: number; excluded: number }
export interface Audience { segment: string | null; tags: string[]; fields: Record<string, unknown>; q?: string }
export interface Draft { name: string; message: MessageDraft; audience: Audience }
export interface Registries { segments: Segment[]; tags: Tag[]; fields: Field[] }

export const PATH = '/broadcasts'
export const loadOne = (id: string, signal?: AbortSignal) => call<Broadcast>(`${PATH}/${encodeURIComponent(id)}`, { signal })
export const create = (body: BroadcastInput) => request<Broadcast>('POST', PATH, { body })
export const save = (id: number, body: BroadcastInput) => request<Broadcast>('PUT', `${PATH}/${id}`, { body })
export const remove = (id: number) => request<{ deleted: boolean }>('DELETE', `${PATH}/${id}`)
export const act = (id: number, action: 'pause' | 'resume' | 'cancel') => request<Broadcast>('POST', `${PATH}/${id}/${action}`)
export const schedule = (id: number, at: number) => request<Broadcast>('POST', `${PATH}/${id}/schedule`, { body: { at } })
export const dryRun = (id: number, signal?: AbortSignal) => request<DryRun>('POST', `${PATH}/${id}/dry-run`, { signal })

export async function loadRegistries(signal: AbortSignal): Promise<Registries> {
  const [segments, tags, fields] = await Promise.all([
    call<Segment[]>('/segments', { signal }), call<Tag[]>('/tags', { signal }), call<Field[]>('/fields', { signal }),
  ])
  return { segments, tags, fields }
}

/** The API stores a draft only with some text, so an unwritten message is saved as one ellipsis. */
const UNWRITTEN = '…'
export const newInput = (name: string): BroadcastInput => ({ name, message: { text: UNWRITTEN }, filters: { optin: 'in' } })

export function toForm(broadcast: Broadcast): Draft {
  const spec = broadcast.spec
  const message = spec ? toDraft(spec.message) : { text: '', buttons: [] }
  const { tags = [], fields = {}, q } = spec?.filters ?? {}
  return {
    name: broadcast.name, message: message.text === UNWRITTEN ? { ...message, text: '' } : message,
    audience: { segment: spec?.segment ?? null, tags, fields, ...(q ? { q } : {}) },
  }
}

/** Until the first message goes out the text, the people and the time can be changed. */
export const isPlanned = (item: Broadcast) => (item.status === 'scheduled' || item.status === 'paused') && !item.started_at

/** What can be stored right now: unfinished buttons wait in the browser. `null` when the server would refuse the text. */
export function toInput(draft: Draft, savedName: string): BroadcastInput | null {
  const problem = textProblem(draft.message)
  if (problem && problem !== 'needText') return null
  const { segment, tags, q } = draft.audience
  // A condition without a value yet is still being typed.
  const fields = Object.fromEntries(Object.entries(draft.audience.fields).filter(([, value]) => value !== ''))
  return {
    name: draft.name.trim() || savedName,
    message: fromDraft({ text: problem ? UNWRITTEN : draft.message.text, buttons: draft.message.buttons.filter(buttonReady) }),
    segment,
    // Only people who agreed can be reached, so "everyone" already means them.
    filters: { optin: 'in', ...(tags.length ? { tags } : {}), ...(Object.keys(fields).length ? { fields } : {}), ...(q ? { q } : {}) },
  }
}

export interface Results { total: number; delivered: number; waiting: number; failed: number; unconfirmed: number; cancelled: number }
export function results({ stats = {} }: Broadcast): Results {
  const { recipients: total = 0, delivered = 0, pending: waiting = 0, failed = 0, unconfirmed = 0 } = stats
  // The server counts cancelled messages only among the recipients.
  return { total, delivered, waiting, failed, unconfirmed, cancelled: total - delivered - waiting - failed - unconfirmed }
}

const M = messages({
  en: {
    draft: 'Draft', scheduled: 'Scheduled', running: 'Sending', paused: 'Paused', done: 'Sent', cancelled: 'Cancelled', failed: 'Stopped by an error',
    everyone: 'Everyone who agreed to messages', gone: 'a deleted segment', found: (q: string) => `found by “${q}”`,
    tagged: (names: string) => `tagged ${names}`, yes: 'yes', no: 'no', noName: 'Untitled',
    people: (n: number, s: string) => `${s} ${n === 1 ? 'person' : 'people'}`,
  },
  ru: {
    draft: 'Черновик', scheduled: 'Запланирована', running: 'Отправляется', paused: 'На паузе', done: 'Отправлена', cancelled: 'Отменена', failed: 'Остановлена из-за ошибки',
    everyone: 'Все, кто согласился на сообщения', gone: 'удалённый сегмент', found: (q: string) => `по запросу «${q}»`,
    tagged: (names: string) => `с меткой ${names}`, yes: 'да', no: 'нет', noName: 'Без названия',
    people: (n: number, s: string) => `${s} ${plural(n, 'человек', 'человека', 'человек')}`,
  },
})

export const TONE: Partial<Record<BroadcastStatus, 'ok' | 'warn' | 'danger' | 'info'>> = { scheduled: 'info', running: 'info', paused: 'warn', done: 'ok', failed: 'danger' }
export const useStatusWords = () => useMessages(M)

export function usePeople(): (n: number) => string {
  const t = useMessages(M)
  const format = useFormat()
  return (n) => t.people(n, format.number(n))
}

export function useAudienceText(): (audience: Audience, known?: Registries) => string {
  const t = useMessages(M)
  return ({ segment, tags, fields, q }, known) => {
    const parts = [
      ...(segment ? [known ? known.segments.find((item) => item.key === segment)?.name ?? t.gone : segment] : []),
      ...(tags.length ? [t.tagged(tags.map((key) => `“${known?.tags.find((tag) => tag.key === key)?.name ?? key}”`).join(', '))] : []),
      ...Object.entries(fields).map(([key, value]) =>
        `${known?.fields.find((field) => field.key === key)?.name ?? key}: ${typeof value === 'boolean' ? (value ? t.yes : t.no) : String(value)}`),
      ...(q ? [t.found(q)] : []),
    ]
    const text = parts.join(', ')
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : t.everyone
  }
}
