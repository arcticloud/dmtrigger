/** Which route the sign-in form asks, and what stands on the screen while the key's role is not known. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { open } from './panel.mjs'

const ok = (data) => [200, { ok: true, data }]
const no = (status, code) => [status, { ok: false, error: { code, message: '', details: [] } }]

async function signIn(server) {
  const tab = open('/', { server })
  const { setToken } = await tab.load('client.ts')
  const { checkKey } = await tab.load('lib/role.tsx')
  setToken('K')
  const refused = await checkKey().then(() => null, (error) => error.status)
  return [refused, tab.asked.map(({ name }) => name)]
}

test('the key of an agent signs in: the form asks /me, which takes it, and not /health', async () => {
  assert.deepEqual(await signIn({ 'GET /api/v1/me': ok({ name: 'bot', role: 'agent' }), 'GET /api/v1/health': no(403, 'forbidden') }),
    [null, ['GET /api/v1/me']])
})

test('only an older server, without /me, is asked for /health', async () => {
  const both = ['GET /api/v1/me', 'GET /api/v1/health']
  assert.deepEqual(await signIn({ 'GET /api/v1/health': ok({}) }), [null, both])
  assert.deepEqual(await signIn({ 'GET /api/v1/health': no(401, 'unauthorized') }), [401, both])
  for (const [status, code] of [[401, 'unauthorized'], [500, 'internal_error']]) {
    assert.deepEqual(await signIn({ 'GET /api/v1/me': no(status, code), 'GET /api/v1/health': ok({}) }), [status, ['GET /api/v1/me']])
  }
})

test('the panel does not stand in for an unanswered /me, and a later failure changes nothing', async () => {
  const { roleOf, screenOf } = await open('/').load('lib/role.tsx')
  const person = roleOf({ name: 'k', role: 'viewer' }), agent = roleOf({ name: 'k', role: 'agent' })
  const down = new Error('down')
  assert.equal(screenOf(undefined, undefined), 'waiting')
  assert.equal(screenOf(undefined, down), 'failed')
  assert.deepEqual([screenOf(person, undefined), screenOf(person, down)], ['panel', 'panel'])
  assert.deepEqual([screenOf(agent, undefined), screenOf(agent, down)], ['outsider', 'outsider'])
})

/** A server that takes a request and answers it only when the test says so, over a clock that the test moves. */
function silent(name) {
  let answer
  const server = { [name]: new Promise((done) => { answer = (data) => done(ok(data)) }) }
  return { server, answer: (data) => answer(data) }
}
const settle = async () => { for (let turn = 0; turn < 20; turn++) await new Promise(setImmediate) }
const watch = (promise) => {
  const seen = { done: false }
  promise.then((value) => Object.assign(seen, { done: true, value }), (error) => Object.assign(seen, { done: true, error }))
  return seen
}
const SHOP = 'https://bot.example.com/shop', HERE = 'https://panel.example/tg'
const ticket = `v1.${Buffer.from(JSON.stringify({ issuer: SHOP, key: 1, audience: HERE })).toString('base64url')}.signature`

test('a ticket that gets no answer ends the wait, is not sent again and a late answer is ignored', async (t) => {
  const slow = silent('POST /api/v1/accounts/enter')
  const tab = open(`/#ticket=${ticket}&from=${encodeURIComponent(SHOP)}`, slow)
  const { enterFromLink, afterSilence, cameFrom } = await tab.load('lib/accounts.ts')
  const { getToken } = await tab.load('client.ts')
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const entered = watch(enterFromLink(() => assert.fail()))
  t.mock.timers.tick(14_999)
  await settle()
  assert.equal(entered.done, false)
  t.mock.timers.tick(1)
  await settle()
  assert.deepEqual([entered.done, entered.value], [true, 'unanswered'])
  // The way out: back to the account the person came from, which writes a new ticket for this one.
  assert.deepEqual(afterSilence(), { back: `${SHOP}/`, again: `${SHOP}/#switch=${encodeURIComponent(HERE)}` })
  assert.equal(await enterFromLink(() => assert.fail()), 'unanswered')
  slow.answer({ token: 'late', expires_at: 5000 })
  await settle()
  assert.deepEqual([getToken(), tab.sessionStorage.length, cameFrom(), tab.asked.length], [null, 0, undefined, 1])
})

