/** Form of the step that answers a question from the owner's texts. */
import { useMessages } from '../../i18n'
import { useResource } from '../../lib/data'
import { href } from '../../lib/router'
import { Field, Notice, Textarea } from '../../ui'
import { loadTexts } from '../settings/aimodel'
import { letters, LIMIT } from './checks'
import { Counter, StepSelect } from './message'
import type { FormProps } from './sheet'
import { endsSilently, type StepOf } from './spec'
import { M } from './text'

export function AiForm(form: FormProps & { step: StepOf<'ai_answer'> }) {
  const { step } = form
  const t = useMessages(M)
  const wishes = step.instructions ?? ''
  const texts = useResource('knowledge', loadTexts)
  return <>
    <p>{t.aiAbout}</p>
    {texts.data?.length === 0 && <Notice tone="warn">{t.aiNoTexts}</Notice>}
    <div><a className="btn btn--secondary btn--s" href={href('settings', 'ai')}>{t.aiTexts}</a></div>
    <div>
      <Field label={t.aiTone} hint={t.aiToneHint}>{(props) => <Textarea {...props} rows={4} value={wishes} placeholder={t.aiTonePlaceholder}
        onChange={(event) => { const instructions = event.target.value; form.set((current) => current.type === 'ai_answer' ? { ...current, instructions } : current, 'instructions') }} />}</Field>
      {letters(wishes) > LIMIT.instructions - 200 && <Counter left={LIMIT.instructions - letters(wishes)} />}
    </div>
    <StepSelect label={t.aiAnswered} form={form} value={step.answered ?? ''} onChange={(target) => form.lead('answered', target)} />
    <StepSelect label={t.aiUnsure} form={form} value={step.unsure ?? ''} onChange={(target) => form.lead('unsure', target)} />
    {endsSilently(step, 'unsure') && <p className="field__hint">{t.finished}</p>}
    <StepSelect label={t.aiFailed} form={form} value={step.failed ?? ''} onChange={(target) => form.lead('failed', target)} />
    {endsSilently(step, 'failed') && <p className="field__hint">{t.finished}</p>}
    <p className="field__hint">{t.aiExitsHint}</p>
  </>
}
