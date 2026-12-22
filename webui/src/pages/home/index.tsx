import type { ReactNode } from 'react'
import { ArrowRight, Check, MessageCircle, Workflow } from 'lucide-react'
import { call } from '../../client'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { href } from '../../lib/router'
import type { Flow, Run, Thread } from '../../types'
import { Avatar, Button, Notice, PageHead, Skeleton } from '../../ui'
import { usePolling } from '../../ui/hooks'
import { Activity, useActivity } from '../analytics/Activity'
import { flowNumbers, lastDays, type FlowNumbers } from '../analytics/model'
import { loadLink, useTroubles } from '../settings/connection'
import './home.css'

const M = messages({
  en: {
    title: 'Home', works: (ago: string) => `Everything is working. Instagram last sent something ${ago}.`,
    quiet: 'Everything is ready. Instagram has not sent anything yet.', hint: 'What happened in your account and who needs you.',
    settings: 'Open settings', week: 'The last 7 days', allNumbers: 'All numbers',
    waiting: 'Waiting for your answer', allTalks: 'All conversations', nobody: 'Nobody is waiting for you. The bot has answered everyone.',
    left: (time: string) => `${time} left to answer`, closed: 'Instagram no longer lets you answer', hours: (n: number) => `${n} h`, minutes: (n: number) => `${n} min`,
    more: (n: number) => `And ${n} more`, someone: 'Someone', noText: 'Sent something without text',
    best: 'Your flows this week', allFlows: 'All flows', noFlows: 'Nobody has started a flow this week.',
    tapped: (n: number, of: number) => `${n} of ${of} tapped the button`, got: (n: number, of: number) => `${n} of ${of} got the message`, deleted: 'Deleted flow',
    startTitle: 'Three steps to the first answer', startText: 'After that the bot answers comments by itself.',
    connect: 'Connect Instagram', connectText: 'So the bot sees comments and can write to people.', connectDm: 'So the bot sees messages and can answer people.', connectDo: 'Connect',
    publish: 'Publish your first flow', publishText: 'Choose a word. Whoever writes it in a comment gets your message.', publishDo: 'Create a flow',
    test: 'Comment on your own post', testText: 'Write the word from another account. The message should arrive within a minute.', done: 'Done',
  },
  ru: {
    title: 'Главная', works: (ago: string) => `Всё работает. Последнее событие из Instagram пришло ${ago}.`,
    quiet: 'Всё готово. Instagram пока ничего не присылал.', hint: 'Что происходило в аккаунте и кому нужен ваш ответ.',
    settings: 'Открыть настройки', week: 'Последние 7 дней', allNumbers: 'Все цифры',
    waiting: 'Ждут вашего ответа', allTalks: 'Все диалоги', nobody: 'Никто не ждёт. Бот ответил всем.',
    left: (time: string) => `на ответ осталось ${time}`, closed: 'Instagram уже не даёт ответить', hours: (n: number) => `${n} ч`, minutes: (n: number) => `${n} мин`,
    more: (n: number) => `И ещё ${n}`, someone: 'Кто-то', noText: 'Прислал что-то без текста',
    best: 'Ваши сценарии за неделю', allFlows: 'Все сценарии', noFlows: 'На этой неделе сценарии никто не запускал.',
    tapped: (n: number, of: number) => `${n} из ${of} ${plural(n, 'нажал', 'нажали', 'нажали')} на кнопку`,
    got: (n: number, of: number) => `${n} из ${of} ${plural(n, 'получил', 'получили', 'получили')} сообщение`, deleted: 'Удалённый сценарий',
    startTitle: 'Три шага до первого ответа', startText: 'После этого бот сам отвечает на комментарии.',
    connect: 'Подключите Instagram', connectText: 'Тогда бот увидит комментарии и сможет писать людям.', connectDm: 'Тогда бот увидит сообщения и сможет отвечать людям.', connectDo: 'Подключить',
    publish: 'Опубликуйте первый сценарий', publishText: 'Выберите слово. Кто напишет его в комментарии, получит ваше сообщение.', publishDo: 'Создать сценарий',
    test: 'Напишите комментарий под своим постом', testText: 'Напишите это слово с другого аккаунта. Сообщение должно прийти в течение минуты.', done: 'Готово',
  },
})

