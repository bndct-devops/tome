// Unit tests for the deep reading and "One more chapter" shapes
// (src/components/stats/depth/model.ts).
//   npm run test:unit
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { hourCols, matchSitting, mayHavePages, nightChart, nightSpan, oneMoreOf, sittingWindows, wholePct } from '../src/components/stats/depth/model.ts'
import type { Sitting } from '../src/components/stats/depth/types.ts'

const sitting = (over: Partial<Sitting>): Sitting => ({
  book_id: 1, title: 'The Glass Orchard', date: '2026-11-20', started_at: '2026-11-20T22:00:00Z', ended_at: '2026-11-20T23:30:00Z',
  seconds: 5000, deep_seconds: 4000, threshold: null, segments: [], chapter_ends: [], taps: [], ...over,
})
const night = (date: string, count: number, until = '01:10') => ({ date, count, until })

test('a share never rounds to all or to nothing when it is neither', () => {
  assert.equal(wholePct(0.81), 81)
  assert.equal(wholePct(0.999), 99)
  assert.equal(wholePct(0.001), 1)
  assert.equal(wholePct(1), 100)
  assert.equal(wholePct(0), 0)
})

test('the hours run from 04:00 to 04:00, thin under an hour, no share without reading', () => {
  const cols = hourCols([{ hour: 3, seconds: 7200, deep_seconds: 3600 }, { hour: 4, seconds: 3599, deep_seconds: 3599 }])
  assert.equal(cols.length, 24)
  assert.deepEqual([cols[0].hour, cols[20].hour, cols[23].hour], [4, 0, 3])
  assert.deepEqual(cols[23], { hour: 3, seconds: 7200, deep: 3600, share: 0.5, thin: false })
  assert.equal(cols[0].thin, true)
  assert.equal(cols[1].share, null)
})

test('the span is the range up to today, or for all time from the first night', () => {
  const n = [night('2026-10-02', 2), night('2026-11-20', 3)]
  assert.deepEqual(nightSpan([], 30, null, '2026-11-30'), { from: '2026-11-01', to: '2026-11-30' })
  assert.deepEqual(nightSpan(n, 0, null, '2026-11-30'), { from: '2026-10-02', to: '2026-11-30' })
  assert.deepEqual(nightSpan([], 0, null, '2026-11-30'), { from: '2026-11-01', to: '2026-11-30' })
  assert.deepEqual(nightSpan([], 30, { start: '2026-11-10', end: '2026-12-31' }, '2026-11-30'), { from: '2026-11-10', to: '2026-11-30' })
})

test('a bar a night, then a week, then a month as the range grows; nothing is lost', () => {
  const n = [night('2026-01-31', 2), night('2026-02-01', 3), night('2026-11-30', 4, '02:20')]
  const total = (c: ReturnType<typeof nightChart>) => c.bars.reduce((a, b) => a + b.count, 0)
  const byNight = nightChart(n.slice(2), { from: '2026-11-01', to: '2026-11-30' }, 500)
  assert.equal(byNight.unit, 'night')
  assert.deepEqual(byNight.bars[0], { from: '2026-11-30', to: '2026-11-30', i0: 29, i1: 29, count: 4, nights: 1, until: '02:20' })
  const byWeek = nightChart(n, { from: '2025-12-01', to: '2026-11-30' }, 500)
  assert.equal(byWeek.unit, 'week')
  assert.equal(total(byWeek), 9)
  assert.equal(byWeek.bars.at(-1)!.from, '2026-11-24')
  assert.equal(byWeek.bars.at(-1)!.to, '2026-11-30')
  const byMonth = nightChart(n, { from: '2022-01-15', to: '2026-11-30' }, 350)
  assert.equal(byMonth.unit, 'month')
  assert.deepEqual(byMonth.bars.map((b) => [b.from, b.to, b.count]), [['2026-01-01', '2026-01-31', 2], ['2026-02-01', '2026-02-28', 3], ['2026-11-01', '2026-11-30', 4]])
})

test('a row takes the sitting of its book that shares the most time', () => {
  const early = sitting({ started_at: '2026-11-20T20:00:00Z', ended_at: '2026-11-20T22:05:00Z' })
  const late = sitting({})
  const other = sitting({ book_id: 2 })
  const row = { book_id: 1, started_at: '2026-11-20T22:01:00Z', ended_at: '2026-11-20T23:00:00Z' }
  assert.equal(matchSitting(row, [early, other, late]), late)
  assert.equal(matchSitting({ ...row, book_id: 3 }, [early, late]), null)
  assert.equal(matchSitting({ ...row, book_id: null }, [late]), null)
  assert.equal(matchSitting({ ...row, started_at: '2026-11-21T22:00:00Z', ended_at: null, duration_seconds: 600 }, [late]), null)
  // Touching ends are not shared time.
  assert.equal(matchSitting({ ...row, started_at: '2026-11-20T23:30:00Z', ended_at: '2026-11-20T23:50:00Z' }, [late]), null)
})

test('only rows that history describes are asked for', () => {
  assert.equal(mayHavePages({ kind: 'imported', counted: true }), true)
  assert.equal(mayHavePages({ kind: 'session', counted: false }), true)
  assert.equal(mayHavePages({ kind: 'session', counted: true }), false)
})

test('neighbouring rows share a window, rows far apart do not', () => {
  const at = (d: string) => ({ book_id: 1, started_at: `${d}T20:00:00Z`, ended_at: `${d}T21:00:00Z` })
  assert.deepEqual(sittingWindows([at('2026-11-20'), at('2026-11-10'), at('2026-03-01')]), [
    { from: '2026-03-01T14:00:00.000Z', to: '2026-03-01T21:00:00.000Z' },
    { from: '2026-11-10T14:00:00.000Z', to: '2026-11-20T21:00:00.000Z' },
  ])
  assert.deepEqual(sittingWindows([{ book_id: 1, started_at: null, ended_at: null }]), [])
})

test("a day's more chapters, until its reading ended", () => {
  const end = (one_more: boolean) => ({ at: '2026-11-20T23:10:00Z', title: null, one_more })
  assert.equal(oneMoreOf([sitting({ chapter_ends: [end(false)] })]), null)
  assert.equal(oneMoreOf([]), null)
  assert.deepEqual(oneMoreOf([
    sitting({ chapter_ends: [end(false), end(true), end(true)] }),
    sitting({ started_at: '2026-11-21T00:10:00Z', ended_at: '2026-11-21T00:40:00Z', chapter_ends: [end(true)] }),
  ]), { count: 3, until: '2026-11-21T00:40:00Z' })
})
