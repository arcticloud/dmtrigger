/** The code words without the screen: the list filter, the key of a new word, edits of a spec and what a draft changes. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

globalThis.IS_REACT_ACT_ENVIRONMENT = true

const model = () => open('/').load('pages/words/model.ts')
const item = (key, extra) => ({ key, live: true, active: true, words: [key], greeting: '', button: '', links: [], draft: null, updated_at: 1, ...extra })

test('the list is searched by word, key and text, filtered and sorted by the last change', async () => {
  const { filterWords } = await model()
  const items = [
    item('job', { words: ['работа', 'ещё'], updated_at: 1 }),
    item('off', { active: false, greeting: 'Hello there', updated_at: 3 }),
    item('new', { live: false, active: null, updated_at: 2, draft: { agent: null } }),
    item('bot', { links: ['https://example.com/Guide'], updated_at: 4, draft: { agent: { name: 'helper', at: 1 } } }),
  ]
  const keys = (query, filter) => filterWords(items, query, filter).map((found) => found.key)
  assert.deepEqual(keys('', 'all'), ['bot', 'off', 'new', 'job'])
  assert.deepEqual([keys('', 'on'), keys('', 'off'), keys('', 'waiting')], [['bot', 'job'], ['off'], ['bot']])
  assert.deepEqual([keys('ЕЩЕ', 'all'), keys('hello', 'all'), keys('guide', 'all'), keys('job', 'all')], [['job'], ['off'], ['bot'], ['job']])
})

test('a key is proposed from the word, in latin letters and free of the others', async () => {
  const { proposeKey, KEY_PATTERN, ownerOf } = await model()
  assert.equal(proposeKey('Чек лист', new Set()), 'chek-list')
  assert.equal(proposeKey('guide', new Set(['guide', 'guide-2'])), 'guide-3')
  for (const word of ['я', '🔥', 'ь', 'x'.repeat(80), 'ё-моё!']) assert.match(proposeKey(word, new Set()), KEY_PATTERN)
  assert.equal(ownerOf('ЕЩЁ!', [item('job', { words: ['еще'] })]).key, 'job')
})

test('an edit writes its own key only and keeps what else the spec holds', async () => {
  const { setItem, setButton, splitPasted } = await model()
  const spec = { key: 'job', profile: 'relaxed', greetings: ['a'], material_buttons: [{ title: 'Get', url: 'https://a.example', extra: 1 }] }
  assert.deepEqual(setItem(spec, 'greetings', 2, 'c'), { ...spec, greetings: ['a', '', 'c'] })
  assert.deepEqual(setItem(setItem(spec, 'greetings', 5, 'x'), 'greetings', 5, '').greetings, ['a', '', '', '', '', ''])
  assert.deepEqual(setItem(spec, 'greetings', 4, '').greetings, ['a'])
  assert.deepEqual(setButton(spec, 0, { title: 'Take' }).material_buttons, [{ title: 'Take', url: 'https://a.example', extra: 1 }])
  assert.equal(setButton(spec, 0, {}).profile, 'relaxed')
  assert.deepEqual(splitPasted('one\r\ntwo\n'), ['one', 'two'])
  assert.deepEqual(splitPasted('one\nstill one\n\ntwo'), ['one\nstill one', 'two'])
  assert.deepEqual(splitPasted('one\n\nstill one\n\n\ntwo'), ['one\n\nstill one', 'two'])
})

test('a draft is compared field by field, and one removed text is not twenty changes', async () => {
  const { diffSpecs, linkChanges } = await model()
  const live = { key: 'job', aliases: ['job'], greetings: ['a', 'b', 'c'], material: 'See https://old.example/x.', material_buttons: [{ title: 'Get', url: 'https://same.example' }] }
  const draft = { ...live, greetings: ['a', 'c ', 'd'], material: 'See (https://new.example/y)', profile: 'strict', media_ids: [] }
  assert.deepEqual(diffSpecs(live, draft), [
    { field: 'greetings', list: true, rows: [{ number: 2, before: 'b', after: null }, { number: 3, before: null, after: 'd' }] },
    { field: 'material', list: false, rows: [{ number: 1, before: 'See https://old.example/x.', after: 'See (https://new.example/y)' }] },
  ])
  assert.deepEqual(linkChanges(live, draft), { added: ['https://new.example/y'], removed: ['https://old.example/x'] })
  const front = diffSpecs(live, { ...live, greetings: ['new', 'a', 'b', 'c'] })
  assert.deepEqual(front[0].rows, [{ number: 1, before: null, after: 'new' }])
  assert.deepEqual(diffSpecs(null, { key: 'job', aliases: ['job', 'jobs'] }), [{ field: 'aliases', list: false, rows: [],
    chips: { before: [], after: [{ value: 'job', mark: 'added' }, { value: 'jobs', mark: 'added' }] } }])
  assert.deepEqual(linkChanges(null, live).added, ['https://old.example/x', 'https://same.example'])
})

test('words and posts are compared one by one, their order matters for the main word only', async () => {
  const { diffSpecs } = await model()
  const live = { key: 'job', aliases: ['guide', 'blue', 'green'], media_ids: ['1', '2'] }
  const [joined, ...rest] = diffSpecs(live, { ...live, aliases: ['guide', 'blue, green'] })
  assert.deepEqual([joined.field, rest], ['aliases', []])
  assert.deepEqual(joined.chips, {
    before: [{ value: 'guide' }, { value: 'blue', mark: 'removed' }, { value: 'green', mark: 'removed' }],
    after: [{ value: 'guide' }, { value: 'blue, green', mark: 'added' }],
  })
  assert.deepEqual(diffSpecs(live, { ...live, aliases: ['guide', 'green', 'blue'], media_ids: ['2', '1'] }), [])
  const [main] = diffSpecs(live, { ...live, aliases: ['blue', 'guide', 'green'] })
  assert.deepEqual(main.chips, {
    before: [{ value: 'guide', main: true }, { value: 'blue' }, { value: 'green' }],
    after: [{ value: 'blue', main: true }, { value: 'guide' }, { value: 'green' }],
  })
  assert.deepEqual(diffSpecs(live, { ...live, media_ids: ['1, 2'] })[0].chips.after, [{ value: '1, 2', mark: 'added' }])
})

test('the text and the address of a button stay two values', async () => {
  const { diffSpecs } = await model()
  const spec = (title, url) => ({ key: 'job', material_buttons: [{ title, url }] })
  const rows = (before, after) => diffSpecs(before, after)[0]?.rows
  assert.deepEqual(rows(null, spec(' Get\nit ', 'https://a.example ')), [{ number: 1, before: null, after: { title: 'Get\nit', url: 'https://a.example' } }])
  assert.deepEqual(rows(spec('Get\nit', 'https://a.example'), spec('Get', 'it\nhttps://a.example')),
    [{ number: 1, before: { title: 'Get\nit', url: 'https://a.example' }, after: { title: 'Get', url: 'it\nhttps://a.example' } }])
  assert.equal(rows(spec('Get', 'https://a.example'), spec('Get ', 'https://a.example')), undefined)
})

test('the address of a button is a link as written, punctuation is cut only in prose', async () => {
  const { links, linkChanges } = await model()
  const spec = (url) => ({ key: 'job', material: 'Read https://b.example/x! Now.', material_buttons: [{ title: 'Go', url }] })
  assert.deepEqual(links(spec(' https://a.example/go! ')), ['https://b.example/x', 'https://a.example/go!'])
  assert.deepEqual(links(spec('https://a.example/(x))')), ['https://b.example/x', 'https://a.example/(x))'])
  assert.deepEqual(links(spec('a.example')), ['https://b.example/x'])
  assert.deepEqual(linkChanges(spec('https://a.example/go'), spec('https://a.example/go.')), { added: ['https://a.example/go.'], removed: ['https://a.example/go'] })
})

test('the rules of a word decide how many boxes its texts get, and an unknown profile is not taken for one', async () => {
  const { profileOf, variantLimits, diffSpecs } = await model()
  const names = [undefined, ' Strict', "classic", 'relaxed', 'DEFAULT', 'soft', '', 'constructor', null, 5]
  assert.deepEqual(names.map((profile) => profileOf({ key: 'job', profile })),
    ['strict', 'strict', 'strict', 'relaxed', 'relaxed', null, null, null, null, null])
  assert.deepEqual(variantLimits('relaxed'), { greetings: { shown: 1, max: 20 }, comment_replies: { shown: 0, max: 15 } })
  assert.deepEqual(variantLimits('strict'), { greetings: { shown: 20, max: 20 }, comment_replies: { shown: 10, max: 15 } })
  assert.deepEqual(variantLimits(null), variantLimits('strict'))
  assert.deepEqual(diffSpecs({ key: 'job' }, { key: 'job', profile: 'constructor' })[0].rows, [{ number: 1, before: 'strict', after: 'constructor' }])
  assert.deepEqual(diffSpecs({ key: 'job', profile: 'default' }, { key: 'job', profile: 'relaxed' }), [])
})

test('what the server says is recognised and finds its field', async () => {
  const { parseIssue, inForm, at } = await model()
  const read = (message) => Object.values(parseIssue({ path: '', message }))
  assert.deepEqual(read("alias 'x' already belongs to word 'job'"), ['taken', 'x', 'job'])
  assert.deepEqual(read("text repeats word 'job': 'hi, it\\'s me' (anti-spam rule)").slice(0, 2), ['repeats', 'job'])
  assert.deepEqual(read('greeting_button: 23 chars > 20'), ['long', '23', '20'])
  assert.deepEqual(read('greetings: exactly 20 variants (anti-spam rule)')[0], 'greetingCount')
  assert.deepEqual(read("comment_replies[3]: must tell to write 'гайд' in DM as the fallback").slice(0, 2), ['fallback', 'гайд'])
  assert.deepEqual(read('greetings[0]: empty')[0], 'empty')
  assert.deepEqual(read('something new'), ['other', 'something new', ''])
  assert.deepEqual(['/greetings/3', '/material_buttons/0/url', '/aliases', '/texts', '/key', '/profile'].map(inForm), [true, true, true, true, false, false])
  assert.equal(at({ material_buttons: [{ url: 'u' }] }, '/material_buttons/0/url'), 'u')
  assert.equal(at({}, '/material_buttons/0/url'), undefined)
})

test('what was typed while a save was on its way stays on top of the saved draft', async () => {
  const { afterSave, sameSpec } = await model()
  const sent = { key: 'job', material: 'one' }
  const saved = { spec: { material: 'one', key: 'job' }, revision: 'r2', live: 'l' }
  assert.equal(afterSave(sent, sent, saved), saved)
  assert.equal(afterSave(sent, { key: 'job', material: 'one' }, saved), saved)
  assert.deepEqual(afterSave(sent, { key: 'job', material: 'one two' }, saved), { spec: { key: 'job', material: 'one two' }, revision: 'r2', live: 'l' })
  assert.equal(sameSpec({ b: [{ d: 1, c: 2 }], a: 1 }, { a: 1, b: [{ c: 2, d: 1 }] }), true)
  assert.equal(sameSpec({ a: ['x', 'y'] }, { a: ['y', 'x'] }), false)
})

test('a discard names the draft that is on the screen and leaves a local copy that says something else', async () => {
  const answer = (status, code) => [status, status === 200 ? { ok: true, data: { deleted: true } } : { ok: false, error: { code, message: '', details: [] } }]
  const spec = { key: 'job', material: 'saved' }
  const copy = (material) => JSON.stringify({ spec: { material, key: 'job' }, revision: 'r1', live: null })
  const run = async (status, code, material) => {
    const tab = open('/', { session: { 'draft:word:job': copy(material) }, server: { 'DELETE /api/v1/words/job/draft': answer(status, code) } })
    const fetched = globalThis.fetch
    const matches = []
    globalThis.fetch = (url, init) => { matches.push(new Headers(init.headers).get('If-Match')); return fetched(url, init) }
    const { deleteDraft } = await tab.load('pages/words/parts.tsx')
    const outcome = await deleteDraft('job', { revision: 'r1', spec }).catch((error) => error.status)
    return [outcome, matches, [...tab.sessionStorage.kept.keys()].length]
  }
  assert.deepEqual(await run(200, '', 'saved'), ['gone', ['r1'], 0])
  assert.deepEqual(await run(200, '', 'typed later'), ['gone', ['r1'], 1])
  assert.deepEqual(await run(404, 'not_found', 'saved'), ['gone', ['r1'], 0])
  assert.deepEqual(await run(409, 'conflict', 'saved'), ['moved', ['r1'], 1])
  assert.deepEqual(await run(500, 'internal', 'saved'), [500, ['r1'], 1])
})

/* ---------- the form of a word, mounted ---------- */

