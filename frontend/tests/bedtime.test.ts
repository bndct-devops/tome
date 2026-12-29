// Unit tests for the "One more chapter" card's rules (src/lib/bedtime.ts).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ChapterEnds, countMore, isLate, moreTonight, nightOf, type TocEntry } from '../src/lib/bedtime.ts'

const at = (h: number, m = 0, day = 10) => new Date(2026, 11, day, h, m)

test('late runs from the bedtime until 04:00', () => {
  assert.deepEqual([at(23, 29), at(23, 30), at(0, 10), at(3, 59), at(4, 0), at(12)].map(d => isLate('23:30', d)),
    [false, true, true, true, false, false])
  assert.deepEqual([at(23, 50), at(0, 29), at(0, 30)].map(d => isLate('00:30', d)), [false, false, true])
  assert.equal(isLate(null, at(23, 59)), false)
  assert.equal(isLate('soon', at(23, 59)), false)
})

test('a night keeps its date until 04:00, and counts its own answers', () => {
  assert.equal(nightOf(at(23)), '2026-12-10')
  assert.equal(nightOf(at(3, 59, 11)), '2026-12-10')
  assert.equal(nightOf(at(4, 0, 11)), '2026-12-11')
  const kept = new Map<string, string>()
  const store = { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => { kept.set(k, v) } }
  countMore(store, 'a', at(23))
  countMore(store, 'a', at(1, 0, 11))
  assert.equal(moreTonight(store, 'a', at(2, 0, 11)), 2)
  assert.equal(moreTonight(store, 'b', at(2, 0, 11)), 0)
  assert.equal(moreTonight(store, 'a', at(23, 0, 11)), 0)
})

const entry = (n: number, start: number): TocEntry => ({ id: String(n), title: `Chapter ${n}`, start })
const one = entry(1, 0.1), two = entry(2, 0.2)

test('a page turn into the next chapter ends the one before, once', () => {
  const ends = new ChapterEnds()
  assert.equal(ends.page(one, 0.18, false), null)
  assert.equal(ends.page(one, 0.19, true), null)
  assert.deepEqual(ends.page(two, 0.2, true), { id: '1', title: 'Chapter 1', fraction: 0.2 })
  assert.equal(ends.page(two, 0.21, true), null)
  assert.equal(ends.page(one, 0.19, true), null)
  assert.equal(ends.page(two, 0.2, true), null)
})

test('jumps, turning back, front matter and tiny entries end nothing', () => {
  const ends = new ChapterEnds()
  ends.page(one, 0.19, false)
  assert.equal(ends.page(two, 0.2, false), null)
  assert.equal(ends.page(one, 0.19, true), null)
  const front = new ChapterEnds()
  front.page(null, 0, false)
  assert.equal(front.page(entry(0, 0), 0.001, true), null)
  assert.equal(front.page(one, 0.003, true), null)
})
