/** Code words without the screen: the list filter, the key of a new word, edits of a spec and what a draft changes. */
import type { ErrorDetail, WordSpec, WordSummary } from '../../types'

export const BUTTON_MAX = 20
export const KEY_PATTERN = /^[a-z0-9][a-z0-9-]{1,31}$/

export const path = (key?: string) => key === undefined ? '/words' : `/words/${encodeURIComponent(key)}`

/* A draft may hold anything under any key, so every read asks what is really there. */
export const text = (value: unknown) => typeof value === 'string' ? value : ''
export const strings = (value: unknown): string[] => Array.isArray(value) ? value.map(text) : []
export interface WordButton { title: string; url: string }
export const buttons = (spec: WordSpec): WordButton[] => (Array.isArray(spec.material_buttons) ? spec.material_buttons : [])
  .map((item) => ({ title: text((item as WordButton | null)?.title), url: text((item as WordButton | null)?.url) }))

/* ---------- list ---------- */

/** As the server compares words: case, the Russian io and punctuation do not matter. */
export const fold = (value: string) => value.normalize('NFC').toLowerCase().replaceAll('\u0451', '\u0435').replace(/[^\p{L}\p{N}\p{Mn}]+/gu, ' ').trim()

export type Filter = 'all' | 'on' | 'off' | 'waiting'
/** A draft that an agent prepared waits for a person to look at it. */
export const matchesFilter = (item: WordSummary, filter: Filter) => filter === 'all'
  || (filter === 'waiting' ? !!item.draft?.agent : item.live && item.active === (filter === 'on'))

export function filterWords(items: WordSummary[], query: string, filter: Filter): WordSummary[] {
  const needle = query.trim().toLowerCase().replaceAll('\u0451', '\u0435')
  return items.filter((item) => matchesFilter(item, filter)
    && [item.key, ...item.words, item.greeting, item.button, ...item.links].some((value) => value.toLowerCase().replaceAll('\u0451', '\u0435').includes(needle)))
    .sort((a, b) => b.updated_at - a.updated_at)
}