export default function HomePage() {
  const t = useMessages(M)
  const common = useCommon()
  const format = useFormat()
  const errorText = useErrorText()
  const troublesOf = useTroubles()
  const range = lastDays(7)
  const link = useResource('link', loadLink)
  const activity = useActivity(range, 'week')
  const flows = useResource('flows', (signal) => call<Flow[]>('/flows', { query: { limit: 200 }, signal }))
  const runs = useResource('any-run', (signal) => call<Run[]>('/runs', { query: { limit: 1 }, signal }))
  const waiting = useResource('waiting', (signal) => call<Thread[]>('/inbox/threads', { query: { needs_reply: 'true', limit: 100 }, signal }))
  const reload = () => { link.reload(); activity.reload(); flows.reload(); runs.reload(); waiting.reload() }
  usePolling(reload, 60_000)

  const troubles = link.data ? troublesOf(link.data) : []
  const seen = link.data?.connection.webhook.last_event_at
  const steps = link.data && flows.data && runs.data && [
    link.data.connection.connected, flows.data.some((flow) => flow.status !== 'draft'), runs.data.length > 0,
  ]
  // Only until the first answer: later a lost connection is an alarm, not a lesson for beginners.
  const starting = steps && !steps[2]
  const best = activity.overview && flows.data ? flowNumbers(activity.overview, flows.data).filter((flow) => flow.started > 0).slice(0, 5) : undefined
  const failure = link.error ?? activity.error ?? flows.error ?? runs.error ?? waiting.error

  return (
    <div className="page home">
      <PageHead title={t.title} hint={!link.data || troubles.length || starting ? t.hint : seen ? t.works(format.ago(seen)) : t.quiet} />
      {failure !== undefined && <Notice tone="danger" action={<Button size="s" onClick={reload}>{common.retry}</Button>}>{errorText(failure)}</Notice>}
      {!starting && troubles.map((trouble) => (
        <Notice key={trouble.code} tone={trouble.tone} action={<a className="btn btn--secondary btn--s" href={href('settings')}>{t.settings}</a>}>
          <strong>{trouble.title}</strong><p className="muted">{trouble.text}</p>
        </Notice>
      ))}
      {starting && <Checklist steps={steps} />}

      {!starting && <>
        <Section title={t.week} link={<More to={href('analytics')}>{t.allNumbers}</More>}>
          {(activity.overview || activity.error === undefined) && <Activity {...activity} range={range} />}
        </Section>
        <div className="home__pair">
          <Section title={t.waiting} count={waiting.data?.length} link={<More to={href('inbox')}>{t.allTalks}</More>}>
            <Waiting threads={waiting.data} failed={waiting.error !== undefined} />
          </Section>
          <Section title={t.best} link={<More to={href('flows')}>{t.allFlows}</More>}>
            <Best flows={best} failed={failure !== undefined} />
          </Section>
        </div>
      </>}
    </div>
  )
}

const More = ({ to, children }: { to: string; children: ReactNode }) => <a className="more" href={to}>{children}<ArrowRight size={15} aria-hidden /></a>

function Section({ title, count, link, children }: { title: string; count?: number; link: ReactNode; children: ReactNode }) {
  return <section className="home__section"><header><h2>{title}{!!count && <span className="home__count">{count}</span>}</h2>{link}</header>{children}</section>
}

