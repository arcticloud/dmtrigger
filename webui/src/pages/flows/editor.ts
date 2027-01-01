/**
 * State of one open flow: loading, undo history, autosave, publishing.
 *
 * Saving rules: every change goes to the server within a second, finished or not. What the server does not have yet (no
 * connection, a tab closed too early) waits in this browser and is sent after a reload. Every write names the revision it
 * is based on, so the server refuses it when somebody else has saved in between, and the person decides what to keep.
 * Until then the work keeps its old revision, however often the page is reloaded.
 */
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react'
import { ApiError, call, NetworkError, request } from '../../client'
import { useMessages } from '../../i18n'
import { FLOW_DRAFT, ownName } from '../../lib/base'
import type { ErrorDetail, Flow, FlowSpec, Version } from '../../types'
import { localProblems, serverProblems, type Problem } from './checks'
import { open, sameFlow, seal, sealDraft } from './spec'
import { M } from './text'

export type SaveState = 'saved' | 'dirty' | 'saving' | 'offline' | 'conflict' | 'refused'

interface History { past: FlowSpec[]; now: FlowSpec; future: FlowSpec[]; key: string | null; at: number; revision: number }
type Step =
  | { type: 'edit'; change: (spec: FlowSpec) => FlowSpec; key?: string; at: number }
  | { type: 'undo' } | { type: 'redo' }
  /** Replace without a trace: first load and automatic arrangement. */
  | { type: 'reset'; spec: FlowSpec }
  | { type: 'silent'; change: (spec: FlowSpec) => FlowSpec }

const DEPTH = 200
function history(state: History, step: Step): History {
  switch (step.type) {
    case 'edit': {
      const now = step.change(state.now)
      if (now === state.now) return state
      // Typing in one field is one undo step until the person pauses.
      const merge = step.key !== undefined && step.key === state.key && step.at - state.at < 900
      return { past: merge ? state.past : [...state.past.slice(-DEPTH), state.now], now, future: [], key: step.key ?? null, at: step.at, revision: state.revision + 1 }
    }
    case 'undo': return state.past.length
      ? { past: state.past.slice(0, -1), now: state.past[state.past.length - 1], future: [state.now, ...state.future], key: null, at: 0, revision: state.revision + 1 } : state
    case 'redo': return state.future.length
      ? { past: [...state.past, state.now], now: state.future[0], future: state.future.slice(1), key: null, at: 0, revision: state.revision + 1 } : state
    case 'reset': return { past: [], now: step.spec, future: [], key: null, at: 0, revision: 0 }
    case 'silent': return { ...state, now: step.change(state.now) }
  }
}

/** `base` is the revision the work started from; backups of an older panel have `updated_at` there. `at`: when written. */
interface Backup { base: string | number; spec: FlowSpec; owner?: string; at?: number }
type Kept = [name: string, work: Backup]
const KEPT = 5
/**
 * The backups of one flow as one editor sees them. Each window writes and removes its own only, so that the unsaved work
 * of another one stays. The first has the name that an older panel used, the ones beside it carry their window's id.
 */
