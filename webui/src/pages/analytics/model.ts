/** Numbers about flows, read the way a person tells them: started, got the message, tapped. */
import { call } from '../../client'
import type { Flow, FlowNodeSpec, FlowNodeStats, FlowSpec, FlowStatsDetail, Overview, TimePoint } from '../../types'

export interface Range { from: number; to: number }
export const DAY = 86400

/** Calendar days including today: 7 means today and the six days before it. */
export function lastDays(days: number, now = new Date()): Range {
  return { from: new Date(now.getFullYear(), now.getMonth(), now.getDate() - days + 1).getTime() / 1000, to: now.getTime() / 1000 }
}
const midnight = (at: number) => new Date(at * 1000).setHours(0, 0, 0, 0) / 1000
/** Calendar days it touches: seven an hour after midnight too. A day of a clock change is 23 or 25 hours long, hence the rounding. */
export const daysIn = (range: Range) => Math.max(1, Math.round((midnight(range.to - .001) - midnight(range.from)) / DAY) + 1)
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
    case 'ai_answer': return [node.answered, node.unsure, node.failed].filter((next) => next !== undefined)
    case 'booking': return [node.booked, node.none, node.timeout].filter((id) => id !== undefined)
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

/** Buttons that open a page. They are counted only while the server is told to do it. */
export function linksOf(node: FlowNodeSpec): { id: string; title: string }[] {
  if (node.type !== 'message') return []
  return node.blocks.flatMap((block) => block.type === 'buttons' ? block.buttons : block.type === 'cards' ? block.cards.flatMap((card) => card.buttons ?? []) : [])
    .flatMap((button) => button.type === 'url' ? [button] : [])
}

