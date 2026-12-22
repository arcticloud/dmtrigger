import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Send, Trash2 } from 'lucide-react'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { ApiError } from '../../client'
import { useDebounced, useErrorText, useResource } from '../../lib/data'
import { go } from '../../lib/router'
import type { Broadcast } from '../../types'
import { Button, Dialog, IconButton, Input, Notice, Segmented, Skeleton, useFeedback } from '../../ui'
import { useChannel } from '../../lib/channel'
import { dropKeptDraft, useAccountName, useKeptDraft, useLast, usePolling } from '../../ui/hooks'
import { ChatPreview, MessageEditor, messageReady } from '../../ui/Message'
import { AudiencePicker } from './AudiencePicker'
import { BackLink } from './parts'
import { dryRun, loadOne, remove as erase, save, schedule, toForm, toInput, useAudienceText, usePeople, type DryRun, type Registries } from './model'

const M = messages({
  en: {
    name: 'Name of the broadcast', saving: 'Saving…', saved: 'Draft saved', kept: 'Kept in this browser until the message is fixed', notSaved: 'Not saved', remove: 'Delete the draft', review: 'Check and send',
    removeTitle: 'Delete this draft?', removeText: 'The text and the audience will be gone.', removed: 'The draft is deleted',
    who: 'Who gets it', what: 'What they get', when: 'When', now: 'Right away', later: 'On a date', date: 'Date', time: 'Time',
    zone: (zone: string) => `Your local time (${zone}). Who can get the message is decided at that moment.`, past: 'This time has already passed.',
    canGet: (n: number): string => n === 1 ? 'person can get it right now' : 'people can get it right now', agreed: (people: string) => `${people} agreed to messages and match.`,
    tooOld: (n: string) => `${n} of them last wrote more than 24 hours ago, or you are talking to them yourself.`, all: 'All of them wrote recently.',
    rule: 'Instagram allows a message only to people who wrote to you or tapped a button in the last 24 hours. So this number is smaller than all your contacts and changes by the hour.',
    leftOut: (n: string) => `The bot does not write to ${n} of them, because you are talking to them yourself.`, nobodyFree: 'Nobody matches at this moment. The people are chosen again right before the start.',
    preview: 'What the person will see', noCount: 'Could not count the people.',
    checkTitle: 'Send this broadcast?', to: 'To', message: 'Message', at: 'When', rightAway: 'Right away', about: (people: string) => `${people} right now, the number may change by then`,
    send: (people: string) => `Send to ${people}`, plan: 'Schedule', nobody: 'Nobody can get this message right now. Choose other people, or send it when someone has written to you.',
    nobodyLater: 'Nobody could get it at this moment. Those who write to you in the 24 hours before the start will get it.', noUndo: 'A sent message cannot be taken back.',
    sent: 'The broadcast is on its way', planned: 'The broadcast is scheduled',
    unsaved: 'Not saved yet', leave: 'Do not change', store: 'Save changes', changed: 'The changes are saved', countLater: 'The people will be counted when you save the changes.',
  },
  ru: {
    name: 'Название рассылки', saving: 'Сохраняю…', saved: 'Черновик сохранён', kept: 'Хранится в этом браузере, пока в сообщении есть ошибка', notSaved: 'Не сохранилось', remove: 'Удалить черновик', review: 'Проверить и отправить',
    removeTitle: 'Удалить этот черновик?', removeText: 'Текст и выбранные люди пропадут.', removed: 'Черновик удалён',
    who: 'Кому придёт', what: 'Что придёт', when: 'Когда', now: 'Сразу', later: 'В другой день', date: 'Дата', time: 'Время',
    zone: (zone: string) => `Это ваше местное время (${zone}). Кому можно написать, бот определит в момент отправки.`, past: 'Это время уже прошло.',
    canGet: (n: number) => plural(n, 'человек может получить её прямо сейчас', 'человека могут получить её прямо сейчас', 'человек могут получить её прямо сейчас'), agreed: (people: string) => `Согласились на сообщения и подходят: ${people}.`,
    tooOld: (n: string) => `Из них ${n} писали больше 24 часов назад, или вы переписываетесь с ними сами.`, all: 'Все они писали недавно.',
    rule: 'Instagram разрешает писать только тем, кто написал вам или нажал на кнопку за последние 24 часа. Поэтому это число меньше, чем все контакты, и меняется каждый час.',
    leftOut: (n: string) => `Из них ${n} бот пропустит, потому что вы переписываетесь с ними сами.`, nobodyFree: 'Сейчас под условия никто не подходит. Прямо перед отправкой бот выберет людей заново.',
    preview: 'Что увидит человек', noCount: 'Не получилось посчитать людей.',
    checkTitle: 'Отправить рассылку?', to: 'Кому', message: 'Сообщение', at: 'Когда', rightAway: 'Сразу', about: (people: string) => `сейчас это ${people}, к отправке число может измениться`,
    send: (people: string) => `Отправить: ${people}`, plan: 'Запланировать', nobody: 'Сейчас это сообщение никто не может получить. Выберите других людей или отправьте его, когда вам кто-нибудь напишет.',
    nobodyLater: 'Сейчас его никто не смог бы получить. Оно придёт тем, кто напишет вам за сутки до отправки.', noUndo: 'Отправленное сообщение нельзя забрать обратно.',
    sent: 'Рассылка отправляется', planned: 'Рассылка запланирована',
    unsaved: 'Ещё не сохранено', leave: 'Не менять', store: 'Сохранить изменения', changed: 'Изменения сохранены', countLater: 'Людей посчитаем, когда вы сохраните изменения.',
  },
})

