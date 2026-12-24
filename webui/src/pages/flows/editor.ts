/**
 * State of one open flow: loading, undo history, autosave, publishing.
 *
 * Saving rules: every change goes to the server within a second, finished or not. What the server does not have yet (no
 * connection, a tab closed too early) waits in this browser and is sent after a reload. Every write names the revision it
 * is based on, so the server refuses it when somebody else has saved in between, and the person decides what to keep.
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

/** `base` is the revision the work started from; backups of an older panel have `updated_at` there. */
interface Backup { base: string | number; spec: FlowSpec }
const backupKey = (id: string) => ownName(`${FLOW_DRAFT}${id}`)
function readBackup(id: string): Backup | null {
  try {
    const saved = JSON.parse(localStorage.getItem(backupKey(id)) ?? 'null') as Backup | null
    return saved && ['string', 'number'].includes(typeof saved.base) && saved.spec?.nodes ? saved : null
  } catch { return null }
}
const writeBackup = (id: string, backup: Backup | null) => {
  try { if (backup) localStorage.setItem(backupKey(id), JSON.stringify(backup)); else localStorage.removeItem(backupKey(id)) } catch { /* private mode or a full disk: autosave still works */ }
}

const blocking = (flow: Flow) => (flow.issues ?? []).filter((issue) => issue.blocking)

export interface Loaded { flow: Flow; versions: Version[] }
export async function loadFlow(id: string, signal?: AbortSignal): Promise<Loaded> {
  const [flow, versions] = await Promise.all([
    call<Flow>(`/flows/${encodeURIComponent(id)}`, { signal }), call<Version[]>(`/flows/${encodeURIComponent(id)}/versions`, { signal })])
  return { flow, versions }
}

