// Unit tests for the cover card's logic (src/lib/coverCard.ts).
//   npm run test:unit
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  backKind, bestBar, bezierTimeAt, buildBars, cardAspect, contrast, cutAtWord, firstHighlight,
  backPaper, blurbParts, hourOpacity, labelledBars, parseHex, peakHour, pickAccent, readingDays, PAPER_MIN_CONTRAST,
} from '../src/lib/coverCard.ts'

test('which back: own reading first, then the blurb, else none', () => {
  const base = { totalSeconds: 0, rating: null, highlights: 0, description: null }
  assert.equal(backKind(base), null)
  assert.equal(backKind({ ...base, description: '   ' }), null)
  assert.equal(backKind({ ...base, description: 'A quiet road.' }), 'blurb')
  assert.equal(backKind({ ...base, description: 'A quiet road.', totalSeconds: 60 }), 'reading')
  assert.equal(backKind({ ...base, rating: 4.5 }), 'reading')
  assert.equal(backKind({ ...base, highlights: 2 }), 'reading')
  assert.equal(backKind({ ...base, rating: 0 }), null)
})

test('a span of 31 days or less: one bar per calendar day, gaps as zero', () => {
  const bars = buildBars([
    { date: '2026-11-04', seconds: 600, pages: 10 },
    { date: '2026-11-02', seconds: 300, pages: 5 },
    { date: '2026-11-02', seconds: 300, pages: 5 },
  ])
  assert.deepEqual(bars.map(b => [b.start, b.seconds, b.pages]), [
    ['2026-11-02', 600, 10], ['2026-11-03', 0, 0], ['2026-11-04', 600, 10],
  ])
  assert.ok(bars.every(b => b.unit === 'day' && b.start === b.end))
  assert.equal(buildBars([]).length, 0)
  assert.equal(buildBars([{ date: '2026-11-02', seconds: 0, pages: 0 }]).length, 0)
  // exactly 31 days stays daily, across a month end
  const d31 = buildBars([{ date: '2026-10-15', seconds: 60, pages: 0 }, { date: '2026-11-14', seconds: 60, pages: 0 }])
  assert.equal(d31.length, 31)
  assert.equal(d31[0].unit, 'day')
})

test('longer spans group into weeks on the reader week start, then months', () => {
  const tl = [{ date: '2026-11-02', seconds: 100, pages: 1 }, { date: '2026-12-03', seconds: 50, pages: 2 }, { date: '2026-12-06', seconds: 50, pages: 0 }]
  const weeks = buildBars(tl, 1)
  assert.equal(weeks[0].unit, 'week')
  assert.equal(weeks[0].start, '2026-11-02') // a Monday
  assert.equal(weeks[weeks.length - 1].start, '2026-11-30')
  assert.equal(weeks[weeks.length - 1].seconds, 100)
  assert.equal(weeks.reduce((s, b) => s + b.seconds, 0), 200)
  const sundays = buildBars(tl, 0)
  assert.equal(sundays[0].start, '2026-11-01')

  const months = buildBars([{ date: '2025-01-20', seconds: 10, pages: 0 }, { date: '2026-03-02', seconds: 20, pages: 0 }])
  assert.equal(months[0].unit, 'month')
  assert.equal(months.length, 15)
  assert.equal(months[0].start, '2025-01-01')
  assert.equal(months[0].end, '2025-01-31')
  assert.equal(months[14].seconds, 20)
})

test('best bar, labels, reading days', () => {
  const bars = buildBars([{ date: '2026-11-02', seconds: 60, pages: 0 }, { date: '2026-11-03', seconds: 90, pages: 0 }, { date: '2026-11-05', seconds: 90, pages: 0 }])
  assert.equal(bestBar(bars), 1)
  assert.equal(bestBar([]), -1)
  assert.equal(labelledBars(10).filter(Boolean).length, 10)
  const many = labelledBars(31)
  assert.equal(many[0], true)
  assert.ok(many.filter(Boolean).length <= 12)
  assert.equal(readingDays([{ date: 'a', seconds: 1, pages: 0 }, { date: 'a', seconds: 1, pages: 0 }, { date: 'b', seconds: 0, pages: 0 }]), 1)
})

test('hour strip: peak and opacity', () => {
  const hours = Array(24).fill(0)
  assert.equal(peakHour(hours), -1)
  hours[21] = 300; hours[22] = 900; hours[7] = 900
  assert.equal(peakHour(hours), 7)
  assert.equal(hourOpacity(0, 900), 0.1)
  assert.equal(hourOpacity(900, 900), 1)
})

