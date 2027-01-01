/** The flow editor and its drafts: no work is lost, and no draft of somebody else is overwritten without a decision. */
import assert from 'node:assert/strict'
import { afterEach, beforeEach, mock, test } from 'node:test'
import { open } from './panel.mjs'

const tab = open('/')
// The timers of the editor hang on `window`; going through the globals lets the tests move the clock.
for (const name of ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval']) window[name] = (...args) => globalThis[name](...args)
// What react-dom asks a window for while it commits.
window.HTMLIFrameElement = class {}
globalThis.IS_REACT_ACT_ENVIRONMENT = true
const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { useEditor, draftStore } = await tab.load('pages/flows/editor.ts')
const { Editor } = await tab.load('pages/words/editor.tsx')
const { FeedbackProvider } = await tab.load('ui/index.tsx')

const KEY = 'dmtrigger-draft:f'
const doc = (name) => ({ schema: 1, id: 'f', name, triggers: [], nodes: { start: { type: 'start', next: '' } } })
const stored = () => JSON.parse(localStorage.getItem(KEY) ?? 'null')
const error = { code: 'x', message: '', details: [] }
const reply = (status, data) => new Response(JSON.stringify(status < 400 ? { ok: true, data } : { ok: false, error }), { status })

/** One draft behind `If-Match`. `faults` take the next writes one by one; `puts` lists name and base of every write. */
let server
beforeEach(() => {
  mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  localStorage.clear()
  let count = 0
  server = {
    puts: [], faults: [],
    write(spec) { this.draft = spec; this.revision = `r${++count}` },
    flow() { return { id: 'f', revision: this.revision, updated_at: 100 + count, status: 'draft', active_version: null, draft: this.draft, issues: [] } },
  }
  server.write(doc('A'))
  globalThis.fetch = async (url, init = {}) => {
    if (init.method !== 'PUT') return reply(200, String(url).endsWith('/versions') ? [] : server.flow())
    const spec = JSON.parse(init.body), match = new Headers(init.headers).get('If-Match')
    server.puts.push([spec.name, match])
    const take = () => { if (match !== server.revision) return reply(409); server.write(spec); return reply(200, server.flow()) }
    return (server.faults.shift() ?? ((go) => go()))(take, spec)
  }
})
const mounted = []
afterEach(async () => {
  for (const editor of mounted.splice(0)) await editor.leave()
  mock.timers.reset()
})

const down = () => { throw new TypeError('offline') }
const lost = (take) => { take(); throw new TypeError('the answer got lost') }
const failed = (take) => { take(); return reply(502) }
const held = () => {
  let release
  const fault = (take) => new Promise((done) => { release = () => done(take()) })
  return { fault, release: () => release() }
}

const settle = async () => { for (let turn = 0; turn < 20; turn++) await new Promise(setImmediate) }
const run = (work) => act(async () => { await work?.(); await settle() })
const wait = (ms) => run(() => mock.timers.tick(ms))

/** Mounts the real hook on what the server has now, as after loading the page. It draws nothing, so a bare node is enough. */
function mount() {
  const editor = {}
  const loaded = { flow: server.flow(), versions: [] }
  function Probe() { Object.assign(editor, useEditor(loaded, false)); return null }
  const node = { nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
  const root = createRoot({ ...node, ownerDocument: null, addEventListener() {} })
  act(() => root.render(createElement(Probe)))
  let there = true
  editor.leave = async () => { if (there) { there = false; await run(() => root.unmount()) } }
  editor.type = (name) => run(() => editor.edit((spec) => ({ ...spec, name })))
  mounted.push(editor)
  return editor
}

test('an overtaken backup stays a conflict over every reload and is not sent', async () => {
  // The number is the base of a backup that an older panel wrote.
  for (const base of ['r0', 7]) {
    localStorage.setItem(KEY, JSON.stringify({ base, spec: doc('mine') }))
    server.puts.length = 0
    for (let load = 0; load < 3; load++) {
      const editor = mount()
      await wait(200)
      assert.deepEqual([editor.save, editor.spec.name, stored().base], ['conflict', 'mine', base])
      await wait(5000)
      await editor.leave()
      assert.deepEqual([server.puts, stored().base], [[], base])
    }
  }
  const editor = mount()
  await run(() => editor.resolve(true))
  assert.deepEqual([server.puts, editor.save, stored()], [[['mine', server.puts[0][1]]], 'saved', null])
  assert.equal(server.draft.name, 'mine')
})

test('a draft that was taken over is not overwritten by way of an earlier save', async () => {
  const editor = mount()
  await editor.type('B')
  await wait(1000)
  const b = server.draft
  server.write(doc('C'))
  await run(() => editor.refresh())
  assert.equal(editor.spec.name, 'C')
  server.write(b)
  await editor.type('D')
  await wait(1000)
  assert.deepEqual([editor.save, server.draft.name, server.puts], ['conflict', 'B', [['B', 'r1'], ['D', 'r3']]])
})

test('a confirmed save is not taken for one in doubt', async () => {
  const editor = mount()
  await editor.type('B')
  await wait(1000)
  const b = server.draft
  server.write(doc('C'))
  server.write(b)
  await editor.type('D')
  await wait(1000)
  assert.deepEqual([editor.save, server.draft.name, server.puts.length], ['conflict', 'B', 2])
})

test('taking the other draft forgets a write that never answered', async () => {
  const editor = mount()
  server.faults = [lost]
  await editor.type('B')
  await wait(1000)
  const b = server.draft
  server.write(doc('C'))
  await run(() => editor.refresh())
  await run(() => editor.resolve(false))
  server.write(b)
  await editor.type('D')
  await wait(1000)
  assert.deepEqual([editor.save, server.draft.name, server.puts.length], ['conflict', 'B', 2])
})

test('a refused write leaves nothing to take for its own', async () => {
  const editor = mount()
  let sent
  server.faults = [(_, spec) => { sent = spec; return reply(422) }]
  await editor.type('B')
  await wait(1000)
  assert.equal(editor.save, 'refused')
  // Somebody else saves the very document that was refused here.
  server.write(sent)
  await editor.type('C')
  await wait(1000)
  assert.deepEqual([editor.save, server.draft.name, server.puts.length], ['conflict', 'B', 2])
})

test('a write that may have landed is recognised, whether the answer got lost or the server failed', async () => {
  for (const fault of [lost, failed]) {
    server.write(doc('A'))
    server.puts.length = 0
    const editor = mount()
    server.faults = [fault]
    await editor.type('B')
    await wait(1000)
    await editor.type('B2')
    await wait(1000)
    assert.deepEqual([editor.save, server.draft.name, server.puts.map(([name]) => name)], ['saved', 'B2', ['B', 'B2', 'B2']])
    await editor.leave()
  }
})

test('the late answer of an editor that was left does not remove the work of the next one', async () => {
  const slow = held()
  server.faults = [slow.fault, down, down]
  const first = mount()
  await first.type('B')
  await wait(1000)
  await first.leave()
  const second = mount()
  await second.type('C')
  await wait(1000)
  assert.equal(second.save, 'offline')
  await second.leave()
  await run(slow.release)
  assert.equal(server.draft.name, 'B')
  assert.equal(stored().spec.name, 'C')
  assert.equal(mount().spec.name, 'C')
})

test('a late answer clears its own backup, also after newer typing', async () => {
  const slow = held()
  server.faults = [slow.fault]
  const editor = mount()
  await editor.type('B')
  await wait(1000)
  await editor.type('C')
  await editor.leave()
  assert.equal(stored().spec.name, 'C')
  await run(slow.release)
  assert.deepEqual([server.draft.name, stored()], ['C', null])
})

test('a backup is cleared by the editor that owns it or by one that has saved exactly it', async () => {
  const [one, two] = ['one', 'two'].map((owner) => draftStore(localStorage, 'f', owner))
  const work = (name) => ({ base: 'r1', spec: doc(name) })
  one.write(work('X'))
  two.saved(doc('Y'), null)
  two.saved(doc('Y'), work('Z'))
  assert.deepEqual([stored().spec.name, stored().owner], ['X', 'one'])
  two.saved(doc('X'), null)
  assert.equal(stored(), null)
  two.write(work('X'))
  two.saved(doc('Y'), work('Z'))
  assert.deepEqual([stored().spec.name, stored().owner], ['Z', 'two'])
  two.saved(doc('Y'), null)
  assert.equal(stored(), null)
  one.saved(doc('Y'), work('Z'))
  assert.equal(stored().owner, 'one')
})

test('a save that is quicker than the backup timer leaves no backup behind', async () => {
  const editor = mount()
  await editor.type('B')
  await run(() => editor.flush())
  await wait(200)
  assert.deepEqual([editor.save, stored()], ['saved', null])
  await editor.leave()
  const next = mount()
  await wait(5000)
  assert.deepEqual([next.restored, server.puts.length], [false, 1])
})

/** The names of the drafts that wait in this browser for flow `f`, whichever window left them. */
const waiting = () => Array.from({ length: localStorage.length }, (_, at) => localStorage.key(at))
  .filter((name) => name === KEY || name.startsWith(`${KEY}#`)).map((name) => JSON.parse(localStorage.getItem(name)).spec.name).sort()
const clock = (t) => { let now = 0; t.mock.method(Date, 'now', () => ++now) }
const work = (name, base = 'r1') => ({ base, spec: doc(name) })

test('a window that takes a newer draft does not delete the offline work of another one', async () => {
  const clean = mount()
  const other = mount()
  server.faults = [down, down]
  await other.type('offline')
  await wait(1000)
  await other.leave()
  server.write(doc('agent'))
  await run(() => clean.refresh())
  assert.equal(clean.spec.name, 'agent')
  await clean.leave()
  const again = mount()
  assert.deepEqual([again.spec.name, again.save], ['offline', 'conflict'])
})

test('two windows keep their unsaved work apart, and each is offered until restored or declined', async (t) => {
  clock(t)
  const [one, two] = [mount(), mount()]
  server.faults = [down, down]
  await one.type('first')
  await wait(200)
  await two.type('second')
  await wait(200)
  await one.leave()
  await two.leave()
  assert.deepEqual(waiting(), ['first', 'second'])
  server.write(doc('agent'))
  const third = mount()
  assert.deepEqual([third.spec.name, third.save], ['second', 'conflict'])
  await run(() => third.resolve(false))
  await third.leave()
  assert.deepEqual(waiting(), ['first'])
  const fourth = mount()
  assert.deepEqual([fourth.spec.name, fourth.save], ['first', 'conflict'])
  await run(() => fourth.resolve(true))
  assert.deepEqual([server.draft.name, waiting()], ['first', []])
})

test('a restored draft moves to the window that shows it, and one the server has already is dropped', async () => {
  localStorage.setItem(KEY, JSON.stringify(work('A')))
  localStorage.setItem(`${KEY}#gone`, JSON.stringify({ ...work('unsaved'), owner: 'gone', at: 5 }))
  const editor = mount()
  assert.deepEqual([editor.spec.name, editor.restored, waiting()], ['unsaved', true, ['unsaved']])
  await editor.type('more')
  await wait(1000)
  assert.deepEqual([server.draft.name, waiting()], ['more', []])
})

test('a flow keeps five backups at most, and the oldest go first', (t) => {
  clock(t)
  // The one of an earlier version has no time, so it counts as the oldest.
  localStorage.setItem(KEY, JSON.stringify(work('old')))
  localStorage.setItem('dmtrigger-draft:g', JSON.stringify(work('another flow')))
  for (let at = 1; at <= 7; at++) draftStore(localStorage, 'f', `w${at}`).write(work(`work${at}`))
  assert.deepEqual(waiting(), ['work3', 'work4', 'work5', 'work6', 'work7'])
  assert.ok(localStorage.getItem('dmtrigger-draft:g'))
})

test('a storage that refuses everything stops nothing', () => {
  const refuse = () => { throw new Error('quota') }
  const store = draftStore({ get length() { return refuse() }, key: refuse, getItem: refuse, setItem: refuse, removeItem: refuse }, 'f', 'w')
  assert.equal(store.newest(() => true), null)
  store.claim([KEY, work('B')], () => false)
  store.write(work('B'))
  store.saved(doc('B'), work('C'))
  store.write(null)
})

test('a choice to keep mine that fails leaves the conflict open, and nothing is sent until it is made again', async () => {
  const editor = mount()
  server.write(doc('theirs'))
  await editor.type('mine')
  await wait(1000)
  assert.equal(editor.save, 'conflict')
  let refuse
  server.faults = [() => new Promise((_, reject) => { refuse = () => reject(new TypeError('offline')) })]
  let choice
  await run(() => { choice = assert.rejects(editor.resolve(true)) })
  // Typed while the choice is on its way: the save of this waits behind it.
  await editor.type('mine too')
  await wait(1000)
  await run(() => { refuse(); return choice })
  await wait(5000)
  await run(async () => assert.equal(await editor.publish(), 'unsaved'))
  assert.deepEqual([editor.save, server.draft.name, server.puts.length], ['conflict', 'theirs', 2])
  assert.deepEqual([stored().spec.name, stored().base], ['mine too', 'r1'])
  // This one arrives and only its answer is lost.
  server.faults = [lost]
  await run(() => assert.rejects(editor.resolve(true)))
  await editor.type('mine at last')
  await wait(5000)
  assert.deepEqual([editor.save, server.draft.name, server.puts.length, stored().spec.name], ['conflict', 'mine too', 3, 'mine at last'])
  await run(async () => assert.equal(await editor.resolve(true), true))
  assert.deepEqual([editor.save, server.draft.name, stored()], ['saved', 'mine at last', null])
})

test('a window whose backup another one has taken over does not write over it', () => {
  const [one, two] = ['one', 'two'].map((owner) => draftStore(localStorage, 'f', owner))
  localStorage.setItem(KEY, JSON.stringify(work('old')))
  one.write(work('first'))
  two.claim([`${KEY}#one`, work('first')], () => true)
  one.write(work('second'))
  one.write(work('third'))
  assert.deepEqual(waiting(), ['first', 'old', 'third'])
  one.write(null)
  assert.deepEqual(waiting(), ['first', 'old'])
})

test('a flow runs also when the list of versions lacks the published one', () => {
  assert.equal(mount().running, false)
  const flow = server.flow.bind(server)
  server.flow = () => ({ ...flow(), status: 'live', active_version: 2 })
  const editor = mount()
  assert.deepEqual([editor.live, editor.running], [null, true])
})

/* ---------- the form of a code word ---------- */

/** As much of a document as React needs to draw the form and its question. */
function drawing() {
  class Element {
    constructor(nodeType, name, extra) { Object.assign(this, { nodeType, nodeName: name, tagName: name, ownerDocument: doc, childNodes: [], parentNode: null, style: { setProperty() {} }, namespaceURI: 'http://www.w3.org/1999/xhtml' }, extra) }
    addEventListener() {}
    removeEventListener() {}
    setAttribute() {}
    removeAttribute() {}
    querySelector() { return null }
    showModal() { this.open = true }
    close() { this.open = false }
    appendChild(child) { return this.insertBefore(child, null) }
    insertBefore(child, before) {
      child.parentNode?.removeChild(child)
      this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, child)
      child.parentNode = this
      return child
    }
    removeChild(child) { this.childNodes.splice(this.childNodes.indexOf(child), 1); child.parentNode = null; return child }
    get firstChild() { return this.childNodes[0] ?? null }
    get textContent() { return this.nodeType === 3 ? this.nodeValue : this.childNodes.map((child) => child.textContent).join('') }
    set textContent(value) { this.childNodes = []; if (value !== '') this.appendChild(doc.createTextNode(String(value))) }
  }
  const doc = {
    nodeType: 9, activeElement: null, documentElement: {}, addEventListener() {}, removeEventListener() {}, querySelector: () => null,
    createElement: (name) => new Element(1, name.toUpperCase()), createElementNS: (_space, name) => new Element(1, name),
    createTextNode: (value) => new Element(3, '#text', { nodeValue: value }), createComment: () => new Element(8, '#comment', { nodeValue: '' }),
  }
  return doc
}

/** A screen for the code word `job`. `answers` take the next requests of a method one by one; without one the server
 *  has no such word, or `existing` when it is given. `moves` lists where the tab was sent. */
function wordForm(t, existing) {
  const before = { location: window.location, document: window.document }
  const moves = []
  window.location = {
    href: 'https://panel.example/', origin: 'https://panel.example', pathname: '/', search: '', replace: (to) => moves.push(to),
    get hash() { return '' }, set hash(to) { moves.push(to) },
  }
  window.document = drawing()
  sessionStorage.clear()
  const answers = { GET: [], PUT: [] }
  globalThis.fetch = async (_url, init = {}) => {
    const next = answers[init.method ?? 'GET'].shift()
    return next ? next() : existing ? reply(200, existing) : reply(404)
  }
  const roots = []
  t.after(async () => {
    for (const root of roots) await run(() => root.unmount())
    Object.assign(window, before)
    sessionStorage.clear()
  })
  const show = async (newWord) => {
    const container = window.document.createElement('div')
    const root = createRoot(container)
    roots.push(root)
    await run(() => root.render(createElement(FeedbackProvider, null, createElement(Editor, { id: 'job', newWord }))))
    const all = (node = container) => [node, ...node.childNodes.flatMap(all)]
    const props = (node) => node[Object.keys(node).find((key) => key.startsWith('__reactProps'))] ?? {}
    const button = (label) => all().find((node) => node.nodeName === 'BUTTON' && node.textContent === label)
    const fields = (name) => all().filter((node) => node.nodeName === name)
    // The material is the last of the three-line boxes, and the post numbers are the last input.
    const material = () => fields('TEXTAREA').filter((node) => props(node).rows === 3).at(-1)
    const posts = () => fields('INPUT').at(-1)
    const type = (node, value) => run(() => props(node()).onChange({ target: { value } }))
    return {
      button, props,
      press: (label) => run(() => { assert.ok(button(label), `no button "${label}" in: ${container.textContent}`); props(button(label)).onClick() }),
      material: () => props(material()).value, posts: () => props(posts()).value,
      write: (value) => type(material, value), number: (value) => type(posts, value),
      /** Whether the browser would refuse the person this control. */
      off: (node) => { for (let at = node; at; at = at.parentNode) if ((at === node || at.nodeName === 'FIELDSET') && props(at).disabled) return true; return false },
      controls: () => all(all().find((node) => node.nodeName === 'FORM')).filter((node) => ['BUTTON', 'INPUT', 'TEXTAREA'].includes(node.nodeName)),
      leave: () => run(() => root.unmount()),
    }
  }
  return { answers, moves, show }
}

const wordHeld = () => {
  let release
  const answer = () => new Promise((done) => { release = done })
  return { answer, release: (response) => run(() => release(response)) }
}
const spec = { key: 'job', aliases: ['job'], material: 'Old' }
const existingWord = { key: 'job', active: true, live: true, revision: 'L1', spec, draft: { revision: 'D1', agent: null, spec, issues: [], outdated: false } }
const kept = () => Array.from({ length: sessionStorage.length }, (_, at) => sessionStorage.getItem(sessionStorage.key(at))).join()

test('the whole form of a new word is locked while its first save runs, and only then', async (t) => {
  const { answers, show } = wordForm(t)
  const first = await show('job')
  await first.write('Typed')
  await first.leave()
  // Opened again, so that the button which drops the unsaved changes is there too.
  const form = await show('job')
  const slow = wordHeld()
  answers.PUT.push(slow.answer)
  await form.number('123')
  // Some buttons are off by themselves, such as the one that deletes an empty box.
  const usual = form.controls().filter(form.off).length
  assert.ok(usual < form.controls().length)
  await form.press('Save draft')
  assert.ok(form.controls().length > 20)
  assert.equal(form.controls().every(form.off), true)
  assert.equal(form.off(form.button('Drop them')), true)
  await slow.release(reply(500))
  // The number that was in the field is a chip now, so there is one button more, and it is free like the rest.
  assert.equal(form.controls().filter(form.off).length, usual)
  assert.equal(form.off(form.button('Drop them')), false)
  assert.equal(form.material(), 'Typed')
  assert.match(kept(), /"media_ids":\["123"\]/)

  const old = wordForm(t, existingWord)
  const edited = await old.show()
  old.answers.PUT.push(wordHeld().answer)
  await edited.write('New')
  const before = edited.controls().map(edited.off)
  await edited.press('Save draft')
  assert.equal(edited.props(edited.button('Save draft')).disabled, true)
  assert.deepEqual(edited.controls().map(edited.off), before)
})

test('the current version that arrives after the form was left touches nothing', async (t) => {
  // A new word that somebody else has made meanwhile, and a word that is gone altogether.
  for (const [existing, newWord, late] of [[null, 'job', () => reply(200, existingWord)], [existingWord, undefined, () => reply(404)]]) {
    const { answers, moves, show } = wordForm(t, existing)
    const first = await show(newWord)
    await first.write('Mine')
    answers.PUT.push(() => reply(409))
    await first.press('Save draft')
    const slow = wordHeld()
    answers.GET.push(slow.answer)
    await first.press('Load the current version')
    await first.press('Load it')
    await first.leave()
    const second = await show(newWord)
    await second.write('Written later')
    await slow.release(late())
    assert.match(kept(), /Written later/)
    assert.deepEqual(moves, [])
  }
})
