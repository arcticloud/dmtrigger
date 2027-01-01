/** Cards on the canvas. Each one looks like what the person on the other side will see. */
import { memo, useContext, useEffect, useLayoutEffect, useRef, useState, createContext, type ReactNode } from 'react'
import { Handle, Position, useUpdateNodeInternals, type NodeProps, type Node } from '@xyflow/react'
import { CircleAlert, Clock3, CreditCard, Ellipsis, ExternalLink, Image as Picture, Plus, Shuffle, Trash2, Copy } from 'lucide-react'
import { useFormat, useMessages } from '../../i18n'
import type { Button, FlowNodeStats, Trigger } from '../../types'
import { Menu } from '../../ui'
import type { Problem } from './checks'
import { goodUrl } from './checks'
import { Rich } from './controls'
import { actionIcon, colorOf, iconOf, KindIcon, triggerIcon } from './kinds'
import { useRegistry } from './registry'
import { endsSilently, isPublicReply, isUnknown, linksOf, partsOf, percentages, waitsForPress, type MessageStep, type Slot, type Step } from './spec'
import { M } from './text'
import { foreignHost, pictureSrc, showPicture, useAgreed } from '../../lib/picture'

export interface StepData extends Record<string, unknown> {
  id: string
  step: Step
  triggers?: Trigger[]
  problems: Problem[]
  stats?: FlowNodeStats
  /** Sent right after a message with a button, so nothing can follow it. */
  last: boolean
  /** Can be the first answer to a comment. */
  first: boolean
  stray: boolean
  readOnly: boolean
  phase?: 'now' | 'past'
}
export type StepNode = Node<StepData, 'step'>

export interface CanvasActions {
  grow: (source: string, slot: Slot, box: DOMRect) => void
  openTrigger: (id: string | null) => void
  duplicate: (id: string) => void
  remove: (id: string) => void
}
export const CanvasContext = createContext<CanvasActions>({ grow: () => {}, openTrigger: () => {}, duplicate: () => {}, remove: () => {} })

const WIDTH: Record<Step['type'], number> = { start: 292, message: 292, question: 292, condition: 264, randomizer: 244, delay: 250, action: 264, goto: 228, end: 160, ai_answer: 292, booking: 292 }
export const widthOf = (step: Step) => WIDTH[step.type] ?? 264

/** Zoomed out, words are set in large type inside the same boxes, so the whole flow can be read at once and nothing moves. */
export const FarContext = createContext(false)
const BIG_LINE = 26
function Big({ children }: { children: ReactNode }) {
  const far = useContext(FarContext)
  const box = useRef<HTMLSpanElement>(null)
  const [lines, setLines] = useState(1)
  useLayoutEffect(() => { if (far && box.current) setLines(Math.max(1, Math.floor((box.current.offsetHeight - 8) / BIG_LINE))) })
  return far ? <span className="big" ref={box} aria-hidden><span style={{ WebkitLineClamp: lines }}>{children}</span></span> : null
}

/** Connector on the right edge. Free ones show a plus: click to add a step, drag to lead a line. */
function Port({ slot, linked, node, label, readOnly }: { slot: Slot; linked: boolean; node: string; label: string; readOnly: boolean }) {
  const { grow } = useContext(CanvasContext)
  const t = useMessages(M)
  if (readOnly && !linked) return null
  return (
    <Handle type="source" id={slot} position={Position.Right} className="port" data-linked={linked || undefined} isConnectable={!readOnly}
      role={linked || readOnly ? undefined : 'button'} tabIndex={linked || readOnly ? undefined : 0} aria-label={linked || readOnly ? undefined : `${label}: ${t.nextStep}`} title={linked || readOnly ? undefined : t.nextStep}
      onClick={(event) => { if (!linked && !readOnly) { event.stopPropagation(); grow(node, slot, event.currentTarget.getBoundingClientRect()) } }}
      onKeyDown={(event) => { if (!linked && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); event.stopPropagation(); grow(node, slot, event.currentTarget.getBoundingClientRect()) } }}>
      {!linked && <Plus size={13} strokeWidth={2.6} aria-hidden />}
    </Handle>
  )
}

