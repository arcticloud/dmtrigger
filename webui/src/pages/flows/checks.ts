/**
 * What is wrong with a flow, in human words and at the step where it is wrong.
 *
 * Local checks mirror src/dmtrigger/flow_spec.py so that most mistakes show while typing; the server stays the judge, and its
 * JSON pointers are translated into the same list.
 */
import type { BookingNodeSpec, ErrorDetail, FlowSpec, Trigger } from '../../types'
import { triggerWords, WORD_GROUPS } from './describe'
import {
  buttonsOf, cardsOf, circles, firstAnswers, isPublicReply, pieces, pressesOf, repliesOf, setPresses, setStep, sideReplies, textOf, textsOf, blockOf,
  waitsForPress, freshId, isBooked, LINK, linkButtons, PAYMENT, type MessageStep, type Step,
} from './spec'
import type { T } from './text'

export interface Problem {
  /** The step to open; the first card for triggers; null for the flow itself. */
  step: string | null
  trigger?: string
  text: string
  /** Every draft is saved. `run`: the server will neither test nor publish it. `publish`: it can be tested, but must not go live. */
  level: 'run' | 'publish'
  detail?: string
  fix?: { label: string; apply: (spec: FlowSpec) => FlowSpec }
}

export const LIMIT = { bytes: 1000, listBytes: 700, buttons: 640, public: 2200, title: 20, card: 80, buttonCount: 3, replyCount: 13, cardCount: 10, actions: 20, instructions: 1000 }
export const letters = (text: string) => [...text].length
const bytes = (text: string) => new TextEncoder().encode(text).length

/** How much room is left, counted the way Instagram counts it for this message. */
export function room(step: MessageStep): { left: number; bytes: boolean } {
  const text = textsOf(step).reduce((longest, item) => bytes(item) > bytes(longest) ? item : longest)
  if (isPublicReply(step)) return { left: LIMIT.public - letters(text), bytes: false }
  if (buttonsOf(step).length) return { left: LIMIT.buttons - letters(text), bytes: false }
  return { left: LIMIT.bytes - bytes(text), bytes: true }
}

/** The number of a post from what a person typed or pasted. `own` is the address of the own posts, see Channel.post_link. */
export function postNumber(text: string, own: string | null): { id: string } | { problem: 'number' | 'foreign' } {
  const link = own === null ? null : /wall(-?\d+)_(\d+)/.exec(text)
  if (link && !own!.endsWith(`wall${link[1]}_`)) return { problem: 'foreign' }
  const id = link ? link[2] : text.replace(/\s/g, '')
  return (own === null ? /^\d{5,30}$/ : /^\d{1,30}$/).test(id) ? { id } : { problem: 'number' }
}

export function goodUrl(url: string): boolean {
  if (url.includes('{{') || /\s/.test(url.trim())) return false
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'https:' && !!parsed.hostname && !parsed.username && !parsed.password && /^https:\/\/[^/]/i.test(url)
  } catch { return false }
}
const LINKISH = /(https?:\/\/|www\.|(?<![\p{L}\p{N}_])[\p{L}\p{N}_-]+\.[a-z]{2,24}(\/|(?![\p{L}\p{N}_])))/iu
export const hasLink = (text: string) =>
  LINKISH.test(pieces(text).map((piece) => 'text' in piece ? piece.text : 'x').join('').replace(/(?<![\p{L}\p{N}_.])@[A-Za-z0-9_.]+/gu, ' '))

