/** The review window: what it shows is of one draft, and publishing from it cannot mislead the person. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

const tab = open('/')
const { Frame, IDLE, load, loadReview, readiness, sending, Unsettled } = await tab.load('pages/flows/review.tsx')
const { holdEscape } = await tab.load('ui/hooks.ts')
const { ApiError, NetworkError } = await tab.load('client.ts')
const { M } = await tab.load('pages/flows/text.ts')

/** A server whose draft is saved again right before the requests with these numbers (counted from 1). */
function server(saves = [], check) {
  let revision = 1, asked = 0
  const log = []
  const answer = (name, make) => async () => {
    if (saves.includes(++asked)) revision++
    log.push(name)
    return make(`r${revision}`)
  }
  return {
    log,
    review: answer('review', (at) => ({ revision: at })),
    flow: answer('flow', (at) => ({ revision: at, issues: [] })),
    check: answer('check', check ?? ((at) => [{ level: 'tip', rule: 'long', text: at }])),
  }
}

test('the check runs between two reads of the flow, and a save during it loads everything again', async () => {
  const calm = server()
  const one = await loadReview(calm)
  assert.deepEqual(calm.log, ['review', 'flow', 'check', 'flow'])
  assert.deepEqual([one.review.revision, one.flow.revision, one.findings[0].text], ['r1', 'r1', 'r1'])
  for (const at of [2, 3, 4]) {
    const busy = server([at])
    const { review, flow, findings } = await loadReview(busy)
    assert.deepEqual([review.revision, flow.revision, findings[0].text], ['r2', 'r2', 'r2'], `save before request ${at}`)
  }
})

test('after three misses nothing is shown', async () => {
  for (const saves of [[2, 4, 6], [3, 7, 11]]) {
    const restless = server(saves)
    await assert.rejects(loadReview(restless), Unsettled)
    assert.equal(restless.log.filter((name) => name === 'review').length, 3)
  }
})

test('a check that does not answer leaves the rest of the load', async () => {
  const { findings, flow } = await loadReview(server([], () => { throw new Error('500') }))
  assert.equal(findings, null)
  assert.equal(flow.revision, 'r1')
})

test('the blocking issues of the flow keep publishing off also without the check', () => {
  const issues = [{ path: '/nodes/hello', message: 'no text', blocking: true }, { path: '/nodes/end', message: 'never reached', blocking: false }]
  const without = readiness({ issues }, null)
  assert.equal(without.unfinished, true)
  assert.deepEqual(without.listed.map((finding) => [finding.level, finding.text]), [['error', '/nodes/hello: no text']])
  assert.deepEqual(readiness({ issues: [issues[1]] }, null), { unfinished: false, listed: [] })
  assert.deepEqual(readiness({}, null), { unfinished: false, listed: [] })
  // The check names them itself: once is enough. Its other errors stop publishing too.
  const named = { level: 'error', rule: 'unfinished', text: '/nodes/hello: no text' }
  assert.deepEqual(readiness({ issues }, [named]).listed, [named])
  assert.equal(readiness({ issues: [] }, [{ level: 'error', rule: 'placeholder', text: 'an example link' }]).unfinished, true)
  const soft = readiness({ issues: [] }, [{ level: 'warn', rule: 'taken_word', text: 'taken' }, { level: 'warn', rule: 'replies', text: 'few' }])
  assert.deepEqual([soft.unfinished, soft.listed.map((finding) => finding.rule)], [false, ['replies']])
  // The flow is known to be unfinished although the check, asked a moment later, sees nothing wrong.
  assert.deepEqual(readiness({ issues }, []).listed.map((finding) => finding.rule), ['unfinished'])
})