function Head({ data, title, children, port }: { data: StepData; title: string; children?: ReactNode; port?: ReactNode }) {
  const t = useMessages(M)
  const { duplicate, remove } = useContext(CanvasContext)
  return (
    <div className="step__head">
      <KindIcon icon={iconOf(data.step)} color={colorOf(data.step.type)} />
      <span className="step__title truncate">{title}</span>
      {children}
      {data.problems.length > 0 && <span className="step__problem" title={data.problems.map((problem) => problem.text).join('\n')}><CircleAlert size={15} aria-hidden /><span className="sr-only">{data.problems[0].text}</span></span>}
      {!data.readOnly && data.step.type !== 'start' && (
        <Menu items={[...(isUnknown(data.step) || data.step.type === 'end' ? [] : [{ label: t.duplicate, icon: Copy, onSelect: () => duplicate(data.id) }]), { label: t.remove, icon: Trash2, danger: true, onSelect: () => remove(data.id) }]}
          trigger={(props) => <button type="button" className="step__menu nodrag" aria-label={t.stepMenu} title={t.stepMenu} {...props}><Ellipsis size={16} aria-hidden /></button>} />
      )}
      {port}
    </div>
  )
}

export const StepCard = memo(function StepCard({ id, data, selected }: NodeProps<StepNode>) {
  const { step } = data
  const t = useMessages(M)
  const update = useUpdateNodeInternals()
  // Connectors move inside a card without changing its size, for example when buttons are reordered.
  const shape = linksOf(step).map((link) => link.slot).join()
  useEffect(() => { update(id) }, [shape, id, update])
  return (
    <div className="step" data-kind={step.type} data-public={isPublicReply(step) || undefined} data-selected={selected || undefined} data-phase={data.phase} data-broken={data.problems.length > 0 || undefined}
      data-stray={data.stray || undefined} style={{ width: widthOf(step), ['--c' as string]: colorOf(step.type) }}>
      {step.type !== 'start' && <Handle type="target" position={Position.Left} className="inlet" isConnectable={!data.readOnly} />}
      <Body data={data} />
      {data.stats && <Stats step={step} stats={data.stats} />}
      {data.stray && !data.readOnly && step.type !== 'start' && <span className="step__stray">{t.stray}</span>}
    </div>
  )
})

