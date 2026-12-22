/** Live news for the whole panel: one event stream, shared by the shell and the open page. */
import { useEffect, useRef, useSyncExternalStore } from 'react'
import { ApiError, readEvents } from '../client'

/** People with something new; `null` means "anything could have changed, load again". */
export type News = Set<string> | null

const listeners = new Set<(news: News) => void>()
const watchers = new Set<() => void>()
let offline = false
let running: AbortController | null = null

const tell = (news: News) => listeners.forEach((listener) => listener(news))
function setOffline(next: boolean) {
  if (offline === next) return
  offline = next
  watchers.forEach((watcher) => watcher())
}

/** Events are gathered for a moment, and a steady flow of them is one refresh in two seconds. */
const FIRST = 400
const APART = 2000

async function listen(signal: AbortSignal) {
  let gathered = new Set<string>()
  let timer = 0
  let told = 0
  signal.addEventListener('abort', () => window.clearTimeout(timer))
  const seen = (event: { type: string; contact_id?: string | null }) => {
    if (!event.contact_id || !/^(message_|run_|button_clicked|contact_send)/.test(event.type)) return
    gathered.add(event.contact_id)
    timer ||= window.setTimeout(() => {
      const batch = gathered
      gathered = new Set()
      timer = 0
      told = Date.now()
      tell(batch)
    }, Math.max(FIRST, told + APART - Date.now()))
  }
  let wait = 1000
  while (!signal.aborted) {
    const since = Date.now()
    let refused = false
    // Whatever happened before the stream was ready is not in it, so everything is loaded once more.
    try { await readEvents(signal, seen, () => { setOffline(false); tell(null) }) } catch (error) { refused = error instanceof ApiError }
    if (signal.aborted) return
    if (Date.now() - since > 60_000) wait = 1000
    // A server that answers but gives no stream (too many tabs) is not a lost connection.
    setOffline(!refused)
    await new Promise((done) => window.setTimeout(done, wait))
    wait = Math.min(wait * 2, 30_000)
    if (refused && !signal.aborted) tell(null)
  }
}

/** Something changed right here in the panel: refresh the lists without waiting for the stream. */
export const announce = () => tell(new Set())

export function useLive(onNews: (news: News) => void): { offline: boolean } {
  const handler = useRef(onNews)
  handler.current = onNews
  useEffect(() => {
    const listener = (news: News) => handler.current(news)
    listeners.add(listener)
    if (!running) { running = new AbortController(); void listen(running.signal) }
    return () => {
      listeners.delete(listener)
      if (!listeners.size) { running?.abort(); running = null; offline = false }
    }
  }, [])
  return { offline: useSyncExternalStore((changed) => { watchers.add(changed); return () => { watchers.delete(changed) } }, () => offline) }
}
