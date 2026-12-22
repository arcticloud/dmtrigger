import { Fragment, useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowLeft, ArrowUp, Copy, Ellipsis, Plus, Trash2, UserRoundCheck, UserRoundPlus, Workflow } from 'lucide-react'
import { ApiError, call } from '../../client'
import { messages, plural, useCommon, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { go, href } from '../../lib/router'
import type { Field, Flow, Sequence } from '../../types'
import { Badge, Button, IconButton, Input, Menu, Notice, Select, Switch, useFeedback } from '../../ui'
import { useChannel } from '../../lib/channel'
import { dropKeptDraft, useAccountName, useKeptDraft } from '../../ui/hooks'
import { ChatPreview, emptyMessage, MessageEditor } from '../../ui/Message'
import { blockers, create, DAY, feeders, HOUR, isReady, keyFor, MAX_DELAY, newStep, remove, toForm, toSteps, update, useDuration, type Draft, type StepDraft } from './model'
import { PersonDialog } from './PersonDialog'

const M = messages({
  en: {
    all: 'All sequences', name: 'Name of the sequence', namePlaceholder: 'Name, for example “After the guide”', needName: 'Give the sequence a name.',
    create: 'Create the sequence', created: 'The sequence is ready. Now choose how people get into it.', unsaved: 'Not saved yet', works: 'On', off: 'Off',
    restored: 'These are your unsaved changes from last time.', drop: 'Drop them',
    joins: 'A person joins the sequence', afterJoin: 'after joining', afterPrevious: 'after the previous message', wait: 'Pause', unit: 'Unit', minutes: (n: number): string => n === 1 ? 'minute' : 'minutes', hours: (n: number): string => n === 1 ? 'hour' : 'hours', days: (n: number): string => n === 1 ? 'day' : 'days', tooLong: 'The longest pause is 7 days.', now: '0 means right away.',
    message: (n: number) => `Message ${n}`, up: 'Move up', down: 'Move down', copy: 'Duplicate', remove: 'Delete the message', actions: (n: number) => `Actions for message ${n}`, add: 'Add a message', end: 'The sequence ends here',
    window: 'Instagram delivers this message only if the person wrote to you or tapped a button in the 24 hours before it. If not, the sequence stops for them here. Ask a question earlier, so they have a reason to answer.',
    preview: 'What the person will see', later: (time: string) => `${time} later`, atOnce: 'Right away',
    howTitle: 'How people get here', fromFlow: 'From a flow', usedIn: 'These flows add people:', howFlow: 'Open a flow and add an action that puts people into this sequence.', openFlows: 'Open flows', noFlow: 'No flow brings people here yet.',
    fromContact: 'By hand', howContact: 'Pick a person, see when each message would arrive, and add them.', pick: 'Choose a person', afterCreate: 'You will choose this after you create the sequence.',
    locked: 'Someone is going through this sequence right now, so its messages cannot be changed.', lockedText: 'Save your version as a new sequence and choose it in the flow instead of this one.', saveCopy: 'Save as a new sequence', copyName: (name: string) => `${name} (new)`, copied: 'Saved as a new sequence',
    erase: 'Delete the sequence', eraseTitle: 'Delete this sequence?', eraseText: 'Its messages will be gone. What people have already received stays with them.', erased: 'The sequence is deleted',
    insideTitle: 'Someone is going through this sequence right now', insideText: 'If you delete it, they will not get the remaining messages.', stop: 'Delete anyway',
    usedTitle: 'A published flow uses this sequence, so it cannot be deleted yet.', usedText: 'Open the flow, remove the action with this sequence and publish the flow again:',
  },
  ru: {
    all: 'Все цепочки', name: 'Название цепочки', namePlaceholder: 'Название, например «После гайда»', needName: 'Назовите цепочку.',
    create: 'Создать цепочку', created: 'Цепочка готова. Теперь выберите, как в неё попадают люди.', unsaved: 'Ещё не сохранено', works: 'Работает', off: 'Выключена',
    restored: 'Это ваши несохранённые изменения с прошлого раза.', drop: 'Убрать их',
    joins: 'Человек попадает в цепочку', afterJoin: 'после этого', afterPrevious: 'после прошлого сообщения', wait: 'Пауза', unit: 'Единица', minutes: (n: number) => plural(n, 'минуту', 'минуты', 'минут'), hours: (n: number) => plural(n, 'час', 'часа', 'часов'), days: (n: number) => plural(n, 'день', 'дня', 'дней'), tooLong: 'Самая длинная пауза – 7 дней.', now: '0 значит сразу.',
    message: (n: number) => `Сообщение ${n}`, up: 'Поднять выше', down: 'Опустить ниже', copy: 'Сделать копию', remove: 'Удалить сообщение', actions: (n: number) => `Действия с сообщением ${n}`, add: 'Добавить сообщение', end: 'Здесь цепочка заканчивается',
    window: 'Instagram доставит это сообщение, только если за 24 часа до него человек написал вам или нажал на кнопку. Если нет, цепочка для него здесь остановится. Задайте вопрос раньше, чтобы у человека был повод ответить.',
    preview: 'Что увидит человек', later: (time: string) => `Через ${time}`, atOnce: 'Сразу',
    howTitle: 'Как сюда попадают люди', fromFlow: 'Из сценария', usedIn: 'Людей добавляют эти сценарии:', howFlow: 'Откройте сценарий и добавьте действие, которое отправит человека в эту цепочку.', openFlows: 'Открыть сценарии', noFlow: 'Пока ни один сценарий не ведёт сюда людей.',
    fromContact: 'Вручную', howContact: 'Выберите человека, посмотрите, когда ему придёт каждое сообщение, и добавьте его.', pick: 'Выбрать человека', afterCreate: 'Это можно будет выбрать, когда вы создадите цепочку.',
    locked: 'Сейчас эту цепочку кто-то проходит, поэтому её сообщения нельзя менять.', lockedText: 'Сохраните свой вариант как новую цепочку и выберите её в сценарии вместо этой.', saveCopy: 'Сохранить как новую', copyName: (name: string) => `${name} (новая)`, copied: 'Сохранено как новая цепочка',
    erase: 'Удалить цепочку', eraseTitle: 'Удалить эту цепочку?', eraseText: 'Её сообщения пропадут. То, что люди уже получили, останется у них.', erased: 'Цепочка удалена',
    insideTitle: 'Сейчас эту цепочку кто-то проходит', insideText: 'Если вы её удалите, оставшиеся сообщения этим людям не придут.', stop: 'Всё равно удалить',
    usedTitle: 'Эту цепочку пока нельзя удалить: ею пользуется опубликованный сценарий.', usedText: 'Откройте сценарий, уберите действие с этой цепочкой и опубликуйте его снова:',
  },
})

export const BackLink = () => <a className="back" href={href('sequences')}><ArrowLeft size={16} aria-hidden />{useMessages(M).all}</a>

const UNITS = { minutes: 60, hours: HOUR, days: DAY } as const
type Unit = keyof typeof UNITS
const unitOf = (seconds: number): Unit => seconds && seconds % DAY === 0 ? 'days' : seconds % HOUR === 0 ? 'hours' : 'minutes'

export function Editor({ sequence, flows, onSaved, onToggle }: {
  sequence: Sequence | null; flows?: Flow[]; onSaved?: (next: Sequence) => void; onToggle?: (active: boolean) => Promise<void>
}) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { duration } = useDuration()
  const { toast, confirm } = useFeedback()
  const blank = useRef<Draft>({ name: '', steps: [{ id: 'step-0', delay: 3 * HOUR, message: emptyMessage() }] })
  const saved = sequence ? toForm(sequence) : blank.current
  const key = `sequence:${sequence?.key ?? 'new'}`
  const { draft, setDraft, dirty, restored, reset } = useKeptDraft(key, saved, true)
  const [problems, setProblems] = useState(false)
  const [busy, setBusy] = useState(false)
  const [locked, setLocked] = useState(false)
  const [person, setPerson] = useState(false)
  const [users, setUsers] = useState<ReturnType<typeof blockers>>([])
  const account = useAccountName()
  const { window_hours } = useChannel()
  const fields = useResource('fields', (signal) => call<Field[]>('/fields', { signal })).data

  const setSteps = (steps: StepDraft[]) => setDraft({ ...draft, steps })
  const patch = (index: number, change: Partial<StepDraft>) => setSteps(draft.steps.map((step, at) => at === index ? { ...step, ...change } : step))
  const move = (from: number, to: number) => { const steps = [...draft.steps]; steps.splice(to, 0, ...steps.splice(from, 1)); setSteps(steps) }

  const store = async (asCopy: boolean) => {
    if (!isReady(draft)) {
      setProblems(true)
      window.setTimeout(() => document.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus())
      return
    }
    setBusy(true)
    try {
      if (sequence && !asCopy) {
        const next = await update({ key: sequence.key, name: draft.name.trim(), active: sequence.active !== false, steps: toSteps(draft) })
        reset(toForm(next))
        onSaved?.(next)
        toast(common.saved)
      } else {
        const name = asCopy ? t.copyName(draft.name.trim()).slice(0, 120) : draft.name.trim()
        const next = await create({ key: keyFor(name), name, active: true, steps: toSteps(draft) })
        reset(saved)
        dropKeptDraft(key)
        toast(asCopy ? t.copied : t.created)
        go('sequences', next.key)
      }
      setLocked(false)
      setProblems(false)
    } catch (error) {
      if (error instanceof ApiError && error.code === 'conflict') setLocked(true)
      else toast(errorText(error), 'danger')
    }
    setBusy(false)
  }

  const erase = async (stop = false): Promise<void> => {
    if (!sequence) return
    if (!await confirm(stop ? { title: t.insideTitle, text: t.insideText, action: t.stop, danger: true }
      : { title: t.eraseTitle, text: t.eraseText, action: common.delete, danger: true })) return
    try {
      await remove(sequence.key, stop)
      dropKeptDraft(key)
      toast(t.erased)
      go('sequences')
    } catch (error) {
      if (!stop && error instanceof ApiError && error.code === 'has_people') return erase(true)
      const flows = blockers(error)
      setUsers(flows)
      if (!flows.length) toast(errorText(error), 'danger')
    }
  }

  const sources = sequence && flows ? feeders(flows, sequence.key) : []
  const active = sequence?.active !== false
  let elapsed = 0
  return (
    <div className="page">
      <BackLink />
      <header className="compose-head">
        <Input className="title-input" aria-label={t.name} placeholder={t.namePlaceholder} maxLength={120} autoFocus={!sequence} value={draft.name}
          aria-invalid={problems && !draft.name.trim() ? true : undefined} onChange={(event) => setDraft({ ...draft, name: event.target.value })} />
        {dirty && <span className="compose-head__state">{t.unsaved}</span>}
        {sequence && onToggle && <Switch checked={active} label={active ? t.works : t.off} onChange={(next) => void onToggle(next)} />}
        {sequence && <IconButton label={t.erase} icon={Trash2} onClick={() => void erase()} />}
        <Button variant="primary" busy={busy} disabled={!!sequence && !dirty} onClick={() => void store(false)}>{sequence ? common.save : t.create}</Button>
      </header>
      {problems && !draft.name.trim() && <p className="field__error sequence__alert">{t.needName}</p>}
      {users.length > 0 && <div className="sequence__alert"><Notice tone="warn"><strong>{t.usedTitle}</strong><p>{t.usedText}</p>
        <ul>{users.map((flow) => <li key={flow.id}><a href={href('flows', flow.id)}>{flow.name}</a></li>)}</ul></Notice></div>}
      {locked ? <div className="sequence__alert"><Notice tone="warn" action={<Button size="s" busy={busy} onClick={() => void store(true)}>{t.saveCopy}</Button>}><strong>{t.locked}</strong><p className="muted">{t.lockedText}</p></Notice></div>
        : restored && <div className="sequence__alert"><Notice action={<Button size="s" variant="ghost" onClick={() => reset(saved)}>{t.drop}</Button>}>{t.restored}</Notice></div>}
      <div className="compose">
        <ol className="timeline">
          <li className="timeline__start"><span className="timeline__dot" aria-hidden><UserRoundPlus size={16} /></span><strong>{t.joins}</strong></li>
          {draft.steps.map((step, index) => {
            elapsed += step.delay
            return (
              <Fragment key={step.id}>
                <li className="timeline__pause"><span className="timeline__dot" aria-hidden /><Pause seconds={step.delay} first={index === 0} onChange={(delay) => patch(index, { delay })} /></li>
                <li className="timeline__message">
                  <section className="panel step">
                    <header>
                      <h2>{t.message(index + 1)}</h2>
                      <IconButton size="s" label={t.up} icon={ArrowUp} disabled={index === 0} onClick={() => move(index, index - 1)} />
                      <IconButton size="s" label={t.down} icon={ArrowDown} disabled={index === draft.steps.length - 1} onClick={() => move(index, index + 1)} />
                      <Menu trigger={(props) => <IconButton {...props} size="s" label={t.actions(index + 1)} icon={Ellipsis} />} items={[
                        { label: t.copy, icon: Copy, onSelect: () => setSteps([...draft.steps.slice(0, index + 1), { ...newStep(step.delay), message: step.message }, ...draft.steps.slice(index + 1)]) },
                        ...(draft.steps.length > 1 ? [{ label: t.remove, icon: Trash2, danger: true, onSelect: () => setSteps(draft.steps.filter((_, at) => at !== index)) }] : []),
                      ]} />
                    </header>
                    <MessageEditor value={step.message} fields={fields} rows={3} showProblems={problems} onChange={(message) => patch(index, { message })} />
                    {window_hours && elapsed >= window_hours * HOUR && <Notice tone="warn">{t.window}</Notice>}
                  </section>
                </li>
              </Fragment>
            )
          })}
          <li className="timeline__add"><span className="timeline__dot" aria-hidden /><Button icon={Plus} onClick={() => setSteps([...draft.steps, newStep(draft.steps.length ? DAY : 3 * HOUR)])}>{t.add}</Button><span className="faint">{t.end}</span></li>
        </ol>
        <aside className="compose__side">
          <h2>{t.preview}</h2>
          <ChatPreview label={t.preview} account={account} fields={fields} items={draft.steps.map((step) => ({
            id: step.id, message: step.message, before: step.delay < 30 ? t.atOnce : t.later(duration(step.delay)),
          }))} />
          <section className="sources">
            <h2>{t.howTitle}</h2>
            <h3><Workflow size={16} aria-hidden />{t.fromFlow}</h3>
            {sources.length > 0 ? <><p>{t.usedIn}</p><ul>{sources.map((flow) => <li key={flow.id}><a href={href('flows', flow.id)}>{flow.name}</a></li>)}</ul></>
              : <><p>{t.howFlow}</p>{sequence && <a className="btn btn--secondary btn--s" href={href('flows')}>{t.openFlows}</a>}</>}
            <h3><UserRoundCheck size={16} aria-hidden />{t.fromContact}</h3>
            {sequence ? <><p>{t.howContact}</p><Button size="s" onClick={() => setPerson(true)}>{t.pick}</Button></> : <p>{t.afterCreate}</p>}
          </section>
        </aside>
      </div>
      {sequence && <PersonDialog open={person} onClose={() => setPerson(false)} sequence={sequence} dirty={dirty} />}
    </div>
  )
}

