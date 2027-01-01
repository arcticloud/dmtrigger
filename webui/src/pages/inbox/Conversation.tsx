import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ArrowDown, ArrowLeft, ArrowUpRight, CircleCheck, EllipsisVertical, File, Image, ImageOff, Lock, Mic, MessageCircle, PanelRight, Pause, Play, Pointer, RotateCcw, SendHorizontal, StickyNote, Video } from 'lucide-react'
import { ApiError, request } from '../../client'
import { useCommon, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { href } from '../../lib/router'
import type { Contact, FailureReason, MediaKind, Message, MessageButton, MessageCard, MessageStatus, Note, Thread } from '../../types'
import { Avatar, Button, Empty, IconButton, Menu, Notice, Segmented, Skeleton, useFeedback, type MenuItem } from '../../ui'
import { draft, isPaused, loadAll, mediaWords, newKey, useMedia, useNow, useOutbox, usePersonName, useProblem, useReasons, useTranscript, useWhen, type Outgoing } from './api'
import { T } from './texts'
import { useSavedReplies } from './SavedReplies'
import { pictureSrc } from '../../lib/picture'

/** Instagram counts bytes, people count characters: 1000 bytes is 1000 latin or 500 cyrillic letters. */
const REPLY_BYTES = 1000
const NOTE_CHARS = 4096
/** The server stops sending this many seconds before the 24 hours are over. */
const SEND_MARGIN = 300
const bytes = (text: string) => new TextEncoder().encode(text).length
const GROUP_GAP = 300

type Entry =
  | { kind: 'message'; id: string; at: number; side: 'in' | 'auto' | 'you'; message: Message }
  | { kind: 'note'; id: string; at: number; side: 'note'; note: Note }
  | { kind: 'out'; id: string; at: number; side: 'you'; item: Outgoing }

export function Conversation({ thread, contact, news, onThread, onSent, onBack, personOpen, onTogglePerson }: {
  thread: Thread; contact: Contact | undefined; news: number
  onThread: (next: Thread) => void; onSent: () => void
  onBack: () => void; personOpen: boolean; onTogglePerson: () => void
}) {
  const t = useMessages(T)
  const common = useCommon()
  const when = useWhen()
  const now = useNow()
  const nameOf = usePersonName()
  const problem = useProblem()
  const { toast } = useFeedback()
  const { canAnswer } = useRole()
  const transcript = useTranscript(thread.id)
  const { items, sync, merge } = transcript
  const reasons = useReasons(thread.contact_id, items)
  const notes = useResource(`notes:${thread.id}`, (signal) => loadAll<Note>(`/inbox/threads/${thread.id}/notes`, signal))
  const outbox = useOutbox(thread.id)
  const [toEdit, setToEdit] = useState<{ text: string } | null>(null)
  const person = contact ?? thread.contact
  const name = nameOf(person)
  const paused = isPaused(thread, now)

  useEffect(() => { if (news) void sync().catch(() => {}) }, [news, sync])

  // An answer whose confirmation got lost may still be on the server: once it shows up there, the local copy goes away.
  const waiting = outbox.list.filter((item) => !items?.some((message) => message.id > item.afterId && message.author_type === 'agent' && message.text === item.text))

  // One at a time: two quick answers must arrive in the order they were written.
  const line = useRef(Promise.resolve())
  const deliver = (item: Outgoing) => {
    outbox.put({ ...item, state: 'sending', reason: undefined })
    line.current = line.current.then(() => post(item))
  }
  const post = async (item: Outgoing) => {
    try {
      const message = await request<Message>('POST', `/inbox/threads/${thread.id}/messages`, { body: { text: item.text }, headers: { 'Idempotency-Key': item.key } })
      merge([message])
      outbox.drop(item.key)
      onSent()
      // Delivery usually takes a moment; the event stream tells about it, this covers a stream that is down.
      window.setTimeout(() => void sync().catch(() => {}), 2500)
    } catch (error) {
      const refused = error instanceof ApiError && error.status >= 400 && error.status < 500
      outbox.put({ ...item, state: 'failed', final: refused, reason: refused ? `${t.notSent} ${problem(error)}` : undefined })
    }
  }
  const send = (text: string) => deliver({ key: newKey(), text, afterId: items?.at(-1)?.id ?? 0, at: Date.now() / 1000, state: 'sending' })
  const addNote = async (body: string) => {
    const note = await request<Note>('POST', `/inbox/threads/${thread.id}/notes`, { body: { body } })
    notes.setData((all) => [...(all ?? []), note])
  }
  const change = async (work: Promise<Thread>) => {
    try { onThread(await work) } catch (error) { toast(problem(error), 'danger') }
  }
  const path = `/inbox/threads/${thread.id}`
  const resume = () => change(request<Thread>('POST', `${path}/resume`))
  const closed = thread.status === 'closed'
  const setStatus = () => change(request<Thread>('PATCH', path, { body: { status: closed ? 'open' : 'closed' } }))
  const menu: MenuItem[] = [
    paused ? { label: t.resume, icon: Play, onSelect: () => void resume() }
      : { label: t.pause, icon: Pause, onSelect: () => void change(request<Thread>('POST', `${path}/pause`)) },
    { label: closed ? t.reopen : t.close, icon: closed ? RotateCcw : CircleCheck, onSelect: () => void setStatus() },
  ]

  const entries = useMemo<Entry[]>(() => {
    const from = transcript.hasOlder ? items?.[0]?.created_at ?? 0 : 0
    const sent: Entry[] = (items ?? []).map((message) => ({
      kind: 'message', id: `m${message.id}`, at: message.created_at, message,
      side: message.direction === 'in' ? 'in' : message.author_type === 'agent' ? 'you' : 'auto',
    }))
    const own: Entry[] = (notes.data ?? []).filter((note) => note.created_at >= from).map((note) => ({ kind: 'note', id: `n${note.id}`, at: note.created_at, side: 'note', note }))
    return [...sent, ...own].sort((a, b) => a.at - b.at)
  }, [items, notes.data, transcript.hasOlder])
  const all: Entry[] = [...entries, ...waiting.map((item): Entry => ({ kind: 'out', id: item.key, at: item.at, side: 'you', item }))]

  const trouble: Partial<Record<MessageStatus, string>> = { failed: t.failed, expired: t.expired, cancelled: t.cancelled, unconfirmed: t.unconfirmed }
  const why: Record<FailureReason, string> = {
    window_closed: t.whyWindow, user_unavailable: t.whyPerson, comment_not_eligible: t.whyComment, other_app: t.whyOtherApp, no_permission: t.whyPermission,
    not_connected: t.whyConnection, thread_refused: t.whyThread, rejected: t.whyRejected, not_sent: t.whyNotSent, too_long: t.whyLong, internal_error: t.whyInternal,
  }
  const author = { in: name, auto: t.auto, you: t.you, note: t.note }

  return (
    <section className="talk" aria-label={name}>
      <header className="talk__head">
        <IconButton label={t.toInbox} icon={ArrowLeft} className="talk__back" onClick={onBack} />
        <button type="button" className="person talk__person" onClick={onTogglePerson} aria-expanded={personOpen} title={personOpen ? t.hidePerson : t.showPerson}>
          <Avatar name={name} size={38} face={person ? { person: person.id } : undefined} />
          <span className="truncate">
            <span className="person__name truncate">{name}</span>
            {person?.username && person.first_name && <small className="faint truncate">@{person.username}</small>}
          </span>
        </button>
        <div className="talk__actions">
          {canAnswer && <>
            <Button size="s" className="talk__close" icon={closed ? RotateCcw : CircleCheck} onClick={() => void setStatus()}>{closed ? t.reopen : t.close}</Button>
            <Menu items={menu} trigger={(props) => <IconButton label={common.more} icon={EllipsisVertical} size="s" {...props} />} />
          </>}
          <IconButton label={personOpen ? t.hidePerson : t.showPerson} icon={PanelRight} size="s" aria-pressed={personOpen} onClick={onTogglePerson} />
        </div>
      </header>

      {transcript.error && !items ? <div className="talk__state"><Notice tone="danger" action={<Button size="s" onClick={transcript.retry}>{common.retry}</Button>}>{problem(transcript.error)}</Notice></div>
        : !items ? <ChatSkeleton />
          : <Scroller key={thread.id} entries={all} hasOlder={transcript.hasOlder} loadOlder={transcript.older}>
              {all.length === 0 && <Empty icon={StickyNote} title={t.noMessages} />}
              {!transcript.hasOlder && all.length > 0 && <p className="talk__start">{t.start}</p>}
              {all.map((entry, at) => {
                const before = all[at - 1]
                const after = all[at + 1]
                const newDay = !before || when.day(before.at) !== when.day(entry.at)
                const joins = (a: Entry | undefined, b: Entry | undefined) => !!a && !!b && a.side === b.side && a.side !== 'note' && kindOf(a) === kindOf(b) && b.at - a.at < GROUP_GAP && when.day(a.at) === when.day(b.at)
                const first = !joins(before, entry)
                const last = !joins(entry, after)
                const kind = kindOf(entry)
                const reason = entry.kind === 'message' && reasons.get(entry.message.id)
                const problemText = entry.kind === 'message' ? (entry.message.status === 'failed' && reason && why[reason]) || trouble[entry.message.status]
                  : entry.kind === 'out' && entry.item.state === 'failed' ? entry.item.reason ?? t.retrySafe : null
                const by = kind === 'comment' ? (entry.side === 'in' ? t.comment : t.publicReply) : entry.side === 'in' ? null : author[entry.side]
                const waits = entry.kind === 'out' ? t.sending : entry.kind === 'message' && entry.message.status === 'queued' ? t.queued : null
                const says = entry.side === 'note' ? t.noteOnly : waits ?? (entry.side === 'in' ? null : kind === 'comment' ? t.published : t.delivered)
                return (
                  <div key={entry.id}>
                    {newDay && <p className="talk__day"><span>{when.day(entry.at)}</span></p>}
                    <article className="msg" data-side={entry.side} data-kind={kind} data-first={first || undefined} data-last={last || undefined} data-waiting={waits && !problemText ? true : undefined}>
                      {first && by && <p className="msg__author">{kind === 'comment' && <MessageCircle size={13} aria-hidden />}{by}</p>}
                      <div className="msg__bubble"><span className="sr-only">{author[entry.side]}: </span>
                        {entry.kind === 'message' ? <Content message={entry.message} /> : <Linked text={entry.kind === 'note' ? entry.note.body : entry.item.text} />}
                      </div>
                      {entry.kind === 'message' && !!entry.message.quick_replies?.length && (
                        <ul className="msg__replies" aria-label={t.quickReplies} title={t.quickReplies}>{entry.message.quick_replies.map((title, index) => <li key={index}>{title}</li>)}</ul>
                      )}
                      {problemText ? (
                        <div className="msg__problem" data-tone={entry.kind === 'message' && entry.message.status === 'cancelled' ? 'quiet' : undefined} role={entry.kind === 'out' ? 'alert' : undefined}>
                          <span>{problemText}</span>
                          {(reason === 'no_permission' || reason === 'not_connected') && <a href={href('settings', 'account')}>{t.toSettings}</a>}
                          {canAnswer && entry.kind === 'out' && (entry.item.final
                            ? <><button type="button" onClick={() => { setToEdit({ text: entry.item.text }); outbox.drop(entry.item.key) }}>{t.editText}</button>
                              <button type="button" onClick={() => outbox.drop(entry.item.key)}>{t.remove}</button></>
                            : <button type="button" onClick={() => deliver(entry.item)}>{common.retry}</button>)}
                        </div>
                      ) : last && <p className="msg__meta">{says && <>{says}<i aria-hidden>·</i></>}<time dateTime={new Date(entry.at * 1000).toISOString()}>{when.time(entry.at)}</time></p>}
                    </article>
                  </div>
                )
              })}
            </Scroller>}

      {canAnswer ? <Composer key={thread.id} threadId={thread.id} name={name} contact={contact} thread={thread} now={now} paused={paused}
        toEdit={toEdit} onSend={send} onNote={addNote} onResume={() => void resume()} />
        : <footer className="composer"><p className="composer__inner composer__closed"><Lock size={16} aria-hidden />{t.lookOnly}</p></footer>}
    </section>
  )
}

function ChatSkeleton() {
  return (
    <div className="talk__scroll" aria-busy>
      <div className="talk__inner talk__skeleton">
        {[52, 38, 60, 30, 46].map((width, at) => <div key={at} data-right={at % 2 ? true : undefined}><Skeleton height={at % 2 ? 40 : 62} width={`${width}%`} /></div>)}
      </div>
    </div>
  )
}

const kindOf = (entry: Entry) => entry.kind === 'message' && (entry.message.type === 'comment' || entry.message.type === 'press') ? entry.message.type : 'direct'

function Content({ message }: { message: Message }) {
  const t = useMessages(T)
  if (message.type === 'press') return <><Pointer size={15} aria-hidden /><span>{message.text ? t.pressed(message.text) : t.pressedSome}</span></>
  if (message.type === 'unsent') return <span className="faint">{t.unsent}</span>
  if (message.type === 'image') return <Picture url={message.image_url ?? message.text} />
  if (message.type === 'cards' && message.cards) return <div className="msg__cards" tabIndex={0} role="group" aria-label={t.cards}>{message.cards.map((card, at) => <Card key={at} card={card} />)}</div>
  if (message.media?.length) return <Files media={message.media} text={message.text} />
  return <><Linked text={message.text} />{!!message.buttons?.length && <Buttons items={message.buttons} />}</>
}

const MEDIA_ICONS = { image: Image, audio: Mic, video: Video, file: File }

/** Files are not kept here, so the bubble only says what came. */
function Files({ media, text }: { media: MediaKind[]; text: string }) {
  const t = useMessages(T)
  return (
    <>
      <span className="msg__files">
        {mediaWords(t, media).map(({ kind, words }) => {
          const Icon = MEDIA_ICONS[kind]
          return <span key={kind} className="msg__file"><Icon size={16} aria-hidden />{words}</span>
        })}
        <small>{t.viewThere}</small>
      </span>
      {text && <span><Linked text={text} /></span>}
    </>
  )
}

function Card({ card }: { card: MessageCard }) {
  const [failed, setFailed] = useState(false)
  return (
    <div className="msg__card">
      {card.image_url && (failed ? <span className="msg__card-lost"><ImageOff size={20} strokeWidth={1.6} aria-hidden /></span>
        : <img src={pictureSrc(card.image_url)} alt="" referrerPolicy="no-referrer" decoding="async" onError={() => setFailed(true)} />)}
      <div className="msg__card-text"><b>{card.title}</b>{card.subtitle && <p>{card.subtitle}</p>}</div>
      {!!card.buttons?.length && <Buttons items={card.buttons} />}
    </div>
  )
}

/** What the person saw under the text. Links open, the rest only shows what there was to tap. */
function Buttons({ items }: { items: MessageButton[] }) {
  return (
    <span className="msg__buttons">
      {items.map((item, at) => item.url ? <a key={at} href={item.url} target="_blank" rel="noreferrer nofollow">{item.title}<ArrowUpRight size={13} aria-hidden /></a> : <span key={at}>{item.title}</span>)}
    </span>
  )
}

function Picture({ url }: { url: string }) {
  const t = useMessages(T)
  const [failed, setFailed] = useState(false)
  if (!failed) {
    return (
      <a className="picture" href={pictureSrc(url)} target="_blank" rel="noreferrer">
        <img src={pictureSrc(url)} alt={t.picture} referrerPolicy="no-referrer" decoding="async" onError={() => setFailed(true)} />
      </a>
    )
  }
  return (
    <span className="picture picture--lost">
      <ImageOff size={20} strokeWidth={1.6} aria-hidden /><span>{t.pictureLost} <a href={url} target="_blank" rel="noreferrer">{t.openPicture}</a></span>
    </span>
  )
}

/** Links open in a new tab; everything else in a message stays plain text. */
function Linked({ text }: { text: string }): ReactNode {
  return text.split(/(https?:\/\/[^\s<>"]+[^\s<>".,;:!?)\]»”])/g).map((part, at) =>
    at % 2 ? <a key={at} href={part} target="_blank" rel="noreferrer nofollow">{part}</a> : part)
}

