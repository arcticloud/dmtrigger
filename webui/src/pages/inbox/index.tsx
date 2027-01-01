import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowLeft, MessagesSquare, Search, SearchX, WifiOff } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { useCommon, useMessages } from '../../i18n'
import { useDebounced, useResource } from '../../lib/data'
import { useNames } from '../../lib/faces'
import { announce, useLive } from '../../lib/live'
import { useRole } from '../../lib/role'
import { go, href, useRoute } from '../../lib/router'
import type { Contact, Thread } from '../../types'
import { Avatar, Button, Empty, IconButton, Input, Notice, Segmented, Skeleton, useFeedback } from '../../ui'
import { FieldDialog } from '../contacts/Registry'
import { Conversation } from './Conversation'
import { Person } from './Person'
import { useMedia, usePersonName, useProblem, useRegistry, useWhen, type Registry, mediaWords } from './api'
import { T } from './texts'
import './inbox.css'

type Filter = 'needs' | 'open' | 'closed' | 'all'
const PAGE = 50
const QUERY: Record<Filter, Record<string, string>> = { needs: { needs_reply: 'true' }, open: { status: 'open' }, closed: { status: 'closed' }, all: {} }

export default function InboxPage() {
  const t = useMessages(T)
  const { path } = useRoute()
  const routeId = /^\d{1,15}$/.test(path[1] ?? '') ? Number(path[1]) : null
  const registry = useRegistry()
  const wide = useMedia('(min-width: 761px)')
  const roomy = useMedia('(min-width: 1180px)')
  const [person, setPerson] = useState(() => localStorage.getItem('inbox-person') !== 'hidden')
  const [overlay, setOverlay] = useState(false)
  const personOpen = roomy ? person : overlay
  const togglePerson = () => {
    if (!roomy) { setOverlay(!overlay); return }
    localStorage.setItem('inbox-person', person ? 'hidden' : 'shown')
    setPerson(!person)
  }
  useEffect(() => setOverlay(false), [routeId])

  const [filter, setFilter] = useState<Filter>('open')
  const [q, setQ] = useState('')
  const search = useDebounced(q.trim())
  const size = useRef(PAGE)
  const [more, setMore] = useState(false)
  const listKey = `threads:${filter}:${search}`
  useEffect(() => { size.current = PAGE }, [listKey])
  const threads = useResource(listKey, async (signal) => {
    const rows: Thread[] = []
    const query = { ...QUERY[filter], ...(search ? { q: search } : {}) }
    while (rows.length < size.current) {
      const limit = Math.min(200, size.current - rows.length)
      const page = await call<Thread[]>('/inbox/threads', { query: { ...query, limit, offset: rows.length }, signal })
      rows.push(...page)
      if (page.length < limit) break
    }
    setMore(rows.length >= size.current)
    return rows
  })
  const { reload, setData } = threads
  useNames(reload)
  const items = threads.data

  // One counter per open conversation: a change makes it fetch only what is new.
  const [news, setNews] = useState(0)
  const [refresh, setRefresh] = useState(0)
  const opened = useRef<string | null>(null)
  const { offline } = useLive((contacts) => {
    reload()
    if (!contacts || (opened.current && contacts.has(opened.current))) { setNews((n) => n + 1); setRefresh((n) => n + 1) }
  })

  // On a wide screen the first conversation opens by itself, once; the list may reorder later without moving the reader.
  const first = items?.[0]?.id
  useEffect(() => { if (wide && routeId === null && first && !search) window.location.replace(href('inbox', first)) }, [wide, routeId, first, search])

  return (
    <div className="inbox" data-open={routeId !== null || undefined} data-person={personOpen && routeId !== null ? true : undefined}>
      <ThreadList {...{ filter, setFilter, q, setQ, offline, more, registry }} searching={!!search} items={items} error={threads.error} active={routeId}
        onRetry={reload} onMore={() => { if (more && !threads.loading) { size.current += PAGE; reload() } }} />
      {routeId === null
        ? <div className="inbox__none"><Empty icon={MessagesSquare} title={t.pickTitle} text={t.pickText} /></div>
        : <Opened key={routeId} id={routeId} known={threads.data?.find((thread) => thread.id === routeId)} {...{ registry, news, refresh, personOpen }}
            onTogglePerson={togglePerson} onContactId={(id) => { opened.current = id }}
            onThread={(next) => setData((all) => all?.map((thread) => thread.id === next.id ? next : thread))} />}
    </div>
  )
}

