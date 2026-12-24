/** The built panel shows people the public name of the command only. Run `npm run build` first. */
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const DIST = fileURLToPath(new URL('../dist', import.meta.url))
// In two parts, so that the public copy of this file, where the name is replaced, still looks for the old one.
const INNER = 'ig' + 'dm'
const STORAGE = new RegExp(`${INNER}-(key|left|home|session|draft|drafts|placed|flow-numbers|outbox)(?![\\w-])`, 'gi')

test('the inner name of the program is only in the names of stored things', () => {
  const files = readdirSync(DIST, { recursive: true, withFileTypes: true }).filter((file) => file.isFile())
  assert.ok(files.some((file) => file.name === 'index.html'))
  const found = files.flatMap((file) => {
    const text = readFileSync(join(file.parentPath, file.name), 'latin1').replace(STORAGE, '')
    return [...`${file.name} ${text}`.matchAll(new RegExp(`.{0,60}${INNER}.{0,60}`, 'gi'))].map((match) => `${file.name}: ${match[0]}`)
  })
  assert.deepEqual(found, [])
})
