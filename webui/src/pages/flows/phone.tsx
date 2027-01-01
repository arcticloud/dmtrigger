/** A phone that plays the draft. The server decides what happens, the phone only draws it. */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ArrowUp, BatteryFull, ChevronLeft, Clock3, ExternalLink, RotateCcw, Signal, UserRound, Wifi, X } from 'lucide-react'
import { ApiError, call } from '../../client'
import { useErrorText, useResource } from '../../lib/data'
import { useLang, useMessages } from '../../i18n'
import type { AiExit, Button as FlowButton, FlowAction, FlowSpec, Simulation, SimulationTraceEntry, Trigger, TriggerType } from '../../types'
import { Avatar, Field, IconButton, Input, Select, Switch } from '../../ui'
import type { Trace } from './canvas'
import { serverProblems, type Problem } from './checks'
import { Popup } from './controls'
import { TRIGGER_TYPES, triggerWords } from './describe'
import { actionIcon } from './kinds'
import { nextPostOf, type NextPosts } from './nextpost'
import { useCountsLinks, useRegistry } from './registry'
import { AI_EXITS, askedLinks, askedProducts, endsSilently, isPublicReply, linkButtons, partsOf, pressesOf, seal, type MessageStep, type Step } from './spec'
import { Shot } from './steps'
import { M, type T } from './text'
import { loadHours } from '../settings/schedule'

type Item = { key: string; node: string | null; traced: number } & (
  | { kind: 'comment'; who: 'person' | 'page'; text: string; live?: boolean }
  | { kind: 'said'; text: string; label?: string }
  | { kind: 'event'; text: string; ends?: boolean }
  | { kind: 'later'; seconds: number }
  | { kind: 'deed'; lines: { icon: FlowAction['type']; text: string }[] }
  | { kind: 'message'; text: string; step: MessageStep }
  | { kind: 'ai' }
  | { kind: 'question' | 'booking'; text: string })
/** A tapped button and how much of the conversation was there before it. */
interface Press { id: string; title: string; after: number }

const EVENT: Partial<Record<TriggerType, string>> = { comment_keyword: 'comment', dm_keyword: 'dm' }
/** What Instagram would tell about the start. A link always carries a label, and an ad has a number. */
const eventOf = (trigger: Trigger | null, text: string, nextPost: string | null) => {
  const { media_ids, next_media, ref, ad_ids } = trigger?.match ?? {}
  switch (trigger?.type) {
    case undefined: return { type: 'dm', text }
    case 'ref_link': return { type: 'ref_link', ref: ref?.[0] ?? 'any' }
    case 'ad_click': return { type: 'ad_click', ad_id: ad_ids?.[0] ?? '120210000000000000', ...(ref?.length ? { ref: ref[0] } : {}) }
    default: return { type: EVENT[trigger!.type] ?? trigger!.type, text, media_id: media_ids?.[0] ?? ((next_media && nextPost) || 'post') }
  }
}
const waitingEntry = (trace: SimulationTraceEntry[] = []) => trace.filter((entry) => entry.state === 'waiting').at(-1)?.node_id
const speaks = (item: Item) => item.kind === 'message' || item.kind === 'question' || item.kind === 'booking'
const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches

/** What the phone says when the AI does not answer. An exit which ends on purpose calls nobody. */
export function aiOutcome(step: Step & { type: 'ai_answer' }, exit: Exclude<AiExit, 'answered'>, t: T) {
  const ends = endsSilently(step, exit)
  return { ends, text: [exit === 'unsure' ? t.aiSaidUnsure : t.aiSaidFailed, ends ? t.finished : step[exit] ? '' : t.aiSaidYou].filter(Boolean).join(' ') }
}

