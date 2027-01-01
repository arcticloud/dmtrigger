/** The list of flows and what the review of one says is wrong with it. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

const flow = (id, more = {}) => ({
  id, name: id, status: 'draft', updated_at: 1, agent: null, stats: null,
  draft: { schema: 1, id, name: id, entry: 'start', nodes: { start: { type: 'start', next: '' } }, triggers: [] }, ...more,
})
const waits = (id) => flow(id, { agent: { name: 'helper', at: 1 } })

// One copy of the panel for every drawing: its provider reads the chosen language again each time.
const panel = open('/')
const modules = {}
const FILES = ['i18n.tsx', 'ui/index.tsx', 'pages/flows/registry.tsx', 'pages/flows/list.tsx', 'pages/flows/review.tsx']
for (const file of FILES) {
  modules[file] = await panel.load(file)
}

/** Markup inside what the panel puts around a page, as plain text. */
async function drawn(lang, file, name, props) {
  globalThis.localStorage.setItem('lang', lang)
  const [{ LangProvider }, { FeedbackProvider }, { RegistryProvider }, loaded] = [
    modules['i18n.tsx'], modules['ui/index.tsx'], modules['pages/flows/registry.tsx'], modules[file]]
  const html = renderToStaticMarkup(createElement(LangProvider, null, createElement(FeedbackProvider, null,
    createElement(RegistryProvider, { flows: [] }, createElement(loaded[name], props)))))
  return html.replace(/<br\/>/g, ' | ').replace(/<!-- -->/g, '').replace(/<\/(p|li|h3)>/g, '\n').replace(/<[^>]*>/g, '')
    .replaceAll('&#x27;', "'").replaceAll('&quot;', '"')
}
const list = (flows) => drawn('en', 'pages/flows/list.tsx', 'View',
  { flows: { data: flows, loading: false, reload() {}, setData() {} } })

test('a stored draft without triggers, or with nothing in their place, leaves the list usable', async () => {
  const none = flow('none'), hole = flow('hole')
  delete none.draft.triggers
  hole.draft.triggers = [null, 'x']
  const word = flow('word')
  word.draft.triggers = [null, { id: 't', type: 'comment_keyword', match: { whole_word: ['guide'] } }]
  const text = await list([none, hole, word, waits('ready')])
  for (const id of ['none', 'hole', 'word', 'ready']) assert.ok(text.includes(id), id)
  assert.ok(text.includes('guide') && text.includes('See changes'))
})

test('the review of such a draft still pairs the triggers that can be read', async () => {
  const tab = open('/')
  const { reviewModel, R } = await tab.load('pages/flows/reviewmodel.ts')
  const { describer } = await tab.load('pages/flows/describe.ts')
  const { M } = await tab.load('pages/flows/text.ts')
  const names = { tags: [], fields: [], sequences: [], flows: [], links: [], products: [], services: [] }
  const describe = describer(M.en, 'en', names)
  const doc = { entry: 'start' }
  const triggers = { before: [null], after: [null, { id: 't', type: 'welcome' }] }
  const review = { triggers, steps: [], settings: { before: doc, after: doc } }
  const model = reviewModel(review, { nodes: {} }, describe, R.en)
  assert.deepEqual(model.triggers.map(({ id, change }) => [id, change]), [['t', 'added']])
})

test('a draft that waits on the second page is counted and can be reviewed', async () => {
  const tab = open('/')
  const all = [...Array.from({ length: 200 }, (_, at) => flow(`a${at}`)), waits('zz')]
  const offsets = []
  globalThis.fetch = async (url) => {
    const query = new URL(url, 'https://panel.example').searchParams
    const [limit, offset] = [Number(query.get('limit')), Number(query.get('offset') ?? 0)]
    offsets.push(offset)
    return new Response(JSON.stringify({ ok: true, data: all.slice(offset, offset + limit) }))
  }
  const { loadList } = await tab.load('pages/flows/list.tsx')
  const flows = await loadList()
  assert.deepEqual([offsets, flows.length], [[0, 200], 201])
  const text = await list(flows)
  assert.ok(text.includes('Waiting for review 1') && text.includes('See changes'))
})

