// Unit tests for the Yearbook's scroll paging (src/components/yearbook/wheelPager.ts):
// one wheel gesture turns one page, however many events it sends.
//   npm run test:unit
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { WHEEL_QUIET_MS, WheelPager } from '../src/components/yearbook/wheelPager.ts'

/** A trackpad flick: `n` events over `ms`, deltas rising then decaying (momentum). */
function flick(p: WheelPager, start: number, n = 40, ms = 600, sign = 1, dx = 0): number {
  let pages = 0
  for (let k = 0; k < n; k++) {
    const t = start + (k * ms) / (n - 1)
    const dy = sign * Math.max(1, Math.round(k < 6 ? 12 * (k + 1) : 72 * Math.pow(0.9, k - 5)))
    pages += p.feed({ dx, dy, t }).step
  }
  return pages
}

test('a burst of 40 wheel events over 600 ms turns exactly one page', () => {
  const p = new WheelPager()
  assert.equal(flick(p, 0), 1)
})

test('a second gesture after a pause turns one more page', () => {
  const p = new WheelPager()
  assert.equal(flick(p, 0), 1)
  assert.equal(flick(p, 600 + WHEEL_QUIET_MS + 80), 1)
})

test('events closer together than the pause stay one gesture, however long it runs', () => {
  const p = new WheelPager()
  let pages = 0
  for (let t = 0; t < 3000; t += WHEEL_QUIET_MS - 20) pages += p.feed({ dx: 0, dy: 100, t }).step
  assert.equal(pages, 1)
})

test('scrolling up goes back', () => {
  const p = new WheelPager()
  assert.equal(flick(p, 0, 40, 600, -1), -1)
})

test('mouse wheel notches a moment apart are a page each; in lines too', () => {
  const p = new WheelPager()
  assert.equal(p.feed({ dx: 0, dy: 100, t: 0 }).step, 1)
  assert.equal(p.feed({ dx: 0, dy: 3, mode: 1, t: 400 }).step, 1)
  assert.equal(p.feed({ dx: 0, dy: -3, mode: 1, t: 800 }).step, -1)
})

test('a trace of movement does nothing', () => {
  const p = new WheelPager()
  const got = [1, 2, 3, 2, 1].map((dy, k) => p.feed({ dx: 0, dy, t: k * 16 }))
  assert.deepEqual(got.map(g => g.step), [0, 0, 0, 0, 0])
  assert.ok(got.every(g => g.own))
})

test('a sideways gesture is left to the browser, even when it drifts vertical', () => {
  const p = new WheelPager()
  const first = p.feed({ dx: -40, dy: 5, t: 0 })
  assert.deepEqual(first, { own: false, step: 0 })
  let pages = 0
  for (let k = 1; k < 30; k++) {
    const r = p.feed({ dx: -10, dy: 60, t: k * 16 })
    assert.equal(r.own, false)
    pages += r.step
  }
  assert.equal(pages, 0)
  // A vertical gesture after it pages again.
  assert.equal(flick(p, 29 * 16 + WHEEL_QUIET_MS + 50), 1)
})

test('reset forgets the gesture under way', () => {
  const p = new WheelPager()
  assert.equal(p.feed({ dx: 0, dy: 100, t: 0 }).step, 1)
  assert.equal(p.feed({ dx: 0, dy: 100, t: 10 }).step, 0)
  p.reset()
  assert.equal(p.feed({ dx: 0, dy: 100, t: 20 }).step, 1)
})
