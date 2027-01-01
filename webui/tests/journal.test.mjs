/** The journal in settings: what each row says, how days go and where the names come from. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

const NOW = new Date(2027, 0, 15, 18, 0)
const at = (day, hour, minute = 0, month = 0) => new Date(month === 11 ? 2026 : 2027, month, day, hour, minute).getTime() / 1000
const entry = (id, action, object, more = {}) => ({
  id, at: at(15, 12), first_at: at(15, 12), times: 1, name: 'Anna', role: 'editor', issuer: null, action, object, ...more,
})
const names = {
  flow: new Map([['spring', 'Spring guide']]), word: new Map([['gaid', 'гайд']]), key: new Map([['3', 'Phone']]),
  born: new Map([['gaid', { at: at(1, 12), live: true }]]),
}

/** The days as the panel draws them: a list of [day title, rows], each row as [sentence, link]. */
async function shown(lang, items, given = names) {
  const tab = open('/', { local: { lang } })
  const [{ LangProvider }, { Days }] = [await tab.load('i18n.tsx'), await tab.load('pages/settings/Journal.tsx')]
  const html = renderToStaticMarkup(createElement(LangProvider, null, createElement(Days, { items, names: given, now: NOW })))
  return [...html.matchAll(/<section><h3>(.*?)<\/h3><ul>(.*?)<\/ul>/g)].map(([, title, rows]) => [title,
    [...rows.matchAll(/<p>(.*?)<\/p>/g)].map(([, row]) => [row.replace(/<!-- -->|<[^>]*>/g, '').replaceAll('\u00a0', ' '), /href="([^"]*)"/.exec(row)?.[1] ?? null])])
}
const rows = async (...args) => (await shown(...args)).flatMap(([, list]) => list)

test('a row says what was done and with which key, in words that fit anybody', async () => {
  const items = [
    entry(6, 'flow.publish', 'spring'),
    entry(5, 'word.switch', 'gaid', { role: 'server', name: 'server' }),
    entry(4, 'key.close', '3', { issuer: 'shop' }),
    entry(3, 'settings', null, { times: 3, first_at: at(15, 11, 55) }),
  ]
  assert.deepEqual(await rows('ru', items), [
    ['Сценарий «Spring guide» опубликован, ключ «Anna»', '#/flows/spring'],
    ['Кодовое слово «гайд» включено или выключено, на сервере', '#/words/gaid'],
    ['Ключ «Phone» закрыт, ключ «Anna» из аккаунта «shop»', null],
    ['Настройки изменены, ключ «Anna», 3 раза с 11:55', null],
  ])
  const english = await rows('en', items)
  assert.deepEqual(english.slice(0, 3).map(([text]) => text), [
    'Published the flow “Spring guide”, key “Anna”',
    'Switched the code word “гайд” on or off, on the server',
    'Closed the key “Phone”, key “Anna” from the account “shop”',
  ])
  assert.match(english[3][0], /^Changed the settings, key “Anna”, 3 times since 11:55/)
})

test('a deleted thing is named but not linked, and an action the panel does not know shows its code', async () => {
  assert.deepEqual(await rows('en', [
    entry(5, 'flow.delete', 'spring'),                  // the same id may have been made again
    entry(4, 'flow.save', 'flow_gone'),
    entry(3, 'word.discard', 'gaid'),
    entry(2, 'key.create', '9'),
    entry(1, 'flow.archive', 'spring'),
    entry(0, 'constructor', null),
  ]), [
    ['Deleted the flow “Spring guide”, key “Anna”', null],
    ['Saved the flow flow_gone, key “Anna”', null],
    ['Discarded the draft of the code word “гайд”, key “Anna”', null],
    ['Created the key #9, key “Anna”', null],
    ['Action flow.archive “Spring guide”, key “Anna”', null],
    ['Action constructor , key “Anna”', null],
  ])
  // Without the list of flows the id stands for the name, and the link stays.
  assert.deepEqual(await rows('en', [entry(1, 'flow.save', 'spring')], { flow: null, word: null, key: null }),
    [['Saved the flow spring, key “Anna”', '#/flows/spring']])
})

test('days go from the newest, by the time of the last repeat', async () => {
  const days = await shown('en', [
    entry(4, 'settings', null, { at: at(14, 9), first_at: at(14, 9) }),
    entry(3, 'broadcast', null, { at: at(15, 8), first_at: at(15, 8) }),
    entry(2, 'sequence', null, { at: at(15, 9), first_at: at(14, 23, 58), times: 2 }),     // raised after row 3 was written
    entry(1, 'contacts', null, { at: at(31, 9, 0, 11), first_at: at(31, 9, 0, 11) }),
  ])
  assert.deepEqual(days.map(([title, list]) => [title, list.map(([text]) => text.split(',')[0])]), [
    ['Today', ['Made changes to sequences', 'Made changes to broadcasts']],
    ['Yesterday', ['Changed the settings']],
    ['December 31, 2026', ['Added or deleted contacts']],
  ])
  assert.match(days[0][1][0][0], /2 times since Jan 14/)       // a repeat that started on another day says which
})

test('the next page starts before the oldest row, and names are asked for only when a row needs them', async () => {
  const ok = (data) => [200, { ok: true, data }]
  const tab = open('/', { server: {
    'GET /api/v1/audit': ok({ items: [entry(7, 'flow.save', 'spring')], more: true }),
    'GET /api/v1/flows': ok([{ id: 'spring', name: ' Spring guide ' }]),
    'GET /api/v1/tokens': [500, { ok: false, error: { code: 'internal_error', message: '', details: [] } }],
  } })
  const urls = []
  const answer = globalThis.fetch
  globalThis.fetch = (url, init) => { urls.push(String(url)); return answer(url, init) }
  const { loadJournal } = await tab.load('pages/settings/Journal.tsx')
  const first = await loadJournal()
  assert.deepEqual(tab.asked.map(({ name }) => name), ['GET /api/v1/audit', 'GET /api/v1/flows'])
  assert.deepEqual([first.names.flow.get('spring'), first.names.word, first.more], ['Spring guide', null, true])
  assert.ok(!urls[0].includes('before'))
  urls.length = 0
  const second = await loadJournal([entry(9, 'key.create', '3'), entry(8, 'settings', null)])
  assert.match(urls[0], /\/audit\?limit=30&before=8$/)
  assert.deepEqual(second.items.map(({ id }) => id), [9, 8, 7])
  assert.equal(second.names.key, null)            // the list of keys failed: the journal is still shown
})

test('a row that moved to a later page is shown once, as it came last, and the next page starts after that page', async () => {
  const ok = (data) => [200, { ok: true, data }]
  const later = { items: [entry(8, 'settings', null, { times: 2 }), entry(6, 'sequence', null)], more: true }
  const tab = open('/', { server: { 'GET /api/v1/audit': ok(later) } })
  const { loadJournal } = await tab.load('pages/settings/Journal.tsx')
  const { items } = await loadJournal([entry(9, 'broadcast', null), entry(8, 'settings', null), entry(7, 'contacts', null)])
  assert.deepEqual(items.map(({ id, times }) => [id, times]), [[9, 1], [7, 1], [8, 2], [6, 1]])
})

test('a first page asked for before "Show more" is dropped when it answers', async () => {
  const tab = open('/', { server: { 'GET /api/v1/audit': [200, { ok: true, data: { items: [], more: false } }] } })
  const { firstPage } = await tab.load('pages/settings/Journal.tsx')
  const asked = { current: 0 }
  const late = firstPage(asked)
  asked.current += 1
  await assert.rejects(late, /late first page/)
  assert.deepEqual((await firstPage(asked)).items, [])
})

test('an old row of a word does not take the name of one made under its key afterwards', async () => {
  const items = [
    entry(3, 'word.publish', 'guide', { at: at(15, 12, 5), first_at: at(15, 12, 5) }),
    entry(2, 'word.discard', 'guide'),
    entry(1, 'word.save', 'guide', { at: at(15, 11, 50), first_at: at(15, 11, 50) }),
  ]
  const said = async (word) => {
    const tab = open('/', { server: {
      'GET /api/v1/audit': [200, { ok: true, data: { items, more: false } }],
      'GET /api/v1/words': [200, { ok: true, data: [{ key: 'guide', words: ['Autumn'], ...word }] }],
    } })
    const { loadJournal } = await tab.load('pages/settings/Journal.tsx')
    const page = await loadJournal()
    return (await rows('en', page.items, page.names)).map(([text, link]) => [text.replace(', key “Anna”', ''), link])
  }
  const earlier = [['Discarded the draft of the code word guide', null], ['Saved a draft of the code word guide', null]]
  assert.deepEqual(await said({ live: true, created_at: at(15, 12, 5) }),
    [['Published the code word “Autumn”', '#/words/guide'], ...earlier])
  assert.deepEqual((await said({ live: false, created_at: at(15, 12, 5) })).slice(1), earlier)
  // The word was there before: it is its draft that was discarded.
  assert.deepEqual((await said({ live: true, created_at: at(1, 12) }))[1], ['Discarded the draft of the code word “Autumn”', null])
  // Without a time of creation, and for a word never published, nobody can tell which word was discarded.
  for (const unknown of [{ live: true }, { live: false, created_at: at(1, 12) }]) {
    assert.deepEqual((await said(unknown))[1], earlier[0])
  }
})