export function triggerProblem(trigger: Trigger, t: T): { text: string; level: Problem['level'] } | null {
  const match = trigger.match ?? {}
  switch (trigger.type) {
    case 'tag_added': return match.tag ? null : { text: t.pTriggerTag, level: 'run' }
    case 'field_changed': return match.field ? null : { text: t.pTriggerField, level: 'run' }
    case 'external_event': return match.name?.trim() ? null : { text: t.pTriggerName, level: 'run' }
    case 'postback': return match.payload?.trim() ? null : { text: t.pTriggerPayload, level: 'run' }
    case 'ref_link': return match.ref && !match.ref.length ? { text: t.pLabel, level: 'publish' } : null
    case 'ad_click': return (match.ref || match.ad_ids) && !match.ref?.length && !match.ad_ids?.length ? { text: t.pAd, level: 'publish' } : null
    // Empty word lists would silently mean "answer everyone", so that has to be a deliberate choice: no list at all.
    // The server takes a hit in any one list and does not count blank words (triggers.py).
    case 'comment_keyword': case 'live_comment': case 'dm_keyword': case 'story_reply': case 'story_mention': case 'welcome': case 'default_reply':
      return WORD_GROUPS.some((group) => match[group]) && !triggerWords(trigger).some((word) => word.trim()) ? { text: t.pWord, level: 'publish' } : match.media_ids && (!match.media_ids.length || match.next_media) ? { text: trigger.type === 'live_comment' ? t.pLives : t.pPosts, level: 'publish' } : null
    default: return null
  }
}

export function localProblems(spec: FlowSpec, t: T): Problem[] {
  const out: Problem[] = []
  const add = (step: string | null, text: string, level: Problem['level'], more: Partial<Problem> = {}) => out.push({ step, text, level, ...more })
  if (!spec.name.trim()) add(null, t.pName, 'run')
  for (const trigger of spec.triggers) {
    const problem = triggerProblem(trigger, t)
    if (problem) add(spec.entry, problem.text, problem.level, { trigger: trigger.id })
  }
  const first = firstAnswers(spec)
  const side = sideReplies(spec)
  for (const [id, step] of Object.entries(spec.nodes)) {
    stepProblems(id, step, spec, first, side, t, (text, level, more) => add(id, text, level, more))
  }
  const circle = Object.keys(spec.nodes).find((id) => circles(spec, id))
  if (circle) add(circle, t.pCircle, 'run')
  return out
}

