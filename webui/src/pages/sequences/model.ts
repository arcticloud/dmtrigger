import { ApiError, call, request } from '../../client'
import { messages, plural, useMessages } from '../../i18n'
import type { Flow, Sequence, Subscription } from '../../types'
import { emptyMessage, fromDraft, messageReady, toDraft, type MessageDraft } from '../../ui/Message'

export const HOUR = 3600
export const DAY = 86400
/** Longest pause the server accepts between two messages. */
export const MAX_DELAY = 7 * DAY
export const PATH = '/sequences'

export interface StepDraft { id: string; delay: number; message: MessageDraft }
export interface Draft { name: string; steps: StepDraft[] }

const url = (key: string) => `${PATH}/${encodeURIComponent(key)}`
const membership = (contact: string, key: string) => `/contacts/${encodeURIComponent(contact)}${url(key)}`
export const loadAll = (signal: AbortSignal) => call<Sequence[]>(PATH, { query: { limit: 200 }, signal })
export const loadOne = (key: string, signal: AbortSignal) => call<Sequence>(url(key), { signal })
export const create = (body: Sequence) => request<Sequence>('POST', PATH, { body })
export const update = (body: Sequence) => request<Sequence>('PUT', url(body.key), { body })
export const remove = (key: string, stop: boolean) => request<{ deleted: boolean }>('DELETE', url(key), { query: { stop: String(stop) } })
export const check = (key: string, contact: string, signal: AbortSignal) => request<{ eligible: boolean; steps: Sequence['steps'] }>('POST', `${url(key)}/dry-run`, { body: { contact_id: contact }, signal })
export const join = (key: string, contact: string) => request<Subscription>('POST', membership(contact, key))
/** The person's latest pass through this sequence, if there was one. */
export const lastPass = (key: string, contact: string, signal: AbortSignal) =>
  call<(Subscription & { created_at: number })[]>(`/contacts/${encodeURIComponent(contact)}/sequences`, { query: { limit: 200 }, signal }).then((all) => all.find((pass) => pass.sequence_key === key) ?? null)
export const leave = (key: string, contact: string) => request<{ deleted: boolean }>('DELETE', membership(contact, key))

let counter = 0
export const newStep = (delay: number): StepDraft => ({ id: `new-${Date.now()}-${counter++}`, delay, message: emptyMessage() })
export const toForm = (sequence: Sequence): Draft => ({
  name: sequence.name, steps: sequence.steps.map((step, index) => ({ id: `step-${index}`, delay: step.delay_s, message: toDraft(step.message) })),
})
export const toSteps = (draft: Draft): Sequence['steps'] => draft.steps.map((step) => ({ delay_s: step.delay, message: fromDraft(step.message) }))
export const isReady = (draft: Draft) => !!draft.name.trim() && draft.steps.length > 0 && draft.steps.every((step) => messageReady(step.message))

const LETTERS: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z', и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r',
  с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'c', ч: 'ch', ш: 'sh', щ: 'sch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
}
/** A readable key for the address bar and the API; the tail keeps two sequences with one name apart. */
export function keyFor(name: string): string {
  const slug = [...name.toLowerCase()].map((char) => LETTERS[char] ?? char).join('').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 30)
  return `${slug || 'sequence'}-${Math.random().toString(36).slice(2, 6)}`.replace(/--+/g, '-')
}

/** Flows whose steps put people into this sequence. */
export const feeders = (flows: Flow[], key: string) => flows.filter((flow) => Object.values(flow.draft.nodes)
  .some((node) => node.type === 'action' && node.actions.some((action) => action.type === 'subscribe_sequence' && action.sequence === key)))

/** The published flows a refused deletion names. */
export const blockers = (error: unknown): { id: string; name: string }[] => error instanceof ApiError && error.code === 'used_by_flow'
  ? error.details.map(({ path, message }) => ({ id: path.replace('/flows/', ''), name: message })) : []

const M = messages({
  en: {
    now: 'Right away', minutes: (n: number) => n === 1 ? '1 minute' : `${n} minutes`, hours: (n: number) => n === 1 ? '1 hour' : `${n} hours`, days: (n: number) => n === 1 ? '1 day' : `${n} days`,
    count: (n: number) => n === 1 ? '1 message' : `${n} messages`,
  },
  ru: {
    now: 'Сразу', minutes: (n: number) => `${n} ${plural(n, 'минуту', 'минуты', 'минут')}`, hours: (n: number) => `${n} ${plural(n, 'час', 'часа', 'часов')}`, days: (n: number) => `${n} ${plural(n, 'день', 'дня', 'дней')}`,
    count: (n: number) => `${n} ${plural(n, 'сообщение', 'сообщения', 'сообщений')}`,
  },
})

/** "1 day 3 hours"; seconds are rounded to a minute because nobody plans them. */
export function useDuration() {
  const t = useMessages(M)
  const duration = (seconds: number) => {
    if (seconds < 30) return t.now
    const minutes = Math.round(seconds / 60)
    const parts = [[Math.floor(minutes / 1440), t.days], [Math.floor(minutes / 60) % 24, t.hours], [minutes % 60, t.minutes]] as const
    return parts.filter(([n]) => n > 0).map(([n, word]) => word(n)).join(' ')
  }
  return { duration, count: t.count }
}
