import { useState } from 'react'
import { ChartNoAxesColumn, CircleHelp, SquareArrowOutUpRight } from 'lucide-react'
import { call } from '../../client'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { href, useRoute } from '../../lib/router'
import type { Connection, Event, Flow } from '../../types'
import { Button, Empty, Input, Notice, PageHead, Segmented, Skeleton } from '../../ui'
import { useLast } from '../../ui/hooks'
import { Activity, Compared, useActivity } from './Activity'
import { buttonsOf, DAY, flowNumbers, lastDays, linksOf, loadFlowStats, snippet, textOf, type FlowNumbers, type Range } from './model'
import { Variants } from './Variants'
import './analytics.css'

const M = messages({
  en: {
    title: 'Analytics', hint: 'How many people your flows reach and what they do next.', period: 'Period', days: (n: number) => `${n} days`, own: 'Own dates',
    from: 'From', to: 'To', wrongDates: 'The first day is later than the last one.', tooLong: 'Choose a period of up to one year.',
    flows: 'Flows', flow: 'Flow', started: 'Started', reached: 'Got the message', tapped: 'Tapped the button', problems: 'Problems', deleted: 'Deleted flow',
    noFlows: 'No numbers for these days', noFlowsText: 'As soon as someone starts one of your flows, you will see here how far people get.', toFlows: 'Open flows',
    open: 'Open in the builder', people: (n: number): string => n === 1 ? 'person' : 'people',
    didStart: 'started', didGet: 'got the message', didTap: 'tapped the button', didOpen: 'opened the link', ofAll: (share: string) => `${share} of those who started`,
    ai: 'AI answer', each: 'Every message', sent: (n: string) => `Delivered: ${n}`, taps: (n: string) => `tapped: ${n}`, opens: (n: string) => `opened the link: ${n}`, noFlow: 'Nobody started this flow in these days.',
    links: 'This message has no button that answers in the chat. Instagram does not tell anyone how many people opened a link.',
    noButton: 'This message has no button that answers in the chat.',
    count: 'How this is counted', countText: 'Someone who starts a flow twice is counted twice. “Tapped the button” counts buttons that continue the conversation. Instagram does not report taps on links.',
    countLinks: 'Someone who starts a flow twice is counted twice. “Tapped the button” counts buttons that continue the conversation. “Opened the link” counts people who opened at least one link from a button of the flow, and opening it again adds nothing. The percentage next to it is only about people who started the flow in the days you chose, because a link from an older message can be opened later. Links that were sent before the counting was switched on are not included.',
    trouble: 'What did not work',
    expired: (n: number) => n === 1 ? '1 message was too late' : `${n} messages were too late`,
    expiredText: 'More than 24 hours passed since the person last wrote or tapped a button, and Instagram does not allow writing after that. Make the pauses in the flow shorter, or let people answer with a button before a long pause.',
    unconfirmed: (n: number) => n === 1 ? '1 message may not have arrived' : `${n} messages may not have arrived`,
    unconfirmedText: 'The connection broke while sending, and Instagram did not confirm the delivery. The bot does not repeat such messages, so nobody gets them twice. Look at the conversation and write by hand if needed.',
    failed: (n: number) => n === 1 ? 'Instagram refused 1 message' : `Instagram refused ${n} messages`,
    failedText: 'Usually the person closed their messages, deleted the comment or blocked the account. If there are many of these, check the connection in Settings.',
    broken: (n: number) => n === 1 ? 'A flow stopped halfway once' : `Flows stopped halfway ${n} times`,
    brokenText: 'A step could not be done, for example a message became too long after the name was filled in, or steps lead in a circle. Open the flow and run a test.',
    others: (n: number) => n === 1 ? '1 more problem' : `${n} more problems`, othersText: 'The details are in the conversations of these days.',
    last: (when: string) => `Last time ${when}`,
  },
  ru: {
    title: 'Аналитика', hint: 'Сколько людей доходит до ваших сообщений и что они делают дальше.', period: 'Период', days: (n: number) => `${n} ${plural(n, 'день', 'дня', 'дней')}`, own: 'Свои даты',
    from: 'С', to: 'По', wrongDates: 'Первый день позже последнего.', tooLong: 'Выберите период не длиннее года.',
    flows: 'Сценарии', flow: 'Сценарий', started: 'Начали', reached: 'Получили сообщение', tapped: 'Нажали на кнопку', problems: 'Сбои', deleted: 'Удалённый сценарий',
    noFlows: 'За эти дни цифр нет', noFlowsText: 'Как только кто-нибудь запустит ваш сценарий, здесь будет видно, докуда доходят люди.', toFlows: 'Открыть сценарии',
    open: 'Открыть в редакторе', people: (n: number) => plural(n, 'человек', 'человека', 'человек'),
    didStart: 'начали', didGet: 'получили сообщение', didTap: 'нажали на кнопку', didOpen: 'открыли ссылку', ofAll: (share: string) => `${share} от тех, кто начал`,
    ai: 'Ответ ИИ', each: 'Каждое сообщение', sent: (n: string) => `Доставлено: ${n}`, taps: (n: string) => `нажали: ${n}`, opens: (n: string) => `открыли ссылку: ${n}`, noFlow: 'За эти дни сценарий никто не запускал.',
    links: 'В этом сообщении нет кнопки, которая отвечает в чате. Сколько людей открыло ссылку, Instagram никому не сообщает.',
    noButton: 'В этом сообщении нет кнопки, которая отвечает в чате.',
    count: 'Как это считается', countText: 'Если человек запустил сценарий дважды, он посчитан два раза. «Нажали на кнопку» учитывает кнопки, которые продолжают разговор. О переходах по ссылкам Instagram не сообщает.',
    countLinks: 'Если человек запустил сценарий дважды, он посчитан два раза. «Нажали на кнопку» учитывает кнопки, которые продолжают разговор. «Открыли ссылку» показывает, сколько людей открыло хотя бы одну ссылку с кнопки сценария, и повторные открытия это число не увеличивают. Процент рядом считается только по тем, кто начал сценарий в выбранные дни, потому что ссылку из старого сообщения могут открыть и позже. Ссылки, которые бот отправил до включения подсчёта, сюда не входят.',
    trouble: 'Что не получилось',
    expired: (n: number) => `${n} ${plural(n, 'сообщение опоздало', 'сообщения опоздали', 'сообщений опоздали')}`,
    expiredText: 'Человек писал или нажимал на кнопку больше 24 часов назад, а после этого Instagram не разрешает ему писать. Сделайте паузы в сценарии короче или перед долгой паузой дайте человеку нажать на кнопку.',
    unconfirmed: (n: number) => `${n} ${plural(n, 'сообщение могло не дойти', 'сообщения могли не дойти', 'сообщений могли не дойти')}`,
    unconfirmedText: 'Во время отправки пропала связь, и Instagram не подтвердил доставку. Бот такие сообщения не повторяет, чтобы никто не получил их дважды. Загляните в диалог и при необходимости напишите сами.',
    failed: (n: number) => `Instagram не принял ${n} ${plural(n, 'сообщение', 'сообщения', 'сообщений')}`,
    failedText: 'Чаще всего человек закрыл личные сообщения, удалил комментарий или заблокировал аккаунт. Если таких случаев много, проверьте подключение в настройках.',
    broken: (n: number) => `Сценарии остановились на полпути ${n} ${plural(n, 'раз', 'раза', 'раз')}`,
    brokenText: 'Один из шагов не получилось выполнить. Например, сообщение стало слишком длинным, когда в него подставилось имя, или шаги ведут по кругу. Откройте сценарий и запустите проверку.',
    others: (n: number) => `Ещё ${n} ${plural(n, 'сбой', 'сбоя', 'сбоев')}`, othersText: 'Подробности видны в диалогах за эти дни.',
    last: (when: string) => `Последний раз ${when}`,
  },
})