function stepProblems(id: string, step: Step, spec: FlowSpec, first: Set<string>, side: Set<string>, t: T,
  add: (text: string, level: Problem['level'], more?: Partial<Problem>) => void) {
  switch (step.type) {
    case 'message': {
      const cards = cardsOf(step)
      const text = textOf(step)
      if (!cards.length) {
        if (textsOf(step).some((item) => !item.trim())) add(text.trim() ? t.pVariant : t.pText, 'run')
        const { left, bytes: counted } = room(step)
        if (left < 0) add(counted ? t.pTextBytes(Math.ceil(-left * letters(text) / bytes(text))) : t.pTextLong(-left), 'run')
      }
      const image = blockOf(step, 'image')
      if (image && !goodUrl(image.url)) add(t.pImage, 'run')
      if (cards.some((card) => !card.title.trim())) add(t.pCardTitle, 'run')
      if (cards.some((card) => card.title.trim() && !card.subtitle?.trim() && card.image_url === undefined && !card.buttons?.length)) add(t.pCardMore, 'run')
      if (cards.some((card) => card.image_url !== undefined && !goodUrl(card.image_url))) add(t.pImage, 'run')
      const buttons = [...buttonsOf(step), ...cards.flatMap((card) => card.buttons ?? [])]
      const titles = [...buttons, ...repliesOf(step)].map((item) => item.title.trim())
      if (titles.some((title) => !title)) add(t.pButtonTitle, 'run')
      if (titles.some((title) => letters(title) > LIMIT.title)) add(t.pButtonLong, 'run')
      if (buttons.some((button) => button.type === 'url' && button.product === undefined && !goodUrl(button.url))) add(t.pButtonUrl, 'run')
      if (buttons.some((button) => button.type === 'url' && button.product === '')) add(t.pProduct, 'run')
      if (first.has(id)) {
        const only = buttonsOf(step)
        const right = !cards.length && !image && !repliesOf(step).length && only.length === 1 && only[0].type === 'postback'
        if (!right) add(t.pFirst, cards.length || image || repliesOf(step).length ? 'run' : 'publish', !only.length && !cards.length && !image && !repliesOf(step).length ? { fix: { label: t.addOneButton, apply: (current) => {
          const now = current.nodes[id]
          return now?.type === 'message' ? setStep(current, id, setPresses(now, { buttons: [{ id: freshId('b'), type: 'postback', title: t.getIt, next: '' }] }, current.nodes)) : current
        } } } : {})
        else if (textsOf(step).some(hasLink)) add(t.pFirstLink, 'publish')
      }
      const replies = new Set(repliesOf(step).map((reply) => reply.id))
      for (const press of pressesOf(step)) if (!press.next && press.title.trim()) add(replies.has(press.id) ? t.pDeadReply(press.title) : t.pDeadButton(press.title), 'publish')
      if (waitsForPress(step) && step.next && !isPublicReply(spec.nodes[step.next])) add(t.pLate, 'publish')
      if (side.has(id) && step.next) add(t.pReplyEnd, 'run')
      return
    }
    case 'question':
      if (!step.text.trim()) add(t.pText, 'run')
      if (!step.save_to || step.save_to === 'field.') add(t.pSave, 'run')
      if (first.has(id)) add(t.pFirstQuestion, 'run')
      for (const text of [step.text, step.retry_text ?? '']) if (bytes(text) > LIMIT.bytes) add(t.pTextBytes(Math.ceil((bytes(text) - LIMIT.bytes) * letters(text) / bytes(text))), 'run')
      return
    case 'ai_answer': {
      const wishes = step.instructions ?? ''
      if (first.has(id)) add(t.pFirstAi, 'run')
      if (letters(wishes) > LIMIT.instructions) add(t.pTextLong(letters(wishes) - LIMIT.instructions), 'run')
      if (wishes.includes('{{')) add(t.pAiDetail, 'run')
      return
    }
    case 'booking':
      if (!step.manage && !step.service) add(t.pService, 'run')
      if (first.has(id)) add(t.pFirstBooking, 'run')
      for (const [text, most] of bookingTexts(step)) {
        if (!text.trim()) { add(t.pBookingText, 'run'); break }
        if (bytes(text) > most) { add(t.pTextBytes(Math.ceil((bytes(text) - most) * letters(text) / bytes(text))), 'run'); break }
      }
      return
    case 'condition':
      if (!step.branches.length || step.branches.some(({ when }) => !when.field || when.field === 'field.' || (!['exists', 'is_true', 'is_false'].includes(when.op) && (when.value === undefined || when.value === '')))) add(t.pCheck, 'publish')
      if (step.branches.some(({ when }) => !when.field || when.field === 'field.')) add(t.pField, 'run')
      if (step.branches.some(({ when }) => when.field === LINK)) add(t.pLink, 'run')
      if (step.branches.some(({ when }) => when.field === isBooked(''))) add(t.pService, 'run')
      if (step.branches.some(({ when }) => when.field.startsWith(LINK) && when.field !== LINK && !linkButtons(spec).some(({ key }) => LINK + key === when.field))) add(t.pLinkGone, 'run')
      if (step.branches.some(({ when }) => when.field === PAYMENT)) add(t.pProduct, 'run')
      return
    case 'delay':
      if (step.seconds !== undefined && (step.seconds < 0 || step.seconds > 604_800)) add(t.pDelay, 'run')
      if (step.seconds === undefined && Number.isNaN(Date.parse(step.until ?? ''))) add(t.pDate, 'run')
      return
    case 'goto':
      if (!step.target) add(t.pGoto, 'publish')
      return
    case 'action': {
      if (!step.actions.length) add(t.pActions, 'run')
      const said = new Set<string>()
      const once = (text: string) => { if (!said.has(text)) { said.add(text); add(text, 'run') } }
      for (const action of step.actions) {
        if ((action.type === 'add_tag' || action.type === 'remove_tag') && !action.tag) once(t.pTag)
        if ((action.type === 'set_field' || action.type === 'unset_field') && !action.field) once(t.pField)
        if (action.type === 'set_field' && action.field && (action.value === '' || action.value === null || action.value === undefined)) add(t.pFieldValue, 'publish')
        if (action.type === 'start_flow' && !action.flow_id) once(t.pFlow)
        if ((action.type === 'subscribe_sequence' || action.type === 'unsubscribe_sequence') && !action.sequence) once(t.pSequence)
        if (action.type === 'notify_admin' && !action.text.trim()) once(t.pNote)
        if (action.type === 'http_request' && (!goodUrl(action.url) || action.url.includes('#'))) once(t.pUrl)
      }
    }
  }
}

