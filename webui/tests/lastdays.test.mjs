/** The period of Home and Analytics: whole calendar days of this device, compared with as many days before them. */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { open } from './panel.mjs'

const { lastDays, daysIn, before } = await open('/').load('pages/analytics/model.ts')

test('seven days are seven at any hour, and the days before do not overlap them', () => {
  for (const zone of ['America/Sao_Paulo', 'Asia/Tokyo', 'America/New_York', 'UTC']) {
    process.env.TZ = zone
    for (const day of [[2027, 0, 1], [2027, 2, 16], [2027, 10, 9]]) {                   // the clocks change inside the last two in New York
      for (const [hour, minute] of [[0, 1], [1, 35], [12, 0], [23, 59]]) {
        const range = lastDays(7, new Date(...day, hour, minute))
        assert.equal(daysIn(range), 7, `${zone} ${day} ${hour}:${minute}`)
        assert.ok(before(range).to <= range.from + 86400)
      }
    }
  }
})

test('a period that ends at midnight does not count the day after it', () => {
  process.env.TZ = 'UTC'
  const at = (...day) => new Date(...day).getTime() / 1000
  assert.equal(daysIn({ from: at(2026, 11, 1), to: at(2027, 0, 1) }), 31)
  assert.equal(daysIn({ from: at(2027, 0, 5), to: at(2027, 0, 6) }), 1)
})
