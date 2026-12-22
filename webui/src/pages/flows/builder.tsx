/** One open flow: header, canvas, side sheet, test phone. */
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { ReactFlowProvider } from '@xyflow/react'
import {
  ArrowLeft, Braces, Check, CircleAlert, CircleStop, CloudOff, Copy, Download, Ellipsis, FolderOpen, GitCompare, History, LoaderCircle, Lock, Monitor, Play, Trash2, Zap,
} from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { go, href } from '../../lib/router'
import type { Flow, FlowSpec, FlowStatsDetail, TriggerType, Version } from '../../types'
import { Badge, Button, Dialog, Empty, IconButton, Menu, useFeedback, type MenuItem } from '../../ui'
import { Canvas, Toolbar, type CanvasHandle, type Trace } from './canvas'
import type { Problem } from './checks'
import { HistoryDialog, JsonDialog } from './dialogs'
import { loadFlow, useEditor, type Editor, type Loaded } from './editor'
import { KindIcon } from './kinds'
import { COLUMN_GAP, freeSpot, INLET, makeRoom, tidy } from './layout'
import { useCreateFlow } from './list'
import { useNextPosts } from './nextpost'
import { Phone } from './phone'
import { StepPicker } from './picker'
import { LinkNames, RegistryProvider, useRegistry } from './registry'
import { Arrival, M as SHARE, useDownloadFlow, useOpenFlow } from './share'
import { Sheet, StepSheet, type FormProps } from './sheet'
import {
  addStep, blankStep, blankTrigger, buttonsOf, circles, connect, firstAnswers, freshId, insertOn, isPublicReply, linksOf, move, open, paste, removeSteps, setPresses, setStep, sideReplies, waitsForPress,
  type NewStep, type Point, type Slot, type Step,
} from './spec'
import { widthOf } from './steps'
import { M } from './text'
import { TriggersForm } from './triggers'

const PANEL = 404
const PHONE = 372

function useWidth() {
  return useSyncExternalStore((changed) => { window.addEventListener('resize', changed); return () => window.removeEventListener('resize', changed) }, () => window.innerWidth)
}

export default function Builder({ id }: { id: string }) {
  const t = useMessages(M)
  const errorText = useErrorText()
  const loaded = useResource<Loaded>(`flow:${id}`, (signal) => loadFlow(id, signal))
  if (loaded.error !== undefined && !loaded.data) {
    const missing = loaded.error instanceof ApiError && loaded.error.status === 404
    return <div className="page"><Empty icon={CircleAlert} title={missing ? t.notFound : t.loadFailed} text={missing ? undefined : errorText(loaded.error)}><a className="btn btn--secondary" href={href('flows')}>{t.openList}</a></Empty></div>
  }
  if (!loaded.data) return <div className="builder" aria-busy><header className="top"><span className="skeleton" style={{ width: 220, height: 22 }} /></header><div className="builder__stage" /></div>
  return <RegistryProvider><ReactFlowProvider><Workspace loaded={loaded.data} /></ReactFlowProvider></RegistryProvider>
}

type Growing = { box: DOMRect; source?: string; slot?: Slot; at?: Point }
let clipboard: Record<string, Step> | null = null
const typing = (target: EventTarget | null) => target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))

