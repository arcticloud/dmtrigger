/**
 * Typed models mirroring docs/openapi.yaml component schemas.
 * Kept hand-written for the MVP; regenerate when the contract changes.
 */

export interface ErrorDetail {
  path: string
  message: string
}

export type Optin = 'in' | 'out' | 'unknown'

export interface Health {
  token_blocked: boolean
  pause_all_until: number
  pause_private_until: number
  jobs: Record<string, number>
  last_webhook_at: number | null
}

export interface Contact {
  id: string
  username: string | null
  first_name: string | null
  email: string | null
  last_user_action_at: number | null
  optin: Optin
  tags: string[]
  fields: Record<string, unknown>
  /** Only in the answer to a new tag or field value: a flow waits for it and was not started. */
  flow_refused?: 'mailings_not_allowed'
}

export interface ContactInput {
  id?: string
  username?: string | null
  first_name?: string | null
  email?: string | null
  optin?: 'in' | 'out'
}

export interface Tag {
  key: string
  name: string
}

export interface Field {
  key: string
  name: string
  type: 'text' | 'number' | 'bool' | 'date' | 'enum'
  options?: string[]
}

export interface Filters {
  q?: string
  tags?: string[]
  optin?: Optin
  fields?: Record<string, unknown>
}

export interface Segment {
  key: string
  name: string
  filters: Filters
}

/** One post or reel of the connected account. */
export interface Post {
  id: string
  type: 'image' | 'video' | 'carousel' | 'reel'
  caption: string
  thumbnail_url: string | null
  permalink: string | null
  timestamp: number | null
}

export interface MediaPage {
  items: Post[]
  /** Goes into `after` of the next request; null on the last page. */
  next: string | null
}

export interface TriggerMatch {
  whole_word?: string[]
  contains?: string[]
  equals?: string[]
  starts_with?: string[]
  exclude?: string[]
  not_contains?: string[]
  media_ids?: string[]
  /** Only the first post published after the flow. Excludes `media_ids`; comment_keyword only. */
  next_media?: boolean
  /** Labels of links and ads, case-sensitive. An absent or empty list means any link or any ad. */
  ref?: string[]
  /** Only for ad_click. */
  ad_ids?: string[]
  first_comment_per_user_per_post?: boolean
  cooldown_s?: number
  payload?: string
  name?: string
  tag?: string
  field?: string
}

export type TriggerType =
  | 'comment_keyword'
  | 'live_comment'
  | 'dm_keyword'
  | 'postback'
  | 'welcome'
  | 'default_reply'
  | 'story_reply'
  | 'story_mention'
  | 'external_event'
  | 'tag_added'
  | 'field_changed'
  | 'ref_link'
  | 'ad_click'

export interface Trigger {
  id: string
  type: TriggerType
  match?: TriggerMatch
}

export interface NodeUi {
  x: number
  y: number
}

export interface TextBlock {
  type: 'text'
  text: string
  /** Other wordings. A random one is sent each time. */
  variants?: string[]
}

export interface UrlButton {
  id: string
  type: 'url'
  title: string
  url: string
  product?: undefined
}

/** A link button that leads to the payment page of a product, by its id. */
export interface ProductButton {
  id: string
  type: 'url'
  title: string
  product: string
  url?: undefined
}

export interface PostbackButton {
  id: string
  type: 'postback'
  title: string
  next: string
}

export type Button = UrlButton | ProductButton | PostbackButton

export interface ButtonsBlock {
  type: 'buttons'
  buttons: Button[]
}

export interface ImageBlock {
  type: 'image'
  url: string
}

export interface QuickReply {
  id: string
  title: string
  next: string
}

export interface QuickRepliesBlock {
  type: 'quick_replies'
  replies: QuickReply[]
}

export interface Card {
  title: string
  subtitle?: string
  image_url?: string
  buttons?: Button[]
}

