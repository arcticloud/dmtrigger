/** What the settings and the step "AI answer" ask the server about the model and the texts. */
import { call } from '../../client'
import type { AiExit } from '../../types'

export interface BotNotice { on: boolean; text: string | null }
/** GET /ai */
export interface AIState {
  configured: boolean
  model: string | null
  daily_limit: number | null
  used_today: number
  notice: BotNotice
}
export interface KnowledgeText { id: number; title: string; body: string; updated_at: number }
/** POST /ai/test */
export interface AITest {
  exit: AiExit
  answer: string | null
  reason: string | null
  http_status: number | null
  pieces: { knowledge_id: number; title: string; text: string }[]
}

export const loadAI = (signal: AbortSignal) => call<AIState>('/ai', { signal })
export const loadTexts = (signal: AbortSignal) => call<KnowledgeText[]>('/knowledge', { signal })
