// Unit tests for the shapes behind "Your reading" on the book page
// (src/components/bookReading/model.ts).
//   npm run test:unit
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { MAX_DAYS, NOON_TO_NOON, busiestHours, daysIn, foldCurve, progressPoints, tallest, timeBars } from '../src/components/bookReading/model.ts'

const day = (date: string, seconds: number, pages = 0) => ({ date, seconds, pages })
const hours = (at: Record<number, number>) => Array.from({ length: 24 }, (_, h) => at[h] ?? 0)

test('the time chart has every calendar day from the first reading day to the last', () => {
  const bars = timeBars([day('2026-10-30', 600), day('2026-11-02', 1200, 20)])
  assert.deepEqual(bars.map((b) => [b.start, b.seconds]), [['2026-10-30', 600], ['2026-10-31', 0], ['2026-11-01', 0], ['2026-11-02', 1200]])
  assert.deepEqual(timeBars([day('2026-11-02', 60)]).length, 1)
  assert.deepEqual(timeBars([]), [])
})

test('a read of up to sixty days keeps a bar a day, a longer one gets weeks, then months', () => {
  const span = (to: string) => timeBars([day('2026-01-01', 60), day(to, 60)])
  const sixty = span('2026-03-01')
  assert.equal(sixty.length, MAX_DAYS)
  assert.equal(sixty[0].unit, 'day')
  assert.equal(span('2026-03-02')[0].unit, 'week')
  assert.equal(span('2026-12-01')[0].unit, 'month')
})

test('a bar knows the reading days it stands for', () => {
  const timeline = [day('2026-01-01', 60), day('2026-01-05', 60), day('2026-01-06', 0), day('2026-01-08', 60), day('2026-04-01', 60)]
  const [first, second] = timeBars(timeline)
  assert.deepEqual(daysIn(first, timeline), ['2026-01-01'])
  assert.deepEqual(daysIn(second, timeline), ['2026-01-05', '2026-01-08'])
})

test('the tallest bar is the first of equals, and none without reading', () => {
  assert.equal(tallest([0, 5, 9, 9]), 2)
  assert.equal(tallest([0, 0]), -1)
  assert.equal(tallest([]), -1)
})

test('the curve folds into about thirty steps and loses no time', () => {
  const curve = Array.from({ length: 100 }, (_, i) => i)
  const folded = foldCurve(curve)
  assert.equal(folded.length, 34)
  assert.equal(folded[0], 0 + 1 + 2)
  assert.equal(folded.reduce((a, b) => a + b, 0), curve.reduce((a, b) => a + b, 0))
  assert.deepEqual(foldCurve([3, 4, 5]), [3, 4, 5])
  assert.deepEqual(foldCurve([]), [])
})

test('progress is where each reading day ended; one per cent stays one per cent', () => {
  assert.deepEqual(
    progressPoints([{ date: '2026-11-01', progress_pct: 1 }, { date: '2026-11-02', progress_pct: null }, { date: '2026-11-03', progress_pct: 41.6 }]),
    [{ date: '2026-11-01', pct: 1 }, { date: '2026-11-03', pct: 42 }],
  )
  const long = Array.from({ length: 150 }, (_, i) => ({ date: `d${i}`, progress_pct: i / 2 }))
  const points = progressPoints(long)
  assert.ok(points.length <= MAX_DAYS)
  assert.equal(points[points.length - 1].date, 'd149')
})

test('the busiest four hours are consecutive and may run past midnight', () => {
  assert.deepEqual(busiestHours(hours({ 9: 300, 22: 600, 23: 900, 0: 900, 1: 300 })), { from: 22, to: 2, seconds: 2700, share: 0.9 })
  assert.deepEqual(busiestHours(hours({ 8: 100 })), { from: 8, to: 12, seconds: 100, share: 1 })
  assert.equal(busiestHours(hours({})), null)
  assert.equal(busiestHours([]), null)
})

test('the hours run from noon to noon', () => {
  assert.equal(NOON_TO_NOON.length, 24)
  assert.deepEqual([NOON_TO_NOON[0], NOON_TO_NOON[11], NOON_TO_NOON[12], NOON_TO_NOON[23]], [12, 23, 0, 11])
})