/** Host and path, which is what tells two links apart; the middle goes when it is long. */
export function shortLink(url: string, max = 40): string {
  const plain = url.replace(/^https?:\/\/(www\.)?/i, '').replace(/[/?#]+$/, '')
  return plain.length <= max ? plain : `${plain.slice(0, max - 13)}…${plain.slice(-12)}`
}

/* ---------- a new word ---------- */

const LATIN: Record<string, string> = Object.fromEntries(
  'а:a б:b в:v г:g д:d е:e ё:e ж:zh з:z и:i й:y к:k л:l м:m н:n о:o п:p р:r с:s т:t у:u ф:f х:h ц:c ч:ch ш:sh щ:sch ъ: ы:y ь: э:e ю:yu я:ya і:i ї:yi є:e ґ:g'
    .split(' ').map((pair) => pair.split(':')))

export function proposeKey(word: string, taken: ReadonlySet<string>): string {
  const latin = [...word.toLowerCase()].map((char) => LATIN[char] ?? char).join('')
    .normalize('NFD').replace(/\p{Mn}/gu, '').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
  const base = (latin.length < 2 ? `word${latin && `-${latin}`}` : latin).slice(0, 29).replace(/-+$/, '')
  let key = base
  for (let n = 2; taken.has(key); n++) key = `${base}-${n}`
  return key
}

export const ownerOf = (word: string, items: WordSummary[]) => items.find((item) => item.words.some((other) => fold(other) === fold(word)))

/* ---------- the rules ---------- */

export type Profile = 'strict' | 'relaxed'
// The old names of the two profiles. Double quotes: the public export renames this one as it does in texts.py.
const PROFILES = new Map<string, Profile>([["classic", 'strict'], ['strict', 'strict'], ['default', 'relaxed'], ['relaxed', 'relaxed']])

/** The profile as the server reads it (texts.py), null for a name it does not know. */
export const profileOf = (spec: WordSpec): Profile | null =>
  spec.profile === undefined ? 'strict' : PROFILES.get(text(spec.profile).trim().toLowerCase()) ?? null

/** How many boxes a list shows at least and how many it may hold. An unknown profile is held to the strict rules. */
export const variantLimits = (profile: Profile | null) => profile === 'relaxed'
  ? { greetings: { shown: 1, max: 20 }, comment_replies: { shown: 0, max: 15 } }
  : { greetings: { shown: 20, max: 20 }, comment_replies: { shown: 10, max: 15 } }

/* ---------- edits ---------- */

/** Empty boxes that were only shown, and never part of the list, are not written. */
function cut(list: unknown[], was: number): unknown[] {
  let end = list.length
  while (end > was && list[end - 1] === '') end--
  return list.slice(0, end)
}

export function setItem(spec: WordSpec, name: string, at: number, value: string): WordSpec {
  const before = Array.isArray(spec[name]) ? spec[name] as unknown[] : []
  const next = [...before]
  while (next.length <= at) next.push('')
  next[at] = value
  return { ...spec, [name]: cut(next, before.length) }
}

/** Anything else a button holds stays in it. */
export function setButton(spec: WordSpec, at: number, patch: Partial<WordButton>): WordSpec {
  const next: unknown[] = Array.isArray(spec.material_buttons) ? [...spec.material_buttons] : []
  while (next.length <= at) next.push({ title: '', url: '' })
  next[at] = { ...next[at] as object, ...patch }
  return { ...spec, material_buttons: next }
}

/** A pasted list: two empty lines between texts, else one empty line, else one text per line. */
export function splitPasted(value: string): string[] {
  const clean = value.replace(/\r\n?/g, '\n').trim()
  const gap = /\n[ \t]*\n[ \t]*\n/.test(clean) ? /\n(?:[ \t]*\n){2,}/ : /\n[ \t]*\n/.test(clean) ? /\n(?:[ \t]*\n)+/ : /\n/
  return clean.split(gap).map((part) => part.trim()).filter(Boolean)
}

/** The value a JSON pointer of an issue names. */
export const at = (spec: WordSpec, pointer: string): unknown =>
  pointer.split('/').slice(1).reduce<unknown>((value, part) => (value as Record<string, unknown> | undefined)?.[part], spec)

/* ---------- what is typed and what the server holds ---------- */

const byKey = (_: string, value: unknown) => value && typeof value === 'object' && !Array.isArray(value)
  ? Object.fromEntries(Object.entries(value).sort()) : value
/** The same content, in whatever order the keys were written. */
export const sameSpec = (a: unknown, b: unknown) => JSON.stringify(a, byKey) === JSON.stringify(b, byKey)

/** The form after a save: what was typed while the save was on its way stays, on top of what was saved. */
export const afterSave = <T extends { spec: WordSpec }>(sent: WordSpec, current: WordSpec, saved: T): T =>
  sameSpec(sent, current) ? saved : { ...saved, spec: current }

/* ---------- what a draft changes ---------- */

export const FIELDS = ['aliases', 'greetings', 'greeting_button', 'not_subscribed', 'recheck_button', 'material', 'material_buttons', 'comment_replies', 'media_ids', 'profile'] as const

export type Value = string | WordButton
/** `number` counts from 1 in the new list, or in the old one for a removed text. */
export interface Row<T = Value> { number: number; before: T | null; after: T | null }
/** One word or post. `main` marks the first word on both sides when another one became the first. */
export interface Chip { value: string; mark?: 'added' | 'removed'; main?: true }
export interface Change { field: string; list: boolean; rows: Row[]; chips?: { before: Chip[]; after: Chip[] } }

const plain = (value: unknown) => typeof value === 'string' ? value.trim() : JSON.stringify(value)

/** A field as values to compare, the way publishing will store it. */
function values(spec: WordSpec | null, field: string): Value[] {
  if (!spec) return []
  const value = spec[field]
  if (field === 'profile') return [profileOf(spec) ?? plain(value)]
  if (value === undefined || value === null) return []
  if (field === 'material_buttons' && Array.isArray(value)) return buttons(spec).map(({ title, url }) => ({ title: title.trim(), url: url.trim() }))
  return Array.isArray(value) ? value.map(plain) : [plain(value)]
}

/** Words and posts are told apart one by one. Their order does not matter, except that the first word is the main one. */
function members(before: string[], after: string[], ordered: boolean): Change['chips'] | null {
  const [old, now] = [new Set(before), new Set(after)]
  const moved = ordered && old.size > 0 && now.size > 0 && before[0] !== after[0]
  if (!moved && old.size === now.size && before.every((value) => now.has(value))) return null
  const side = (own: Set<string>, other: Set<string>, mark: Chip['mark']) => [...own].map((value, index): Chip =>
    ({ value, ...(other.has(value) ? {} : { mark }), ...(moved && index === 0 ? { main: true } : {}) }))
  return { before: side(old, now, 'removed'), after: side(now, old, 'added') }
}

/** Which texts left, arrived or were rewritten: the longest common run stays, the rest is paired in order. */
export function pairs<T>(before: T[], after: T[]): Row<T>[] {
  // Compared as JSON, so that the two values of a button never run into one.
  const [old, now] = [before, after].map((list) => list.map((item) => JSON.stringify(item)))
  const common = Array.from({ length: before.length + 1 }, () => new Array<number>(after.length + 1).fill(0))
  for (let i = before.length - 1; i >= 0; i--) {
    for (let j = after.length - 1; j >= 0; j--) {
      common[i][j] = old[i] === now[j] ? common[i + 1][j + 1] + 1 : Math.max(common[i + 1][j], common[i][j + 1])
    }
  }
  const rows: Row<T>[] = []
  let gone: number[] = []
  let come: number[] = []
  const flush = () => {
    for (let n = 0; n < Math.max(gone.length, come.length); n++) {
      rows.push({ number: (come[n] ?? gone[n]) + 1, before: n < gone.length ? before[gone[n]] : null, after: n < come.length ? after[come[n]] : null })
    }
    gone = []
    come = []
  }
  for (let i = 0, j = 0; i < before.length || j < after.length;) {
    if (i < before.length && j < after.length && old[i] === now[j]) { flush(); i++; j++ }
    else if (j >= after.length || (i < before.length && common[i + 1][j] >= common[i][j + 1])) gone.push(i++)
    else come.push(j++)
  }
  flush()
  return rows
}

/** Only the changed fields; without a published word every filled field is new. */
export function diffSpecs(before: WordSpec | null, after: WordSpec): Change[] {
  const names = new Set<string>([...FIELDS, ...Object.keys(before ?? {}), ...Object.keys(after)])
  names.delete('key')
  if (!before) names.delete('profile')
  return [...names].flatMap((field): Change[] => {
    const [old, now] = [values(before, field), values(after, field)]
    if (field === 'aliases' || field === 'media_ids') {
      const chips = members(old as string[], now as string[], field === 'aliases')
      return chips ? [{ field, list: false, rows: [], chips }] : []
    }
    const rows = pairs(old, now)
    const list = ['greetings', 'comment_replies', 'material_buttons'].includes(field)
    return rows.length ? [{ field, list, rows }] : []
  })
}

const ADDRESS = /https?:\/\/[^\s<>"'\u00ab\u00bb]+/gi
/** Every address written anywhere in a spec, as the server finds them. */
export function links(spec: WordSpec | null): string[] {
  const found = new Set<string>()
  const walk = (value: unknown, key?: string) => {
    if (typeof value === 'string' && key === 'url') {
      // The address of a button counts as written; punctuation is cut only in prose.
      if (/^https?:\/\//i.test(value.trim())) found.add(value.trim())
    } else if (typeof value === 'string') {
      for (let url of value.match(ADDRESS) ?? []) {
        url = url.replace(/[.,;:!?]+$/, '')
        while (url.endsWith(')') && url.split(')').length > url.split('(').length) url = url.slice(0, -1)
        found.add(url)
      }
    } else if (value && typeof value === 'object') Object.entries(value).forEach(([name, item]) => walk(item, name))
  }
  walk(spec)
  return [...found]
}

export function linkChanges(before: WordSpec | null, after: WordSpec): { added: string[]; removed: string[] } {
  const [old, now] = [links(before), links(after)]
  return { added: now.filter((url) => !old.includes(url)), removed: old.filter((url) => !now.includes(url)) }
}

/* ---------- what the server found ---------- */

export type IssueKind = 'empty' | 'long' | 'braces' | 'noLinks' | 'emoji' | 'period' | 'buttonEmoji' | 'https' | 'twice' | 'fallback'
  | 'aliasCount' | 'aliasEmpty' | 'greetingCount' | 'greetingRange' | 'replyCount' | 'replyRange' | 'buttonCount' | 'digits' | 'samePost'
  | 'taken' | 'repeats' | 'other'
export interface Issue { kind: IssueKind; a: string; b: string }

const RULES: [IssueKind, RegExp][] = [
  ['taken', /alias ['"](.*)['"] already belongs to word ['"](.*)['"]$/],
  ['repeats', /^text repeats word ['"](.*?)['"]: ['"](.*)['"] \(anti-spam rule\)$/],
  ['samePost', /the same post twice$/], ['digits', /^media_ids: /], ['aliasCount', /^aliases: 1-50 strings$/], ['aliasEmpty', /nothing left after normalization$/],
  ['greetingCount', /^greetings: exactly/], ['greetingRange', /^greetings: 1-/], ['replyCount', /^comment_replies: 10-15/], ['replyRange', /^comment_replies: 0-/],
  ['buttonCount', /^material_buttons: /], ['empty', /: (empty|not a string)$/], ['long', /: (\d+) chars > (\d+)$/], ['braces', /placeholder is allowed$/],
  ['noLinks', /links are not allowed here$/], ['emoji', /more than one emoji$/], ['period', /no trailing period$/], ['buttonEmoji', /no emoji on buttons$/],
  ['https', /only https:\/\/ links$/], ['twice', /: duplicate text ['"](.*)['"]$/], ['fallback', /must tell to write ['"](.*)['"] in DM/],
]

/** The server answers in English; the panel says it in the language of the person. */
export function parseIssue({ message }: ErrorDetail): Issue {
  for (const [kind, rule] of RULES) {
    const found = rule.exec(message)
    if (found) return { kind, a: found[1] ?? '', b: found[2] ?? '' }
  }
  return { kind: 'other', a: message, b: '' }
}

/** Paths that have a place of their own in the form; the others are said above it. */
export const inForm = (pointer: string) =>
  /^\/(aliases|greetings|greeting_button|not_subscribed|recheck_button|material|comment_replies|media_ids|texts)(\/\d+)?$/.test(pointer)
  || /^\/material_buttons(\/[0-2](\/(title|url))?)?$/.test(pointer)
