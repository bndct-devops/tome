// Unit tests for the page-turn record of the web reader (src/lib/readerTurns.ts).
//   npm run test:unit
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { EpubPages, TurnRecorder, stackPlace, type Turn } from '../src/lib/readerTurns.ts'

const T0 = 1_798_765_432_000
const s = (n: number) => T0 + n * 1000
function recorder() {
  const out: Turn[] = []
  return { out, rec: new TurnRecorder(t => out.push(t)) }
}
const page = (n: number) => ({ fraction: n / 100, screen: 0.01 })
const secs = (out: Turn[]) => out.map(t => t.seconds)

test('paged: a turn runs until the next page comes up', () => {
  const { out, rec } = recorder()
  rec.shown(page(10), s(0))
  rec.shown(page(11), s(23))
  rec.shown(page(12), s(53.9))
  assert.deepEqual(out, [
    { at: T0 / 1000, seconds: 23, fraction: 0.1, screen: 0.01 },
    { at: T0 / 1000 + 23, seconds: 30, fraction: 0.11, screen: 0.01 },
  ])
})

test('paged: the same page reported again is one turn', () => {
  const { out, rec } = recorder()
  rec.shown(page(10), s(0))
  rec.shown(page(10), s(10))
  rec.shown(page(11), s(20))
  assert.deepEqual(secs(out), [20])
})

test('leafing under two seconds is not a turn, a long page stops at 120', () => {
  const { out, rec } = recorder()
  rec.shown(page(1), s(0))
  rec.shown(page(2), s(1.2))
  rec.shown(page(3), s(2.4))
  rec.shown(page(4), s(900))
  assert.deepEqual(out.map(t => [t.fraction, t.seconds]), [[0.03, 120]])
})

test('back and far jumps close the turn and start one at the new place', () => {
  const { out, rec } = recorder()
  rec.shown(page(50), s(0))
  rec.shown(page(49), s(10))
  rec.shown(page(5), s(20))
  rec.shown(page(6), s(30))
  assert.deepEqual(out.map(t => t.fraction), [0.5, 0.49, 0.05])
})

test('hidden closes the turn, visible starts a new one on the same page', () => {
  const { out, rec } = recorder()
  rec.shown(page(10), s(0))
  rec.pause(s(12))
  rec.pause(s(13))
  rec.shown(page(10), s(100))
  assert.equal(rec.running, false)
  rec.resume(s(300))
  rec.shown(page(11), s(315))
  assert.deepEqual(out.map(t => [t.at - T0 / 1000, t.seconds, t.fraction]), [[0, 12, 0.1], [300, 15, 0.1]])
})

test('a page that comes up while the clock stands still counts from the resume', () => {
  const { out, rec } = recorder()
  rec.pause(s(0))
  rec.shown(page(3), s(5))
  rec.resume(s(10))
  rec.pause(s(15))
  assert.deepEqual(out.map(t => [t.at - T0 / 1000, t.seconds]), [[10, 5]])
})

test('lost focus stops the clock where the focus went; the next move starts it', () => {
  const { out, rec } = recorder()
  rec.shown(page(10), s(0))
  rec.pause(s(8), true)
  rec.shown(page(11), s(60))
  rec.shown(page(12), s(70))
  assert.deepEqual(out.map(t => [t.at - T0 / 1000, t.seconds]), [[0, 8], [60, 10]])
})

test('scrolling along gives one turn a screen', () => {
  const { out, rec } = recorder()
  // A tenth of a screen every two seconds, five screens in all.
  for (let i = 0; i <= 50; i++) rec.scrolled({ fraction: 0.2 + i * 0.001, screen: 0.01 }, s(i * 2))
  assert.deepEqual(secs(out), [20, 20, 20, 20, 20])
  assert.deepEqual(out.map(t => t.fraction), [0.2, 0.21, 0.22, 0.23, 0.24])
})

test('scrolling: a stop is one long turn, small moves back change nothing', () => {
  const { out, rec } = recorder()
  rec.scrolled({ fraction: 0.5, screen: 0.01 }, s(0))
  rec.scrolled({ fraction: 0.505, screen: 0.01 }, s(5))
  rec.scrolled({ fraction: 0.496, screen: 0.01 }, s(9))
  rec.scrolled({ fraction: 0.511, screen: 0.01 }, s(80))
  rec.scrolled({ fraction: 0.3, screen: 0.01 }, s(90))
  assert.deepEqual(out.map(t => [t.fraction, t.seconds]), [[0.5, 80], [0.511, 10]])
})

test('places without a size are left out', () => {
  const { out, rec } = recorder()
  rec.shown({ fraction: 0.5, screen: 0 }, s(0))
  rec.scrolled({ fraction: NaN, screen: 0.1 }, s(0))
  rec.pause(s(50))
  assert.deepEqual(out, [])
})

test('a sitting lasts until half an hour without a page', () => {
  const { rec } = recorder()
  assert.equal(rec.sittingSeconds(s(0)), 0)
  rec.shown(page(1), s(0))
  rec.shown(page(2), s(600))
  rec.pause(s(700))
  rec.resume(s(1500))
  assert.equal(rec.sittingSeconds(s(1500)), 1500)
  rec.pause(s(1510))
  rec.resume(s(1510 + 1900))
  assert.equal(rec.sittingSeconds(s(1510 + 1960)), 60)
})

test('EPUB pages begin at the start of what is shown, in book fractions', () => {
  const pages = new EpubPages(), sections = [0, 0.1, 0.5, 1]
  assert.deepEqual(pages.read({ index: 1, fraction: 0, size: 0.25, reason: 'navigation' }, sections),
    { fraction: 0.1, screen: 0.1, move: 'jump' })
  const p = pages.read({ index: 1, fraction: 0.75, size: 0.25, reason: 'page' }, sections)!
  assert.equal(p.move, 'turn')
  assert.ok(Math.abs(p.fraction - 0.4) < 1e-9 && Math.abs(p.screen - 0.1) < 1e-9)
  // Over the edge: an empty page, the new section being laid out, then the page itself.
  assert.equal(pages.read({ index: 1, fraction: 1, size: 0.25, reason: 'page' }, sections), null)
  assert.equal(pages.read({ index: 2, fraction: 0.5, size: 0.5, reason: 'anchor' }, sections), null)
  assert.equal(pages.read({ index: 2, fraction: 0, size: 0.5, reason: 'navigation' }, sections)!.move, 'turn')
  assert.equal(pages.read({ index: 2, fraction: 0, size: 0.25, reason: 'anchor' }, sections)!.move, 'layout')
  assert.equal(pages.read({ index: 0, fraction: 0, size: 1, reason: 'navigation' }, sections)!.move, 'jump')
  assert.equal(pages.read({ index: 0, fraction: NaN, size: Infinity }, sections), null)
})

test('a scrolled stack is placed by its pages', () => {
  const pages = Array.from({ length: 10 }, (_, i) => ({ top: i * 1000, height: 1000 }))
  assert.deepEqual(stackPlace(2500, 500, pages), { fraction: 0.25, screen: 0.05 })
  assert.equal(stackPlace(0, 800, pages.map(() => ({ top: 0, height: 0 }))), null)
  assert.equal(stackPlace(0, 800, []), null)
  // Pages further down still without a height: the place stays the same.
  const loading = pages.map((p, i) => (i < 4 ? p : { top: 4000, height: 0 }))
  assert.equal(stackPlace(2500, 500, loading)!.fraction, 0.25)
})
