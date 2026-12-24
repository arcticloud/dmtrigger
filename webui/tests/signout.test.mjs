/** What stays in the browser and on the server after "Sign out". */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { open } from './panel.mjs'

const KEY = 'dmtrigger-key:/', DRAFT = 'dmtrigger-draft:welcome'
const SETTINGS = { theme: 'light', lang: 'ru', 'contacts-sort': 'name' }
const ticket = `v1.${Buffer.from(JSON.stringify({ issuer: 'https://shop.example', key: 1 })).toString('base64url')}.signature`
const row = (id, expires_at, signed_in_from = 'Shop') => ({ id, expires_at, signed_in_from })

test('signing out removes the drafts of flows and keeps theme and language', async () => {
  const tab = open('/#/flows/welcome', { session: { [KEY]: 'A' }, local: { ...SETTINGS, [DRAFT]: '{}', 'dmtrigger-draft:other@/shop/': '{}' } })
  const { forgetPerson, getToken } = await tab.load('client.ts')
  forgetPerson()
  assert.deepEqual(Object.fromEntries(tab.localStorage.kept), SETTINGS)
  assert.deepEqual([getToken(), tab.sessionStorage.getItem(KEY), tab.location.reloads], [null, null, 1])
  // An unfinished save writes once more before the page is gone.
  const next = open('/', { session: Object.fromEntries(tab.sessionStorage.kept), local: { ...SETTINGS, [DRAFT]: '{}' } })
  await next.load('client.ts')
  assert.deepEqual(Object.fromEntries(next.localStorage.kept), SETTINGS)
})

async function visit(rows) {
  const server = {
    'POST /api/v1/accounts/enter': [200, { ok: true, data: { token: 'visit', expires_at: 5000.25 } }],
    'GET /api/v1/tokens': rows ? [200, { ok: true, data: rows }] : [403, { ok: false, error: { code: 'forbidden', message: '', details: [] } }],
    'DELETE /api/v1/tokens/7': [200, { ok: true, data: { deleted: true } }],
  }
  const tab = open(`/#ticket=${ticket}`, { server })
  const { enterFromLink, closeSession } = await tab.load('lib/accounts.ts')
  await enterFromLink(() => assert.fail())
  tab.asked.length = 0
  const { forgetPerson } = await tab.load('client.ts')
  forgetPerson(closeSession())
  assert.equal(tab.sessionStorage.getItem(KEY), null, 'the browser forgets at once')
  await new Promise((done) => setTimeout(done, 50))
  assert.equal(tab.location.reloads, 1)
  return tab.asked.map(({ name, key }) => `${name} ${key}`)
}

test('signing out closes the key that came from a ticket', async () => {
  assert.deepEqual(await visit([row(3, null, null), row(5, 4000), row(7, 5000.25)]), ['GET /api/v1/tokens Bearer visit', 'DELETE /api/v1/tokens/7 Bearer visit'])
})

test('signing out closes no other key and works when the server refuses', async () => {
  for (const rows of [[row(7, 4000)], [row(7, 5000.25), row(8, 5000.25)], [row(7, 5000.25, null)], null]) {
    assert.deepEqual(await visit(rows), ['GET /api/v1/tokens Bearer visit'])
  }
})

test('signing out leaves a key that was pasted by hand open', async () => {
  const tab = open('/', { session: { [KEY]: 'A' } })
  const { closeSession } = await tab.load('lib/accounts.ts')
  assert.deepEqual([closeSession(), tab.asked], [undefined, []])
})
