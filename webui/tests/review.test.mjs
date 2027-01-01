/** The review of a draft: nothing that differs from the live version may be missing from what a person reads. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { open } from './panel.mjs'

const tab = open('/')
const { describer } = await tab.load('pages/flows/describe.ts')
const { M } = await tab.load('pages/flows/text.ts')
const { reviewModel, R } = await tab.load('pages/flows/reviewmodel.ts')
// The dialog names the link buttons of the draft the same way.
const names = { tags: [], fields: [], sequences: [], flows: [], links: [{ key: 'hello.b2', name: 'Open' }], products: [], services: [] }
const describe = describer(M.en, 'en', names)

const say = (text, next) => ({ type: 'message', blocks: [{ type: 'text', text }], next })
const SPEC = {
  schema: 1, id: 'all', name: 'Everything', entry: 'start', variables: { code: 'A1' },
  triggers: [
    { id: 'c', type: 'comment_keyword', match: { whole_word: ['guide'], contains: ['gui'], exclude: ['no'], media_ids: ['m1'], first_comment_per_user_per_post: true, cooldown_s: 600 } },
    { id: 'n', type: 'comment_keyword', match: { equals: ['x'], starts_with: ['y'], not_contains: ['z'], next_media: true } },
    { id: 'r', type: 'ad_click', match: { ref: ['site'], ad_ids: ['7'] } },
    { id: 'p', type: 'postback', match: { payload: 'menu' } },
    { id: 'e', type: 'external_event', match: { name: 'paid' } },
    { id: 't', type: 'tag_added', match: { tag: 'lead' } },
    { id: 'f', type: 'field_changed', match: { field: 'city' } },
  ],
  nodes: {
    start: { type: 'start', next: 'hello', ui: { x: 0, y: 0 } },
    hello: {
      type: 'message', channel: 'instagram', delivery: 'auto', when: { source: 'comment' }, next: 'ask', blocks: [
        { type: 'text', text: 'Hi {{contact.username}}', variants: ['Hello', 'Hey'] },
        { type: 'image', url: 'https://example.com/a.png' },
        { type: 'buttons', buttons: [{ id: 'b1', type: 'postback', title: 'Get', next: 'wait' }, { id: 'b2', type: 'url', title: 'Open', url: 'https://example.com/g' }, { id: 'b3', type: 'url', title: 'Pay', product: 'course' }] },
      ],
    },
    quick: { type: 'message', blocks: [{ type: 'text', text: 'Which?' }, { type: 'quick_replies', replies: [{ id: 'q1', title: 'One', next: 'hello' }] }] },
    cards: { type: 'message', blocks: [{ type: 'cards', cards: [{ title: 'Card', subtitle: 'Below', image_url: 'https://example.com/c.png', buttons: [{ id: 'k', type: 'url', title: 'See', url: 'https://example.com/see' }] }] }] },
    reply: { type: 'message', delivery: 'comment_reply', blocks: [{ type: 'text', text: 'Sent' }] },
    ask: { type: 'question', text: 'Email?', retry_text: 'Again?', save_to: 'contact.email', format: 'email', max_retries: 2, timeout_s: 3600, next: 'if', else: 'reply' },
    if: { type: 'condition', branches: [{ when: { field: 'contact.tags', op: 'contains', value: 'vip' }, next: 'split' }, { when: { field: 'link.hello.b2', op: 'is_true' }, next: 'quick' }], else: 'do' },
    split: { type: 'randomizer', variants: [{ weight: 60, next: 'cards' }, { weight: 40, next: 'ai' }] },
    wait: { type: 'delay', seconds: 5, seconds_max: 15, next: 'jump' },
    later: { type: 'delay', until: '2027-01-02T10:00:00Z', next: 'jump' },
    do: { type: 'action', next: 'book', actions: [
      { type: 'add_tag', tag: 'lead' }, { type: 'remove_tag', tag: 'cold' }, { type: 'set_field', field: 'city', value: 'Rome' }, { type: 'unset_field', field: 'age' },
      { type: 'set_optin' }, { type: 'start_flow', flow_id: 'next' }, { type: 'subscribe_sequence', sequence: 'week' }, { type: 'unsubscribe_sequence', sequence: 'old' },
      { type: 'http_request', url: 'https://api.example.com/v1/lead?k=1', method: 'POST', body: { a: ['b'] }, response_map: { city: ['data', 'city'] } },
      { type: 'notify_admin', text: 'New lead' }, { type: 'pause_automation', seconds: 60 }, { type: 'assign_thread', assignee: 'anna' }, { type: 'set_thread_status', status: 'open' },
    ] },
    jump: { type: 'goto', target: 'ask' },
    ai: { type: 'ai_answer', instructions: 'Be short', save_question_from: 'last_message', answered: 'reply', unsure: 'ask', failed: 'jump' },
    book: { type: 'booking', service: 'call', manage: false, day_text: 'Day?', time_text: 'Time?', confirmed_text: 'Done', pending_text: 'Wait', none_text: 'No', timeout_s: 120, booked: 'reply', none: 'jump', timeout: 'ask' },
    own: { type: 'booking', manage: true, manage_text: 'Yours', cancelled_text: 'Gone', none_text: 'None', booked: '' },
    end: { type: 'end' },
  },
}

const clone = (value) => structuredClone(value)
const drawn = (node) => { const { ui: _, ...rest } = node; return JSON.stringify(rest) }
/** What `GET /flows/{id}/review` answers for these two documents. */
function answer(before, after) {
  const settings = (doc) => doc && Object.fromEntries(Object.entries(doc).filter(([key]) => !['id', 'triggers', 'nodes'].includes(key)))
  const nodes = [before?.nodes ?? {}, after.nodes]
  const steps = [...new Set(nodes.flatMap(Object.keys))].sort().flatMap((id) => {
    const [a, b] = [nodes[0][id], nodes[1][id]]
    if (a && b && drawn(a) === drawn(b)) return []
    return [{ id, change: !a ? 'added' : !b ? 'removed' : 'changed', before: a ?? null, after: b ?? null }]
  })
  return { triggers: { before: before?.triggers ?? [], after: after.triggers }, steps, settings: { before: settings(before), after: settings(after) } }
}
const model = (before, after) => reviewModel(answer(before, after), after, describe, R.en)
const rows = (m) => [...m.triggers, ...m.steps].flatMap((card) => card.rows).concat(m.settings)