/** What people get and when, for a key that may not change the sequence. */
export function Reader({ sequence, flows }: { sequence: Sequence; flows?: Flow[] }) {
  const t = useMessages(M)
  const { duration } = useDuration()
  const { canAnswer } = useRole()
  const [person, setPerson] = useState(false)
  const account = useAccountName()
  const fields = useResource('fields', (signal) => call<Field[]>('/fields', { signal })).data
  const sources = flows && feeders(flows, sequence.key)
  const active = sequence.active !== false
  return (
    <div className="page">
      <BackLink />
      <header className="compose-head"><h1 className="compose-head__title">{sequence.name}</h1><Badge tone={active ? 'ok' : undefined}>{active ? t.works : t.off}</Badge></header>
      <div className="compose">
        <section className="sources sources--first">
          <h2>{t.howTitle}</h2>
          <h3><Workflow size={16} aria-hidden />{t.fromFlow}</h3>
          {sources && (sources.length ? <><p>{t.usedIn}</p><ul>{sources.map((flow) => <li key={flow.id}><a href={href('flows', flow.id)}>{flow.name}</a></li>)}</ul></> : <p>{t.noFlow}</p>)}
          {canAnswer && <><h3><UserRoundCheck size={16} aria-hidden />{t.fromContact}</h3><p>{t.howContact}</p><Button size="s" onClick={() => setPerson(true)}>{t.pick}</Button></>}
        </section>
        <aside className="compose__side">
          <h2>{t.preview}</h2>
          <ChatPreview label={t.preview} account={account} fields={fields} items={toForm(sequence).steps.map((step) => ({
            id: step.id, message: step.message, before: step.delay < 30 ? t.atOnce : t.later(duration(step.delay)),
          }))} />
        </aside>
      </div>
      {canAnswer && <PersonDialog open={person} onClose={() => setPerson(false)} sequence={sequence} dirty={false} />}
    </div>
  )
}