function ThreadList({ filter, setFilter, q, setQ, searching, items, error, active, offline, more, onRetry, onMore }: {
  filter: Filter; setFilter: (next: Filter) => void; q: string; setQ: (next: string) => void; searching: boolean
  items: Thread[] | undefined; error: unknown; active: number | null; offline: boolean; more: boolean; registry: Registry
  onRetry: () => void; onMore: () => void
}) {
  const t = useMessages(T)
  const common = useCommon()
  const problem = useProblem()
  const nameOf = usePersonName()
  const when = useWhen()
  const { canEdit } = useRole()
  const filters: { value: Filter; label: string }[] = [
    { value: 'needs', label: t.fNeeds }, { value: 'open', label: t.fOpen }, { value: 'closed', label: t.fClosed }, { value: 'all', label: t.fAll },
  ]
  const nothing = searching
    ? <Empty icon={SearchX} title={t.notFoundTitle} text={t.notFoundText}>{filter !== 'all' && <Button size="s" onClick={() => setFilter('all')}>{t.showAll}</Button>}</Empty>
    : filter === 'needs' ? <Empty icon={MessagesSquare} title={t.emptyNeedsTitle} text={t.emptyNeedsText}><Button size="s" onClick={() => setFilter('all')}>{t.showAll}</Button></Empty>
      : filter === 'all' || filter === 'open' && !items?.length && active === null ? <Empty icon={MessagesSquare} title={t.emptyTitle} text={t.emptyText}>{canEdit && <a className="btn btn--primary btn--s" href={href('flows')}>{t.emptyAction}</a>}</Empty>
        : <Empty icon={MessagesSquare} title={t.emptyFilterTitle} text={t.emptyFilterText}><Button size="s" onClick={() => setFilter('all')}>{t.showAll}</Button></Empty>
  return (
    <aside className="threads" aria-label={t.title}>
      <div className="threads__top">
        <h1>{t.title}</h1>
        <Input icon={Search} type="search" value={q} maxLength={100} placeholder={t.searchPeople} aria-label={t.searchPeople} onChange={(event) => setQ(event.target.value)} />
        <Segmented label={t.filters} value={filter} onChange={setFilter} options={filters} />
      </div>
      {offline && <p className="threads__offline" role="status"><WifiOff size={15} aria-hidden />{t.reconnecting}</p>}
      <div className="threads__scroll" onScroll={(event) => {
        const node = event.currentTarget
        if (node.scrollHeight - node.scrollTop - node.clientHeight < 400) onMore()
      }}>
        {!!error && <div className="threads__state"><Notice tone="danger" action={<Button size="s" onClick={onRetry}>{common.retry}</Button>}>{problem(error)}</Notice></div>}
        {!items ? !error && Array.from({ length: 8 }, (_, at) => (
          <div key={at} className="thread" aria-hidden><span className="thread__ghost" /><span style={{ display: 'grid', gap: 7, flex: 1 }}><Skeleton height={13} width={`${46 + at * 9 % 30}%`} /><Skeleton height={12} width={`${70 + at * 7 % 25}%`} /></span></div>
        )) : !items.length ? nothing : (
          <ul>
            {items.map((thread) => {
              const name = nameOf(thread.contact)
              const last = thread.last_message
              const by = last?.direction === 'out' ? (last.author_type === 'agent' ? t.you : t.auto) : null
              const trouble = last?.status === 'failed' || last?.status === 'expired'
              const says = !last ? t.noMessages : last.type === 'unsent' ? t.unsent : last.media?.length ? [mediaWords(t, last.media).map((one) => one.words).join(' · '), last.text].filter(Boolean).join(': ')
                : last.type === 'image' ? t.picture : last.type === 'press' ? (last.text ? t.pressed(last.text) : t.pressedSome)
                : last.type === 'comment' ? <><span className="faint">{last.direction === 'in' ? t.commentShort : t.publicReplyShort}: </span>{last.text}</> : last.text
              return (
                <li key={thread.id}>
                  <a className="thread" href={href('inbox', thread.id)} aria-current={thread.id === active ? 'true' : undefined} data-needs={thread.needs_reply || undefined}>
                    <Avatar name={name} size={42} face={thread.contact ? { person: thread.contact.id } : undefined} />
                    <span className="thread__text">
                      <span className="thread__top"><b className="truncate">{name}</b><time>{when.short(last?.created_at ?? thread.updated_at ?? 0)}</time></span>
                      <span className="thread__bottom">
                        <span className="truncate" data-danger={trouble || undefined}>
                          {by && last?.type !== 'comment' && <span className="faint">{by}: </span>}{says}
                        </span>
                        {thread.needs_reply ? <span className="thread__dot" title={t.needs}><span className="sr-only">{t.needs}</span></span>
                          : thread.status === 'closed' && filter !== 'closed' ? <span className="thread__closed">{t.closedBadge}</span> : null}
                      </span>
                    </span>
                  </a>
                </li>
              )
            })}
            {more && <li className="threads__more"><Button size="s" variant="ghost" onClick={onMore}>{common.more}</Button></li>}
          </ul>
        )}
      </div>
    </aside>
  )
}