function* paths(value, path = []) {
  if (value && typeof value === 'object') for (const [key, item] of Object.entries(value)) yield* paths(item, [...path, key])
  else yield path
}
const changed = (value) => typeof value === 'number' ? value + 7 : typeof value === 'boolean' ? !value : `${value}x`
function edit(path, change) {
  const next = clone(SPEC)
  const holder = path.slice(0, -1).reduce((at, key) => at[key], next)
  const key = path[path.length - 1]
  const value = change(holder[key])
  if (value !== undefined) holder[key] = value
  else if (Array.isArray(holder)) holder.splice(Number(key), 1)
  else delete holder[key]
  return next
}
/** `id` of the document is not part of the review; `ui` is only where a card lies on the canvas. */
const fields = [...paths(SPEC)].filter((path) => path.join('.') !== 'id' && !path.includes('ui'))

test('nothing differs, nothing is listed', () => {
  assert.deepEqual(model(SPEC, clone(SPEC)), { triggers: [], steps: [], settings: [], actions: [] })
})

test('every field changed or taken away on its own is in the review, with two different sides', () => {
  assert.ok(fields.length > 150)
  for (const path of fields) {
    for (const change of [changed, () => undefined]) {
      const found = rows(model(SPEC, edit(path, change)))
      assert.ok(found.length, `${path.join('.')} is missing from the review`)
      for (const row of found) assert.notDeepEqual(row.before, row.after, `${path.join('.')}: ${row.label} reads the same on both sides`)
    }
  }
})

