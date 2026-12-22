/** Which way of a random split works better: the ways side by side for a goal the owner picks. */
import { useEffect, useRef, useState } from 'react'
import { call } from '../../client'
import { messages, plural, useFormat, useLang, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRoute } from '../../lib/router'
import type { Flow, FlowSpec, Tag, VariantComparison, VariantResult, Version } from '../../types'
import { Notice, Select, Skeleton } from '../../ui'
import { useLast } from '../../ui/hooks'
import { firstWords, goalsBehind, splitsOf, type Goal, type Range } from './model'

const M = messages({
  en: {
    title: 'Which way works better', numbered: (n: number) => `Which way works better: split ${n}`,
    hint: 'The flow sends people one of these ways at random. Choose what you want them to do, and compare.', goal: 'What counts as success',
    press: (name: string) => `Tapped “${name}”`, anyPress: 'Tapped any button in the first message', link: (name: string) => `Opened the link “${name}”`, tag: (name: string) => `Got the tag “${name}”`,
    message: (text: string) => `Got to the message “${text}”`, question: (text: string) => `Got to the question “${text}”`, ai: 'Got to the AI answer', finish: 'Got to the end of the flow',
    way: (n: number) => `Way ${n}`, of: (reached: string, people: string, n: number): string => `${reached} of ${people} ${n === 1 ? 'person' : 'people'}`, nobodyHere: 'nobody yet',
    few: (n: number) => `There is too little data yet. The ways can be compared when at least ${n} people have gone each way.`,
    fewGoals: (n: number) => `Too few people have done this yet. The ways can be compared when at least ${n} have.`,
    unclear: 'The difference may still be chance, so it is too early to say which way is better.',
    better: (n: number) => `Way ${n} works better. This is unlikely to be chance.`, best: (n: number) => `Way ${n} works better than the others. This is unlikely to be chance.`,
    nobody: 'Nobody came to this split in these days. People are counted since the program learned to compare the ways; those who came earlier are not included.',
    noGoal: 'The flow had no such goal behind the split then.', earlier: 'Before you changed the flow', version: (date: string) => `Flow of ${date}`,
  },
  ru: {
    title: 'Какой путь работает лучше', numbered: (n: number) => `Какой путь работает лучше: развилка ${n}`,
    hint: 'Сценарий случайно отправляет людей по одному из этих путей. Выберите, чего вы от них ждёте, и сравните.', goal: 'Что считать успехом',
    press: (name: string) => `Нажали «${name}»`, anyPress: 'Нажали любую кнопку в первом сообщении', link: (name: string) => `Открыли ссылку «${name}»`, tag: (name: string) => `Получили тег «${name}»`,
    message: (text: string) => `Дошли до сообщения «${text}»`, question: (text: string) => `Дошли до вопроса «${text}»`, ai: 'Дошли до ответа ИИ', finish: 'Дошли до конца сценария',
    way: (n: number) => `Путь ${n}`, of: (reached: string, people: string, n: number) => `${reached} из ${people} ${plural(n, 'человека', 'человек', 'человек')}`, nobodyHere: 'пока никого',
    few: (n: number) => `Данных пока мало. Сравнивать можно, когда по каждому пути пройдёт хотя бы ${n} ${plural(n, 'человек', 'человека', 'человек')}.`,
    fewGoals: (n: number) => `Пока это сделали слишком мало людей. Сравнивать можно, когда их наберётся хотя бы ${n}.`,
    unclear: 'Разница пока может быть случайной, поэтому сказать, какой путь лучше, ещё нельзя.',
    better: (n: number) => `Путь ${n} работает лучше. Вряд ли это случайность.`, best: (n: number) => `Путь ${n} работает лучше остальных. Вряд ли это случайность.`,
    nobody: 'За эти дни до развилки никто не дошёл. Люди считаются с того дня, когда программа научилась сравнивать пути, и те, кто прошёл раньше, сюда не входят.',
    noGoal: 'Тогда в сценарии после развилки такой цели не было.', earlier: 'До того, как вы изменили сценарий', version: (date: string) => `Сценарий от ${date}`,
  },
})

/** Every split of the published flow; the draft may already be different and has no results. */
export function Variants({ flow, range, period, counted }: { flow: Flow; range: Range; period: string; counted: boolean }) {
  const versions = useResource(flow.active_version ? `versions:${flow.id}` : null,
    (signal) => call<Version[]>(`/flows/${encodeURIComponent(flow.id)}/versions`, { signal })).data
  const spec = versions?.find((version) => version.version === flow.active_version)?.spec
  const splits = spec ? splitsOf(spec) : []
  const tags = useResource(splits.length ? 'tags' : null, (signal) => call<Tag[]>('/tags', { query: { limit: 200 }, signal }).catch(() => [])).data
  if (!spec || !versions || !tags) return null
  return splits.map((id, index) => <Split key={id} id={id} number={splits.length > 1 ? index + 1 : null} flow={flow.id} spec={spec} versions={versions} tags={tags}
    range={range} period={period} counted={counted} />)
}