test('first highlight: earliest with text, cut at a word boundary', () => {
  const pick = firstHighlight([
    { highlighted_text: 'later', datetime: '2026-11-05 10:00:00', updated_at: '2026-11-05T10:00:00' },
    { highlighted_text: null, datetime: '2026-11-01 10:00:00', updated_at: '2026-11-01T10:00:00' },
    { highlighted_text: 'earliest', datetime: '2026-11-02 10:00:00', updated_at: '2026-11-09T10:00:00' },
    { highlighted_text: 'no date', datetime: null, updated_at: '2026-11-03T10:00:00' },
  ])
  assert.equal(pick?.text, 'earliest')
  assert.equal(firstHighlight([]), null)
  const long = 'word '.repeat(60)
  const cut = cutAtWord(long, 160)
  assert.ok(cut.length <= 161)
  assert.ok(cut.endsWith('word\u2026'))
  assert.equal(cutAtWord('  short   text '), 'short text')
})

test('accent: the cover colour only with colour and contrast on the card', () => {
  const darkCard: [number, number, number] = [37, 35, 33]
  const lightCard: [number, number, number] = [253, 252, 250]
  assert.equal(pickAccent('#f0a04e', darkCard), '#f0a04e')
  assert.equal(pickAccent('#f0a04e', lightCard), null)   // too light on paper
  assert.equal(pickAccent('#1d4a4c', darkCard), null)    // too dark on a dark card
  assert.equal(pickAccent('#1d4a4c', lightCard), '#1d4a4c')
  assert.equal(pickAccent('#808080', darkCard), null)    // grey: no colour to give
  assert.equal(pickAccent(null, darkCard), null)
  assert.equal(pickAccent('#f0a04e', null), null)
  assert.ok(contrast([0, 0, 0], [255, 255, 255]) > 20.9)
})

test('card aspect and the edge-on moment of the turn', () => {
  assert.equal(cardAspect(400, 600), 400 / 600)
  assert.equal(cardAspect(1000, 1000), 0.8)
  assert.equal(cardAspect(300, 1000), 0.6)
  assert.equal(cardAspect(0, 0), 2 / 3)
  const t = bezierTimeAt(0.5, 0.2, 0.8, 0.2, 1)
  assert.ok(t > 0.1 && t < 0.3, String(t))
  assert.ok(Math.abs(bezierTimeAt(0.5, 0, 0, 1, 1) - 0.5) < 0.01)
})

test('the back paper: the cover colour, an ink that reads on it, mid-tones moved until it does', () => {
  assert.equal(backPaper(null), null)
  assert.equal(backPaper('not a colour'), null)
  const dark = backPaper('#1a4c56')!
  assert.equal(dark.dark, true)
  assert.equal(dark.paper, '#1a4c56')            // already reads: untouched
  const light = backPaper('#dcc294')!
  assert.equal(light.dark, false)
  for (const hex of ['#808080', '#c03030', '#3f7d5a', '#f2c14e', '#000000', '#ffffff']) {
    const p = backPaper(hex)!
    assert.ok(contrast(parseHex(p.paper)!, parseHex(p.ink)!) >= PAPER_MIN_CONTRAST, hex)
  }
})

test('blurb copy: first sentence as the hook, paragraphs kept, markup dropped', () => {
  assert.deepEqual(blurbParts(null), { hook: null, body: '' })
  assert.deepEqual(blurbParts('Station Nine has not answered in four years. Mirembe goes.\n\nWhat she finds is not a wreck.'),
    { hook: 'Station Nine has not answered in four years.', body: 'Mirembe goes.\n\nWhat she finds is not a wreck.' })
  // Markup and entities from a metadata source.
  assert.deepEqual(blurbParts('<p>Tom &amp; Ada plant again every spring.</p><p>Then <b>the sea</b> comes.<br>And again.</p>'),
    { hook: 'Tom & Ada plant again every spring.', body: 'Then the sea comes.\n\nAnd again.' })
  // One short line is the hook itself.
  assert.deepEqual(blurbParts('A very small book'), { hook: 'A very small book', body: '' })
  // A first sentence too long to be a hook: no hook, the text whole.
  const long = `${'word '.repeat(40)}end. More follows here.`
  assert.equal(blurbParts(long).hook, null)
  assert.equal(blurbParts(long).body, long)
  // An abbreviation-short opener is not taken as the hook.
  assert.equal(blurbParts('No. This is the second sentence of the text and it goes on for a while.').hook, 'No. This is the second sentence of the text and it goes on for a while.')
})
