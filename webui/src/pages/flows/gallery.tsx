/** Ready flows as small conversations, and the short form that turns one into your own. */
import { useEffect, useState } from 'react'
import { ArrowLeft, FolderOpen, Plus } from 'lucide-react'
import { useCommon, useLang, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useErrorText, useResource } from '../../lib/data'
import type { FlowSpec } from '../../types'
import { Button, Dialog, Field, Input, Notice, Segmented, Skeleton } from '../../ui'
import { goodUrl } from './checks'
import { Rich } from './controls'
import { KindIcon, triggerIcon } from './kinds'
import { useRegistry } from './registry'
import { M as SHARE } from './share'
import { freshId, linksOf, partsOf, type MessageStep } from './spec'
import { buildTemplate, loadTemplates, type Built, type Goal, type Template } from './templates'
import { M } from './text'

const GOALS: Goal[] = ['leads', 'sales', 'followers', 'chat']

export function Gallery({ onPick, onBlank, onFile, busy }: { onPick: (template: Template) => void; onBlank: () => void; onFile: () => void; busy: string | null }) {
  const t = useMessages(M)
  const common = useCommon()
  const { lang } = useLang()
  const errorText = useErrorText()
  const share = useMessages(SHARE)
  const list = useResource<Template[]>(`flow-templates-${lang}`, (signal) => loadTemplates(lang, signal))
  const [goal, setGoal] = useState<Goal | 'all'>('all')
  const { missing_triggers } = useChannel()
  const usable = list.data?.filter(({ spec }) => spec.triggers.some(({ type }) => !missing_triggers.includes(type)))
  return (
    <div className="stack">
      <div className="gallery__goals"><Segmented value={goal} onChange={setGoal} label={t.goals} options={[{ value: 'all', label: t.goalAll }, ...GOALS.map((value) => ({ value, label: t[`${value}Goal`] }))]} /></div>
      {list.error !== undefined && !list.data && <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{t.templatesFailed} {errorText(list.error)}</Notice>}
      <div className="gallery" aria-busy={!list.data || undefined}>
        {goal === 'all' && <button type="button" className="sample sample--blank" disabled={!!busy} data-template="blank" onClick={onBlank}><span className="sample__scene"><Plus size={26} aria-hidden /></span><b>{t.fromScratch}</b><small>{t.fromScratchText}</small></button>}
        {goal === 'all' && <button type="button" className="sample sample--blank" disabled={!!busy} data-template="file" onClick={onFile}><span className="sample__scene"><FolderOpen size={26} aria-hidden /></span><b>{share.open}</b><small>{share.openText}</small></button>}
        {!list.data && !list.error && Array.from({ length: 7 }, (_, index) => <Skeleton key={index} height={262} />)}
        {usable?.filter((template) => goal === 'all' || template.goal === goal).map((template) => (
          <button key={template.id} type="button" className="sample" disabled={!!busy} data-template={template.id} onClick={() => onPick(template)}>
            <Scene spec={template.spec} /><b>{template.title}</b><small>{template.text}</small>
          </button>))}
      </div>
    </div>
  )
}