/** Just enough of a document for react-dom: the form is built for real, and the tests call what it put on its nodes. */
function fakeDocument() {
  class Node {
    constructor(nodeType, nodeName, ownerDocument) {
      Object.assign(this, { nodeType, nodeName, tagName: nodeName, ownerDocument, parentNode: null, childNodes: [], attributes: {},
        namespaceURI: 'http://www.w3.org/1999/xhtml', style: { setProperty() {}, removeProperty() {} }, value: '' })
    }
    get firstChild() { return this.childNodes[0] ?? null }
    get lastChild() { return this.childNodes.at(-1) ?? null }
    get nextSibling() { return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] ?? null }
    get textContent() { return this.nodeType === 3 ? this.nodeValue : this.childNodes.map((child) => child.textContent).join('') }
    set textContent(text) {
      for (const child of [...this.childNodes]) this.removeChild(child)
      if (text !== '') this.appendChild(document.createTextNode(text))
    }
    appendChild(child) { return this.insertBefore(child, null) }
    insertBefore(child, before) {
      child.parentNode?.removeChild(child)
      this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, child)
      child.parentNode = this
      return child
    }
    removeChild(child) { this.childNodes.splice(this.childNodes.indexOf(child), 1); child.parentNode = null; return child }
    setAttribute(name, value) { this.attributes[name] = String(value) }
    removeAttribute(name) { delete this.attributes[name] }
    hasAttribute(name) { return name in this.attributes }
    getAttribute(name) { return this.attributes[name] ?? null }
    addEventListener() {}
    removeEventListener() {}
    showModal() { this.open = true }
    close() { this.open = false }
    focus() {}
    querySelector(name) { return all(this).find((node) => node !== this && node.nodeName === name.toUpperCase()) ?? null }
  }
  const make = (name) => new Node(1, name.toUpperCase(), document)
  const document = Object.assign(new Node(9, '#document', null), {
    createElement: make, createElementNS: (_space, name) => make(name),
    createTextNode: (text) => Object.assign(new Node(3, '#text', document), { nodeValue: text }),
  })
  return document
}
const all = (node) => [node, ...node.childNodes.flatMap(all)]
const propsOf = (node) => node[Object.keys(node).find((name) => name.startsWith('__reactProps$'))] ?? {}