function Pause({ seconds, first, onChange }: { seconds: number; first: boolean; onChange: (seconds: number) => void }) {
  const t = useMessages(M)
  const [unit, setUnit] = useState<Unit>(() => unitOf(seconds || HOUR))
  const [text, setText] = useState(() => String(seconds / UNITS[unit]))
  const amount = Number(text)
  const tooLong = amount * UNITS[unit] > MAX_DELAY
  // The pause may change from outside: after a save, or when unsaved changes are dropped.
  const typed = useRef(seconds)
  useEffect(() => {
    if (typed.current === seconds) return
    typed.current = seconds
    const next = unitOf(seconds || HOUR)
    setUnit(next)
    setText(String(seconds / UNITS[next]))
  }, [seconds])
  const apply = (value: string, next: Unit) => {
    setText(value)
    setUnit(next)
    const total = Math.round(Number(value) * UNITS[next])
    if (value !== '' && total >= 0 && total <= MAX_DELAY) { typed.current = total; onChange(total) }
  }
  const settle = () => { if (text === '' || tooLong || amount < 0) setText(String(Math.round(seconds / UNITS[unit] * 100) / 100)) }
  return (
    <div className="pause">
      <Input type="number" min={0} step={1} inputMode="numeric" aria-label={t.wait} aria-invalid={tooLong || undefined} value={text} onChange={(event) => apply(event.target.value, unit)} onBlur={settle} />
      <Select aria-label={t.unit} value={unit} onChange={(event) => apply(text, event.target.value as Unit)}>
        {(Object.keys(UNITS) as Unit[]).map((id) => <option key={id} value={id}>{t[id](amount)}</option>)}
      </Select>
      <span className="muted">{first ? t.afterJoin : t.afterPrevious}</span>
      {tooLong ? <span className="field__error">{t.tooLong}</span> : amount === 0 && text !== '' && <span className="field__hint">{t.now}</span>}
    </div>
  )
}