test('a trigger that the editor would not publish keeps publishing off in the review too', () => {
  const ready = (triggers, issues = [], findings = []) => readiness({ issues, draft: { triggers } }, findings, M.en)
  const dm = (match) => ({ id: 'd', type: 'dm_keyword', match })
  const comment = (match) => ({ id: 'c', type: 'comment_keyword', match })
  // The server and its check accept both, and they would answer everyone.
  for (const findings of [[], null]) {
    const empty = ready([dm({ whole_word: [] }), comment({ whole_word: ['guide'], media_ids: [] })], [], findings)
    assert.equal(empty.unfinished, true)
    assert.deepEqual(empty.listed.map((finding) => [finding.level, finding.trigger.id, finding.text]), [['error', 'd', M.en.pWord], ['error', 'c', M.en.pPosts]])
  }
  // "Any text" and "Any post" are chosen by having no list at all.
  for (const trigger of [dm({ cooldown_s: 600 }), comment({}), comment({ whole_word: ['guide'], media_ids: ['m1'] }), { id: 'w', type: 'welcome' }]) {
    assert.deepEqual(ready([trigger]), { unfinished: false, listed: [] }, JSON.stringify(trigger))
  }
  // What the server names itself is said once.
  const issue = { path: '/triggers/0/match/tag', message: 'no tag', blocking: true }
  assert.deepEqual(ready([{ id: 't', type: 'tag_added', match: { tag: '' } }], [issue], null).listed.map((finding) => finding.rule), ['unfinished'])
  // A draft of an older release may hold anything.
  assert.doesNotThrow(() => { ready([null, dm({ whole_word: 5 })]); ready('none') })
})

test('a check of another draft is refused and everything is loaded again', async () => {
  // Saved as B before the check and back to A before the last read: both reads of the flow see A.
  let checks = 0
  const check = async (revision) => {
    const stored = ++checks === 1 ? 'B' : 'A'
    if (revision !== undefined && revision !== stored) throw new ApiError(409, 'conflict', 'changed', [], '/check')
    return [{ level: 'error', rule: 'placeholder', text: `of ${stored}` }]
  }
  let reviews = 0
  const ask = { review: async () => { reviews++; return { revision: 'A' } }, flow: async () => ({ revision: 'A' }), check }
  const { findings } = await loadReview(ask)
  assert.deepEqual([findings.map((finding) => finding.text), reviews], [['of A'], 2])
  reviews = 0
  await assert.rejects(loadReview({ ...ask, check: async () => { throw new ApiError(409, 'conflict', 'changed', [], '/check') } }), Unsettled)
  assert.equal(reviews, 3)
})

test('the check names the revision of the review to the server', async () => {
  const answers = { '/review': { revision: 'r7', live_version: null, agent: null }, '': { revision: 'r7', active_version: null, agent: null }, '/check': [] }
  const sent = []
  const real = globalThis.fetch
  globalThis.fetch = async (url, init) => {
    const part = new URL(url, 'https://panel.example').pathname.split('/flows/x')[1]
    sent.push([part, new Headers(init.headers).get('If-Match')])
    return new Response(JSON.stringify({ ok: true, data: answers[part] }))
  }
  try { await load('x', 'en', new AbortController().signal) } finally { globalThis.fetch = real }
  assert.deepEqual(sent.filter(([, revision]) => revision !== null), [['/check', 'r7']])
})

/** A flow with version 1 live, which `change` touches during the check of these loads: the draft stays the same. */
function moving(change, loads = [1]) {
  let state = { revision: 'A', active_version: 1, agent: null }
  let checks = 0, reviews = 0
  return {
    reviews: () => reviews,
    review: async () => { reviews++; return { revision: state.revision, live_version: state.active_version, agent: state.agent } },
    flow: async () => ({ ...state }),
    check: async () => { if (loads.includes(++checks)) state = { ...state, ...change(state) }; return [] },
  }
}
const elsewhere = {
  'stopped or started': (state) => ({ active_version: state.active_version === null ? 1 : null }),
  published: (state) => ({ active_version: state.active_version + 1 }),
  'marked or unmarked': (state) => ({ agent: state.agent ? null : { name: 'Helper', at: 5 } }),
  'prepared again': (state) => ({ agent: { name: 'Helper', at: (state.agent?.at ?? 0) + 1 } }),
}

test('a flow that was stopped or published during the load is loaded again with its comparison', async () => {
  for (const [name, change] of Object.entries(elsewhere)) {
    const ask = moving(change)
    const { review, flow } = await loadReview(ask)
    assert.deepEqual([review.live_version, review.agent, ask.reviews()], [flow.active_version, flow.agent, 2], name)
    await assert.rejects(loadReview(moving(change, [1, 2, 3])), Unsettled, name)
  }
})

