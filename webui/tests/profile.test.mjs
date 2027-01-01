/** The profile page in front of several accounts, and the panel that sends people there (docs/profile.md). */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

const ok = (data) => [200, { ok: true, data }]
const no = (status, code) => [status, { ok: false, error: { code, message: '', details: [] } }]
const PROFILE = 'https://panel.example', SHOP = 'https://panel.example/shop', TG = 'https://panel.example/tg'
const ME = { email: 'anna@example.com', accounts: [{ name: '@shop', url: SHOP, role: 'owner' }], wanted: [] }
const ticket = (issuer) => `v1.${Buffer.from(JSON.stringify({ issuer, key: 7, audience: SHOP })).toString('base64url')}.signature`
const door = (answer) => ({ 'GET /shop/api/v1/accounts/door': answer })
const settle = async () => { for (let turn = 0; turn < 20; turn++) await new Promise(setImmediate) }

/** A tab that remembers where it was sent. */
function tabAt(path, options) {
  const tab = open(path, options)
  tab.went = []
  tab.location.assign = (to) => tab.went.push(['assign', to])
  tab.location.replace = (to) => tab.went.push(['replace', to])
  return tab
}

test('the requests of the profile carry the cookie, follow no redirect and name JSON where there is a body', async () => {
  const tab = tabAt('/', { server: { 'GET /api/profile/me': ok(ME), 'POST /api/profile/leave': ok({ left: true }), 'DELETE /api/profile/accounts': ok(ME) } })
  const { ask } = await tab.load('profile/api.ts')
  const sent = []
  const fake = globalThis.fetch
  globalThis.fetch = (url, init) => { sent.push([url, init.method, init.credentials, init.redirect, init.headers?.['Content-Type']]); return fake(url, init) }
  await ask('/me')
  await ask('/leave', { body: {} })
  await ask('/accounts', { method: 'DELETE', body: { url: SHOP } })
  assert.deepEqual(sent, [
    ['/api/profile/me', 'GET', 'same-origin', 'error', undefined],
    ['/api/profile/leave', 'POST', 'same-origin', 'error', 'application/json'],
    ['/api/profile/accounts', 'DELETE', 'same-origin', 'error', 'application/json'],
  ])
  assert.deepEqual(tab.asked.map(({ key, body }) => [key, body]), [[null, undefined], [null, {}], [null, { url: SHOP }]])
})

test('a refusal keeps its status and code, and an answer that is no JSON is not a success', async () => {
  const tab = tabAt('/', { server: { 'POST /api/profile/enter': no(403, 'wrong_code') } })
  const { ask } = await tab.load('profile/api.ts')
  await assert.rejects(ask('/enter', { body: { email: 'a@example.com', code: '000000' } }), { status: 403, code: 'wrong_code' })
  globalThis.fetch = async () => new Response('<html>', { status: 200 })
  await assert.rejects(ask('/me'), { name: 'MalformedResponseError' })
  globalThis.fetch = async () => { throw new TypeError('offline') }
  await assert.rejects(ask('/me'), { name: 'NetworkError' })
})

test('nothing of the hash stays in the address bar, whatever it says', async () => {
  for (const [hash, intent] of [
    [`#switch=${encodeURIComponent(SHOP)}`, { switch: SHOP }], ['#leave', { leave: true }], ['#switch=%E0%A4%A', null],
    ['#switch=a&b=1', null], ['#/flows', null], ['#ticket=abc', null], ['', null],
  ]) {
    const tab = tabAt(`/${hash}`)
    const { takeIntent } = await tab.load('profile/api.ts')
    assert.deepEqual([takeIntent(), tab.location.href], [intent, `${PROFILE}/`], hash)
  }
})

test('an account of the list is opened with a ticket, by the address the list has', async () => {
  const tab = tabAt('/', { server: { 'POST /api/profile/open': ok({ ticket: 't.1&', from: PROFILE }) } })
  const { arrive } = await tab.load('profile/api.ts')
  assert.deepEqual(await arrive(ME, { switch: `${SHOP}/` }), { go: `${SHOP}/#ticket=t.1%26&from=${encodeURIComponent(PROFILE)}` })
  assert.deepEqual(tab.asked.map(({ name, body }) => [name, body]), [['POST /api/profile/open', { url: SHOP }]])
})

test('an address from the hash that is not in the list is never opened and asks the server nothing', async () => {
  const tab = tabAt('/')
  const { arrive, listed } = await tab.load('profile/api.ts')
  for (const url of [TG, 'https://evil.example/shop', 'javascript:alert(1)', `${SHOP}x`, `${SHOP}/#`, '']) {
    assert.deepEqual(await arrive(ME, { switch: url }), { missed: true }, url)
  }
  // Not even when the list itself names something that is no web page.
  assert.equal(listed({ accounts: [{ url: 'javascript:alert(1)' }] }, 'javascript:alert(1)'), undefined)
  assert.deepEqual([await arrive(ME, null), await arrive(ME, { leave: true }), tab.asked], [{}, { leave: true }, []])
})

