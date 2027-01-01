/** Counts over time, drawn by hand: columns for a month or less, a line for longer periods. One series, one axis. */
import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { Table2 } from 'lucide-react'
import { messages, useFormat, useMessages } from '../i18n'
import { Button } from './index'
import './chart.css'

const M = messages({
  en: { table: 'Show numbers', chart: 'Show chart', day: 'Day', soFar: 'so far today', none: 'Nothing happened in these days', keys: 'Use the arrow keys to read the days' },
  ru: { table: 'Показать числа', chart: 'Показать график', day: 'День', soFar: 'сегодня, день ещё идёт', none: 'В эти дни ничего не происходило', keys: 'Дни можно листать стрелками' },
})

export interface ChartPoint { at: number; value: number }
const HEIGHT = 228
const TOP = 14
const BOTTOM = 28
const COLUMNS_UP_TO = 31
const HALF_A_YEAR = 183 * 86400

/** Clean whole-number ticks from zero to just above the maximum. */
function ticks(max: number): number[] {
  const raw = Math.max(max, 1) / 4
  const power = 10 ** Math.floor(Math.log10(Math.max(raw, 1)))
  const step = Math.max(1, [1, 2, 5, 10].map((n) => n * power).find((n) => n >= raw) ?? power)
  return Array.from({ length: Math.ceil(Math.max(max, 1) / step) + 1 }, (_, i) => i * step)
}

export function TimeChart({ points, label, color }: { points: ChartPoint[]; label: string; color: string }) {
  const t = useMessages(M)
  const format = useFormat()
  const box = useRef<HTMLDivElement>(null)
  const hint = useId()
  const [width, setWidth] = useState(0)
  const [active, setActive] = useState<number | null>(null)
  const [table, setTable] = useState(false)
  useEffect(() => {
    const node = box.current
    if (!node) return
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width))
    observer.observe(node)
    return () => observer.disconnect()
  }, [table])

  const count = points.length
  const max = Math.max(0, ...points.map((point) => point.value))
  const levels = ticks(max)
  const top = levels[levels.length - 1]
  const left = 12 + 8 * format.number(top).length
  const inner = Math.max(0, width - left - 4)
  const slot = count ? inner / count : 0
  const x = (index: number) => left + slot * (index + .5)
  const y = (value: number) => TOP + (HEIGHT - TOP - BOTTOM) * (1 - value / top)
  const columns = count <= COLUMNS_UP_TO
  const bar = Math.min(24, Math.max(3, slot * .62))
  // A year stands under the chart only where the same day could be of two years; the tip and the table always have it.
  const years = count > 0 && points[count - 1].at - points[0].at > HALF_A_YEAR
  const every = Math.max(1, Math.ceil(count / Math.max(1, Math.floor(inner / (years ? 96 : 60)))))
  const isToday = (at: number) => new Date(at * 1000).toDateString() === new Date().toDateString()
  const line = points.map((point, index) => `${index ? 'L' : 'M'}${x(index)} ${y(point.value)}`).join('')

  const point = active === null ? undefined : points[active]
  const track = (event: PointerEvent<SVGSVGElement>) => {
    const at = Math.floor((event.clientX - event.currentTarget.getBoundingClientRect().left - left) / slot)
    setActive(at >= 0 && at < count ? at : null)
  }
  const step = (event: KeyboardEvent) => {
    const to = { ArrowLeft: (active ?? count) - 1, ArrowRight: (active ?? -1) + 1, Home: 0, End: count - 1 }[event.key]
    if (event.key === 'Escape') setActive(null)
    if (to === undefined) return
    event.preventDefault()
    setActive(Math.min(count - 1, Math.max(0, to)))
  }

  return (
    <div className="chart">
      <div className="chart__head">
        <h3><span className="chart__key" style={{ background: color }} aria-hidden />{label}</h3>
        <Button size="s" variant="ghost" icon={Table2} aria-pressed={table} onClick={() => { setTable(!table); setActive(null) }}>{table ? t.chart : t.table}</Button>
      </div>
      {table ? (
        <div className="chart__table">
          <table className="table">
            <thead><tr><th>{t.day}</th><th className="right">{label}</th></tr></thead>
            <tbody>{[...points].reverse().map((item) => <tr key={item.at}><td>{format.date(item.at)}</td><td className="right num">{format.number(item.value)}</td></tr>)}</tbody>
          </table>
        </div>
      ) : (
        <div className="chart__plot" ref={box} style={{ height: HEIGHT }}>
          {width > 0 && (
            <svg width={width} height={HEIGHT} role="application" tabIndex={0} aria-label={label} aria-describedby={hint}
              onPointerMove={track} onPointerDown={track} onPointerLeave={() => setActive(null)} onKeyDown={step} onBlur={() => setActive(null)}>
              {levels.map((level) => (
                <g key={level}>
                  <line x1={left} x2={width} y1={y(level)} y2={y(level)} stroke="var(--line)" />
                  <text x={left - 10} y={y(level) + 4} textAnchor="end">{format.number(level)}</text>
                </g>
              ))}
              {columns ? points.map((item, index) => {
                const height = y(0) - y(item.value)
                const round = Math.min(4, height, bar / 2)
                return item.value > 0 && (
                  <path key={item.at} fill={color} opacity={active === null || active === index ? 1 : .45}
                    d={`M${x(index) - bar / 2} ${y(0)}v${round - height}q0 ${-round} ${round} ${-round}h${bar - 2 * round}q${round} 0 ${round} ${round}V${y(0)}z`} />
                )
              }) : <>
                <path d={`${line}L${x(count - 1)} ${y(0)}L${x(0)} ${y(0)}z`} fill={color} opacity={.1} />
                <path d={line} fill="none" stroke={color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
                {active !== null && point && <>
                  <line x1={x(active)} x2={x(active)} y1={TOP} y2={y(0)} stroke="var(--line-strong)" />
                  <circle cx={x(active)} cy={y(point.value)} r={5} fill={color} stroke="var(--surface)" strokeWidth={2} />
                </>}
              </>}
              {points.map((item, index) => (count - 1 - index) % every === 0 && x(index) - left > 10 && (
                <text key={item.at} x={Math.min(x(index), width - 20)} y={HEIGHT - 8} textAnchor="middle">{years ? format.date(item.at) : format.day(item.at)}</text>
              ))}
            </svg>
          )}
          {max === 0 && <p className="chart__none">{t.none}</p>}
          {active !== null && point && (
            <div className="chart__tip" style={{ left: Math.min(Math.max(x(active), 80), width - 80), top: Math.max(0, y(point.value) - 66) }}>
              <strong className="num">{format.number(point.value)}</strong>
              <span>{format.date(point.at)}{isToday(point.at) && `, ${t.soFar}`}</span>
            </div>
          )}
          <p id={hint} className="sr-only">{t.keys}</p>
          <p className="sr-only" aria-live="polite">{point && `${format.date(point.at)}: ${format.number(point.value)}`}</p>
        </div>
      )}
    </div>
  )
}