export interface CardsBlock {
  type: 'cards'
  cards: Card[]
}

export type MessageBlock = TextBlock | ButtonsBlock | ImageBlock | QuickRepliesBlock | CardsBlock

export type AnswerFormat = 'text' | 'email' | 'phone' | 'number'

export type PredicateOp =
  | 'eq'
  | 'neq'
  | 'gt'
  | 'gte'
  | 'lt'
  | 'lte'
  | 'contains'
  | 'in'
  | 'not_in'
  | 'exists'
  | 'is_true'
  | 'is_false'

export interface Predicate {
  field: string
  op: PredicateOp
  value?: unknown
}

export type FlowAction =
  | { type: 'add_tag'; tag: string }
  | { type: 'remove_tag'; tag: string }
  | { type: 'set_field'; field: string; value: unknown }
  | { type: 'unset_field'; field: string }
  | { type: 'set_optin' }
  | { type: 'set_optout' }
  | { type: 'start_flow'; flow_id: string }
  | { type: 'subscribe_sequence'; sequence: string }
  | { type: 'unsubscribe_sequence'; sequence: string }
  | { type: 'http_request'; url: string; method: 'GET' | 'POST'; body?: unknown; response_map?: Record<string, string[]> }
  | { type: 'notify_admin'; text: string }
  | { type: 'pause_automation'; seconds?: number }
  | { type: 'resume_automation' }
  | { type: 'assign_thread'; assignee: string | null }
  | { type: 'set_thread_status'; status: 'open' | 'closed' | 'snoozed' }

export type FlowNodeSpec =
  | { type: 'start'; ui?: NodeUi; next: string }
  | { type: 'end'; ui?: NodeUi }
  | {
      type: 'message'
      ui?: NodeUi
      blocks: MessageBlock[]
      channel?: 'instagram'
      delivery?: 'auto' | 'comment_reply'
      next?: string
      when?: { source: 'comment' | 'dm' }
    }
  | { type: 'condition'; ui?: NodeUi; branches: { when: Predicate; next: string }[]; else: string }
  | { type: 'randomizer'; ui?: NodeUi; variants: { weight: number; next: string }[] }
  | ({ type: 'delay'; ui?: NodeUi; next: string } & (
    | { seconds: number; seconds_max?: number; until?: undefined }
    | { seconds?: undefined; seconds_max?: undefined; until: string }
  ))
  | { type: 'action'; ui?: NodeUi; actions: FlowAction[]; next: string }
  | { type: 'goto'; ui?: NodeUi; target: string }
  | {
      type: 'question'
      ui?: NodeUi
      text: string
      /** `contact.email`, `contact.first_name` or `field.<key>`. */
      save_to: string
      format: AnswerFormat
      retry_text?: string
      max_retries?: number
      timeout_s?: number
      next: string
      else?: string
    }
  | {
      type: 'ai_answer'
      ui?: NodeUi
      /** Wishes about the tone. */
      instructions?: string
      save_question_from?: 'last_message'
      answered?: string
      unsure?: string
      failed?: string
    }
  | BookingNodeSpec
export type AiExit = 'answered' | 'unsure' | 'failed'

/** Offers free times of a service, or with `manage` shows the person their bookings. */
export interface BookingNodeSpec {
  type: 'booking'
  ui?: NodeUi
  service?: string
  day_text?: string
  time_text?: string
  confirmed_text?: string
  pending_text?: string
  none_text: string
  manage?: boolean
  manage_text?: string
  cancelled_text?: string
  timeout_s?: number
  booked: string
  none?: string
  timeout?: string
}

export interface FlowSpec {
  schema: 1
  id: string
  name: string
  entry: string
  variables?: Record<string, unknown>
  triggers: Trigger[]
  nodes: Record<string, FlowNodeSpec>
}

export interface FlowStats {
  runs: number
  delivered: number
  clicks: number
  errors: number
}

