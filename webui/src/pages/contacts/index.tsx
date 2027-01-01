import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, ChevronLeft, ChevronRight, Columns3, Download, EllipsisVertical, FileUp, MessageSquareText, Pencil, Search, SearchX, Tags as TagsIcon, Trash2, Trophy, Users, X } from 'lucide-react'
import { ApiError, call, callPage, getRaw, request } from '../../client'
import { useCommon, useFormat, useMessages } from '../../i18n'
import { useDebounced, useResource } from '../../lib/data'
import { useNarrow } from '../../ui/hooks'
import { useNames } from '../../lib/faces'
import { announce } from '../../lib/live'
import { useRole } from '../../lib/role'
import { go, href, useRoute } from '../../lib/router'
import type { Broadcast, Contact, Field, Filters, Optin, Segment, Tag } from '../../types'
import { Avatar, Button, Dialog, Empty, Field as FormField, IconButton, Input, Menu, Notice, PageHead, Popover, Select, Skeleton, useFeedback } from '../../ui'
import { FieldInput, useShowValue, type FieldValue } from '../inbox/FieldInput'
import { Person } from '../inbox/Person'
import { TagChip, TagPicker } from '../inbox/Tags'
import { keyFor, loadAll, pool, threadOf, usePersonName, useProblem, useRegistry, type Registry } from '../inbox/api'
import { T } from '../inbox/texts'
import { DrawDialog, drawTitle } from './Draw'
import { ImportDialog } from './Import'
import { FieldDialog, ManageDialog } from './Registry'
import { download } from './csv'
import { C } from './texts'
import '../inbox/inbox.css'
import './contacts.css'

const PAGE = 50
const BULK_WIDTH = 4

/** Drops empty parts, so that equal filters are equal as text. */
function tidy({ q, tags, optin, fields }: Filters): Filters {
  const names = Object.keys(fields ?? {}).sort()
  return {
    ...(q?.trim() ? { q: q.trim() } : {}), ...(tags?.length ? { tags: [...tags].sort() } : {}), ...(optin ? { optin } : {}),
    ...(names.length ? { fields: Object.fromEntries(names.map((key) => [key, fields![key]])) } : {}),
  }
}
const same = (a: Filters, b: Filters) => JSON.stringify(tidy(a)) === JSON.stringify(tidy(b))

/** The filters as query parameters of the list and of the export. */
function queryOf(filters: Filters) {
  const { q, tags, optin, fields } = tidy(filters)
  return { q, tag: tags?.join(','), optin, fields: fields && JSON.stringify(fields) }
}

const SORTS = ['last_activity:desc', 'last_activity:asc', 'name:asc', 'name:desc', 'created:desc', 'created:asc'] as const
type Sort = (typeof SORTS)[number]