function Workspace({ loaded }: { loaded: Loaded }) {
  const t = useMessages(M)
  const { services } = useRegistry().names
  const { toast } = useFeedback()
  const narrow = useWidth() < 900
  const { canEdit } = useRole()
  const locked = narrow || !canEdit
  const editor = useEditor(loaded, locked)
  const [viewed, setViewed] = useState<Version | null>(null)
  const readOnly = locked || viewed !== null
  const viewedSpec = useMemo(() => viewed && open(viewed.spec), [viewed])
  const spec = viewedSpec ?? editor.spec
  const { edit } = editor
  const nextPosts = useNextPosts(editor, spec)
  const canvas = useRef<CanvasHandle>(null)
  const [selection, setSelection] = useState<string[]>([])
  const [line, setLine] = useState<string | null>(null)
  const [fresh, setFresh] = useState<string | null>(null)
  const [trigger, setTrigger] = useState<string | null>(null)
  const [growing, setGrowing] = useState<Growing | null>(null)
  const [testing, setTesting] = useState(false)
  const [trace, setTrace] = useState<Trace | null>(null)
  const [numbers, setNumbers] = useState(() => localStorage.getItem('dmtrigger-flow-numbers') !== 'off')
  const stats = useResource<FlowStatsDetail | null>(editor.live ? `stats:${editor.id}` : null, (signal) => {
    const to = Math.floor(Date.now() / 1000)
    return call<FlowStatsDetail>(`/flows/${encodeURIComponent(editor.id)}/stats`, { query: { from: to - 7 * 86_400, to }, signal }).catch(() => null)
  })
  // A step that has just been added is empty because nobody has filled it in yet, not because of a mistake.
  const problems = useMemo(() => viewed ? NONE : fresh ? editor.problems.filter((problem) => problem.step !== fresh) : editor.problems, [viewed, fresh, editor.problems])
  const latest = useRef({ spec, selection, line, readOnly })
  latest.current = { spec, selection, line, readOnly }

  const single = selection.length === 1 && spec.nodes[selection[0]] ? selection[0] : null
  const sheetOpen = !!single && !testing && !readOnly
  const covered = narrow ? 0 : testing ? PHONE : sheetOpen ? PANEL : 0

  const select = useCallback((ids: string[]) => {
    setSelection((current) => current.length === ids.length && current.every((id) => ids.includes(id)) ? current : ids)
    setFresh((current) => current && ids.includes(current) ? current : null)
    if (ids.length) { setLine(null); if (!latest.current.readOnly) setTesting(false) }
  }, [])
  // The panel covers the right side: bring the chosen card out from under it.
  useEffect(() => { if (single && sheetOpen) { const timer = window.setTimeout(() => canvas.current?.reveal(single), 40); return () => window.clearTimeout(timer) } }, [single, sheetOpen])
  useEffect(() => { if (testing && trace?.now) canvas.current?.reveal(trace.now) }, [testing, trace?.now])
  // Undo can remove the selected step.
  useEffect(() => { if (selection.some((id) => !spec.nodes[id])) setSelection(selection.filter((id) => spec.nodes[id])) }, [selection, spec])

  /* ---- edits from the canvas ---- */
  const join = useCallback((source: string, slot: Slot, target: string) => {
    const { spec: now } = latest.current
    const from = now.nodes[source]
    if (!from || target === source) return
    if (target) {
      if (sideReplies(now).has(source)) { toast(t.cantAfterReply, 'danger'); return }
      if (slot === 'next' && waitsForPress(from) && !isPublicReply(now.nodes[target])) { toast(t.onlyReply, 'danger'); return }
      if (circles(connect(now, source, slot, target), source)) { toast(t.cantCircle, 'danger'); return }
    }
    edit((current) => connect(current, source, slot, target))
  }, [edit, t, toast])

  const create = useCallback((kind: NewStep, place: { source?: string; slot?: Slot; at?: Point }) => {
    const { spec: now } = latest.current
    const board = canvas.current
    if (!board) return
    const { measure } = board
    let step = blankStep(kind, t, services.length === 1 ? services[0].key : '')
    const size = { width: widthOf(step), height: 170 }
    let result: { spec: FlowSpec; id: string }
    const { source, slot } = place
    if (source && slot && now.nodes[source]) {
      const from = now.nodes[source].ui ?? { x: 0, y: 0 }
      const old = linksOf(now.nodes[source]).find((link) => link.slot === slot)?.target
      const line = from.y + measure.port(source, slot) - INLET
      const x = from.x + measure.size(source).width + COLUMN_GAP
      let at = place.at ? { x: place.at.x, y: place.at.y - INLET } : { x, y: line }
      let base = now
      const target = old ? now.nodes[old]?.ui : undefined
      if (target && target.x > from.x && !place.at) {
        const need = x + size.width + COLUMN_GAP - target.x
        if (need > 0) base = move(now, makeRoom(now, target.x - 40, need, new Set([source])))
        at = { x, y: Math.round((line + target.y) / 2) }
      }
      result = insertOn(base, source, slot, step, freeSpot(base, measure, at, size))
    } else {
      const centre = place.at ?? board.centre()
      result = addStep(now, step, freeSpot(now, measure, { x: centre.x - size.width / 2, y: centre.y - 60 }, size))
    }
    // The first answer to a comment must have one button, so it is born with one.
    const made = result.spec.nodes[result.id]
    if (kind === 'message' && made.type === 'message' && firstAnswers(result.spec).has(result.id) && !buttonsOf(made).length) {
      step = setPresses(made, { buttons: [{ id: freshId('b'), type: 'postback', title: t.getIt, next: '' }] }, result.spec.nodes)
      result = { ...result, spec: setStep(result.spec, result.id, step) }
    }
    edit(() => result.spec)
    setGrowing(null)
    setLine(null)
    setTesting(false)
    setSelection([result.id])
    setFresh(result.id)
  }, [edit, t, services])

  const grow = useCallback((source: string, slot: Slot, box: DOMRect, at?: Point) => {
    const from = latest.current.spec.nodes[source]
    if (!from || latest.current.readOnly) return
    // This line can lead to one thing only, so there is nothing to choose.
    if (slot === 'next' && waitsForPress(from)) {
      if (!linksOf(from).find((link) => link.slot === 'next')?.target) create('public', { source, slot, at })
      return
    }
    setLine(null)
    setGrowing({ box, source, slot, at })
  }, [create])

  const remove = useCallback((ids: string[]) => { edit((current) => removeSteps(current, ids)); setSelection([]) }, [edit])
  const duplicate = useCallback((ids: string[]) => {
    const { spec: now } = latest.current
    const made = paste(now, Object.fromEntries(ids.filter((id) => now.nodes[id]).map((id) => [id, now.nodes[id]])), { x: 36, y: 48 })
    if (!made.ids.length) return
    edit(() => made.spec)
    setSelection(made.ids)
  }, [edit])
  const openTrigger = useCallback((id: string | null) => { setTesting(false); setSelection([latest.current.spec.entry]); setTrigger(id ?? '') }, [])
  const actions = useMemo(() => ({ openTrigger, duplicate: (id: string) => duplicate([id]), remove: (id: string) => remove([id]) }), [openTrigger, duplicate, remove])
  const onMove = useCallback((places: Map<string, Point>) => edit((current) => move(current, places)), [edit])
  const { silent } = editor
  const onSettle = useCallback((places: Map<string, Point>) => silent((current) => move(current, places)), [silent])

  /* ---- keyboard ---- */
  const { undo, redo } = editor
  useEffect(() => {
    const down = (event: KeyboardEvent) => {
      if (document.querySelector('dialog[open]')) return
      const now = latest.current
      const command = event.ctrlKey || event.metaKey
      const inText = typing(event.target)
      if (command && event.code === 'KeyZ') { event.preventDefault(); if (!now.readOnly) (event.shiftKey ? redo : undo)(); return }
      if (command && event.code === 'KeyY') { event.preventDefault(); if (!now.readOnly) redo(); return }
      if (event.key === 'Escape' && !document.querySelector(':popover-open')) { if (inText) (event.target as HTMLElement).blur(); else { setSelection([]); setLine(null); setTesting(false) } return }
      if (inText || now.readOnly) return
      const steps = now.selection.filter((id) => now.spec.nodes[id] && now.spec.nodes[id].type !== 'start')
      if (event.key === 'Delete' || event.key === 'Backspace') {
        if (now.line) { const at = now.line.indexOf('~'); join(now.line.slice(0, at), now.line.slice(at + 1), ''); setLine(null) } else if (steps.length) { event.preventDefault(); remove(steps) }
        return
      }
      if (!command) return
      if (event.code === 'KeyC' && steps.length && !getSelection()?.toString()) { clipboard = Object.fromEntries(steps.map((id) => [id, now.spec.nodes[id]])); toast(t.copied(steps.length)) }
      if (event.code === 'KeyV' && clipboard) { const made = paste(now.spec, clipboard, { x: 48, y: 64 }); edit(() => made.spec); setSelection(made.ids); clipboard = Object.fromEntries(made.ids.map((id) => [id, made.spec.nodes[id]])) }
      if (event.code === 'KeyD' && steps.length) { event.preventDefault(); duplicate(steps) }
    }
    window.addEventListener('keydown', down)
    return () => window.removeEventListener('keydown', down)
  }, [undo, redo, remove, duplicate, edit, join, t, toast])

  const jump = useCallback((problem: Problem) => {
    setFresh(null)
    setTesting(false)
    if (problem.trigger) setTrigger(problem.trigger)
    if (problem.step) { setSelection([problem.step]); window.setTimeout(() => canvas.current?.reveal(problem.step!, true), 60) }
  }, [])

  const form: FormProps | null = single ? {
    id: single, spec, first: firstAnswers(spec).has(single), fresh: fresh === single, live: !!editor.live, edit,
    set: (change, key) => edit((current) => current.nodes[single] ? setStep(current, single, change(current.nodes[single])) : current, key && `${single}:${key}`),
    lead: (slot, target) => target === '+' ? create('message', { source: single, slot }) : join(single, slot, target),
    grow: (slot, kind) => create(kind, { source: single, slot }),
  } : null
  const step = single ? spec.nodes[single] : null
  const addTrigger = (type: TriggerType) => { const next = blankTrigger(type, spec); edit((current) => ({ ...current, triggers: [...current.triggers, next] })); setTrigger(next.id) }
  const importSpec = (next: FlowSpec) => {
    const clean = open({ ...next, id: editor.id })
    edit(() => clean)
    setSelection([])
    window.setTimeout(() => { const board = canvas.current; if (!board) return; if (Object.values(clean.nodes).some((item) => !item.ui)) { silent((current) => move(current, tidy(current, board.measure))) } board.fit() }, 120)
  }
  return (
    <LinkNames spec={spec}><div className="builder" data-narrow={narrow || undefined}>
      <Header editor={editor} faults={problems} locked={locked} testing={testing} onTest={() => { setSelection([]); setLine(null); setTesting((value) => !value) }} onJump={jump} onImport={importSpec} viewed={viewed} onView={(version) => { setSelection([]); setTesting(false); setViewed(version) }} />
      <div className="builder__stage">
        <Canvas key={viewed ? `v${viewed.version}` : 'draft'} ref={canvas} spec={spec} selection={selection} onSelect={select} line={line} onSelectLine={setLine} onMove={onMove} onSettle={viewed ? ignore : onSettle} onJoin={join} onGrow={grow} onRefuse={() => toast(t.cantStart, 'danger')}
          actions={actions} problems={problems} stats={numbers && !viewed ? stats.data ?? null : null} waiting={!!editor.live && !viewed && stats.data === undefined && stats.error === undefined} trace={testing ? trace : null} readOnly={readOnly} covered={covered}
          ghost={growing?.source && growing.at ? { source: growing.source, slot: growing.slot!, at: growing.at } : null} />
        {viewed && <div className="ribbon"><span>{t.previewing(viewed.version)}</span><Button size="s" variant="ghost" onClick={() => setViewed(null)}>{t.backToDraft}</Button>{canEdit && <Button size="s" onClick={() => { importSpec(viewed.spec); toast(t.restoredVersion(viewed.version)); setViewed(null) }}>{t.restore}</Button>}</div>}
        {locked && !(narrow && testing) && <p className="ribbon ribbon--low">{canEdit ? <Monitor size={16} aria-hidden /> : <Lock size={16} aria-hidden />}{canEdit ? t.readOnly : t.lookOnly}</p>}
        {!(narrow && testing) && <Toolbar readOnly={readOnly} covered={covered} canUndo={editor.canUndo} canRedo={editor.canRedo} onUndo={undo} onRedo={redo} onTidy={() => canvas.current?.arrange()} onFit={() => canvas.current?.fit()}
          numbers={stats.data && !viewed ? numbers : null} onNumbers={() => { localStorage.setItem('dmtrigger-flow-numbers', numbers ? 'off' : 'on'); setNumbers(!numbers) }}
          onAdd={(box) => {
            // Continue from the selected step, or from the start of an empty flow.
            const source = single ?? (Object.keys(spec.nodes).length === 1 ? spec.entry : null)
            const free = source ? linksOf(spec.nodes[source]).find((link) => !link.target && !(link.slot === 'next' && waitsForPress(spec.nodes[source])) && !sideReplies(spec).has(source)) : undefined
            setGrowing(free ? { box, source: source!, slot: free.slot } : { box })
          }} />}
        {sheetOpen && form && step && (step.type === 'start'
          ? <Sheet key={single} title={t.triggersTitle} icon={<KindIcon icon={Zap} color="--trigger" size={30} />} onClose={() => select([])}>
            <TriggersForm nextPosts={nextPosts} triggers={spec.triggers} opened={trigger} onOpen={setTrigger} onAdd={addTrigger} onChange={(triggers, key) => edit((current) => ({ ...current, triggers }), key && `trigger:${key}`)} /></Sheet>
          : <StepSheet key={single} form={form} step={step} problems={problems.filter((problem) => problem.step === single)} onClose={() => select([])} onDuplicate={() => duplicate([single!])} onRemove={() => remove([single!])} onFix={(problem) => problem.fix && edit(problem.fix.apply)} />)}
        {testing && <Phone spec={spec} nextPosts={nextPosts} problems={editor.problems} onClose={() => setTesting(false)} onTrace={setTrace} covers={narrow} />}
      </div>
      <Arrival id={editor.id} />
      {growing && <StepPicker box={growing.box} hide={HIDDEN(spec, growing)} onClose={() => setGrowing(null)} onPick={(kind) => create(kind, growing)} />}
    </div></LinkNames>
  )
}
const NONE: Problem[] = []
const ignore = () => {}
/** A jump in the middle of a line would cut off everything after it. */
const HIDDEN = (spec: FlowSpec, { source, slot }: Growing): NewStep[] => source && linksOf(spec.nodes[source]).find((link) => link.slot === slot)?.target ? ['goto', 'public'] : []

