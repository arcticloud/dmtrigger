/** Keys for AI agents and keys for chosen accounts, as the panel reads and sends them. */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

const SHOP = 'https://bot.example.com/shop', TG = 'https://bot.example.com/tg', GONE = 'https://bot.example.com/gone'
const load = (file) => open('/').load(file)

test('an agent and a role this panel does not know are less than a viewer', async () => {
  const { roleOf } = await load('lib/role.tsx')
  for (const role of ['agent', 'auditor', undefined]) {
    assert.deepEqual(roleOf({ name: 'k', role }), { name: 'k', role: 'agent', canAnswer: false, canEdit: false, owner: false })
  }
  assert.equal(roleOf({ name: 'k', role: 'viewer' }).role, 'viewer')
  assert.equal(roleOf({ name: 'k', role: 'owner' }).owner, true)
})

test('a new key names its accounts only when they are chosen, this one first', async () => {
  const { newKey } = await load('pages/settings/Keys.tsx')
  const sent = (where) => newKey(' Claude ', 'draft', where, SHOP, [TG])
  assert.deepEqual(sent('this'), { name: 'Claude', scopes: ['draft'] })
  assert.deepEqual(sent('all'), { name: 'Claude', scopes: ['draft'], shared: true })
  assert.deepEqual(sent('chosen'), { name: 'Claude', scopes: ['draft'], shared: true, accounts: [SHOP, TG] })
})

test('the commands for an agent carry the address and the key as the tools take them', async () => {
  const { agentSetup } = await load('pages/settings/Keys.tsx')
  const setup = agentSetup(`${SHOP}/api/v1/mcp`, 'K_-1')
  assert.equal(setup.claude, `claude mcp add --transport http dmtrigger ${SHOP}/api/v1/mcp --header "Authorization: Bearer K_-1"`)
  assert.equal(setup.codex, `[mcp_servers.dmtrigger]\nurl = "${SHOP}/api/v1/mcp"\nbearer_token_env_var = "DMTRIGGER_TOKEN"`)
  assert.deepEqual([setup.unix, setup.windows, setup.header],
    ['export DMTRIGGER_TOKEN="K_-1"', 'setx DMTRIGGER_TOKEN "K_-1"', 'Authorization: Bearer K_-1'])
})

test('the accounts of a key have their names, an unknown one its address', async () => {
  const { accountNames } = await load('lib/accounts.ts')
  const here = { current: { name: 'Shop', url: SHOP }, accounts: [{ name: 'Telegram shop', url: TG }] }
  assert.deepEqual(accountNames(here, [SHOP, TG, GONE]), ['Shop', 'Telegram shop', 'bot.example.com/gone'])
  assert.deepEqual(accountNames(undefined, [TG]), ['bot.example.com/tg'])
})

test('a block shows its value letter for letter, each word unbroken', async () => {
  const { CopyField } = await load('ui/CopyField.tsx')
  const value = '[mcp_servers.x]\nurl = "u"  --header'
  const html = renderToStaticMarkup(createElement(CopyField, { block: true, label: 'L', value }))
  const code = html.slice(html.indexOf('<pre'), html.indexOf('</pre>'))
  assert.equal(code.replace(/<[^>]*>/g, '').replaceAll('&quot;', '"'), value)
  assert.ok(code.includes('<span>--header</span>'))
})

test('two accounts of one name are told apart by their address, this one among them', async () => {
  const { accountLabels, accountNames } = await load('lib/accounts.ts')
  const here = { current: { name: 'Shop', url: SHOP }, accounts: [{ name: 'Shop', url: TG }, { name: 'Yoga', url: GONE }] }
  assert.deepEqual(accountNames(here, [SHOP, TG, GONE]), ['Shop (bot.example.com/shop)', 'Shop (bot.example.com/tg)', 'Yoga'])
  assert.deepEqual([...accountLabels(here).values()], ['Shop (bot.example.com/shop)', 'Shop (bot.example.com/tg)', 'Yoga'])
  // A panel without a public address has nothing to show behind its name.
  assert.equal(accountLabels({ current: { name: 'Shop', url: null }, accounts: [{ name: 'Shop', url: TG }] }).get(null), 'Shop')
})