function Body({ data }: { data: StepData }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const { step, id, readOnly } = data
  const links = linksOf(step)
  const port = (slot: Slot, label: string) => <Port key={slot} node={id} slot={slot} label={label} readOnly={readOnly || isUnknown(step)} linked={!!links.find((link) => link.slot === slot)?.target} />
  switch (step.type) {
    case 'start': return <StartCard data={data} port={port('next', t.afterwards)} />
    case 'message': return isPublicReply(step) ? <PublicCard data={data} step={step} port={data.last ? null : port('next', t.afterwards)} /> : <MessageCard data={data} step={step} port={port} />
    case 'question': return <>
      <Head data={data} title={t.kQuestion} port={port('next', t.afterwards)} />
      <div className="step__body">
        <div className="bubble"><p className="bubble__text near">{step.text ? <Rich text={step.text} name={describe.variable} /> : <span className="faint">{t.emptyQuestion}</span>}</p><Big>{step.text ? <Rich text={step.text} name={describe.variable} /> : <span className="faint">{t.emptyQuestion}</span>}</Big></div>
        <p className="step__note">{t.savesTo} <b>{step.save_to && step.save_to !== 'field.' ? describe.saveTo(step.save_to) : '…'}</b></p>
        <div className="way way--quiet"><Clock3 size={14} aria-hidden /><span>{t.noAnswer}</span>{port('else', t.noAnswer)}</div>
      </div></>
    case 'ai_answer': return <>
      <Head data={data} title={t.kAi} />
      <div className="step__body">
        <p className="step__note">{step.instructions?.trim() || t.aiCard}</p>
        <div className="way"><span>{t.aiAnswered}</span>{port('answered', t.aiAnswered)}</div>
        <div className="way way--quiet"><span>{t.aiUnsure}</span>{!step.unsure && !endsSilently(step, 'unsure') && <small className="way__you">{t.aiYou}</small>}{port('unsure', t.aiUnsure)}</div>
        <div className="way way--quiet"><span>{t.aiFailed}</span>{!step.failed && !endsSilently(step, 'failed') && <small className="way__you">{t.aiYou}</small>}{port('failed', t.aiFailed)}</div>
      </div></>
    case 'booking': { const text = step.manage ? step.manage_text : step.day_text; const said = text ? <Rich text={text} name={describe.variable} /> : <span className="faint">{t.emptyText2}</span>
      const yes = step.manage ? t.bKept : t.bBooked, no = step.manage ? t.bCancelled : t.bNone
      return <>
        <Head data={data} title={describe.kind(step)} />
        <div className="step__body">
          <div className="bubble"><p className="bubble__text near">{said}</p><Big>{said}</Big></div>
          {!step.manage && <p className="step__note">{t.bService} <b>{step.service ? describe.service(step.service) : '…'}</b></p>}
          <div className="way"><span>{yes}</span>{port('booked', yes)}</div>
          <div className="way way--quiet"><span>{no}</span>{port('none', no)}</div>
          <div className="way way--quiet"><Clock3 size={14} aria-hidden /><span>{t.noAnswer}</span>{port('timeout', t.noAnswer)}</div>
        </div></> }
    case 'condition': return <>
      <Head data={data} title={t.kCondition} />
      <div className="step__body">
        {step.branches.map((branch, index) => { const [what, how, value] = describe.predicate(branch.when)
          return <div className="way" key={index}><span className="way__text near">{what} {how && <span className="muted">{how} </span>}{value && <b>{value}</b>}</span><Big>{what} {how && <span className="muted">{how} </span>}{value && <b>{value}</b>}</Big>{port(`branch:${index}`, `${what} ${value}`)}</div> })}
        <div className="way way--quiet"><span>{t.otherwise}</span>{port('else', t.otherwise)}</div>
      </div></>
    case 'randomizer': { const shares = percentages(step.variants.map((variant) => variant.weight)); return <>
      <Head data={data} title={t.kRandomizer} />
      <div className="step__body">
        {step.variants.map((_, index) => <div className="way way--share" key={index} style={{ ['--share' as string]: `${shares[index]}%` }}><span>{t.way(index + 1)}</span><b className="num">{shares[index]} %</b>{port(`variant:${index}`, t.way(index + 1))}</div>)}
      </div></> }
    case 'delay': return <Head data={data} title={describe.wait(step)} port={port('next', t.afterwards)} />
    case 'action': return <>
      <Head data={data} title={t.kActionTitle} port={port('next', t.afterwards)} />
      <div className="step__body">
        {step.actions.length ? <ul className="deeds">{step.actions.map((action, index) => { const Icon = actionIcon(action.type); return <li key={index}><Icon size={15} aria-hidden /><span className="near">{describe.action(action)}</span><Big>{describe.action(action)}</Big></li> })}</ul>
          : <p className="faint">{t.chooseWhat}</p>}
      </div></>
    case 'goto': return <Head data={data} title={step.target ? t.kGoto : t.chooseStep} port={port('target', t.kGoto)} />
    case 'end': return <Head data={data} title={t.kEnd} />
    default: return <>
      <Head data={data} title={t.unknownStep} port={links.length === 1 ? port(links[0].slot, t.afterwards) : undefined} />
      <div className="step__body"><p className="muted">{t.unknownHint}</p>
        {links.length > 1 && links.map((link) => <div className="way way--quiet" key={link.slot}><span>{t.afterwards}</span>{port(link.slot, t.afterwards)}</div>)}</div></>
  }
}

