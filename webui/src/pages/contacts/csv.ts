/** Reading a contacts table a person made in a spreadsheet and turning it into the exact shape the server imports. */
import { ApiError, postCsv } from '../../client'
import type { Field, Tag } from '../../types'
import { parseValue, type FieldValue } from '../inbox/FieldInput'
import type { ContactTexts } from './texts'

export const HEADER = ['id', 'username', 'first_name', 'email', 'optin', 'tags', 'fields']
const LIMITS = { username: 100, first_name: 120, email: 254 } as const

/** Saved by Excel in Russian Windows a CSV is not UTF-8. */
export function decode(buffer: ArrayBuffer): string {
  try { return new TextDecoder('utf-8', { fatal: true }).decode(buffer) } catch { return new TextDecoder('windows-1251').decode(buffer) }
}

export function parseCsv(text: string): { line: number; cells: string[] }[] {
  const source = text.replace(/^\ufeff/, '')
  const head = source.slice(0, source.search(/[\r\n]|$/)).replace(/"[^"]*"/g, '')
  const separator = [',', ';', '\t'].reduce((best, one) => head.split(one).length > head.split(best).length ? one : best)
  const rows: { line: number; cells: string[] }[] = []
  let cells: string[] = []
  let cell = ''
  let quoted = false
  const endRow = () => {
    cells.push(cell)
    cell = ''
    if (cells.length > 1 || cells[0].trim()) rows.push({ line: 0, cells })
    cells = []
  }
  let row = 1
  let started = 1
  for (let at = 0; at < source.length; at++) {
    const char = source[at]
    if (quoted) {
      if (char !== '"') cell += char
      else if (source[at + 1] === '"') { cell += '"'; at++ } else quoted = false
    } else if (char === '"' && !cell) quoted = true
    else if (char === separator) { cells.push(cell); cell = '' }
    else if (char === '\n' || char === '\r') {
      if (char === '\r' && source[at + 1] === '\n') at++
      const before = rows.length
      endRow()
      if (rows.length > before) rows[before].line = started
      started = ++row
    } else cell += char
  }
  if (quoted) throw new Error('unclosed quote')
  const before = rows.length
  if (cell || cells.length) endRow()
  if (rows.length > before) rows[before].line = started
  return rows
}

