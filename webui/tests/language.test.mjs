/** Which language the panel opens in. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

async function shown(path, options) {
  const tab = open(path, options)
  const { LangProvider, useLang } = await tab.load('i18n.tsx')
  const Lang = () => useLang().lang
  return { ...tab, lang: renderToStaticMarkup(createElement(LangProvider, null, createElement(Lang))) }
}

test('the address chooses the language once, and the choice stays after a reload', async () => {
  const first = await shown('/?lang=en&x=1#/flows', { language: 'ru-RU' })
  assert.deepEqual([first.lang, first.location.href], ['en', 'https://panel.example/?x=1#/flows'])
  const local = Object.fromEntries(first.localStorage.kept)
  assert.equal((await shown('/', { language: 'ru-RU', local })).lang, 'en')
  assert.equal((await shown('/?lang=ru', { language: 'en-US', local })).lang, 'ru')
})

test('without it, or with a language the panel does not have, nothing changes', async () => {
  assert.equal((await shown('/', { language: 'ru-RU' })).lang, 'ru')
  assert.equal((await shown('/?lang=xx', { language: 'ru-RU' })).lang, 'ru')
  assert.equal((await shown('/?lang=xx', { language: 'ru-RU', local: { lang: 'en' } })).lang, 'en')
})
