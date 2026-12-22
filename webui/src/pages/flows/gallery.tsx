/** Ready flows as small conversations. */
import { useMemo } from 'react'
import { Plus } from 'lucide-react'
import { useLang, useMessages } from '../../i18n'
import { Rich } from './controls'
import { KindIcon, triggerIcon } from './kinds'
import { useRegistry } from './registry'
import { linksOf, partsOf, type MessageStep } from './spec'
import { templates, type Template } from './templates'
import { M } from './text'

export function Gallery({ onPick, onBlank, busy }: { onPick: (template: Template) => void; onBlank: () => void; busy: string | null }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const list = useMemo(() => templates(lang), [lang])
  return (
    <div className="gallery">
      <button type="button" className="sample sample--blank" disabled={!!busy} data-template="blank" onClick={onBlank}><span className="sample__scene"><Plus size={26} aria-hidden /></span><b>{t.fromScratch}</b><small>{t.fromScratchText}</small></button>
      {list.map((template) => (
        <button key={template.id} type="button" className="sample" disabled={!!busy} aria-busy={busy === template.id || undefined} data-template={template.id} onClick={() => onPick(template)}>
          <Scene template={template} /><b>{template.title}</b><small>{template.text}</small>
        </button>))}
    </div>
  )
}

/** The first lines of the conversation, drawn from the flow itself. */
function Scene({ template }: { template: Template }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const { nodes, triggers } = template.spec
  const trigger = triggers[0]
  const words = describe.triggerChips(trigger)
  const lines: MessageStep[] = []
  let id: string | undefined = 'start'
  for (let guard = 0; id && guard < 8 && lines.length < 2; guard++) {
    const step: typeof nodes[string] | undefined = nodes[id]
    if (!step) break
    if (step.type === 'message' && step.delivery !== 'comment_reply') lines.push(step)
    if (step.type === 'question') lines.push({ type: 'message', blocks: [{ type: 'text', text: step.text }] })
    id = linksOf(step).find((link) => link.target)?.target
  }
  return (
    <span className="sample__scene" aria-hidden>
      <span className="sample__cause"><KindIcon icon={triggerIcon(trigger.type)} color="--trigger" size={22} />{words?.length ? words[0] : describe.trigger(trigger).name}</span>
      {lines.map((line, index) => { const parts = partsOf(line); return <span key={index} className="sample__bubble"><span className="sample__text"><Rich text={parts.text} name={describe.variable} /></span>{parts.buttons.slice(0, 1).map((button) => <i key={button.id}>{button.title}</i>)}</span> })}
      {!lines.length && <span className="sample__bubble">{t.kMessage}</span>}
    </span>
  )
}