export interface FlowNodeStats {
  visits: number
  delivered: number
  clicks: number
  errors: number
  buttons: Record<string, number>
  /** People who opened a link of this message, all together and per button. */
  opened?: number
  links?: Record<string, number>
}

/** `GET /flows/{id}/stats`. */
export interface FlowStatsDetail extends FlowStats {
  /** People who opened at least one link of the flow. */
  opened?: number
  nodes: Record<string, FlowNodeStats>
}

/** `null` when these versions of the flow have no such goal behind the split. */
export interface VariantNumbers { people: number; reached: number | null; share: number | null }

export interface VariantResult extends VariantNumbers {
  versions: number[]
  published_at: number
  current: boolean
  variants: (VariantNumbers & { index: number; weight: number; next: string })[]
  enough: boolean
  difference: 'unclear' | 'likely'
}

/** `GET /flows/{id}/variants/{node}`. */
export interface VariantComparison {
  node_id: string
  goal: string
  people: number
  needed: { people: number; reached: number }
  results: VariantResult[]
}

export interface FlowIssue extends ErrorDetail {
  /** False for a remark that does not stop publishing. */
  blocking: boolean
}

export interface AgentMark { name: string; at: number }

/** `GET /flows/{id}/review`: everything that differs between the draft and the live version. */
export interface FlowReview {
  /** Of the draft; publishing sends it back in `If-Match`. */
  revision: string
  agent: AgentMark | null
  live_version: number | null
  same: boolean
  hidden_changes: boolean
  triggers: { before: Trigger[]; after: Trigger[] }
  steps: { id: string; change: 'added' | 'removed' | 'changed'; before: FlowNodeSpec | null; after: FlowNodeSpec | null }[]
  settings: { before: Record<string, unknown> | null; after: Record<string, unknown> }
  summary: { words_added: string[]; words_removed: string[]; links_added: string[]; links_removed: string[]; request_hosts: string[]; actions: string[] }
  taken_words: { word: string; by: string }[]
}

/** One item of `GET /flows/{id}/check`. */
export interface Finding { level: 'error' | 'warn' | 'tip'; rule: string; text: string }

export interface Flow {
  id: string
  name: string
  /** Last 7 days; present in lists. */
  stats?: FlowStats
  draft: FlowSpec
  /** Opaque name of the draft's content, sent back in `If-Match`. */
  revision: string
  /** What is unfinished in the draft. */
  issues?: FlowIssue[]
  /** Who prepared the draft, while it waits for a person to publish it. */
  agent?: AgentMark | null
  status: 'draft' | 'live' | 'stopped'
  active_version: number | null
  created_at: number
  updated_at: number
  /** Published triggers with `match.next_media`; `media_id` is null until the post is out. */
  next_media?: { trigger_id: string; since: number; media_id: string | null; bound_at: number | null }[]
}

export interface Version {
  flow_id: string
  version: number
  spec: FlowSpec
  created_at: number
}

export interface SimulationInput {
  contact?: Record<string, unknown>
  fields?: Record<string, unknown>
  event?: Record<string, unknown>
  seed?: number
  now?: number
  presses?: string[]
  /** Overrides the saved working hours for the whole simulation. */
  account?: { is_open?: boolean }
  /** Links the person opens, by `<step id>.<button id>`. */
  links?: Record<string, boolean>
  /** Products the person has paid for, by id. */
  payments?: Record<string, boolean>
  /** How each AI answer ends, in order. The test never asks the model. */
  ai_exits?: AiExit[]
}

export type RunState =
  | 'running'
  | 'waiting'
  | 'delayed'
  | 'paused'
  | 'done'
  | 'failed'
  | 'cancelled'

export interface SimulationTraceEntry {
  node_id: string
  type: string
  at: number
  state: RunState
}

export interface SimulationMessage {
  node_id: string
  at: number
  delivery: string
  text: string
  buttons: Record<string, unknown>[]
  quick_replies?: { id: string; title: string }[]
}