/** The code word, the offer and the links of a ready flow. The rest of the texts can be changed on the canvas. */
export function Setup({ template, busy, onBack, onClose, onCreate }: { template: Template; busy: boolean; onBack: () => void; onClose: () => void; onCreate: (built: Built) => Promise<unknown> }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const errorText = useErrorText()
  const [values, setValues] = useState<Record<string, string>>({})
  const [building, setBuilding] = useState(false)
  const [tried, setTried] = useState(false)
  const [failed, setFailed] = useState<unknown>()
  const [preview, setPreview] = useState<{ spec: FlowSpec; post: string }>()
  const badLink = (key: string) => { const param = template.params.find((item) => item.key === key); return param?.kind === 'url' && !!values[key]?.trim() && !goodUrl(values[key].trim()) }
  const wrong = template.params.some((param) => badLink(param.key))
  const given = JSON.stringify(Object.fromEntries(Object.entries(values).map(([key, value]) => [key, value.trim()]).filter(([key, value]) => value && !badLink(key))))
  useEffect(() => {
    const controller = new AbortController()
    const timer = setTimeout(() => {
      buildTemplate(template.id, { lang, params: JSON.parse(given), greetings: 1 }, controller.signal).then(setPreview, () => undefined)
    }, preview ? 300 : 0)
    return () => { clearTimeout(timer); controller.abort() }
    // The preview follows what is typed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [given, lang, template.id])
  const create = async () => {
    setTried(true)
    if (wrong) return
    setBuilding(true); setFailed(undefined)
    try { await onCreate(await buildTemplate(template.id, { lang, params: JSON.parse(given), id: freshId(template.id) })) } catch (error) { setFailed(error) } finally { setBuilding(false) }
  }
  const waiting = building || busy
  return (
    <Dialog open wide onClose={onClose} title={template.title}
      footer={<><Button variant="ghost" icon={ArrowLeft} onClick={onBack}>{t.otherTemplates}</Button><Button variant="primary" busy={waiting} type="submit" form="template-setup">{t.createFlow}</Button></>}>
      <div className="setup">
        <form id="template-setup" className="stack" onSubmit={(event) => { event.preventDefault(); if (!waiting) void create() }}>
          <p className="muted">{t.setupText}</p>
          {template.params.map((param) => (
            <Field key={param.key} label={param.label} error={(tried || values[param.key]?.includes('://')) && badLink(param.key) ? t.pUrl : null}>
              {(props) => <Input {...props} name={param.key} value={values[param.key] ?? ''} placeholder={param.default} inputMode={param.kind === 'url' ? 'url' : undefined} maxLength={param.kind === 'url' ? 2000 : 200} autoComplete="off"
                onChange={(event) => setValues((all) => ({ ...all, [param.key]: event.target.value }))} />}
            </Field>))}
          {failed !== undefined && <Notice tone="danger">{errorText(failed)}</Notice>}
        </form>
        <aside className="setup__look" aria-label={t.howItLooks}>
          <Scene spec={preview?.spec ?? template.spec} lines={4} />
          {preview && <p className="setup__post"><small>{t.captionFor}</small>{preview.post}</p>}
        </aside>
      </div>
    </Dialog>
  )
}

/** The first lines of the conversation, drawn from the flow itself. */
function Scene({ spec, lines: limit = 2 }: { spec: FlowSpec; lines?: number }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const { nodes, triggers } = spec
  const trigger = triggers[0]
  const words = describe.triggerChips(trigger)
  const lines: MessageStep[] = []
  const seen = new Set<string>()
  let id: string | undefined = spec.entry
  while (id && !seen.has(id) && lines.length < limit) {
    seen.add(id)
    const step: typeof nodes[string] | undefined = nodes[id]
    if (!step) break
    if (step.type === 'message' && step.delivery !== 'comment_reply') lines.push(step)
    if (step.type === 'question') lines.push({ type: 'message', blocks: [{ type: 'text', text: step.text }] })
    if (step.type === 'booking') lines.push({ type: 'message', blocks: [{ type: 'text', text: step.manage_text ?? step.day_text ?? '' }] })
    id = linksOf(step).find((link) => { const target = link.target ? nodes[link.target] : undefined; return target && !(target.type === 'message' && target.delivery === 'comment_reply') })?.target
  }
  return (
    <span className="sample__scene" aria-hidden>
      <span className="sample__cause"><KindIcon icon={triggerIcon(trigger.type)} color="--trigger" size={22} />{words?.length ? words[0] : describe.trigger(trigger).name}</span>
      {lines.map((line, index) => { const parts = partsOf(line); return <span key={index} className="sample__bubble"><span className="sample__text"><Rich text={parts.text} name={describe.variable} /></span>{parts.buttons.slice(0, limit > 2 ? 3 : 1).map((button) => <i key={button.id}>{button.title}</i>)}</span> })}
      {!lines.length && <span className="sample__bubble">{t.kMessage}</span>}
    </span>
  )
}