function Header({ editor, faults, locked, testing, onTest, onJump, onImport, viewed, onView }: {
  editor: Editor; /** Shown to the person; publishing checks all of them. */ faults: Problem[]; /** Nothing can be changed here. */ locked: boolean; testing: boolean; onTest: () => void; onJump: (problem: Problem) => void; onImport: (spec: FlowSpec) => void; viewed: Version | null; onView: (version: Version | null) => void
}) {
  const t = useMessages(M)
  const { toast, confirm } = useFeedback()
  const errorText = useErrorText()
  const { canEdit } = useRole()
  const { create } = useCreateFlow()
  const [busy, setBusy] = useState(false)
  const [dialog, setDialog] = useState<'history' | 'json' | 'conflict' | null>(null)
  const share = useMessages(SHARE)
  const downloadFlow = useDownloadFlow()
  const file = useOpenFlow()
  const { spec, problems, save, live, changed } = editor
  const tight = useWidth() < 480
  const publish = async () => {
    if (problems.length) { toast(t.fixFirst, 'danger'); onJump(problems[0]); return }
    setBusy(true)
    try {
      const result = await editor.publish()
      toast(result === 'live' ? t.isLive : result === 'unsaved' ? t.saveFirst : t.fixFirst, result === 'live' ? 'ok' : 'danger')
    } catch (error) { toast(errorText(error), 'danger') } finally { setBusy(false) }
  }
  const stop = async () => {
    if (!await confirm({ title: t.stopTitle, text: t.stopText, action: t.stop, danger: true })) return
    try { await editor.stop(); toast(t.stopDone) } catch (error) { toast(errorText(error), 'danger') }
  }
  const remove = async () => {
    if (!await confirm({ title: t.removeTitle, text: t.removeText(spec.name), action: t.remove, danger: true })) return
    try { await request('DELETE', `/flows/${encodeURIComponent(editor.id)}`); editor.forget(); toast(t.removed); go('flows') } catch (error) { toast(errorText(error), 'danger') }
  }
  const download = async () => {
    if (!viewed && !await editor.flush()) { toast(share.notSaved, 'danger'); return }
    await downloadFlow(editor.id, viewed?.version)
  }
  const items: MenuItem[] = [
    { label: t.history, icon: History, onSelect: () => setDialog('history') },
    ...(canEdit ? [{ label: t.duplicate, icon: Copy, onSelect: () => void create({ ...spec, id: freshId('flow'), name: t.copyOf(spec.name).slice(0, 120) } as Flow['draft'], 'copy').then((made) => made && toast(t.duplicated)) }] : []),
    { label: share.download, icon: Download, onSelect: () => void download() },
    ...(canEdit ? [{ label: share.open, icon: FolderOpen, onSelect: file.pick }] : []),
    ...(locked ? [] : [{ label: t.editJson, icon: Braces, onSelect: () => setDialog('json') }]),
    ...(canEdit && live ? [{ label: t.stop, icon: CircleStop, onSelect: () => void stop() }] : []),
    ...(canEdit ? [{ label: t.remove, icon: Trash2, danger: true, onSelect: () => void remove() }] : []),
  ]
  const saving = { saved: [t.saved, Check], dirty: [t.unsaved, null], saving: [t.saving, LoaderCircle], offline: [t.offline, CloudOff], conflict: [t.conflict, GitCompare], refused: [t.refused, CircleAlert] } as const
  const [saveText, SaveIcon] = saving[save]
  return (
    <header className="top">
      <a className="btn btn--ghost btn--icon" href={href('flows')} aria-label={t.back} title={t.back}><ArrowLeft size={18} aria-hidden /></a>
      <div className="top__name">
        <span className="top__sizer" aria-hidden>{spec.name || t.flowName}</span>
        <input size={1} value={viewed ? viewed.spec.name : spec.name} readOnly={locked || !!viewed} aria-label={t.flowName} placeholder={t.flowName} maxLength={120} spellCheck={false}
          onChange={(event) => { const name = event.target.value; editor.edit((current) => ({ ...current, name }), 'name') }} onKeyDown={(event) => { if (event.key === 'Enter') event.currentTarget.blur() }} />
      </div>
      <div className="top__state">
        {live ? <Badge tone="ok">{t.live}</Badge> : <Badge>{editor.stopped ? t.stopped : t.draft}</Badge>}
        {!locked && (save === 'conflict' ? <button type="button" className="top__save" data-tone="danger" onClick={() => setDialog('conflict')}><GitCompare size={14} aria-hidden />{saveText}</button>
          : <span className="top__save" data-state={save} data-tone={save === 'refused' || save === 'offline' ? 'danger' : undefined}>{SaveIcon && <SaveIcon size={14} className={save === 'saving' ? 'spin' : undefined} aria-hidden />}{live && changed && save === 'saved' ? `${saveText}. ${t.changesWaiting}` : saveText}</span>)}
      </div>
      <div className="top__actions">
        {faults.length > 0 && !viewed && !locked && (
          <Menu items={faults.map((problem, index) => ({ label: `${index + 1}. ${problem.text}`, onSelect: () => onJump(problem) }))}
            trigger={(props) => <button type="button" className="btn top__faults" {...props} onClick={(event) => { onJump(faults[0]); if (faults.length > 1) props.onClick(event) }}><CircleAlert size={16} aria-hidden />{t.toFix(faults.length)}</button>} />)}
        {tight ? <IconButton label={t.test} icon={Play} aria-pressed={testing} onClick={onTest} /> : <Button icon={Play} onClick={onTest} aria-pressed={testing}>{t.test}</Button>}
        {!locked && !viewed && <Button variant="primary" busy={busy} disabled={!!live && !changed} onClick={() => void publish()}>{busy ? t.publishing : live && !changed ? t.published : t.publish}</Button>}
        <Menu items={items} trigger={(props) => <IconButton label={t.more} icon={Ellipsis} {...props} />} />
      </div>
      {file.input}
      <HistoryDialog open={dialog === 'history'} onClose={() => setDialog(null)} versions={editor.versions} live={live?.version ?? null} canRestore={!locked} onLook={(version) => { setDialog(null); onView(version) }} onRestore={(version) => { setDialog(null); onView(null); onImport(version.spec); toast(t.restoredVersion(version.version)) }} />
      <JsonDialog open={dialog === 'json'} onClose={() => setDialog(null)} spec={spec} onApply={(next) => { onImport(next); setDialog(null) }} />
      <Dialog open={dialog === 'conflict'} onClose={() => setDialog(null)} title={t.conflictTitle} footer={<><Button onClick={() => { setDialog(null); void editor.resolve(false) }}>{t.takeTheirs}</Button><Button variant="primary" onClick={() => { setDialog(null); void editor.resolve(true) }}>{t.keepMine}</Button></>}>
        <p className="muted">{t.conflictText}</p></Dialog>
      {editor.restored && <Restored />}
    </header>
  )
}
/** Says once that unsaved work came back. */
function Restored() {
  const t = useMessages(M)
  const { toast } = useFeedback()
  const said = useRef(false)
  useEffect(() => { if (!said.current) { said.current = true; toast(t.restored) } }, [toast, t])
  return null
}