export default function ContactsPage() {
  const t = useMessages(C)
  const common = useCommon()
  const format = useFormat()
  const nameOf = usePersonName()
  const problem = useProblem()
  const show = useShowValue()
  const { toast, confirm } = useFeedback()
  const { canEdit } = useRole()
  const { path } = useRoute()
  const openId = /^\d{1,25}$/.test(path[1] ?? '') ? path[1] : null
  const registry = useRegistry()
  const segments = useResource('segments', (signal) => loadAll<Segment>('/segments', signal))

  const [filters, setFilterState] = useState<Filters>({})
  const [tab, setTab] = useState<string | null>(null)
  const [at, setAt] = useState(0)
  const [sort, setSortState] = useState<Sort>(() => SORTS.find((item) => item === localStorage.getItem('contacts-sort')) ?? SORTS[0])
  const setSort = (next: Sort) => { localStorage.setItem('contacts-sort', next); setSortState(next); setAt(0) }
  const segment = segments.data?.find((item) => item.key === tab)
  // A new filter also drops the selection: a tag must never go to people who are no longer in the list.
  const setFilters = (next: Filters) => { setFilterState(next); setAt(0); setSelected(new Set()) }
  const settledQ = useDebounced(filters.q)
  const query = queryOf({ ...filters, q: settledQ })
  const page = useResource(`contacts:${JSON.stringify([query, sort, at])}`, (signal) => {
    const [by, order] = sort.split(':')
    return callPage<Contact>('/contacts', { query: { ...query, sort: by, order, limit: PAGE, offset: at * PAGE }, signal })
  })
  useNames(page.reload)
  const last = useRef(page.data)
  if (page.data) last.current = page.data
  const shown = page.data ?? (page.error ? undefined : last.current)
  const rows = shown?.rows
  const total = shown?.total
  // The last page may empty itself after a deletion.
  useEffect(() => { if (at > 0 && page.data && at * PAGE >= page.data.total) setAt(Math.max(0, Math.ceil(page.data.total / PAGE) - 1)) }, [at, page.data])
  const clean = same(filters, {})
  const changed = segment ? !same(filters, segment.filters) : !clean

  const [chosen, setChosen] = useState<string[] | null>(() => { try { return JSON.parse(localStorage.getItem('contacts-columns') ?? 'null') as string[] | null } catch { return null } })
  const columns = registry.fields.filter((field, at) => chosen ? chosen.includes(field.key) : at < 2)
  const toggleColumn = (key: string) => {
    const now = columns.map((field) => field.key)
    const next = now.includes(key) ? now.filter((item) => item !== key) : [...now, key]
    localStorage.setItem('contacts-columns', JSON.stringify(next))
    setChosen(next)
  }

  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [bulk, setBulk] = useState<{ done: number; all: number } | null>(null)
  const [dialog, setDialog] = useState<'import' | 'manage' | 'draw' | null>(null)
  const pickWinner = useMessages(drawTitle).pick
  const [naming, setNaming] = useState<{ segment?: Segment } | null>(null)
  const [exporting, setExporting] = useState(false)

  const openTab = (next: Segment | null) => { setTab(next?.key ?? null); setFilters(next?.filters ?? {}) }
  const updateSegment = async () => {
    if (!segment) return
    try {
      const saved = await request<Segment>('PUT', `/segments/${segment.key}`, { body: { key: segment.key, name: segment.name, filters: tidy(filters) } })
      segments.setData((all) => all?.map((item) => item.key === saved.key ? saved : item))
      toast(t.segmentSaved)
    } catch (error) { toast(problem(error), 'danger') }
  }
  const deleteSegment = async (item: Segment) => {
    try {
      const casts = await loadAll<Broadcast>('/broadcasts')
      const used = casts.filter((cast) => cast.spec?.segment === item.key && !['done', 'cancelled', 'failed'].includes(cast.status)).map((cast) => cast.name)
      if (!await confirm({ title: t.deleteSegment(item.name), text: `${t.deleteSegmentText} ${used.length ? t.segmentUsed(used.join(', ')) : ''}`, action: common.delete, danger: true })) return
      await request('DELETE', `/segments/${item.key}`)
      segments.setData((all) => all?.filter((one) => one.key !== item.key))
      if (tab === item.key) openTab(null)
      toast(t.deleted)
    } catch (error) { toast(problem(error), 'danger') }
  }
  const tagMany = async (tag: Tag, present: boolean) => {
    const ids = [...selected]
    let done = 0
    let refused = 0
    setBulk({ done, all: ids.length })
    const failed = (await pool(ids, async (id) => {
      const ok = await request<Contact>(present ? 'POST' : 'DELETE', present ? `/contacts/${id}/tags` : `/contacts/${id}/tags/${tag.key}`, present ? { body: { tag: tag.key } } : {}).then((person) => { if (person.flow_refused) refused++; return true }, () => false)
      setBulk({ done: ++done, all: ids.length })
      return ok ? null : id
    }, BULK_WIDTH)).filter((id) => id !== null)
    setBulk(null)
    setSelected((now) => new Set([...now].filter((id) => !ids.includes(id) || failed.includes(id))))
    if (failed.length) toast(t.bulkFailed(failed.length), 'danger')
    if (failed.length < ids.length) toast((present ? t.bulkAdded : t.bulkRemoved)(ids.length - failed.length, tag.name))
    if (refused) toast(t.bulkRefused(refused), 'danger')
    page.reload()
  }
  const exportFile = async () => {
    setExporting(true)
    try {
      const text = await getRaw('/contacts/export', { query: queryOf(filters), maxBytes: 64 * 1024 * 1024 })
      download(`${segment ? segment.key : 'contacts'}-${new Date().toISOString().slice(0, 10)}.csv`, text)
      toast(t.exported)
    } catch (error) { toast(problem(error), 'danger') }
    setExporting(false)
  }

  const allOnPage = !!rows?.length && rows.every((person) => selected.has(person.id))
  const someOnPage = !!rows?.some((person) => selected.has(person.id))
  const toggle = (ids: string[], on: boolean) => setSelected((now) => { const next = new Set(now); ids.forEach((id) => on ? next.add(id) : next.delete(id)); return next })
  const sorts: Record<Sort, string> = {
    'last_activity:desc': t.sRecent, 'last_activity:asc': t.sLongAgo, 'name:asc': t.sNameAZ, 'name:desc': t.sNameZA, 'created:desc': t.sNew, 'created:asc': t.sOld,
  }
  const sortable = (by: 'name' | 'last_activity', label: ReactNode, usual: 'asc' | 'desc') => {
    const now = sort.startsWith(`${by}:`) ? sort.slice(by.length + 1) as 'asc' | 'desc' : null
    const next = now ? (now === 'asc' ? 'desc' : 'asc') : usual
    const Arrow = now === 'asc' ? ArrowUp : ArrowDown
    return {
      'aria-sort': now ? (now === 'asc' ? 'ascending' as const : 'descending' as const) : undefined,
      children: <button type="button" className="people__sort" title={sorts[`${by}:${next}`]} onClick={() => setSort(`${by}:${next}`)}>{label}{now && <Arrow size={13} aria-hidden />}</button>,
    }
  }
  const narrow = useNarrow(760)
  const actions = [
    ...(canEdit ? [
      { label: pickWinner, icon: Trophy, onSelect: () => setDialog('draw') },
      { label: t.manage, icon: TagsIcon, onSelect: () => setDialog('manage') },
      { label: t.import, icon: FileUp, onSelect: () => setDialog('import') },
    ] : []),
    ...(rows?.length ? [{ label: t.export, icon: Download, onSelect: () => void exportFile() }] : []),
  ]
  const sorter = (
    <Select className="filters__sort" aria-label={t.sort} title={t.sort} value={sort} onChange={(event) => setSort(event.target.value as Sort)}>
      {SORTS.map((item) => <option key={item} value={item}>{sorts[item]}</option>)}
    </Select>
  )
  const consent: Record<Optin, string> = { in: t.cIn, out: t.cOut, unknown: t.cUnknown }
  const firstEver = clean && !segment && total === 0

  return (
    <div className="contacts" data-open={openId !== null || undefined}>
      <div className="contacts__main">
        <div className="page contacts__page">
          <PageHead title={t.title} hint={t.hint}>
            {narrow ? actions.length > 0 && <Menu items={actions} trigger={(props) => <Button icon={EllipsisVertical} busy={exporting} {...props}>{common.more}</Button>} /> : <>{canEdit && <>
              <Button icon={Trophy} onClick={() => setDialog('draw')}>{pickWinner}</Button>
              <Button icon={TagsIcon} onClick={() => setDialog('manage')}>{t.manage}</Button>
              <Button icon={FileUp} onClick={() => setDialog('import')}>{t.import}</Button>
            </>}
            <Button icon={Download} busy={exporting} disabled={!rows?.length} onClick={() => void exportFile()}>{t.export}</Button></>}
          </PageHead>

          {!firstEver && <>
            {!!segments.data?.length && (
              <nav className="tabs" aria-label={t.segments}>
                <button type="button" aria-pressed={tab === null} onClick={() => openTab(null)}>{t.everyone}</button>
                {segments.data.map((item) => (
                  <span key={item.key} className="tabs__item" data-active={tab === item.key || undefined}>
                    <button type="button" aria-pressed={tab === item.key} onClick={() => openTab(item)}>{item.name}</button>
                    {canEdit && tab === item.key && <Menu items={[
                      { label: t.rename, icon: Pencil, onSelect: () => setNaming({ segment: item }) },
                      { label: common.delete, icon: Trash2, danger: true, onSelect: () => void deleteSegment(item) },
                    ]} trigger={(props) => <button type="button" className="tabs__menu" aria-label={t.segmentMenu(item.name)} title={common.more} {...props}><EllipsisVertical size={15} aria-hidden /></button>} />}
                  </span>
                ))}
              </nav>
            )}
            <div className="filters">
              <div className="filters__search"><Input type="search" icon={Search} maxLength={120} placeholder={t.search} aria-label={t.search} value={filters.q ?? ''} onChange={(event) => setFilters({ ...filters, q: event.target.value })} /></div>
              <TagPicker registry={registry} selected={filters.tags ?? []} onPick={({ key }) => setFilters({ ...filters, tags: filters.tags?.includes(key) ? filters.tags.filter((item) => item !== key) : [...(filters.tags ?? []), key] })}
                trigger={(props) => <Button className="filters__btn" {...props}>{t.tag}<ChevronDown size={15} aria-hidden /></Button>} />
              <Menu items={(['in', 'out', 'unknown'] as const).map((optin) => ({ label: consent[optin], onSelect: () => setFilters({ ...filters, optin }) }))}
                trigger={(props) => <Button className="filters__btn" {...props}>{t.consent}<ChevronDown size={15} aria-hidden /></Button>} />
              {registry.fields.length > 0 && <FieldFilter fields={registry.fields} onApply={(key, value) => setFilters({ ...filters, fields: { ...filters.fields, [key]: value } })} />}
              {!narrow && sorter}
              <Popover label={t.columns} width={230} trigger={(props) => <Button variant="ghost" icon={Columns3} className="filters__columns" {...props}>{t.columns}</Button>}>
                {() => registry.fields.length ? registry.fields.map((field) => (
                  <label key={field.key} className="menu__item"><input type="checkbox" className="check" checked={columns.includes(field)} onChange={() => toggleColumn(field.key)} /><span className="truncate">{field.name}</span></label>
                )) : <p className="picker__none">{t.noColumns}</p>}
              </Popover>
            </div>
            {(changed || !clean) && (
              <div className="filters__on">
                {filters.tags?.map((key) => <Chip key={key} label={t.tag} value={registry.tagName(key)} onDrop={() => setFilters({ ...filters, tags: filters.tags?.filter((item) => item !== key) })} />)}
                {filters.optin && <Chip label={t.consent} value={consent[filters.optin]} onDrop={() => setFilters({ ...filters, optin: undefined })} />}
                {Object.entries(filters.fields ?? {}).map(([key, value]) => {
                  const field = registry.fields.find((item) => item.key === key)
                  return <Chip key={key} label={field?.name ?? key} value={field ? show(field, value) : String(value)}
                    onDrop={() => setFilters({ ...filters, fields: Object.fromEntries(Object.entries(filters.fields ?? {}).filter(([item]) => item !== key)) })} />
                })}
                {changed && <>
                  {canEdit && segment && <Button size="s" onClick={() => void updateSegment()} disabled={clean}>{t.updateSegment}</Button>}
                  {canEdit && !clean && <Button size="s" onClick={() => setNaming({})}>{t.saveSegment}</Button>}
                  {segment ? <Button size="s" variant="ghost" onClick={() => openTab(segment)}>{t.reset}</Button> : <Button size="s" variant="ghost" onClick={() => setFilters({})}>{t.clear}</Button>}
                </>}
              </div>
            )}
          </>}

          {!firstEver && !page.error && <div className="contacts__line"><p className="contacts__total num" aria-live="polite">{total === undefined ? <Skeleton height={14} width={90} /> : total > 0 && t.total(total)}</p>{narrow && sorter}</div>}
          {!!page.error && <Notice tone="danger" action={<Button size="s" onClick={page.reload}>{common.retry}</Button>}>{problem(page.error)}</Notice>}
          {firstEver ? <Empty icon={Users} title={t.emptyTitle} text={canEdit ? t.emptyText : undefined}>{canEdit && <Button variant="primary" icon={FileUp} onClick={() => setDialog('import')}>{t.import}</Button>}</Empty>
            : rows?.length === 0 ? <Empty icon={SearchX} title={t.noneTitle} text={t.noneText}><Button onClick={() => openTab(null)}>{t.clear}</Button></Empty>
              : !page.error && (
                <div className="table-wrap people" data-busy={page.loading && !!rows || undefined}>
                  <table className="table">
                    <thead><tr>
                      {canEdit && <th className="people__check"><input type="checkbox" className="check" aria-label={t.selectPage} title={t.selectPage} disabled={!rows} checked={allOnPage}
                        ref={(node) => { if (node) node.indeterminate = someOnPage && !allOnPage }} onChange={(event) => toggle(rows?.map((person) => person.id) ?? [], event.target.checked)} /></th>}
                      <th {...sortable('name', t.person, 'asc')} /><th className="people__tags">{t.tags}</th><th className="people__wide">{t.consent}</th>
                      {columns.map((field) => <th key={field.key} className={`people__wide${field.type === 'number' ? ' right' : ''}`}>{field.name}</th>)}
                      <th className="people__seen" {...sortable('last_activity', t.lastSeen, 'desc')} />
                    </tr></thead>
                    <tbody>
                      {!rows ? Array.from({ length: 9 }, (_, at) => (
                        <tr key={at}>{canEdit && <td className="people__check"><Skeleton height={17} width={17} /></td>}<td><div className="person"><span className="thread__ghost" style={{ width: 34, height: 34 }} /><Skeleton height={14} width={90 + at * 23 % 60} /></div></td>
                          <td className="people__tags"><Skeleton height={24} width={110} /></td><td className="people__wide"><Skeleton width={80} /></td>{columns.map((field) => <td key={field.key} className="people__wide"><Skeleton width={60} /></td>)}<td className="people__seen"><Skeleton width={60} /></td></tr>
                      )) : rows.map((person) => {
                        const name = nameOf(person)
                        const tags = person.tags.length > 0 && <div className="tags">{person.tags.slice(0, 3).map((key) => <TagChip key={key} name={registry.tagName(key)} />)}{person.tags.length > 3 && <span className="tag">+{person.tags.length - 3}</span>}</div>
                        return (
                          <tr key={person.id} data-clickable data-on={person.id === openId || undefined} data-selected={selected.has(person.id) || undefined} onClick={() => go('contacts', person.id)}>
                            {canEdit && <td className="people__check" onClick={(event) => event.stopPropagation()}><input type="checkbox" className="check" aria-label={t.select(name)} checked={selected.has(person.id)} onChange={(event) => toggle([person.id], event.target.checked)} /></td>}
                            <td className="people__who"><div className="person"><Avatar name={name} face={{ person: person.id }} /><div className="truncate">
                              <a className="person__name truncate" href={href('contacts', person.id)} onClick={(event) => event.stopPropagation()}>{name}</a>
                              {person.first_name && person.username && <span className="people__nick truncate">@{person.username}</span>}
                              <div className="people__small">{tags}</div>
                            </div></div></td>
                            <td className="people__tags">{tags}</td>
                            <td className="people__wide"><span className={person.optin === 'unknown' ? 'faint' : person.optin === 'out' ? 'people__out' : undefined}>{consent[person.optin]}</span></td>
                            {columns.map((field) => <td key={field.key} className={`people__wide${field.type === 'number' ? ' right num' : ''}`}><span className="truncate people__value" title={show(field, person.fields[field.key])}>{show(field, person.fields[field.key])}</span></td>)}
                            <td className="people__seen">{person.last_user_action_at ? <time title={format.dateTime(person.last_user_action_at)}>{format.ago(person.last_user_action_at)}</time> : <span className="faint">{t.never}</span>}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}
          {!!rows?.length && total !== undefined && total > PAGE && (
            <nav className="pager" aria-label={t.rows}>
              <span className="muted num">{t.range(format.number(at * PAGE + 1), format.number(at * PAGE + rows.length), format.number(total))}</span>
              <Button size="s" icon={ChevronLeft} disabled={at === 0 || page.loading} onClick={() => setAt(at - 1)}>{t.prev}</Button>
              <Button size="s" disabled={(at + 1) * PAGE >= total || page.loading} onClick={() => setAt(at + 1)}>{t.next}<ChevronRight size={15} aria-hidden /></Button>
            </nav>
          )}
        </div>
        {selected.size > 0 && (
          <div className="bulk" role="region" aria-label={t.selected(selected.size)}>
            <b className="num">{bulk ? t.bulkRun(bulk.done, bulk.all) : t.selected(selected.size)}</b>
            <TagPicker single canCreate registry={registry} selected={[]} onPick={(tag) => void tagMany(tag, true)} trigger={(props) => <Button size="s" disabled={!!bulk} busy={!!bulk} {...props}>{t.addTag}</Button>} />
            <TagPicker single registry={registry} selected={[]} onPick={(tag) => void tagMany(tag, false)} trigger={(props) => <Button size="s" disabled={!!bulk} {...props}>{t.removeTag}</Button>} />
            <IconButton size="s" icon={X} label={t.unselect} disabled={!!bulk} onClick={() => setSelected(new Set())} />
          </div>
        )}
      </div>

      {openId && <Side key={openId} id={openId} registry={registry} onGone={() => { toggle([openId], false); go('contacts'); page.reload(); announce() }}
        onChange={(next) => page.setData((now) => now && { ...now, rows: now.rows.map((person) => person.id === next.id ? next : person) })} />}

      <SegmentDialog open={naming !== null} segment={naming?.segment} filters={filters} taken={segments.data?.map((item) => item.key) ?? []} onClose={() => setNaming(null)}
        onSaved={(saved) => {
          const isNew = !segments.data?.some((item) => item.key === saved.key)
          segments.setData((all) => isNew ? [...(all ?? []), saved] : all?.map((item) => item.key === saved.key ? saved : item))
          if (isNew) openTab(saved)
          toast(t.segmentSaved)
        }} />
      {dialog === 'draw' && <DrawDialog registry={registry} onClose={() => setDialog(null)} />}
      <ManageDialog open={dialog === 'manage'} registry={registry} onClose={() => setDialog(null)} onChanged={() => { page.reload(); segments.reload() }} />
      <ImportDialog open={dialog === 'import'} registry={registry} onClose={() => setDialog(null)} onDone={() => { page.reload(); registry.reload(); announce() }} />
    </div>
  )
}

function Chip({ label, value, onDrop }: { label: string; value: string; onDrop: () => void }) {
  const t = useMessages(C)
  return <span className="tag tag--filter"><span className="faint">{label}</span><span className="truncate">{value}</span><button type="button" aria-label={t.dropFilter(`${label}: ${value}`)} title={t.dropFilter(value)} onClick={onDrop}><X size={13} aria-hidden /></button></span>
}

function FieldFilter({ fields, onApply }: { fields: Field[]; onApply: (key: string, value: FieldValue) => void }) {
  const t = useMessages(C)
  const [key, setKey] = useState(fields[0].key)
  const [value, setValue] = useState<FieldValue | null>(null)
  const field = fields.find((item) => item.key === key) ?? fields[0]
  return (
    <Popover label={t.field} width={280} trigger={(props) => <Button className="filters__btn" {...props}>{t.field}<ChevronDown size={15} aria-hidden /></Button>}>
      {(close) => (
        <form className="filters__field" onSubmit={(event) => { event.preventDefault(); if (value !== null) { onApply(field.key, value); setValue(null); close() } }}>
          <FormField label={t.chooseField}>{(props) => <Select {...props} value={field.key} onChange={(event) => { setKey(event.target.value); setValue(null) }}>{fields.map((item) => <option key={item.key} value={item.key}>{item.name}</option>)}</Select>}</FormField>
          <FormField label={t.value}>{(props) => <FieldInput key={field.key} id={props.id} field={field} label={t.value} placeholder=" " value={value} onSave={setValue} />}</FormField>
          <Button type="submit" variant="primary">{t.apply}</Button>
        </form>
      )}
    </Popover>
  )
}

function SegmentDialog({ open, segment, filters, taken, onClose, onSaved }: { open: boolean; segment?: Segment; filters: Filters; taken: string[]; onClose: () => void; onSaved: (saved: Segment) => void }) {
  const t = useMessages(C)
  const common = useCommon()
  const problem = useProblem()
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { if (open) { setName(segment?.name ?? ''); setError(null) } }, [open, segment])
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    const key = segment?.key ?? keyFor(name, taken, 'list')
    try {
      onSaved(await request<Segment>(segment ? 'PUT' : 'POST', segment ? `/segments/${key}` : '/segments', { body: { key, name: name.trim(), filters: segment ? segment.filters : tidy(filters) } }))
      onClose()
    } catch (reason) { setError(problem(reason)) }
    setBusy(false)
  }
  return (
    <Dialog open={open} onClose={onClose} title={segment ? t.renameSegment : t.saveSegment}
      footer={<><Button variant="ghost" onClick={onClose}>{common.cancel}</Button><Button variant="primary" type="submit" form="segment-form" busy={busy} disabled={!name.trim()}>{common.save}</Button></>}>
      <form id="segment-form" onSubmit={(event) => void submit(event)}>
        <FormField label={t.segmentName} hint={segment ? undefined : t.segmentHint} error={error}>{(props) => <Input {...props} autoFocus maxLength={120} placeholder={t.segmentExample} value={name} onChange={(event) => { setName(event.target.value); setError(null) }} />}</FormField>
      </form>
    </Dialog>
  )
}

function Side({ id, registry, onChange, onGone }: { id: string; registry: Registry; onChange: (next: Contact) => void; onGone: () => void }) {
  const t = useMessages(C)
  const words = useMessages(T)
  const common = useCommon()
  const problem = useProblem()
  const { toast } = useFeedback()
  const { canAnswer } = useRole()
  const person = useResource(`contact:${id}`, (signal) => call<Contact>(`/contacts/${id}`, { signal }))
  useNames(person.reload)
  const [busy, setBusy] = useState(false)
  const [newField, setNewField] = useState(false)
  const write = async () => {
    setBusy(true)
    try { go('inbox', (await threadOf(id)).id) } catch (error) { toast(problem(error), 'danger'); setBusy(false) }
  }
  useEffect(() => {
    // Escape closes the panel unless it is meant for a field, a menu or a dialog.
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector('dialog[open], [popover]:popover-open') && !(event.target instanceof HTMLInputElement)) go('contacts') }
    window.addEventListener('keydown', close)
    return () => window.removeEventListener('keydown', close)
  }, [])
  const gone = person.error instanceof ApiError && person.error.status === 404
  return (
    <aside className="side" aria-label={words.person}>
      <div className="side__bar">
        {canAnswer && <Button size="s" variant="primary" icon={MessageSquareText} busy={busy} disabled={!person.data} onClick={() => void write()}>{words.write}</Button>}
        <IconButton size="s" icon={X} label={common.close} onClick={() => go('contacts')} />
      </div>
      {gone ? <Empty icon={Users} title={t.gone} text={t.goneText}><Button size="s" onClick={() => go('contacts')}>{t.back}</Button></Empty>
        : person.error || registry.error ? <div className="talk__state"><Notice tone="danger" action={<Button size="s" onClick={() => { person.reload(); registry.reload() }}>{common.retry}</Button>}>{problem(person.error ?? registry.error)}</Notice></div>
          : person.data && registry.ready
            ? <Person contact={person.data} registry={registry} onChange={(next) => { person.setData(next); onChange(next); announce() }} onErased={onGone} onNewField={() => setNewField(true)} />
            : <div className="person-panel"><div className="person-panel__head"><span className="thread__ghost" style={{ width: 56, height: 56 }} /><div style={{ flex: 1, display: 'grid', gap: 8 }}><Skeleton height={16} width="60%" /><Skeleton height={12} width="40%" /></div></div>{[70, 90, 80, 60].map((width) => <Skeleton key={width} height={14} width={`${width}%`} />)}</div>}
      <FieldDialog open={newField} registry={registry} onClose={() => setNewField(false)} />
    </aside>
  )
}
