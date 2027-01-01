/**
 * The editor's working copy of a FlowSpec and every pure change to it.
 *
 * People never think about "end" nodes, so the working copy has none: a connector without a target is an empty string and
 * means "the conversation stops here". `open` turns a stored document into that form, `seal` turns it back into a valid one,
 * and `sealDraft` does the same but leaves a button or a jump that leads nowhere as it is, so that the server sees the gap too.
 */
import type {
  AiExit, Button, Card, FlowNodeSpec, FlowSpec, MessageBlock, QuickReply, Trigger, TriggerType,
} from '../../types'
import type { T } from './text'

export type Step = FlowNodeSpec
export type StepType = Step['type']
export type StepOf<T extends StepType> = Extract<Step, { type: T }>
export type MessageStep = StepOf<'message'>
export type Point = { x: number; y: number }
/** `next`, `else`, `target`, `press:<button id>`, `branch:<n>`, `variant:<n>` or a way out of an AI answer or a booking (`booked`, `none`, `timeout`). */
export type Slot = string
export interface Link { slot: Slot; target: string }

const id4 = () => {
  const bytes = crypto.getRandomValues(new Uint8Array(5))
  return [...bytes].map((byte) => (byte % 36).toString(36)).join('')
}
export function freshId(prefix: string, taken: (id: string) => boolean = () => false): string {
  for (;;) {
    const id = `${prefix}_${id4()}`
    if (!taken(id)) return id
  }
}

/* ---------- message parts ---------- */

export const blockOf = <T extends MessageBlock['type']>(step: MessageStep, type: T) =>
  step.blocks.find((block) => block.type === type) as Extract<MessageBlock, { type: T }> | undefined

export const textOf = (step: MessageStep) => blockOf(step, 'text')?.text ?? ''
/** Every wording the message can be sent with. */
export const textsOf = (step: MessageStep) => [textOf(step), ...blockOf(step, 'text')?.variants ?? []]
export const buttonsOf = (step: MessageStep): Button[] => blockOf(step, 'buttons')?.buttons ?? []
export const repliesOf = (step: MessageStep): QuickReply[] => blockOf(step, 'quick_replies')?.replies ?? []
export const cardsOf = (step: MessageStep): Card[] => blockOf(step, 'cards')?.cards ?? []
export const isPublicReply = (step: Step | undefined): step is MessageStep => step?.type === 'message' && step.delivery === 'comment_reply'

export interface MessageParts { text: string; variants: string[]; image?: string; buttons: Button[]; replies: QuickReply[]; cards: Card[] }
export const partsOf = (step: MessageStep): MessageParts => ({
  text: textOf(step), variants: blockOf(step, 'text')?.variants ?? [], image: blockOf(step, 'image')?.url, buttons: buttonsOf(step), replies: repliesOf(step), cards: cardsOf(step),
})
export function withParts(step: MessageStep, change: Partial<MessageParts>): MessageStep {
  const parts = { ...partsOf(step), ...change }
  const others = step.blocks.filter((block) => !['text', 'image', 'buttons', 'quick_replies', 'cards'].includes(block.type))
  if (parts.cards.length) return { ...step, blocks: [{ type: 'cards', cards: parts.cards }, ...others] }
  const blocks: MessageBlock[] = [{ type: 'text', text: parts.text, ...(parts.variants.length ? { variants: parts.variants } : {}) }]
  if (parts.image !== undefined) blocks.push({ type: 'image', url: parts.image })
  if (parts.buttons.length) blocks.push({ type: 'buttons', buttons: parts.buttons })
  else if (parts.replies.length) blocks.push({ type: 'quick_replies', replies: parts.replies })
  return { ...step, blocks: [...blocks, ...others] }
}

/** Everything a person can tap that leads to another step. */
export function pressesOf(step: MessageStep): { id: string; title: string; next: string }[] {
  const from = (buttons: Button[] = []) => buttons.flatMap((button) => button.type === 'postback' ? [button] : [])
  return [...from(buttonsOf(step)), ...repliesOf(step), ...cardsOf(step).flatMap((card) => from(card.buttons))]
}
export const waitsForPress = (step: Step | undefined) => step?.type === 'message' && pressesOf(step).length > 0

