/** The canvas: cards, lines, dragging and zoom. Changes go up through callbacks; the flow itself lives in `editor.ts`. */
import { forwardRef, memo, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  Background, BackgroundVariant, BaseEdge, EdgeLabelRenderer, ReactFlow, useNodesInitialized, useReactFlow, useStore, useViewport,
  type Edge, type EdgeProps, type FinalConnectionState, type Node, type NodeChange, type NodeProps, type ReactFlowState,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { ChartNoAxesColumn, Maximize, Minus, Plus, Redo2, Undo2, Workflow } from 'lucide-react'
import { useFormat, useMessages } from '../../i18n'
import { ownName } from '../../lib/base'
import type { FlowNodeStats, FlowSpec, FlowStatsDetail } from '../../types'
import type { Problem } from './checks'
import { colorOf } from './kinds'
import { along, cramped, curve, INLET, overlaps, tidy, type Measure } from './layout'
import { firstAnswers, isUnknown, linksOf, sideReplies, strays, type Point, type Slot } from './spec'
import { CanvasContext, FarContext, StepCard, widthOf, type CanvasActions, type StepData, type StepNode } from './steps'
import { M } from './text'

type LineData = { slot: Slot; kind: string; lit: boolean; readOnly: boolean; insert: (source: string, slot: Slot, box: DOMRect) => void }
type Line = Edge<LineData, 'line'>
type GhostNode = Node<Record<string, never>, 'ghost'>

export interface Trace { now: string | null; past: Set<string> }
export interface CanvasHandle {
  measure: Measure
  /** Client point → canvas point. */
  toCanvas: (point: Point) => Point
  centre: () => Point
  reveal: (id: string, centre?: boolean) => void
  arrange: () => void
  fit: () => void
}
interface Props {
  spec: FlowSpec
  selection: string[]
  onSelect: (ids: string[]) => void
  line: string | null
  onSelectLine: (id: string | null) => void
  onMove: (places: Map<string, Point>) => void
  /** Automatic arrangement that is not an edit of the person. */
  onSettle: (places: Map<string, Point>) => void
  onJoin: (source: string, slot: Slot, target: string) => void
  onGrow: (source: string, slot: Slot, box: DOMRect, at?: Point) => void
  onRefuse: () => void
  actions: Omit<CanvasActions, 'grow'>
  problems: Problem[]
  stats: FlowStatsDetail | null
  /** Numbers make cards taller, so the first arrangement waits for them. */
  waiting: boolean
  trace: Trace | null
  ghost: { source: string; slot: Slot; at: Point } | null
  readOnly: boolean
  /** Space taken by the floating panel on the right. */
  covered: number
}

const NOBODY: FlowNodeStats = { visits: 0, delivered: 0, clicks: 0, errors: 0, buttons: {} }
const lineId = (source: string, slot: Slot) => `${source}~${slot}`

/** Backwards: a loop that leaves to the right, goes under the cards in between and comes back from the left. */
const OUT = 34
function loop(from: Point, to: Point, low: number) {
  const r = 22
  const [right, left] = [from.x + OUT, to.x - OUT]
  return `M${from.x},${from.y} H${right - r} Q${right},${from.y} ${right},${from.y + r} V${low - r} Q${right},${low} ${right - r},${low} H${left + r} Q${left},${low} ${left},${low - r} V${to.y + r} Q${left},${to.y} ${left + r},${to.y} H${to.x}`
}
interface Box { id: string; x: number; y: number; right: number; bottom: number }
const boxesOf = (state: ReactFlowState): Box[] => [...state.nodeLookup.values()].map(({ id, internals: { positionAbsolute: at }, measured }) => ({ id, x: at.x, y: at.y, right: at.x + (measured.width ?? 0), bottom: at.y + (measured.height ?? 0) }))
/** Moves a horizontal stretch up or down until it touches no card. */
function clear(boxes: Box[], start: number, way: 1 | -1) {
  let y = start
  for (const box of [...boxes].sort((a, b) => way * (a.y - b.y))) if (y > box.y - 20 && y < box.bottom + 20) y = way > 0 ? box.bottom + 28 : box.y - 28
  return y
}
/** Height at which a loop clears every card between its ends. */
function under(state: ReactFlowState, from: Point, to: Point, ends: string[]) {
  const boxes = boxesOf(state).filter((box) => box.x < from.x + OUT + 12 && box.right > to.x - OUT - 12)
  return clear(boxes, Math.max(from.y, to.y, ...boxes.filter((box) => ends.includes(box.id)).map((box) => box.bottom)) + 30, 1)
}
const SAMPLES = [.08, .16, .24, .32, .4, .48, .56, .64, .72, .8, .88, .94]
/** A line that would run behind cards goes over or under them instead: "left right height" of that stretch. */
function detour(state: ReactFlowState, from: Point, to: Point, ends: string[]): string {
  const boxes = boxesOf(state).filter((box) => !ends.includes(box.id) && box.right > from.x && box.x < to.x)
  if (!boxes.length) return ''
  const points = SAMPLES.map((t) => along(curve(from, to), t))
  const hit = boxes.filter((box) => points.some((at) => at.x > box.x - 6 && at.x < box.right + 6 && at.y > box.y - 6 && at.y < box.bottom + 6))
  if (!hit.length) return ''
  const left = Math.max(from.x + 24, Math.min(...hit.map((box) => box.x)) - 12)
  const right = Math.min(to.x - 24, Math.max(...hit.map((box) => box.right)) + 12)
  if (right <= left) return ''
  const across = boxes.filter((box) => box.right > left && box.x < right)
  const over = clear(across, Math.min(...hit.map((box) => box.y)) - 28, -1)
  const below = clear(across, Math.max(...hit.map((box) => box.bottom)) + 28, 1)
  const cost = (y: number) => Math.abs(y - from.y) + Math.abs(y - to.y)
  return `${left} ${right} ${cost(over) <= cost(below) ? over : below}`
}

const cubic = (line: Point[]) => `C${line.slice(1).map((point) => `${point.x},${point.y}`).join(' ')}`
const LineEdge = memo(function LineEdge({ id, source, target, sourceX, sourceY, targetX, targetY, data, selected }: EdgeProps<Line>) {
  const t = useMessages(M)
  const far = useStore((state) => state.transform[2] < .45)
  const [from, to] = [{ x: sourceX, y: sourceY }, { x: targetX, y: targetY }]
  const back = targetX < sourceX + 24
  const way = useStore((state) => back ? String(under(state, from, to, [source, target])) : detour(state, from, to, [source, target]))
  if (!data) return null
  let d: string
  // On steep lines the plus stays near its own connector: in the middle it would land among other lines.
  let plus: Point
  if (back) { d = loop(from, to, Number(way)); plus = { x: (sourceX + targetX) / 2, y: Number(way) } }
  else if (way) {
    const [left, right, y] = way.split(' ').map(Number)
    d = `M${from.x},${from.y} ${cubic(curve(from, { x: left, y }))} H${right} ${cubic(curve({ x: right, y }, to))}`
    plus = { x: (left + right) / 2, y }
  } else {
    const line = curve(from, to)
    d = `M${from.x},${from.y} ${cubic(line)}`
    plus = along(line, Math.abs(targetY - sourceY) > 90 ? .27 : .5)
  }
  return <>
    <BaseEdge id={id} path={d} className="line" interactionWidth={26} style={{ ['--c' as string]: data.kind }} data-lit={data.lit || undefined} data-selected={selected || undefined} />
    {!data.readOnly && !far && <EdgeLabelRenderer>
      <button type="button" className="line__plus nodrag nopan" style={{ transform: `translate(-50%, -50%) translate(${plus.x}px, ${plus.y}px)`, ['--c' as string]: data.kind }} data-selected={selected || undefined} aria-label={t.insertHere} title={t.insertHere}
        onClick={(event) => { event.stopPropagation(); data.insert(source, data.slot, event.currentTarget.getBoundingClientRect()) }}><Plus size={13} strokeWidth={2.6} aria-hidden /></button>
    </EdgeLabelRenderer>}
  </>
})
const Ghost = memo(function Ghost(_: NodeProps<GhostNode>) { return <div className="ghost" /> })
const nodeTypes = { step: StepCard, ghost: Ghost }
const edgeTypes = { line: LineEdge }

/** Below this zoom ordinary text is too small to read. */
const FAR = .74
/** Flows whose cards were placed by hand are never rearranged on their own. */
const placedKey = (id: string) => ownName(`dmtrigger-placed:${id}`)

const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches

export const Canvas = forwardRef<CanvasHandle, Props>(function Canvas(props, ref) {
  const { spec, selection, onSelect, line, onSelectLine, onMove, onSettle, onJoin, onGrow, onRefuse, actions, problems, stats, waiting, trace, ghost, readOnly, covered } = props
  const t = useMessages(M)
  const flow = useReactFlow<StepNode | GhostNode, Line>()
  const [sizes, setSizes] = useState<ReadonlyMap<string, { width: number; height: number }>>(new Map())
  const [drag, setDrag] = useState<ReadonlyMap<string, Point> | null>(null)
  const frame = useRef<HTMLDivElement>(null)
  const far = useStore((state) => state.transform[2] < FAR)
  const specRef = useRef(spec)
  specRef.current = spec

  /* ---- cards ---- */
  const cache = useRef(new Map<string, StepData>())
  const steps = useMemo(() => {
    const first = firstAnswers(spec)
    const last = sideReplies(spec)
    const lost = strays(spec)
    const next = new Map<string, StepData>()
    for (const [id, step] of Object.entries(spec.nodes)) {
      const mine = problems.filter((problem) => problem.step === id)
      const data: StepData = {
        id, step, triggers: step.type === 'start' ? spec.triggers : undefined, problems: mine, stats: stats?.runs ? stats.nodes[id] ?? NOBODY : undefined, first: first.has(id), last: last.has(id), stray: lost.has(id), readOnly,
        phase: trace ? trace.now === id ? 'now' : trace.past.has(id) ? 'past' : undefined : undefined,
      }
      const old = cache.current.get(id)
      const same = old && (Object.keys(data) as (keyof StepData)[]).every((key) => key === 'problems'
        ? old.problems.length === mine.length && old.problems.every((problem, index) => problem.text === mine[index].text && problem.trigger === mine[index].trigger) : old[key] === data[key])
      next.set(id, same ? old : data)
    }
    cache.current = next
    return next
  }, [spec, problems, stats, trace, readOnly])

  const nodes = useMemo<(StepNode | GhostNode)[]>(() => {
    const cards: (StepNode | GhostNode)[] = [...steps].map(([id, data], index) => ({
      id, type: 'step', data, position: drag?.get(id) ?? data.step.ui ?? { x: index * 340, y: 0 }, selected: selection.includes(id), measured: sizes.get(id), draggable: !readOnly,
      zIndex: selection.includes(id) ? 10 : 0, ariaLabel: undefined,
    }))
    if (ghost) cards.push({ id: '~ghost', type: 'ghost', data: {}, position: { x: ghost.at.x, y: ghost.at.y }, draggable: false, selectable: false, measured: sizes.get('~ghost') })
    return cards
  }, [steps, drag, selection, sizes, readOnly, ghost])

  /* ---- lines ---- */
  const insert = useCallback((source: string, slot: Slot, box: DOMRect) => onGrow(source, slot, box), [onGrow])
  const edges = useMemo<Line[]>(() => {
    const out = Object.entries(spec.nodes).flatMap(([source, step]) => linksOf(step).flatMap<Line>(({ slot, target }) => target && spec.nodes[target] ? [{
      id: lineId(source, slot), type: 'line', source, target, sourceHandle: slot, selected: line === lineId(source, slot), ...(isUnknown(step) ? { selectable: false, reconnectable: false } : { reconnectable: readOnly ? false : 'target' }),
      data: { slot, kind: colorOf(step.type), lit: !!trace && trace.past.has(source) && (trace.past.has(target) || trace.now === target), readOnly: readOnly || isUnknown(step), insert },
    }] : []))
    if (ghost) out.push({ id: '~ghost', type: 'line', source: ghost.source, sourceHandle: ghost.slot, target: '~ghost', selectable: false, data: { slot: ghost.slot, kind: colorOf(spec.nodes[ghost.source]?.type ?? 'end'), lit: true, readOnly: true, insert } })
    return out
  }, [spec, line, trace, readOnly, insert, ghost])

  const onNodesChange = useCallback((changes: NodeChange<StepNode | GhostNode>[]) => {
    const measured = changes.flatMap((change) => change.type === 'dimensions' && change.dimensions ? [[change.id, change.dimensions] as const] : [])
    if (measured.length) setSizes((current) => new Map([...current, ...measured]))
    const moved = changes.flatMap((change) => change.type === 'position' && change.position && change.dragging ? [[change.id, change.position] as const] : [])
    if (moved.length) setDrag((current) => new Map([...current ?? [], ...moved]))
    const picked = changes.filter((change) => change.type === 'select')
    if (picked.length) {
      const next = new Set(selection)
      for (const change of picked) if (change.selected) next.add(change.id); else next.delete(change.id)
      next.delete('~ghost')
      onSelect([...next])
    }
  }, [selection, onSelect])

  const drop = useCallback((moved: { id: string; position: Point }[]) => {
    onMove(new Map(moved.map((node) => [node.id, node.position])))
    setDrag(null)
    localStorage.setItem(placedKey(specRef.current.id), '1')
  }, [onMove])

  /* ---- measuring and arranging ---- */
  const measure = useMemo<Measure>(() => ({
    size: (id) => {
      const node = flow.getInternalNode(id)
      const step = specRef.current.nodes[id]
      return { width: node?.measured.width ?? (step ? widthOf(step) : 280), height: node?.measured.height ?? 150 }
    },
    port: (id, slot) => {
      const handle = flow.getInternalNode(id)?.internals.handleBounds?.source?.find((item) => item.id === slot)
      return handle ? handle.y + handle.height / 2 : INLET
    },
  }), [flow])

  const glide = useRef(0)
  const animate = useCallback((places: Map<string, Point>, commit: (places: Map<string, Point>) => void) => {
    cancelAnimationFrame(glide.current)
    const from = new Map([...places.keys()].map((id) => [id, specRef.current.nodes[id]?.ui ?? { x: 0, y: 0 }]))
    commit(places)
    if (calm()) return
    const start = performance.now()
    const tick = (now: number) => {
      const p = Math.min(1, (now - start) / 380)
      const e = 1 - (1 - p) ** 4
      if (p === 1) { setDrag(null); return }
      setDrag(new Map([...places].map(([id, to]) => { const a = from.get(id)!; return [id, { x: a.x + (to.x - a.x) * e, y: a.y + (to.y - a.y) * e }] })))
      glide.current = requestAnimationFrame(tick)
    }
    setDrag(new Map(from))
    glide.current = requestAnimationFrame(tick)
  }, [])
  useEffect(() => () => cancelAnimationFrame(glide.current), [])

  const fitTo = useCallback((places: Iterable<[string, Point]>, smooth = true, readable = false) => {
    const box = frame.current?.getBoundingClientRect()
    if (!box) return
    let [left, top, right, bottom] = [Infinity, Infinity, -Infinity, -Infinity]
    let first: Point | null = null
    for (const [id, at] of places) {
      if (id === specRef.current.entry) first = at
      const size = measure.size(id)
      left = Math.min(left, at.x); top = Math.min(top, at.y); right = Math.max(right, at.x + size.width); bottom = Math.max(bottom, at.y + size.height)
    }
    if (left === Infinity) return
    const wide = box.width - covered
    const [side, above, below] = wide < 600 ? [18, 24, 84] : [44, 44, 92]
    // A long flow would open as a row of dots: show its beginning at a size that can be read, the rest is one swipe away.
    const whole = Math.min(1, (wide - 2 * side) / (right - left), (box.height - above - below) / (bottom - top))
    const zoom = wide < 600 ? Math.max(.56, whole) : readable && whole < .42 ? .75 : Math.max(.18, whole)
    const start = first as Point | null
    if (start && zoom > whole && (right - left) * zoom > wide) {
      const spare = box.height - above - below - (bottom - top) * zoom
      const y = wide < 600 ? box.height * .22 - start.y * zoom : spare >= 0 ? above + spare / 2 - top * zoom : box.height * .3 - start.y * zoom
      void flow.setViewport({ zoom, x: side - left * zoom, y }, { duration: smooth && !calm() ? 380 : 0 })
      return
    }
    void flow.setViewport({
      zoom, x: side + Math.max(0, (wide - 2 * side - (right - left) * zoom) / 2) - left * zoom,
      y: above + Math.max(0, (box.height - above - below - (bottom - top) * zoom) / 2) - top * zoom,
    }, { duration: smooth && !calm() ? 380 : 0 })
  }, [flow, measure, covered])
  const placesOf = (current: FlowSpec): [string, Point][] => Object.entries(current.nodes).map(([id, step]) => [id, step.ui ?? { x: 0, y: 0 }])

  const arrange = useCallback(() => { localStorage.removeItem(placedKey(specRef.current.id)); const places = tidy(specRef.current, measure); animate(places, onMove); fitTo(places) }, [measure, animate, onMove, fitTo])
  const fit = useCallback(() => fitTo(placesOf(specRef.current)), [fitTo])

  // Once every card is measured: arrange flows that came without a layout (or with one made for other cards), then show everything.
  const ready = useNodesInitialized()
  const [settled, setSettled] = useState(false)
  // Numbers change the height of cards; two frames are enough for the new size to be measured.
  const [sized, setSized] = useState(false)
  useEffect(() => {
    if (!ready || waiting || sized) return
    let frame = requestAnimationFrame(() => { frame = requestAnimationFrame(() => setSized(true)) })
    return () => cancelAnimationFrame(frame)
  }, [ready, waiting, sized])
  useLayoutEffect(() => {
    if (!sized || settled) return
    const current = specRef.current
    let places = new Map(placesOf(current))
    if (overlaps(current, measure) || (cramped(current, measure) && !localStorage.getItem(placedKey(current.id)))) { places = tidy(current, measure); onSettle(places) }
    fitTo(places, false, true)
    setSettled(true)
  }, [sized, settled, measure, onSettle, fitTo])

  useImperativeHandle(ref, () => ({
    measure, arrange, fit,
    toCanvas: (point) => flow.screenToFlowPosition(point),
    centre: () => { const box = frame.current!.getBoundingClientRect(); return flow.screenToFlowPosition({ x: box.left + (box.width - covered) / 2, y: box.top + box.height / 2 }) },
    reveal: (id, centre) => {
      const box = frame.current?.getBoundingClientRect()
      const at = specRef.current.nodes[id]?.ui
      if (!box || !at) return
      const view = flow.getViewport()
      const size = measure.size(id)
      const zoom = centre ? Math.max(view.zoom, .7) : view.zoom
      const [w, h] = [size.width * zoom, size.height * zoom]
      const wide = box.width - covered
      let [x, y] = [at.x * zoom + view.x, at.y * zoom + view.y]
      if (centre) { x = (wide - w) / 2; y = Math.max(40, (box.height - h) / 2) }
      else {
        x = Math.min(Math.max(x, 28), Math.max(28, wide - w - 28))
        y = Math.min(Math.max(y, 24), Math.max(24, box.height - h - 84))
      }
      const next = { zoom, x: x - at.x * zoom, y: y - at.y * zoom }
      if (Math.abs(next.x - view.x) + Math.abs(next.y - view.y) + Math.abs(next.zoom - view.zoom) > 1) void flow.setViewport(next, { duration: calm() ? 0 : 280 })
    },
  }), [flow, measure, arrange, fit, covered])

  /* ---- connecting ---- */
  const cardAt = (event: MouseEvent | TouchEvent) => {
    const point = 'changedTouches' in event ? event.changedTouches[0] : event
    const id = document.elementFromPoint(point.clientX, point.clientY)?.closest<HTMLElement>('.react-flow__node')?.dataset.id
    return { point: { x: point.clientX, y: point.clientY }, id: id && id !== '~ghost' ? id : null }
  }
  const finish = useCallback((event: MouseEvent | TouchEvent, state: FinalConnectionState) => {
    if (state.isValid || !state.fromNode || state.fromHandle?.type !== 'source') return
    const slot = state.fromHandle.id ?? 'next'
    const { point, id } = cardAt(event)
    if (id === spec.entry) onRefuse()
    else if (id && id !== state.fromNode.id) onJoin(state.fromNode.id, slot, id)
    else if (!id) onGrow(state.fromNode.id, slot, new DOMRect(point.x, point.y, 0, 0), flow.screenToFlowPosition(point))
  }, [flow, onGrow, onJoin, onRefuse, spec.entry])

  const context = useMemo<CanvasActions>(() => ({ ...actions, grow: (source, slot, box) => onGrow(source, slot, box) }), [actions, onGrow])
  return (
    <CanvasContext.Provider value={context}><FarContext.Provider value={far}>
      <div ref={frame} className="canvas" data-far={far || undefined} data-ready={settled || undefined} data-testing={trace ? true : undefined}>
        <ReactFlow<StepNode | GhostNode, Line>
          nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} onNodesChange={onNodesChange} onNodeDragStop={(_, __, moved) => drop(moved)} onSelectionDragStop={(_, moved) => drop(moved)}
          onEdgeClick={(_, edge) => { if (!readOnly) { onSelect([]); onSelectLine(edge.id) } }} onPaneClick={() => { onSelect([]); onSelectLine(null) }} onNodeClick={() => onSelectLine(null)}
          onConnect={(link) => onJoin(link.source, link.sourceHandle ?? 'next', link.target)} onConnectEnd={finish} isValidConnection={(link) => link.target !== spec.entry && link.target !== link.source}
          onReconnect={(old, link) => onJoin(old.source, old.sourceHandle ?? 'next', link.target)}
          onReconnectEnd={(event, edge, _, state) => { if (state.isValid) return; const { id } = cardAt(event); if (id === spec.entry) onRefuse(); else onJoin(edge.source, edge.sourceHandle ?? 'next', id && id !== edge.source ? id : '') }}
          connectOnClick={false} connectionDragThreshold={5} connectionRadius={34} nodeDragThreshold={3} nodesConnectable={!readOnly} elementsSelectable zoomOnDoubleClick={false} deleteKeyCode={null} selectionKeyCode="Shift" multiSelectionKeyCode={['Shift', 'Control', 'Meta']}
          minZoom={.18} maxZoom={1.6} proOptions={{ hideAttribution: true }} nodesFocusable edgesFocusable={!readOnly} disableKeyboardA11y={readOnly} aria-label={t.canvas} elevateNodesOnSelect={false} autoPanOnNodeFocus={false}>
          <Background variant={BackgroundVariant.Dots} gap={26} size={1.6} color="var(--dots)" />
        </ReactFlow>
      </div>
    </FarContext.Provider></CanvasContext.Provider>
  )
})