test('only a web address is offered as the way back', async () => {
  for (const from of ['javascript:alert(1)', '']) {
    const tab = open(`/#ticket=${ticket}&from=${encodeURIComponent(from)}`)
    const { afterSilence } = await tab.load('lib/accounts.ts')
    assert.equal(afterSilence(), undefined)
  }
})

test('a tab that came with a ticket knows the way back, a key typed by hand does not', async () => {
  const server = { 'POST /api/v1/accounts/enter': ok({ token: 'visit', expires_at: 5000 }) }
  const tab = open(`/#ticket=${ticket}&from=${encodeURIComponent(SHOP)}`, { server })
  const { enterFromLink, cameFrom } = await tab.load('lib/accounts.ts')
  const { setToken } = await tab.load('client.ts')
  await enterFromLink(() => assert.fail())
  assert.equal(cameFrom(), SHOP)
  setToken('typed')
  assert.equal(cameFrom(), undefined)
})

test('a ticket request that gets no answer fails like any other, and a late answer opens nothing', async (t) => {
  const slow = silent('POST /api/v1/accounts/ticket')
  const tab = open('/', slow)
  let went = 0
  tab.location.assign = tab.location.replace = () => { went++ }
  const { openAccount } = await tab.load('lib/accounts.ts')
  const { NetworkError } = await tab.load('client.ts')
  const here = { current: { name: 'Shop', url: SHOP }, accounts: [{ name: 'Tg', url: HERE }], shared: true, signed_in_from: null }
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const gone = watch(openAccount(here, HERE))
  t.mock.timers.tick(15_000)
  await settle()
  assert.ok(gone.error instanceof NetworkError)
  slow.answer({ ticket: 'late' })
  await settle()
  assert.equal(went, 0)
})

test('an unanswered /me brings the recovery screen and keeps the key', async (t) => {
  const tab = open('/', { ...silent('GET /api/v1/me'), session: { 'dmtrigger-key:/': 'K' } })
  const { askRole, screenOf } = await tab.load('lib/role.tsx')
  const { getToken, NetworkError } = await tab.load('client.ts')
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const asked = watch(askRole())
  t.mock.timers.tick(14_999)
  await settle()
  assert.equal(asked.done, false)
  t.mock.timers.tick(1)
  await settle()
  assert.ok(asked.error instanceof NetworkError)
  assert.equal(screenOf(undefined, asked.error), 'failed')
  assert.deepEqual([getToken(), tab.sessionStorage.getItem('dmtrigger-key:/')], ['K', 'K'])
})

test('a switch from an open account goes on when /accounts never answers, and asks without the name', async (t) => {
  const server = { ...silent('GET /api/v1/accounts').server, 'POST /api/v1/accounts/enter': ok({ token: 'visit', expires_at: 5000 }) }
  const tab = open(`/#ticket=${ticket}`, { server, session: { 'dmtrigger-key:/': 'K' } })
  const { enterFromLink } = await tab.load('lib/accounts.ts')
  const { getToken } = await tab.load('client.ts')
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const names = []
  const entered = watch(enterFromLink(async (name) => { names.push(name); return true }))
  t.mock.timers.tick(15_000)
  await settle()
  assert.deepEqual([names, entered.value, getToken()], [[''], 'opened', 'visit'])
})

test('the sign-in form gets an error when /me, or /health of an older server, never answers', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  for (const name of ['GET /api/v1/me', 'GET /api/v1/health']) {
    const tab = open('/', silent(name))
    const { checkKey } = await tab.load('lib/role.tsx')
    const { NetworkError } = await tab.load('client.ts')
    const checked = watch(checkKey())
    await settle()
    t.mock.timers.tick(15_000)
    await settle()
    // The form frees its button on any failure; this one it words as a server that does not answer.
    assert.ok(checked.error instanceof NetworkError, name)
  }
})