/* ---------- questions about a link ---------- */

/** `link.<step id>.<button id>` asks whether the person has opened the link of that button. */
export const LINK = 'link.'
/** Every button with a link; `from` is the text it is shown with. */
export const linkButtons = (spec: FlowSpec): { key: string; title: string; from: string }[] => Object.entries(spec.nodes).flatMap(([id, step]) => {
  if (step.type !== 'message') return []
  const rows = [{ from: textOf(step), buttons: buttonsOf(step) }, ...cardsOf(step).map((card) => ({ from: card.title, buttons: card.buttons ?? [] }))]
  return rows.flatMap(({ from, buttons }) => buttons.flatMap((button) => button.type === 'url' ? [{ key: `${id}.${button.id}`, title: button.title.trim(), from }] : []))
})
/** The buttons the conditions ask about, without those that are gone. */
export function askedLinks(spec: FlowSpec): string[] {
  const asked = new Set(Object.values(spec.nodes).flatMap((step) => step.type === 'condition' ? step.branches.map(({ when }) => when.field) : []))
  return linkButtons(spec).map(({ key }) => key).filter((key) => asked.has(LINK + key))
}

/** `payment.<product id>` asks whether the person has paid for the product. */
export const PAYMENT = 'payment.'
export const askedProducts = (spec: FlowSpec): string[] => [...new Set(Object.values(spec.nodes).flatMap((step) => step.type === 'condition'
  ? step.branches.flatMap(({ when }) => when.field.startsWith(PAYMENT) && when.field !== PAYMENT ? [when.field.slice(PAYMENT.length)] : []) : []))]

/* ---------- bookings ---------- */

/** `booking.<service>.active` asks whether the person has a booking ahead, `booking.<service>.starts_at_text` is its time. */
export const BOOKING = 'booking.'
export const bookedAt = (service: string) => `${BOOKING}${service}.starts_at_text`
export const isBooked = (service: string) => `${BOOKING}${service}.active`
export const asksBooking = (field: string) => field.startsWith(BOOKING) && field.endsWith('.active')
export const serviceIn = (path: string) => path.split('.')[1] ?? ''
/** The texts of the step speak about the booking it makes, so they follow the chosen service. */
export function withService(step: StepOf<'booking'>, service: string): StepOf<'booking'> {
  const follow = (text?: string) => text?.replace(/\{\{\s*booking\.[^.{}\s]+\.starts_at_text\s*\}\}/g, `{{${bookedAt(service)}}}`)
  return { ...step, service, day_text: follow(step.day_text), time_text: follow(step.time_text), confirmed_text: follow(step.confirmed_text), pending_text: follow(step.pending_text), none_text: follow(step.none_text)! }
}

/* ---------- steps of a newer server ---------- */

const KNOWN: Record<StepType, true> = { start: true, message: true, question: true, condition: true, randomizer: true, delay: true, action: true, goto: true, end: true, ai_answer: true, booking: true }
/** A step this panel has no form for: it is drawn, moved and saved exactly as it came. */
export const isUnknown = (step: Step) => !Object.hasOwn(KNOWN, step.type)
/** Ways out of an unknown step, wherever they are inside it. The slot is the path to the value. */
function hiddenLinks(value: unknown, path: string[] = []): Link[] {
  if (!value || typeof value !== 'object') return []
  return Object.entries(value).flatMap(([key, item]) =>
    typeof item === 'string' ? ['next', 'else', 'target'].includes(key) ? [{ slot: [...path, key].join('/'), target: item }] : [] : hiddenLinks(item, [...path, key]))
}
function setHidden<T>(value: T, [key, ...rest]: string[], target: string): T {
  if (Array.isArray(value)) return value.map((item: unknown, index) => String(index) === key ? setHidden(item, rest, target) : item) as T
  return { ...value, [key]: rest.length ? setHidden((value as Record<string, unknown>)[key], rest, target) : target }
}

/* ---------- connections ---------- */

export const AI_EXITS: AiExit[] = ['answered', 'unsure', 'failed']

/** Without a way out of `unsure` or `failed` the server calls a person, so an "end" there says something else. The working
 *  copy has no "end" nodes and remembers such exits in `to_end`; `seal` leads them to an end again. */
