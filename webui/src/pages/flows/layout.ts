/**
 * "Tidy up": columns from left to right, connected cards in line with each other.
 *
 * dagre decides the column and the order inside it. It centres cards on each other though, while our connectors sit at the
 * top or next to a button, so heights are assigned here: every card moves towards the connector that leads to it.
 */
import dagre from '@dagrejs/dagre'
import type { FlowSpec } from '../../types'
import { linksOf, type Point, type Slot } from './spec'

export interface Size { width: number; height: number }
export interface Measure { size: (id: string) => Size; /** Height of a connector inside its card. */ port: (id: string, slot: Slot) => number }
/** Where a line enters a card. */
export const INLET = 24
const COLUMN_GAP = 84
const WIDEST_GAP = 190
const ROW_GAP = 46

interface Cell { id: string; column: number; width: number; height: number; y: number; into: { from: string; port: number }[]; out: { to: string; port: number }[]; ghost: boolean }

export function tidy(spec: FlowSpec, measure: Measure): Map<string, Point> {
  const ids = Object.keys(spec.nodes)
  const edges = ids.flatMap((from) => linksOf(spec.nodes[from]).flatMap(({ slot, target }) =>
    target && spec.nodes[target] && target !== from ? [{ from, to: target, port: measure.port(from, slot) }] : []))

  // Pass 1: columns.
  const rough = new dagre.graphlib.Graph({ multigraph: true })
  rough.setGraph({ rankdir: 'LR', ranksep: 100, nodesep: 10, ranker: 'network-simplex' })
  rough.setDefaultEdgeLabel(() => ({}))
  for (const id of ids) rough.setNode(id, { width: 10, height: 10 })
  edges.forEach((edge, index) => rough.setEdge(edge.from, edge.to, {}, String(index)))
  dagre.layout(rough)
  const levels = [...new Set(ids.map((id) => Math.round(rough.node(id).x)))].sort((a, b) => a - b)
  const columnOf = new Map(ids.map((id) => [id, levels.indexOf(Math.round(rough.node(id).x))]))

  // Pass 2: order. A line that skips columns gets a thin placeholder in each, so cards make room for it.
  const cells = new Map<string, Cell>()
  for (const id of ids) cells.set(id, { id, column: columnOf.get(id)!, ...measure.size(id), y: 0, into: [], out: [], ghost: false })
  const chain = new dagre.graphlib.Graph({ multigraph: true })
  chain.setGraph({ rankdir: 'LR', ranksep: 100, nodesep: ROW_GAP })
  chain.setDefaultEdgeLabel(() => ({}))
  const joins: { from: string; to: string; port: number }[] = []
  edges.forEach((edge, index) => {
    const start = columnOf.get(edge.from)!
    const stop = columnOf.get(edge.to)!
    if (stop <= start) return
    let previous = edge.from
    let port = edge.port
    for (let column = start + 1; column < stop; column++) {
      const id = `~${index}:${column}`
      cells.set(id, { id, column, width: 0, height: 2 * INLET, y: 0, into: [], out: [], ghost: true })
      joins.push({ from: previous, to: id, port })
      previous = id
      port = INLET
    }
    joins.push({ from: previous, to: edge.to, port })
  })
  for (const cell of cells.values()) chain.setNode(cell.id, { width: 10, height: cell.height })
  joins.forEach((join, index) => {
    chain.setEdge(join.from, join.to, {}, String(index))
    cells.get(join.from)!.out.push({ to: join.to, port: join.port })
    cells.get(join.to)!.into.push({ from: join.from, port: join.port })
  })
  dagre.layout(chain)
  // Two starting orders: the way a person reads the flow, connector by connector, and dagre's own. The one with fewer crossings wins.
  const read = new Map<string, number>()
  const visit = (id: string) => { if (read.has(id)) return; read.set(id, read.size); for (const { to } of [...cells.get(id)!.out].sort((a, b) => a.port - b.port)) visit(to) }
  visit(spec.entry)
  for (const id of cells.keys()) visit(id)
  const sorted = (key: (cell: Cell) => number) => {
    const columns: Cell[][] = levels.map(() => [])
    for (const cell of cells.values()) columns[cell.column].push(cell)
    for (const column of columns) column.sort((a, b) => key(a) - key(b))
    return { columns, crossings: untangle(columns) }
  }
  const [reading, engine] = [sorted((cell) => read.get(cell.id)!), sorted((cell) => chain.node(cell.id).y)]
  const { columns } = engine.crossings < reading.crossings ? engine : reading

  // Pass 3: heights. Pull cards towards their neighbours, then push overlaps apart, a few times in both directions.
  for (const column of columns) { let y = 0; for (const cell of column) { cell.y = y; y += cell.height + ROW_GAP } }
  const mean = (values: number[]) => values.reduce((sum, value) => sum + value, 0) / values.length
  const left = (cell: Cell) => cell.into.length ? mean(cell.into.map((item) => cells.get(item.from)!.y + item.port)) - INLET : null
  const right = (cell: Cell) => cell.out.length ? mean(cell.out.map((item) => cells.get(item.to)!.y + INLET - item.port)) : null
  for (let round = 0; round < 12; round++) {
    for (const column of columns) settle(column, (cell) => left(cell) ?? right(cell))
    if (round < 11) for (const column of [...columns].reverse()) settle(column, (cell) => right(cell) ?? left(cell))
  }

  const places = new Map<string, Point>()
  const origin = cells.get(spec.entry)?.y ?? 0
  let x = 0
  for (const column of columns) {
    const width = Math.max(0, ...column.map((cell) => cell.width))
    // Steep lines get more air, otherwise they turn into a bundle of vertical strokes.
    const climb = Math.max(0, ...column.flatMap((cell) => cell.out.map((item) => Math.abs(cells.get(item.to)!.y + INLET - cell.y - item.port))))
    for (const cell of column) if (!cell.ghost) places.set(cell.id, { x: Math.round(x), y: Math.round(cell.y - origin) })
    x += width + Math.min(WIDEST_GAP, COLUMN_GAP + Math.max(0, climb - 60) * .17)
  }
  return places
}

