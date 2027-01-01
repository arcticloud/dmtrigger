/**
 * Typed same-origin API client for the dmtrigger control plane (docs/openapi.yaml).
 *
 * Envelopes: success `{ok:true,data}`, error `{ok:false,error:{code,message,details}}`.
 * Validation errors carry `details:[{path,message}]` where `path` is a JSON
 * Pointer. CSV and text endpoints are handled by `getRaw`/`postCsv`.
 * The bearer token lives in sessionStorage: it survives a reload and dies with the tab.
 *
 * Every request URL is normalized under the same-origin `/api/v1/` prefix,
 * redirects are refused (`redirect: 'error'`), and cancellation is normalized
 * to `ApiError` with code `aborted` even when the signal fires during
 * response body consumption.
 */

import { BASE, FLOW_DRAFT } from './lib/base'

export const API_BASE = `${BASE}api/v1`

/** Validation detail row: `path` is a JSON Pointer into the submitted document. */
export interface ErrorDetail {
  path: string
  message: string
}

/** Error envelope payload: `ok:false,error:{code,message,details}`. */
export interface ErrorBody {
  ok: false
  error: {
    code: string
    message: string
    details: ErrorDetail[]
  }
}

/** Typed client failure surfaced to UI code. */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: ErrorDetail[]
  readonly path: string

  constructor(status: number, code: string, message: string, details: ErrorDetail[], path: string) {
    super(message || `Request failed with status ${status}`)
    this.name = 'ApiError'
    this.status = status
    this.code = code || 'unknown'
    this.details = Array.isArray(details) ? details : []
    this.path = path
  }

  /** True when the request was aborted by the caller (fetch abort signal). */
  get aborted(): boolean {
    return this.code === 'aborted'
  }

  override toString(): string {
    const pointer = this.details
      .map((d) => `${d.path || '/'}: ${d.message}`)
      .join('; ')
    const suffix = this.code !== 'unknown' ? ` [${this.code}]` : ''
    return `${this.message}${suffix}${pointer ? ` — ${pointer}` : ''}`
  }
}

/** Network-level failure (server unreachable, DNS, connection dropped mid-body). */
export class NetworkError extends Error {
  readonly path: string
  readonly cause: unknown

  constructor(path: string, cause: unknown) {
    super('Network request failed')
    this.name = 'NetworkError'
    this.path = path
    this.cause = cause
  }
}

/** Raised when a JSON response does not match the documented envelope. */
export class MalformedResponseError extends Error {
  readonly path: string
  readonly body: string

  constructor(path: string, body: string) {
    super('Malformed response from server')
    this.name = 'MalformedResponseError'
    this.path = path
    this.body = body
  }
}

export interface CallOptions {
  /** Query parameters; null/undefined values are skipped. */
  query?: Record<string, string | number | null | undefined>
  /** JSON body; also accepts primitives, arrays and null. */
  body?: unknown
  /** Extra headers (e.g. Idempotency-Key). */
  headers?: Record<string, string>
  /** Abort the request. */
  signal?: AbortSignal
}

/** Options for raw (non-JSON) requests. */
export type RawOptions = Omit<CallOptions, 'body'>

/** Options for the raw CSV import endpoint. */
export type CsvImportOptions = RawOptions

const MAX_RAW_BYTES = 4 * 1024 * 1024

/** Set when somebody signed out. What an unfinished request wrote after that goes too, before anything reads it. */
const LEFT = 'dmtrigger-left'
export function clearWork(): void {
  sessionStorage.clear()
  for (const name of Array.from({ length: localStorage.length }, (_, at) => localStorage.key(at))) {
    if (name?.startsWith(FLOW_DRAFT)) localStorage.removeItem(name)
  }
}
if (sessionStorage.getItem(LEFT) !== null) clearWork()

const TOKEN_KEY = `dmtrigger-key:${BASE}`
/** Panels under one origin used to share this name. Whichever opens first in the tab takes the key; the others ask for theirs. */
const SHARED_KEY = 'dmtrigger-key'
let authToken: string | null = sessionStorage.getItem(TOKEN_KEY)

/** Only a panel calls this: the page of the profile has no key of its own and would lose the one of a panel. */
export function takeSharedKey(): void {
  const shared = sessionStorage.getItem(SHARED_KEY)
  if (shared === null) return
  sessionStorage.removeItem(SHARED_KEY)
  if (authToken === null) setToken(shared)
}