type AiStep = StepOf<'ai_answer'> & { to_end?: AiExit[] }
export const endsSilently = (step: Step, exit: AiExit) => {
  const { to_end } = step as AiStep
  return step.type === 'ai_answer' && !step[exit] && Array.isArray(to_end) && to_end.includes(exit)
}

export function linksOf(step: Step): Link[] {
  switch (step.type) {
    case 'start': case 'delay': case 'action': return [{ slot: 'next', target: step.next }]
    case 'goto': return [{ slot: 'target', target: step.target }]
    case 'question': return [{ slot: 'next', target: step.next }, { slot: 'else', target: step.else ?? '' }]
    case 'ai_answer': return AI_EXITS.map((exit) => ({ slot: exit, target: step[exit] ?? '' }))
    case 'condition': return [
      ...step.branches.map((branch, index) => ({ slot: `branch:${index}`, target: branch.next })), { slot: 'else', target: step.else }]
    case 'randomizer': return step.variants.map((variant, index) => ({ slot: `variant:${index}`, target: variant.next }))
    case 'message': return [
      ...pressesOf(step).map((press) => ({ slot: `press:${press.id}`, target: press.next })), { slot: 'next', target: step.next ?? '' }]
    case 'booking': return [{ slot: 'booked', target: step.booked }, { slot: 'none', target: step.none ?? '' }, { slot: 'timeout', target: step.timeout ?? '' }]
    case 'end': return []
    default: return hiddenLinks(step)
  }
}

export function relink(step: Step, slot: Slot, target: string): Step {
  const [kind, key = ''] = slot.split(/:(.*)/s)
  switch (step.type) {
    case 'start': case 'delay': case 'action': return { ...step, next: target }
    case 'goto': return { ...step, target }
    case 'question': return kind === 'else' ? { ...step, else: target } : { ...step, next: target }
    case 'ai_answer': {
      // Led somewhere, or a line taken away: from now on the exit is what it looks like.
      const { to_end, ...rest } = step as AiStep
      const left = to_end?.filter((exit) => exit !== kind)
      return { ...rest, ...(left?.length && { to_end: left }), [kind]: target } as Step
    }
    case 'condition': return kind === 'else' ? { ...step, else: target }
      : { ...step, branches: step.branches.map((branch, index) => index === Number(key) ? { ...branch, next: target } : branch) }
    case 'randomizer': return { ...step, variants: step.variants.map((variant, index) => index === Number(key) ? { ...variant, next: target } : variant) }
    case 'message': {
      if (kind === 'next') return { ...step, next: target }
      const one = <T extends { id: string; type?: string }>(item: T): T => item.id === key && item.type !== 'url' ? { ...item, next: target } : item
      return { ...step, blocks: step.blocks.map((block) =>
        block.type === 'buttons' ? { ...block, buttons: block.buttons.map(one) }
          : block.type === 'quick_replies' ? { ...block, replies: block.replies.map(one) }
            : block.type === 'cards' ? { ...block, cards: block.cards.map((card) => card.buttons ? { ...card, buttons: card.buttons.map(one) } : card) }
              : block) }
    }
    case 'booking': return { ...step, [slot]: target }
    case 'end': return step
    default: return setHidden(step as Step, slot.split('/'), target)
  }
}
const relinkAll = (step: Step, to: (target: string, slot: Slot) => string): Step =>
  linksOf(step).reduce((current, link) => {
    const target = to(link.target, link.slot)
    return target === link.target ? current : relink(current, link.slot, target)
  }, step)

/** The connector that continues a step when something is inserted in the middle of a line. */
function mainSlot(step: Step): Slot | null {
  const links = linksOf(step)
  if (step.type === 'message' && waitsForPress(step)) return links[0].slot
  return links.find((link) => link.slot === 'next')?.slot ?? links.find((link) => link.slot === 'else')?.slot ?? links[0]?.slot ?? null
}

/* ---------- stored document <-> working copy ---------- */

