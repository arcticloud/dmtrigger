/** A deadline for the requests on the way into an account: the recovery screens start only when one of them fails. */
import { NetworkError } from '../client'

export const ANSWER_WITHIN_MS = 15_000

/** No answer came in time. For the person it is a server that does not answer. */
export class NoAnswer extends NetworkError {}

/** Runs one request and gives up after `ms`; what it answers later is ignored. `outer` still cancels it as before. */
export function within<T>(run: (signal: AbortSignal) => Promise<T>, outer?: AbortSignal, ms = ANSWER_WITHIN_MS): Promise<T> {
  const controller = new AbortController()
  const cancel = () => controller.abort()
  outer?.addEventListener('abort', cancel)
  let timer: ReturnType<typeof setTimeout>
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => { reject(new NoAnswer('', 'no answer in time')); controller.abort() }, ms)
  })
  return Promise.race([run(controller.signal), late]).finally(() => {
    clearTimeout(timer)
    outer?.removeEventListener('abort', cancel)
  })
}