export function Phone({ spec, nextPosts, problems, onClose, onTrace, covers }: { spec: FlowSpec; nextPosts: NextPosts; problems: Problem[]; onClose: () => void; onTrace: (trace: Trace | null) => void; covers: boolean }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const { describe, names } = useRegistry()
  const errorText = useErrorText()
  const [triggerId, setTriggerId] = useState<string | null>(spec.triggers[0]?.id ?? null)
  const [person, setPerson] = useState({ username: lang === 'ru' ? 'anna.makes' : 'ada.makes', follows: true, tags: [] as string[] })
  // Until the switch is touched the server compares the saved hours with the clock, like for a real person.
  const [open, setOpen] = useState<boolean | null>(null)
  const asksHours = Object.values(spec.nodes).some((step) => step.type === 'condition' && step.branches.some(({ when }) => when.field === 'account.is_open'))
  const hours = useResource(asksHours ? 'hours' : null, loadHours)
  // The same for links: one nobody has switched is answered by the server, which knows whether openings are counted.
  const [opened, setOpened] = useState<Record<string, boolean>>({})
  const asked = useMemo(() => askedLinks(spec), [spec])
  const askedButtons = linkButtons(spec).filter(({ key }) => asked.includes(key))
  const counted = useCountsLinks(asked.length > 0)
  const links = Object.fromEntries(asked.filter((key) => key in opened).map((key) => [key, opened[key]]))
  const [paid, setPaid] = useState<Record<string, boolean>>({})
  const sold = useMemo(() => askedProducts(spec), [spec])
  const payments = Object.fromEntries(sold.filter((key) => key in paid).map((key) => [key, paid[key]]))
  const [run, setRun] = useState<{ seed: number; presses: Press[]; answers: (string | null)[]; exits: AiExit[] }>({ seed: 1, presses: [], answers: [], exits: [] })
  const [played, setPlayed] = useState<{ result: Simulation; spec: FlowSpec; trigger: Trigger | null } | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  const [shown, setShown] = useState(1)
  const [draft, setDraft] = useState('')
  const screen = useRef<HTMLDivElement>(null)

  const trigger = spec.triggers.find((item) => item.id === triggerId) ?? spec.triggers[0] ?? null
  const nextPost = nextPostOf(nextPosts, trigger?.id)
  const words = trigger ? triggerWords(trigger) : []
  const sample = words[0] ?? t.sampleText
  const blocked = problems.find((problem) => problem.level === 'run')
  // Any edit of the draft starts the conversation over; positions of cards do not matter.
  const essence = useMemo(() => JSON.stringify({ triggers: spec.triggers, nodes: Object.fromEntries(Object.entries(spec.nodes).map(([id, { ui: _, ...step }]) => [id, step])) }), [spec])
  const restart = useCallback(() => { setShown(1); setPlayed(null); setFailure(null); setDraft(''); setRun((current) => ({ seed: current.seed + 1, presses: [], answers: [], exits: [] })) }, [])
  const known = useRef(essence)
  useEffect(() => {
    if (known.current === essence) return
    const timer = window.setTimeout(() => { known.current = essence; restart() }, 500)
    return () => window.clearTimeout(timer)
  }, [essence, restart])

  const latest = useRef({ spec, trigger, person, sample, open, nextPost, links, payments })
  latest.current = { spec, trigger, person, sample, open, nextPost, links, payments }
  useEffect(() => {
    if (blocked) { setFailure(blocked.text); return }
    const abort = new AbortController()
    const now = latest.current
    const sealed = seal(now.spec)
    call<Simulation>('/flows/simulate', { signal: abort.signal, body: { spec: sealed, inputs: {
      seed: run.seed, now: Math.floor(Date.now() / 1000), presses: run.presses.map((press) => press.id), answers: run.answers, ai_exits: run.exits,
      event: eventOf(now.trigger, now.sample, now.nextPost),
      contact: { username: now.person.username, first_name: now.person.username.split('.')[0], tags: now.person.tags, is_follower: now.person.follows, optin: 'unknown' },
      ...(now.open !== null && { account: { is_open: now.open } }),
      ...(Object.keys(now.links).length > 0 && { links: now.links }),
      ...(Object.keys(now.payments).length > 0 && { payments: now.payments }),
    } } }).then((result) => { setFailure(null); setPlayed({ result, spec: now.spec, trigger: now.trigger }) }, (error: unknown) => {
      if (abort.signal.aborted) return
      setFailure(error instanceof ApiError && error.details.length ? serverProblems(error.details, sealed, [], t)[0]?.text ?? errorText(error) : errorText(error))
    })
    return () => abort.abort()
  }, [run, blocked, nextPost, t, errorText])

  /* ---- what is on the screen ---- */
  const items = useMemo<Item[]>(() => {
    const from = played ? played.trigger : trigger
    const base = { node: null, traced: 0 }
    const out: Item[] = []
    const kind = from?.type
    if (kind === 'comment_keyword' || kind === 'live_comment') out.push({ ...base, key: 'start', kind: 'comment', who: 'person', text: sample, live: kind === 'live_comment' })
    else if (from && (kind === 'ref_link' || kind === 'ad_click')) out.push({ ...base, key: 'start', kind: 'event', text: [kind === 'ref_link' ? t.cameByLink : t.cameByAd, describe.triggerChips(from)?.[0]].filter(Boolean).join(': ') })
    else if (from && !TRIGGER_TYPES.includes(from.type)) out.push({ ...base, key: 'start', kind: 'event', text: t.unknownTrigger })
    else if (kind === 'tag_added' || kind === 'field_changed' || kind === 'external_event' || !from) out.push({ ...base, key: 'start', kind: 'event', text: from ? `${describe.trigger(from).name}: ${describe.triggerChips(from)?.[0] ?? ''}` : t.manualStart })
    else out.push({ ...base, key: 'start', kind: 'said', text: kind === 'postback' ? from.match?.payload || '…' : sample, label: kind === 'story_reply' ? t.storyReply : kind === 'story_mention' ? t.storyMention : kind === 'postback' ? t.tapped : undefined })
    if (!played) return out
    const { result } = played
    let clock = result.trace[0]?.at ?? 0
    let read = 0
    let answered = 0
    let decided = 0
    result.trace.forEach((entry, index) => {
      for (const press of run.presses) if (press.after === index && press.title) out.push({ key: `press${index}`, node: null, traced: index, kind: 'said', text: press.title })
      const place = { key: `t${index}`, node: entry.node_id, traced: index + 1 }
      if (entry.at - clock >= 1) { out.push({ ...place, key: `later${index}`, kind: 'later', seconds: entry.at - clock }); clock = entry.at }
      const step = played.spec.nodes[entry.node_id]
      if (step?.type === 'ai_answer') {
        const exit = run.exits[decided++]
        if (exit === 'answered') { read++; out.push({ ...place, kind: 'ai' }) }
        else if (exit) out.push({ ...place, kind: 'event', ...aiOutcome(step, exit, t) })
        return
      }
      const message = result.messages[read]
      if (message?.node_id === entry.node_id && step) {
        read++
        if (step.type === 'question') {
          out.push({ ...place, kind: 'question', text: message.text })
          // One visit of a question holds every attempt: an answer that does not fit is followed by the same question again.
          for (let attempt = 0; answered < run.answers.length; attempt++) {
            const text = run.answers[answered++]
            if (text === null) break
            out.push({ key: `answer${answered}`, node: null, traced: index + 1, kind: 'said', text })
            if (result.messages[read]?.node_id !== entry.node_id) break
            out.push({ ...place, key: `t${index}:${attempt}`, kind: 'question', text: result.messages[read++].text })
          }
        }
        if (step.type === 'booking') out.push({ ...place, kind: 'booking', text: message.text })
        if (step.type === 'message') out.push(isPublicReply(step) ? { ...place, kind: 'comment', who: 'page', text: message.text } : { ...place, kind: 'message', text: message.text, step })
      } else if (step?.type === 'action') out.push({ ...place, kind: 'deed', lines: step.actions.map((action) => ({ icon: action.type, text: describe.action(action) })) })
    })
    // Shown at once; what follows arrives with the next answer of the server.
    for (const press of run.presses) if (press.after >= result.trace.length && press.title) out.push({ key: `press${press.after}`, node: null, traced: press.after, kind: 'said', text: press.title })
    for (const text of run.answers.slice(answered)) if (text !== null) out.push({ key: `answer${++answered}`, node: null, traced: result.trace.length, kind: 'said', text })
    return out
  }, [played, trigger, sample, describe, t, run.presses, run.answers, run.exits])

  // One thing after another, like in a real chat.
  const pending = shown < items.length
  useEffect(() => {
    if (!pending) return
    const next = items[shown]
    const timer = window.setTimeout(() => setShown((value) => value + 1), calm() ? 0 : speaks(next) ? 620 : next.kind === 'later' ? 350 : 280)
    return () => window.clearTimeout(timer)
  }, [pending, shown, items])
  useLayoutEffect(() => { screen.current?.scrollTo({ top: screen.current.scrollHeight, behavior: calm() ? 'auto' : 'smooth' }) }, [shown, items.length, failure])

  const trace = played?.result.trace
  useEffect(() => {
    if (!trace?.length) { onTrace({ now: spec.entry, past: new Set() }); return }
    const reached = pending ? items[shown - 1]?.traced ?? 0 : trace.length
    const visited = trace.slice(0, Math.max(1, reached)).map((entry) => entry.node_id).filter((id) => spec.nodes[id])
    const waiting = !pending && played?.result.state === 'waiting' ? waitingEntry(trace) : undefined
    onTrace({ now: waiting ?? visited.at(-1) ?? null, past: new Set(visited) })
  }, [trace, pending, shown, items, played, onTrace, spec.entry, spec.nodes])
  useEffect(() => () => onTrace(null), [onTrace])

  const state = played?.result.state
  const waitingAt = !pending && state === 'waiting' ? waitingEntry(trace) : undefined
  const waiting = waitingAt ? played?.spec.nodes[waitingAt] : undefined
  const asks = waiting?.type === 'question'
  const asksAi = waiting?.type === 'ai_answer'
  const press = (id: string, title: string) => setRun((current) => ({ ...current, presses: [...current.presses, { id, title, after: trace?.length ?? 0 }] }))
  const answer = (text: string | null) => setRun((current) => ({ ...current, answers: [...current.answers, text] }))
  const lastMessage = items.filter((item) => item.kind === 'message' && item.node === waitingAt).at(-1)?.key
  // The server names the free times, so the choices of a booking are in its answer and not in the flow.
  const quick = waiting?.type === 'message' ? partsOf(waiting).replies : waiting?.type === 'booking' ? played?.result.messages.at(-1)?.quick_replies ?? [] : []
  const later = (seconds: number) => t.later(describe.duration(seconds))

  const linkOf = (button: Extract<FlowButton, { type: 'url' }>) => button.product === undefined ? button.url : names.products.find((item) => item.key === button.product)?.link
  const taps = (buttons: FlowButton[], live: boolean) => buttons.map((button) => button.type === 'url'
    ? <a key={button.id} className="say__tap" href={linkOf(button)} target="_blank" rel="noreferrer" title={`${t.linkOpens}: ${linkOf(button) ?? ''}`}>{button.title}<ExternalLink size={13} aria-hidden /></a>
    : <button key={button.id} type="button" className="say__tap" data-live={live || undefined} disabled={!live} onClick={() => press(button.id, button.title)}>{button.title}</button>)

  const draw = (item: Item): ReactNode => {
    switch (item.kind) {
      case 'comment': return <div className="say__comment" data-who={item.who}>{item.who === 'person' ? <Avatar name={person.username} size={26} /> : <span className="say__page" aria-hidden />}<div><p><b>{item.who === 'person' ? person.username : t.yourPage}</b> {item.text}</p><small>{item.who === 'page' ? t.kPublic : item.live ? t.commentedLive : t.commented}</small></div></div>
      case 'said': return <div className="say__mine">{item.label && <small>{item.label}</small>}<p>{item.text}</p></div>
      case 'event': return <p className="say__line">{item.text}</p>
      case 'later': return <p className="say__line"><Clock3 size={13} aria-hidden />{later(item.seconds)}</p>
      case 'deed': return <ul className="say__deeds" aria-label={t.did}>{item.lines.map((line, index) => { const Icon = actionIcon(line.icon); return <li key={index}><Icon size={13} aria-hidden />{line.text}</li> })}</ul>
      case 'ai': return <div className="say__theirs"><p className="say__ai">{t.aiHere}</p></div>
      case 'question': case 'booking': return <div className="say__theirs"><p>{item.text}</p></div>
      case 'message': {
        const parts = partsOf(item.step)
        const live = item.key === lastMessage && pressesOf(item.step).length > 0
        if (parts.cards.length) return <div className="say__cards">{parts.cards.map((card, index) => <div className="say__card" key={index}><Shot url={card.image_url} height={110} /><b>{card.title}</b>{card.subtitle && <span>{card.subtitle}</span>}{taps(card.buttons ?? [], live)}</div>)}</div>
        return <div className="say__theirs">{parts.image !== undefined && <Shot url={parts.image} height={124} />}<p>{item.text}</p>{parts.buttons.length > 0 && <div className="say__taps">{taps(parts.buttons, live)}</div>}</div>
      }
    }
  }
  const next = items[shown]
  const over = !pending && (state === 'done' || state === 'failed')
  const last = items.at(-1)
  const nothing = over && state === 'done' && !items.some((item) => speaks(item) || (item.kind === 'comment' && item.who === 'page'))
  return (
    <aside className="tester" aria-label={t.testTitle} data-covers={covers || undefined}>
      <header className="tester__head">
        <h2>{t.testTitle}</h2>
        <Popup label={t.testingAs} className="btn btn--ghost btn--icon btn--s" button={<UserRound size={16} aria-hidden />} wide>{() => <div className="form">
          <h3>{t.testingAs}</h3>
          <Field label={t.tName}>{(props) => <Input {...props} value={person.username} onChange={(event) => { setPerson({ ...person, username: event.target.value }); restart() }} />}</Field>
          <Switch checked={person.follows} label={t.tFollows} onChange={(follows) => { setPerson({ ...person, follows }); restart() }} />
          {asksHours && <Switch checked={open ?? hours.data?.open_now ?? false} label={t.tOpen} onChange={(next) => { setOpen(next); restart() }} />}
          {askedButtons.map(({ key, title, from }) => <Switch key={key} checked={opened[key] ?? false} onChange={(next) => { setOpened({ ...opened, [key]: next }); restart() }}
            label={<span className="switch-text"><span>{t.tOpened(title || '…')}</span>{askedButtons.some((other) => other.key !== key && other.title === title) && <small>{t.inMessage(describe.plain(from))}</small>}</span>} />)}
          {asked.length > 0 && counted === false && <p className="field__hint">{t.tNotCounted}</p>}
          {names.products.filter(({ key }) => sold.includes(key)).map(({ key, name }) => <Switch key={key} checked={paid[key] ?? false} label={t.tPaid(name)} onChange={(next) => { setPaid({ ...paid, [key]: next }); restart() }} />)}
          {names.tags.length > 0 && <div className="field"><span className="field__label">{t.tTags}</span><div className="toggles">{names.tags.map((tag) => <button key={tag.key} type="button" className="chip chip--toggle" aria-pressed={person.tags.includes(tag.key)}
            onClick={() => { setPerson({ ...person, tags: person.tags.includes(tag.key) ? person.tags.filter((key) => key !== tag.key) : [...person.tags, tag.key] }); restart() }}>{tag.name}</button>)}</div></div>}
        </div>}</Popup>
        <IconButton label={t.restart} icon={RotateCcw} size="s" onClick={restart} /><IconButton label={t.close} icon={X} size="s" onClick={onClose} />
      </header>
      {spec.triggers.length > 1 && <label className="tester__start"><span>{t.startedBy}</span><Select value={trigger?.id} onChange={(event) => { setTriggerId(event.target.value); restart() }}>
        {spec.triggers.map((item) => { const chips = describe.triggerChips(item); return <option key={item.id} value={item.id}>{describe.trigger(item).name}{chips?.length ? `: ${chips[0]}` : ''}</option> })}</Select></label>}
      <div className="phone">
        <div className="phone__bar" aria-hidden><span className="num">9:41</span><i /><span><Signal size={13} /><Wifi size={13} /><BatteryFull size={16} /></span></div>
        <div className="phone__top"><ChevronLeft size={20} aria-hidden /><span className="say__page" aria-hidden /><b>{t.yourPage}</b></div>
        <div className="phone__screen" ref={screen} role="log" aria-live="polite">
          <div className="say">
            {items.slice(0, shown).map((item) => <div key={item.key} className="say__item" data-kind={item.kind}>{draw(item)}</div>)}
            {!failure && (pending ? speaks(next) : !played) && <div className="say__typing" aria-hidden><i /><i /><i /></div>}
            {(failure || (over && state === 'failed')) && <div className="say__stop"><b>{t.cannotRun}</b><p>{failure ?? problems[0]?.text ?? t.cannotRunFix}</p></div>}
            {/* An AI exit which ends on purpose has said the closing sentence already. */}
            {over && state === 'done' && !failure && (nothing || !(last?.kind === 'event' && last.ends)) && <p className="say__line">{nothing ? t.nothingSent : t.finished}</p>}
          </div>
        </div>
        {quick.length > 0 && <div className="phone__quick">{quick.map((reply) => <button key={reply.id} type="button" onClick={() => press(reply.id, reply.title)}>{reply.title}</button>)}</div>}
        {asksAi && <><p className="phone__ask" id="phone-ai">{t.aiPick}</p><div className="phone__quick" role="group" aria-labelledby="phone-ai">{AI_EXITS.map((exit) =>
          <button key={exit} type="button" onClick={() => setRun((current) => ({ ...current, exits: [...current.exits, exit] }))}>{exit === 'answered' ? t.aiAnswered : exit === 'unsure' ? t.aiUnsure : t.aiFailed}</button>)}</div></>}
        {asks && <button type="button" className="phone__skip" onClick={() => answer(null)}>{t.skipAnswer}</button>}
        {waiting?.type === 'booking' && <button type="button" className="phone__skip" onClick={() => press('timeout', '')}>{t.skipAnswer}</button>}
        <form className="phone__input" onSubmit={(event) => { event.preventDefault(); if (!asks || !draft.trim()) return; answer(draft.trim()); setDraft('') }}>
          <input value={draft} disabled={!asks} aria-label={t.waitingAnswer} placeholder={asks ? t.waitingAnswer : waiting && !asksAi ? t.waitingTap : t.message} onChange={(event) => setDraft(event.target.value)} />
          <button type="submit" aria-label={t.answered} disabled={!asks || !draft.trim()}><ArrowUp size={16} aria-hidden /></button>
        </form>
      </div>
    </aside>
  )
}