export function open(stored: FlowSpec): FlowSpec {
  const nodes: FlowSpec['nodes'] = {}
  // An "end" that an unknown step leads to stays: this step must come back to the server as it was.
  const needed = new Set(Object.values(stored.nodes).filter(isUnknown).flatMap((step) => linksOf(step).map((link) => link.target)))
  const alive = (id: string) => Object.hasOwn(stored.nodes, id) && (stored.nodes[id].type !== 'end' || needed.has(id))
  const cut = (id = '') => !alive(id) && Object.hasOwn(stored.nodes, id)
  for (const [id, step] of Object.entries(stored.nodes)) {
    if (!alive(id)) continue
    const out = relinkAll(step, (target) => alive(target) ? target : '')
    const to_end = step.type === 'ai_answer' ? (['unsure', 'failed'] as const).filter((exit) => cut(step[exit])) : []
    nodes[id] = to_end.length ? Object.assign({}, out, { to_end }) : out
  }
  return { ...stored, nodes, triggers: stored.triggers ?? [] }
}

export const sealDraft = (spec: FlowSpec) => seal(spec, true)
export function seal(spec: FlowSpec, draft = false): FlowSpec {
  const taken = (id: string) => Object.hasOwn(spec.nodes, id)
  const endId = Object.keys(spec.nodes).find((id) => spec.nodes[id].type === 'end') ?? (taken('end') ? freshId('end', taken) : 'end')
  let used = false
  const nodes: FlowSpec['nodes'] = {}
  for (const [id, step] of Object.entries(spec.nodes)) {
    let out = relinkAll(step, (target, slot) => {
      if (taken(target)) return target
      if (draft && (isUnknown(step) || step.type === 'goto' || slot.startsWith('press:'))) return ''
      // Without a next step the server hands the conversation over to a person.
      if (step.type === 'ai_answer' || (step.type === 'message' && slot === 'next') || (step.type === 'question' && slot === 'else') || (step.type === 'booking' && slot !== 'booked')) return ''
      used = true
      return endId
    })
    if (out.type === 'message' && !out.next) { const { next: _, ...rest } = out; out = rest }
    if (out.type === 'question' && !out.else) { const { else: _, ...rest } = out; out = rest }
    if (out.type === 'ai_answer') {
      const { instructions, answered, unsure, failed, to_end: _, ...rest } = out as AiStep
      const exits = { answered, unsure, failed }
      for (const exit of AI_EXITS) if (endsSilently(out, exit)) { exits[exit] = endId; used = true }
      out = { ...rest, ...(instructions?.trim() && { instructions }), ...(exits.answered && { answered: exits.answered }), ...(exits.unsure && { unsure: exits.unsure }), ...(exits.failed && { failed: exits.failed }) }
    }
    if (out.type === 'booking') { const { none, timeout, ...rest } = out; out = { ...rest, ...(none && { none }), ...(timeout && { timeout }) } }
    if (out.ui) out = { ...out, ui: { x: Math.round(out.ui.x), y: Math.round(out.ui.y) } }
    nodes[id] = out
  }
  if (used && !taken(endId)) nodes[endId] = { type: 'end' }
  return { ...spec, nodes }
}

/** Same behaviour? Positions do not count: moving a card is not an unpublished change. The order of keys does not count
 *  either, except in `variables`, whose objects the server writes into a message as they are (flow_defs.same_content). */
export function sameFlow(a: FlowSpec, b: FlowSpec): boolean {
  const plain = (value: unknown): unknown => Array.isArray(value) ? value.map(plain)
    : value && typeof value === 'object'
      ? Object.fromEntries(Object.entries(value).filter(([, item]) => item !== undefined).sort(([x], [y]) => x < y ? -1 : 1).map(([key, item]) => [key, plain(item)]))
      : value
  // Only `nodes.<id>.ui` is layout: a step, a field or a variable may be called `ui` too.
  const drawn = (spec: FlowSpec) => {
    const sealed = seal(open(spec))
    return [plain({ ...sealed, nodes: Object.fromEntries(Object.entries(sealed.nodes).map(([id, { ui: _, ...step }]) => [id, step])) }), spec.variables ?? {}]
  }
  return JSON.stringify(drawn(a)) === JSON.stringify(drawn(b))
}

/* ---------- edits ---------- */

