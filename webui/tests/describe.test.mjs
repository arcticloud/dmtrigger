/** What the panel says about a draft must be what the bot does with it. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

const tab = open('/')
const { describer } = await tab.load('pages/flows/describe.ts')
const { localProblems } = await tab.load('pages/flows/checks.ts')
const { readiness } = await tab.load('pages/flows/review.tsx')
const { flowFault } = await tab.load('pages/flows/dialogs.tsx')
const { aiOutcome } = await tab.load('pages/flows/phone.tsx')
const { AiForm } = await tab.load('pages/flows/ai.tsx')
const { RegistryProvider } = await tab.load('pages/flows/registry.tsx')
const spec = await tab.load('pages/flows/spec.ts')
const { M } = await tab.load('pages/flows/text.ts')
const { FeedbackProvider } = await tab.load('ui/index.tsx')

const flow = (nodes, triggers = []) => ({ schema: 1, id: 'f', name: 'F', entry: 'start', triggers, variables: {}, nodes })

test('word lists without a word hold the publication, in the editor and in the review', () => {
  const dm = (match) => ({ id: 'd', type: 'dm_keyword', match })
  const said = (match) => localProblems(flow({ start: { type: 'start', next: '' } }, [dm(match)]), M.en).filter(({ trigger }) => trigger).map(({ text, level }) => [text, level])
  const listed = (match) => readiness({ issues: [], draft: { triggers: [dm(match)] } }, [], M.en)
  for (const match of [{ equals: [] }, { starts_with: [] }, { contains: [] }, { contains: [' '] }, { whole_word: [], equals: [] }, { whole_word: ['\t'], cooldown_s: 60 }]) {
    assert.deepEqual(said(match), [[M.en.pWord, 'publish']], JSON.stringify(match))
    assert.deepEqual([listed(match).unfinished, listed(match).listed.map(({ text }) => text)], [true, [M.en.pWord]], JSON.stringify(match))
  }
  // No list is a chosen "any text", and one word in any list is enough: the server needs a hit in one of them only.
  for (const match of [{}, { cooldown_s: 60 }, { exclude: [] }, { whole_word: [], contains: ['price'] }, { equals: ['hi'], starts_with: [] }]) {
    assert.deepEqual(said(match), [], JSON.stringify(match))
    assert.equal(listed(match).unfinished, false)
  }
})

const branching = (when) => flow({ start: { type: 'start', next: 'if' }, if: { type: 'condition', branches: [{ when, next: '' }], else: '' } })

test('a condition which would crash the editor is refused, and any the server keeps is not', () => {
  const at = '/nodes/if/branches/0/when'
  for (const [when, place] of [
    [{ field: 'message.text', op: { eq: 'hello' } }, `${at}/op`],
    [{ field: 'message.text' }, `${at}/op`],
    [{ field: 'message.text', op: 'eq', value: { toString: 'x' } }, `${at}/value`],
    [{ field: 'message.text', op: 'in', value: [{ toString: 'x' }] }, `${at}/value`],
  ]) assert.equal(flowFault(branching(when)), place, JSON.stringify(when))
  const describe = describer(M.en, 'en', { tags: [], fields: [], sequences: [], flows: [], links: [], products: [], services: [] })
  for (const value of ['', 'a', 0, false, null, { a: 1 }, [{ a: 1 }, null], undefined]) {
    const when = { field: 'message.text', op: 'eq', ...(value !== undefined && { value }) }
    assert.equal(flowFault(branching(when)), null, JSON.stringify(when))
    assert.ok(describe.predicate(when).every((part) => typeof part === 'string'))
  }
})

test('an AI exit which ends the conversation does not say that a person takes over', () => {
  const step = (exits) => spec.open(flow({ start: { type: 'start', next: 'ai' }, ai: { type: 'ai_answer', ...exits }, end: { type: 'end' } })).nodes.ai
  for (const exit of ['unsure', 'failed']) {
    const said = exit === 'unsure' ? M.en.aiSaidUnsure : M.en.aiSaidFailed
    assert.deepEqual(aiOutcome(step({}), exit, M.en), { ends: false, text: `${said} ${M.en.aiSaidYou}` })
    assert.deepEqual(aiOutcome(step({ [exit]: 'end' }), exit, M.en), { ends: true, text: `${said} ${M.en.finished}` })
    const form = (exits) => {
      const doc = spec.open(flow({ start: { type: 'start', next: 'ai' }, ai: { type: 'ai_answer', ...exits }, end: { type: 'end' } }))
      return renderToStaticMarkup(createElement(FeedbackProvider, null, createElement(RegistryProvider, null, createElement(AiForm, { id: 'ai', spec: doc, step: doc.nodes.ai, live: false, set() {}, edit() {}, lead() {}, grow() {} }))))
    }
    assert.equal(form({}).split(M.en.finished).length - 1, 0)
    assert.equal(form({ [exit]: 'end' }).split(M.en.finished).length - 1, 1)
  }
})

test('asking whether a property is there is not told as its answer', () => {
  const names = { tags: [], fields: [], sequences: [], flows: [], links: [], products: [], services: [] }
  for (const [lang, field, line] of [
    ['en', 'contact.is_follower', 'The “Follows you” field exists, even if it is empty'],
    ['ru', 'contact.is_follower', 'Поле «Подписан на вас» есть, даже если оно пустое'],
    ['en', 'contact.tags', 'The “Tag” field exists, even if it is empty'],
    ['en', 'contact.optin', 'The “Agreed to get messages” field exists, even if it is empty'],
  ]) assert.equal(describer(M[lang], lang, names).predicate({ field, op: 'exists' }).filter(Boolean).join(' '), line)
})