/** Set (or clear with null) the bearer token for subsequent calls in this tab. */
export function setToken(token: string | null): void {
  authToken = token === '' ? null : token
  if (authToken === null) sessionStorage.removeItem(TOKEN_KEY)
  else sessionStorage.setItem(TOKEN_KEY, authToken)
}

/** Leaves the key for another panel of this origin, so that this tab is signed in there too. */
export function leaveKeyAt(address: string, key: string): void {
  const url = new URL(`${address}/`)
  if (url.origin === window.location.origin) sessionStorage.setItem(`dmtrigger-key:${url.pathname}`, key)
}

/** Signing out by hand: the next person at this tab finds no drafts, no unsent messages and nothing in memory.
 *  `closing` is the last request with the old key: the page reloads after it, because a reload would cut it off.
 *  `to` names the page to go to instead of the reload, such as the sign-out of the profile; null means reload. */
export function forgetPerson(closing?: Promise<void>, to?: Promise<string | null>): void {
  authToken = null
  clearWork()
  sessionStorage.setItem(LEFT, '1')
  window.history.replaceState(null, '', `${window.location.pathname}#/`)
  const onward = (address?: string | null) => address ? window.location.replace(address) : window.location.reload()
  if (closing || to) void Promise.allSettled([closing, to]).then(([, named]) => onward(named.status === 'fulfilled' ? named.value : null))
  else onward()
}

/** Current bearer token, if set. */
export function getToken(): string | null {
  return authToken
}

function isAbortError(err: unknown): boolean {
  return (
    err instanceof Error && (err.name === 'AbortError' || err.name === 'TimeoutError')
  )
}

function abortedApiError(path: string): ApiError {
  return new ApiError(0, 'aborted', 'Request aborted', [], path)
}

function payloadTooLargeError(path: string, limit: number): ApiError {
  return new ApiError(0, 'payload_too_large', `Response exceeds ${limit} bytes`, [], path)
}

/**
 * Build the absolute request URL under the same-origin `/api/v1/` prefix.
 * Throws when URL normalization (e.g. `..` segments) escapes that prefix.
 */
function buildUrl(path: string, query?: CallOptions['query']): string {
  const trimmed = path.startsWith('/') ? path : `/${path}`
  const url = new URL(`${API_BASE}${trimmed}`, window.location.origin)
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value === null || value === undefined) continue
      url.searchParams.set(key, String(value))
    }
  }
  if (url.origin !== window.location.origin || !url.pathname.startsWith(`${API_BASE}/`)) {
    throw new ApiError(
      0,
      'invalid_url',
      `Request path escapes the ${API_BASE}/ prefix: ${url.pathname}`,
      [],
      path,
    )
  }
  return url.toString()
}

function buildHeaders(
  opts: { headers?: Record<string, string> },
  hasJsonBody: boolean,
): Headers {
  const headers = new Headers({ Accept: 'application/json' })
  if (hasJsonBody) headers.set('Content-Type', 'application/json')
  if (authToken) headers.set('Authorization', `Bearer ${authToken}`)
  if (opts.headers) {
    for (const [key, value] of Object.entries(opts.headers)) {
      if (value !== undefined) headers.set(key, value)
    }
  }
  return headers
}

interface FetchInit {
  method: string
  headers: Headers
  body?: string
  signal?: AbortSignal
}

/** Shared fetch: no redirects, no credentials, normalized abort/network errors. */
async function performFetch(url: string, init: FetchInit, path: string): Promise<Response> {
  try {
    return await fetch(url, {
      method: init.method,
      headers: init.headers,
      body: init.body,
      signal: init.signal,
      credentials: 'omit',
      referrerPolicy: 'no-referrer',
      redirect: 'error',
    })
  } catch (err) {
    if (isAbortError(err)) throw abortedApiError(path)
    throw new NetworkError(path, err)
  }
}

/** Read the body as text, normalizing abort during body consumption. */
async function readText(response: Response, path: string): Promise<string> {
  try {
    return await response.text()
  } catch (err) {
    if (isAbortError(err)) throw abortedApiError(path)
    throw new NetworkError(path, err)
  }
}

