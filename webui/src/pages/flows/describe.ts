/** Turns pieces of a flow into sentences. */
import { useMemo } from 'react'
import { plural, useLang, useMessages, type Lang } from '../../i18n'
import type { Field, FlowAction, FlowSpec, Predicate, Tag, Trigger, TriggerType } from '../../types'
import { asksBooking, BOOKING, LINK, PAYMENT, pieces, serviceIn, textOf, type Step } from './spec'
import { M, type T } from './text'

export interface Named { key: string; name: string }
export interface Names { tags: Tag[]; fields: Field[]; sequences: Named[]; flows: Named[]; links: Named[]; products: (Named & { link: string })[]; services: (Named & { confirm: boolean })[] }

export function duration(seconds: number, lang: Lang): string {
  const units: [number, string, [string, string, string]][] = [
    [86400, 'day', ['день', 'дня', 'дней']], [3600, 'hour', ['час', 'часа', 'часов']], [60, 'minute', ['минуту', 'минуты', 'минут']], [1, 'second', ['секунду', 'секунды', 'секунд']]]
  const parts: string[] = []
  let left = Math.max(0, Math.round(seconds))
  for (const [size, en, ru] of units) {
    const count = Math.floor(left / size)
    if (!count && !(size === 1 && !parts.length)) continue
    left -= count * size
    parts.push(lang === 'ru' ? `${count} ${plural(count, ...ru)}` : `${count} ${en}${count === 1 ? '' : 's'}`)
    if (parts.length === 2) break
  }
  return parts.join(' ')
}

/** "5–15 seconds": the unit is said once when both ends share it. */
export function span(from: number, to: number, lang: Lang): string {
  const [low, high] = [duration(from, lang), duration(to, lang)]
  const [a, b] = [low.split(' '), high.split(' ')]
  const unit = (seconds: number) => seconds < 60 ? 1 : seconds < 3600 ? 60 : seconds < 86_400 ? 3600 : 86_400
  return a.length === 2 && b.length === 2 && unit(from) === unit(to) ? `${a[0]}–${high}` : `${low} – ${high}`
}

export const TRIGGER_TYPES: TriggerType[] = [
  'comment_keyword', 'dm_keyword', 'ref_link', 'ad_click', 'story_reply', 'story_mention', 'live_comment', 'welcome', 'default_reply', 'postback', 'tag_added', 'field_changed', 'external_event']
type TextKeys = { [K in keyof T]: T[K] extends string ? K : never }[keyof T]
const TRIGGER_TEXT: Record<TriggerType, [name: TextKeys, hint: TextKeys, sentence: TextKeys]> = {
  comment_keyword: ['nComment', 'hComment', 'tComment'], live_comment: ['nLive', 'hLive', 'tLive'], dm_keyword: ['nDm', 'hDm', 'tDm'], welcome: ['nWelcome', 'hWelcome', 'tWelcome'],
  default_reply: ['nDefault', 'hDefault', 'tDefault'], story_reply: ['nStoryReply', 'hStoryReply', 'tStoryReply'], story_mention: ['nStoryMention', 'hStoryMention', 'tStoryMention'],
  postback: ['nPostback', 'hPostback', 'tPostback'], external_event: ['nEvent', 'hEvent', 'tEvent'], tag_added: ['nTag', 'hTag', 'tTag'], field_changed: ['nField', 'hField', 'tField'],
  ref_link: ['nLink', 'hLink', 'tLink'], ad_click: ['nAd', 'hAd', 'tAd'],
}
export const WORD_GROUPS = ['whole_word', 'equals', 'starts_with', 'contains'] as const
/** A stored draft of an older release may hold anything where a list of words belongs, or in place of a word. */
const strings = (value: unknown): string[] => Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
export const triggerWords = (trigger: Trigger) => WORD_GROUPS.flatMap((group) => strings(trigger.match?.[group]))