function Opened({ id, known, registry, news, refresh, personOpen, onTogglePerson, onContactId, onThread }: {
  id: number; known: Thread | undefined; registry: Registry; news: number; refresh: number; personOpen: boolean
  onTogglePerson: () => void; onContactId: (id: string | null) => void; onThread: (next: Thread) => void
}) {
  const t = useMessages(T)
  const common = useCommon()
  const problem = useProblem()
  const { toast } = useFeedback()
  const loaded = useResource(`thread:${id}`, (signal) => call<Thread>(`/inbox/threads/${id}`, { signal }))
  const thread = loaded.data ?? known
  const contactId = thread?.contact_id ?? null
  const person = useResource(contactId && `contact:${contactId}`, (signal) => call<Contact>(`/contacts/${contactId}`, { signal }))
  const [newField, setNewField] = useState(false)
  const { reload: reloadThread, setData: setThread } = loaded
  const { reload: reloadPerson } = person
  useNames(() => { reloadThread(); reloadPerson() })
  useEffect(() => { onContactId(contactId); return () => onContactId(null) }, [contactId])  // eslint-disable-line react-hooks/exhaustive-deps
  const seen = useRef(refresh)
  useEffect(() => { if (seen.current !== refresh) { seen.current = refresh; reloadThread(); reloadPerson() } }, [refresh, reloadThread, reloadPerson])

  const applyThread = useCallback((next: Thread) => { setThread(next); onThread(next); announce() }, [setThread, onThread])
  const patch = async (body: { status?: Thread['status']; assignee?: string | null }) => {
    try { applyThread(await request<Thread>('PATCH', `/inbox/threads/${id}`, { body })) } catch (error) { toast(problem(error), 'danger') }
  }
  const missing = (error: unknown) => error instanceof ApiError && error.status === 404
  if (!thread) {
    return (
      <section className="talk talk--state">
        {!loaded.error ? <div className="talk__head"><Skeleton height={38} width={180} /></div>
          : missing(loaded.error) ? <Empty icon={MessagesSquare} title={t.goneTitle} text={t.goneText}><Button size="s" onClick={() => go('inbox')}>{t.toInbox}</Button></Empty>
            : <div className="talk__state"><Notice tone="danger" action={<Button size="s" onClick={reloadThread}>{common.retry}</Button>}>{problem(loaded.error)}</Notice></div>}
      </section>
    )
  }
  return <>
    <Conversation thread={thread} contact={person.data} news={news} personOpen={personOpen} onTogglePerson={onTogglePerson} onBack={() => go('inbox')}
      onThread={applyThread} onSent={() => { reloadThread(); announce() }} />
    {personOpen && (
      <aside className="inbox__person" aria-label={t.person}>
        <div className="inbox__person-bar"><IconButton label={t.hidePerson} icon={ArrowLeft} onClick={onTogglePerson} /><b>{t.person}</b></div>
        {person.data && registry.ready
          ? <Person key={person.data.id} contact={person.data} thread={thread} registry={registry} onThread={(next) => void patch(next)}
              refresh={refresh} onChange={(next) => { person.setData(next); reloadThread(); announce() }} onNewField={() => setNewField(true)}
              onErased={() => { announce(); go('inbox') }} />
          : missing(person.error) ? <p className="inbox__person-gone muted">{t.deletedPerson}</p>
            : person.error || registry.error ? <div className="talk__state"><Notice tone="danger" action={<Button size="s" onClick={() => { reloadPerson(); registry.reload() }}>{common.retry}</Button>}>{problem(person.error ?? registry.error)}</Notice></div>
              : <div className="person-panel"><div className="person-panel__head"><span className="thread__ghost" style={{ width: 56, height: 56 }} /><div style={{ flex: 1, display: 'grid', gap: 8 }}><Skeleton height={16} width="60%" /><Skeleton height={12} width="40%" /></div></div>{[70, 90, 80, 60].map((width) => <Skeleton key={width} height={14} width={`${width}%`} />)}</div>}
        <FieldDialog open={newField} registry={registry} onClose={() => setNewField(false)} />
      </aside>
    )}
  </>
}