test('every field of a flow that was never published changes what is read', () => {
  const read = (doc) => JSON.stringify(model(null, doc))
  const first = read(SPEC)
  for (const path of fields.filter((path) => path[path.length - 1] !== 'id' && path[0] !== 'schema')) {
    assert.notEqual(read(edit(path, changed)), first, `${path.join('.')} of a new flow cannot be seen`)
  }
  assert.ok(!rows(model(null, SPEC)).some((row) => row.raw), 'a flow of known fields needs no JSON paths')
})

test('a difference that the sentences cannot show is listed with its JSON path and value', () => {
  const raw = (path, value) => rows(model(SPEC, edit(path, () => value))).filter((row) => row.raw)
  assert.deepEqual(raw(['nodes', 'hello', 'mood'], 'happy'), [{ label: '/nodes/hello/mood', before: undefined, after: ['"happy"'], raw: true }])
  assert.deepEqual(raw(['triggers', '0', 'match', 'fuzzy'], true).map((row) => row.label), ['/triggers/c/match/fuzzy'])
  assert.deepEqual(raw(['nodes', 'hello', 'blocks', '2', 'buttons', '0', 'id'], 'other').map((row) => row.label), ['/nodes/hello/blocks/2/buttons/0/id'])
  // An hour and a minute and a second is read as an hour and a minute.
  const long = edit(['nodes', 'ask', 'timeout_s'], () => 3660)
  const longer = clone(long)
  longer.nodes.ask.timeout_s = 3661
  assert.deepEqual(rows(model(long, longer)), [{ label: '/nodes/ask/timeout_s', before: ['3660'], after: ['3661'], raw: true }])
  // A value that the operator does not use is not read on its side.
  const yes = edit(['nodes', 'if', 'branches', '0', 'when'], () => ({ field: 'contact.first_name', op: 'exists', value: 'other' }))
  assert.ok(rows(model(SPEC, yes)).some((row) => row.label === '/nodes/if/branches/0/when/value'))
})

test('two steps that read the same are told apart, and the order of the triggers counts', () => {
  const twins = edit(['nodes', 'twin'], () => say('Sent', 'end'))
  twins.nodes.start.next = 'twin'
  const after = clone(twins)
  twins.nodes.plain = say('Sent', 'end')
  after.nodes.plain = say('Sent', 'end')
  after.nodes.start.next = 'plain'
  const [row] = model(twins, after).steps[0].rows
  assert.deepEqual([row.before, row.after], [['→ Message: Sent (twin)'], ['→ Message: Sent (plain)']])
  const turned = clone(SPEC)
  turned.triggers.reverse()
  assert.equal(model(SPEC, turned).settings[0].label, R.en.triggerOrder)
})

test('new steps say what they do to people, and addresses stay whole', () => {
  const found = model(null, SPEC)
  assert.ok(found.actions.includes(M.en.sAddTag('lead')) && found.actions.includes(M.en.sAssign('anna')))
  assert.ok(rows(found).some((row) => row.after?.some((part) => part.url === 'https://api.example.com/v1/lead?k=1')))
  assert.deepEqual(model(SPEC, clone(SPEC)).actions, [])
})

/** A flow of the start and the given steps, and the card of one step in a review. */
const flow = (nodes, triggers = []) => ({ schema: 1, id: 'x', name: 'X', entry: 'start', triggers, nodes })
const card = (m, id) => m.steps.find((one) => one.id === id)
const sides = (row) => [row.before, row.after]

