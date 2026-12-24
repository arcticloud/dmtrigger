/** Pictures of a flow file that somebody else made. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { open } from './panel.mjs'

const FOREIGN = 'https://pictures.example.net/a.webp?who=1'

async function builder() {
  const tab = open('/')
  const { Shot } = await tab.load('pages/flows/steps.tsx')
  const { showPicture } = await tab.load('lib/picture.ts')
  return { showPicture, draw: (props) => renderToStaticMarkup(createElement(Shot, props)) }
}

test('a picture from another host waits for a click', async () => {
  const { draw, showPicture } = await builder()
  const before = draw({ url: FOREIGN })
  assert.ok(!before.includes('<img') && !before.includes('who=1'), before)
  assert.match(before, /<button[^>]*>.*Show the picture from pictures\.example\.net/)
  showPicture(FOREIGN)
  assert.match(draw({ url: FOREIGN }), /<img src="https:\/\/pictures\.example\.net\/a\.webp/)
  assert.ok(!draw({ url: 'https://pictures.example.net/b.webp' }).includes('<img'), 'the next picture asks again')
})

test('own pictures, the pictures of the demo and those of the messenger show at once', async () => {
  const { draw } = await builder()
  for (const props of [{ url: 'https://panel.example/files/a.webp' }, { url: 'https://example.com/demo/audit.webp' }, { url: 'data:image/svg+xml,%3Csvg/%3E' }, { url: FOREIGN, trusted: true }]) {
    assert.match(draw(props), /<img /, props.url)
  }
  for (const url of [undefined, '', 'https://', 'http://pictures.example.net/a.webp']) assert.doesNotMatch(draw({ url }), /<img|<button/)
})