const published = (more = {}) => ({ key: 'job', live: true, active: true, revision: 'l1', spec: { key: 'job', aliases: ['job'], material: 'old' }, draft: null, ...more })
const drafted = (spec, revision = 'd1') => published({ draft: { spec, revision, issues: [], agent: null, outdated: false } })
const good = (data) => [200, { ok: true, data }]
const bad = (status, code) => [status, { ok: false, error: { code, message: '', details: [] } }]
const settle = async () => { for (let turn = 0; turn < 30; turn++) await new Promise(setImmediate) }

/** One tab with the editor of the word `job`. `server` answers, `hold` keeps an answer back until it is let go. */
async function editing(t, word = published(), { session = {} } = {}) {
  const server = { 'GET /api/v1/words/job': good(word) }
  const tab = open('/', { server, session })
  Object.assign(window, { setTimeout: () => 0, clearTimeout() {}, HTMLIFrameElement: class {} })
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
  const held = {}
  const real = fetch
  globalThis.fetch = async (url, init) => {
    const name = `${init?.method ?? 'GET'} ${new URL(url, location.href).pathname}`
    const answer = await real(url, init)
    await held[name]
    return answer
  }
  const hold = (name) => { let release; held[name] = new Promise((done) => { release = done }); return async () => { delete held[name]; await run(release) } }
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const { Editor } = await tab.load('pages/words/editor.tsx')
  const { FeedbackProvider } = await tab.load('ui/index.tsx')
  const run = (work) => act(async () => { await work?.(); await settle() })
  /** A fresh form, as after coming to the page. */
  const mount = async () => {
    const container = fakeDocument().createElement('div')
    const root = createRoot(container)
    let there = true
    const leave = async () => { if (there) { there = false; await run(() => root.unmount()) } }
    t.after(leave)
    await run(() => root.render(createElement(FeedbackProvider, null, createElement(Editor, { id: 'job' }))))
    const nodes = (name) => all(container).filter((node) => node.nodeName === name)
    /** The control under this label. */
    const field = (label) => {
      const id = propsOf(nodes('LABEL').find((node) => node.textContent === label)).htmlFor
      return all(container).find((node) => propsOf(node).id === id)
    }
    const button = (text) => [...nodes('BUTTON'), ...nodes('A')].find((node) => node.textContent === text)
    const fire = (node, name, event = {}) => run(() => propsOf(node)[name](event))
    return {
      leave, field, button, fire, nodes,
      text: () => container.textContent,
      value: (label) => propsOf(field(label)).value,
      type: (label, value) => fire(field(label), 'onChange', { target: { value } }),
      /** Presses a button or a link and says whether the press was refused. */
      press: async (text) => {
        let refused = false
        await fire(button(text), 'onClick', { preventDefault: () => { refused = true } })
        return refused
      },
    }
  }
  const sent = () => tab.asked.filter((request) => request.name.startsWith('PUT ')).map((request) => request.body.spec)
  const copy = () => JSON.parse(tab.sessionStorage.getItem('draft:word:job') ?? 'null')
  return { server, hold, run, mount, sent, copy }
}