/** Runs a provider as a hook: what it returns is looked at and never drawn, so a bare node is enough. */
async function mount(hook) {
  window.HTMLIFrameElement = class {}
  window.setInterval = (...args) => setInterval(...args)
  window.clearInterval = (timer) => clearInterval(timer)
  Object.defineProperty(globalThis, 'document', { value: Object.assign(new EventTarget(), { hidden: false }), configurable: true })
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
  const { act } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const mounted = { run: (work) => act(async () => { await work?.(); await settle() }) }
  function Probe() { mounted.now = hook(); return null }
  const node = { nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
  const root = createRoot({ ...node, ownerDocument: null, addEventListener() {} })
  await mounted.run(() => root.render(createElement(Probe)))
  mounted.leave = () => mounted.run(() => root.unmount())
  return mounted
}
/** One second at a time: React starts the next request only between the ticks. */
const pass = async (t, mounted, seconds) => { for (let at = 0; at < seconds; at++) await mounted.run(() => t.mock.timers.tick(1000)) }

test('a /channel that never answers still opens the panel', async (t) => {
  const tab = open('/', silent('GET /api/v1/channel'))
  const { ChannelProvider } = await tab.load('lib/channel.tsx')
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const panel = await mount(() => ChannelProvider({ waiting: 'waiting', children: 'panel' }))
  assert.equal(panel.now, 'waiting')
  await pass(t, panel, 15)
  assert.deepEqual([panel.now.props.children, panel.now.props.value.channel], ['panel', 'instagram'])
  await panel.leave()
})

test('the "no answer" screen does not cut off a /me that takes 12 seconds', async (t) => {
  const tab = open('/')
  const { RoleProvider } = await tab.load('lib/role.tsx')
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] })
  let sent = 0
  globalThis.fetch = () => new Promise((done) => {
    // The first request gets nothing at all, every later one its answer after 12 seconds.
    if (++sent > 1) setTimeout(() => done(new Response(JSON.stringify({ ok: true, data: { name: 'k', role: 'owner' } }))), 12_000)
  })
  const panel = await mount(() => RoleProvider({ waiting: 'waiting', outsider: 'outsider', onSignOut() {}, children: 'panel' }))
  await pass(t, panel, 15)
  assert.equal(panel.now.type.name, 'Unanswered')
  await pass(t, panel, 10)
  assert.deepEqual([sent, panel.now.props.busy], [2, true])
  await pass(t, panel, 12)
  assert.deepEqual([sent, panel.now.props.children, panel.now.props.value?.owner], [2, 'panel', true])
  await panel.leave()
})

test('a key of another account signs in here and leaves that account open in this tab', async () => {
  const server = { 'POST /tg/api/v1/accounts/key': ok({ ticket, from: 'https://panel.example/shop' }), 'POST /tg/api/v1/accounts/enter': ok({ token: 'visit', expires_at: 5000 }) }
  const tab = open('/tg/', { server })
  const { enterWithKeyOfAnother, cameFrom } = await tab.load('lib/accounts.ts')
  const { getToken } = await tab.load('client.ts')
  assert.equal(await enterWithKeyOfAnother('K'), true)
  assert.deepEqual([getToken(), cameFrom(), tab.sessionStorage.getItem('dmtrigger-key:/shop/')], ['visit', 'https://panel.example/shop', 'K'])
})

test('the key is not left for a panel of another origin', async () => {
  const server = { 'POST /tg/api/v1/accounts/key': ok({ ticket, from: SHOP }), 'POST /tg/api/v1/accounts/enter': ok({ token: 'visit', expires_at: 5000 }) }
  const tab = open('/tg/', { server })
  const { enterWithKeyOfAnother } = await tab.load('lib/accounts.ts')
  assert.equal(await enterWithKeyOfAnother('K'), true)
  assert.equal(tab.sessionStorage.getItem('dmtrigger-key:/shop/'), null)
})

test('a key that no account knows signs nobody in, and a silent account is not a wrong key', async () => {
  for (const answer of [no(403, 'unknown_key'), no(404, 'not_found'), no(401, 'unauthorized')]) {
    const tab = open('/tg/', { server: { 'POST /tg/api/v1/accounts/key': answer } })
    const { enterWithKeyOfAnother } = await tab.load('lib/accounts.ts')
    assert.equal(await enterWithKeyOfAnother('K'), false)
    assert.equal(tab.sessionStorage.length, 0)
  }
  const tab = open('/tg/', { server: { 'POST /tg/api/v1/accounts/key': no(503, 'service_unavailable') } })
  const { enterWithKeyOfAnother } = await tab.load('lib/accounts.ts')
  await assert.rejects(enterWithKeyOfAnother('K'), { status: 503 })
})