function parseErrorBody(body: unknown): { code: string; message: string; details: ErrorDetail[] } {
  if (
    body !== null &&
    typeof body === 'object' &&
    'error' in body &&
    body.error !== null &&
    typeof body.error === 'object' &&
    !Array.isArray(body.error)
  ) {
    const err = body.error as Record<string, unknown>
    const code = typeof err.code === 'string' ? err.code : 'unknown'
    const message = typeof err.message === 'string' ? err.message : 'Request failed'
    const details = Array.isArray(err.details)
      ? err.details
          .filter(
            (d): d is Record<string, unknown> => d !== null && typeof d === 'object',
          )
          .map((d) => ({
            path: typeof d.path === 'string' ? d.path : '',
            message: typeof d.message === 'string' ? d.message : '',
          }))
      : []
    return { code, message, details }
  }
  return { code: 'unknown', message: 'Request failed', details: [] }
}

/** Build the typed error for a non-2xx response; falls back when the body is not JSON. */
async function errorFromResponse(response: Response, path: string): Promise<ApiError> {
  let text: string | null = null
  try {
    text = await response.text()
  } catch (err) {
    if (isAbortError(err)) throw abortedApiError(path)
    text = null
  }
  let body: unknown = null
  if (text !== null) {
    try {
      body = JSON.parse(text)
    } catch {
      body = null
    }
  }
  const parsed = parseErrorBody(body)
  // A revoked key ends the session everywhere; the sign-in check itself has no session yet.
  if (response.status === 401) window.dispatchEvent(new Event('panel:unauthorized'))
  return new ApiError(response.status, parsed.code, parsed.message, parsed.details, path)
}

function isSuccessEnvelope(body: unknown): body is { ok: true; data: unknown; meta?: unknown } {
  return (
    body !== null &&
    typeof body === 'object' &&
    !Array.isArray(body) &&
    (body as { ok?: unknown }).ok === true &&
    'data' in body
  )
}

/** Read and check the `{ok:true,data,meta?}` JSON envelope. */
async function parseEnvelope(response: Response, path: string): Promise<{ data: unknown; meta?: unknown }> {
  const text = await readText(response, path)
  let body: unknown
  try {
    body = JSON.parse(text) as unknown
  } catch {
    throw new MalformedResponseError(path, text)
  }
  if (!isSuccessEnvelope(body)) {
    throw new MalformedResponseError(path, JSON.stringify(body))
  }
  return body
}

/** Shared request pipeline for JSON-envelope endpoints (call, callPage, request, postCsv). */
async function fetchAnswer(
  path: string,
  query: CallOptions['query'],
  init: FetchInit,
): Promise<{ data: unknown; meta?: unknown }> {
  const url = buildUrl(path, query)
  const response = await performFetch(url, init, path)
  if (!response.ok) {
    throw await errorFromResponse(response, path)
  }
  return parseEnvelope(response, path)
}

async function fetchEnvelope<T>(path: string, query: CallOptions['query'], init: FetchInit): Promise<T> {
  return (await fetchAnswer(path, query, init)).data as T
}

/** Generic JSON call; resolves with `data` from the `{ok:true,data}` envelope. */
export async function call<T>(path: string, options: CallOptions = {}): Promise<T> {
  const hasBody = options.body !== undefined
  return fetchEnvelope<T>(path, options.query, {
    method: hasBody ? 'POST' : 'GET',
    headers: buildHeaders(options, hasBody),
    body: hasBody ? JSON.stringify(options.body) : undefined,
    signal: options.signal,
  })
}

/** One page of a list that also tells how many items there are on all pages. */
export async function callPage<T>(path: string, options: Omit<CallOptions, 'body'> = {}): Promise<{ rows: T[]; total: number }> {
  const { data, meta } = await fetchAnswer(path, options.query, { method: 'GET', headers: buildHeaders(options, false), signal: options.signal })
  const total = (meta as { total?: unknown } | undefined)?.total
  if (!Array.isArray(data) || typeof total !== 'number') throw new MalformedResponseError(path, JSON.stringify(meta))
  return { rows: data as T[], total }
}

/** A list together with what `meta` says about it as a whole. */
export async function callList<T, M>(path: string, options: Omit<CallOptions, 'body'> = {}): Promise<{ rows: T[]; meta: Partial<M> }> {
  const { data, meta } = await fetchAnswer(path, options.query, { method: 'GET', headers: buildHeaders(options, false), signal: options.signal })
  return { rows: data as T[], meta: (meta ?? {}) as Partial<M> }
}