/** Stays at the bottom while the reader is there, keeps the place when earlier messages load, and counts what came meanwhile. */
function Scroller({ entries, hasOlder, loadOlder, children }: { entries: Entry[]; hasOlder: boolean; loadOlder: () => Promise<void>; children: ReactNode }) {
  const t = useMessages(T)
  const ref = useRef<HTMLDivElement>(null)
  const inner = useRef<HTMLDivElement>(null)
  const atBottom = useRef(true)
  const shape = useRef({ first: '', last: '', count: 0, height: 0 })
  const [away, setAway] = useState(false)
  const [unseen, setUnseen] = useState(0)
  const [busy, setBusy] = useState(false)
  const down = useCallback((smooth: boolean) => {
    const node = ref.current
    node?.scrollTo({ top: node.scrollHeight, behavior: smooth && !window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'smooth' : 'auto' })
  }, [])

  useLayoutEffect(() => {
    const node = ref.current
    if (!node) return
    const next = { first: entries[0]?.id ?? '', last: entries.at(-1)?.id ?? '', count: entries.length, height: node.scrollHeight }
    const was = shape.current
    shape.current = next
    if (!was.count) { down(false); return }
    if (next.first !== was.first && next.last === was.last) { node.scrollTop += next.height - was.height; return }
    if (next.last === was.last) { if (atBottom.current) down(false); return }
    const newest = entries.at(-1)
    if (atBottom.current || newest?.kind === 'out') down(false)
    else setUnseen((count) => count + Math.max(1, next.count - was.count))
  }, [entries, down])

  const measure = useCallback(() => {
    const node = ref.current
    if (!node) return
    atBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 60
    setAway(!atBottom.current)
    if (atBottom.current) setUnseen(0)
  }, [])
  // The composer, the window and the messages change height too; the last message must stay in view.
  useEffect(() => {
    if (!ref.current || !inner.current) return
    const observer = new ResizeObserver(() => { if (atBottom.current) down(false); measure() })
    observer.observe(ref.current)
    observer.observe(inner.current)
    return () => observer.disconnect()
  }, [down, measure])

  const older = useCallback(async () => {
    if (!hasOlder || busy) return
    setBusy(true)
    await loadOlder().catch(() => {})
    setBusy(false)
  }, [hasOlder, busy, loadOlder])

  return (
    <div className="talk__body">
      <div ref={ref} className="talk__scroll" tabIndex={0} role="log" aria-label={t.conversation}
        onScroll={(event) => {
          measure()
          if (event.currentTarget.scrollTop < 200) void older()
        }}>
        <div ref={inner} className="talk__inner">
          {hasOlder && <p className="talk__start" aria-live="polite">{busy ? t.loadingOlder : <button type="button" onClick={() => void older()}>{t.older}</button>}</p>}
          {children}
        </div>
      </div>
      {away && (
        <button type="button" className="talk__down" data-new={unseen > 0 || undefined} aria-label={unseen ? t.newMessages(unseen) : t.toBottom} title={t.toBottom} onClick={() => down(true)}>
          {unseen > 0 && t.newMessages(unseen)}<ArrowDown size={16} aria-hidden />
        </button>
      )}
    </div>
  )
}