function StartCard({ data, port }: { data: StepData; port: ReactNode }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const { openTrigger } = useContext(CanvasContext)
  const triggers = data.triggers ?? []
  const broken = new Set(data.problems.map((problem) => problem.trigger))
  return <>
    <Head data={data} title={t.kStart} port={port} />
    <div className="step__body">
      {triggers.map((trigger, index) => {
        const Icon = triggerIcon(trigger.type)
        const chips = describe.triggerChips(trigger)
        const comment = trigger.type === 'comment_keyword' || trigger.type === 'live_comment'
        return (
          <button key={trigger.id} type="button" className="cause nodrag" data-broken={broken.has(trigger.id) || undefined} disabled={data.readOnly} onClick={(event) => { event.stopPropagation(); openTrigger(trigger.id) }}>
            <Icon size={16} aria-hidden />
            <span className="cause__text near">{index > 0 && <span className="faint">{t.or} </span>}{describe.trigger(trigger).sentence}
              {chips && <span className="cause__words">{chips.length ? <>{chips.slice(0, 5).map((word) => <span key={word} className="chip">{word}</span>)}{chips.length > 5 && <span className="chip chip--plain">{t.addMore(chips.length - 5)}</span>}</>
                : <span className="chip chip--plain">{trigger.match?.whole_word ? '…' : comment ? t.anyComment : t.anyText}</span>}</span>}
            </span>
            <Big>{chips?.length ? chips.slice(0, 3).join(', ') : describe.trigger(trigger).sentence}</Big>
          </button>)
      })}
      {!data.readOnly && <button type="button" className="cause cause--add nodrag" data-first={!triggers.length || undefined} onClick={(event) => { event.stopPropagation(); openTrigger(null) }}><Plus size={16} aria-hidden />{t.addTrigger}</button>}
      {data.readOnly && !triggers.length && <p className="faint">{t.noTrigger}</p>}
    </div>
  </>
}

function PublicCard({ data, step, port }: { data: StepData; step: MessageStep; port: ReactNode }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const { text, variants } = partsOf(step)
  return <>
    <Head data={data} title={t.kPublic} port={port} />
    <div className="step__body">
      <div className="comment"><span className="comment__face" aria-hidden /><div><p className="comment__text near"><b>{t.yourPage}</b> {text ? <Rich text={text} name={describe.variable} /> : <span className="faint">{t.emptyReply}</span>}</p><span className="comment__foot near">{t.reply}</span><Big>{text ? <Rich text={text} name={describe.variable} /> : <span className="faint">{t.emptyReply}</span>}</Big></div></div>
      {variants.length > 0 && <Wordings count={variants.length} />}
    </div>
  </>
}

