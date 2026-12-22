/** Floating panel on the right: the form of the selected step. */
import type { ReactNode } from 'react'
import { CircleAlert, Copy, Trash2, X } from 'lucide-react'
import { useMessages } from '../../i18n'
import type { FlowSpec } from '../../types'
import { Button, IconButton } from '../../ui'
import { AiForm } from './ai'
import type { Problem } from './checks'
import { colorOf, iconOf, KindIcon } from './kinds'
import { BookingForm } from './booking'
import { ActionsForm, ConditionForm, DelayForm, GotoForm, RandomForm } from './logic'
import { MessageForm, QuestionForm } from './message'
import { useRegistry } from './registry'
import { isUnknown, type NewStep, type Slot, type Step } from './spec'
import { M } from './text'

export interface FormProps {
  id: string
  spec: FlowSpec
  /** Can be the first answer to a comment. */
  first: boolean
  /** Just created: put the cursor into the text. */
  fresh: boolean
  /** People go through a published version, so there are numbers to look at. */
  live: boolean
  set: (change: (step: Step) => Step, key?: string) => void
  edit: (change: (spec: FlowSpec) => FlowSpec, key?: string) => void
  /** Lead a connector to a step; `+` creates a new message there. */
  lead: (slot: Slot, target: string) => void
  grow: (slot: Slot, kind: NewStep) => void
}

export function Sheet({ title, icon, onClose, tools, children, problems = [], onFix }: { title: string; icon: ReactNode; onClose: () => void; tools?: ReactNode; children: ReactNode; problems?: Problem[]; onFix?: (problem: Problem) => void }) {
  const t = useMessages(M)
  return (
    <aside className="sheet" aria-label={title}>
      <header className="sheet__head">{icon}<h2>{title}</h2>{tools}<IconButton label={t.close} icon={X} size="s" onClick={onClose} /></header>
      <div className="sheet__body">
        {problems.length > 0 && <ul className="faults">{problems.map((problem, index) => (
          <li key={index}><CircleAlert size={16} aria-hidden /><div><p>{problem.text}</p>
            {problem.fix && onFix && <Button size="s" onClick={() => onFix(problem)}>{problem.fix.label}</Button>}
            {problem.detail && <details><summary>{t.details}</summary><code>{problem.detail}</code></details>}</div></li>))}</ul>}
        <div className="form">{children}</div>
      </div>
    </aside>
  )
}

export function StepSheet({ form, step, problems, onClose, onDuplicate, onRemove, onFix }: { form: FormProps; step: Step; problems: Problem[]; onClose: () => void; onDuplicate: () => void; onRemove: () => void; onFix: (problem: Problem) => void }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  return (
    <Sheet title={describe.kind(step)} icon={<KindIcon icon={iconOf(step)} color={colorOf(step.type)} size={30} />} onClose={onClose} problems={problems} onFix={onFix}
      tools={<>{!isUnknown(step) && step.type !== 'end' && <IconButton label={t.duplicate} icon={Copy} size="s" onClick={onDuplicate} />}<IconButton label={t.remove} icon={Trash2} size="s" onClick={onRemove} /></>}>
      {step.type === 'message' ? <MessageForm {...form} step={step} /> : step.type === 'question' ? <QuestionForm {...form} step={step} /> : step.type === 'ai_answer' ? <AiForm {...form} step={step} /> : step.type === 'booking' ? <BookingForm {...form} step={step} /> : step.type === 'condition' ? <ConditionForm {...form} step={step} />
        : step.type === 'randomizer' ? <RandomForm {...form} step={step} /> : step.type === 'delay' ? <DelayForm {...form} step={step} /> : step.type === 'action' ? <ActionsForm {...form} step={step} /> : step.type === 'goto' ? <GotoForm {...form} step={step} /> : isUnknown(step) ? <p className="muted">{t.unknownHint}</p> : null}
    </Sheet>
  )
}