const PRESETS = ['7', '30', '90'] as const
const inputDate = (at: number) => { const d = new Date(at * 1000); return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 10) }
const startOf = (value: string) => new Date(`${value}T00:00:00`).getTime() / 1000
const show = (query: Record<string, string>) => { window.location.hash = `${href('analytics')}?${new URLSearchParams(query)}` }

function useRange() {
  const { query } = useRoute()
  const from = query.get('from')
  const to = query.get('to')
  if (from && to) {
    const start = startOf(from)
    const end = Math.min(startOf(to) + DAY, Date.now() / 1000)
    const problem = !(start < end) ? 'wrongDates' as const : end - start > 370 * DAY ? 'tooLong' as const : null
    return { choice: 'own', from, to, problem, range: { from: start, to: end } }
  }
  const choice = PRESETS.find((days) => days === query.get('days')) ?? '30'
  return { choice, from: '', to: '', problem: null, range: lastDays(Number(choice)) }
}

export default function AnalyticsPage() {
  const t = useMessages(M)
  const { choice, from, to, problem, range } = useRange()
  return (
    <div className="page">
      <PageHead title={t.title} hint={t.hint} />
      <div className="period">
        <Segmented label={t.period} value={choice}
          options={[...PRESETS.map((days) => ({ value: days as string, label: t.days(Number(days)) })), { value: 'own', label: t.own }]}
          onChange={(next) => next === 'own' ? show({ from: inputDate(range.from), to: inputDate(range.to) }) : show({ days: next })} />
        {choice === 'own' && <>
          <label>{t.from}<Input type="date" value={from} max={inputDate(Date.now() / 1000)} onChange={(event) => event.target.value && show({ from: event.target.value, to })} /></label>
          <label>{t.to}<Input type="date" value={to} max={inputDate(Date.now() / 1000)} onChange={(event) => event.target.value && show({ from, to: event.target.value })} /></label>
        </>}
      </div>
      {problem ? <Notice tone="warn">{t[problem]}</Notice> : <Report range={range} id={choice === 'own' ? `${from}:${to}` : choice} />}
    </div>
  )
}

