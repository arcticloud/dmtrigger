/** Version history and the JSON escape hatch. */
import { useEffect, useState } from 'react'
import { messages, useFormat, useMessages } from '../../i18n'
import type { FlowSpec, Version } from '../../types'
import { Badge, Button, Dialog, Field, Textarea, useFeedback } from '../../ui'
import { stepCount } from './describe'
import { sealDraft } from './spec'
import { M } from './text'

type Raw = Record<string, unknown>
/** A place in the document (a JSON Pointer) and whether the editor can read what is there. */
type Check = [place: string, fine: boolean]
const object = (value: unknown): value is Raw => !!value && typeof value === 'object' && !Array.isArray(value)
const text = (value: unknown) => typeof value === 'string'
const words = (value: unknown) => Array.isArray(value) && value.every(text)
/** For what a reader replaces with a default of its own when it is not there. */
const optional = (value: unknown, good: (value: unknown) => boolean) => value === undefined || value === null || good(value)

/** The form of a condition puts the value into text, which throws for an object with a `toString` of its own. */
const printable = (value: unknown) => { try { String(value); return true } catch { return false } }

/* The walk ends at the first fault, so what comes after a check may rely on it. */
function* each(place: string, list: unknown, inside: (place: string, item: Raw) => Iterable<Check>): Generator<Check> {
  yield [place, Array.isArray(list)]
  for (const [index, item] of (list as unknown[]).entries()) {
    yield [`${place}/${index}`, object(item)]
    yield* inside(`${place}/${index}`, item as Raw)
  }
}
/** Buttons and quick replies. */
const taps = (place: string, list: unknown) => each(place, list, function* (at, { type, title, url, product }) {
  yield [`${at}/title`, text(title)]
  if (type === 'url' && product === undefined) yield [`${at}/url`, text(url)]
})

function* stepChecks(place: string, step: Raw): Generator<Check> {
  switch (step.type) {
    case 'message':
      yield* each(`${place}/blocks`, step.blocks, function* (at, block) {
        if (block.type === 'text') { yield [`${at}/text`, text(block.text)]; yield [`${at}/variants`, optional(block.variants, words)] }
        if (block.type === 'image') yield [`${at}/url`, text(block.url)]
        if (block.type === 'buttons') yield* taps(`${at}/buttons`, block.buttons)
        if (block.type === 'quick_replies') yield* taps(`${at}/replies`, block.replies)
        if (block.type === 'cards') yield* each(`${at}/cards`, block.cards, function* (card, { title, subtitle, image_url, buttons }) {
          yield [`${card}/title`, text(title)]
          yield [`${card}/subtitle`, optional(subtitle, text)]
          yield [`${card}/image_url`, image_url === undefined || text(image_url)]
          if (buttons !== undefined) yield* taps(`${card}/buttons`, buttons)
        })
      })
      // An empty message is unfinished; one with blocks has words or cards.
      yield [`${place}/blocks`, !(step.blocks as Raw[]).length || (step.blocks as Raw[]).some((block) => block.type === 'text' || block.type === 'cards')]
      break
    case 'question':
      yield [`${place}/text`, text(step.text)]
      yield [`${place}/save_to`, text(step.save_to)]
      yield [`${place}/retry_text`, optional(step.retry_text, text)]
      break
    case 'ai_answer': yield [`${place}/instructions`, optional(step.instructions, text)]; break
    case 'booking':
      for (const [key, value] of Object.entries(step)) if (key.endsWith('_text')) yield [`${place}/${key}`, text(value)]
      break
    case 'condition':
      yield* each(`${place}/branches`, step.branches, function* (at, { when }) {
        yield [`${at}/when/field`, object(when) && text(when.field)]
        yield [`${at}/when/op`, text((when as Raw).op)]
        yield [`${at}/when/value`, printable((when as Raw).value)]
      })
      break
    case 'randomizer': yield* each(`${place}/variants`, step.variants, () => []); break
    case 'action':
      yield* each(`${place}/actions`, step.actions, function* (at, action) {
        yield [`${at}/type`, text(action.type)]
        if (action.type === 'notify_admin') yield [`${at}/text`, text(action.text)]
        if (action.type === 'http_request') {
          yield [`${at}/url`, text(action.url)]
          yield [`${at}/response_map`, optional(action.response_map, (map) => object(map) && Object.values(map).every(Array.isArray))]
        }
      })
      break
  }
}

function* flowChecks(nodes: Raw, triggers: unknown[]): Generator<Check> {
  for (const [id, step] of Object.entries(nodes)) {
    yield [`/nodes/${id}`, object(step)]
    yield* stepChecks(`/nodes/${id}`, step as Raw)
  }
  yield* each('/triggers', triggers, function* (at, { id, type, match }) {
    yield [`${at}/id`, text(id)]
    yield [`${at}/type`, text(type)]
    if (!object(match)) return
    for (const key of ['whole_word', 'equals', 'starts_with', 'contains', 'exclude', 'not_contains', 'media_ids', 'ref', 'ad_ids']) yield [`${at}/match/${key}`, optional(match[key], words)]
    for (const key of ['name', 'payload', 'tag', 'field']) yield [`${at}/match/${key}`, optional(match[key], text)]
  })
}

