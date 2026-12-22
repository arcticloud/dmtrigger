import { useCallback, useEffect, useRef, useState } from 'react'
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

/** The last defined value: keeps a chart or a number on screen while its replacement loads. */
export function useLast<T>(value: T | undefined): T | undefined {
  const last = useRef(value)
  if (value !== undefined) last.current = value
  return last.current
}

const storageKey = (key: string) => ownName(`draft:${key}`)
export const hasKeptDraft = (key: string) => sessionStorage.getItem(storageKey(key)) !== null
export const dropKeptDraft = (key: string) => sessionStorage.removeItem(storageKey(key))

function readKept<T>(key: string): T | undefined {
  try { return JSON.parse(sessionStorage.getItem(storageKey(key)) ?? 'null') ?? undefined } catch { return undefined }
}

/**
 * Form state that survives leaving the page. While it differs from `saved` a copy stays in this tab, and opening the
 * same form again continues from it. `warn` also asks before the whole tab is closed.
 */
export function useKeptDraft<T>(key: string, saved: T, warn = false) {
  const [draft, setDraft] = useState<T>(() => readKept<T>(key) ?? saved)
  const [restored, setRestored] = useState(() => hasKeptDraft(key))
  const encoded = JSON.stringify(draft)
  const dirty = encoded !== JSON.stringify(saved)
  useEffect(() => {
    if (dirty) sessionStorage.setItem(storageKey(key), encoded)
    else dropKeptDraft(key)
  }, [key, encoded, dirty])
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