function Report({ range, id }: { range: Range; id: string }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const activity = useActivity(range, id)
  const flows = useResource('flows', (signal) => call<Flow[]>('/flows', { query: { limit: 200 }, signal }))
  const counted = useResource('counted-links', (signal) => call<Connection>('/connection', { signal }).then((link) => link.track_links === true)).data ?? false
  const overview = useLast(activity.overview)
  const failure = activity.error ?? flows.error
  const retry = () => { activity.reload(); flows.reload() }
  const notice = failure !== undefined && <Notice tone="danger" action={<Button size="s" onClick={retry}>{common.retry}</Button>}>{errorText(failure)}</Notice>
  if (notice && !(overview && flows.data)) return notice
  const rows = overview && flows.data && flowNumbers(overview, flows.data)
  return <>
    {notice}
    <Compared range={range} />
    <Activity {...activity} />
    <section className="report">
      <h2>{t.flows}</h2>
      {!rows ? <Skeleton height={260} /> : rows.some((row) => row.started > 0 || row.opened > 0) ? <Flows rows={rows} range={range} id={id} counted={counted} />
        : <div className="panel"><Empty icon={ChartNoAxesColumn} title={t.noFlows} text={t.noFlowsText}><a className="btn btn--secondary" href={href('flows')}>{t.toFlows}</a></Empty></div>}
    </section>
    {!!activity.overview?.errors && <Failures key={id} range={range} total={activity.overview.errors} flows={flows.data ?? []} />}
    <details className="counting"><summary><CircleHelp size={15} aria-hidden />{t.count}</summary><p>{counted ? t.countLinks : t.countText}</p></details>
  </>
}