const pad = (n: number) => String(n).padStart(2, '0')
const day = (at: Date) => `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`
interface Plan { when: 'now' | 'later'; date: string; time: string }
function firstPlan({ status, scheduled_at }: Broadcast): Plan {
  const at = new Date((scheduled_at ?? 0) * 1000)
  return status === 'draft' ? { when: 'now', date: day(new Date(Date.now() + 86_400_000)), time: '10:00' }
    : { when: 'later', date: day(at), time: `${pad(at.getHours())}:${pad(at.getMinutes())}` }
}

/** A draft saves itself. A broadcast that is already planned changes only when the person presses Save. */
export function Editor({ broadcast, known, onSent }: { broadcast: Broadcast; known: Registries; onSent: (next: Broadcast) => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const format = useFormat()
  const errorText = useErrorText()
  const audienceText = useAudienceText()
  const people = usePeople()
  const { toast, confirm } = useFeedback()
  const { id } = broadcast

  const key = `broadcast:${id}`
  const [stored, setStored] = useState(() => ({ form: toForm(broadcast), input: JSON.stringify(toInput(toForm(broadcast), broadcast.name)) }))
  const planned = broadcast.status !== 'draft'
  const { draft, setDraft, dirty } = useKeptDraft(key, stored.form, planned)
  const [oldPlan] = useState(() => firstPlan(broadcast))
  const { draft: plan, setDraft: setPlan, dirty: moved } = useKeptDraft(`${key}:when`, oldPlan)
  const [state, setState] = useState<'saved' | 'saving' | 'failed'>('saved')
  const [problems, setProblems] = useState(false)
  const [check, setCheck] = useState<DryRun | null>(null)
  const [busy, setBusy] = useState(false)

  // Saves run one after another, so an older text can never overwrite a newer one.
  const queue = useRef<Promise<unknown>>(Promise.resolve())
  const lastSaved = useRef(stored.input)
  const store = (form: typeof draft): Promise<void> => {
    const input = toInput(form, broadcast.name)
    const encoded = JSON.stringify(input)
    if (!input || encoded === lastSaved.current) { setStored({ form, input: encoded }); return Promise.resolve() }
    setState('saving')
    const run = queue.current.catch(() => {}).then(async () => {
      await save(id, input)
      lastSaved.current = encoded
      setStored({ form, input: encoded })
      setState('saved')
    })
    queue.current = run
    return run
  }
  const settled = useDebounced(draft, 600)
  const storeRef = useRef(store)
  storeRef.current = store
  useEffect(() => { if (!planned) storeRef.current(settled).catch(() => setState('failed')) }, [settled, planned])

  const { filters, segment } = JSON.parse(stored.input) ?? {}
  const count = useResource(`count:${id}:${JSON.stringify([segment, filters])}`, (signal) => dryRun(id, signal))
  usePolling(count.reload, 60_000)
  const account = useAccountName()
  const { window_hours } = useChannel()

  const at = plan.when === 'now' ? null : new Date(`${plan.date}T${plan.time}`).getTime() / 1000
  const wrongTime = at !== null && (!planned || moved) && !(at > Date.now() / 1000)
  const recount = planned && JSON.stringify(draft.audience) !== JSON.stringify(stored.form.audience)
  const unstorable = toInput(draft, broadcast.name) === null

  const review = async () => {
    if (!messageReady(draft.message) || wrongTime) { setProblems(true); return }
    setBusy(true)
    try { await store(draft); setCheck(await dryRun(id)) } catch (error) { await failed(error) } finally { setBusy(false) }
  }
  const close = () => { dropKeptDraft(key); dropKeptDraft(`${key}:when`); go('broadcasts', id) }
  const change = async () => {
    const input = toInput(draft, broadcast.name)
    if (!input || !messageReady(draft.message) || wrongTime) { setProblems(true); return }
    setBusy(true)
    try {
      // The time moves first: once it is later, the old text cannot go out in between.
      if (moved && at) await schedule(id, at)
      onSent(await save(id, input))
      toast(t.changed)
      close()
    } catch (error) { await failed(error); setBusy(false) }
  }
  /** A refused change of a planned broadcast usually means that it has just started; its page says so. */
  const failed = async (error: unknown) => {
    if (planned && error instanceof ApiError && error.status === 409) onSent(await loadOne(String(id)))
    else toast(errorText(error), 'danger')
  }
  const send = async () => {
    setBusy(true)
    try {
      const next = await schedule(id, at ?? Date.now() / 1000)
      toast(at ? t.planned : t.sent)
      onSent(next)
      close()
    } catch (error) { await failed(error); setBusy(false) }
  }
  const remove = async () => {
    if (!await confirm({ title: t.removeTitle, text: t.removeText, action: common.delete, danger: true })) return
    try { await erase(id); dropKeptDraft(key); toast(t.removed); go('broadcasts') } catch (error) { toast(errorText(error), 'danger') }
  }

  return (
    <div className="page">
      <BackLink />
      <header className="compose-head">
        <Input className="title-input" aria-label={t.name} maxLength={120} value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} />
        {planned ? <>
          {(dirty || moved) && <span className="compose-head__state">{t.unsaved}</span>}
          <Button variant="ghost" onClick={close}>{t.leave}</Button>
          {at === null ? <Button variant="primary" icon={Send} busy={busy && !check} onClick={() => void review()}>{t.review}</Button>
            : <Button variant="primary" busy={busy} disabled={!dirty && !moved} onClick={() => void change()}>{t.store}</Button>}
        </> : <>
          <span className="compose-head__state" role="status" data-bad={state === 'failed' || undefined}>{unstorable ? t.kept : state === 'saving' ? t.saving : state === 'failed' ? t.notSaved : t.saved}</span>
          <IconButton label={t.remove} icon={Trash2} onClick={() => void remove()} />
          <Button variant="primary" icon={Send} busy={busy && !check} onClick={() => void review()}>{t.review}</Button>
        </>}
      </header>
      <div className="compose">
        <div>
          <Part title={t.who}>
            <AudiencePicker value={draft.audience} known={known} onChange={(audience) => setDraft({ ...draft, audience })} />
            {recount ? <p className="field__hint">{t.countLater}</p> : <Count count={count.data} failed={count.error !== undefined} />}
          </Part>
          <Part title={t.what}><MessageEditor value={draft.message} fields={known.fields} showProblems={problems} onChange={(message) => setDraft({ ...draft, message })} /></Part>
          <Part title={t.when}>
            {broadcast.status !== 'paused' && <Segmented label={t.when} value={plan.when} options={[{ value: 'now', label: t.now }, { value: 'later', label: t.later }]} onChange={(when) => setPlan({ ...plan, when })} />}
            {plan.when === 'later' && <>
              <div className="when">
                <Input type="date" aria-label={t.date} value={plan.date} onChange={(event) => setPlan({ ...plan, date: event.target.value })} />
                <Input type="time" aria-label={t.time} value={plan.time} onChange={(event) => setPlan({ ...plan, time: event.target.value })} />
              </div>
              {wrongTime ? <p className="field__error">{t.past}</p> : <p className="field__hint">{t.zone(Intl.DateTimeFormat().resolvedOptions().timeZone)}</p>}
            </>}
          </Part>
        </div>
        <aside className="compose__side"><h2>{t.preview}</h2><ChatPreview label={t.preview} account={account} fields={known.fields} items={[{ id, message: draft.message }]} /></aside>
      </div>
      <Dialog open={check !== null} onClose={() => setCheck(null)} title={t.checkTitle}
        footer={<><Button variant="ghost" onClick={() => setCheck(null)}>{common.back}</Button>
          <Button variant="primary" icon={Send} busy={busy} disabled={at === null && !check?.eligible} onClick={() => void send()}>{at ? t.plan : t.send(people(check?.eligible ?? 0))}</Button></>}>
        {check && <>
          <dl className="summary">
            <dt>{t.to}</dt><dd>{audienceText(draft.audience, known)}<span>{at ? t.about(people(check.eligible)) : people(check.eligible)}</span></dd>
            <dt>{t.at}</dt><dd>{at ? <>{format.dateTime(at)}<span>{format.ago(at)}</span></> : t.rightAway}</dd>
            <dt>{t.message}</dt><dd><ChatPreview label={t.message} account={account} fields={known.fields} items={[{ id, message: draft.message }]} /></dd>
          </dl>
          {check.eligible === 0 ? <Notice tone="warn">{at ? window_hours ? t.nobodyLater : t.nobodyFree : t.nobody}</Notice> : !at && <p className="field__hint">{t.noUndo}</p>}
        </>}
      </Dialog>
    </div>
  )
}

const Part = ({ title, children }: { title: string; children: ReactNode }) => <section className="part"><h2>{title}</h2><div className="part__body">{children}</div></section>

function Count({ count, failed }: { count?: DryRun; failed: boolean }) {
  const { window_hours } = useChannel()
  const t = useMessages(M)
  const format = useFormat()
  const people = usePeople()
  const shown = useLast(count)
  if (failed && !shown) return <p className="field__error">{t.noCount}</p>
  if (!shown) return <Skeleton height={96} />
  return (
    <div className="count" data-stale={!count || undefined} role="status">
      <p><strong>{format.number(shown.eligible)}</strong> {t.canGet(shown.eligible)}</p>
      <p className="muted">{t.agreed(people(shown.matched))} {shown.excluded > 0 ? (window_hours ? t.tooOld : t.leftOut)(format.number(shown.excluded)) : !!window_hours && shown.matched > 0 && t.all}</p>
      {window_hours && <p className="faint">{t.rule}</p>}
    </div>
  )
}
