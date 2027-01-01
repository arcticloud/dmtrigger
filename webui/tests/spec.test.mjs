/** The working copy of a flow: nothing a person or an agent has saved may crash it or change its meaning. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { ReactFlowProvider } from '@xyflow/react'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

const tab = open('/')
const spec = await tab.load('pages/flows/spec.ts')
const { RandomForm } = await tab.load('pages/flows/logic.tsx')
const { StepCard } = await tab.load('pages/flows/steps.tsx')
const { RegistryProvider } = await tab.load('pages/flows/registry.tsx')
const { flowFault } = await tab.load('pages/flows/dialogs.tsx')
const { localProblems, serverProblems } = await tab.load('pages/flows/checks.ts')
const { picked } = await tab.load('pages/flows/triggers.tsx')
const { M } = await tab.load('pages/flows/text.ts')

const flow = (nodes, more) => ({ schema: 1, id: 'f', name: 'F', entry: 'start', triggers: [], variables: {}, nodes, ...more })

test('a random split without ways can be drawn and takes its first way', () => {
  assert.deepEqual(spec.percentages([]), [])
  assert.deepEqual(spec.percentages([1]), [100])
  const step = { type: 'randomizer', variants: [] }
  const doc = spec.open(flow({ start: { type: 'start', next: 'r' }, r: step }))
  const form = createElement(RandomForm, { id: 'r', spec: doc, step: doc.nodes.r, live: false, set() {}, edit() {}, lead() {}, grow() {} })
  assert.match(renderToStaticMarkup(form), /split-bar/)
})

test('the order of keys counts inside variables only, and a moved card is no change', () => {
  const nodes = { start: { type: 'start', next: 'm', ui: { x: 0, y: 0 } }, m: { type: 'message', blocks: [{ type: 'text', text: '{{flow.v}}' }] } }
  const live = flow(nodes, { variables: { v: { a: 1, b: 2 }, w: 'x' } })
  const moved = flow({ m: { blocks: nodes.m.blocks, type: 'message', ui: { x: 40, y: 8 } }, start: nodes.start }, { variables: structuredClone(live.variables) })
  assert.equal(spec.sameFlow(live, moved), true)
  assert.equal(spec.sameFlow(live, flow(nodes, { variables: { v: { b: 2, a: 1 }, w: 'x' } })), false)
  assert.equal(spec.sameFlow(live, flow(nodes, { variables: { w: 'x', v: { a: 1, b: 2 } } })), false)
})

const answering = (exits) => flow({ start: { type: 'start', next: 'ai' }, ai: { type: 'ai_answer', ...exits }, end: { type: 'end' } })
/** What an exit of the sealed AI step leads to: the type of that step, or nothing. */
const leads = (doc, exit) => doc.nodes[doc.nodes.ai[exit]]?.type

test('an AI exit that ends the conversation stays one and differs from an absent one', () => {
  for (const exit of ['unsure', 'failed']) {
    const stored = answering({ [exit]: 'end' })
    const opened = spec.open(stored)
    assert.ok(!Object.values(opened.nodes).some((step) => step.type === 'end'), 'no end card on the canvas')
    // The draft as sent, the same after a reload from the backup of the browser, and after the JSON dialog.
    for (const doc of [spec.sealDraft(opened), spec.seal(opened), spec.sealDraft(spec.open(structuredClone(opened))), spec.sealDraft(spec.open(spec.sealDraft(opened)))]) {
      assert.equal(leads(doc, exit), 'end')
      assert.deepEqual(Object.keys(doc.nodes.ai).sort(), ['type', exit].sort())
    }
    assert.equal(spec.sameFlow(stored, opened), true)
    assert.equal(spec.sameFlow(stored, answering({})), false)
    assert.equal(spec.sameFlow(spec.open(stored), spec.open(answering({}))), false)
    // Once the person has led the exit elsewhere and taken the line away again, a person is called.
    const led = spec.connect(spec.addStep(opened, spec.blankStep('delay', {}), { x: 0, y: 0 }).spec, 'ai', exit, 'start')
    assert.equal(spec.sealDraft(led).nodes.ai[exit], 'start')
    assert.equal(spec.sealDraft(spec.connect(led, 'ai', exit, '')).nodes.ai[exit], undefined)
    assert.equal(spec.sealDraft(spec.connect(opened, 'ai', exit, '')).nodes.ai[exit], undefined)
  }
})

test('the card of an AI step does not say that a person is called where the flow ends', () => {
  const card = (exits) => {
    const step = spec.open(answering(exits)).nodes.ai
    const data = { id: 'ai', step, problems: [], readOnly: true, first: false, last: false, stray: false }
    return renderToStaticMarkup(createElement(ReactFlowProvider, null, createElement(RegistryProvider, null, createElement(StepCard, { id: 'ai', data, selected: false }))))
  }
  const waiting = (html) => html.split('waits for your reply').length - 1
  assert.equal(waiting(card({})), 2)
  assert.equal(waiting(card({ unsure: 'end' })), 1)
  assert.equal(waiting(card({ unsure: 'end', failed: 'end' })), 0)
})

const notify = (action) => flow({ start: { type: 'start', next: 'a' }, a: { type: 'action', actions: [action], next: '' } })
const sends = (...blocks) => flow({ start: { type: 'start', next: 'm' }, m: { type: 'message', blocks, next: '' } })
const hi = { type: 'text', text: 'Hi' }