test('the live side is told in the texts of the live version', () => {
  const link = (title) => ({ type: 'message', blocks: [{ type: 'text', text: 'Look' }, { type: 'buttons', buttons: [{ id: 'u', type: 'url', title, url: 'https://example.com/' }] }] })
  const check = (next) => ({ type: 'condition', branches: [{ when: { field: 'link.page.u', op: 'is_true' }, next }], else: '' })
  const before = flow({ start: { type: 'start', next: 'a' }, a: say('Hi', ''), page: link('Open'), check: check('a') })
  const after = flow({ start: { type: 'start', next: 'b' }, a: say('Sale', ''), b: say('Bye', ''), page: link('Buy'), check: check('b') })
  const found = model(before, after)
  assert.deepEqual(sides(card(found, 'start').rows[0]), [['→ Message: Hi'], ['→ Message: Bye']])
  assert.deepEqual(sides(card(found, 'check').rows[0]), [['Opened the link Open → Message: Hi'], ['Opened the link Buy → Message: Bye']])
})

test('a question is said in short only when the runtime reads it that way', async () => {
  const { R: words } = await tab.load('pages/flows/reviewmodel.ts')
  const said = (lang, when) => {
    const doc = flow({ start: { type: 'start', next: 'if' }, if: { type: 'condition', branches: [{ when, next: '' }], else: '' } })
    const one = card(reviewModel(answer(null, doc), doc, describer(M[lang], lang, names), words[lang]), 'if')
    return [one.title, one.rows[0].after[0].split(' → ')[0]]
  }
  for (const [lang, when, line] of [
    ['en', { field: 'contact.optin', op: 'neq', value: 'in' }, 'Consent to messages: is not “in”'],
    ['ru', { field: 'contact.optin', op: 'neq', value: 'in' }, `${words.ru.askOptin}: ${M.ru.opNeq} ${words.ru.quoted('in')}`],
    ['en', { field: 'contact.is_follower', op: 'eq', value: false }, 'Follows you: is no'],
    ['ru', { field: 'contact.is_follower', op: 'eq', value: false }, `${words.ru.askFollower}: ${M.ru.opEq} ${words.ru.no}`],
    ['en', { field: 'contact.optin', op: 'eq', value: 'out' }, 'Refused to get messages'],
    ['en', { field: 'contact.optin', op: 'eq', value: 'in' }, M.en.cOptin],
    ['en', { field: 'contact.is_follower', op: 'is_false' }, M.en.notFollower],
    ['en', { field: 'contact.tags', op: 'eq', value: 'vip' }, 'Tags: is “vip”'],
    ['en', { field: 'link.hello.b2', op: 'exists' }, 'Opened the link (…): exists, even if it is empty'],
    // The runtime asks only whether the property is there (render.py), and `null` is there: "filled in" would mislead.
    ['en', { field: 'contact.email', op: 'exists' }, 'The Email field exists, even if it is empty'],
    ['ru', { field: 'contact.email', op: 'exists' }, 'Поле «Почта» есть, даже если оно пустое'],
  ]) {
    const [title, row] = said(lang, when)
    assert.equal(row, line)
    assert.ok(title.includes(line.slice(0, 30)), `${title} does not ask what ${line} asks`)
  }
})

test('every changed weight can be seen, and a branch that runs is never at 0%', () => {
  const split = (a, b, next = 'end') => flow({ start: { type: 'start', next: 's' }, s: { type: 'randomizer', variants: [{ weight: a, next }, { weight: b, next: 'end' }] }, end: { type: 'end' } })
  const ways = (m) => card(m, 's').rows.map((row) => [row.before?.[0].split(' → ')[0], row.after[0].split(' → ')[0]])
  assert.deepEqual(ways(model(null, split(1, 999))), [[undefined, 'under 1% (weight 1 of 1000)'], [undefined, 'over 99% (weight 999 of 1000)']])
  assert.deepEqual(ways(model(split(1, 1), split(100, 101, ''))), [['50% (weight 1 of 2)', '50% (weight 100 of 201)'], ['50% (weight 1 of 2)', '50% (weight 101 of 201)']])
  assert.deepEqual(ways(model(split(1, 1), split(2, 2))), [['50% (weight 1 of 2)', '50% (weight 2 of 4)'], ['50% (weight 1 of 2)', '50% (weight 2 of 4)']])
})

