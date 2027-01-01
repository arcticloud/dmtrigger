import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { call } from '../client'
import { ownName } from '../lib/base'
import { useResource } from '../lib/data'
import type { Connection } from '../types'

/** Repeat `run` while the tab is visible; also right after the person comes back to it. */
export function usePolling(run: () => void, every: number, active = true): void {
  const latest = useRef(run)
  latest.current = run
  useEffect(() => {
    if (!active) return
    const tick = () => { if (!document.hidden) latest.current() }
    const timer = window.setInterval(tick, every)
    document.addEventListener('visibilitychange', tick)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', tick) }
  }, [every, active])
}

/** For a screen that puts its parts in another order when it is narrow: the keyboard and a screen reader follow the order too. */
export function useNarrow(width: number): boolean {
  const query = `(max-width: ${width}px)`
  return useSyncExternalStore((changed) => {
    const media = window.matchMedia(query)
    media.addEventListener('change', changed)
    return () => media.removeEventListener('change', changed)
  }, () => window.matchMedia(query).matches, () => false)
}

/** The browser closes a dialog on a second Escape even when the first one was refused, so the key press stops here.
 *  Returns how to let it through again. */
export function holdEscape(): () => void {
  const stay = (event: KeyboardEvent) => { if (event.key === 'Escape') event.preventDefault() }
  window.addEventListener('keydown', stay)
  return () => window.removeEventListener('keydown', stay)
}

/** For a dialog that must stay open for a while: its `onClose` refuses, and this holds the second Escape. */
export function useHeldEscape(held: boolean): void {
  useEffect(() => held ? holdEscape() : undefined, [held])
}

/** The last defined value: keeps a chart or a number on screen while its replacement loads. */
export function useLast<T>(value: T | undefined): T | undefined {
  const last = useRef(value)
  if (value !== undefined) last.current = value
  return last.current
}

const storageKey = (key: string) => ownName(`draft:${key}`)
/** Which form wrote a kept copy, and how many edits it had made by then. */
export interface Writer { id: string; edit: number }
const signed = (value: unknown, writer?: Writer) => JSON.stringify(writer ? { ...value as object, keptBy: writer } : value)
export const hasKeptDraft = (key: string) => sessionStorage.getItem(storageKey(key)) !== null
export const dropKeptDraft = (key: string) => sessionStorage.removeItem(storageKey(key))
/** For an answer that arrives when the form may be gone: it cannot keep the copy itself then. */
export const keepDraft = (key: string, value: unknown, writer?: Writer) => sessionStorage.setItem(storageKey(key), signed(value, writer))

function readRaw(key: string): { keptBy?: Writer } | null {
  try { return JSON.parse(sessionStorage.getItem(storageKey(key)) ?? 'null') } catch { return null }
}
/** Undefined for no copy, and for a copy of a form that does not sign. */
export const writerOf = (key: string) => readRaw(key)?.keptBy

/** The kept copies whose key starts with `prefix`, by the rest of the key. */
export const keptDrafts = <T>(prefix: string): [string, T][] =>
  Object.keys(sessionStorage).flatMap((name) => {
    const rest = name.slice(storageKey(prefix).length - ownName('').length, name.length - ownName('').length)
    const kept = name === storageKey(prefix + rest) ? readKept<T>(prefix + rest) : undefined
    return rest && kept !== undefined ? [[rest, kept] as [string, T]] : []
  })

/** The kept state itself, without the name of who kept it. */
function readKept<T>(key: string): T | undefined {
  const kept = readRaw(key)
  if (kept) delete kept.keptBy
  return (kept ?? undefined) as T | undefined
}

/** Removes the kept copy only when `done` finds nothing in it that would be lost. */
export function dropKeptDraftIf<T>(key: string, done: (kept: T) => boolean): void {
  const kept = readKept<T>(key)
  if (kept !== undefined && done(kept)) dropKeptDraft(key)
}

/**
 * Form state that survives leaving the page. While it differs from `saved` a copy stays in this tab, and opening the
 * same form again continues from it. `warn` also asks before the whole tab is closed. `writer` signs the copy.
 */
export function useKeptDraft<T>(key: string, saved: T, warn = false, writer?: { readonly current: Writer }) {
  const [draft, setDraft] = useState<T>(() => readKept<T>(key) ?? saved)
  const [restored, setRestored] = useState(() => hasKeptDraft(key))
  const encoded = JSON.stringify(draft)
  const dirty = encoded !== JSON.stringify(saved)
  useEffect(() => {
    if (dirty) sessionStorage.setItem(storageKey(key), writer ? signed(JSON.parse(encoded), writer.current) : encoded)
    else dropKeptDraft(key)
  }, [key, encoded, dirty, writer, writer?.current.edit])
  useEffect(() => {
    if (!dirty || !warn) return
    const ask = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', ask)
    return () => window.removeEventListener('beforeunload', ask)
  }, [dirty, warn])
  const reset = useCallback((next: T) => { setDraft(next); setRestored(false) }, [])
  return { draft, setDraft, dirty, restored: restored && dirty, reset }
}

/** The name at the top of a chat preview; the preview has its own word while it is unknown. */
export const useAccountName = () =>
  useResource('account', (signal) => call<Connection>('/connection', { signal }).then((link) => link.username, () => null)).data