export const setStep = (spec: FlowSpec, id: string, step: Step): FlowSpec => ({ ...spec, nodes: { ...spec.nodes, [id]: step } })
export const connect = (spec: FlowSpec, source: string, slot: Slot, target: string): FlowSpec =>
  spec.nodes[source] ? setStep(spec, source, relink(spec.nodes[source], slot, target)) : spec

export function move(spec: FlowSpec, places: ReadonlyMap<string, Point>): FlowSpec {
  const nodes = { ...spec.nodes }
  for (const [id, place] of places) if (nodes[id]) nodes[id] = { ...nodes[id], ui: { x: Math.round(place.x), y: Math.round(place.y) } }
  return { ...spec, nodes }
}

export function addStep(spec: FlowSpec, step: Step, at: Point): { spec: FlowSpec; id: string } {
  const id = freshId(step.type, (key) => Object.hasOwn(spec.nodes, key))
  return { id, spec: setStep(spec, id, { ...step, ui: { x: Math.round(at.x), y: Math.round(at.y) } }) }
}

/** Put a new step on an existing line: source → new → old target. */
export function insertOn(spec: FlowSpec, source: string, slot: Slot, step: Step, at: Point): { spec: FlowSpec; id: string } {
  const old = linksOf(spec.nodes[source]).find((link) => link.slot === slot)?.target ?? ''
  const main = mainSlot(step)
  const added = addStep(spec, old && main ? relink(step, main, old) : step, at)
  return { id: added.id, spec: connect(added.spec, source, slot, added.id) }
}

export function removeSteps(spec: FlowSpec, ids: string[]): FlowSpec {
  let next = spec
  for (const id of ids) {
    const step = next.nodes[id]
    if (!step || step.type === 'start') continue
    // A step with a single way out closes the gap behind it; a fork cannot know which way to choose.
    const links = linksOf(step)
    const bridge = links.length === 1 && links[0].target !== id ? links[0].target : ''
    const nodes: FlowSpec['nodes'] = {}
    for (const [key, item] of Object.entries(next.nodes)) if (key !== id) nodes[key] = relinkAll(item, (target) => target === id ? (bridge === key ? '' : bridge) : target)
    next = { ...next, nodes }
  }
  return next
}

/** Copies keep the connections among themselves and drop the ones that lead outside. */
export function paste(spec: FlowSpec, copied: Record<string, Step>, shift: Point): { spec: FlowSpec; ids: string[] } {
  const names = new Map<string, string>()
  let next = spec
  for (const [id, step] of Object.entries(copied)) {
    if (step.type === 'start' || step.type === 'end' || isUnknown(step)) continue
    const added = addStep(next, step, { x: (step.ui?.x ?? 0) + shift.x, y: (step.ui?.y ?? 0) + shift.y })
    names.set(id, added.id)
    next = added.spec
  }
  for (const id of names.values()) next = setStep(next, id, relinkAll(next.nodes[id], (target) => names.get(target) ?? ''))
  // A question about a link goes on with the copied button, or stays with the original one if this flow has it.
  const known = new Set(linkButtons(next).map(({ key }) => key))
  const follow = (field: string) => {
    if (!field.startsWith(LINK)) return field
    const [id, button] = field.slice(LINK.length).split('.')
    const key = `${names.get(id) ?? id}.${button}`
    return known.has(key) ? LINK + key : LINK
  }
  for (const id of names.values()) {
    const step = next.nodes[id]
    if (step.type === 'condition') next = setStep(next, id, { ...step, branches: step.branches.map((branch) => ({ ...branch, when: { ...branch.when, field: follow(branch.when.field) } })) })
  }
  return { spec: next, ids: [...names.values()] }
}

/** Would following only instant steps from `from` ever return to it? The server refuses such circles. */
export function circles(spec: FlowSpec, from: string): boolean {
  const seen = new Set<string>()
  const instant = (id: string): string[] => {
    const step = spec.nodes[id]
    if (!step || step.type === 'delay' || step.type === 'question' || isUnknown(step)) return []
    // Only this exit is taken at once, when nothing is free. The others follow a tap or a long silence.
    if (step.type === 'booking') return step.none ? [step.none] : []
    return linksOf(step).filter((link) => link.target && !link.slot.startsWith('press:')).map((link) => link.target)
  }
  const stack = instant(from)
  while (stack.length) {
    const id = stack.pop()!
    if (id === from) return true
    if (!seen.has(id)) { seen.add(id); stack.push(...instant(id)) }
  }
  return false
}