/** Enough shape for the editor not to fall over; the server checks the rest, and keeps drafts that are not finished.
 *  Null: fine. Otherwise the first place that is wrong, or '' for a document that is no flow at all. */
export function flowFault(value: unknown): string | null {
  if (!value || typeof value !== 'object') return ''
  const { nodes, entry, triggers, name } = value as Partial<FlowSpec>
  if (typeof entry !== 'string' || typeof name !== 'string' || !nodes || typeof nodes !== 'object' || (triggers !== undefined && !Array.isArray(triggers)) || nodes[entry]?.type !== 'start') return ''
  for (const [place, fine] of flowChecks(nodes, triggers ?? [])) if (!fine) return place
  return null
}

const FAULT = messages({
  en: { at: (place: string) => `Something is missing or of the wrong kind at ${place}. Fix it and apply again.` },
  ru: { at: (place: string) => `Здесь чего-то не хватает или значение не того вида: ${place}. Исправьте и примените ещё раз.` },
})

export function HistoryDialog({ open, onClose, versions, live, onLook, onRestore, canRestore }: { open: boolean; onClose: () => void; versions: Version[]; live: number | null; onLook: (version: Version) => void; onRestore: (version: Version) => void; canRestore: boolean }) {
  const t = useMessages(M)
  const { dateTime } = useFormat()
  return (
    <Dialog open={open} onClose={onClose} title={t.history}>
      {!versions.length ? <p className="muted">{t.historyEmpty}</p> : <ul className="versions">{[...versions].reverse().map((version) => (
        <li key={version.version}><div><b>{t.version(version.version)}</b>{live === version.version && <Badge tone="ok">{t.liveNow}</Badge>}<p className="faint">{dateTime(version.created_at)}, {t.steps(stepCount(version.spec))}</p></div>
          <Button size="s" variant="ghost" onClick={() => onLook(version)}>{t.preview}</Button>{canRestore && <Button size="s" onClick={() => onRestore(version)}>{t.restore}</Button>}</li>))}</ul>}
    </Dialog>
  )
}

const NEWER = messages({
  en: {
    title: 'Replace the newer draft?', replace: 'Replace it',
    text: 'The draft was changed while this window was open, and the newer one is on the canvas now. '
      + 'If you apply this text, what is new in that draft will be lost.',
  },
  ru: {
    title: 'Заменить новый черновик?', replace: 'Заменить',
    text: 'Пока это окно было открыто, черновик изменился, и на поле уже новая версия. '
      + 'Если применить этот текст, новые изменения из черновика пропадут.',
  },
})
/** Text made from an earlier draft goes in only when the person agrees to replace the newer one. */
export const mayApply = async (opened: number, taken: number, ask: () => Promise<boolean>) => opened === taken || ask()

export function JsonDialog({ open, onClose, spec, taken, onApply }: {
  open: boolean; onClose: () => void; spec: FlowSpec; /** Counts drafts taken from the server. */ taken: number; onApply: (next: FlowSpec) => void
}) {
  const t = useMessages(M)
  const newer = useMessages(NEWER)
  const fault = useMessages(FAULT)
  const { confirm } = useFeedback()
  const [opened, setOpened] = useState(taken)
  const [text, setText] = useState('')
  const [error, setError] = useState<string | null>(null)
  // Only when the dialog opens: later changes of the draft must not wipe the text being edited.
  useEffect(() => { if (open) { setText(JSON.stringify(sealDraft(spec), null, 2)); setError(null); setOpened(taken) } }, [open]) // eslint-disable-line react-hooks/exhaustive-deps
  const apply = async () => {
    let next: unknown
    try { next = JSON.parse(text) } catch { setError(t.badJson); return }
    const place = flowFault(next)
    if (place !== null) { setError(place ? fault.at(place) : t.badFlow); return }
    if (await mayApply(opened, taken, () => confirm({ title: newer.title, text: newer.text, action: newer.replace, danger: true }))) onApply(next as FlowSpec)
  }
  return (
    <Dialog open={open} onClose={onClose} title={t.jsonTitle} wide footer={<Button variant="primary" onClick={() => void apply()}>{t.apply}</Button>}>
      <p className="muted">{t.jsonText}</p>
      <Field label="JSON" error={error}>{(props) => <Textarea {...props} className="mono" rows={22} spellCheck={false} value={text} onChange={(event) => setText(event.target.value)} />}</Field>
    </Dialog>
  )
}