const MATERIAL = 'Message with the material', POSTS = 'Only under these posts', ENTER = { key: 'Enter', preventDefault() {} }
const NOT_A_NUMBER = /A post number has digits only/

test('post numbers that were typed and not taken keep the word from being saved', async (t) => {
  const e = await editing(t)
  const form = await e.mount()
  await form.type(MATERIAL, 'new')
  await form.type(POSTS, '123 45x')
  await form.press('Save draft')
  assert.deepEqual(e.sent(), [], 'pressed before the field was left')
  assert.match(form.text(), NOT_A_NUMBER)
  await form.fire(form.field(POSTS), 'onKeyDown', ENTER)
  await form.fire(form.field(POSTS), 'onBlur')
  await form.press('Save draft')
  assert.deepEqual(e.sent(), [])
  assert.match(form.text(), NOT_A_NUMBER)
  assert.equal(form.value(POSTS), '123 45x', 'what was typed stays to be corrected')
})

test('several post numbers at once are added on saving and on leaving the field', async (t) => {
  const e = await editing(t)
  const form = await e.mount()
  await form.type(POSTS, '123 456')
  assert.equal(propsOf(form.button('Save draft')).disabled, false)
  e.server['PUT /api/v1/words/job/draft'] = good(drafted({ key: 'job', aliases: ['job'], material: 'old', media_ids: ['123', '456'] }))
  await form.press('Save draft')
  assert.deepEqual(e.sent().map((spec) => spec.media_ids), [['123', '456']])
  assert.equal(form.value(POSTS), '')
  await form.type(POSTS, ' 456  789\n1\t2 ')
  await form.fire(form.field(POSTS), 'onBlur')
  assert.deepEqual(e.copy().spec.media_ids, ['123', '456', '789', '1', '2'])
})

