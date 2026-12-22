/** A phone that plays the draft. The server decides what happens, the phone only draws it. */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ArrowUp, BatteryFull, ChevronLeft, Clock3, ExternalLink, RotateCcw, Signal, UserRound, Wifi, X } from 'lucide-react'
import { ApiError, call } from '../../client'
import { useErrorText } from '../../lib/data'
import { useLang, useMessages } from '../../i18n'
import type { Button as FlowButton, FlowAction, FlowSpec, Simulation, SimulationTraceEntry, Trigger, TriggerType } from '../../types'
import { Avatar, Field, IconButton, Input, Select, Switch } from '../../ui'
import type { Trace } from './canvas'
import { serverProblems, type Problem } from './checks'
import { Popup } from './controls'
import { TRIGGER_TYPES, triggerWords } from './describe'
import { actionIcon } from './kinds'
import { useRegistry } from './registry'
import { isPublicReply, partsOf, pressesOf, seal, type MessageStep } from './spec'
import { Shot } from './steps'
import { M } from './text'

type Item = { key: string; node: string | null; traced: number } & (
  | { kind: 'comment'; who: 'person' | 'page'; text: string; live?: boolean }
  | { kind: 'said'; text: string; label?: string }
  | { kind: 'event'; text: string }
  | { kind: 'later'; seconds: number }
  | { kind: 'deed'; lines: { icon: FlowAction['type']; text: string }[] }
  | { kind: 'message'; text: string; step: MessageStep }
  | { kind: 'question'; text: string })
/** A tapped button and how much of the conversation was there before it. */
interface Press { id: string; title: string; after: number }

const EVENT: Partial<Record<TriggerType, string>> = { comment_keyword: 'comment', dm_keyword: 'dm' }
/** What Instagram would tell about the start. A link always carries a label, and an ad has a number. */
const eventOf = (trigger: Trigger | null, text: string) => {
  const { media_ids, ref, ad_ids } = trigger?.match ?? {}
  switch (trigger?.type) {
    case undefined: return { type: 'dm', text }
    case 'ref_link': return { type: 'ref_link', ref: ref?.[0] ?? 'any' }
    case 'ad_click': return { type: 'ad_click', ad_id: ad_ids?.[0] ?? '120210000000000000', ...(ref?.length ? { ref: ref[0] } : {}) }
    default: return { type: EVENT[trigger!.type] ?? trigger!.type, text, media_id: media_ids?.[0] ?? 'post' }
  }
}
const waitingEntry = (trace: SimulationTraceEntry[] = []) => trace.filter((entry) => entry.state === 'waiting').at(-1)?.node_id
const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches

