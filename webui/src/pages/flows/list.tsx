/** The list of flows. */
import { useState } from 'react'
import { CircleStop, Copy, Download, EllipsisVertical, FolderOpen, Plus, ScanEye, Search, Trash2, Workflow } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { messages, useCommon, useFormat, useLang, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useErrorText, useResource, type Resource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { go, href } from '../../lib/router'
import type { Field, Flow, FlowSpec, Trigger, Version } from '../../types'
import { Badge, Button, Dialog, Empty, IconButton, Input, Menu, Notice, PageHead, Segmented, Skeleton, useFeedback } from '../../ui'
import { loadFlows } from '../settings/profile'
import { Gallery, Setup } from './gallery'
import { triggerIcon } from './kinds'
import { RegistryProvider, useRegistry } from './registry'
import { ReviewDialog, W } from './review'
import { M as SHARE, useDownloadFlow, useOpenFlow } from './share'
import { blankFlow, freshId, sealDraft } from './spec'
import type { Built, Template } from './templates'
import { M } from './text'

export function useCreateFlow() {
  const { toast } = useFeedback()
  const errorText = useErrorText()
  const t = useMessages(M)
  const [busy, setBusy] = useState<string | null>(null)
  const create = async (spec: FlowSpec, label: string, needs: Partial<Pick<Built, 'tags' | 'fields'>> = {}) => {
    setBusy(label)
    try {
      // The engine refuses to add a tag or fill a field nobody has created.
      for (const [path, items] of [['/tags', needs.tags ?? []], ['/fields', needs.fields ?? []]] as const) {
        if (!items.length) continue
        const existing = new Set((await call<Pick<Field, 'key'>[]>(path, { query: { limit: 200 } })).map((item) => item.key))
        for (const item of items) if (!existing.has(item.key)) await request('POST', path, { body: item })
      }
      const flow = await request<Flow>('POST', '/flows', { body: sealDraft(spec) })
      go('flows', flow.id)
      return flow
    } catch (error) {
      toast(error instanceof ApiError && error.status === 422 ? t.serverTooOld : errorText(error), 'danger')
      return null
    } finally { setBusy(null) }
  }
  return { create, busy }
}

const L = messages({
  en: { inDraft: 'In the draft:', stale: 'Could not refresh the list' },
  ru: { inDraft: 'В черновике:', stale: 'Не получилось обновить список' },
})

/** Every page: the server sorts by id, so a draft that waits for a person may stand on any of them. */
export const loadList = loadFlows

/** A live flow comes with what starts its published version; an older server does not send it. */
type Listed = Flow & { live_triggers?: unknown }

/** The triggers that can be read. A draft of an older release may have none, or hold anything in their place. */
const triggersOf = (triggers: unknown): Trigger[] =>
  Array.isArray(triggers) ? (triggers as Trigger[]).filter((item) => !!item && typeof item === 'object') : []

/** A publication is shown at once from its answer: the list asked for next may never arrive. */
export function publishedInList(flows: Pick<Resource<Flow[]>, 'setData' | 'reload'>, version: Version) {
  flows.setData((all) => all?.map((flow): Listed => flow.id !== version.flow_id ? flow : {
    ...flow, status: 'live', active_version: version.version, agent: null, updated_at: version.created_at,
    draft: version.spec, live_triggers: version.spec.triggers,
  }))
  flows.reload()
}

export function FlowList() {
  const flows = useResource<Flow[]>('flows', loadList)
  return <RegistryProvider flows={flows.data ?? []}><View flows={flows} /></RegistryProvider>
}

export function View({ flows }: { flows: ReturnType<typeof useResource<Flow[]>> }) {
  const t = useMessages(M)
  const { has_comments } = useChannel()
  const { canEdit } = useRole()
  const common = useCommon()
  const format = useFormat()
  const { lang } = useLang()
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const { create, busy } = useCreateFlow()
  const share = useMessages(SHARE)
  const download = useDownloadFlow()
  const file = useOpenFlow()
  const [query, setQuery] = useState('')
  const [picking, setPicking] = useState(false)
  const [chosen, setChosen] = useState<Template | null>(null)
  const w = useMessages(W)
  const l = useMessages(L)
  const [only, setOnly] = useState<'all' | 'waiting'>('all')
  const [reviewing, setReviewing] = useState<Flow | null>(null)
  const named = (flow: Flow) => flow.name.trim() || t.untitled
  const waiting = flows.data?.filter((flow) => flow.agent).length ?? 0
  // What waits for a person stands first.
  const list = [...flows.data ?? []].sort((a, b) => Number(!!b.agent) - Number(!!a.agent) || b.updated_at - a.updated_at)
    .filter((flow) => (only === 'all' || !waiting || flow.agent) && named(flow).toLocaleLowerCase(lang).includes(query.trim().toLocaleLowerCase(lang)))
  const reviewed = () => { setReviewing(null); flows.reload() }
  const numbers = flows.data?.some((flow) => flow.stats) ?? false
  const gallery = <Gallery busy={busy ?? (file.busy ? 'file' : null)} onFile={file.pick} onBlank={() => void create(blankFlow(t.untitled), 'blank')} onPick={(template) => { setPicking(false); setChosen(template) }} />
  const remove = async (flow: Flow) => {
    if (!await confirm({ title: t.removeTitle, text: t.removeText(named(flow)), action: t.remove, danger: true })) return
    try { await request('DELETE', `/flows/${encodeURIComponent(flow.id)}`); flows.setData((all) => all?.filter((item) => item.id !== flow.id)); toast(t.removed) } catch (error) { toast(errorText(error), 'danger') }
  }
  const stop = async (flow: Flow) => {
    if (!await confirm({ title: t.stopTitle, text: t.stopText, action: t.stop, danger: true })) return
    try {
      const { stats: _, ...stopped } = await request<Flow>('POST', `/flows/${encodeURIComponent(flow.id)}/stop`)
      flows.setData((all) => all?.map((item) => item.id === flow.id ? { ...item, ...stopped } : item))
      toast(t.stopDone)
    } catch (error) { toast(errorText(error), 'danger') }
  }
  const empty = flows.data?.length === 0
  return (
    <div className="page flows">
      <PageHead title={t.flows} hint={has_comments ? t.flowsHint : t.flowsHintChat}>{canEdit && !empty && <><Button className="page-head__extra" icon={FolderOpen} busy={file.busy} onClick={file.pick}>{share.open}</Button><Button variant="primary" icon={Plus} onClick={() => setPicking(true)}>{t.newFlow}</Button></>}</PageHead>
      {file.input}
      {flows.error !== undefined && flows.data && <div style={{ marginBottom: 16 }}><Notice tone="warn" action={<Button size="s" busy={flows.loading} onClick={flows.reload}>{common.retry}</Button>}>{l.stale}</Notice></div>}
      {flows.error !== undefined && !flows.data ? <Notice tone="danger" action={<Button size="s" onClick={flows.reload}>{common.retry}</Button>}>{t.loadFailed} {errorText(flows.error)}</Notice>
        : !flows.data ? <div className="flows__list" aria-busy>{[0, 1, 2].map((row) => <div key={row} className="flow-row flow-row--loading"><Skeleton height={38} width={38} /><div className="stack stack--tight"><Skeleton width={190} /><Skeleton width={120} height={12} /></div><Skeleton width={220} /><Skeleton width={140} /></div>)}</div>
          : empty ? !canEdit ? <Empty icon={Workflow} title={t.noFlowsYet} /> : <section className="flows__first"><h2>{t.emptyTitle}</h2><p className="muted">{t.emptyText}</p>{gallery}</section>
            : <>
              {(flows.data.length > 5 || waiting > 0) && <div className="flows__tools">
                {flows.data.length > 5 && <div className="flows__search"><Input icon={Search} value={query} placeholder={t.searchFlows} aria-label={t.searchFlows} onChange={(event) => setQuery(event.target.value)} /></div>}
                {waiting > 0 && <Segmented label={w.waiting} value={only} onChange={setOnly} options={[{ value: 'all', label: w.all }, { value: 'waiting', label: `${w.waitingFilter} ${waiting}` }]} />}
              </div>}
              {!list.length ? <Empty icon={Workflow} title={t.nothingFound} /> : (
                <ul className="flows__list" data-plain={!numbers || undefined}>
                  <li className="flow-row flow-row--head" aria-hidden><span /><span>{t.colName}</span><span />{numbers && <span>{t.colWeek}</span>}<span>{t.colChanged}</span><span /></li>
                  {list.map((flow) => (
                    <li key={flow.id} className="flow-row">
                      <a className="flow-row__link" href={href('flows', flow.id)} aria-label={`${t.openFlow}: ${named(flow)}`} />
                      <Cause flow={flow} />
                      <div className="flow-row__state"><Badge tone={flow.status === 'live' ? 'ok' : undefined}>{t[flow.status]}</Badge></div>
                      {numbers && <div className="flow-row__numbers">{flow.stats && flow.stats.runs > 0 ? <><span><b>{format.number(flow.stats.runs)}</b> {t.people(flow.stats.runs)}</span><span><b>{format.number(flow.stats.clicks)}</b> {t.taps(flow.stats.clicks)}</span></> : <span className="faint">{t.noRuns}</span>}</div>}
                      <span className="flow-row__when">{format.ago(flow.updated_at)}</span>
                      <Menu items={[...(canEdit ? [{ label: t.duplicate, icon: Copy, onSelect: () => void create({ ...flow.draft, id: freshId('flow'), name: t.copyOf(named(flow)).slice(0, 120) }, flow.id).then((copy) => copy && toast(t.duplicated)) }] : []), { label: share.download, icon: Download, onSelect: () => void download(flow.id) }, ...(canEdit && flow.status === 'live' ? [{ label: t.stop, icon: CircleStop, onSelect: () => void stop(flow) }] : []), ...(canEdit ? [{ label: t.remove, icon: Trash2, danger: true, onSelect: () => void remove(flow) }] : [])]}
                        trigger={(props) => <IconButton label={`${t.more}: ${named(flow)}`} icon={EllipsisVertical} size="s" {...props} />} />
                      {flow.agent && <div className="flow-row__review">
                        <Badge tone="warn">{w.waiting}</Badge><span>{w.preparedBy(flow.agent.name)}, {format.ago(flow.agent.at)}</span>
                        <Button size="s" icon={ScanEye} onClick={() => setReviewing(flow)}>{w.see}</Button>
                      </div>}
                    </li>))}
                </ul>)}
            </>}
      {reviewing && <ReviewDialog id={reviewing.id} onClose={reviewed} onPublished={(version) => { setReviewing(null); publishedInList(flows, version) }} onEdit={() => go('flows', reviewing.id)} />}
      <Dialog open={picking} onClose={() => setPicking(false)} title={t.galleryTitle} wide><p className="muted">{t.galleryText}</p>{gallery}</Dialog>
      {chosen && <Setup key={chosen.id} template={chosen} busy={!!busy} onClose={() => setChosen(null)} onBack={() => { setChosen(null); if (!empty) setPicking(true) }} onCreate={(built) => create(built.spec, chosen.id, built)} />}
    </div>
  )
}

/** What starts the flow as it runs now; what the draft would start instead stands apart, under its own name. */
function Cause({ flow }: { flow: Listed }) {
  const t = useMessages(M)
  const l = useMessages(L)
  const { describe } = useRegistry()
  const said = (triggers: Trigger[]) => ({
    first: triggers[0],
    names: [...new Set(triggers.map((trigger) => describe.trigger(trigger).name))],
    words: [...new Set(triggers.flatMap((trigger) => describe.triggerChips(trigger) ?? []))],
  })
  const draft = said(triggersOf(flow.draft.triggers))
  const live = flow.status === 'live' && Array.isArray(flow.live_triggers) ? said(triggersOf(flow.live_triggers)) : null
  const now = live ?? draft
  // Only what the line shows counts: the order of the triggers and settings it does not name make no second line.
  const key = ({ names, words }: ReturnType<typeof said>) => JSON.stringify([[...names].sort(), [...words].sort()])
  const Icon = now.first ? triggerIcon(now.first.type) : Workflow
  const line = ({ first, names, words }: ReturnType<typeof said>) => first
    ? <><span className="truncate">{names.join(', ')}</span>{words.slice(0, 3).map((word) => <span key={word} className="chip">{word}</span>)}{words.length > 3 && <span className="chip chip--plain">{t.addMore(words.length - 3)}</span>}</>
    : <span>{t.noTrigger}</span>
  return <>
    <span className="kind flow-row__icon" style={{ ['--c' as string]: now.first ? 'var(--trigger)' : 'var(--end)' }} aria-hidden><Icon size={19} /></span>
    <div className="flow-row__name"><b className="truncate">{flow.name.trim() || t.untitled}</b>
      <span className="flow-row__cause">{line(now)}</span>
      {live && key(live) !== key(draft) && <span className="flow-row__cause flow-row__cause--draft" style={{ flexWrap: 'wrap' }}><span>{l.inDraft}</span>{line(draft)}</span>}</div>
  </>
}