test('the review is not opened past post numbers that are still in their field', async (t) => {
  const e = await editing(t, drafted({ key: 'job', aliases: ['job'], material: 'new' }))
  const form = await e.mount()
  await form.type(POSTS, '12a')
  assert.equal(await form.press('Review and publish'), true)
  assert.match(form.text(), NOT_A_NUMBER)
  await form.type(POSTS, '12')
  assert.equal(await form.press('Review and publish'), true, 'the number is not in the saved draft yet')
  assert.deepEqual(e.copy().spec.media_ids, ['12'])
  assert.ok(form.button('Save draft'))
})

const PUT = 'PUT /api/v1/words/job/draft'

test('the late answer of a form that was left does not take the work of the next one', async (t) => {
  const e = await editing(t)
  const first = await e.mount()
  await first.type(MATERIAL, 'B')
  e.server[PUT] = good(drafted({ key: 'job', aliases: ['job'], material: 'B' }))
  const release = e.hold(PUT)
  await first.press('Save draft')
  await first.leave()
  const second = await e.mount()
  await second.type(MATERIAL, 'C')
  await second.leave()
  await release()
  assert.equal(e.copy()?.spec.material, 'C')
  assert.equal((await e.mount()).value(MATERIAL), 'C')
})

test('the late answer also leaves the older work of the next form as that form wrote it', async (t) => {
  const e = await editing(t)
  const first = await e.mount()
  await first.type(MATERIAL, 'B')
  e.server[PUT] = good(drafted({ key: 'job', aliases: ['job'], material: 'B' }))
  const release = e.hold(PUT)
  await first.press('Save draft')
  await first.type(MATERIAL, 'B and more')
  await first.leave()
  const second = await e.mount()
  await second.type(MATERIAL, 'A')
  await second.leave()
  const before = e.copy()
  await release()
  assert.deepEqual(e.copy(), before)
})