export function describer(t: T, lang: Lang, names: Names) {
  const find = (list: Named[], key: string) => list.find((item) => item.key === key)?.name ?? key
  const tag = (key: string) => key ? find(names.tags, key) : t.chooseTag
  const field = (key: string) => key ? find(names.fields, key) : t.chooseField
  const service = (key: string) => find(names.services, key)
  const variable = (path: string): string => {
    if (path.startsWith(BOOKING)) {
      const known = names.services.length > 1 && names.services.find((item) => item.key === serviceIn(path))
      return known ? `${t.vBooking} (${known.name})` : t.vBooking
    }
    const known: Record<string, string> = { 'contact.username': t.vUsername, 'contact.first_name': t.vName, 'contact.email': t.vEmail, 'message.text': t.vMessage, 'trigger.ref': t.vRef, 'trigger.ad_id': t.vAd }
    return known[path] ?? (path.startsWith('field.') ? field(path.slice(6)) : path.split('.').pop()!)
  }
  const plain = (text: string) => pieces(text).map((piece) => 'text' in piece ? piece.text : variable(piece.path)).join('').replace(/\s+/g, ' ').trim()
  const value = (item: unknown): string => item === true ? t.yes : item === false ? t.no : Array.isArray(item) ? item.map(value).join(', ') : typeof item === 'object' && item ? JSON.stringify(item) : String(item ?? '')
  const host = (url: string) => { try { return new URL(url).host } catch { return '…' } }

  const saveTo = (path: string) => path === 'contact.email' ? t.toEmail : path === 'contact.first_name' ? t.toName : field(path.replace(/^field\./, ''))

  const subject = (path: string) => path === 'contact.email' ? t.cEmail : path === 'contact.first_name' ? t.cName : path === 'message.text' ? t.cText
    : path.startsWith('field.') ? field(path.slice(6)) : path.startsWith(BOOKING) ? variable(path) : path || '…'

  /** [what, how, with what]: "Tag" "contains" "Client". */
  const predicate = (when: Predicate): [string, string, string] => {
    const ops: Record<string, string> = { eq: t.opEq, neq: t.opNeq, gt: t.opGt, gte: t.opGte, lt: t.opLt, lte: t.opLte, contains: t.opHas, in: t.opIn, not_in: t.opNotIn, is_true: t.opYes, is_false: t.opNo }
    const missing = when.value === undefined || when.value === ''
    if (when.field.startsWith(LINK)) return [when.op === 'is_false' ? t.notOpened : t.cOpened, '', names.links.find((item) => LINK + item.key === when.field)?.name ?? '…']
    if (when.field.startsWith(PAYMENT)) return [when.op === 'is_false' ? t.notPaid : t.didPay, '', names.products.find((item) => PAYMENT + item.key === when.field)?.name ?? '…']
    if (asksBooking(when.field)) return [when.op === 'is_false' ? t.notBooked : t.cBooked, '', serviceIn(when.field) ? service(serviceIn(when.field)) : '…']
    // `exists` asks only whether the property is there, with `null` in it too (render.py): a contact without an e-mail has it.
    // It comes before the short sentences, which would claim more: that the person follows, has the tag, agreed.
    if (when.op === 'exists') {
      const labels: Record<string, string> = { 'contact.tags': t.cTag, 'contact.is_follower': t.cFollower, 'account.is_open': t.cOpen, 'contact.optin': t.cOptin }
      const own = labels[when.field]
      return lang === 'ru' ? [`Поле «${own ?? subject(when.field)}»`, 'есть, даже если оно пустое', ''] : [`The ${own ? `“${own}”` : subject(when.field)} field`, 'exists, even if it is empty', '']
    }
    switch (when.field) {
      case 'contact.tags': return [t.cHasTag, '', typeof when.value === 'string' && when.value ? tag(when.value) : '…']
      case 'contact.is_follower': return [when.op === 'is_false' ? t.notFollower : t.cFollower, '', '']
      case 'account.is_open': return [when.op === 'is_false' ? t.notOpen : t.cOpen, '', '']
      case 'contact.optin': return [when.value === 'in' ? t.cOptin : t.notOptin, '', '']
      case 'contact.email': if (when.op === 'contains' && when.value === '@') return [t.cEmail, t.known, '']
    }
    const what = subject(when.field)
    if (when.op === 'is_true' || when.op === 'is_false') return [what, '', ops[when.op]]
    return [what, ops[when.op] ?? when.op, missing ? '…' : value(when.value)]
  }

  const action = (item: FlowAction): string => {
    switch (item.type) {
      case 'add_tag': return t.sAddTag(item.tag ? tag(item.tag) : '…')
      case 'remove_tag': return t.sRemoveTag(item.tag ? tag(item.tag) : '…')
      case 'set_field': return t.sSetField(item.field ? field(item.field) : t.aSetField, value(item.value) || '…')
      case 'unset_field': return t.sUnsetField(item.field ? field(item.field) : '…')
      case 'set_optin': return t.aOptin
      case 'set_optout': return t.aOptout
      case 'start_flow': return t.sStartFlow(item.flow_id ? find(names.flows, item.flow_id) : '…')
      case 'subscribe_sequence': return t.sSubscribe(item.sequence ? find(names.sequences, item.sequence) : '…')
      case 'unsubscribe_sequence': return t.sUnsubscribe(item.sequence ? find(names.sequences, item.sequence) : '…')
      case 'http_request': return t.sHttp(host(item.url))
      case 'notify_admin': return t.sNotify(plain(item.text) || '…')
      case 'pause_automation': return item.seconds ? t.sPauseFor(duration(item.seconds, lang)) : t.sPauseForever
      case 'resume_automation': return t.aResume
      case 'assign_thread': return item.assignee ? t.sAssign(item.assignee) : t.sUnassign
      case 'set_thread_status': return t.sStatus(item.status === 'open' ? t.stOpen : item.status === 'closed' ? t.stClosed : t.stSnoozed)
      default: return t.unknownAction
    }
  }

  const wait = (step: Extract<Step, { type: 'delay' }>) => step.seconds !== undefined ? t.waitCard(step.seconds_max && step.seconds_max > step.seconds ? span(step.seconds, step.seconds_max, lang) : duration(step.seconds, lang))
    : t.untilCard(step.until && !Number.isNaN(Date.parse(step.until)) ? new Date(step.until).toLocaleString(lang, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '…')

  const kind = (step: Step): string => {
    switch (step.type) {
      case 'start': return t.kStart
      case 'message': return step.delivery === 'comment_reply' ? t.kPublic : t.kMessage
      case 'question': return t.kQuestion
      case 'ai_answer': return t.kAi
      case 'condition': return t.kCondition
      case 'randomizer': return t.kRandomizer
      case 'delay': return t.kDelay
      case 'action': return t.kActionTitle
      case 'goto': return t.kGoto
      case 'booking': return step.manage ? t.kManage : t.kBooking
      case 'end': return t.kEnd
      default: return t.unknownStep
    }
  }
  /** One line that tells steps apart in a list. */
  const step = (item: Step): string => {
    const text = item.type === 'message' ? textOf(item) || (item.blocks[0]?.type === 'cards' ? item.blocks[0].cards.map((card) => card.title).join(', ') : '') : item.type === 'question' ? item.text : item.type === 'ai_answer' ? item.instructions ?? '' : item.type === 'booking' ? (item.manage ? item.manage_text : item.day_text) ?? ''
      : item.type === 'condition' ? item.branches.map((branch) => predicate(branch.when).filter(Boolean).join(' ')).join(', ') : item.type === 'action' ? item.actions.map(action).join(', ') : ''
    if (item.type === 'delay') return wait(item)
    const line = plain(text)
    return line ? `${kind(item)}: ${line.length > 44 ? `${line.slice(0, 43).trimEnd()}…` : line}` : kind(item)
  }
  const trigger = (item: Trigger) => {
    const [name, hint, sentence] = TRIGGER_TEXT[item.type] ?? ['unknownTrigger', 'unknownHint', 'unknownTrigger']
    return { name: t[name], hint: t[hint], sentence: item.type === 'comment_keyword' && item.match?.next_media ? t.tCommentNext : t[sentence] }
  }
  /** What stands behind the sentence as chips: words, a tag, a field, an event. `null` means "anything". */
  const chipsOf = (item: Trigger): unknown[] | null => {
    if (item.type === 'tag_added') return [tag(item.match?.tag ?? '')]
    if (item.type === 'field_changed') return [field(item.match?.field ?? '')]
    if (item.type === 'external_event') return [item.match?.name || '…']
    if (item.type === 'postback') return item.match?.payload ? [item.match.payload] : ['…']
    if (item.type === 'ref_link' || item.type === 'ad_click') {
      const { ref, ad_ids } = item.match ?? {}
      const labels = [...strings(ad_ids), ...strings(ref)]
      return labels.length ? labels : ref || ad_ids ? ['…'] : null
    }
    if (!TRIGGER_TYPES.includes(item.type)) return null
    const words = triggerWords(item)
    if (words.length) return words
    return item.type === 'comment_keyword' || item.type === 'live_comment' ? [] : item.type === 'dm_keyword' ? [] : null
  }
  const triggerChips = (item: Trigger): string[] | null => {
    const chips = chipsOf(item)
    return chips && strings(chips)
  }
  return { tag, field, service, variable, plain, value, saveTo, predicate, action, wait, kind, step, trigger, triggerChips, duration: (seconds: number) => duration(seconds, lang) }
}
export type Describe = ReturnType<typeof describer>

export function useDescriber(names: Names): Describe {
  const t = useMessages(M)
  const { lang } = useLang()
  return useMemo(() => describer(t, lang, names), [t, lang, names])
}
export const stepCount = (spec: FlowSpec) => Object.values(spec.nodes).filter((step) => step.type !== 'end' && step.type !== 'start').length
