/** Ready flows. The server keeps them (`src/dmtrigger/templates`), so the panel, the command line and agents offer the same ones. */
import { call } from '../../client'
import type { Field, FlowSpec } from '../../types'

export type Goal = 'leads' | 'sales' | 'followers' | 'chat'
export interface Param { key: string; kind: 'words' | 'text' | 'url'; label: string; default: string }
export interface Template {
  id: string
  title: string
  text: string
  goal: Goal
  /** What to write under the post. `[[key]]` stands for a parameter. */
  post: string
  params: Param[]
  /** A short version with one greeting, for the picture in the gallery. */
  spec: FlowSpec
}
export interface Built { spec: FlowSpec; tags: { key: string; name: string }[]; fields: Field[]; post: string }

export const loadTemplates = (lang: string, signal: AbortSignal) => call<Template[]>('/flow-templates', { query: { lang }, signal })
export const buildTemplate = (id: string, body: { lang: string; params: Record<string, string>; id?: string; greetings?: number }, signal?: AbortSignal) =>
  call<Built>(`/flow-templates/${id}`, { body, signal })