export const startsFromComment = (spec: FlowSpec) => spec.triggers.some((trigger) => trigger.type === 'comment_keyword' || trigger.type === 'live_comment')

/** Messages that can be the very first answer to a comment. Instagram allows only one shape for them. */
export function firstAnswers(spec: FlowSpec): Set<string> {
  const found = new Set<string>()
  if (!startsFromComment(spec)) return found
  const seen = new Set<string>()
  const stack = [spec.entry]
  while (stack.length) {
    const id = stack.pop()!
    const step = spec.nodes[id]
    if (!step || seen.has(id) || isUnknown(step)) continue
    seen.add(id)
    const direct = step.type === 'question' || step.type === 'ai_answer' || step.type === 'booking' || (step.type === 'message' && step.delivery !== 'comment_reply' && step.when?.source !== 'dm')
    if (direct) found.add(id)
    else stack.push(...linksOf(step).map((link) => link.target))
  }
  return found
}

/** Public replies sent right after a message with a button. Nothing can follow them. */
export function sideReplies(spec: FlowSpec): Set<string> {
  const found = new Set<string>()
  for (const step of Object.values(spec.nodes)) {
    if (step.type === 'message' && step.next && waitsForPress(step) && isPublicReply(spec.nodes[step.next])) found.add(step.next)
  }
  return found
}

/** Steps nobody can reach from the start. */
export function strays(spec: FlowSpec): Set<string> {
  const seen = new Set<string>()
  const stack = [spec.entry]
  while (stack.length) {
    const id = stack.pop()!
    if (!spec.nodes[id] || seen.has(id)) continue
    seen.add(id)
    stack.push(...linksOf(spec.nodes[id]).map((link) => link.target))
  }
  return new Set(Object.keys(spec.nodes).filter((id) => !seen.has(id)))
}

/** The first tap button takes over the plain "next step" line, the last one gives it back. */
export function setPresses(step: MessageStep, change: Partial<MessageParts>, nodes: FlowSpec['nodes']): MessageStep {
  const before = pressesOf(step)
  const after = withParts(step, change)
  const now = pressesOf(after)
  if (!before.length && now.length && step.next && !isPublicReply(nodes[step.next]) && !now[0].next)
    return { ...relink(after, `press:${now[0].id}`, step.next), next: '' } as MessageStep
  if (before.length && !now.length && (!step.next || isPublicReply(nodes[step.next]))) return { ...after, next: before[0].next }
  return after
}

/* ---------- new things ---------- */

export type NewStep = 'message' | 'question' | 'ai' | 'booking' | 'manage' | 'public' | 'delay' | 'condition' | 'randomizer' | 'tag' | 'notify' | 'action' | 'goto'

/** A booking needs five texts, so it comes with ready ones. `service` is the only service of the account. */
export function blankStep(kind: NewStep, t: T, service = ''): Step {
  switch (kind) {
    case 'booking': {
      const step: StepOf<'booking'> = { type: 'booking', service: '', day_text: t.bDayText, time_text: t.bTimeText, confirmed_text: t.bConfirmedText(`{{${bookedAt('service')}}}`), pending_text: t.bPendingText(`{{${bookedAt('service')}}}`), none_text: t.bNoneText, booked: '', none: '', timeout: '' }
      return service ? withService(step, service) : step
    }
    case 'manage': return { type: 'booking', manage: true, manage_text: t.bManageText, cancelled_text: t.bCancelledText, none_text: t.bNoBookingsText, booked: '', none: '', timeout: '' }
    case 'message': return { type: 'message', blocks: [{ type: 'text', text: '' }], next: '' }
    case 'public': return { type: 'message', delivery: 'comment_reply', when: { source: 'comment' }, blocks: [{ type: 'text', text: '' }], next: '' }
    case 'question': return { type: 'question', text: '', save_to: 'contact.email', format: 'email', next: '', else: '' }
    case 'ai': return { type: 'ai_answer', save_question_from: 'last_message' }
    case 'delay': return { type: 'delay', seconds: 5, next: '' }
    case 'condition': return { type: 'condition', branches: [{ when: { field: 'contact.tags', op: 'contains', value: '' }, next: '' }], else: '' }
    case 'randomizer': return { type: 'randomizer', variants: [{ weight: 50, next: '' }, { weight: 50, next: '' }] }
    case 'tag': return { type: 'action', actions: [{ type: 'add_tag', tag: '' }], next: '' }
    case 'notify': return { type: 'action', actions: [{ type: 'notify_admin', text: '' }], next: '' }
    case 'action': return { type: 'action', actions: [], next: '' }
    case 'goto': return { type: 'goto', target: '' }
  }
}