function Checklist({ steps }: { steps: boolean[] }) {
  const t = useMessages(M)
  const { has_comments } = useChannel()
  const { canEdit, owner } = useRole()
  const next = steps.indexOf(false)
  const items = [
    { title: t.connect, text: has_comments ? t.connectText : t.connectDm, action: t.connectDo, to: owner && href('settings') },
    { title: t.publish, text: t.publishText, action: t.publishDo, to: canEdit && href('flows') },
    { title: t.test, text: t.testText },
  ]
  return (
    <section className="start">
      <h2>{t.startTitle}</h2><p className="muted">{t.startText}</p>
      <ol>
        {items.map((item, index) => (
          <li key={item.title} data-state={steps[index] ? 'done' : index === next ? 'next' : undefined}>
            <span className="start__mark" aria-hidden>{steps[index] ? <Check size={16} /> : index + 1}</span>
            <div><h3>{item.title}{steps[index] && <span className="sr-only"> ({t.done})</span>}</h3><p>{item.text}</p></div>
            {index === next && item.to && <a className="btn btn--primary" href={item.to}>{item.action}</a>}
          </li>
        ))}
      </ol>
    </section>
  )
}

const Rows = () => <div className="home__rows">{[0, 1, 2].map((row) => <div key={row} className="home__row"><Skeleton height={38} /></div>)}</div>

function Waiting({ threads, failed }: { threads?: Thread[]; failed: boolean }) {
  const t = useMessages(M)
  const format = useFormat()
  const { window_hours } = useChannel()
  if (!threads) return failed ? null : <Rows />
  if (!threads.length) return <p className="home__none"><MessageCircle size={18} aria-hidden />{t.nobody}</p>
  const left = (until: number) => {
    const seconds = until - Date.now() / 1000
    return seconds <= 0 ? t.closed : t.left(seconds > 3600 ? t.hours(Math.floor(seconds / 3600)) : t.minutes(Math.ceil(seconds / 60)))
  }
  const isSoon = (until: number) => { const seconds = until - Date.now() / 1000; return seconds > 0 && seconds < 4 * 3600 }
  return (
    <ul className="home__rows">
      {threads.slice(0, 5).map((thread) => {
        const name = thread.contact?.first_name || (thread.contact?.username ? `@${thread.contact.username}` : t.someone)
        const until = thread.window_closes_at
        return (
          <li key={thread.id}>
            <a className="home__row" href={href('inbox', thread.id)}>
              <Avatar name={name} />
              <span className="home__main"><strong className="truncate">{name}</strong><span className="truncate muted">{thread.last_message?.text || t.noText}</span></span>
              <span className="home__side"><span>{thread.last_message && format.ago(thread.last_message.created_at)}</span>
                {window_hours && until != null && <span data-soon={isSoon(until) || undefined}>{left(until)}</span>}</span>
            </a>
          </li>
        )
      })}
      {threads.length > 5 && <li><a className="home__row home__rest" href={href('inbox')}>{t.more(threads.length - 5)}</a></li>}
    </ul>
  )
}

function Best({ flows, failed }: { flows?: FlowNumbers[]; failed: boolean }) {
  const t = useMessages(M)
  const format = useFormat()
  if (!flows) return failed ? null : <Rows />
  if (!flows.length) return <p className="home__none"><Workflow size={18} aria-hidden />{t.noFlows}</p>
  return (
    <ul className="home__rows">
      {flows.map(({ id, flow, started, reached, tapped }) => {
        const good = tapped ?? reached
        const body = <>
          <span className="home__main"><strong className="truncate">{flow?.name ?? t.deleted}</strong>
            <span className="truncate muted">{tapped === null ? t.got(good, started) : t.tapped(good, started)}</span></span>
          <span className="home__share">{format.percent(good / started)}<span className="home__bar" aria-hidden>
            <span style={{ width: `${Math.min(100, good / started * 100)}%`, background: tapped === null ? 'var(--message)' : 'var(--question)' }} /></span></span>
        </>
        return <li key={id}>{flow ? <a className="home__row" href={href('flows', id)}>{body}</a> : <div className="home__row">{body}</div>}</li>
      })}
    </ul>
  )
}
