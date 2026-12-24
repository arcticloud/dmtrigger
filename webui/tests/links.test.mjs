/** What a link to the panel may do to the person who opens it. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { open } from './panel.mjs'

const KEY = 'dmtrigger-key:/'
const DEMO = { 'GET /health': [200, { ok: true, demo: true }] }
const ticket = (key, issuer = 'https://shop.example') => `v1.${Buffer.from(JSON.stringify({ issuer, key, name: 'Мария' })).toString('base64url')}.signature`
const accounts = { 'GET /api/v1/accounts': [200, { ok: true, data: { current: { name: 'Studio' }, accounts: [] } }] }
const enters = { 'POST /api/v1/accounts/enter': [200, { ok: true, data: { token: 'new', expires_at: 5000.25 } }] }
const never = () => assert.fail('there was nothing to ask about')

async function arrive(path, options, ask = never) {
  const tab = open(path, options)
  const { enterFromLink } = await tab.load('lib/accounts.ts')
  assert.equal(tab.location.hash, '#/', 'the address bar is clean at once')
  const entered = await enterFromLink(ask)
  return { ...tab, entered, key: tab.sessionStorage.getItem(KEY) }
}

test('a key in a link never replaces the open session', async () => {
  for (const server of [DEMO, {}]) assert.equal((await arrive('/#token=B', { session: { [KEY]: 'A' }, server })).key, 'A')
})

test('loading the whole panel takes no key from the address by itself', async () => {
  const tab = open('/#token=B', { session: { [KEY]: 'A' }, server: DEMO })
  await tab.load('App.tsx')
  assert.deepEqual([tab.sessionStorage.getItem(KEY), tab.location.hash], ['A', '#/'])
})

test('a key in a link opens the demo and no other server', async () => {
  const demo = await arrive('/#token=B', { server: DEMO })
  assert.deepEqual([demo.key, demo.entered], ['B', 'opened'])
  for (const health of [[200, { ok: true }], [200, { ok: true, demo: 'yes' }], [500, { demo: true }]]) {
    assert.equal((await arrive('/#token=B', { server: { 'GET /health': health } })).key, null)
  }
  assert.equal((await arrive('/#token=B', {})).key, null)
})

test('a broken link leaves nothing in the address bar and keeps the rest of the address', async () => {
  for (const hash of ['#token=', '#token=a%20b', '#ticket=%E0%A4%A', '#ticket=a&b=c']) {
    const { key, asked } = await arrive(`/${hash}`, { server: DEMO })
    assert.deepEqual([key, asked], [null, []], hash)
  }
  assert.equal((await arrive('/shop/?lang=en#token=B', {})).location.search, '?lang=en')
})

test('a ticket opens the panel at once when nobody is signed in', async () => {
  assert.equal((await arrive(`/#ticket=${ticket(1)}`, { server: enters })).key, 'new')
})

test('a ticket asks before it replaces the session of another key', async () => {
  const session = { [KEY]: 'A' }, server = { ...accounts, ...enters }, names = []
  const stays = await arrive(`/#ticket=${ticket(1)}`, { session, server }, async (name) => { names.push(name); return false })
  assert.deepEqual([stays.key, stays.entered, names], ['A', 'kept', ['Studio']])
  assert.ok(!stays.asked.some(({ name }) => name.includes('enter')), 'the ticket was not used')
  assert.equal((await arrive(`/#ticket=${ticket(1)}`, { session, server }, async () => true)).key, 'new')
})

test('a ticket does not ask when the open key has ended', async () => {
  const server = { ...enters, 'GET /api/v1/accounts': [401, { ok: false, error: { code: 'unauthorized', message: '', details: [] } }] }
  assert.equal((await arrive(`/#ticket=${ticket(1)}`, { session: { [KEY]: 'A' }, server })).key, 'new')
})

test('walking between own accounts does not ask every time, another key does', async () => {
  const server = { ...accounts, ...enters }
  const first = await arrive(`/#ticket=${ticket(1)}`, { server })
  const session = Object.fromEntries(first.sessionStorage.kept)
  assert.equal((await arrive(`/#ticket=${ticket(1)}`, { session, server })).entered, 'opened')
  for (const other of [ticket(2), ticket(1, 'https://other.example'), 'rubbish']) {
    assert.equal((await arrive(`/#ticket=${other}`, { session, server }, async () => false)).entered, 'kept')
  }
  // The same tab, but somebody has signed in with a key by hand since.
  assert.equal((await arrive(`/#ticket=${ticket(1)}`, { session: { ...session, [KEY]: 'A' }, server }, async () => false)).key, 'A')
})