export function Phone({ spec, problems, onClose, onTrace, covers }: { spec: FlowSpec; problems: Problem[]; onClose: () => void; onTrace: (trace: Trace | null) => void; covers: boolean }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const { describe, names } = useRegistry()
  const errorText = useErrorText()
  const [triggerId, setTriggerId] = useState<string | null>(spec.triggers[0]?.id ?? null)
  const [person, setPerson] = useState({ username: lang === 'ru' ? 'anna.makes' : 'ada.makes', follows: true, tags: [] as string[] })
  const [run, setRun] = useState<{ seed: number; presses: Press[]; answers: (string | null)[] }>({ seed: 1, presses: [], answers: [] })
  const [played, setPlayed] = useState<{ result: Simulation; spec: FlowSpec; trigger: Trigger | null } | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  const [shown, setShown] = useState(1)
  const [draft, setDraft] = useState('')
  const screen = useRef<HTMLDivElement>(null)

  const trigger = spec.triggers.find((item) => item.id === triggerId) ?? spec.triggers[0] ?? null
  const words = trigger ? triggerWords(trigger) : []
  const sample = words[0] ?? t.sampleText
  const blocked = problems.find((problem) => problem.level === 'run')
  // Any edit of the draft starts the conversation over; positions of cards do not matter.
  const essence = useMemo(() => JSON.stringify({ triggers: spec.triggers, nodes: Object.fromEntries(Object.entries(spec.nodes).map(([id, { ui: _, ...step }]) => [id, step])) }), [spec])
  const restart = useCallback(() => { setShown(1); setPlayed(null); setFailure(null); setDraft(''); setRun((current) => ({ seed: current.seed + 1, presses: [], answers: [] })) }, [])
  const known = useRef(essence)
  useEffect(() => {
    if (known.current === essence) return
    const timer = window.setTimeout(() => { known.current = essence; restart() }, 500)
    return () => window.clearTimeout(timer)
  }, [essence, restart])

  const latest = useRef({ spec, trigger, person, sample })
  latest.current = { spec, trigger, person, sample }
  useEffect(() => {
    if (blocked) { setFailure(blocked.text); return }
    const abort = new AbortController()
    const now = latest.current
    const sealed = seal(now.spec)
    call<Simulation>('/flows/simulate', { signal: abort.signal, body: { spec: sealed, inputs: {
      seed: run.seed, now: Math.floor(Date.now() / 1000), presses: run.presses.map((press) => press.id), answers: run.answers,
      event: eventOf(now.trigger, now.sample),
      contact: { username: now.person.username, first_name: now.person.username.split('.')[0], tags: now.person.tags, is_follower: now.person.follows, optin: 'unknown' },
    } } }).then((result) => { setFailure(null); setPlayed({ result, spec: now.spec, trigger: now.trigger }) }, (error: unknown) => {
      if (abort.signal.aborted) return
      setFailure(error instanceof ApiError && error.details.length ? serverProblems(error.details, sealed, [], t)[0]?.text ?? errorText(error) : errorText(error))
    })
    return () => abort.abort()
  }, [run, blocked, t, errorText])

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
    result.trace.forEach((entry, index) => {
      for (const press of run.presses) if (press.after === index) out.push({ key: `press${index}`, node: null, traced: index, kind: 'said', text: press.title })
      const place = { key: `t${index}`, node: entry.node_id, traced: index + 1 }
      if (entry.at - clock >= 1) { out.push({ ...place, key: `later${index}`, kind: 'later', seconds: entry.at - clock }); clock = entry.at }
      const step = played.spec.nodes[entry.node_id]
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
        if (step.type === 'message') out.push(isPublicReply(step) ? { ...place, kind: 'comment', who: 'page', text: message.text } : { ...place, kind: 'message', text: message.text, step })
      } else if (step?.type === 'action') out.push({ ...place, kind: 'deed', lines: step.actions.map((action) => ({ icon: action.type, text: describe.action(action) })) })
    })
    // Shown at once; what follows arrives with the next answer of the server.
    for (const press of run.presses) if (press.after >= result.trace.length) out.push({ key: `press${press.after}`, node: null, traced: press.after, kind: 'said', text: press.title })
    for (const text of run.answers.slice(answered)) if (text !== null) out.push({ key: `answer${++answered}`, node: null, traced: result.trace.length, kind: 'said', text })
    return out
  }, [played, trigger, sample, describe, t, run.presses, run.answers])

  // One thing after another, like in a real chat.
  const pending = shown < items.length
  useEffect(() => {
    if (!pending) return
    const next = items[shown]
    const timer = window.setTimeout(() => setShown((value) => value + 1), calm() ? 0 : next.kind === 'message' || next.kind === 'question' ? 620 : next.kind === 'later' ? 350 : 280)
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
  const press = (id: string, title: string) => setRun((current) => ({ ...current, presses: [...current.presses, { id, title, after: trace?.length ?? 0 }] }))
  const answer = (text: string | null) => setRun((current) => ({ ...current, answers: [...current.answers, text] }))
  const lastMessage = items.filter((item) => item.kind === 'message' && item.node === waitingAt).at(-1)?.key
  const quick = waiting?.type === 'message' ? partsOf(waiting).replies : []
  const later = (seconds: number) => t.later(describe.duration(seconds))

  const taps = (buttons: FlowButton[], live: boolean) => buttons.map((button) => button.type === 'url'
    ? <a key={button.id} className="chat__tap" href={button.url} target="_blank" rel="noreferrer" title={`${t.linkOpens}: ${button.url}`}>{button.title}<ExternalLink size={13} aria-hidden /></a>
    : <button key={button.id} type="button" className="chat__tap" data-live={live || undefined} disabled={!live} onClick={() => press(button.id, button.title)}>{button.title}</button>)

  const draw = (item: Item): ReactNode => {
    switch (item.kind) {
      case 'comment': return <div className="chat__comment" data-who={item.who}>{item.who === 'person' ? <Avatar name={person.username} size={26} /> : <span className="chat__page" aria-hidden />}<div><p><b>{item.who === 'person' ? person.username : t.yourPage}</b> {item.text}</p><small>{item.who === 'page' ? t.kPublic : item.live ? t.commentedLive : t.commented}</small></div></div>
      case 'said': return <div className="chat__mine">{item.label && <small>{item.label}</small>}<p>{item.text}</p></div>
      case 'event': return <p className="chat__line">{item.text}</p>
      case 'later': return <p className="chat__line"><Clock3 size={13} aria-hidden />{later(item.seconds)}</p>
      case 'deed': return <ul className="chat__deeds" aria-label={t.did}>{item.lines.map((line, index) => { const Icon = actionIcon(line.icon); return <li key={index}><Icon size={13} aria-hidden />{line.text}</li> })}</ul>
      case 'question': return <div className="chat__theirs"><p>{item.text}</p></div>
      case 'message': {
        const parts = partsOf(item.step)
        const live = item.key === lastMessage && pressesOf(item.step).length > 0
        if (parts.cards.length) return <div className="chat__cards">{parts.cards.map((card, index) => <div className="chat__card" key={index}><Shot url={card.image_url} height={110} /><b>{card.title}</b>{card.subtitle && <span>{card.subtitle}</span>}{taps(card.buttons ?? [], live)}</div>)}</div>
        return <div className="chat__theirs">{parts.image !== undefined && <Shot url={parts.image} height={124} />}<p>{item.text}</p>{parts.buttons.length > 0 && <div className="chat__taps">{taps(parts.buttons, live)}</div>}</div>
      }
    }
  }
  const next = items[shown]
  const over = !pending && (state === 'done' || state === 'failed')
  const nothing = over && state === 'done' && !items.some((item) => item.kind === 'message' || item.kind === 'question' || (item.kind === 'comment' && item.who === 'page'))
  return (
    <aside className="tester" aria-label={t.testTitle} data-covers={covers || undefined}>
      <header className="tester__head">
        <h2>{t.testTitle}</h2>
        <Popup label={t.testingAs} className="btn btn--ghost btn--icon btn--s" button={<UserRound size={16} aria-hidden />} wide>{() => <div className="form">
          <h3>{t.testingAs}</h3>
          <Field label={t.tName}>{(props) => <Input {...props} value={person.username} onChange={(event) => { setPerson({ ...person, username: event.target.value }); restart() }} />}</Field>
          <Switch checked={person.follows} label={t.tFollows} onChange={(follows) => { setPerson({ ...person, follows }); restart() }} />
          {names.tags.length > 0 && <div className="field"><span className="field__label">{t.tTags}</span><div className="toggles">{names.tags.map((tag) => <button key={tag.key} type="button" className="chip chip--toggle" aria-pressed={person.tags.includes(tag.key)}
            onClick={() => { setPerson({ ...person, tags: person.tags.includes(tag.key) ? person.tags.filter((key) => key !== tag.key) : [...person.tags, tag.key] }); restart() }}>{tag.name}</button>)}</div></div>}
        </div>}</Popup>
        <IconButton label={t.restart} icon={RotateCcw} size="s" onClick={restart} /><IconButton label={t.close} icon={X} size="s" onClick={onClose} />
      </header>
      {spec.triggers.length > 1 && <label className="tester__start"><span>{t.startedBy}</span><Select value={trigger?.id} onChange={(event) => { setTriggerId(event.target.value); restart() }}>
        {spec.triggers.map((item) => { const chips = describe.triggerChips(item); return <option key={item.id} value={item.id}>{describe.trigger(item).name}{chips?.length ? `: ${chips[0]}` : ''}</option> })}</Select></label>}
      <div className="phone">
        <div className="phone__bar" aria-hidden><span className="num">9:41</span><i /><span><Signal size={13} /><Wifi size={13} /><BatteryFull size={16} /></span></div>
        <div className="phone__top"><ChevronLeft size={20} aria-hidden /><span className="chat__page" aria-hidden /><b>{t.yourPage}</b></div>
        <div className="phone__screen" ref={screen} role="log" aria-live="polite">
          <div className="chat">
            {items.slice(0, shown).map((item) => <div key={item.key} className="chat__item" data-kind={item.kind}>{draw(item)}</div>)}
            {!failure && (pending ? next.kind === 'message' || next.kind === 'question' : !played) && <div className="chat__typing" aria-hidden><i /><i /><i /></div>}
            {(failure || (over && state === 'failed')) && <div className="chat__stop"><b>{t.cannotRun}</b><p>{failure ?? problems[0]?.text ?? t.cannotRunFix}</p></div>}
            {over && state === 'done' && !failure && <p className="chat__line">{nothing ? t.nothingSent : t.finished}</p>}
          </div>
        </div>
        {quick.length > 0 && <div className="phone__quick">{quick.map((reply) => <button key={reply.id} type="button" onClick={() => press(reply.id, reply.title)}>{reply.title}</button>)}</div>}
        {asks && <button type="button" className="phone__skip" onClick={() => answer(null)}>{t.skipAnswer}</button>}
        <form className="phone__input" onSubmit={(event) => { event.preventDefault(); if (!asks || !draft.trim()) return; answer(draft.trim()); setDraft('') }}>
          <input value={draft} disabled={!asks} aria-label={t.waitingAnswer} placeholder={asks ? t.waitingAnswer : waiting ? t.waitingTap : t.message} onChange={(event) => setDraft(event.target.value)} />
          <button type="submit" aria-label={t.answered} disabled={!asks || !draft.trim()}><ArrowUp size={16} aria-hidden /></button>
        </form>
      </div>
    </aside>
  )
}