test('conflicts of the check and moves of the flow are counted together', async () => {
  const ask = moving(elsewhere.published, [2, 3])
  const check = ask.check
  let asked = 0
  ask.check = async () => { await check(); if (++asked === 1) throw new ApiError(409, 'conflict', 'changed', [], '/check'); return [] }
  await assert.rejects(loadReview(ask), Unsettled)
  assert.equal(ask.reviews(), 3)
})

const failed = (status) => ({ error: new ApiError(status, 'x', 'Refused', [{ path: '/p', message: 'm' }], '/publish') })

test('a conflict starts a new load, so the old comparison is not kept under the words about a new one', () => {
  const pressed = sending(IDLE, 'send')
  assert.deepEqual([pressed.busy, pressed.round], [true, 0])
  const moved = sending(pressed, failed(409))
  assert.deepEqual([moved.busy, moved.moved, moved.round, moved.failure], [false, true, 1, undefined])
  // "Try again" after the new load failed is one more load, and it is still known why.
  assert.deepEqual([sending(moved, 'again').round, sending(moved, 'again').moved], [2, true])
  assert.deepEqual(sending(moved, 'send'), { ...IDLE, round: 1, busy: true })
  const refused = sending(pressed, failed(422))
  assert.deepEqual([refused.round, refused.refused, refused.failure], [0, [{ path: '/p', message: 'm' }], undefined])
})

test('any other failure of publishing is kept for the window itself and gone at the next try', () => {
  for (const step of [failed(500), failed(404), { error: new NetworkError('/publish', null) }]) {
    const state = sending(sending(IDLE, 'send'), step)
    assert.deepEqual([state.busy, state.round, state.failure], [false, 0, step.error])
    assert.equal(sending(state, 'send').failure, undefined)
  }
})

const labels = { title: 'Review', close: 'Close', editor: 'Open in the editor', publish: 'Publish' }
function frame(extra) {
  const pressed = []
  const props = {
    labels, busy: false, ready: true, canEdit: true, failure: null, children: 'comparison',
    onClose: () => pressed.push('close'), onEdit: () => pressed.push('edit'), onPublish: () => pressed.push('publish'), ...extra,
  }
  // The cross, Escape and a click beside the window all go through `onClose` of the dialog.
  const dialog = Frame(props)
  const buttons = [dialog.props.footer.props.children].flat().filter(Boolean)
  dialog.props.onClose()
  for (const button of buttons.slice(0, 2)) button.props.onClick()
  return { pressed, off: buttons.map((button) => !!(button.props.disabled || button.props.busy)), html: renderToStaticMarkup(createElement(Frame, props)) }
}

test('the window cannot be closed or left while publishing runs', () => {
  assert.deepEqual(frame({}).pressed, ['close', 'close', 'edit'])
  assert.deepEqual(frame({}).off, [false, false, false])
  const busy = frame({ busy: true })
  assert.deepEqual(busy.pressed, [])
  assert.deepEqual(busy.off, [true, true, true])
})

test('a failure is an alert inside the window, above its buttons', () => {
  assert.ok(!frame({}).html.includes('role="alert"'))
  const { html } = frame({ failure: 'No connection to the server' })
  const [alert, text, foot] = ['role="alert"', 'No connection to the server', 'class="dialog__foot"'].map((part) => html.indexOf(part))
  assert.ok(html.indexOf('class="dialog__body"') < alert && alert < text && text < foot, html)
  assert.ok(html.indexOf('<dialog') === 0 && html.endsWith('</dialog>'))
})

test('the second Escape is held only as long as it is asked for', () => {
  const press = (key) => {
    const event = Object.assign(new Event('keydown', { cancelable: true }), { key })
    window.dispatchEvent(event)
    return event.defaultPrevented
  }
  const release = holdEscape()
  assert.deepEqual([press('Escape'), press('Enter')], [true, false])
  release()
  assert.equal(press('Escape'), false)
})