test('a person with only a key gets back to the form of the account, and never to another site', async () => {
  const { keyForm } = await tabAt('/').load('profile/api.ts')
  assert.equal(keyForm({ switch: SHOP }), `${SHOP}/#key`)
  assert.equal(keyForm({ switch: `${SHOP}/?a=1#ticket=x` }), `${SHOP}/#key`)
  for (const intent of [null, { leave: true }, { switch: PROFILE }, { switch: 'https://evil.example/shop' }, { switch: 'https://panel.example@evil.example/shop' },
    { switch: 'javascript:alert(1)' }, { switch: '//evil.example/shop' }, { switch: '' }]) assert.equal(keyForm(intent), undefined, JSON.stringify(intent))
})

test('the key under the old shared name goes to a panel and never to the profile', async () => {
  const atHome = tabAt('/', { session: { 'dmtrigger-key': 'K' } })
  const home = await atHome.load('client.ts')
  await atHome.load('profile/api.ts')
  assert.deepEqual([home.getToken(), sessionStorage.getItem('dmtrigger-key')], [null, 'K'])
  const { getToken, takeSharedKey } = await tabAt('/shop/', { session: { 'dmtrigger-key': 'K' } }).load('client.ts')
  takeSharedKey()
  assert.deepEqual([getToken(), sessionStorage.getItem('dmtrigger-key'), sessionStorage.getItem('dmtrigger-key:/shop/')], ['K', null, 'K'])
})

test('the code field takes six digits, also pasted with spaces', async () => {
  const { digitsOf } = await tabAt('/').load('profile/SignIn.tsx')
  assert.deepEqual([digitsOf(' 123 456 '), digitsOf('1234567'), digitsOf('12-3a'), digitsOf('')], ['123456', '123456', '123', ''])
})

test('only a web page that is not this panel counts as a profile', async () => {
  const { profilePage } = await tabAt('/shop/').load('lib/door.ts')
  assert.equal(profilePage(`${PROFILE}/`), PROFILE)
  assert.equal(profilePage('https://me.example.com'), 'https://me.example.com')
  for (const bad of ['javascript:alert(1)', 'data:text/html,x', '//evil.example', '/profile', `${PROFILE}/#x`, `${PROFILE}/?a`,
    'https://user@evil.example', SHOP, `${SHOP}/`, '', null, undefined, 5]) assert.equal(profilePage(bad), null, String(bad))
})

test('the door is asked without a key, and an older server means no profile and no sign-out event', async () => {
  for (const answer of [ok({ profile: PROFILE }), ok({ profile: null }), no(401, 'unauthorized'), no(404, 'not_found')]) {
    const tab = tabAt('/shop/', { server: door(answer), session: { 'dmtrigger-key:/shop/': 'K' } })
    let ended = 0
    window.addEventListener('panel:unauthorized', () => ended++)
    const { askDoor } = await tab.load('lib/door.ts')
    assert.equal(await askDoor(), answer[1].data?.profile ?? null)
    await askDoor()
    assert.deepEqual([tab.asked.map(({ name, key }) => [name, key]), ended], [[['GET /shop/api/v1/accounts/door', null]], 0])
  }
})

test('a silent door gives up, and a failed one is asked again', async (t) => {
  const tab = tabAt('/shop/', { server: door(new Promise(() => {})) })
  const { askDoor } = await tab.load('lib/door.ts')
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const first = askDoor()
  t.mock.timers.tick(6000)
  assert.equal(await first, null)
  globalThis.fetch = async () => new Response(JSON.stringify({ ok: true, data: { profile: PROFILE } }))
  assert.equal(await askDoor(), PROFILE)
})