function Split({ id, number, flow, spec, versions, tags, range, period, counted }:
  { id: string; number: number | null; flow: string; spec: FlowSpec; versions: Version[]; tags: Tag[]; range: Range; period: string; counted: boolean }) {
  const t = useMessages(M)
  const format = useFormat()
  const errorText = useErrorText()
  const box = useRef<HTMLElement>(null)
  const asked = useRoute().query.get('split') === id
  useEffect(() => { if (asked) box.current?.scrollIntoView({ block: 'center' }) }, [asked])
  const goals = goalsBehind(spec, id, counted)
  const [picked, setPicked] = useState('')
  const goal = goals.find((item) => item.id === picked) ?? goals[0]
  const found = useResource(`variants:${flow}:${id}:${period}:${goal.id}`, (signal) => call<VariantComparison>(
    `/flows/${encodeURIComponent(flow)}/variants/${encodeURIComponent(id)}`, { query: { goal: goal.id, from: range.from, to: range.to }, signal }))
  const data = useLast(found.data)
  const name = ({ kind, text }: Goal) => kind === 'finish' ? t.finish : kind === 'anyPress' ? t.anyPress : kind === 'ai' ? t.ai : t[kind](kind === 'tag' ? tags.find((tag) => tag.key === text)?.name ?? text : text)
  const current = data?.results.find((result) => result.current)
  const earlier = data?.results.filter((result) => !result.current) ?? []
  const specOf = (result: VariantResult) => versions.find((version) => version.version === result.versions[result.versions.length - 1])?.spec
  return (
    <section className="panel split" ref={box}>
      <header>
        <div><h3>{number ? t.numbered(number) : t.title}</h3><p>{t.hint}</p></div>
        <label className="field"><span className="field__label">{t.goal}</span>
          <Select value={goal.id} onChange={(event) => setPicked(event.target.value)}>{goals.map((item) => <option key={item.id} value={item.id}>{name(item)}</option>)}</Select></label>
      </header>
      {found.error !== undefined ? <Notice tone="danger">{errorText(found.error)}</Notice> : !data ? <Skeleton height={140} /> : <>
        {current && <Ways result={current} spec={spec} needed={data.needed} />}
        {earlier.length > 0 && (
          <details className="split__earlier"><summary>{t.earlier}</summary>
            {earlier.map((result) => <div key={result.versions[0]}><h4>{t.version(format.date(result.published_at))}</h4><Ways result={result} spec={specOf(result)} needed={data.needed} /></div>)}
          </details>)}
      </>}
    </section>
  )
}

/** The longest bar stands for a round share, so that 3 % and 5 % can be told apart; every bar starts at zero. */
const SCALES = [.05, .1, .25, .5, 1]

function Ways({ result, spec, needed }: { result: VariantResult; spec?: FlowSpec; needed: VariantComparison['needed'] }) {
  const t = useMessages(M)
  const format = useFormat()
  const { lang } = useLang()
  // 4.3 % and 3.5 % must not both read as 4 %
  const share = (value: number) => value.toLocaleString(lang, { style: 'percent', maximumFractionDigits: value < .1 ? 1 : 0 })
  if (!result.people) return <p className="muted">{t.nobody}</p>
  const top = Math.max(...result.variants.map((way) => way.share ?? 0))
  const scale = SCALES.find((value) => value >= top) ?? 1
  const best = result.variants.findIndex((way) => way.share === top) + 1
  const verdict = result.reached === null ? t.noGoal
    : !result.enough ? result.variants.some((way) => way.people < needed.people) ? t.few(needed.people) : t.fewGoals(needed.reached)
      : result.difference === 'unclear' ? t.unclear : result.variants.length === 2 ? t.better(best) : t.best(best)
  return <>
    <ol className="split__ways">
      {result.variants.map((way) => {
        const words = spec && firstWords(spec, way.next)
        return (
          <li key={way.index}>
            <p className="split__name"><b>{t.way(way.index + 1)}</b>{words && <span>{words}</span>}</p>
            <div className="split__bar">{!!way.share && <div style={{ width: `${way.share / scale * 100}%` }} />}</div>
            <p className="split__value"><strong>{way.share === null ? '–' : share(way.share)}</strong>
              <span>{!way.people ? t.nobodyHere : way.reached === null ? null : t.of(format.number(way.reached), format.number(way.people), way.people)}</span></p>
          </li>)
      })}
    </ol>
    <p className="split__verdict" data-likely={result.difference === 'likely' || undefined}>{verdict}</p>
  </>
}