export function draftStore(storage: Storage, id: string, owner: string) {
  const main = ownName(`${FLOW_DRAFT}${id}`)
  const beside = `${main}#`
  const read = (name: string): Backup | null => {
    try {
      const kept = JSON.parse(storage.getItem(name) ?? 'null') as Backup | null
      return kept && ['string', 'number'].includes(typeof kept.base) && kept.spec?.nodes ? kept : null
    } catch { return null }
  }
  /** Newest first. */
  const all = (): Kept[] => {
    try {
      const names = Array.from({ length: storage.length }, (_, at) => storage.key(at))
      return names.flatMap((name): Kept[] => {
        const kept = name === main || name?.startsWith(beside) ? read(name!) : null
        return kept ? [[name!, kept]] : []
      }).sort(([, a], [, b]) => (b.at ?? 0) - (a.at ?? 0))
    } catch { return [] }
  }
  const drop = (name: string) => { try { storage.removeItem(name) } catch { /* as below */ } }
  const own = () => all().find(([, kept]) => kept.owner === owner)?.[0]
  const free = () => { try { return storage.getItem(main) === null } catch { return false } }
  /** `claim` hands a backup to another window under its old name, so this window's name may hold that one's work. */
  const spare = () => {
    let name = beside + owner
    for (let at = 2; storage.getItem(name) !== null; at++) name = `${beside}${owner}.${at}`
    return name
  }
  const write = (work: Backup | null) => {
    if (!work) { for (const [name, kept] of all()) if (kept.owner === owner) drop(name); return }
    try {
      const name = own() ?? (free() ? main : spare())
      storage.setItem(name, JSON.stringify({ ...work, owner, at: Date.now() }))
      for (const [old] of all().filter(([other]) => other !== name).slice(KEPT - 1)) drop(old)
    } catch { /* private mode or a full disk: autosave still works */ }
  }
  /** `spec` is on the server now, `newer` not yet. The backup of another editor stays unless it holds `spec` itself. */
  const saved = (spec: FlowSpec, newer: Backup | null) => {
    const had = own() !== undefined
    const sent = JSON.stringify(spec)
    for (const [name, kept] of all()) if (JSON.stringify(kept.spec) === sent) drop(name)
    // An editor that was left, and whose backup another one has taken over, does not bring an older one back.
    if (!newer) write(null)
    else if (had || free()) write(newer)
  }
  /** The newest backup that holds something the server does not. */
  const newest = (differs: (spec: FlowSpec) => boolean): Kept | null => all().find(([, kept]) => differs(kept.spec)) ?? null
  /** `found` is on the screen, so it is this window's from now on. Backups with nothing the server lacks go. */
  const claim = (found: Kept | null, differs: (spec: FlowSpec) => boolean) => {
    for (const [name, kept] of all()) if (!differs(kept.spec)) drop(name)
    if (!found) return
    const [name, work] = found
    const kept = read(name)
    if (!kept || JSON.stringify(kept.spec) !== JSON.stringify(work.spec)) return
    try { storage.setItem(name, JSON.stringify({ ...kept, owner })) } catch { /* it is offered once more then */ }
  }
  return { write, saved, newest, claim }
}

/** A draft as it is sent to the server. */
const written = (spec: FlowSpec) => JSON.stringify({ variables: {}, ...sealDraft(open(spec)) })

const blocking = (flow: Flow) => (flow.issues ?? []).filter((issue) => issue.blocking)

export interface Loaded { flow: Flow; versions: Version[] }
export async function loadFlow(id: string, signal?: AbortSignal): Promise<Loaded> {
  const [flow, versions] = await Promise.all([
    call<Flow>(`/flows/${encodeURIComponent(id)}`, { signal }), call<Version[]>(`/flows/${encodeURIComponent(id)}/versions`, { signal })])
  return { flow, versions }
}

/** A load that still describes the present. Null: a newer one has started, or saves kept moving the base under it. */
export async function currentLoad<T>(load: () => Promise<T>, base: () => string, newest: () => boolean): Promise<T | null> {
  for (let again = 0; again <= 3; again++) {
    const started = base()
    const next = await load()
    if (!newest()) return null
    if (base() === started) return next
  }
  return null
}

export type Published = 'live' | 'refused' | 'moved' | 'review'
/** Publishes the draft that is saved now. A refusal speaks of that draft, so a late one says nothing about a newer draft. */
export async function sendPublish(id: string, draft: () => { revision: number; base: string }, then: {
  live: (version: Version) => void; refused: (verdict: { revision: number; details: ErrorDetail[] }) => void; refresh: () => Promise<void>
}): Promise<Published> {
  const sent = draft()
  let version: Version
  try { version = await request<Version>('POST', `/flows/${encodeURIComponent(id)}/publish`, { headers: { 'If-Match': sent.base } }) } catch (error) {
    if (!(error instanceof ApiError)) throw error
    if (error.status === 428) return 'review'
    if (error.status === 409) { await then.refresh(); return 'moved' }
    if (error.status !== 422) throw error
    const { revision, base } = draft()
    if (revision === sent.revision && base === sent.base) then.refused({ revision, details: error.details })
    return 'refused'
  }
  then.live(version)
  // It is published whether or not the reload works, so a failed reload is not told.
  await then.refresh().catch(() => {})
  return 'live'
}