const quote = (cell: string) => /[",\r\n]/.test(cell) ? `"${cell.replace(/"/g, '""')}"` : cell
export const toCsv = (rows: string[][]) => rows.map((cells) => cells.map(quote).join(',')).join('\r\n') + '\r\n'

export interface GoodRow { line: number; id: string; profile: [string, string, string]; optin: string; tags: string[]; fields: Record<string, FieldValue> }
export interface RowError { line: number; text: string }
export interface Plan { header: string[]; sample: string[][]; rows: GoodRow[]; errors: RowError[]; skipped: string[]; newTags: string[] }

const NAMES: Record<string, string> = { id: 'id', username: 'username', first_name: 'first_name', 'first name': 'first_name', name: 'first_name', имя: 'first_name', ник: 'username', email: 'email', почта: 'email', optin: 'optin', consent: 'optin', согласие: 'optin', tags: 'tags', теги: 'tags', fields: 'fields' }
const CONSENT: Record<string, string> = { in: 'in', yes: 'in', да: 'in', out: 'out', no: 'out', нет: 'out', unknown: '', '': '' }

/** Checks every row the way the server would, but reports all mistakes at once and in plain words. `tags` of a row hold names until import. */
export function plan(text: string, registry: { tags: Tag[]; fields: Field[] }, t: ContactTexts): Plan | 'no-id' | 'no-rows' {
  const [head, ...body] = parseCsv(text)
  if (!head) return 'no-rows'
  const header = head.cells.map((cell) => cell.trim())
  const columns = header.map((name) => {
    const plain = name.toLowerCase()
    if (Object.hasOwn(NAMES, plain)) return { is: NAMES[plain] }
    const field = registry.fields.find((item) => item.key === name || item.name.trim().toLowerCase() === plain)
    return field ? { is: 'field', field } : { is: 'skip' }
  })
  if (!columns.some((column) => column.is === 'id')) return 'no-id'
  if (!body.length) return 'no-rows'
  const byName = new Map(registry.tags.flatMap((tag) => [[tag.name.trim().toLowerCase(), tag.key], [tag.key.toLowerCase(), tag.key]]))
  const fresh = new Map<string, string>()
  const seen = new Map<string, number>()
  const rows: GoodRow[] = []
  const errors: RowError[] = []

  for (const { line, cells } of body) {
    const row: GoodRow = { line, id: '', profile: ['', '', ''], optin: '', tags: [], fields: {} }
    const wrong: string[] = []
    if (cells.length !== header.length) { errors.push({ line, text: t.eCells }); continue }
    const setField = (field: Field, raw: unknown) => {
      const value = typeof raw === 'string' ? parseValue(field, raw) : typeof raw === 'number' && field.type === 'number' ? raw : typeof raw === 'boolean' && field.type === 'bool' ? raw : undefined
      if (value === undefined || (typeof value === 'string' && value.length > 4096)) wrong.push(t.eField(field.name, String(raw).slice(0, 40)))
      else if (value !== null) row.fields[field.key] = value
    }
    columns.forEach((column, at) => {
      const raw = cells[at]
      const cell = raw.trim()
      if (column.is === 'id') {
        row.id = cell.replace(/^'/, '')
        if (/^\d+([.,]\d+)?e\+?\d+$/i.test(row.id)) wrong.push(t.eRounded)
        else if (!/^\d{1,25}$/.test(row.id)) wrong.push(t.eId)
        else if (seen.has(row.id)) wrong.push(t.eTwice(seen.get(row.id)!))
        else seen.set(row.id, line)
      } else if (column.is === 'username' || column.is === 'first_name' || column.is === 'email') {
        // A leading apostrophe is the export's guard against spreadsheet formulas; the server takes it off.
        const value = column.is === 'username' ? cell.replace(/^'?@/, '') : cell
        // eslint-disable-next-line no-control-regex
        if (value.length > LIMITS[column.is] || /[\u0000-\u001f]/.test(value)) wrong.push(t.eLong(header[at]))
        row.profile[['username', 'first_name', 'email'].indexOf(column.is)] = value
      } else if (column.is === 'optin') {
        const known = CONSENT[cell.toLowerCase()]
        if (known === undefined) wrong.push(t.eOptin(cell.slice(0, 40))); else row.optin = known
      } else if (column.is === 'tags') {
        let names: unknown = cell.split(/[,;|]/)
        if (cell.startsWith('[')) { try { names = JSON.parse(cell) } catch { names = null } }
        if (!Array.isArray(names) || names.some((name) => typeof name !== 'string')) { wrong.push(t.eTags); return }
        for (const name of names.map((item: string) => item.trim()).filter(Boolean)) {
          if (name.length > 120) wrong.push(t.eTagName(name.slice(0, 40)))
          const low = name.toLowerCase()
          if (!byName.has(low) && !fresh.has(low)) fresh.set(low, name)
          if (!row.tags.includes(low)) row.tags.push(low)
        }
      } else if (column.is === 'fields' && cell) {
        let bag: unknown = null
        try { bag = JSON.parse(cell) } catch { /* reported below */ }
        if (bag === null || typeof bag !== 'object' || Array.isArray(bag)) { wrong.push(t.eField(header[at], cell.slice(0, 40))); return }
        for (const [key, value] of Object.entries(bag)) {
          const field = registry.fields.find((item) => item.key === key)
          if (field) setField(field, value); else wrong.push(t.eField(key, String(value).slice(0, 40)))
        }
      } else if (column.field) setField(column.field, raw)
    })
    if (wrong.length) errors.push({ line, text: wrong.join('. ') }); else rows.push(row)
  }
  const used = new Set(rows.flatMap((row) => row.tags))
  return {
    header, rows, errors, sample: body.slice(0, 5).map((row) => header.map((_, at) => row.cells[at] ?? '')),
    skipped: header.filter((name, at) => columns[at].is === 'skip' && name), newTags: [...fresh].filter(([low]) => used.has(low)).map(([, name]) => name),
  }
}

/**
 * Sends the rows in parts, because the server takes at most 1 MB and accepts or refuses a part as a whole. A refused part
 * is halved until the bad row is alone; `budget` keeps a file full of bad rows from turning into thousands of requests.
 */
export async function importRows(rows: GoodRow[], tagKey: (low: string) => string, t: ContactTexts, onProgress: (done: number) => void) {
  const result = { created: 0, updated: 0, stopped: 0, errors: [] as RowError[] }
  const lines = new Map(rows.map((row) => [row, [row.id, ...row.profile, row.optin, JSON.stringify([...new Set(row.tags.map(tagKey))]), JSON.stringify(row.fields)]]))
  const parts: GoodRow[][] = []
  let weight = 0
  for (const row of rows) {
    const size = lines.get(row)!.join().length * 3
    if (!parts.length || parts.at(-1)!.length >= 500 || weight + size > 900_000) { parts.push([]); weight = 0 }
    parts.at(-1)!.push(row)
    weight += size
  }
  let done = 0
  let budget = 200
  while (parts.length) {
    const part = parts.shift()!
    try {
      const answer = await postCsv<{ created: number; updated: number; skipped_consent: string[] }>('/contacts/import', toCsv([HEADER, ...part.map((row) => lines.get(row)!)]))
      result.created += answer.created
      result.updated += answer.updated
      result.stopped += answer.skipped_consent.length
    } catch (error) {
      if (!(error instanceof ApiError) || ![404, 409, 422].includes(error.status)) throw error
      if (part.length > 1 && budget-- > 0) { const half = part.length >> 1; parts.unshift(part.slice(0, half), part.slice(half)); continue }
      const text = /contact not found/.test(error.message) ? t.eDeleted : t.eServer(error.message.replace(/^row \d+: /, ''))
      result.errors.push(...part.map((row) => ({ line: row.line, text })))
    }
    done += part.length
    onProgress(done)
  }
  return result
}

export function download(name: string, text: string) {
  // The mark tells spreadsheets that the file is UTF-8.
  const url = URL.createObjectURL(new Blob(['\ufeff', text], { type: 'text/csv;charset=utf-8' }))
  const link = Object.assign(document.createElement('a'), { href: url, download: name })
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