function Flows({ rows, range, id, counted }: { rows: FlowNumbers[]; range: Range; id: string; counted: boolean }) {
  const t = useMessages(M)
  const format = useFormat()
  const [chosen, setChosen] = useState(useRoute().query.get('flow') ?? rows[0].id)
  const current = rows.find((row) => row.id === chosen) ?? rows[0]
  return <>
    <div className="flows-report">
      <div className="panel table-wrap">
        <table className="table">
          <thead><tr><th>{t.flow}</th><th className="right">{t.started}</th><th className="right">{t.reached}</th><th className="right">{t.tapped}</th><th className="right">{t.problems}</th></tr></thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} data-clickable aria-selected={row === current} onClick={() => setChosen(row.id)}>
                <td><button type="button" className="flows-report__name" aria-pressed={row === current}>{row.flow?.name ?? t.deleted}</button></td>
                <td className="right num">{format.number(row.started)}</td>
                <td className="right num">{format.number(row.reached)}</td>
                <td className="right num">{row.tapped === null ? <span className="faint">–</span> : format.number(row.tapped)}</td>
                <td className="right num">{row.errors ? format.number(row.errors) : <span className="faint">0</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Funnel key={`${current.id}:${id}`} row={current} range={range} period={id} counted={counted} />
    </div>
    {current.flow && <Variants key={current.id} flow={current.flow} range={range} period={id} counted={counted} />}
  </>
}

/** `counted`: opened links are counted from now on; numbers from before a switch-off are shown as well. */
function Funnel({ row, range, period, counted }: { row: FlowNumbers; range: Range; period: string; counted: boolean }) {
  const t = useMessages(M)
  const format = useFormat()
  const visited = row.steps.filter((step) => step.stats.visits > 0)
  const choices = visited.some((step) => buttonsOf(step.node).length > 1)
  // Whatever was opened is shown, also when the link has left the draft or nobody started the flow in these days.
  const showLinks = row.opened > 0 || (counted && visited.some((step) => linksOf(step.node).length > 0))
  const detail = useResource(row.flow && (choices || showLinks) ? `stats:${row.id}:${period}` : null, (signal) => loadFlowStats(row.id, range, signal))
  const opensAt = (id: string) => detail.data?.nodes[id]?.opened ?? 0
  const steps = row.steps.filter((step) => step.stats.visits > 0 || opensAt(step.id) > 0)
  const shareOf = (value: number) => Math.min(1, value / row.started)
  const bars: { text: string; value: number; color: string; share: number | null }[] = [
    ...(!row.started ? [] : [
      { text: t.didStart, value: row.started, color: 'var(--trigger)', share: 1 },
      { text: t.didGet, value: row.reached, color: 'var(--message)', share: shareOf(row.reached) },
      ...(row.tapped === null ? [] : [{ text: t.didTap, value: row.tapped, color: 'var(--question)', share: shareOf(row.tapped) }]),
    ]),
    // Openings of older messages have nothing to do with the people who started in these days: then only the number.
    ...(showLinks ? [{ text: t.didOpen, value: row.opened, color: 'var(--action)',
      share: row.started && (row.openedOfStarted || !row.opened) ? shareOf(row.openedOfStarted) : null }] : []),
  ]
  return (
    <div className="panel funnel">
      <header><h3>{row.flow?.name ?? t.deleted}</h3>
        {row.flow && <a className="btn btn--ghost btn--s" href={href('flows', row.id)}><SquareArrowOutUpRight size={15} aria-hidden />{t.open}</a>}</header>
      {!row.started && <p className="muted">{t.noFlow}</p>}
      {bars.length > 0 && <>
        <ol className="funnel__bars">
          {bars.map(({ text, value, color, share }, index) => (
            <li key={text}>
              <p><strong>{format.number(value)}</strong> {t.people(value)} {text}{index > 0 && share !== null && <span>{t.ofAll(format.percent(share))}</span>}</p>
              {share !== null && <div className="funnel__track"><div style={{ width: `${share * 100}%`, background: color }} /></div>}
            </li>
          ))}
        </ol>
        {row.tapped === null && row.flow && !showLinks && <p className="field__hint">{counted ? t.noButton : t.links}</p>}
        {steps.length > 1 && (
          <details className="funnel__steps">
            <summary>{t.each}</summary>
            <ul>
              {steps.map(({ id, node, stats }) => {
                const buttons = buttonsOf(node)
                const presses = detail.data?.nodes[id]?.buttons
                const pages = showLinks && detail.data ? linksOf(node) : []
                const opens = detail.data?.nodes[id]?.links ?? {}
                return (
                  <li key={id}>
                    <p>{node.type === 'ai_answer' ? t.ai : snippet(textOf(node))}</p>
                    <span>{t.sent(format.number(stats.delivered))}{buttons.length > 0 && <>, {t.taps(format.number(stats.clicks))}</>}{(pages.length > 0 || opensAt(id) > 0) && <>, {t.opens(format.number(opensAt(id)))}</>}</span>
                    {buttons.length > 1 && presses && buttons.map((button) => <span key={button.id}>{button.title}: {format.number(presses[button.id] ?? 0)}</span>)}
                    {pages.length > 1 && pages.map((link) => <span key={link.id}>{link.title}: {format.number(opens[link.id] ?? 0)}</span>)}
                  </li>
                )
              })}
            </ul>
          </details>
        )}
      </>}
    </div>
  )
}

