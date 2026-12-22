/** Numbers about flows, read the way a person tells them: started, got the message, tapped. */
import { call } from '../../client'
import type { Flow, FlowNodeSpec, FlowNodeStats, FlowSpec, FlowStatsDetail, Overview, TimePoint } from '../../types'

export interface Range { from: number; to: number }
export const DAY = 86400

/** Calendar days including today: 7 means today and the six days before it. */
export function lastDays(days: number, now = new Date()): Range {
  return { from: new Date(now.getFullYear(), now.getMonth(), now.getDate() - days + 1).getTime() / 1000, to: now.getTime() / 1000 }
}
export const daysIn = (range: Range) => Math.max(1, Math.round((range.to - range.from) / DAY + .4))
/** The same stretch of time right before, so a half-finished today is compared with a half-finished day. */
export function before(range: Range): Range {
  const shift = daysIn(range) * DAY
  return { from: range.from - shift, to: range.to - shift }
}

export const loadOverview = ({ from, to }: Range, signal: AbortSignal) =>
  call<Overview>('/analytics/overview', { query: { from, to }, signal })

/** One point a day in the time zone of this browser. */
export const loadSeries = ({ from, to }: Range, signal: AbortSignal) => call<TimePoint[]>('/analytics/timeseries', {
  query: { from, to, bucket: 'day', tz_offset_min: -new Date(to * 1000).getTimezoneOffset() }, signal,
})
export const loadFlowStats = (id: string, { from, to }: Range, signal: AbortSignal) =>
  call<FlowStatsDetail>(`/flows/${encodeURIComponent(id)}/stats`, { query: { from, to }, signal })

function nextOf(node: FlowNodeSpec): string[] {
  switch (node.type) {
    case 'end': return []
    case 'goto': return [node.target]
    case 'condition': return [...node.branches.map((branch) => branch.next), node.else]
    case 'randomizer': return node.variants.map((variant) => variant.next)
    case 'question': return node.else ? [node.next, node.else] : [node.next]
    case 'message': return [...buttonsOf(node).map((button) => button.next), ...(node.next ? [node.next] : [])]
    default: return typeof node.next === 'string' ? [node.next] : []        // a newer server may have steps without it
  }
}

/** Buttons whose press comes back to us. Instagram does not report taps on links. */
export function buttonsOf(node: FlowNodeSpec): { id: string; title: string; next: string }[] {
  if (node.type !== 'message') return []
  return node.blocks.flatMap((block) => {
    if (block.type === 'quick_replies') return block.replies
    const buttons = block.type === 'buttons' ? block.buttons : block.type === 'cards' ? block.cards.flatMap((card) => card.buttons ?? []) : []
    return buttons.flatMap((button) => button.type === 'postback' ? [button] : [])
  })
}

export function textOf(node: FlowNodeSpec): string {
  if (node.type === 'question') return node.text
  if (node.type !== 'message') return ''
  for (const block of node.blocks) {
    if (block.type === 'text') return block.text
    if (block.type === 'cards') return block.cards[0]?.title ?? ''
  }
  return ''
}

/** Steps in the order a person meets them; `through` decides whether to look behind a step. */
function walk(spec: FlowSpec, through: (node: FlowNodeSpec) => boolean): string[] {
  const seen = new Set<string>()
  const queue = [spec.entry]
  for (let id = queue.shift(); id !== undefined; id = queue.shift()) {
    const node = spec.nodes[id]
    if (!node || seen.has(id)) continue
    seen.add(id)
    if (through(node)) queue.push(...nextOf(node))
  }
  return [...seen]
}
const speaks = (node: FlowNodeSpec) => node.type === 'question' || (node.type === 'message' && node.delivery !== 'comment_reply')

export interface FlowNumbers {
  id: string
  /** `null` when the flow was deleted but its history is still here. */
  flow: Flow | null
  started: number
  /** People whose first message arrived, and how many of them tapped a button in it (`null`: it has no such button). */
  reached: number
  tapped: number | null
  delivered: number
  clicks: number
  errors: number
  steps: { id: string; node: FlowNodeSpec; stats: FlowNodeStats }[]
}

export function flowNumbers(overview: Overview, flows: Flow[]): FlowNumbers[] {
  const rows = new Map<string, Map<string, FlowNodeStats>>()
  for (const { flow_id, node_id, ...stats } of overview.funnel) {
    const nodes = rows.get(flow_id) ?? new Map<string, FlowNodeStats>()
    nodes.set(node_id ?? '', { ...stats, buttons: {} })
    rows.set(flow_id, nodes)
  }
  const none: FlowNodeStats = { visits: 0, delivered: 0, clicks: 0, errors: 0, buttons: {} }
  const known = new Map(flows.map((flow) => [flow.id, flow]))
  return [...new Set([...known.keys(), ...rows.keys()])].map((id) => {
    const flow = known.get(id) ?? null
    const nodes = rows.get(id) ?? new Map<string, FlowNodeStats>()
    const sum = (key: 'delivered' | 'clicks' | 'errors', ids: Iterable<string> = nodes.keys()) =>
      [...ids].reduce((total, node) => total + (nodes.get(node)?.[key] ?? 0), 0)
    const spec = flow?.draft
    const first = spec ? walk(spec, (node) => !speaks(node)).filter((node) => speaks(spec.nodes[node])) : []
    const answerable = !!spec && first.some((node) => buttonsOf(spec.nodes[node]).length > 0)
    const started = nodes.get(spec?.entry ?? '')?.visits ?? Math.max(0, ...[...nodes.values()].map((node) => node.visits))
    return {
      id, flow, started,
      reached: Math.min(started, spec ? sum('delivered', first) : sum('delivered')),
      tapped: answerable ? sum('clicks', first) : null,
      delivered: sum('delivered'), clicks: sum('clicks'), errors: sum('errors'),
      steps: spec ? walk(spec, () => true).filter((node) => speaks(spec.nodes[node]))
        .map((node) => ({ id: node, node: spec.nodes[node], stats: nodes.get(node) ?? none })) : [],
    }
  }).sort((a, b) => b.started - a.started)
}