export interface Simulation {
  state: RunState
  trace: SimulationTraceEntry[]
  messages: SimulationMessage[]
}

export interface Run {
  id: number
  flow_id: string
  /** The name the flow has now, also when the flow was deleted. */
  flow_name: string
  flow_version: number
  contact_id: string
  state: RunState
  current_node?: string | null
  steps?: number
  next_due_at?: number | null
  error?: string | null
  created_at: number
  updated_at: number
}

export interface Thread {
  id: number
  contact_id: string
  status: 'open' | 'closed' | 'snoozed'
  assignee?: string | null
  automation_paused_until?: number | null
  automation_paused_forever?: boolean
  created_at?: number
  updated_at?: number
  contact: Pick<Contact, 'id' | 'username' | 'first_name' | 'tags'>
  last_message: Pick<Message, 'type' | 'direction' | 'author_type' | 'text' | 'created_at' | 'status' | 'media'> | null
  /** Last action of the person + 24 h; nothing can be sent after it. */
  window_closes_at: number | null
  needs_reply: boolean
}

export type MessageStatus =
  | 'received'
  | 'queued'
  | 'delivered'
  | 'failed'
  | 'expired'
  | 'cancelled'
  | 'unconfirmed'

/** `comment` is a comment under a post, or a public answer to it when the direction is `out`; `press` is a tapped button; `unsent` was taken back by the person and has no text. */
export type MessageType = 'text' | 'image' | 'cards' | 'comment' | 'press' | 'unsent'

export type MediaKind = 'image' | 'audio' | 'video' | 'file'

export interface MessageButton {
  title: string
  /** Absent for a button that continues the flow. */
  url?: string
}

export interface MessageCard {
  title: string
  subtitle?: string
  image_url?: string
  buttons?: MessageButton[]
}

export interface Message {
  id: number
  thread_id: number
  direction: 'in' | 'out'
  author_type: 'contact' | 'automation' | 'agent'
  status: MessageStatus
  type: MessageType
  /** Title of the button for a press, the address for an image, card titles for cards. Empty when only files came. */
  text: string
  /** Kinds of the files the person sent. The files are not kept. */
  media?: MediaKind[]
  created_at: number
  /** The post under which an inbound comment was written. */
  media_id?: string
  image_url?: string
  buttons?: MessageButton[]
  quick_replies?: string[]
  cards?: MessageCard[]
}

/** Why a message was not delivered: `meta.reason` of a `message_failed` event. */
export type FailureReason =
  | 'window_closed'
  | 'user_unavailable'
  | 'comment_not_eligible'
  | 'other_app'
  | 'no_permission'
  | 'not_connected'
  | 'thread_refused'
  | 'rejected'
  | 'not_sent'
  | 'too_long'
  | 'internal_error'

export interface Note {
  id: number
  thread_id: number
  body: string
  created_at: number
}

export interface OutboundText {
  text: string
  buttons?: { title: string; url: string }[]
}

export interface Step {
  delay_s: number
  message: OutboundText
}

export interface Sequence {
  key: string
  name: string
  active?: boolean
  steps: Step[]
}

export interface Subscription {
  id: number
  sequence_key: string
  contact_id: string
  state: 'active' | 'done' | 'cancelled' | 'failed'
  next_step: number
  next_due_at?: number | null
  /** Why a failed one ended. */
  reason?: SubscriptionFailure | null
}
export type SubscriptionFailure = 'window_closed' | 'rejected' | 'unconfirmed' | 'not_connected' | 'opted_out' | 'sequence_off' | 'mailings_not_allowed' | 'not_sent'

export interface ContactSubscription extends Subscription {
  sequence_name: string
  created_at: number
}

export interface BroadcastInput {
  name: string
  message: OutboundText
  segment?: string | null
  filters?: Filters
}