export function useEditor(loaded: Loaded, readOnly: boolean) {
  const t = useMessages(M)
  const id = loaded.flow.id
  const [store] = useState(() => draftStore(localStorage, id, Math.random().toString(36).slice(2)))
  const [first] = useState(() => {
    const server = written(loaded.flow.draft)
    const differs = (spec: FlowSpec) => written(spec) !== server
    const found = readOnly ? null : store.newest(differs)
    if (!found) return { spec: open(loaded.flow.draft), base: loaded.flow.revision, restored: false, stale: false, found, differs }
    const backup = found[1]
    const stale = backup.base !== (typeof backup.base === 'number' ? loaded.flow.updated_at : loaded.flow.revision)
    // Overtaken work keeps its own base until the person decides, so that a reload finds the same conflict again.
    return { spec: open(backup.spec), base: stale ? backup.base : loaded.flow.revision, restored: true, stale, found, differs }
  })
  // Before anything is written: saving it, or declining it, then clears it.
  useEffect(() => { if (!readOnly) store.claim(first.found, first.differs) }, [])
  const [state, dispatch] = useReducer(history, { past: [], now: first.spec, future: [], key: null, at: 0, revision: 0 })
  const [versions, setVersions] = useState(loaded.versions)
  const [published, setPublished] = useState({ status: loaded.flow.status, version: loaded.flow.active_version })
  /** Who prepared the draft, while it waits for a person to publish it. */
  const [agent, setAgent] = useState(loaded.flow.agent ?? null)
  /** Counts drafts taken from the server, so that the canvas is drawn anew for each. */
  const [taken, setTaken] = useState(0)
  const [save, setSave] = useState<SaveState>(first.stale ? 'conflict' : first.restored ? 'dirty' : 'saved')
  /** What the server says about the draft; the local checks usually say it earlier. */
  const [verdict, setVerdict] = useState<{ revision: number; details: ErrorDetail[] }>({ revision: 0, details: first.restored ? [] : blocking(loaded.flow) })
  // The number of an older panel is never sent: no write leaves while there is a conflict.
  const base = useRef(first.base as string)
  /** A draft that was sent and may or may not be on the server: its answer got lost or was a failure of the server. */
  const attempt = useRef('')
  const theirs = useRef<Flow | null>(first.stale ? loaded.flow : null)
  const savedRevision = useRef(first.restored ? -1 : 0)
  const latest = useRef(state)
  latest.current = state
  const saveRef = useRef(save)
  saveRef.current = save
  const chain = useRef<Promise<boolean>>(Promise.resolve(true))
  /** Set by "keep mine": the save that lands says which version is live by now, and the history is loaded again. */
  const keeping = useRef(false)
  /** Counts what is put into the history, so that a slow list of versions does not take back a newer one. */
  const listed = useRef(0)
  /** Why the last save did not land. */
  const failure = useRef<unknown>(undefined)
  const gone = useRef(false)
  useEffect(() => { gone.current = false; return () => { gone.current = true } }, [])

  const local = useMemo(() => localProblems(state.now, t), [state.now, t])
  const problems = useMemo<Problem[]>(() =>
    verdict.revision === state.revision ? [...local, ...serverProblems(verdict.details, seal(state.now), local, t)] : local, [local, verdict, state.revision, state.now, t])

  /** Writes the current draft. Resolves to true when the server has exactly what is on the screen. */
  const flush = useCallback((): Promise<boolean> => {
    const run = async (): Promise<boolean> => {
      const { now, revision } = latest.current
      if (savedRevision.current === revision) return true
      if (saveRef.current === 'conflict') return false
      setSave('saving')
      try {
        const path = `/flows/${encodeURIComponent(id)}`
        const body = { variables: {}, ...sealDraft(now) }
        const unsure = attempt.current
        const put = async () => {
          attempt.current = JSON.stringify(body)
          try {
            const flow = await request<Flow>('PUT', path, { body, headers: { 'If-Match': base.current } })
            attempt.current = ''
            return flow
          } catch (error) {
            // The server has answered and has not taken it. Anything else leaves open whether it was written.
            if (error instanceof ApiError && error.status > 0 && error.status < 500) attempt.current = ''
            throw error
          }
        }
        let flow: Flow
        try { flow = await put() } catch (error) {
          if (!(error instanceof ApiError && error.status === 409)) throw error
          // This write changed nothing, so an earlier one stays in doubt until the server shows its draft.
          attempt.current = unsure
          const current = await call<Flow>(path)
          attempt.current = ''
          if (JSON.stringify(current.draft) !== unsure) { theirs.current = current; setSave('conflict'); return false }
          base.current = current.revision
          flow = await put()
        }
        base.current = flow.revision
        theirs.current = null
        savedRevision.current = revision
        setVerdict({ revision, details: blocking(flow) })
        setAgent(flow.agent ?? null)
        if (keeping.current) {
          keeping.current = false
          setPublished({ status: flow.status, version: flow.active_version })
          const turn = ++listed.current
          // The draft is saved whether or not the list loads, so a failed load is not told.
          void call<Version[]>(`${path}/versions`).then((list) => { if (turn === listed.current) setVersions(list) }, () => {})
        }
        const done = latest.current.revision === revision
        store.saved(now, done ? null : { base: base.current, spec: latest.current.now })
        setSave(done ? 'saved' : 'dirty')
        return done
      } catch (error) {
        failure.current = error
        if (error instanceof NetworkError) setSave('offline')
        else if (error instanceof ApiError && error.status === 422) { setVerdict({ revision, details: error.details }); setSave('refused') }
        else setSave('refused')
        return false
      }
    }
    chain.current = chain.current.then(run, run)
    return chain.current
  }, [id, store])

  useEffect(() => {
    if (readOnly || savedRevision.current === state.revision) return
    if (saveRef.current !== 'conflict') setSave('dirty')
    // A forced save may have been quicker than this timer: what the server has needs no backup.
    const backup = window.setTimeout(() => { if (savedRevision.current !== state.revision) store.write({ base: base.current, spec: state.now }) }, 200)
    const timer = saveRef.current !== 'conflict' ? window.setTimeout(() => void flush(), 1000) : undefined
    return () => { window.clearTimeout(backup); window.clearTimeout(timer) }
  }, [state.revision, state.now, readOnly, flush, store])

  useEffect(() => {
    if (save !== 'offline') return
    const timer = window.setInterval(() => void flush(), 5000)
    return () => window.clearInterval(timer)
  }, [save, flush])

  useEffect(() => {
    if (readOnly) return
    const leave = () => {
      if (savedRevision.current === latest.current.revision) return
      store.write({ base: base.current, spec: latest.current.now })
    }
    window.addEventListener('pagehide', leave)
    return () => { window.removeEventListener('pagehide', leave); leave(); void flush() }
  }, [flush, store, readOnly])

  const edit = useCallback((change: (spec: FlowSpec) => FlowSpec, key?: string) => dispatch({ type: 'edit', change, key, at: Date.now() }), [])
  const silent = useCallback((change: (spec: FlowSpec) => FlowSpec) => dispatch({ type: 'silent', change }), [])
  const undo = useCallback(() => dispatch({ type: 'undo' }), [])
  const redo = useCallback(() => dispatch({ type: 'redo' }), [])

  /** Puts the draft of the server on the screen instead of this one. */
  const adopt = useCallback((flow: Flow) => {
    listed.current++
    keeping.current = false
    base.current = flow.revision
    theirs.current = null
    savedRevision.current = 0
    attempt.current = ''
    store.write(null)
    setVerdict({ revision: 0, details: blocking(flow) })
    dispatch({ type: 'reset', spec: open(flow.draft) })
    setTaken((value) => value + 1)
    setPublished({ status: flow.status, version: flow.active_version })
    setAgent(flow.agent ?? null)
    setSave('saved')
  }, [store])

  /** False: nothing has been replaced and the choice is still to be made. Throws when it could not be carried out. */
  const resolve = useCallback(async (mine: boolean): Promise<boolean> => {
    if (!mine) {
      const asked = latest.current.revision
      // Their draft comes with its versions: the live one may be newer than any this editor knows.
      const next = await loadFlow(id)
      // What was done while this was loading is not thrown away, and neither is the backup of an editor that was left.
      if (gone.current || latest.current.revision !== asked) return false
      setVersions(next.versions); adopt(next.flow); return true
    }
    const flow = theirs.current ?? await call<Flow>(`/flows/${encodeURIComponent(id)}`)
    const was = base.current
    base.current = flow.revision
    theirs.current = null
    failure.current = undefined
    keeping.current = true
    setSave('dirty'); saveRef.current = 'dirty'
    if (!await flush() && failure.current !== undefined) {
      // The choice is open again. Left 'offline', this draft would be sent by itself, over theirs, while the person can
      // still take the other one. The old base comes back too, so that a reload finds the conflict and not a draft to send.
      base.current = was
      theirs.current = flow
      keeping.current = false
      // The ref at once: a save that waits behind this one runs before the next render.
      setSave('conflict'); saveRef.current = 'conflict'
      if (!gone.current) store.write({ base: was, spec: latest.current.now })
      throw failure.current
    }
    // Somebody has saved yet again.
    return theirs.current === null
  }, [adopt, flush, id, store])

  /** Catches up with the server. A draft that somebody else has changed replaces this one, unless there is unsaved work. */
  const refreshes = useRef(0)
  const refresh = useCallback(async () => {
    const turn = ++refreshes.current
    const next = await currentLoad(() => loadFlow(id), () => base.current, () => turn === refreshes.current)
    if (!next) return
    listed.current++
    setVersions(next.versions)
    setPublished({ status: next.flow.status, version: next.flow.active_version })
    setAgent(next.flow.agent ?? null)
    if (next.flow.revision === base.current) return
    if (savedRevision.current === latest.current.revision) adopt(next.flow)
    else { theirs.current = next.flow; setSave('conflict') }
  }, [adopt, id])

  /** The answer of a publish, on the screen at once: the reload after it may fail. */
  const publishedAs = useCallback((version: Version) => {
    listed.current++
    setVersions((all) => [...all.filter((item) => item.version !== version.version), version])
    setPublished({ status: 'live', version: version.version })
    setAgent(null)
  }, [])

  /**
   * Publishes what was on the screen at the call and nothing else: `edited` when it changed while it was being saved,
   * `moved` when the server has a newer draft, now on the screen.
   */
  const publish = useCallback(async (): Promise<Published | 'unsaved' | 'edited'> => {
    const clicked = latest.current.revision
    const saved = await flush()
    if (latest.current.revision !== clicked) return 'edited'
    if (!saved) return 'unsaved'
    return sendPublish(id, () => ({ revision: latest.current.revision, base: base.current }), { live: publishedAs, refused: setVerdict, refresh })
  }, [flush, refresh, publishedAs, id])

  const stop = useCallback(async () => {
    await flush()
    await request<Flow>('POST', `/flows/${encodeURIComponent(id)}/stop`)
    await refresh()
  }, [flush, refresh, id])

  const live = published.status === 'live' ? versions.find((version) => version.version === published.version) ?? null : null
  const changed = useMemo(() => !live || !sameFlow(live.spec, state.now), [live, state.now])
  return {
    id, spec: state.now, revision: state.revision, edit, silent, undo, redo, canUndo: state.past.length > 0, canRedo: state.future.length > 0,
    save, problems, restored: first.restored && !first.stale, versions, live,
    // Not from `live`: that one is null too when the list of versions lacks the published one.
    running: published.status === 'live', stopped: published.status === 'stopped', changed, agent, taken, resolve, publish, published: publishedAs, refresh, stop, flush, forget: () => { savedRevision.current = latest.current.revision; store.write(null) },
  }
}
export type Editor = ReturnType<typeof useEditor>