export function useEditor(loaded: Loaded, readOnly: boolean) {
  const t = useMessages(M)
  const id = loaded.flow.id
  const [first] = useState(() => {
    const backup = readOnly ? null : readBackup(id)
    if (!backup) return { spec: open(loaded.flow.draft), restored: false, stale: false }
    return { spec: open(backup.spec), restored: true, stale: backup.base !== (typeof backup.base === 'number' ? loaded.flow.updated_at : loaded.flow.revision) }
  })
  const [state, dispatch] = useReducer(history, { past: [], now: first.spec, future: [], key: null, at: 0, revision: 0 })
  const [versions, setVersions] = useState(loaded.versions)
  const [published, setPublished] = useState({ status: loaded.flow.status, version: loaded.flow.active_version })
  const [save, setSave] = useState<SaveState>(first.stale ? 'conflict' : first.restored ? 'dirty' : 'saved')
  /** What the server says about the draft; the local checks usually say it earlier. */
  const [verdict, setVerdict] = useState<{ revision: number; details: ErrorDetail[] }>({ revision: 0, details: first.restored ? [] : blocking(loaded.flow) })
  const base = useRef(loaded.flow.revision)
  /** The last draft we tried to send: its answer may have got lost on the way back. */
  const attempt = useRef('')
  const theirs = useRef<Flow | null>(first.stale ? loaded.flow : null)
  const savedRevision = useRef(first.restored ? -1 : 0)
  const latest = useRef(state)
  latest.current = state
  const saveRef = useRef(save)
  saveRef.current = save
  const chain = useRef<Promise<boolean>>(Promise.resolve(true))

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
        const put = () => request<Flow>('PUT', path, { body, headers: { 'If-Match': base.current } })
        let flow: Flow
        try { flow = await put() } catch (error) {
          if (!(error instanceof ApiError && error.status === 409)) throw error
          const current = await call<Flow>(path)
          if (JSON.stringify(current.draft) !== attempt.current) { theirs.current = current; setSave('conflict'); return false }
          base.current = current.revision
          flow = await put()
        } finally { attempt.current = JSON.stringify(body) }
        base.current = flow.revision
        theirs.current = null
        savedRevision.current = revision
        setVerdict({ revision, details: blocking(flow) })
        if (latest.current.revision === revision) { writeBackup(id, null); setSave('saved'); return true }
        writeBackup(id, { base: base.current, spec: latest.current.now })
        setSave('dirty')
        return false
      } catch (error) {
        if (error instanceof NetworkError) setSave('offline')
        else if (error instanceof ApiError && error.status === 422) { setVerdict({ revision, details: error.details }); setSave('refused') }
        else setSave('refused')
        return false
      }
    }
    chain.current = chain.current.then(run, run)
    return chain.current
  }, [id])

  useEffect(() => {
    if (readOnly || savedRevision.current === state.revision) return
    if (saveRef.current !== 'conflict') setSave('dirty')
    const backup = window.setTimeout(() => writeBackup(id, { base: base.current, spec: state.now }), 200)
    const timer = saveRef.current !== 'conflict' ? window.setTimeout(() => void flush(), 1000) : undefined
    return () => { window.clearTimeout(backup); window.clearTimeout(timer) }
  }, [state.revision, state.now, readOnly, flush, id])

  useEffect(() => {
    if (save !== 'offline') return
    const timer = window.setInterval(() => void flush(), 5000)
    return () => window.clearInterval(timer)
  }, [save, flush])

  useEffect(() => {
    if (readOnly) return
    const leave = () => {
      if (savedRevision.current === latest.current.revision) return
      writeBackup(id, { base: base.current, spec: latest.current.now })
    }
    window.addEventListener('pagehide', leave)
    return () => { window.removeEventListener('pagehide', leave); leave(); void flush() }
  }, [flush, id, readOnly])

  const edit = useCallback((change: (spec: FlowSpec) => FlowSpec, key?: string) => dispatch({ type: 'edit', change, key, at: Date.now() }), [])
  const silent = useCallback((change: (spec: FlowSpec) => FlowSpec) => dispatch({ type: 'silent', change }), [])
  const undo = useCallback(() => dispatch({ type: 'undo' }), [])
  const redo = useCallback(() => dispatch({ type: 'redo' }), [])

  const resolve = useCallback(async (mine: boolean) => {
    const flow = theirs.current ?? await call<Flow>(`/flows/${encodeURIComponent(id)}`)
    base.current = flow.revision
    if (mine) { setSave('dirty'); saveRef.current = 'dirty'; await flush(); return }
    theirs.current = null
    savedRevision.current = 0
    writeBackup(id, null)
    setVerdict({ revision: 0, details: blocking(flow) })
    dispatch({ type: 'reset', spec: open(flow.draft) })
    setPublished({ status: flow.status, version: flow.active_version })
    setSave('saved')
  }, [flush, id])

  const refresh = useCallback(async () => {
    const next = await loadFlow(id)
    setVersions(next.versions)
    setPublished({ status: next.flow.status, version: next.flow.active_version })
  }, [id])

  const publish = useCallback(async (): Promise<'live' | 'unsaved' | 'refused'> => {
    if (!await flush()) return 'unsaved'
    try { await request<Version>('POST', `/flows/${encodeURIComponent(id)}/publish`) } catch (error) {
      if (!(error instanceof ApiError && error.status === 422)) throw error
      setVerdict({ revision: latest.current.revision, details: error.details })
      return 'refused'
    }
    await refresh()
    return 'live'
  }, [flush, refresh, id])

  const stop = useCallback(async () => {
    await flush()
    await request<Flow>('POST', `/flows/${encodeURIComponent(id)}/stop`)
    await refresh()
  }, [flush, refresh, id])

  const live = published.status === 'live' ? versions.find((version) => version.version === published.version) ?? null : null
  const changed = useMemo(() => !live || !sameFlow(live.spec, state.now), [live, state.now])
  return {
    id, spec: state.now, revision: state.revision, edit, silent, undo, redo, canUndo: state.past.length > 0, canRedo: state.future.length > 0,
    save, problems, restored: first.restored && !first.stale, versions, live, stopped: published.status === 'stopped', changed, resolve, publish, stop, flush, forget: () => { savedRevision.current = latest.current.revision; writeBackup(id, null) },
  }
}
export type Editor = ReturnType<typeof useEditor>
