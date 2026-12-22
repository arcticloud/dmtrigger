/** Questions before the first message and the menu in the chat: the form, its checks and the calls. */
import { ApiError, call, request } from '../../client'
import type { Flow, MessagingProfile, MessagingProfileInput } from '../../types'
import { linkProblem } from '../../ui/Message'

export const DRAFT = 'chat-menu'
export const LIMITS = { starters: { items: 4, text: 80 }, menu: { items: 5, text: 30 } } as const
export type Part = keyof typeof LIMITS
export type LineField = 'text' | 'flow' | 'url'

/** `id` ties a line to the button in chats that are already open. A new line has none until it is saved. */
export interface Line { key: string; id?: string; type: 'flow' | 'url'; text: string; flow: string; url: string }
export type Draft = Record<Part, Line[]>

const PATH = '/messaging-profile'
export const loadProfile = (signal?: AbortSignal) => call<MessagingProfile>(PATH, { signal })
export const saveProfile = (draft: Draft) => request<MessagingProfile>('PUT', PATH, { body: toInput(draft) })

/** Every flow: one that is absent from this list has been deleted. */
export async function loadFlows(signal: AbortSignal): Promise<Flow[]> {
  const flows: Flow[] = []
  for (;;) {
    const page = await call<Flow[]>('/flows', { query: { limit: 200, offset: flows.length }, signal })
    flows.push(...page)
    if (page.length < 200) return flows
  }
}

let counter = 0
export const newLine = (): Line => ({ key: `new-${Date.now()}-${counter++}`, type: 'flow', text: '', flow: '', url: '' })
export const toForm = ({ starters, menu }: MessagingProfile): Draft => ({
  starters: starters.map((item) => ({ key: item.id, id: item.id, type: 'flow', text: item.question, flow: item.flow_id, url: '' })),
  menu: menu.map((item) => ({ key: item.id, id: item.id, type: item.type, text: item.title, flow: item.type === 'flow' ? item.flow_id : '', url: item.type === 'url' ? item.url : '' })),
})

/** Text pasted from a page often brings line breaks and special spaces, which a button cannot hold. */
const tidy = (text: string) => text.replace(/\s+/g, ' ').trim()
export const size = (text: string) => [...text].length
const toInput = ({ starters, menu }: Draft): MessagingProfileInput => ({
  starters: starters.map(({ id, text, flow }) => ({ ...id && { id }, question: tidy(text), flow_id: flow })),
  menu: menu.map(({ id, type, text, flow, url }) => type === 'flow'
    ? { ...id && { id }, type, title: tidy(text), flow_id: flow } : { ...id && { id }, type, title: tidy(text), url: url.trim() }),
})

export type Problem = 'needText' | 'longText' | 'oddText' | 'template' | 'needFlow' | 'goneFlow' | 'needUrl' | 'badUrl' | 'httpsOnly' | 'refused'

/** `gone`: the flow behind the line is known to be deleted. The server applies the same rules. */
export function problemIn(line: Line, field: LineField, limit: number, gone: boolean): Problem | null {
  if (field === 'flow') return line.type !== 'flow' ? null : !line.flow ? 'needFlow' : gone ? 'goneFlow' : null
  if (field === 'url') return line.type === 'url' ? linkProblem(line.url) : null
  const text = tidy(line.text)
  if (!text) return 'needText'
  if (size(text) > limit) return 'longText'
  if (text.includes('{{')) return 'template'
  return /\p{C}/u.test(text) ? 'oddText' : null
}

export interface Refusal { part: Part; index: number; field: LineField | 'id'; problem: Problem }

const FIELDS: Record<string, Refusal['field']> = { question: 'text', title: 'text', flow_id: 'flow', url: 'url', id: 'id' }
const WORDS: [string, Problem][] = [
  ['at most', 'longText'], ['templates are not possible', 'template'], ['nonblank', 'oddText'], ['no such flow', 'goneFlow'],
  ['https', 'httpsOnly'], ['URL', 'badUrl'],
]

/** What a 422 answer says about single lines. Empty when it is about something else. */
export function refusals(error: unknown): Refusal[] {
  if (!(error instanceof ApiError) || error.code !== 'invalid_messaging_profile') return []
  return error.details.flatMap(({ path, message }) => {
    const [, part, index, name] = path.split('/')
    if ((part !== 'starters' && part !== 'menu') || !Object.hasOwn(FIELDS, name ?? '')) return []
    return [{ part, index: Number(index), field: FIELDS[name], problem: WORDS.find(([word]) => message.includes(word))?.[1] ?? 'refused' }]
  })
}
