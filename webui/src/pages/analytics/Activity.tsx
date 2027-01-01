/** Four numbers with the period before for comparison; the chosen one is drawn over time. Used by Home and Analytics. */
import { useState } from 'react'
import { ArrowDownRight, ArrowUpRight } from 'lucide-react'
import { messages, plural, useFormat, useMessages } from '../../i18n'
import { useResource } from '../../lib/data'
import type { Overview, TimePoint } from '../../types'
import { Skeleton } from '../../ui'
import { TimeChart } from '../../ui/Chart'
import { useLast } from '../../ui/hooks'
import { before, daysIn, loadOverview, loadSeries, type Range } from './model'
import './activity.css'

const M = messages({
  en: {
    runs: 'Flows started', delivered: 'Messages delivered', clicks: 'Button taps', new_contacts: 'New contacts',
    compared: (n: number) => `We compare these numbers with ${n === 1 ? 'the day before' : `the ${n} days before`}.`,
    more: (share: string) => `${share} more`, less: (share: string) => `${share} less`, same: 'the same as before', first: 'it was 0 before',
    choose: 'What to show on the chart',
  },
  ru: {
    runs: 'Запуски сценариев', delivered: 'Доставленные сообщения', clicks: 'Нажатия на кнопки', new_contacts: 'Новые контакты',
    compared: (n: number) => `Эти числа мы сравниваем с ${n === 1 ? 'предыдущим днём' : `${n} ${plural(n, 'днём', 'днями', 'днями')} до этого`}.`,
    more: (share: string) => `на ${share} больше`, less: (share: string) => `на ${share} меньше`, same: 'столько же, сколько раньше', first: 'раньше было 0',
    choose: 'Что показать на графике',
  },
})

const COLOR = { runs: 'var(--trigger)', delivered: 'var(--message)', clicks: 'var(--question)', new_contacts: 'var(--action)' } as const
type Metric = keyof typeof COLOR

export function useActivity(range: Range, key: string) {
  const now = useResource(`overview:${key}`, (signal) => loadOverview(range, signal))
  const past = useResource(`past:${key}`, (signal) => loadOverview(before(range), signal))
  const series = useResource(`series:${key}`, async (signal) => {
    const [points, earlier] = await Promise.all([loadSeries(range, signal), loadSeries(before(range), signal)])
    return { points, earlier }
  })
  return {
    overview: now.data, past: past.data, series: series.data, error: now.error ?? past.error ?? series.error,
    reload: () => { now.reload(); past.reload(); series.reload() },
  }
}

/** Says once, for all four numbers, what they are compared with. */
export function Compared({ range }: { range: Range }) {
  return <p className="activity__compared">{useMessages(M).compared(daysIn(range))}</p>
}

const sum = (points: TimePoint[], metric: Metric) => points.reduce((total, point) => total + point[metric], 0)

export function Activity({ overview, past, series, error }: {
  overview?: Overview; past?: Overview; series?: { points: TimePoint[]; earlier: TimePoint[] }; error?: unknown
}) {
  const t = useMessages(M)
  const format = useFormat()
  const [metric, setMetric] = useState<Metric>('runs')
  const shown = useLast(overview)
  const drawn = useLast(series)
  if (!shown) return <div className="activity"><Skeleton height={104} /><div style={{ padding: 20 }}><Skeleton height={250} /></div></div>
  const metrics: { id: Metric; value: number; prior?: number }[] = [
    ...(['runs', 'delivered', 'clicks'] as const).map((id) => ({ id, value: shown[id], prior: past?.[id] })),
    ...(drawn ? [{ id: 'new_contacts' as const, value: sum(drawn.points, 'new_contacts'), prior: sum(drawn.earlier, 'new_contacts') }] : []),
  ]
  const compare = (value: number, prior: number) => {
    if (value === prior) return t.same
    if (!prior) return t.first
    const share = format.percent(Math.abs(value - prior) / prior)
    return value > prior ? t.more(share) : t.less(share)
  }
  return (
    <div className="activity" data-stale={(error === undefined && !(overview && series)) || undefined}>
      <div className="activity__tiles" role="group" aria-label={t.choose} data-count={metrics.length}>
        {metrics.map(({ id, value, prior }) => {
          const Arrow = prior === undefined || prior === value || !prior ? null : value > prior ? ArrowUpRight : ArrowDownRight
          return (
            <button key={id} type="button" className="activity__tile" aria-pressed={metric === id} disabled={!drawn} onClick={() => setMetric(id)}
              style={{ '--series': COLOR[id] } as React.CSSProperties}>
              <span>{t[id]}</span>
              <strong>{format.number(value)}</strong>
              <small data-up={(prior !== undefined && value > prior) || undefined}>{Arrow && <Arrow size={14} aria-hidden />}{prior !== undefined && compare(value, prior)}</small>
            </button>
          )
        })}
      </div>
      <div className="activity__chart">
        {drawn ? <TimeChart label={t[metric]} color={COLOR[metric]} points={drawn.points.map((point) => ({ at: point.at, value: point[metric] }))} />
          : error === undefined && <Skeleton height={250} />}
      </div>
    </div>
  )
}
