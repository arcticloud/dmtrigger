/** The list of flows. */
import { useState } from 'react'
import { CircleStop, Copy, Download, EllipsisVertical, FolderOpen, Plus, Search, Trash2, Workflow } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { useCommon, useFormat, useLang, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { go, href } from '../../lib/router'
import type { Field, Flow, FlowSpec } from '../../types'
import { Badge, Button, Dialog, Empty, IconButton, Input, Menu, Notice, PageHead, Skeleton, useFeedback } from '../../ui'
import { Gallery, Setup } from './gallery'
import { triggerIcon } from './kinds'
import { RegistryProvider, useRegistry } from './registry'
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

export function FlowList() {
  const flows = useResource<Flow[]>('flows', (signal) => call<Flow[]>('/flows', { query: { limit: 200 }, signal }))
  return <RegistryProvider flows={flows.data ?? []}><View flows={flows} /></RegistryProvider>
}

function View({ flows }: { flows: ReturnType<typeof useResource<Flow[]>> }) {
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
  const named = (flow: Flow) => flow.name.trim() || t.untitled
  const list = [...flows.data ?? []].sort((a, b) => b.updated_at - a.updated_at).filter((flow) => named(flow).toLocaleLowerCase(lang).includes(query.trim().toLocaleLowerCase(lang)))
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
      <PageHead title={t.flows} hint={has_comments ? t.flowsHint : t.flowsHintChat}>{canEdit && !empty && <><Button icon={FolderOpen} busy={file.busy} onClick={file.pick}>{share.open}</Button><Button variant="primary" icon={Plus} onClick={() => setPicking(true)}>{t.newFlow}</Button></>}</PageHead>
      {file.input}
      {flows.error !== undefined && !flows.data ? <Notice tone="danger" action={<Button size="s" onClick={flows.reload}>{common.retry}</Button>}>{t.loadFailed} {errorText(flows.error)}</Notice>
        : !flows.data ? <div className="flows__list" aria-busy>{[0, 1, 2].map((row) => <div key={row} className="flow-row flow-row--loading"><Skeleton height={38} width={38} /><div className="stack stack--tight"><Skeleton width={190} /><Skeleton width={120} height={12} /></div><Skeleton width={220} /><Skeleton width={140} /></div>)}</div>
          : empty ? !canEdit ? <Empty icon={Workflow} title={t.noFlowsYet} /> : <section className="flows__first"><h2>{t.emptyTitle}</h2><p className="muted">{t.emptyText}</p>{gallery}</section>
            : <>
              {flows.data.length > 5 && <div className="flows__search"><Input icon={Search} value={query} placeholder={t.searchFlows} aria-label={t.searchFlows} onChange={(event) => setQuery(event.target.value)} /></div>}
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
                    </li>))}
                </ul>)}
            </>}
      <Dialog open={picking} onClose={() => setPicking(false)} title={t.galleryTitle} wide><p className="muted">{t.galleryText}</p>{gallery}</Dialog>
      {chosen && <Setup key={chosen.id} template={chosen} busy={!!busy} onClose={() => setChosen(null)} onBack={() => { setChosen(null); if (!empty) setPicking(true) }} onCreate={(built) => create(built.spec, chosen.id, built)} />}
    </div>
  )
}

function Cause({ flow }: { flow: Flow }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const { triggers } = flow.draft
  const first = triggers[0]
  const Icon = first ? triggerIcon(first.type) : Workflow
  const words = [...new Set(triggers.flatMap((trigger) => describe.triggerChips(trigger) ?? []))]
  return <>
    <span className="kind flow-row__icon" style={{ ['--c' as string]: first ? 'var(--trigger)' : 'var(--end)' }} aria-hidden><Icon size={19} /></span>
    <div className="flow-row__name"><b className="truncate">{flow.name.trim() || t.untitled}</b>
      <span className="flow-row__cause">{first ? <><span className="truncate">{[...new Set(triggers.map((trigger) => describe.trigger(trigger).name))].join(', ')}</span>{words.slice(0, 3).map((word) => <span key={word} className="chip">{word}</span>)}{words.length > 3 && <span className="chip chip--plain">{t.addMore(words.length - 3)}</span>}</> : <span>{t.noTrigger}</span>}</span></div>
  </>
}