const DRAFT = {
  schema: 1, id: 'f', name: 'F', entry: 'start', triggers: [{ id: 't', type: 'welcome', match: {} }],
  nodes: { start: { type: 'start', next: 'hi' }, hi: { type: 'message', blocks: [{ type: 'text', text: '' }] } },
}
const review = (live) => ({
  revision: 'r', agent: null, live_version: live, same: false, hidden_changes: false, triggers: { before: [], after: [] },
  steps: [], settings: { before: null, after: { entry: 'start' } }, taken_words: [],
  summary: { words_added: [], words_removed: [], links_added: [], links_removed: [], request_hosts: [], actions: [] },
})
const changes = (lang, status, findings = []) => drawn(lang, 'pages/flows/review.tsx', 'Changes',
  { review: review(null), flow: flow('f', { status, draft: DRAFT }), findings, listed: findings, unfinished: false, when: String })

test('what keeps a flow unfinished is said in the language of the panel, with the step in words', async () => {
  const findings = ['/nodes/hi/blocks/0/text: message text must be a nonblank string',
    '/nodes/start/next: required reference is missing'].map((text) => ({ level: 'error', rule: 'unfinished', text }))
  const ru = await changes('ru', 'draft', findings)
  assert.match(ru, /Сообщение \| Напишите текст этого шага\./)
  assert.match(ru, /Линия от этого шага пока никуда не ведёт\./)
  assert.doesNotMatch(ru, /nonblank|required reference|\/nodes\//)
  const en = await changes('en', 'draft', findings)
  assert.match(en, /Message \| Write the text of this step\./)
  assert.match(en, /A line from this step does not lead anywhere yet\./)
  assert.doesNotMatch(en, /nonblank|required reference|\/nodes\//)
})

test('a refused publication is put in words, and what the panel does not know keeps its own text', async () => {
  const issue = (lang, path, message) => drawn(lang, 'pages/flows/review.tsx', 'Issue', { draft: DRAFT, path, message })
  const goneRu = await issue('ru', '/nodes/hi', 'flow does not exist')
  assert.match(goneRu, /^Сообщение \| Сценария, который запускает этот шаг/)
  const goneEn = await issue('en', '/nodes/hi', 'flow does not exist')
  assert.match(goneEn, /^Message \| The flow this step starts no longer exists/)
  const long = 'text is over 1000 UTF-8 bytes for a plain DM'
  assert.match(await issue('ru', '/nodes/hi/blocks', long), /слишком длинный/)
  assert.match(await issue('ru', '/nodes/hi/x', 'something new'), /^Сообщение \| something new$/)
  assert.equal(await issue('ru', '/variables/x', 'something new'), '/variables/x | something new')
  assert.match(await issue('ru', '/triggers/0/match', 'something new'), /^[^/]+ \| something new$/)
})

test('the flow as loaded says that it is stopped', async () => {
  assert.match(await changes('en', 'stopped'), /The flow is stopped now\./)
  assert.doesNotMatch(await changes('en', 'stopped'), /never been published|New flow/)
  assert.match(await changes('en', 'draft'), /never been published/)
})

/** A live flow whose published triggers answer these words, with these in its draft. */
const published = (live, draft) => {
  const dm = (words) => words.map((word) => ({ id: word, type: 'dm_keyword', match: { whole_word: [word] } }))
  const item = flow('running', { status: 'live', live_triggers: live && dm(live) })
  item.draft.triggers = dm(draft)
  return item
}

test('the row of a live flow tells what starts the published version, and names the draft when it differs', async () => {
  const both = await list([published(['guide'], ['sale'])])
  assert.match(both, /guide[\s\S]*In the draft:[\s\S]*sale/)
  assert.ok(both.indexOf('sale') > both.indexOf('In the draft:'), 'the unpublished word stands only under the name of the draft')
  const ru = await drawn('ru', 'pages/flows/list.tsx', 'View', { flows: { data: [published(['guide'], ['sale'])], loading: false, reload() {}, setData() {} } })
  assert.match(ru, /guide[\s\S]*В черновике:[\s\S]*sale/)

  const same = await list([published(['guide', 'sale'], ['sale', 'guide'])])
  assert.ok(same.includes('guide') && !same.includes('In the draft'))

  const empty = await list([published([], ['sale'])])
  assert.match(empty, /Nothing starts it yet[\s\S]*In the draft:[\s\S]*sale/)

  // An older server sends no `live_triggers`, and a flow that is not live is described by its draft.
  const old = await list([published(undefined, ['sale'])])
  assert.ok(old.includes('sale') && !old.includes('In the draft'))
  const stopped = await list([{ ...published([], ['sale']), status: 'stopped' }])
  assert.ok(stopped.includes('sale') && !stopped.includes('In the draft'))
})

test('a publication from the list is shown at once, also when the list cannot be loaded again', async (t) => {
  const agent = { name: 'helper', at: 1 }
  const stale = flow('zz', { agent, live_triggers: [] })
  const triggers = [{ id: 't', type: 'dm_keyword', match: { whole_word: ['sale'] } }]
  const version = { flow_id: 'zz', version: 1, spec: { ...stale.draft, triggers }, created_at: 2 }
  const server = {
    'GET /api/v1/flows': [200, { ok: true, data: [stale] }],
    'POST /api/v1/flows/zz/publish': [201, { ok: true, data: version }],
  }
  const tab = open('/', { server })
  Object.assign(window, { HTMLIFrameElement: class {} })
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
  const { useResource } = await tab.load('lib/data.ts')
  const { loadList, publishedInList } = await tab.load('pages/flows/list.tsx')
  const { request } = await tab.load('client.ts')
  let flows
  const Probe = () => { flows = useResource('flows', loadList); return null }
  const root = createRoot({ nodeType: 1, nodeName: 'DIV', tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml', addEventListener() {}, removeEventListener() {}, ownerDocument: { nodeType: 9, addEventListener() {}, removeEventListener() {} } })
  const settle = (work) => act(async () => { await work?.(); await new Promise((done) => setTimeout(done, 20)) })
  t.after(() => act(async () => root.unmount()))
  await settle(() => root.render(createElement(Probe)))
  server['GET /api/v1/flows'] = [500, { ok: false, error: { code: 'x', message: 'down', details: [] } }]
  await settle(async () => publishedInList(flows, await request('POST', '/flows/zz/publish')))
  globalThis.IS_REACT_ACT_ENVIRONMENT = false
  assert.equal(tab.asked.filter(({ name }) => name === 'GET /api/v1/flows').length, 2, 'the list was asked for again')
  assert.ok(flows.error)
  for (const [lang, live, failed, retry] of [['en', 'Live', 'Could not refresh the list', 'Try again'], ['ru', 'Работает', 'Не получилось обновить список', 'Попробовать ещё раз']]) {
    const text = await drawn(lang, 'pages/flows/list.tsx', 'View', { flows })
    for (const part of [live, failed, retry, 'sale']) assert.ok(text.includes(part), part)
    assert.doesNotMatch(text, /Waiting for review|Ждёт проверки|Ждут проверки|In the draft|В черновике/)
  }
  // Without a failure there is no such line.
  assert.ok(!(await list([stale])).includes('Could not refresh'))
})

test('one malformed old draft never breaks the list: what is not a list of words is left out', async () => {
  const bad = flow('bad')
  bad.draft.triggers = [
    { id: 'a', type: 'ad_click', match: { ad_ids: 7 } },
    { id: 'b', type: 'ref_link', match: { ref: 'site', ad_ids: {} } },
    { id: 'c', type: 'comment_keyword', match: { whole_word: 5, equals: {}, starts_with: 'guide', contains: [null, 3, { a: 1 }, 'sale'] } },
    { id: 'd', type: 'external_event', match: { name: { a: 1 } } },
    { id: 'e', type: 'postback', match: { payload: ['x', { a: 1 }] } },
    { id: 'f', type: 'tag_added', match: { tag: 9 } },
  ]
  const live = flow('live', { status: 'live', live_triggers: [{ id: 'g', type: 'ad_click', match: { ad_ids: 8, ref: [{}] } }] })
  const text = await list([bad, live, waits('ready')])
  for (const part of ['bad', 'live', 'ready', 'See changes', 'sale']) assert.ok(text.includes(part), part)
  assert.ok(!text.includes('[object Object]') && !text.includes('guide'))
})