export function textOf(node: FlowNodeSpec): string {
  if (node.type === 'question') return node.text
  if (node.type === 'booking') return node.manage_text ?? node.day_text ?? ''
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

/** Random splits with something to compare, in the order a person meets them. */
export const splitsOf = (spec: FlowSpec) => walk(spec, () => true).filter((id) => { const node = spec.nodes[id]; return node.type === 'randomizer' && node.variants.length > 1 })
/** Steps from `start` on, nearest first. A loop back to the split `stop` ends there: behind it all the ways are open again. */
const onward = (spec: FlowSpec, start: string, stop: string) => walk({ ...spec, entry: start }, (node) => node !== spec.nodes[stop]).filter((id) => id !== stop)

/** Template names inside a snippet read as a gap to fill in, not as code. */
export const snippet = (text: string) => text.replace(/\{\{.*?\}\}/g, '…')
const short = (text: string) => { const line = snippet(text).replace(/\s+/g, ' ').trim(); return line.length > 44 ? `${line.slice(0, 43).trimEnd()}…` : line }
const firstMessage = (spec: FlowSpec, start: string) => walk({ ...spec, entry: start }, (node) => !speaks(node)).find((id) => speaks(spec.nodes[id]))
/** What the person reads first on this way. */
export const firstWords = (spec: FlowSpec, start: string) => { const id = firstMessage(spec, start); return id ? snippet(textOf(spec.nodes[id])) : '' }

/** `id` goes to the server; `text` is the title, the tag key or the beginning of the text. */
export interface Goal { id: string; kind: 'press' | 'anyPress' | 'link' | 'tag' | 'message' | 'question' | 'ai' | 'finish'; text: string }

/**
 * What the ways of a split can be compared by, nearest first. Every goal can be reached on each way, otherwise one of them would lose by design.
 * Buttons with the same title that stand on different ways are one goal.
 */
export function goalsBehind(spec: FlowSpec, split: string, counted: boolean): Goal[] {
  const node = spec.nodes[split]
  if (node?.type !== 'randomizer') return []
  const ways = node.variants.map((variant) => onward(spec, variant.next, split))
  const onEvery = (ids: string[]) => ways.every((way) => ids.some((id) => way.includes(id)))
  const steps = onward({ ...spec, nodes: { ...spec.nodes, ' ': { ...node } } }, ' ', split).filter((id) => id !== ' ')
  const goals: Goal[] = []
  const add = (goal: Goal) => { if (!goals.some((item) => item.id === goal.id)) goals.push(goal) }
  const buttons = (kind: 'press' | 'link', list: (node: FlowNodeSpec) => { id: string; title: string }[]) => {
    const all = steps.flatMap((step) => list(spec.nodes[step]).map((button) => ({ step, title: button.title, id: `${step}/${button.id}` })))
    const prefix = kind === 'press' ? 'button:' : 'link:'
    for (const button of all) {
      const same = all.filter((item) => item.title === button.title && !onEvery([item.step]))
      if (onEvery([button.step])) add({ id: prefix + button.id, kind, text: all.some((item) => item !== button && item.title === button.title) ? `${button.title}» · «${short(textOf(spec.nodes[button.step]))}` : button.title })
      else if (same.length <= 50 && onEvery(same.map((item) => item.step))) add({ id: prefix + same.map((item) => item.id).join(), kind, text: button.title })
    }
  }
  buttons('press', buttonsOf)
  const first = node.variants.map((variant) => { const id = firstMessage(spec, variant.next); return id ? buttonsOf(spec.nodes[id]).map((button) => `${id}/${button.id}`) : [] })
  const any = [...new Set(first.flat())]
  const pressed = (goal: Goal) => goal.id.slice('button:'.length).split(',')
  if (first.every((list) => list.length) && any.length <= 50 && !goals.some((goal) => pressed(goal).sort().join() === [...any].sort().join()))
    goals.splice(goals[0] && pressed(goals[0]).every((id) => any.includes(id)) ? 1 : 0, 0, { id: `button:${any.join()}`, kind: 'anyPress', text: '' })
  if (counted) buttons('link', linksOf)
  const givers = steps.flatMap((step) => { const item = spec.nodes[step]; return item.type === 'action' ? item.actions.flatMap((action) => action.type === 'add_tag' ? [{ step, tag: action.tag }] : []) : [] })
  for (const { tag } of givers) if (onEvery(givers.filter((item) => item.tag === tag).map((item) => item.step))) add({ id: `tag:${tag}`, kind: 'tag', text: tag })
  for (const step of steps) if (speaks(spec.nodes[step]) && onEvery([step])) add({ id: `step:${step}`, kind: spec.nodes[step].type === 'question' ? 'question' : spec.nodes[step].type === 'ai_answer' ? 'ai' : 'message', text: short(textOf(spec.nodes[step])) })
  return [...goals, { id: 'finish', kind: 'finish', text: '' }]
}
const speaks = (node: FlowNodeSpec) => node.type === 'question' || node.type === 'ai_answer' || node.type === 'booking' || (node.type === 'message' && node.delivery !== 'comment_reply')

export interface FlowNumbers {
  id: string
  /** `null` when the flow was deleted but its history is still here. */
  flow: Flow | null
  started: number
  /** People whose first message arrived, and how many of them tapped a button in it (`null`: it has no such button). */
  reached: number
  tapped: number | null
  /** People who opened a link, whenever it was sent, and how many of them are among `started`. */
  opened: number
  openedOfStarted: number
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
  return [...new Set([...known.keys(), ...rows.keys(), ...Object.keys(overview.opened ?? {})])].map((id) => {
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
      opened: overview.opened?.[id]?.people ?? 0, openedOfStarted: Math.min(started, overview.opened?.[id]?.of_started ?? 0),
      delivered: sum('delivered'), clicks: sum('clicks'), errors: sum('errors'),
      steps: spec ? walk(spec, () => true).filter((node) => speaks(spec.nodes[node]))
        .map((node) => ({ id: node, node: spec.nodes[node], stats: nodes.get(node) ?? none })) : [],
    }
  }).sort((a, b) => b.started - a.started || b.opened - a.opened)
}
