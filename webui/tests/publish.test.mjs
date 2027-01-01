/** What the flow editor shows after publishing and reloading, when answers come late or not at all. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const say = (text) => ({ type: 'message', blocks: [{ type: 'text', text }] })
const spec = (text, id = 'hello') => ({ schema: 1, id: 'f', name: 'Flow', entry: 'start', triggers: [], nodes: { start: { type: 'start', next: id }, [id]: say(text) } })
const flow = (revision, text, more = {}) => ({ id: 'f', revision, status: 'draft', active_version: null, draft: spec(text), updated_at: 1, ...more })
const version = (number, text) => ({ flow_id: 'f', version: number, spec: spec(text), created_at: 1 })

/** The editor of one flow with no page around it: the hook runs for real, in a component that draws nothing. */
async function editor(t, { versions = [], ...more } = {}) {
  const server = {}
  const tab = open('/', { server })
  Object.assign(window, { setTimeout, clearTimeout, setInterval, clearInterval, HTMLIFrameElement: class {} })
  /** `held[name]` keeps the answers to a request back until the test lets them go. */
  const held = {}
  const real = fetch
  globalThis.fetch = async (url, init) => {
    const answer = await real(url, init)
    await held[`${init?.method ?? 'GET'} ${new URL(url, location.href).pathname}`]
    return answer
  }
  const hold = (name) => { let release; held[name] = new Promise((done) => { release = done }); return () => { delete held[name]; release() } }
  const serves = (now, list = versions) => { server['GET /api/v1/flows/f'] = [200, { ok: true, data: now }]; server['GET /api/v1/flows/f/versions'] = [200, { ok: true, data: list }] }
  const module = await tab.load('pages/flows/editor.ts')
  let hook
  const Probe = () => { hook = module.useEditor({ flow: flow('A', 'a', more), versions }, false); return null }
  const root = createRoot({ nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml', addEventListener() {}, removeEventListener() {}, ownerDocument: { nodeType: 9, addEventListener() {}, removeEventListener() {} } })
  await act(async () => root.render(createElement(Probe)))
  const run = async (work) => { let result; await act(async () => { result = await work() }); return result }
  const write = (text) => run(() => hook.edit((now) => ({ ...now, nodes: { ...now.nodes, hello: say(text) } })))
  const save = (revision, text) => { server['PUT /api/v1/flows/f'] = [200, { ok: true, data: flow(revision, text) }]; return run(() => hook.flush()) }
  const text = () => hook.spec.nodes.hello.blocks[0].text
  // A failed test must not leave an editor behind whose timers write during the next one.
  t.after(() => act(async () => root.unmount()))
  return { server, asked: tab.asked, hold, serves, run, write, save, text, now: () => hook }
}
const answered = () => new Promise((done) => setTimeout(done, 20))

test('a refresh that was answered before a save does not bring the old draft back', async (t) => {
  const e = await editor(t)
  e.serves(flow('A', 'a'))
  const release = e.hold('GET /api/v1/flows/f/versions')
  const refreshing = e.now().refresh()
  await answered()
  await e.write('b')
  await e.save('B', 'b')
  e.serves(flow('B', 'b'))
  await e.run(() => { release(); return refreshing })
  assert.deepEqual([e.text(), e.now().canUndo, e.now().save], ['b', true, 'saved'])
})

test('only the newest refresh is adopted, and a base that keeps moving ends the loading', async () => {
  const { currentLoad } = await open('/').load('pages/flows/editor.ts')
  assert.equal(await currentLoad(async () => 'old', () => 'A', () => false), null)
  let loads = 0
  assert.equal(await currentLoad(async () => ++loads, () => String(loads), () => true), null)
  assert.equal(loads, 4)
})

const blocked = [422, { ok: false, error: { code: 'invalid_flow', message: '', details: [{ path: '/nodes/hello', message: 'gone' }] } }]

test('a refusal of publishing stays with the draft that was sent', async (t) => {
  const e = await editor(t)
  e.server['POST /api/v1/flows/f/publish'] = blocked
  assert.equal(await e.run(() => e.now().publish()), 'refused')
  assert.equal(e.now().problems.length, 1, 'the sent draft carries what the server said')

  await e.write('b')
  await e.save('B', 'b')
  const release = e.hold('POST /api/v1/flows/f/publish')
  const publishing = e.now().publish()
  await answered()
  await e.write('c')
  await e.save('C', 'c')
  assert.equal(await e.run(() => { release(); return publishing }), 'refused')
  assert.deepEqual(e.now().problems, [], 'the corrected draft is not blamed for the old one')
})

test('a published version is shown as live even when the reload fails', async (t) => {
  const e = await editor(t, { agent: { name: 'Bot', at: 1 } })
  e.server['POST /api/v1/flows/f/publish'] = [201, { ok: true, data: version(1, 'a') }]
  assert.equal(await e.run(() => e.now().publish()), 'live')
  const { live, changed, versions, agent } = e.now()
  assert.deepEqual([live?.version, changed, versions.length, agent], [1, false, 1, null])
  assert.ok(e.asked.some(({ name }) => name === 'GET /api/v1/flows/f'), 'it did try to reload')

  // The review dialog publishes by itself and hands the answer over; a draft edited meanwhile is still to be published.
  await e.write('b')
  await e.run(() => e.now().published(version(2, 'a')))
  assert.deepEqual([e.now().live?.version, e.now().changed], [2, true])
})

test('taking the other draft brings the versions it is live with, or changes nothing', async (t) => {
  const e = await editor(t, { versions: [version(1, 'a')], status: 'live', active_version: 1 })
  await assert.rejects(e.run(() => e.now().resolve(false)))
  assert.equal(e.text(), 'a')
  e.serves(flow('B', 'b', { status: 'live', active_version: 2 }), [version(1, 'a'), version(2, 'b')])
  await e.run(() => e.now().resolve(false))
  assert.deepEqual([e.text(), e.now().live?.version, e.now().versions.length, e.now().changed], ['b', 2, 2, false])
})

test('a JSON text made from an earlier draft asks before it replaces the newer one', async () => {
  const { mayApply } = await open('/').load('pages/flows/dialogs.tsx')
  let asked = 0
  const ask = async () => { asked += 1; return false }
  assert.deepEqual([await mayApply(0, 0, ask), asked], [true, 0])
  assert.deepEqual([await mayApply(0, 1, ask), asked], [false, 1])
})

test('a step picker whose step is gone hides nothing instead of failing', async () => {
  const { HIDDEN } = await open('/').load('pages/flows/builder.tsx')
  assert.deepEqual(HIDDEN(spec('a'), { source: 'gone', slot: 'next' }), [])
  assert.deepEqual(HIDDEN(spec('a'), { source: 'start', slot: 'next' }), ['goto', 'public'])
})

test('only the place of a card is layout: a step called ui still counts', async () => {
  const { sameFlow } = await open('/').load('pages/flows/spec.ts')
  assert.equal(sameFlow(spec('a', 'ui'), spec('b', 'ui')), false)
  const moved = spec('a', 'ui')
  moved.nodes.ui.ui = { x: 40, y: 8 }
  moved.nodes.start.ui = { x: 1, y: 2 }
  assert.equal(sameFlow(spec('a', 'ui'), moved), true)
})

test('an edit made after the click on Publish stops it', async (t) => {
  const e = await editor(t)
  await e.write('b')
  e.server['PUT /api/v1/flows/f'] = [200, { ok: true, data: flow('B', 'b') }]
  e.server['POST /api/v1/flows/f/publish'] = [201, { ok: true, data: version(1, 'c') }]
  const release = e.hold('PUT /api/v1/flows/f')
  let saving
  await e.run(() => { saving = e.now().flush() })
  const publishing = e.now().publish()
  await e.write('c')
  e.server['PUT /api/v1/flows/f'] = [200, { ok: true, data: flow('C', 'c') }]
  assert.equal(await e.run(async () => { release(); await saving; return publishing }), 'edited')
  const posts = () => e.asked.filter(({ name }) => name.startsWith('POST')).length
  assert.equal(posts(), 0)
  // The second press is for what is on the screen now.
  assert.equal(await e.run(() => e.now().publish()), 'live')
  assert.equal(posts(), 1)
})

/** Another window has published `b` meanwhile; this one, still with version 1 live, has gone back to `a` and conflicts. */
async function overtaken(t) {
  const e = await editor(t, { versions: [version(1, 'a')], status: 'live', active_version: 1 })
  const theirs = { status: 'live', active_version: 2 }
  e.serves(flow('B', 'b', theirs), [version(1, 'a'), version(2, 'b')])
  e.server['PUT /api/v1/flows/f'] = [409, { ok: false, error: { code: 'conflict', message: '', details: [] } }]
  await e.write('x')
  await e.run(() => e.now().flush())
  assert.equal(e.now().save, 'conflict')
  await e.write('a')
  e.server['PUT /api/v1/flows/f'] = [200, { ok: true, data: flow('C', 'a', theirs) }]
  return e
}

test('keeping your draft shows the version that is live by now', async (t) => {
  const e = await overtaken(t)
  await e.run(() => e.now().resolve(true))
  await e.run(answered)
  const { live, changed, versions, save } = e.now()
  assert.deepEqual([e.text(), save, live?.version, changed, versions.length], ['a', 'saved', 2, true, 2])
})

test('a version list that comes late does not take back a newer publication', async (t) => {
  const e = await overtaken(t)
  const release = e.hold('GET /api/v1/flows/f/versions')
  await e.run(() => e.now().resolve(true))
  await e.run(() => e.now().published(version(3, 'a')))
  await e.run(async () => { release(); await answered() })
  assert.deepEqual([e.now().live?.version, e.now().changed], [3, false])
})

test('work typed while the other draft is loading is not replaced by it', async (t) => {
  const e = await overtaken(t)
  const release = e.hold('GET /api/v1/flows/f/versions')
  let choosing
  await e.run(() => { choosing = e.now().resolve(false) })
  await e.write('y')
  assert.equal(await e.run(() => { release(); return choosing }), false)
  assert.deepEqual([e.text(), e.now().canUndo, e.now().save], ['y', true, 'conflict'])
  await e.run(() => new Promise((done) => setTimeout(done, 250)))
  assert.equal(JSON.parse(localStorage.getItem('dmtrigger-draft:f')).spec.nodes.hello.blocks[0].text, 'y', 'it waits in this browser')
  // Chosen again with nothing typed meanwhile.
  assert.equal(await e.run(() => e.now().resolve(false)), true)
  assert.equal(e.text(), 'b')
})

test('keeping your draft is not taken for done when the save does not land', async (t) => {
  const e = await overtaken(t)
  e.server['PUT /api/v1/flows/f'] = [500, { ok: false, error: { code: 'x', message: 'broken', details: [] } }]
  await assert.rejects(e.run(() => e.now().resolve(true)), /broken/)
  e.server['PUT /api/v1/flows/f'] = [409, { ok: false, error: { code: 'conflict', message: '', details: [] } }]
  assert.equal(await e.run(() => e.now().resolve(true)), false, 'saved by somebody else again: ask again')
  e.server['PUT /api/v1/flows/f'] = [200, { ok: true, data: flow('C', 'a') }]
  assert.equal(await e.run(() => e.now().resolve(true)), true)
})

test('the conflict window stays while the choice is being carried out', async () => {
  const { ConflictFrame } = await open('/').load('pages/flows/builder.tsx')
  const labels = { title: 'Changed', text: 'Choose', mine: 'Keep mine', theirs: 'Take the other one' }
  const frame = (busy, failure = null) => {
    const pressed = []
    const dialog = ConflictFrame({ open: true, labels, busy, failure, onClose: () => pressed.push('close'), onResolve: (mine) => pressed.push(mine) })
    const buttons = dialog.props.footer.props.children
    // The cross, Escape and a click beside the window all go through `onClose` of the dialog.
    dialog.props.onClose()
    // A browser sends no click to a disabled button.
    for (const button of buttons) if (!button.props.disabled) button.props.onClick()
    return { pressed, off: buttons.map((button) => !!(button.props.disabled || button.props.busy)), html: renderToStaticMarkup(createElement(ConflictFrame, { open: true, labels, busy, failure, onClose() {}, onResolve() {} })) }
  }
  assert.deepEqual([frame(null).pressed, frame(null).off], [['close', false, true], [false, false]])
  assert.deepEqual([frame('theirs').pressed, frame('theirs').off], [[], [true, true]])
  assert.ok(!frame(null).html.includes('role="alert"'))
  const { html } = frame(null, 'No connection')
  assert.ok(html.includes('role="alert"') && html.includes('No connection'), html)
})
