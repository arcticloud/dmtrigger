/** Version history and the JSON escape hatch. */
import { useEffect, useState } from 'react'
import { useFormat, useMessages } from '../../i18n'
import type { FlowSpec, Version } from '../../types'
import { Badge, Button, Dialog, Field, Textarea } from '../../ui'
import { stepCount } from './describe'
import { linksOf, sealDraft } from './spec'
import { M } from './text'

/** Enough shape for the editor not to fall over; the server checks the rest. */
export function looksLikeFlow(value: unknown): value is FlowSpec {
  if (!value || typeof value !== 'object') return false
  const { nodes, entry, triggers, name } = value as Partial<FlowSpec>
  if (typeof entry !== 'string' || typeof name !== 'string' || !nodes || typeof nodes !== 'object' || (triggers !== undefined && !Array.isArray(triggers)) || nodes[entry]?.type !== 'start') return false
  try {
    return Object.values(nodes).every((step) => {
      if (step.type === 'message' && !step.blocks.some((block) => (block.type === 'text' && typeof block.text === 'string') || (block.type === 'cards' && Array.isArray(block.cards)))) return false
      if (step.type === 'condition' && !step.branches.every((branch) => typeof branch.when.field === 'string')) return false
      if (step.type === 'question' && (typeof step.text !== 'string' || typeof step.save_to !== 'string')) return false
      if (step.type === 'ai_answer' && typeof (step.instructions ?? '') !== 'string') return false
      if (step.type === 'booking' && Object.entries(step).some(([key, text]) => key.endsWith('_text') && typeof text !== 'string')) return false
      if (step.type === 'action' && !step.actions.every((action) => typeof action.type === 'string')) return false
      return Array.isArray(linksOf(step))
    }) && (triggers ?? []).every((trigger) => typeof trigger.id === 'string' && typeof trigger.type === 'string')
  } catch { return false }
}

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

export function JsonDialog({ open, onClose, spec, onApply }: { open: boolean; onClose: () => void; spec: FlowSpec; onApply: (next: FlowSpec) => void }) {
  const t = useMessages(M)
  const [text, setText] = useState('')
  const [error, setError] = useState<string | null>(null)
  // Only when the dialog opens: later changes of the draft must not wipe the text being edited.
  useEffect(() => { if (open) { setText(JSON.stringify(sealDraft(spec), null, 2)); setError(null) } }, [open]) // eslint-disable-line react-hooks/exhaustive-deps
  const apply = () => {
    try { const next = JSON.parse(text) as unknown; if (looksLikeFlow(next)) onApply(next); else setError(t.badFlow) } catch { setError(t.badJson) }
  }
  return (
    <Dialog open={open} onClose={onClose} title={t.jsonTitle} wide footer={<Button variant="primary" onClick={apply}>{t.apply}</Button>}>
      <p className="muted">{t.jsonText}</p>
      <Field label="JSON" error={error}>{(props) => <Textarea {...props} className="mono" rows={22} spellCheck={false} value={text} onChange={(event) => setText(event.target.value)} />}</Field>
    </Dialog>
  )
}