test('a form that was left still tidies its own copy when the save is answered', async (t) => {
  for (const more of [null, 'B and more']) {
    const e = await editing(t)
    const first = await e.mount()
    await first.type(MATERIAL, 'B')
    e.server[PUT] = good(drafted({ key: 'job', aliases: ['job'], material: 'B' }, 'd2'))
    const release = e.hold(PUT)
    await first.press('Save draft')
    if (more) await first.type(MATERIAL, more)
    await first.leave()
    await release()
    assert.deepEqual(e.copy() && [e.copy().spec.material, e.copy().revision], more && [more, 'd2'])
  }
})

test('a copy that an earlier version of the panel kept is restored', async (t) => {
  const kept = { spec: { key: 'job', aliases: ['job'], material: 'kept' }, revision: null, live: 'l1' }
  const e = await editing(t, published(), { session: { 'draft:word:job': JSON.stringify(kept) } })
  const form = await e.mount()
  assert.equal(form.value(MATERIAL), 'kept')
  assert.match(form.text(), /unsaved changes from last time/)
})

test('nothing can be typed while the current version is on its way, and a failed load lets go', async (t) => {
  const e = await editing(t)
  const form = await e.mount()
  const locked = () => form.nodes('FIELDSET').some((node) => propsOf(node).disabled)
  /** Asks for the current version and confirms it in the dialog. */
  const load = async () => { await form.press('Load the current version'); await form.press('Load it') }
  await form.type(MATERIAL, 'mine')
  e.server[PUT] = bad(409, 'conflict')
  await form.press('Save draft')
  assert.equal(locked(), false)

  e.server['GET /api/v1/words/job'] = bad(500, 'internal')
  let release = e.hold('GET /api/v1/words/job')
  await load()
  assert.equal(locked(), true)
  await release()
  assert.deepEqual([locked(), form.value(MATERIAL)], [false, 'mine'])

  e.server['GET /api/v1/words/job'] = good(published({ revision: 'l2', spec: { key: 'job', aliases: ['job'], material: 'theirs' } }))
  release = e.hold('GET /api/v1/words/job')
  await load()
  assert.equal(locked(), true)
  await release()
  assert.deepEqual([locked(), form.value(MATERIAL)], [false, 'theirs'])
})

const ok = (data) => [200, { ok: true, data }]
const answered = () => new Promise((done) => setTimeout(done, 20))
const SWITCH = 'POST /api/v1/words/job/active', ONE = 'GET /api/v1/words/job'