test('JSON that would crash the editor is refused with the place of the fault', () => {
  for (const [doc, place] of [
    [notify({ type: 'notify_admin' }), '/nodes/a/actions/0/text'],
    [notify({ type: 'http_request', method: 'POST' }), '/nodes/a/actions/0/url'],
    [notify({ type: 'http_request', method: 'GET', url: '', response_map: { city: 'data' } }), '/nodes/a/actions/0/response_map'],
    [notify(null), '/nodes/a/actions/0'],
    [sends(hi, { type: 'buttons', buttons: [{ id: 'b', type: 'postback', next: '' }] }), '/nodes/m/blocks/1/buttons/0/title'],
    [sends(hi, { type: 'buttons', buttons: [{ id: 'b', type: 'url', title: 'Open' }] }), '/nodes/m/blocks/1/buttons/0/url'],
    [sends(hi, { type: 'buttons' }), '/nodes/m/blocks/1/buttons'],
    [sends(hi, { type: 'quick_replies', replies: [{ id: 'r', next: '' }] }), '/nodes/m/blocks/1/replies/0/title'],
    [sends(hi, { type: 'image' }), '/nodes/m/blocks/1/url'],
    [sends({ ...hi, variants: 'Hey' }), '/nodes/m/blocks/0/variants'],
    [sends(hi, null), '/nodes/m/blocks/1'],
    [sends({ type: 'cards', cards: [{ subtitle: 'x' }] }), '/nodes/m/blocks/0/cards/0/title'],
    [sends({ type: 'cards', cards: [{ title: 'x', image_url: null }] }), '/nodes/m/blocks/0/cards/0/image_url'],
    [sends({ type: 'cards', cards: [{ title: 'x', buttons: null }] }), '/nodes/m/blocks/0/cards/0/buttons'],
    [sends({ type: 'image', url: '' }), '/nodes/m/blocks'],
    [flow({ start: { type: 'start', next: '' } }, { triggers: [{ id: 't', type: 'dm_keyword', match: { exclude: 'no' } }] }), '/triggers/0/match/exclude'],
    [flow({ start: { type: 'start', next: '' } }, { triggers: [{ id: 't', type: 'external_event', match: { name: 5 } }] }), '/triggers/0/match/name'],
    [{ name: 'x' }, ''],
  ]) assert.equal(flowFault(doc), place)
})

test('an unfinished draft that the server keeps can be applied and read', () => {
  for (const doc of [
    sends(), sends(hi, { type: 'buttons', buttons: [] }), sends(hi, { type: 'quick_replies', replies: [] }), sends({ type: 'cards', cards: [] }),
    notify({ type: 'start_flow' }), notify({ type: 'http_request', method: 'GET', url: '' }), flow({ start: { type: 'start', next: 'a' }, a: { type: 'action', actions: [] } }),
    flow({ start: { type: 'start' }, b: { type: 'booking' }, r: { type: 'randomizer', variants: [] }, c: { type: 'condition', branches: [], else: '' } }),
  ]) {
    assert.equal(flowFault(doc), null)
    localProblems(spec.open(doc), M.en)
  }
})

test('a tag that is created late goes into the triggers as they are now, or nowhere', () => {
  const asked = { id: 't', type: 'tag_added', match: { tag: '' } }
  const other = { id: 'd', type: 'dm_keyword', match: { whole_word: ['sale'] } }
  const answer = picked(asked, 'tag', 'vip')
  // Meanwhile a trigger was added before it and its own settings were changed.
  assert.deepEqual(answer([other, { ...asked, match: { tag: '', cooldown_s: 60 } }]), [other, { id: 't', type: 'tag_added', match: { tag: 'vip', cooldown_s: 60 } }])
  for (const now of [[], [other], [{ ...asked, match: { tag: 'lead' } }, other], [{ id: 't', type: 'field_changed', match: { field: '' } }]]) {
    assert.equal(answer(now), now, 'the same list, so nothing is edited')
  }
  assert.deepEqual(picked({ id: 'f', type: 'field_changed', match: { field: 'city' } }, 'field', 'age')([{ id: 'f', type: 'field_changed', match: { field: 'city' } }]), [{ id: 'f', type: 'field_changed', match: { field: 'age' } }])
})

test('what the server refuses in a tag, a field or a first answer is said in plain words and holds the publication', () => {
  const doc = spec.open(flow({ start: { type: 'start', next: '' } }))
  const said = (path, message) => serverProblems([{ path, message }], doc, [], M.en).map(({ text, level }) => [text, level])
  for (const [path, message, text] of [
    ['/nodes/start/actions/0/tag', "a tag key is at most 40 latin letters, digits, '_' and '-', the first one a letter or digit", 'pTagKey'],
    ['/nodes/start/actions/0/field', 'this field does not exist', 'pFieldGone'],
    ['/nodes/start/save_to', 'this field does not exist', 'pFieldGone'],
    ['/nodes/start/save_to', 'the answers of this question do not fit the type of this field', 'pAnswerType'],
    ['/nodes/start/actions/0/value', 'number value must be a finite int or float', 'pFieldWrong'],
    ['/nodes/start/blocks', 'a link cannot be sent in the first answer to a comment or in a reply under it: send the link after the tap', 'pLinkFirst'],
    ['/nodes/start/blocks', 'a reply under a comment needs a comment, and a run can get here without one: set "when": {"source": "comment"}', 'pNoComment'],
  ]) {
    assert.ok(M.en[text] && M.ru[text], text)
    assert.deepEqual(said(path, message), [[M.en[text], 'publish']])
  }
})
