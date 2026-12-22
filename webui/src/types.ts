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
}

export interface PostbackButton {
  id: string
  type: 'postback'
  title: string
  next: string
}

export type Button = UrlButton | PostbackButton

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
}

/** `GET /flows/{id}/stats`. */
export interface FlowStatsDetail extends FlowStats {
  nodes: Record<string, FlowNodeStats>
}

export interface FlowIssue extends ErrorDetail {
  /** False for a remark that does not stop publishing. */
  blocking: boolean
}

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
  status: 'draft' | 'live' | 'stopped'
  active_version: number | null
  created_at: number
  updated_at: number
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
  last_message: Pick<Message, 'type' | 'direction' | 'author_type' | 'text' | 'created_at' | 'status'> | null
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

/** `comment` is a comment under a post, or a public answer to it when the direction is `out`; `press` is a tapped button. */
export type MessageType = 'text' | 'image' | 'cards' | 'comment' | 'press'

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
  /** Title of the button for a press, the address for an image, card titles for cards. */
  text: string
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
export type SubscriptionFailure = 'window_closed' | 'rejected' | 'unconfirmed' | 'not_connected' | 'opted_out' | 'sequence_off' | 'not_sent'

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
  scopes: ('read' | 'write' | 'admin')[]
  created_at: number
  last_used_at?: number | null
  revoked_at?: number | null
}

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
  login: 'instagram' | 'facebook'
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
