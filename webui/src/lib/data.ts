import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, MalformedResponseError, NetworkError } from '../client'
import { useCommon } from '../i18n'

export interface Resource<T> {
  data: T | undefined
  error: unknown
  loading: boolean
  /** Load again and keep the shown data until the answer arrives. */
  reload: () => void
  /** Replace the data locally after a mutation. */
  setData: (next: T | undefined | ((current: T | undefined) => T | undefined)) => void
}

/** Load on mount and whenever `key` changes; a stale answer is never shown. `null` key means "do not load". */
export function useResource<T>(key: string | null, load: (signal: AbortSignal) => Promise<T>): Resource<T> {
  const [state, setState] = useState<{ key: string | null; data?: T; error?: unknown; loading: boolean }>({ key: null, loading: key !== null })
  const [turn, setTurn] = useState(0)
  const loadRef = useRef(load)
  loadRef.current = load
  useEffect(() => {
    if (key === null) { setState({ key, loading: false }); return }
    const controller = new AbortController()
    setState((current) => current.key === key ? { ...current, loading: true } : { key, loading: true })
    loadRef.current(controller.signal).then(
      (data) => { if (!controller.signal.aborted) setState({ key, data, loading: false }) },
      (error: unknown) => { if (!controller.signal.aborted) setState((current) => ({ key, data: current.data, error, loading: false })) },
    )
    return () => controller.abort()
  }, [key, turn])
  const reload = useCallback(() => setTurn((value) => value + 1), [])
  const setData = useCallback<Resource<T>['setData']>((next) => setState((current) => ({
    ...current, error: undefined,
    data: typeof next === 'function' ? (next as (value: T | undefined) => T | undefined)(current.data) : next,
  })), [])
  const fresh = state.key === key
  return { data: fresh ? state.data : undefined, error: fresh ? state.error : undefined, loading: fresh ? state.loading : key !== null, reload, setData }
}

/** Turns any thrown value into a sentence for the person. */
export function useErrorText(): (error: unknown) => string {
  const t = useCommon()
  return useCallback((error: unknown) => {
    if (error instanceof ApiError) {
      if (error.status === 401) return t.unauthorized
      if (error.status === 403) return t.forbidden
      const first = error.details[0]
      return first ? `${error.message}: ${first.message} (${first.path || '/'})` : error.message
    }
    if (error instanceof NetworkError) return t.offline
    if (error instanceof MalformedResponseError) return t.broken
    return t.unknown
  }, [t])
}

/** Value that settles after typing stops. */
export function useDebounced<T>(value: T, delay = 250): T {
  const [settled, setSettled] = useState(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), delay)
    return () => window.clearTimeout(timer)
  }, [value, delay])
  return settled
}