/** The step adds the choices and a line of its own to the first texts, so they have less room. */
export const bookingTexts = (step: BookingNodeSpec): [string, number][] => (step.manage
  ? [[step.manage_text, LIMIT.listBytes], [step.cancelled_text, LIMIT.bytes], [step.none_text, LIMIT.listBytes]] as const
  : [[step.day_text, LIMIT.listBytes], [step.time_text, LIMIT.listBytes], [step.confirmed_text, LIMIT.bytes], [step.pending_text, LIMIT.bytes], [step.none_text, LIMIT.listBytes]] as const).map(([text, most]) => [text ?? '', most])

/** Server validation errors → the same list. `local` is used to avoid saying one thing twice. */
export function serverProblems(details: ErrorDetail[], spec: FlowSpec, local: Problem[], t: T): Problem[] {
  const out: Problem[] = []
  for (const { path, message } of details) {
    const parts = path.split('/').slice(1).map((part) => part.replaceAll('~1', '/').replaceAll('~0', '~'))
    let step: string | null = null
    let trigger: string | undefined
    if (parts[0] === 'nodes' && Object.hasOwn(spec.nodes, parts[1] ?? '')) step = parts[1]
    else if (parts[0] === 'triggers') { step = spec.entry; trigger = spec.triggers[Number(parts[1])]?.id }
    const last = parts.at(-1) ?? ''
    const text = /^first_reply: a question/.test(message) ? t.pFirstQuestion : /^first_reply: an AI/.test(message) ? t.pFirstAi : /^first_reply: a list of times/.test(message) ? t.pFirstBooking : /no AI model is set up/.test(message) ? t.pNoModel : /^first_reply/.test(message) ? t.pFirst
      : /unknown (node|trigger|action) type|block type must be|unsupported field path|unknown field/.test(message) ? t.pUnsupported
      : /no such link button/.test(message) ? t.pLinkGone
      : /product does not exist/.test(message) ? t.pProductGone : /choose a product/.test(message) ? t.pProduct
      : /unsupported template path/.test(message) ? t.pVariable
        : /cycle of immediate/.test(message) ? t.pCircle
          : /broadcasts and sequences are not possible/.test(message) ? t.pMailings
          : /longer than \d+ characters/.test(message) ? t.pLabelLong(Number(/than (\d+)/.exec(message)![1]))
          : /sequence does not exist/.test(message) ? t.pSequenceGone : /flow does not exist/.test(message) ? t.pFlowGone : /service does not exist/.test(message) ? t.pServiceGone : /choose the service/.test(message) ? t.pService
          : /links do not fit/.test(message) ? t.pLinksLong
          : /a tag key is at most/.test(message) ? t.pTagKey : /field does not exist/.test(message) ? t.pFieldGone : /answers of this question do not fit/.test(message) ? t.pAnswerType
          : last === 'value' && parts.includes('actions') ? t.pFieldWrong
          : /a link cannot be sent in the first answer/.test(message) ? t.pLinkFirst : /a reply under a comment needs/.test(message) ? t.pNoComment
          : last === 'text' ? t.pText : last === 'title' ? parts.includes('buttons') || parts.includes('replies') ? t.pButtonTitle : t.pCardTitle : last === 'url' ? t.pButtonUrl : last === 'name' && !step ? t.pName
            : step ? t.pOther : t.pOtherFlow
    const known = local.some((problem) => problem.step === step && problem.trigger === trigger && text !== t.pUnsupported) || out.some((problem) => problem.step === step && problem.text === text)
    if (!known) out.push({ step, trigger, text, level: /longer than \d+ characters/.test(message) || [t.pSequenceGone, t.pFlowGone, t.pProductGone, t.pLinksLong, t.pMailings, t.pNoModel, t.pServiceGone,
      t.pTagKey, t.pFieldGone, t.pAnswerType, t.pFieldWrong, t.pLinkFirst, t.pNoComment].includes(text) ? 'publish' : 'run', detail: `${path || '/'}: ${message}` })
  }
  return out
}