function Composer({ threadId, name, contact, thread, now, paused, toEdit, onSend, onNote, onResume }: {
  threadId: number; name: string; contact: Contact | undefined; thread: Thread; now: number; paused: boolean
  toEdit: { text: string } | null; onSend: (text: string) => void; onNote: (text: string) => Promise<void>; onResume: () => void
}) {
  const t = useMessages(T)
  const when = useWhen()
  const problem = useProblem()
  const { toast } = useFeedback()
  const touch = useMedia('(pointer: coarse)')
  const [mode, setMode] = useState<'reply' | 'note'>('reply')
  const [text, setTextState] = useState(() => draft.get(`${threadId}:reply`))
  const [busy, setBusy] = useState(false)
  const box = useRef<HTMLTextAreaElement>(null)
  const setText = useCallback((next: string) => { setTextState(next); draft.set(`${threadId}:${mode}`, next) }, [threadId, mode])
  const switchTo = (next: 'reply' | 'note') => { setMode(next); setTextState(draft.get(`${threadId}:${next}`)); window.setTimeout(() => box.current?.focus()) }

  useEffect(() => {
    if (!toEdit) return
    setMode('reply')
    setTextState(toEdit.text)
    draft.set(`${threadId}:reply`, toEdit.text)
    window.setTimeout(() => box.current?.focus())
  }, [toEdit, threadId])
  useLayoutEffect(() => {
    const node = box.current
    if (!node) return
    node.style.height = 'auto'
    node.style.height = `${Math.min(node.scrollHeight + 2, 220)}px`
  }, [text, mode])

  const note = mode === 'note'
  const { window_hours } = useChannel()
  const end = thread.window_closes_at
  const left = end === null ? 0 : end - SEND_MARGIN - now
  const stopped = contact?.optin === 'out'
  const blocked = !note && !!contact && (stopped || left <= 0)
  const size = note ? text.length : bytes(text)
  const limit = note ? NOTE_CHARS : REPLY_BYTES
  const perChar = text.length ? size / text.length : 1
  const over = size > limit
  const ready = !!text.trim() && !over && !busy && !blocked
  const saved = useSavedReplies({ text, setText, enabled: !note && !blocked, box, firstName: (contact ?? thread.contact)?.first_name, touch })

  const submit = async () => {
    if (!ready) return
    const value = text.trim()
    if (!note) { setText(''); onSend(value); return }
    setBusy(true)
    try { await onNote(value); setText('') } catch (error) { toast(problem(error), 'danger') }
    setBusy(false)
    window.setTimeout(() => box.current?.focus())
  }

  return (
    <footer className="composer">
      <div className="composer__inner">
        {paused && (
          <div className="composer__pause">
            <Pause size={15} aria-hidden />
            <span>{thread.automation_paused_forever || !thread.automation_paused_until ? t.paused : t.pausedUntil(when.time(thread.automation_paused_until))} <button type="button" onClick={onResume}>{t.resume}</button></span>
          </div>
        )}
        <div className="composer__box" data-note={note || undefined} data-blocked={blocked || undefined}>
          {blocked ? (
            <div className="composer__blocked">
              <Lock size={17} aria-hidden />
              <div><b>{stopped ? t.stopTitle : t.closedTitle}</b><p>{stopped ? t.stopText : end === null ? t.neverText(name) : t.closedText(name)}</p></div>
            </div>
          ) : (
            <textarea ref={box} rows={1} value={text} placeholder={note ? t.notePlaceholder : t.placeholder} aria-label={note ? t.note : t.reply}
              aria-invalid={over || undefined} onChange={(event) => setText(event.target.value)}
              {...saved.field}
              onKeyDown={(event) => {
                if (saved.onKeyDown(event)) return
                // A phone keyboard has no Shift + Enter, so there Enter is a new line and the button sends.
                if (event.key !== 'Enter' || event.shiftKey || touch || event.nativeEvent.isComposing) return
                event.preventDefault()
                void submit()
              }} />
          )}
          {saved.list}
          <div className="composer__bar">
            <Segmented label={t.kind} value={mode} onChange={switchTo} options={[{ value: 'reply', label: t.reply }, { value: 'note', label: t.note }]} />
            {saved.button}
            <span className="composer__count" data-over={over || undefined} role={over ? 'alert' : undefined}>
              {over ? t.tooLong(Math.ceil((size - limit) / perChar)) : size > limit * .8 ? t.left(Math.floor((limit - size) / perChar)) : ''}
            </span>
            {!blocked && <Button variant="primary" size="s" icon={note ? StickyNote : SendHorizontal} disabled={!ready} busy={busy} title={touch ? undefined : t.keys} onClick={() => void submit()}>{note ? t.saveNote : t.send}</Button>}
          </div>
        </div>
        {!blocked && !note && contact && (
          <p className="composer__hint">
            {window_hours && <span data-soon={left < 3600 || undefined}>{left >= 3600 ? t.hoursLeft(Math.floor(left / 3600)) : t.minutesLeft(Math.max(1, Math.floor(left / 60)))}</span>}
            {!paused && <> {t.willPause}</>}
          </p>
        )}
      </div>
      {saved.dialog}
    </footer>
  )
}