function MessageCard({ data, step, port }: { data: StepData; step: MessageStep; port: (slot: Slot, label: string) => ReactNode }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const { number } = useFormat()
  const parts = partsOf(step)
  const waits = waitsForPress(step)
  const count = (id: string) => { const taps = data.stats?.buttons?.[id]; return taps ? <small>{number(taps)}</small> : null }
  const row = (button: Button) => (
    <div className="tap" key={button.id}><span className="truncate">{button.title || <span className="faint">{t.title}</span>}</span>{button.type === 'url' && (button.product === undefined ? <ExternalLink size={13} aria-hidden /> : <CreditCard size={13} aria-hidden />)}{count(button.id)}{button.type === 'postback' && port(`press:${button.id}`, button.title)}</div>)
  return <>
    <Head data={data} title={t.kMessage} port={waits ? undefined : port('next', t.afterwards)} />
    <div className="step__body">
      {parts.cards.length > 0 ? <>
        {/* Buttons of every card stay visible: each one needs its connector at the edge. */}
        <div className="reel">{parts.cards.slice(0, 3).map((card, index) => <div className="reel__card" key={index}><Shot url={card.image_url} height={86} /><b className="truncate">{card.title || t.cardTitle}</b>{card.subtitle && <span className="truncate muted">{card.subtitle}</span>}</div>)}
          {parts.cards.length > 3 && <span className="reel__more">+{parts.cards.length - 3}</span>}</div>
        {parts.cards.map((card, index) => card.buttons?.length ? <div key={index} className="reel__taps">{parts.cards.length > 1 && <span className="faint">{card.title || t.card(index + 1)}</span>}{card.buttons.map(row)}</div> : null)}
      </> : <>
        {parts.image !== undefined && <Shot url={parts.image} height={132} />}
        <div className="bubble"><p className="bubble__text near">{parts.text ? <Rich text={parts.text} name={describe.variable} /> : <span className="faint">{t.emptyText2}</span>}</p><Big>{parts.text ? <Rich text={parts.text} name={describe.variable} /> : <span className="faint">{t.emptyText2}</span>}</Big></div>
        {parts.variants.length > 0 && <Wordings count={parts.variants.length} />}
        {parts.buttons.length > 0 && <div className="taps">{parts.buttons.map(row)}</div>}
        {parts.replies.length > 0 && <div className="pills">{parts.replies.map((reply) => <div className="pill-row" key={reply.id}><span className="pill">{reply.title || <span className="faint">{t.title}</span>}{count(reply.id)}</span>{port(`press:${reply.id}`, reply.title)}</div>)}</div>}
      </>}
      {waits && (data.first || !!step.next) && <div className="way way--quiet way--under"><span>{t.underComment}</span>{port('next', t.underComment)}</div>}
    </div>
  </>
}

function Wordings({ count }: { count: number }) {
  const t = useMessages(M)
  return <p className="step__note wordings near"><Shuffle size={13} aria-hidden />{t.variants(count)}</p>
}

/** A flow file may come from anybody, so a picture on another host loads only after a click: loading it tells that host the
 *  address of the person. `trusted` is for pictures that the messenger itself gave to the server. */
export function Shot({ url = '', height, trusted }: { url?: string; height?: number; trusted?: boolean }) {
  const t = useMessages(M)
  const shows = goodUrl(url) || url.startsWith('data:image/svg+xml,')
  const agreed = useAgreed(url)
  const host = shows && !trusted && !agreed ? foreignHost(url) : null
  if (host !== null) return <div className="shot" style={{ height }}>
    <button type="button" className="shot__ask nodrag" title={t.showPicture(host)} onClick={(event) => { event.stopPropagation(); showPicture(url) }}><Picture size={16} aria-hidden /><span>{t.showPicture(host)}</span></button></div>
  return <div className="shot" style={{ height }}><Picture size={20} aria-hidden />{shows && <img src={pictureSrc(url)} alt="" loading="lazy" draggable={false} referrerPolicy="no-referrer" onError={(event) => { event.currentTarget.hidden = true }} />}</div>
}

function Stats({ step, stats }: { step: Step; stats: FlowNodeStats }) {
  const t = useMessages(M)
  const { number, percent } = useFormat()
  const line = !stats.visits && !stats.delivered ? [t.noRuns] : step.type === 'message' && stats.delivered
    ? [t.statSent(number(stats.delivered)), stats.clicks > 0 && stats.delivered > 0 ? t.statTaps(number(stats.clicks)) : '']
    : [t.statPeople(number(stats.visits))]
  return <div className="step__stats"><span className="truncate">{line.filter(Boolean).join(' · ')}{step.type === 'message' && stats.clicks > 0 && stats.delivered > 0 && <i>, {percent(Math.min(1, stats.clicks / stats.delivered))}</i>}</span>{stats.errors > 0 && <span className="step__errors">{t.statErrors(number(stats.errors))}</span>}</div>
}