test('where a new trigger stands among the others can be read', () => {
  const sale = (id) => ({ id, type: 'comment_keyword', match: { whole_word: ['sale'], cooldown_s: 60 } })
  const nodes = { start: { type: 'start', next: '' } }
  const inserted = (...ids) => model(flow(nodes, [sale('a')]), flow(nodes, ids.map(sale)))
  const [first, second] = [inserted('b', 'a'), inserted('a', 'b')]
  assert.notDeepEqual(first, second)
  const name = (id) => `${M.en.nComment} (${id})`
  assert.equal(first.triggers[0].title, name('b'))
  assert.deepEqual(first.settings, [{ label: R.en.triggerOrder, before: [name('a')], after: [`${name('b')}, ${name('a')}`] }])
  assert.deepEqual(second.settings[0].after, [`${name('a')}, ${name('b')}`])
})

test('a very large draft is read at once and still leaves nothing out', () => {
  const words = (prefix) => Array.from({ length: 4000 }, (_, at) => `${prefix}${at}`)
  const dm = (list) => flow({ start: { type: 'start', next: '' } }, [{ id: 'd', type: 'dm_keyword', match: { whole_word: list } }])
  for (const [before, after] of [[null, dm(words('w'))], [dm(words('w')), dm(words('v'))], [dm(words('w')), dm([...words('w'), 'last'])]]) {
    const from = performance.now()
    const found = rows(model(before, after))
    assert.ok(performance.now() - from < 200, `took ${performance.now() - from} ms`)
    assert.ok(!found.some((row) => row.raw))
    assert.deepEqual(found[0].after.at(-1), { chip: after.triggers[0].match.whole_word.at(-1) })
  }
  const wide = (value) => edit(['nodes', 'hello', 'extra'], () => Object.fromEntries(words('k').map((key) => [key, value])))
  const from = performance.now()
  const [row] = rows(model(wide(1), wide(2)))
  assert.ok(performance.now() - from < 200, `took ${performance.now() - from} ms`)
  assert.equal(row.label, '/nodes/hello/extra')
  assert.ok(row.after[0].includes('"k3999":2'))
})

test('a list shows what a reader could not tell apart in it', () => {
  const wordings = (...variants) => edit(['nodes', 'hello', 'blocks', '0', 'variants'], () => variants)
  const raw = (before, after) => rows(model(before, after)).filter((row) => row.raw).map((row) => row.label)
  assert.deepEqual(raw(wordings('Hello ', 'Hey'), wordings('Hello', 'Yo')), ['/nodes/hello/blocks/0/variants'])
  assert.deepEqual(raw(wordings('Hello', 'Hey'), wordings('Hey', 'Hello', 'Yo')), [])
  assert.deepEqual(raw(SPEC, edit(['nodes', 'hello', 'mood'], () => ['happy'])), ['/nodes/hello/mood'])
})

test('a second copy of an action is a new action', () => {
  const twice = edit(['nodes', 'do', 'actions'], (actions) => [...actions, actions.find((one) => one.type === 'notify_admin')])
  assert.deepEqual(model(SPEC, twice).actions, [M.en.sNotify('New lead')])
})

test('each side of the trigger order names a trigger as that side has it', () => {
  const nodes = { start: { type: 'start', next: '' } }
  const dm = { id: 'a', type: 'dm_keyword', match: { whole_word: ['sale'] } }
  const hello = { id: 'b', type: 'welcome' }
  const found = model(flow(nodes, [dm, hello]), flow(nodes, [hello, { id: 'a', type: 'comment_keyword', match: { whole_word: ['sale'] } }]))
  assert.deepEqual(found.settings, [{ label: R.en.triggerOrder, before: [`${M.en.nDm}, ${M.en.nWelcome}`], after: [`${M.en.nWelcome}, ${M.en.nComment}`] }])
  assert.equal(found.triggers[0].title, M.en.nComment)
})