/** Toolbar at the bottom centre. */
export function Toolbar({ onAdd, onUndo, onRedo, canUndo, canRedo, onTidy, onFit, numbers, onNumbers, readOnly, covered }: {
  onAdd: (box: DOMRect) => void; onUndo: () => void; onRedo: () => void; canUndo: boolean; canRedo: boolean; onTidy: () => void; onFit: () => void
  /** `null` while the server has no numbers. */
  numbers: boolean | null; onNumbers: () => void; readOnly: boolean; covered: number
}) {
  const t = useMessages(M)
  const { percent } = useFormat()
  const flow = useReactFlow()
  const { zoom } = useViewport()
  const tool = (label: string, icon: React.ReactNode, onClick: () => void, more: { disabled?: boolean; pressed?: boolean } = {}) =>
    <button type="button" className="tool" aria-label={label} title={label} disabled={more.disabled} aria-pressed={more.pressed} onClick={onClick}>{icon}</button>
  return (
    <div className="toolbar" role="toolbar" aria-label={t.canvas} style={{ right: covered }}>
      {!readOnly && <>
        <button type="button" className="tool tool--add" onClick={(event) => onAdd(event.currentTarget.getBoundingClientRect())}><Plus size={17} aria-hidden />{t.addStep}</button><i />
        {tool(t.undo, <Undo2 size={17} aria-hidden />, onUndo, { disabled: !canUndo })}{tool(t.redo, <Redo2 size={17} aria-hidden />, onRedo, { disabled: !canRedo })}
        {tool(t.tidy, <Workflow size={17} aria-hidden />, onTidy)}<i />
      </>}
      {tool(t.zoomOut, <Minus size={17} aria-hidden />, () => void flow.zoomOut({ duration: 160 }))}
      <span className="toolbar__zoom num">{percent(zoom)}</span>
      {tool(t.zoomIn, <Plus size={17} aria-hidden />, () => void flow.zoomIn({ duration: 160 }))}
      {tool(t.fit, <Maximize size={16} aria-hidden />, onFit)}
      {numbers !== null && <><i />{tool(t.numbers, <ChartNoAxesColumn size={17} aria-hidden />, onNumbers, { pressed: numbers })}</>}
    </div>
  )
}
