import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, ListPlus, Plus, Trash2, X } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { useCommon, useFormat, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useResource, type Resource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { href } from '../../lib/router'
import type { Contact, ContactSubscription, Run, RunState, Sequence, SubscriptionFailure, Thread } from '../../types'
import { Avatar, Badge, Button, IconButton, Menu, Notice, Select, Skeleton, useFeedback } from '../../ui'
import { FieldInput, useShowValue, type FieldValue } from './FieldInput'
import { TagChip, TagPicker } from './Tags'
import { loadAll, usePersonName, useProblem, type Registry } from './api'
import { T } from './texts'

const TEXT = { type: 'text' as const }

/** Everything known about one person. Every edit saves by itself. */
export function Person({ contact, thread, registry, refresh = 0, onChange, onThread, onErased, onNewField }: {
  contact: Contact; thread?: Thread; registry: Registry; /** Changes when there is news about the person. */ refresh?: number
  onChange: (next: Contact) => void; onThread?: (patch: { status?: Thread['status']; assignee?: string | null }) => void
  onErased: () => void; onNewField?: () => void
}) {
  const t = useMessages(T)
  const format = useFormat()
  const { channel, profile_link, allows_mailings } = useChannel()
  const { canAnswer, canEdit } = useRole()
  const show = useShowValue()
  const nameOf = usePersonName()
  const problem = useProblem()
  const { toast, confirm } = useFeedback()
  const name = nameOf(contact)

  const apply = async (work: Promise<Contact>) => {
    try {
      const { flow_refused, ...next } = await work
      onChange(next)
      if (flow_refused) toast(t.flowRefused, 'danger')
    } catch (error) { toast(problem(error), 'danger') }
  }
  const profile = (patch: Partial<Contact>) => void apply(request<Contact>('PATCH', `/contacts/${contact.id}`, { body: patch }))
  const addTag = (key: string) => void apply(request<Contact>('POST', `/contacts/${contact.id}/tags`, { body: { tag: key } }))
  const dropTag = (key: string) => void apply(request<Contact>('DELETE', `/contacts/${contact.id}/tags/${key}`))
  const setField = (key: string, value: FieldValue | null) => void apply(value === null
    ? request<Contact>('DELETE', `/contacts/${contact.id}/fields/${key}`)
    : request<Contact>('PUT', `/contacts/${contact.id}/fields/${key}`, { body: { value } }))
  const setConsent = async (optin: string) => {
    if (optin !== 'in' && optin !== 'out') return
    if (optin === 'out' && !await confirm({ title: t.stopAskTitle, text: t.stopAskText, action: t.stopAsk, danger: true })) return
    profile({ optin })
  }
  const erase = async () => {
    const yes = await confirm({ title: t.eraseTitle(name), text: <>{t.eraseText}<br /><br />{channel === 'web' ? t.eraseSite : t.eraseText2}</>, action: t.erase, danger: true })
    if (!yes) return
    try {
      await request('DELETE', `/contacts/${contact.id}`, { query: { erase: 'true' } })
      toast(t.erased)
      onErased()
    } catch (error) { toast(problem(error), 'danger') }
  }

  return (
    <div className="person-panel">
      <header className="person-panel__head">
        <Avatar name={name} size={56} face={{ person: contact.id }} />
        <div className="truncate">
          <h2 className="truncate">{name}</h2>
          {contact.username && !profile_link && <p className="truncate">@{contact.username}</p>}
          {contact.username && profile_link && (
            <a className="person-panel__link" href={`${profile_link}${encodeURIComponent(contact.username)}`} target="_blank" rel="noreferrer" title={t.openProfile}>
              <span className="truncate">@{contact.username}</span><ArrowUpRight size={14} aria-hidden />
            </a>
          )}
          <p className="faint">{contact.last_user_action_at ? t.lastSeen(format.ago(contact.last_user_action_at)) : t.neverSeen}</p>
        </div>
      </header>

      <section>
        <h3>{t.tags}</h3>
        <div className="tags">
          {contact.tags.map((key) => <TagChip key={key} name={registry.tagName(key)} onRemove={canAnswer ? () => dropTag(key) : undefined} />)}
          {!canAnswer && !contact.tags.length && <p className="faint">{t.untagged}</p>}
          {canAnswer && <TagPicker registry={registry} selected={contact.tags} canCreate={canEdit} onPick={(tag) => contact.tags.includes(tag.key) ? dropTag(tag.key) : addTag(tag.key)}
            trigger={(props) => <button type="button" className="tag tag--add" {...props}><Plus size={13} aria-hidden />{t.addTag}</button>} />}
        </div>
      </section>

      <section>
        <h3>{t.fields}</h3>
        {!canAnswer ? <dl className="props">
          <Said label={t.name} value={contact.first_name} />
          <Said label={t.email} value={contact.email} />
          {registry.fields.map((field) => <Said key={field.key} label={field.name} value={show(field, contact.fields[field.key])} />)}
          <Said label={t.consent} value={{ in: t.cIn, out: t.cOut, unknown: t.cUnknown }[contact.optin]} />
          {thread && <>
            <Said label={t.conversation} value={{ open: t.stOpen, closed: t.stClosed, snoozed: t.stSnoozed }[thread.status]} />
            <Said label={t.assignee} value={thread.assignee} />
          </>}
        </dl> : <dl className="props">
          <Row label={t.name}><FieldInput field={TEXT} label={t.name} className="quiet" placeholder={t.addValue} value={contact.first_name} onSave={(value) => profile({ first_name: value as string | null })} /></Row>
          <Row label={t.email}><FieldInput field={TEXT} label={t.email} className="quiet" placeholder={t.addValue} value={contact.email}
            check={(text) => /^\S+@\S+\.\S+$/.test(text) ? null : t.badEmail} onSave={(value) => profile({ email: value === null ? null : String(value).trim() })} /></Row>
          {registry.fields.map((field) => (
            <Row key={field.key} label={field.name}>
              <FieldInput key={contact.id} field={field} label={field.name} className="quiet" placeholder={t.addValue} value={contact.fields[field.key]} onSave={(value) => setField(field.key, value)} />
            </Row>
          ))}
          <Row label={t.consent}>
            <Select className="quiet" aria-label={t.consent} value={contact.optin} data-tone={contact.optin === 'out' ? 'danger' : undefined} onChange={(event) => void setConsent(event.target.value)}>
              {contact.optin === 'unknown' && <option value="unknown">{t.cUnknown}</option>}
              <option value="in">{t.cIn}</option><option value="out">{t.cOut}</option>
            </Select>
          </Row>
          {thread && onThread && <>
            <Row label={t.conversation}>
              <Select className="quiet" aria-label={t.conversation} value={thread.status} onChange={(event) => onThread({ status: event.target.value as Thread['status'] })}>
                <option value="open">{t.stOpen}</option><option value="closed">{t.stClosed}</option>
                {thread.status === 'snoozed' && <option value="snoozed">{t.stSnoozed}</option>}
              </Select>
            </Row>
            <Row label={t.assignee}><FieldInput field={TEXT} label={t.assignee} className="quiet" placeholder={t.assigneeHint} value={thread.assignee} onSave={(value) => onThread({ assignee: value === null ? null : String(value).trim() })} /></Row>
          </>}
        </dl>}
        {canEdit && onNewField && <Button variant="ghost" size="s" icon={Plus} className="person-panel__add" onClick={onNewField}>{t.addField}</Button>}
      </section>

      {allows_mailings && <Sequences key={`s${contact.id}`} contactId={contact.id} refresh={refresh} />}
      <Flows key={`f${contact.id}`} contactId={contact.id} refresh={refresh} />

      <details className="person-panel__tech">
        <summary>{t.tech}</summary>
        <dl className="props"><Row label={t.igId}><code>{contact.id}</code></Row></dl>
      </details>
      {canEdit && <Button variant="ghost" size="s" icon={Trash2} className="person-panel__erase" onClick={() => void erase()}>{t.erase}</Button>}
    </div>
  )
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="props__row"><dt className="truncate" title={label}>{label}</dt><dd>{children}</dd></div>
}

/** A detail as text, for a key that may not change it. */
function Said({ label, value }: { label: string; value: string | null | undefined }) {
  const t = useMessages(T)
  return <Row label={label}><p className={value ? 'props__text' : 'props__text faint'}>{value || t.notSet}</p></Row>
}

/** Loads the resource again when `refresh` changes, but not on the first render. */
function useRefresh(refresh: number, ...all: Resource<unknown>[]) {
  const seen = useRef(refresh)
  useEffect(() => {
    if (seen.current === refresh) return
    seen.current = refresh
    all.forEach((item) => item.reload())
  }, [refresh])  // eslint-disable-line react-hooks/exhaustive-deps
}

function Failed({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const common = useCommon()
  const problem = useProblem()
  return <Notice tone="danger" action={<Button size="s" onClick={onRetry}>{common.retry}</Button>}>{problem(error)}</Notice>
}

const PAST = 3
/** Active sequences with the next message, then the ones that are over. */
function Sequences({ contactId, refresh }: { contactId: string; refresh: number }) {
  const t = useMessages(T)
  const format = useFormat()
  const problem = useProblem()
  const { toast } = useFeedback()
  const { canAnswer } = useRole()
  const all = useResource('sequences', (signal) => loadAll<Sequence>('/sequences', signal))
  const mine = useResource(`sequences:${contactId}`, (signal) => loadAll<ContactSubscription>(`/contacts/${contactId}/sequences`, signal, {}, 200))
  const [whole, setWhole] = useState(false)
  useRefresh(refresh, mine as Resource<unknown>)
  const add = async (key: string) => {
    try { await request('POST', `/contacts/${contactId}/sequences/${key}`); mine.reload() }
    catch (error) { toast(error instanceof ApiError && error.status === 409 ? t.sequenceClosed : problem(error), 'danger') }
  }
  const leave = async (item: ContactSubscription) => {
    try { await request('DELETE', `/contacts/${contactId}/sequences/${item.sequence_key}`); toast(t.left_(item.sequence_name)); mine.reload() }
    catch (error) { toast(problem(error), 'danger') }
  }
  const error = all.error ?? mine.error
  if (!all.data || !mine.data) {
    return <section><h3>{t.sequences}</h3>{error ? <Failed error={error} onRetry={() => { all.reload(); mine.reload() }} /> : <Skeleton height={44} />}</section>
  }
  const active = mine.data.filter((item) => item.state === 'active')
  const past = mine.data.filter((item) => item.state !== 'active')
  const free = !canAnswer ? [] : all.data.filter((item) => item.active !== false && !active.some((one) => one.sequence_key === item.key))
  const over = { done: t.sDone, cancelled: t.sCancelled, failed: t.sFailed }
  const why: Record<SubscriptionFailure, string> = {
    window_closed: t.sWindow, rejected: t.sRejected, unconfirmed: t.sUnconfirmed, not_connected: t.sConnection, opted_out: t.sOptedOut, sequence_off: t.sOff, mailings_not_allowed: t.sNotAllowed, not_sent: t.sNotSent,
  }
  // The history also names sequences that are deleted by now.
  const name = (item: ContactSubscription) => all.data?.some((one) => one.key === item.sequence_key)
    ? <a className="truncate" href={href('sequences', item.sequence_key)}>{item.sequence_name}</a> : <span className="truncate">{item.sequence_name}</span>
  return (
    <section>
      <h3>{t.sequences}</h3>
      {mine.data.length === 0 && <p className="faint">{all.data.length ? t.notInSequences : t.noSequences}</p>}
      {mine.data.length > 0 && (
        <ul className="runs">
          {active.map((item) => (
            <li key={item.id}>
              <div className="truncate">{name(item)}
                <small className="faint">{item.next_due_at ? t.nextMessage(format.dateTime(item.next_due_at)) : t.addedAt(format.dateTime(item.created_at))}</small></div>
              {canAnswer && <IconButton size="s" icon={X} label={t.leaveSequence(item.sequence_name)} onClick={() => void leave(item)} />}
            </li>
          ))}
          {past.slice(0, whole ? undefined : PAST).map((item) => (
            <li key={item.id}>
              <div className="truncate">{name(item)}<small className="faint">{t.addedAt(format.dateTime(item.created_at))}</small>
                {item.state === 'failed' && item.reason && <small>{why[item.reason]}</small>}</div>
              <Badge tone={item.state === 'failed' ? 'danger' : undefined}>{over[item.state as keyof typeof over]}</Badge>
            </li>
          ))}
        </ul>
      )}
      {(free.length > 0 || past.length > PAST && !whole) && (
        <div className="person-panel__pair">
          {free.length > 0 && <Menu items={free.map((item) => ({ label: item.name, onSelect: () => void add(item.key) }))}
            trigger={(props) => <Button size="s" icon={ListPlus} {...props}>{t.addSequence}</Button>} />}
          {past.length > PAST && !whole && <Button size="s" variant="ghost" onClick={() => setWhole(true)}>{t.showPast(past.length - PAST)}</Button>}
        </div>
      )}
    </section>
  )
}

const RUN_TONE: Partial<Record<RunState, 'ok' | 'warn' | 'danger' | 'info'>> = { running: 'info', waiting: 'warn', delayed: 'warn', failed: 'danger' }
const OVER: RunState[] = ['done', 'failed', 'cancelled']
function Flows({ contactId, refresh }: { contactId: string; refresh: number }) {
  const t = useMessages(T)
  const format = useFormat()
  const runs = useResource(`runs:${contactId}`, (signal) => call<Run[]>('/runs', { query: { contact_id: contactId, limit: 5 }, signal }))
  useRefresh(refresh, runs as Resource<unknown>)
  const state: Record<RunState, string> = { done: t.rDone, running: t.rRunning, waiting: t.rWaiting, delayed: t.rDelayed, paused: t.rPaused, failed: t.rFailed, cancelled: t.rCancelled }
  const times = (run: Run) => {
    const began = format.dateTime(run.created_at)
    if (run.state === 'delayed' && run.next_due_at) return t.runNext(began, format.dateTime(run.next_due_at))
    // The same minute twice says nothing.
    if (!OVER.includes(run.state) || format.dateTime(run.updated_at) === began) return t.runBegan(began)
    const sameDay = format.date(run.updated_at) === format.date(run.created_at)
    return t.runEnded(began, sameDay ? format.time(run.updated_at) : format.dateTime(run.updated_at))
  }
  return (
    <section>
      <h3>{t.flows}</h3>
      {!runs.data ? runs.error ? <Failed error={runs.error} onRetry={runs.reload} /> : <Skeleton height={44} /> : !runs.data.length ? <p className="faint">{t.noFlows}</p> : (
        <ul className="runs">
          {runs.data.map((run) => (
            <li key={run.id}>
              <div className="truncate"><a className="truncate" href={href('flows', run.flow_id)}>{run.flow_name}</a><small className="faint">{times(run)}</small></div>
              <Badge tone={RUN_TONE[run.state]}>{state[run.state] ?? run.state}</Badge>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
