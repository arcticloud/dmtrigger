/** Icon and colour of every kind of step and trigger. */
import {
  AtSign, BellRing, Bot, CalendarCheck, CalendarClock, CircleQuestionMark, CircleStop, CircleUserRound, Clock3, CornerDownRight, Database, Eraser, Globe, Hand, Inbox, ListChecks, ListMinus, ListPlus, Link2, MailCheck, MailX, Megaphone,
  MessageCircle, MessageCircleQuestionMark, MessageSquareReply, MousePointerClick, PauseCircle, PencilLine, PlayCircle, Radio, Reply, Send, Shuffle, Split, Tag, Tags, Webhook, Workflow, Zap,
  type LucideIcon,
} from 'lucide-react'
import type { FlowAction, TriggerType } from '../../types'
import type { NewStep, Step } from './spec'

export const COLOR = { start: '--trigger', message: '--message', question: '--question', condition: '--logic', randomizer: '--logic', delay: '--delay', action: '--action', goto: '--end', end: '--end', ai_answer: '--question', booking: '--question' } as const satisfies Record<Step['type'], string>
export const colorOf = (type: Step['type']) => `var(${COLOR[type] ?? '--end'})`

export function iconOf(step: Step): LucideIcon {
  switch (step.type) {
    case 'start': return Zap
    case 'message': return step.delivery === 'comment_reply' ? MessageSquareReply : Send
    case 'question': return MessageCircleQuestionMark
    case 'ai_answer': return Bot
    case 'condition': return Split
    case 'randomizer': return Shuffle
    case 'delay': return Clock3
    case 'action': return step.actions.length === 1 ? actionIcon(step.actions[0].type) : ListChecks
    case 'goto': return CornerDownRight
    case 'booking': return step.manage ? CalendarClock : CalendarCheck
    case 'end': return CircleStop
    default: return CircleQuestionMark
  }
}
export const NEW_ICON: Record<NewStep, LucideIcon> = {
  message: Send, question: MessageCircleQuestionMark, ai: Bot, booking: CalendarCheck, manage: CalendarClock, public: MessageSquareReply, delay: Clock3, condition: Split, randomizer: Shuffle, tag: Tag, notify: BellRing, action: ListChecks, goto: CornerDownRight }
export const NEW_COLOR: Record<NewStep, string> = {
  message: '--message', question: '--question', ai: '--question', booking: '--question', manage: '--question', public: '--message', delay: '--delay', condition: '--logic', randomizer: '--logic', tag: '--action', notify: '--action', action: '--action', goto: '--end' }
const TRIGGER_ICON: Record<TriggerType, LucideIcon> = {
  comment_keyword: MessageCircle, live_comment: Radio, dm_keyword: Send, welcome: Hand, default_reply: Inbox, story_reply: Reply, story_mention: AtSign, postback: MousePointerClick, external_event: Webhook, tag_added: Tag, field_changed: PencilLine, ref_link: Link2, ad_click: Megaphone }
const ACTION_ICON: Record<FlowAction['type'], LucideIcon> = {
  add_tag: Tag, remove_tag: Tags, set_field: Database, unset_field: Eraser, set_optin: MailCheck, set_optout: MailX, start_flow: Workflow, subscribe_sequence: ListPlus, unsubscribe_sequence: ListMinus,
  http_request: Globe, notify_admin: BellRing, pause_automation: PauseCircle, resume_automation: PlayCircle, assign_thread: CircleUserRound, set_thread_status: Inbox }
/** A newer server may send types this panel has never heard of. */
export const triggerIcon = (type: TriggerType): LucideIcon => TRIGGER_ICON[type] ?? CircleQuestionMark
export const actionIcon = (type: FlowAction['type']): LucideIcon => ACTION_ICON[type] ?? CircleQuestionMark

export function KindIcon({ icon: Icon, color, size = 26 }: { icon: LucideIcon; color: string; size?: number }) {
  return <span className="kind" style={{ width: size, height: size, ['--c' as string]: color.startsWith('--') ? `var(${color})` : color }} aria-hidden><Icon size={Math.round(size * .58)} strokeWidth={2} /></span>
}
