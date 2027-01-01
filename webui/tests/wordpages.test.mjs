/** The pages of a code word on a screen: what they say about a switched-off word, a lost answer and the way of a person. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { open } from './panel.mjs'

globalThis.IS_REACT_ACT_ENVIRONMENT = true

/* ---------- the pages on a screen ---------- */

/** As much of a document as React needs to draw a page and as a test needs to read it. */
function drawing() {
  class Element {
    constructor(nodeType, name, extra) { Object.assign(this, { nodeType, nodeName: name, tagName: name, ownerDocument: doc, childNodes: [], parentNode: null, style: { setProperty() {} }, namespaceURI: 'http://www.w3.org/1999/xhtml' }, extra) }
    addEventListener() {}
    removeEventListener() {}
    setAttribute(name, value) { this[`@${name}`] = String(value) }
    removeAttribute(name) { delete this[`@${name}`] }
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

let screens
/** The pages and what stands around them, loaded once: after another `open` a load may give a page its own copy of a
 *  context, and the provider around it would not be the one it reads. */
async function loadScreens(tab) {
  const loaded = {}
  for (const file of ['lib/role.tsx', 'ui/index.tsx', 'lib/channel.tsx', 'pages/words/parts.tsx', 'pages/words/review.tsx', 'pages/words/word.tsx']) Object.assign(loaded, await tab.load(file))
  return loaded
}

/** One page inside what a signed-in editor has around it. `lost` makes a request reach the server and lose its answer. */
async function show(t, name, server) {
  const tab = open('/', { server: Object.assign(server, { 'GET /api/v1/me': ok({ name: 'Sam', role: 'editor' }) }) })
  const document = drawing()
  Object.assign(window, { document, setTimeout: () => 0, clearTimeout, HTMLIFrameElement: class {}, location: { origin: 'https://panel.example', href: 'https://panel.example/', pathname: '/', search: '', hash: '' } })
  const lost = new Set()
  const real = fetch
  const served = {}
  globalThis.fetch = async (url, init) => {
    const request = `${init?.method ?? 'GET'} ${new URL(url, 'https://panel.example').pathname}`
    served[request]?.()
    const answer = await real(url, init)
    if (lost.has(request)) throw new TypeError('fetch failed')
    return answer
  }
  screens ??= await loadScreens(tab)
  const { RoleProvider, FeedbackProvider, ChannelProvider } = screens
  const container = document.createElement('div')
  const root = createRoot(container)
  const settle = (work) => act(async () => { work?.(); await new Promise((done) => setTimeout(done, 25)) })
  await settle(() => root.render(createElement(ChannelProvider, { waiting: null },
    createElement(RoleProvider, { waiting: null, outsider: null, onSignOut() {} },
      createElement(FeedbackProvider, null, createElement(screens[name], { id: 'job' }))))))
  await settle()
  t.after(() => act(async () => root.unmount()))
  const all = (node) => [node, ...node.childNodes.flatMap(all)]
  const button = (label) => all(container).find((node) => node.nodeName === 'BUTTON' && node.textContent === label)
  const props = (node) => node[Object.keys(node).find((key) => key.startsWith('__reactProps'))]
  return {
    asked: tab.asked, lost, served, settle, text: () => container.textContent, hash: () => window.location.hash, button,
    find: (test) => all(container).filter(test),
    off: (label) => !!props(button(label)).disabled,
    press: (label) => settle(() => { assert.ok(button(label), `no button "${label}" in: ${container.textContent}`); props(button(label)).onClick() }),
  }
}

const ok = (data) => [200, { ok: true, data }]
const published = (material) => ({
  key: 'job', aliases: ['job'], greetings: ['Hi there'], greeting_button: 'Get it', not_subscribed: 'Follow first', recheck_button: 'Check again please',
  material, material_buttons: [{ title: 'Open', url: 'https://a.example/x' }], comment_replies: [], media_ids: [], profile: 'relaxed',
})
const draftOf = (spec, extra) => ({ revision: 'D1', agent: null, updated_at: 2, spec, base: 'L1', issues: [], outdated: false, ...extra })
const word = (extra) => ({
  key: 'job', active: true, live: true, words: ['job'], media_ids: [], greeting: 'Hi there', button: 'Get it', links: [], revision: 'L1',
  created_at: 1, updated_at: 1, results: { started: 0, delivered: 0 }, spec: published('Old material'), draft: draftOf(published('New material')), ...extra,
})

test('publishing a switched-off word says that nobody receives it until it is switched on', async (t) => {
  const server = {
    'GET /api/v1/words/job': ok(word({ active: false })),
    'POST /api/v1/words/job/publish': ok(word({ active: false, spec: published('New material'), draft: null })),
  }
  const screen = await show(t, 'Review', server)
  assert.match(screen.text(), /This word is switched off, so nobody receives anything until it is switched on/)
  assert.doesNotMatch(screen.text(), /Nothing changes for people until you publish/)
  await screen.press('Publish')
  assert.match(screen.text(), /The new version is saved\. This word is switched off, so nobody receives it until it is switched on/)
  assert.doesNotMatch(screen.text(), /People get the new version/)
})

test('a word that is on is still announced as received by people', async (t) => {
  const screen = await show(t, 'Review', {
    'GET /api/v1/words/job': ok(word()), 'POST /api/v1/words/job/publish': ok(word({ spec: published('New material'), draft: null })),
  })
  await screen.press('Publish')
  assert.match(screen.text(), /Published\. People get the new version now/)
})

test('the draft notice of a switched-off word does not promise that people get the published one', async (t) => {
  for (const agent of [null, { name: 'helper', at: 1 }]) {
    const screen = await show(t, 'WordPage', { 'GET /api/v1/words/job': ok(word({ active: false, draft: draftOf(published('New material'), { agent }) })) })
    assert.match(screen.text(), /This word is switched off, so nobody receives anything until it is switched on/)
    assert.doesNotMatch(screen.text(), /People( still)? get/)
  }
  const on = await show(t, 'WordPage', { 'GET /api/v1/words/job': ok(word()) })
  assert.match(on.text(), /People still get the version below/)
})

/** The switch gets no answer and neither does the check after it, so nobody knows whether the word is on. */
async function unknownSwitch(screen) {
  screen.lost.add('POST /api/v1/words/job/active').add('GET /api/v1/words/job')
  await screen.settle(() => void screens.sendSwitch('job', false))
}

test('the draft notice says nothing about the switch while its state is unknown', async (t) => {
  for (const [agent, notice] of [[null, /There is a draft that is not published yet\. The published version is shown below\./],
    [{ name: 'helper', at: 1 }, /A new version prepared by helper waits for a check\./]]) {
    const screen = await show(t, 'WordPage', { 'GET /api/v1/words/job': ok(word({ active: false, draft: draftOf(published('New material'), { agent }) })) })
    await unknownSwitch(screen)
    assert.match(screen.text(), /We do not know whether it is on/)
    assert.match(screen.text(), notice)
    assert.doesNotMatch(screen.text(), /switched off|People( still)? get/)
  }
})

test('the review does not call a word switched off while its state is unknown', async (t) => {
  const screen = await show(t, 'Review', { 'GET /api/v1/words/job': ok(word({ active: false })) })
  await unknownSwitch(screen)
  assert.match(screen.text(), /Nothing changes for people until you publish/)
  assert.doesNotMatch(screen.text(), /switched off/)
})

/** The server publishes: the draft goes and its text becomes the live one, as the server stores it. */
const afterwards = (extra) => ok(word({ ...extra, revision: 'L2', spec: published('New material'), draft: null }))
const UNKNOWN = /The answer did not arrive, so we do not know yet whether it was published/
const NOTHING = /nothing was published|It was not published/

/** A review whose POST is committed by the server, or not, while the answer never arrives. */
async function losing(t, commits, extra) {
  const server = { 'GET /api/v1/words/job': ok(word(extra)), 'POST /api/v1/words/job/publish': afterwards(extra) }
  const screen = await show(t, 'Review', server)
  screen.lost.add('POST /api/v1/words/job/publish')
  if (commits) screen.served['POST /api/v1/words/job/publish'] = () => { server['GET /api/v1/words/job'] = afterwards(extra) }
  return { server, screen }
}
const posts = (screen) => screen.asked.filter(({ name }) => name === 'POST /api/v1/words/job/publish').length

test('a publication whose answer is lost is shown as published when the server has it', async (t) => {
  const { screen } = await losing(t, true)
  await screen.press('Publish')
  assert.match(screen.text(), /Published\. People get the new version now/)
  assert.doesNotMatch(screen.text(), NOTHING)
  assert.equal(screen.hash(), '#/words/job')
  assert.equal(posts(screen), 1)
})

test('the published text is recognised as the server writes it, and a switched-off word stays announced as off', async (t) => {
  const sent = { ...published('New material '), profile: 'default' }
  delete sent.media_ids
  const { screen } = await losing(t, true, { active: false, draft: draftOf(sent) })
  await screen.press('Publish')
  assert.match(screen.text(), /The new version is saved\. This word is switched off/)
})

test('an untouched draft after a lost answer is not published and may be sent again', async (t) => {
  const { server, screen } = await losing(t, false)
  await screen.press('Publish')
  assert.match(screen.text(), /It was not published\. You can try again/)
  assert.doesNotMatch(screen.text(), UNKNOWN)
  assert.equal(screen.off('Publish'), false)
  screen.lost.clear()
  server['POST /api/v1/words/job/publish'] = afterwards()
  await screen.press('Publish')
  assert.match(screen.text(), /Published\. People get the new version now/)
})

test('when the word cannot be read either, nothing is claimed until it can', async (t) => {
  const { screen } = await losing(t, true)
  screen.served['POST /api/v1/words/job/publish'] = () => { screen.lost.add('GET /api/v1/words/job') }
  await screen.press('Publish')
  assert.match(screen.text(), UNKNOWN)
  assert.doesNotMatch(screen.text(), NOTHING)
  assert.equal(screen.off('Publish'), true)
  await screen.press('Check again')
  assert.match(screen.text(), UNKNOWN)
  // This hook replaced the committing one: the draft turns out to be still there.
  screen.lost.clear()
  await screen.press('Check again')
  assert.match(screen.text(), /It was not published\. You can try again/)
  assert.doesNotMatch(screen.text(), UNKNOWN)
  assert.equal(screen.off('Publish'), false)
})

test('asking again shows the publication once the server can be read', async (t) => {
  const { server, screen } = await losing(t, true)
  screen.lost.add('GET /api/v1/words/job')
  await screen.press('Publish')
  assert.match(screen.text(), UNKNOWN)
  assert.equal(server['GET /api/v1/words/job'][1].data.draft, null)
  screen.lost.clear()
  await screen.press('Check again')
  assert.match(screen.text(), /Published\. People get the new version now/)
  assert.equal(screen.hash(), '#/words/job')
})

const CHANGED = /The word has changed since then\. Here is how it looks now, please read it again\./

test('another live version and no draft after a lost answer is shown as a change since then', async (t) => {
  const { server, screen } = await losing(t, false)
  screen.served['POST /api/v1/words/job/publish'] = () => { server['GET /api/v1/words/job'] = ok(word({ revision: 'L9', spec: published('Somebody else'), draft: null })) }
  await screen.press('Publish')
  assert.match(screen.text(), CHANGED)
  assert.match(screen.text(), /There is no draft to check/)
  assert.doesNotMatch(screen.text(), UNKNOWN)
  assert.doesNotMatch(screen.text(), NOTHING)
})

test('a draft changed by somebody else after a lost answer is read again and can be published', async (t) => {
  const { server, screen } = await losing(t, false)
  await screen.press('Publish')
  screen.lost.clear()
  server['GET /api/v1/words/job'] = ok(word({ draft: draftOf(published('Third material'), { revision: 'D2' }) }))
  server['POST /api/v1/words/job/publish'] = [409, { ok: false, error: { code: 'conflict', message: 'the draft was changed since this revision', details: [] } }]
  await screen.press('Publish')
  assert.match(screen.text(), CHANGED)
  assert.match(screen.text(), /Third material/)
  assert.doesNotMatch(screen.text(), UNKNOWN)
  assert.doesNotMatch(screen.text(), /nothing was published/)
  assert.equal(screen.off('Publish'), false)
  server['POST /api/v1/words/job/publish'] = ok(word({ revision: 'L2', spec: published('Third material'), draft: null }))
  await screen.press('Publish')
  assert.equal(screen.asked.filter(({ name }) => name === 'POST /api/v1/words/job/publish').at(-1).body.revision, 'D2')
  assert.match(screen.text(), /Published\. People get the new version now/)
})

test('a new word that is gone after a lost answer is shown as missing', async (t) => {
  const { server, screen } = await losing(t, false, { live: false, spec: null })
  screen.served['POST /api/v1/words/job/publish'] = () => { delete server['GET /api/v1/words/job'] }
  await screen.press('Publish')
  assert.match(screen.text(), /This code word does not exist/)
  assert.doesNotMatch(screen.text(), UNKNOWN)
})

test('a conflict after a lost answer is read as the echo of the first attempt', async (t) => {
  const { server, screen } = await losing(t, false)
  await screen.press('Publish')
  // The first request arrived after all, after the word was read.
  screen.lost.clear()
  server['GET /api/v1/words/job'] = afterwards()
  server['POST /api/v1/words/job/publish'] = [409, { ok: false, error: { code: 'conflict', message: 'the draft was changed since this revision', details: [] } }]
  await screen.press('Publish')
  assert.match(screen.text(), /Published\. People get the new version now/)
  assert.doesNotMatch(screen.text(), /nothing was published/)
  assert.equal(screen.hash(), '#/words/job')
})

/* ---------- what this account sends after the button ---------- */

const channel = (delivery) => ok({ channel: 'instagram', title: 'Instagram', ...(delivery && { delivery }) })
/** The messages and buttons of the preview, from the press of the greeting button to the material. */
async function preview(t, delivery) {
  const screen = await show(t, 'WordPage', { 'GET /api/v1/words/job': ok(word({ draft: null })), 'GET /api/v1/channel': channel(delivery) })
  const text = screen.text()
  return { text, asks: text.includes('If they do not follow you yet'), from: text.slice(text.indexOf('Get it'), text.indexOf('Old material')) }
}

test('the preview asks to follow only where this account does, with the buttons it sends', async (t) => {
  const none = await preview(t, { follow: 'none', buttons: [] })
  assert.equal(none.asks, false)
  assert.doesNotMatch(none.text, /Follow first|Check again please/)
  assert.match(none.text, /Then comes the material.*Old material/)

  const soft = await preview(t, { follow: 'soft_ask', buttons: ['Done, send it', 'Send it anyway'] })
  assert.equal(soft.asks, true)
  assert.match(soft.from, /Follow first.*Done, send it.*Send it anyway/)
  assert.doesNotMatch(soft.text, /Check again please/)

  const gate = await preview(t, { follow: 'gate', buttons: [] })
  assert.match(gate.from, /Follow first.*Check again please/)
})

test('a server that does not say what it sends keeps the whole picture', async (t) => {
  const old = await preview(t, undefined)
  assert.equal(old.asks, true)
  assert.match(old.from, /Follow first.*Check again please/)
})