const KINDS = {
  message_expired: ['expired', 'expiredText'], message_unconfirmed: ['unconfirmed', 'unconfirmedText'],
  message_failed: ['failed', 'failedText'], run_failed: ['broken', 'brokenText'],
} as const
type Kind = keyof typeof KINDS
const PAGE = 200

/** The event log is read oldest first, so the period is found by walking pages; ten pages are enough for an overview. */
async function loadFailures({ from, to }: Range, signal: AbortSignal): Promise<Record<Kind, Event[]>> {
  const load = async (type: Kind) => {
    const found: Event[] = []
    let after = 0
    for (let page = 0; page < 10; page++) {
      const events = await call<Event[]>('/events', { query: { type, after, limit: PAGE }, signal })
      found.push(...events.filter((event) => event.at >= from && event.at < to))
      if (events.length < PAGE) break
      after = events[events.length - 1].id
    }
    return [type, found] as const
  }
  return Object.fromEntries(await Promise.all((Object.keys(KINDS) as Kind[]).map(load))) as Record<Kind, Event[]>
}

function Failures({ range, total, flows }: { range: Range; total: number; flows: Flow[] }) {
  const t = useMessages(M)
  const format = useFormat()
  const failures = useResource('failures', (signal) => loadFailures(range, signal))
  const groups = (Object.keys(KINDS) as Kind[]).map((kind) => ({ kind, events: failures.data?.[kind] ?? [] })).filter((group) => group.events.length)
  const rest = total - groups.reduce((count, group) => count + group.events.length, 0)
  return (
    <section className="report">
      <h2>{t.trouble}</h2>
      {failures.loading && !failures.data ? <Skeleton height={90} /> : (
        <ul className="failures">
          {groups.map(({ kind, events }) => {
            const [title, text] = KINDS[kind]
            const names = flows.filter((flow) => events.some((event) => event.flow_id === flow.id))
            return (
              <li key={kind}>
                <h3>{t[title](events.length)}</h3><p>{t[text]}</p>
                <p className="failures__foot"><span>{t.last(format.ago(Math.max(...events.map((event) => event.at))))}</span>
                  {names.map((flow) => <a key={flow.id} href={href('flows', flow.id)}>{flow.name}</a>)}</p>
              </li>
            )
          })}
          {rest > 0 && <li><h3>{t.others(rest)}</h3><p>{t.othersText}</p></li>}
        </ul>
      )}
    </section>
  )
}