/** Runs a hook in a root that draws nothing. */
async function mount(hook) {
  window.HTMLIFrameElement = class {}
  Object.defineProperty(globalThis, 'document', { value: Object.assign(new EventTarget(), { hidden: false }), configurable: true })
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
  const { act } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const mounted = {}
  function Probe() { mounted.now = hook(); return null }
  const node = { nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
  const root = createRoot({ ...node, ownerDocument: null, addEventListener() {} })
  await act(async () => { root.render(createElement(Probe)); await settle() })
  await act(settle)
  await act(async () => root.unmount())
  return mounted.now
}

test('a panel without a key goes to the profile and asks to come back here', async () => {
  const tab = tabAt('/shop/', { server: door(ok({ profile: PROFILE })) })
  const { useDoor } = await tab.load('lib/door.ts')
  assert.deepEqual(await mount(() => useDoor(false)), { profile: null, asking: true })     // still waiting: the page is leaving
  assert.deepEqual(tab.went, [['replace', `${PROFILE}/#switch=${encodeURIComponent(SHOP)}`]])
})

test('where the form is wanted it stays, with a link to the profile; an older server keeps it as before', async () => {
  for (const [stay, answer, profile] of [[true, ok({ profile: PROFILE }), PROFILE], [false, no(404, 'not_found'), null], [false, no(401, 'unauthorized'), null]]) {
    const tab = tabAt('/shop/', { server: door(answer) })
    const { useDoor } = await tab.load('lib/door.ts')
    assert.deepEqual(await mount(() => useDoor(stay)), { profile, asking: false })
    assert.deepEqual(tab.went, [])
  }
})

test('the form stays for #key, for a ticket that cannot be read and without a loop after a ticket whose key never works', async () => {
  const keeps = async (path) => (await tabAt(path).load('lib/accounts.ts')).keepsKeyForm()
  assert.equal(await keeps('/shop/'), false)
  assert.equal(await keeps('/shop/#/flows'), false)
  assert.equal(await keeps('/shop/#key'), true)
  assert.equal(await keeps('/shop/#ticket=%E0%A4%A'), true)
  const tab = tabAt(`/shop/#ticket=${ticket(PROFILE)}&from=${encodeURIComponent(PROFILE)}`,
    { server: { 'POST /shop/api/v1/accounts/enter': ok({ token: 'visit', expires_at: 5000 }) } })
  const { enterFromLink, keepsKeyForm, keyWorks } = await tab.load('lib/accounts.ts')
  assert.equal(await enterFromLink(() => assert.fail()), 'opened')
  // The key of the ticket is refused at once: another ticket would end the same way.
  assert.equal(keepsKeyForm(), true)
  keyWorks()
  assert.equal(keepsKeyForm(), false)
})

const here = (more) => ({ current: { name: '@shop', url: SHOP, title: 'Instagram' }, accounts: [{ name: '@tg', url: TG }], shared: false,
  signed_in_from: 'profile', can_add: false, ...more })

test('switching from a sign-in of the profile goes through the profile', async () => {
  const tab = tabAt('/shop/', { session: { 'dmtrigger-home@/shop/': PROFILE } })
  const { homeOf, openAccount } = await tab.load('lib/accounts.ts')
  assert.equal(homeOf(here({ profile: PROFILE })), PROFILE)
  await openAccount(here({ profile: PROFILE }), TG)
  await openAccount(here({ profile: PROFILE }), 'https://evil.example')
  assert.deepEqual(tab.went, [['assign', `${PROFILE}/#switch=${encodeURIComponent(TG)}`]])
  // A server that names no profile, and an address that is no web page.
  assert.equal(homeOf(here({})), undefined)
  assert.equal(homeOf(here({ profile: 'javascript:alert(1)' })), undefined)
})

test('the menu of a panel with a profile ends with the link there, without it as before', async () => {
  const tab = tabAt('/shop/')
  const { Rows } = await tab.load('Switcher.tsx')
  const rows = (more) => renderToStaticMarkup(createElement(Rows, { here: here(more), going: null, onGo() {}, onAdd() {} }))
  const linked = rows({ profile: PROFILE, can_add: true, signed_in_from: null })
  assert.ok(linked.includes(`href="${PROFILE}/"`) && linked.includes('Manage accounts'))
  assert.ok(!linked.includes('Add an account') && !linked.includes('ask for its own key'))
  const old = rows({ can_add: true, signed_in_from: null })
  assert.ok(old.includes('Add an account') && old.includes('ask for its own key') && !old.includes('Manage accounts'))
})

test('signing out goes to the profile after the key is closed, and reloads where there is none', async () => {
  for (const [profile, went, reloads] of [[PROFILE, [['replace', `${PROFILE}/#leave`]], 0], [null, [], 1]]) {
    const tab = tabAt('/shop/#/flows', { server: door(ok({ profile })), session: { 'dmtrigger-key:/shop/': 'K' }, local: { 'dmtrigger-draft:a@/shop/': '{}' } })
    const { forgetPerson, getToken } = await tab.load('client.ts')
    const { askDoor } = await tab.load('lib/door.ts')
    let closed
    const closing = new Promise((done) => { closed = done })
    forgetPerson(closing, askDoor().then((found) => found && `${found}/#leave`))
    assert.deepEqual([getToken(), tab.localStorage.length], [null, 0], 'the browser forgets at once')
    await settle()
    assert.deepEqual([tab.went, tab.location.reloads], [[], 0], 'the page waits for the last request')
    closed()
    await new Promise((done) => setTimeout(done, 20))
    assert.deepEqual([tab.went, tab.location.reloads], [went, reloads])
  }
})

test('the list of accounts tells where the profile is, so signing out need not ask', async () => {
  const tab = tabAt('/shop/')
  const { askDoor, rememberDoor } = await tab.load('lib/door.ts')
  rememberDoor(undefined)
  rememberDoor(`${PROFILE}/`)
  assert.deepEqual([await askDoor(), tab.asked], [PROFILE, []])
})