export type BroadcastStatus =
  | 'draft'
  | 'scheduled'
  | 'running'
  | 'paused'
  | 'done'
  | 'cancelled'
  | 'failed'

export interface Broadcast {
  id: number
  name: string
  status: BroadcastStatus
  spec?: BroadcastInput
  scheduled_at?: number | null
  started_at?: number | null
  finished_at?: number | null
  reason?: 'mailings_not_allowed' | null
  stats?: Record<string, number>
}

export interface ExternalEvent {
  id: string
  name: string
  contact_id: string
  data?: Record<string, unknown>
}

export interface Event {
  id: number
  at: number
  type: string
  contact_id?: string | null
  flow_id?: string | null
  node_id?: string | null
  button_id?: string | null
  meta: Record<string, unknown>
}

export interface TokenRecord {
  id: number
  name: string
  /** `draft` is the key of an AI agent; it stands alone. */
  scopes: ('read' | 'operator' | 'write' | 'admin' | 'draft')[]
  /** The panel addresses a shared key or a sign-in is limited to, null for all. */
  accounts?: string[] | null
  created_at: number
  last_used_at?: number | null
  revoked_at?: number | null
  shared?: boolean
  expires_at?: number | null
  signed_in_from?: string | null
}

/** One row of the journal, GET /audit. Repeats of a change between `first_at` and `at` are one row. */
export interface AuditEntry {
  id: number
  at: number
  first_at: number
  times: number
  /** The name of the key, and what it may do; `server` is a command typed on the server. */
  name: string
  role: string
  /** The account the key signed in from, when it came from another one. */
  issuer: string | null
  action: string
  /** The id of a flow or key, or the key of a code word. */
  object: string | null
}
export interface AuditPage { items: AuditEntry[]; more: boolean }

export interface Overview {
  runs: number
  delivered: number
  errors: number
  clicks: number
  ctr: number
  funnel: {
    flow_id: string
    node_id: string | null
    visits: number
    delivered: number
    clicks: number
    errors: number
  }[]
  /** By flow id: people who opened a link, and how many of them started the flow in the same period. */
  opened?: Record<string, { people: number; of_started: number }>
}

/** One bucket of `GET /analytics/timeseries`. */
export interface TimePoint {
  at: number
  runs: number
  delivered: number
  clicks: number
  errors: number
  new_contacts: number
}

/** `GET /connection`. */
export interface Connection {
  connected: boolean
  /** `unified` and `instagram` sign in here; `server`: a messenger other than Instagram, whose token lies in the credentials directory. */
  login: 'unified' | 'instagram' | 'facebook' | 'server'
  username: string | null
  ig_user_id: string | null
  /** Account whose data is still stored although it is not the connected one. */
  previous_username: string | null
  token_expires_at: number | null
  scopes: string[]
  webhook: {
    callback_url: string | null; verified_at: number | null; last_event_at: number | null
    /** What Meta accepted for this account; null when unknown, for example with a Facebook Login token. */
    fields?: string[] | null
  }
  dry_run: boolean
  /** The first flow message a person gets ends with a line about the program. */
  signature?: boolean
  /** Link buttons of flows lead through the server, so opened links are counted. */
  track_links?: boolean
  app_configured: boolean
  problems: { code: string; message: string }[]
}

/** Of the flow behind an item. A tap on an item with a stopped or missing flow counts as typed text. */
export type ProfileFlowStatus = 'active' | 'stopped' | 'missing'

export interface ConversationStarter {
  id: string
  question: string
  flow_id: string
  flow_status: ProfileFlowStatus
}

export type MenuItem =
  | { id: string; type: 'flow'; title: string; flow_id: string; flow_status: ProfileFlowStatus }
  | { id: string; type: 'url'; title: string; url: string }

export type ProfileSyncError =
  | 'not_connected' | 'token_rejected' | 'rate_limited' | 'meta_unavailable' | 'missing_permission' | 'rejected_by_meta'