const settle = async () => { for (let turn = 0; turn < 20; turn++) await new Promise(setImmediate) }

/** Mounts a hook of the panel in a tab. It draws nothing, so a bare node is enough. */
async function mount(hook) {
  // What react-dom asks a window for while it commits.
  window.HTMLIFrameElement = class {}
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

const reply = (status, data) => new Response(JSON.stringify(status < 400 ? { ok: true, data }
  : { ok: false, error: { code: 'x', message: '', details: [] } }), { status })
const record = (id, name) => ({ id, name, scopes: ['read'], created_at: 100, last_used_at: null, revoked_at: null })

test('a new and a closed key show at once, and a list that cannot be loaded again says so', async () => {
  let rows = [record(1, 'Phone')], down = false
  const { useKeys } = await open('/').load('pages/settings/Keys.tsx')
  globalThis.fetch = async () => down ? reply(500) : reply(200, rows)
  const keys = await mount(useKeys)
  const shown = () => keys.now.data.map((one) => [one.name, one.revoked_at !== null])
  assert.deepEqual([shown(), keys.now.stale], [[['Phone', false]], false])
  down = true
  await keys.run(() => keys.now.added(record(2, 'Claude')))
  assert.deepEqual([shown(), keys.now.stale], [[['Phone', false], ['Claude', false]], true])
  await keys.run(() => keys.now.revoked(1))
  assert.deepEqual([shown(), keys.now.stale], [[['Phone', true], ['Claude', false]], true])
  // What the server says later counts again, whatever was put in by hand.
  down = false
  rows = [record(2, 'Claude on the server')]
  await keys.run(() => keys.now.reload())
  assert.deepEqual([shown(), keys.now.stale], [[['Claude on the server', false]], false])
  await keys.leave()
})

/** A creation that the server answers only when the test says so, over a clock that the test moves. */
async function creating(t) {
  const { useCreation } = await open('/').load('pages/settings/Keys.tsx')
  const sent = [], made = [], late = []
  let answer, drop
  globalThis.fetch = (url, init) => { sent.push(init.method); return new Promise((done, fail) => { answer = done; drop = () => fail(new TypeError('dropped')) }) }
  const creation = await mount(() => useCreation((row) => made.push(row), () => late.push(true)))
  t.mock.timers.enable({ apis: ['setTimeout'] })
  await creation.run(() => { void creation.now.submit({ name: 'Claude', scopes: ['draft'] }) })
  return {
    creation, sent, made, late,
    state: () => { const { busy, late, made, error } = creation.now; return { busy, late, token: made?.token ?? null, error: error === undefined ? null : error.status } },
    wait: (ms) => creation.run(() => t.mock.timers.tick(ms)),
    answer: (status, data) => creation.run(() => answer(reply(status, data))),
    drop: () => creation.run(() => drop()),
  }
}
const created = { token: 'SECRET', record: record(2, 'Claude') }

test('a creation that gets no answer lets the dialog go, and is not sent again', async (t) => {
  const { creation, sent, made, late, state, wait, answer } = await creating(t)
  await wait(29_999)
  assert.deepEqual([state(), late.length], [{ busy: true, late: false, token: null, error: null }, 0])
  await wait(1)
  assert.deepEqual([state(), late.length], [{ busy: false, late: true, token: null, error: null }, 1])
  await wait(600_000)
  assert.deepEqual(sent, ['POST'])
  // The answer comes while the dialog is still open: the key is shown as usual.
  await answer(201, created)
  assert.deepEqual([state(), made], [{ busy: false, late: false, token: 'SECRET', error: null }, [created.record]])
  await creation.leave()
})

test('an answer after the dialog was closed puts the key into the list and nowhere else', async (t) => {
  const { creation, made, state, wait, answer } = await creating(t)
  await wait(30_000)
  await creation.run(() => creation.now.reset())
  await answer(201, created)
  assert.deepEqual([state(), made], [{ busy: false, late: false, token: null, error: null }, [created.record]])
  assert.deepEqual([sessionStorage.length, localStorage.length], [0, 0])
  await creation.leave()
})

test('a refusal that comes late is said', async (t) => {
  const first = await creating(t)
  await first.wait(30_000)
  await first.answer(422)
  assert.deepEqual(first.state(), { busy: false, late: false, token: null, error: 422 })
  await first.creation.leave()
})

for (const [what, fail] of [['a connection that breaks at once', (one) => one.drop()], ['a server that fails at once', (one) => one.answer(500)]]) {
  test(`${what} leaves the doubt: no error, no second key, the list loaded again once`, async (t) => {
    const first = await creating(t)
    await fail(first)
    assert.deepEqual([first.state(), first.late.length], [{ busy: false, late: true, token: null, error: null }, 1])
    // the deadline of this request is gone with it
    await first.wait(600_000)
    assert.deepEqual([first.late.length, first.sent], [1, ['POST']])
    await first.creation.leave()
  })
}

test('a refusal at once is an ordinary error, and the key can be asked for again', async (t) => {
  const { creation, sent, late, state, wait, answer } = await creating(t)
  await answer(422)
  assert.deepEqual(state(), { busy: false, late: false, token: null, error: 422 })
  await wait(600_000)
  assert.equal(late.length, 0)
  await creation.run(() => { void creation.now.submit({ name: 'Claude', scopes: ['draft'] }) })
  await answer(201, created)
  assert.deepEqual([state(), sent], [{ busy: false, late: false, token: 'SECRET', error: null }, ['POST', 'POST']])
  await creation.leave()
})

test('a late answer of a creation does not open a key which was closed in the meantime', async () => {
  const closed = { ...record(2, 'Claude'), revoked_at: 200 }
  let down = false
  const { useKeys } = await open('/').load('pages/settings/Keys.tsx')
  globalThis.fetch = async () => down ? reply(500) : reply(200, [closed])
  const keys = await mount(useKeys)
  // the list cannot be loaded again, so what the panel puts in by hand stays on the screen
  down = true
  await keys.run(() => keys.now.added(record(2, 'Claude')))
  assert.deepEqual(keys.now.data, [closed])
  await keys.leave()
})

test('a connection that breaks after the deadline leaves the doubt in place', async (t) => {
  const { useCreation } = await open('/').load('pages/settings/Keys.tsx')
  let drop
  globalThis.fetch = () => new Promise((_, fail) => { drop = () => fail(new TypeError('dropped')) })
  let warnings = 0
  const creation = await mount(() => useCreation(() => {}, () => { warnings++ }))
  t.mock.timers.enable({ apis: ['setTimeout'] })
  await creation.run(() => { void creation.now.submit({ name: 'Claude', scopes: ['read'] }) })
  await creation.run(() => t.mock.timers.tick(30_000))
  await creation.run(() => drop())
  assert.deepEqual([creation.now.busy, creation.now.late, creation.now.error, warnings], [false, true, undefined, 1])
  await creation.leave()
})

test('in the switcher the address which tells two accounts apart wraps instead of being cut', async () => {
  const { Rows } = await load('Switcher.tsx')
  const long = 'https://panel-of-the-second-office.example.com/accounts/'
  const here = { current: { name: 'Shop', url: `${long}one`, title: 'Instagram' }, accounts: [{ name: 'Shop', url: `${long}two` }], shared: true, signed_in_from: null }
  const html = renderToStaticMarkup(createElement(Rows, { here, going: null, onGo: () => {} }))
  const names = [...html.matchAll(/<strong([^>]*)>(.*?)<\/strong>/g)]
  assert.deepEqual(names.map(([, , name]) => name), ['one', 'two'].map((end) => `Shop (panel-of-the-second-office.example.com/accounts/${end})`))
  for (const [, attributes] of names) assert.doesNotMatch(attributes, /truncate/)
  // An address has no spaces, so it needs leave to break anywhere in the 280 px of the menu.
  const rule = /\.switcher__row strong \{([^}]*)\}/.exec(readFileSync(new URL('../src/ui/base.css', import.meta.url), 'utf8'))[1]
  assert.match(rule, /overflow-wrap: anywhere/)
  assert.doesNotMatch(rule, /nowrap|ellipsis/)
})