/** Swap neighbours while it removes crossings, and count what is left; connectors on one card count in their real order. */
function untangle(columns: Cell[][]): number {
  const rank = new Map<string, number>()
  const number = () => columns.forEach((column) => column.forEach((cell, index) => rank.set(cell.id, index)))
  number()
  const start = (item: { from: string; port: number }) => rank.get(item.from)! * 10_000 + item.port
  const end = (item: { to: string }) => rank.get(item.to)!
  const crossed = (a: Cell, b: Cell) => {
    let count = 0
    for (const one of a.into) for (const two of b.into) if (start(one) > start(two)) count++
    for (const one of a.out) for (const two of b.out) if (end(one) > end(two)) count++
    return count
  }
  for (let round = 0; round < 8; round++) {
    let changed = false
    for (const column of columns) for (let i = 0; i + 1 < column.length; i++) {
      const [a, b] = [column[i], column[i + 1]]
      if (crossed(b, a) < crossed(a, b)) { column[i] = b; column[i + 1] = a; rank.set(b.id, i); rank.set(a.id, i + 1); changed = true }
    }
    if (!changed) break
  }
  let left = 0
  for (const column of columns) column.forEach((a, i) => { for (const b of column.slice(i + 1)) for (const one of a.into) for (const two of b.into) if (start(one) > start(two)) left++ })
  return left
}

/** Isotonic placement: each card as close to its wish as the order and gaps allow. */
function settle(column: Cell[], wish: (cell: Cell) => number | null) {
  const groups: { cells: Cell[]; offsets: number[]; sum: number; count: number; height: number }[] = []
  const top = (group: typeof groups[number]) => group.sum / group.count
  for (const cell of column) {
    const wanted = wish(cell) ?? cell.y
    groups.push({ cells: [cell], offsets: [0], sum: wanted, count: 1, height: cell.height + (cell.ghost ? 8 : ROW_GAP) })
    while (groups.length > 1) {
      const last = groups[groups.length - 1]
      const before = groups[groups.length - 2]
      if (top(before) + before.height <= top(last)) break
      for (let i = 0; i < last.cells.length; i++) { before.cells.push(last.cells[i]); before.offsets.push(last.offsets[i] + before.height) }
      before.sum += last.sum - last.count * before.height
      before.count += last.count
      before.height += last.height
      groups.pop()
    }
  }
  for (const group of groups) group.cells.forEach((cell, index) => { cell.y = top(group) + group.offsets[index] })
}

/** Forward line between two connectors as a cubic curve. */
export const curve = (from: Point, to: Point): [Point, Point, Point, Point] => { const bend = (to.x - from.x) / 2; return [from, { x: from.x + bend, y: from.y }, { x: to.x - bend, y: to.y }, to] }
export function along([a, b, c, d]: [Point, Point, Point, Point], t: number): Point {
  const s = 1 - t
  const mix = (axis: 'x' | 'y') => s ** 3 * a[axis] + 3 * s * s * t * b[axis] + 3 * s * t * t * c[axis] + t ** 3 * d[axis]
  return { x: mix('x'), y: mix('y') }
}

/** Lines squeezed between two columns: a nearly vertical bundle nobody can follow. */
export function cramped(spec: FlowSpec, measure: Measure): boolean {
  return Object.entries(spec.nodes).some(([id, step]) => linksOf(step).some(({ slot, target }) => {
    const [from, to] = [step.ui, spec.nodes[target]?.ui]
    if (!from || !to) return false
    const gap = to.x - from.x - measure.size(id).width
    return gap >= 24 && gap < 90 && Math.abs(to.y + INLET - from.y - measure.port(id, slot)) > gap * 3
  }))
}

/** Nearest free spot at or below the wanted one. */
export function freeSpot(spec: FlowSpec, measure: Measure, at: Point, size: Size): Point {
  let y = at.y
  for (let guard = 0; guard < 200; guard++) {
    const hit = Object.entries(spec.nodes).find(([id, step]) => {
      const place = step.ui ?? { x: 0, y: 0 }
      const other = measure.size(id)
      return at.x < place.x + other.width + 24 && at.x + size.width + 24 > place.x && y < place.y + other.height + 24 && y + size.height + 24 > place.y
    })
    if (!hit) break
    y = (hit[1].ui?.y ?? 0) + measure.size(hit[0]).height + ROW_GAP
  }
  return { x: at.x, y }
}

/** Room for a card inserted between two others: everything further to the right moves aside. */
export function makeRoom(spec: FlowSpec, fromX: number, need: number, keep: Set<string>): Map<string, Point> {
  const places = new Map<string, Point>()
  for (const [id, step] of Object.entries(spec.nodes)) if (step.ui && !keep.has(id) && step.ui.x >= fromX) places.set(id, { x: step.ui.x + need, y: step.ui.y })
  return places
}

export function overlaps(spec: FlowSpec, measure: Measure): boolean {
  const boxes = Object.entries(spec.nodes).map(([id, step]) => ({ ...measure.size(id), x: step.ui?.x ?? 0, y: step.ui?.y ?? 0, known: !!step.ui }))
  if (boxes.some((box) => !box.known)) return true
  return boxes.some((a, i) => boxes.slice(i + 1).some((b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height))
}
export { COLUMN_GAP }