/** GET and PUT /messaging-profile */
export interface MessagingProfile {
  starters: ConversationStarter[]
  menu: MenuItem[]
  sync: {
    status: 'not_set' | 'pending' | 'applied' | 'failed'
    error: { code: ProfileSyncError; message: string } | null
    meta_code: number | null
    attempts: number
    applied_at: number | null
    next_attempt_at: number | null
    dry_run: boolean
  }
}

/** Body of PUT /messaging-profile. It replaces both lists; an item keeps working in open chats when it keeps its id. */
export interface MessagingProfileInput {
  starters: { id?: string; question: string; flow_id: string }[]
  menu: ({ id?: string; type: 'flow'; title: string; flow_id: string } | { id?: string; type: 'url'; title: string; url: string })[]
}

export type Weekday = 'mon' | 'tue' | 'wed' | 'thu' | 'fri' | 'sat' | 'sun'
/** GET /hours answers null while no hours are set. An end earlier than its start is in the next day. */
export interface Hours {
  timezone: string
  days: Record<Weekday, [string, string][]>
  /** Null when the server has no data about the time zone any more. */
  open_now: boolean | null
}
export interface HoursInput { timezone: string; days: Partial<Record<Weekday, string[][]>> }

/** Something people can book. `duration`, `step`, `break`, `notice` and `reminders` are minutes. */
export interface BookingServiceInput {
  title: string
  duration: number
  step: number
  break: number
  notice: number
  days_ahead: number
  seats: number
  /** Null takes the working hours of the account. */
  hours: HoursInput | null
  /** Other hours for single dates; an empty list closes the day. */
  exceptions: Record<string, string[][]>
  confirm: boolean
  reminders: number[]
  confirmed_text: string
  cancelled_text: string
  reminder_text: string
}
export interface BookingService extends Omit<BookingServiceInput, 'hours' | 'exceptions'> {
  id: string
  hours: Pick<Hours, 'timezone' | 'days'> | null
  exceptions: Record<string, [string, string][]>
  /** Null while there are no hours to take the times from. */
  timezone: string | null
  upcoming: number
}
export type BookingState = 'pending' | 'confirmed' | 'cancelled' | 'done'
/** A visit of a person or a time the owner has closed. */
export interface Booking {
  id: number
  service: string
  title: string
  timezone: string
  kind: 'visit' | 'block'
  contact: { id: string; username: string | null; first_name: string | null } | null
  starts_at: number
  ends_at: number
  state: BookingState
  created_at: number
  note: string | null
  run_id: number | null
  reminders: { minutes: number; at: number; state: 'planned' | 'window_closed' | 'sent' | 'unconfirmed' | 'not_sendable' | 'not_sent' }[]
}
/** What the person hears about a decision of the owner. */
export type BookingNotice = 'queued' | 'window_closed' | 'stopped' | 'no_text' | 'not_sendable' | 'nobody'
export interface BookingFeed { available: boolean; url: string | null }

/** A code word as `GET /words` shows it. A draft may hold anything under any key of a spec. */
export type WordSpec = Record<string, unknown>

export interface WordAgent { name: string; at: number }

export interface WordSummary {
  key: string
  /** null for a word that only has a draft. */
  active: boolean | null
  live: boolean
  words: string[]
  media_ids: string[]
  greeting: string
  button: string
  links: string[]
  revision: string | null
  created_at: number
  updated_at: number
  results: { started: number; delivered: number }
  draft: { revision: string; agent: WordAgent | null; updated_at: number; issues: number } | null
}

export interface Word extends Omit<WordSummary, 'draft'> {
  spec: WordSpec | null
  draft: {
    revision: string
    agent: WordAgent | null
    updated_at: number
    spec: WordSpec
    base: string | null
    issues: ErrorDetail[]
    /** The published word changed since the draft was started. */
    outdated: boolean
  } | null
}