/** The page of one word with nothing drawn: its hooks run for real, over answers a test can hold back or lose. */
async function switching(t) {
  const word = (active) => ok(item('job', { active, words: ['guide'], results: { started: 0, delivered: 0 } }))
  const server = { [ONE]: word(true), [SWITCH]: word(false) }
  const tab = open('/', { server, session: { 'dmtrigger-key:/': 'one' } })
  Object.assign(window, { setTimeout, clearTimeout, setInterval, clearInterval, HTMLIFrameElement: class {} })
  const held = {}, lost = new Set()
  const real = fetch
  globalThis.fetch = async (url, init) => {
    const name = `${init?.method ?? 'GET'} ${new URL(url, location.href).pathname}`
    const answer = await real(url, init)            // the server has done its part by now
    await held[name]
    if (lost.has(name)) throw new TypeError('the answer is lost')
    return answer
  }
  const hold = (name) => { let release; held[name] = new Promise((done) => { release = done }); return () => { delete held[name]; release() } }
  // The list first: the pieces it shares are then the very ones it draws with.
  const { Row } = await tab.load('pages/words/index.tsx')
  const parts = await tab.load('pages/words/parts.tsx')
  const roots = []
  t.after(() => act(async () => roots.forEach((root) => root.unmount())))
  const mount = async () => {
    const page = {}
    const Probe = () => {
      const found = parts.useWord('job')
      const stateOf = parts.useSwitchState()
      page.data = found.data
      page.shows = found.data && stateOf(found.data)
      return null
    }
    const root = createRoot({ nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml', addEventListener() {}, removeEventListener() {}, ownerDocument: { nodeType: 9, addEventListener() {}, removeEventListener() {} } })
    roots.push(root)
    await act(async () => { root.render(createElement(Probe)); await answered() })
    return page
  }
  const run = async (work) => { let result; await act(async () => { result = await work() }); return result }
  return { tab, server, parts, Row, lost, hold, mount, run, word }
}
const on = { active: true, unknown: false, busy: false }, off = { ...on, active: false }

test('a switch still on its way is followed by the page opened meanwhile, and an older answer does not undo it', async (t) => {
  const p = await switching(t)
  const release = p.hold(SWITCH)
  const sent = p.parts.sendSwitch('job', false)         // pressed in the list
  const page = await p.mount()                          // the server still says: on
  assert.deepEqual(page.shows, { ...off, busy: true })
  const late = p.hold(ONE)
  const slow = await p.mount()                          // asked before the switch ended, answered after it
  await p.run(() => { release(); return sent })
  assert.deepEqual(page.shows, off)
  await p.run(async () => { late(); await answered() })
  assert.deepEqual([slow.data.active, slow.shows], [true, off])
  // Asked afterwards: the server knows better, somebody else may have switched it on again.
  assert.deepEqual((await p.mount()).shows, on)
})

test('when the switch and the check both go unanswered, every screen says that nobody knows', async (t) => {
  const p = await switching(t)
  const page = await p.mount()
  p.server[ONE] = p.word(false)                         // the switch went through
  p.lost.add(SWITCH).add(ONE)
  const result = await p.run(() => p.parts.sendSwitch('job', false))
  assert.equal(result.state, 'unknown')
  assert.deepEqual(page.shows, { active: false, unknown: true, busy: false })

  const [{ FeedbackProvider }, { LangProvider }] = [await p.tab.load('ui/index.tsx'), await p.tab.load('i18n.tsx')]
  const html = renderToStaticMarkup(createElement(LangProvider, null, createElement(FeedbackProvider, null, createElement(p.Row, { item: page.data }))))
  assert.match(html, /We do not know whether it is on/)
  assert.match(html, /Check again/)
  assert.doesNotMatch(html, /role="switch"|>On<|>Off</)

  await assert.rejects(p.run(() => p.parts.checkSwitch('job')))     // still no answer: it stays said
  assert.equal(page.shows.unknown, true)
  // Another key, maybe of another account: what was found with this one is not its business.
  const { setToken } = await p.tab.load('client.ts')
  setToken('two')
  assert.deepEqual(p.parts.switchState(page.data), on)
  setToken('one')
  p.lost.clear()
  await p.run(() => p.parts.checkSwitch('job'))
  assert.deepEqual(page.shows, off)
})