export function blankTrigger(type: TriggerType, spec: FlowSpec): Trigger {
  const id = freshId('t', (key) => spec.triggers.some((trigger) => trigger.id === key))
  switch (type) {
    case 'comment_keyword': case 'live_comment': return { id, type, match: { whole_word: [], first_comment_per_user_per_post: true } }
    case 'dm_keyword': return { id, type, match: { whole_word: [], cooldown_s: 600 } }
    case 'postback': return { id, type, match: { payload: '' } }
    case 'external_event': return { id, type, match: { name: '' } }
    case 'tag_added': return { id, type, match: { tag: '' } }
    case 'field_changed': return { id, type, match: { field: '' } }
    case 'default_reply': return { id, type, match: { cooldown_s: 86400 } }
    case 'ref_link': return { id, type, match: { ref: [], cooldown_s: 600 } }
    case 'ad_click': return { id, type, match: { cooldown_s: 600 } }
    default: return { id, type }
  }
}

export const blankFlow = (name: string): FlowSpec => ({
  schema: 1, id: freshId('flow'), name, entry: 'start', variables: {}, triggers: [],
  nodes: { start: { type: 'start', next: '', ui: { x: 0, y: 0 } } },
})

/** Whole percentages that always add up to 100. */
export function percentages(weights: number[]): number[] {
  if (!weights.length) return []
  const total = weights.reduce((sum, weight) => sum + Math.max(0, weight), 0) || 1
  const exact = weights.map((weight) => Math.max(0, weight) * 100 / total)
  const out = exact.map(Math.floor)
  const order = exact.map((value, index) => ({ index, rest: value - Math.floor(value) })).sort((a, b) => b.rest - a.rest || a.index - b.index)
  for (let left = 100 - out.reduce((sum, value) => sum + value, 0), i = 0; left > 0; left--, i++) out[order[i % order.length].index]++
  return out
}
/** One share changes, the others keep their proportions, the sum stays 100. */
export function rebalance(weights: number[], index: number, value: number): number[] {
  if (weights.length === 1) return [100]
  const others = weights.length - 1
  const mine = Math.min(100 - others, Math.max(1, Math.round(value) || 1))
  const current = percentages(weights)
  const pool = current.reduce((sum, item, i) => i === index ? sum : sum + item, 0) || 1
  const rest = current.map((item, i) => i === index ? 0 : Math.max(1, Math.floor(item * (100 - mine) / pool)))
  let left = 100 - mine - rest.reduce((sum, item) => sum + item, 0)
  for (let i = 0; left !== 0; i = (i + 1) % weights.length) {
    if (i === index) continue
    if (left > 0) { rest[i]++; left-- } else if (rest[i] > 1) { rest[i]--; left++ }
  }
  return rest.map((item, i) => i === index ? mine : item)
}

export const VARIABLE = /\{\{\s*([^{}\s]+)\s*\}\}/g
/** Splits a text into plain pieces and variable paths. */
export function pieces(text: string): ({ text: string } | { path: string })[] {
  const out: ({ text: string } | { path: string })[] = []
  let at = 0
  for (const match of text.matchAll(VARIABLE)) {
    if (match.index > at) out.push({ text: text.slice(at, match.index) })
    out.push({ path: match[1] })
    at = match.index + match[0].length
  }
  if (at < text.length) out.push({ text: text.slice(at) })
  return out
}