/** Follows the event stream from now on. `onReady` is called once it listens: what happened before that must be loaded. */
export async function readEvents(
  signal: AbortSignal,
  onEvent: (event: { id: number; at: number; type: string; contact_id?: string | null }) => void,
  onReady?: () => void,
): Promise<void> {
  const path = '/events/stream'
  let cursor: string | null = null
  while (!signal.aborted) {
    const headers = buildHeaders({ headers: cursor ? { 'Last-Event-ID': cursor } : undefined }, false)
    headers.set('Accept', 'text/event-stream')
    const response = await performFetch(buildUrl(path), { method: 'GET', headers, signal }, path)
    if (!response.ok) throw await errorFromResponse(response, path)
    const reader = response.body?.pipeThrough(new TextDecoderStream()).getReader()
    if (!reader) return
    let pending = ''
    try {
      while (!signal.aborted) {
        const { value, done } = await reader.read()
        if (done) break
        pending += value
        let end = pending.indexOf('\n\n')
        while (end >= 0) {
          const frame = pending.slice(0, end)
          pending = pending.slice(end + 2)
          const lines = frame.split('\n')
          // The first frame has only an id: the place in the stream to continue from after a break.
          const id = lines.find((line) => line.startsWith('id: '))
          const data = lines.find((line) => line.startsWith('data: '))
          if (id && !data && cursor === null) onReady?.()
          if (id) cursor = id.slice(4)
          if (data) onEvent(JSON.parse(data.slice(6)))
          end = pending.indexOf('\n\n')
        }
      }
    } finally {
      await reader.cancel().catch(() => {})
      reader.releaseLock()
    }
  }
}

/** Typed variant of `call` for mutations: explicit method, same envelope. */
export async function request<T>(
  method: 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  path: string,
  options: CallOptions = {},
): Promise<T> {
  const hasBody = options.body !== undefined
  return fetchEnvelope<T>(path, options.query, {
    method,
    headers: buildHeaders(options, hasBody),
    body: hasBody ? JSON.stringify(options.body) : undefined,
    signal: options.signal,
  })
}

/**
 * Raw text/CSV GET (e.g. `/contacts/export`). Enforces the advertised hard
 * cap (`maxBytes`, default 4 MiB) by streaming `response.body`: the reader
 * is cancelled as soon as a chunk pushes the total past the budget, and
 * UTF-8 is decoded incrementally so multi-byte characters split across
 * chunks survive.
 */
export async function getRaw(
  path: string,
  options: RawOptions & { maxBytes?: number } = {},
): Promise<string> {
  const limit = options.maxBytes ?? MAX_RAW_BYTES
  const url = buildUrl(path, options.query)
  const response = await performFetch(url, {
    method: 'GET',
    headers: buildHeaders(options, false),
    signal: options.signal,
  }, path)
  if (!response.ok) {
    throw await errorFromResponse(response, path)
  }
  const declared = Number(response.headers.get('content-length') ?? Number.NaN)
  if (Number.isFinite(declared) && declared > limit) {
    void response.body?.cancel().catch(() => {})
    throw payloadTooLargeError(path, limit)
  }
  if (response.body) {
    const reader = response.body.getReader()
    const decoder = new TextDecoder('utf-8')
    const chunks: string[] = []
    let received = 0
    try {
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        received += value.byteLength
        if (received > limit) {
          try {
            await reader.cancel()
          } catch {
            // best-effort cancellation of the oversized stream
          }
          throw payloadTooLargeError(path, limit)
        }
        chunks.push(decoder.decode(value, { stream: true }))
      }
      chunks.push(decoder.decode())
      return chunks.join('')
    } catch (err) {
      if (err instanceof ApiError) throw err
      if (isAbortError(err)) throw abortedApiError(path)
      throw new NetworkError(path, err)
    }
  }
  // Fallback for environments without a streaming body.
  let buffer: ArrayBuffer
  try {
    buffer = await response.arrayBuffer()
  } catch (err) {
    if (isAbortError(err)) throw abortedApiError(path)
    throw new NetworkError(path, err)
  }
  if (buffer.byteLength > limit) {
    throw payloadTooLargeError(path, limit)
  }
  return new TextDecoder('utf-8').decode(buffer)
}

/**
 * POST a raw CSV body (e.g. `/contacts/import`), returning the JSON envelope.
 * `body` must already be CSV text; UTF-8 encoded by the browser.
 */
export async function postCsv<T>(
  path: string,
  body: string,
  options: CsvImportOptions = {},
): Promise<T> {
  const headers = buildHeaders(options, false)
  headers.set('Content-Type', 'text/csv')
  return fetchEnvelope<T>(path, options.query, {
    method: 'POST',
    headers,
    body,
    signal: options.signal,
  })
}
