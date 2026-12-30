import type { Page, Route } from '@playwright/test'
import type { BookDepthAnswer, DepthAnswer, DepthSegment, Sitting } from '../src/components/stats/depth/types'

// Invented page-turn answers for the deep reading and "One more chapter" views.
// All clocks are Europe/Vienna in winter (UTC+1); the specs set that zone.

const iso = (ms: number) => new Date(ms).toISOString().replace('.000Z', 'Z')
const at = (day: string, clock: string) => Date.parse(`${day}T${clock}:00+01:00`)

/** Stretches (minutes) with the breaks (minutes) between them, as the server's segments. */
function segmentsOf(start: number, parts: number[]): { segments: DepthSegment[]; end: number; read: number; deep: number } {
  const segments: DepthSegment[] = []
  let t = start, read = 0, deep = 0
  const add = (state: DepthSegment['state'], s: number) => { if (s > 0) { segments.push({ state, start: iso(t), seconds: s }); t += s * 1000 } }
  parts.forEach((min, i) => {
    const s = Math.round(min * 60)
    if (i % 2) return add('break', s)
    read += s
    if (s >= 1200) deep += s
    add('settling', Math.min(180, s))
    if (s < 1200 && s > 400) { add('reading', s - 180 - 120); add('flipping', 120) } else add(s >= 1200 ? 'deep' : 'reading', s - 180)
  })
  return { segments, end: t, read, deep }
}

/** 23:10 to 00:58 with two breaks, twelve chapter ends, the last five after 00:30. */
export function nightSitting(day: string, bookId: number | null, title: string): Sitting {
  const start = at(day, '23:10')
  const s = segmentsOf(start, [34, 3, 26, 5, 40])
  const next = new Date(at(day, '12:00') + 86_400_000).toISOString().slice(0, 10)
  const ends = [6, 14, 22, 31, 45, 58, 73, 82, 87, 93, 98, 103]
  return {
    book_id: bookId, title, date: day, started_at: iso(start), ended_at: iso(s.end), seconds: s.read, deep_seconds: s.deep,
    threshold: { at: iso(at(next, '00:30')), clock: '00:30', kind: 'bedtime' }, segments: s.segments,
    chapter_ends: ends.map((m, i) => ({ at: iso(start + m * 60_000), title: `Chapter ${31 + i}`, one_more: m > 80 })),
    taps: [{ at: iso(start + 82 * 60_000), choice: 'more' }],
  }
}

/** 25 minutes in the afternoon, in pieces. */
export function daySitting(day: string, bookId: number | null, title: string): Sitting {
  const start = at(day, '15:20')
  const s = segmentsOf(start, [9, 2, 4, 3, 12])
  return {
    book_id: bookId, title, date: day, started_at: iso(start), ended_at: iso(s.end), seconds: s.read, deep_seconds: 0,
    threshold: null, segments: s.segments, chapter_ends: [{ at: iso(start + 13 * 60_000), title: 'Chapter 30', one_more: false }], taps: [],
  }
}

export const NO_PAGES: DepthAnswer = { available: false, deep: null, one_more: null }

const day0 = () => new Date(Date.now() - 4 * 3_600_000)
const daysAgo = (n: number) => { const d = day0(); d.setDate(d.getDate() - n); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` }

/** Twelve nights: where their reading ended. Five of them at 23:30 or later. */
export const RECENT_NIGHTS = ['22:10', '22:40', '22:55', '23:05', '23:10', '23:20', '23:25', '23:30', '23:50', '00:20', '00:50', '01:40'].map((until, i) => ({ date: `2026-05-${String(i + 1).padStart(2, '0')}`, until }))

/** An answer for a range of `days` (0: two years), with a night of more chapters about every third day. */
export function depthAnswer(days: number, bookId: number, bedtime: string | null = null, measured: 'bedtime' | 'usual' | 'mixed' | null = 'usual'): DepthAnswer {
  const by_night = []
  for (let n = (days || 730) - 1; n >= 0; n--) {
    const r = (n * 7919 + 13) % 100
    if (r < 38) by_night.push({ date: daysAgo(n), count: 1 + (r % 9) + (r === 13 ? 14 : 0), until: `0${1 + (r % 3)}:${String((r * 7) % 60).padStart(2, '0')}` })
  }
  const record = by_night.reduce((a, b) => (b.count > a.count ? b : a))
  const hours = [298, 140, 52, 12, 0.4, 0, 0, 2, 9, 14, 11, 8, 13, 16, 22, 31, 28, 24, 30, 44, 78, 120, 210, 265]
  const shares = [0.9, 0.93, 0.95, 0.9, 1, 0, 0, 0.42, 0.5, 0.61, 0.4, 0.33, 0.45, 0.52, 0.6, 0.66, 0.58, 0.5, 0.63, 0.71, 0.78, 0.82, 0.86, 0.88]
  const f = (days || 365) / 365
  const by_hour = hours.map((h, hour) => ({ hour, seconds: Math.round(h * 3600 * f), deep_seconds: Math.round(h * 3600 * f * shares[hour]) }))
  const total = by_hour.reduce((a, h) => a + h.seconds, 0), deep = by_hour.reduce((a, h) => a + h.deep_seconds, 0)
  return {
    available: true,
    deep: {
      seconds: deep, total_seconds: total, share: deep / total, stretches: 1150, deep_stretches: 401, typical_stretch_seconds: 3420, breaks_per_hour: 1.9,
      longest: { seconds: 11160, started_at: `${daysAgo(3)}T20:05:00Z`, book_id: bookId, title: 'The Glass Orchard' }, by_hour,
    },
    one_more: {
      count: by_night.reduce((a, b) => a + b.count, 0), nights: by_night.length, reading_nights: Math.round((days || 730) * 0.9),
      usual_lights_out: '00:50', bedtime, measured, recent_nights: RECENT_NIGHTS, past_seconds: by_night.length * 3000,
      record: { ...record, book_id: bookId, title: 'The Glass Orchard' }, by_night,
      top_books: [{ book_id: bookId, title: 'The Glass Orchard', count: 65 }], stops_at_chapter_end_share: 0.18, taps: { more: 0, night: 0, stop: 0 },
    },
  }
}

/** Page rows, but none in the range. */
export const EMPTY_RANGE: DepthAnswer = {
  available: true,
  deep: { seconds: 0, total_seconds: 0, share: null, stretches: 0, deep_stretches: 0, typical_stretch_seconds: null, breaks_per_hour: null, longest: null, by_hour: Array.from({ length: 24 }, (_, hour) => ({ hour, seconds: 0, deep_seconds: 0 })) },
  one_more: { count: 0, nights: 0, reading_nights: 0, usual_lights_out: null, bedtime: null, measured: null, past_seconds: 0, record: null, by_night: [], top_books: [], stops_at_chapter_end_share: null, taps: { more: 0, night: 0, stop: 0 } },
}

export const BOOK_DEPTH: BookDepthAnswer = {
  available: true,
  deep: { seconds: 41_200, total_seconds: 50_900, share: 0.81, breaks_per_hour: 1.9, longest: { seconds: 11160, started_at: '2026-06-19T20:05:00Z' } },
  one_more: { count: 56, nights: 3, record: { date: '2026-06-19', count: 32, until: '04:09' } },
}

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

/** GET /api/stats/depth for every range, and the bedtime route (which changes the later answers). */
export async function mockDepth(page: Page, bookId: number, fixed?: DepthAnswer) {
  // `hold`: answers wait for it.
  const state = { bedtime: null as string | null, puts: [] as (string | null)[], asked: 0, hold: Promise.resolve() }
  await page.route(/\/api\/stats\/depth\?/, async (route) => {
    state.asked++
    await state.hold
    return json(route, fixed ?? depthAnswer(Number(new URL(route.request().url()).searchParams.get('days') ?? 30), bookId, state.bedtime))
  })
  await page.route(/\/api\/reading\/bedtime/, (route) => {
    if (route.request().method() === 'PUT') {
      state.bedtime = route.request().postDataJSON().bedtime
      state.puts.push(state.bedtime)
    }
    return json(route, { bedtime: state.bedtime })
  })
  return state
}

export async function mockSittings(page: Page, sittings: Sitting[]) {
  const urls: string[] = []
  await page.route(/\/api\/stats\/depth\/sittings\?/, (route) => { urls.push(route.request().url()); return json(route, { sittings }) })
  return urls
}

export const mockBook = (page: Page, answer: BookDepthAnswer) => page.route(/\/api\/stats\/depth\/book\/\d+/, (route) => json(route, answer))

/** One November day on the calendar with the two sittings above. */
export async function mockCalendar(page: Page, bookId: number, cover = false) {
  const ref = { book_id: bookId, title: 'The Glass Orchard', author: 'Ada Fenn', series: null, series_index: null, has_cover: cover }
  const night = nightSitting('2026-11-20', bookId, ref.title), day = daySitting('2026-11-20', bookId, ref.title)
  const seconds = night.seconds + day.seconds
  const streaks = { current_days: 0, current_start: null, longest_days: 9, longest_start: '2026-11-12', longest_end: '2026-11-20', current_weeks: 0, current_weeks_start: null, longest_weeks: 2, longest_weeks_start: null, longest_weeks_end: null }
  await page.route(/\/api\/stats\/calendar\?/, (route) => json(route, {
    month: '2026-11', today: '2026-11-25', first_day: '2026-11-01',
    days: [{ date: '2026-11-20', seconds, pages: 120, books: [{ ...ref, seconds }], finished: [] }],
    totals: { seconds, pages: 120, reading_days: 1, books_finished: 0, best_day: '2026-11-20' }, scale_seconds: 7200, streaks,
  }))
  await page.route(/\/api\/stats\/calendar\/day\?/, (route) => {
    const date = new URL(route.request().url()).searchParams.get('day')!
    const empty = date !== '2026-11-20'
    const span = (s: Sitting) => ({ book_id: bookId, start: Date.parse(s.started_at) / 1000, end: Date.parse(s.ended_at) / 1000 })
    return json(route, {
      date, seconds: empty ? 0 : seconds, pages: empty ? 0 : 120, finished_elsewhere: [], streak: null, is_month_best: false,
      books: empty ? [] : [{ ...ref, seconds, pages: 120, progress_from: 0.41, progress_to: 0.6, chapters: ['Chapter 30', 'Chapter 42'], pages_per_hour: 58, usual_pages_per_hour: 56, finished: false, started: false, sittings: 2 }],
      sittings: empty ? [] : [span(day), span(night)],
    })
  })
  await page.route(/\/api\/stats\/depth\/sittings\?/, (route) => json(route, new URL(route.request().url()).searchParams.get('day') === '2026-11-20'
    ? { sittings: [day, night], day: { one_more: 5, until: '00:58', deep_seconds: night.deep_seconds, seconds } }
    : { sittings: [], day: { one_more: 0, until: null, deep_seconds: 0, seconds: 0 } }))
}

/** A Sessions page of three rows: the night's import, a web session, the afternoon's import. */
export async function mockSessions(page: Page, bookId: number) {
  const night = nightSitting('2026-11-20', bookId, 'The Glass Orchard'), day = daySitting('2026-11-20', bookId, 'The Glass Orchard')
  const row = (over: object) => ({ kind: 'imported', counted: true, book_id: bookId, book_title: 'The Glass Orchard', pages_turned: 60, device: 'KOReader', progress_start: null, progress_end: null, suspect: false, suggested_seconds: null, ...over })
  const of = (s: Sitting) => row({ id: `ps-${bookId}-${Date.parse(s.started_at) / 1000}`, started_at: s.started_at, ended_at: s.ended_at, duration_seconds: s.seconds })
  const sessions = [of(night), row({ id: 7, kind: 'session', device: 'web', started_at: '2026-11-20T18:00:00Z', ended_at: '2026-11-20T18:20:00Z', duration_seconds: 1200 }), of(day)]
  await page.route(/\/api\/stats\/sessions\?/, (route) => json(route, { total: 3, counts: { counted: 3, not_counted: 0, all: 3 }, sessions, day_totals: { '2026-11-20': 8700 } }))
  return mockSittings(page, [day, night])
}

// ── A book page with reading (book-tabs.spec.ts) ─────────────────────────────

/** Hours of the day: 40 minutes at 22:00, 60 at 23:00, 50 at 00:00, 30 at 15:00. */
const HOURS = Array.from({ length: 24 }, (_, h) => ({ 0: 3000, 15: 1800, 22: 2400, 23: 3600 } as Record<number, number>)[h] ?? 0)

export interface BookReading { pages: boolean; highlights: number; readers: number; sources: number; reading: boolean }

/** The book page's own answers: three hours over 17, 19 and 20 November, with or without KOReader's
 *  page data. Its sessions: the night of the 20th as the device sent it (108m 40s, to trim) and as its
 *  imported history has it, an afternoon without a chapter end, and a web session of 14m 40s on the 17th. */
export async function mockBookReading(page: Page, bookId: number, over: Partial<BookReading> = {}) {
  const o: BookReading = { pages: true, highlights: 0, readers: 1, sources: 1, reading: true, ...over }
  const state = { cleared: 0, trims: [] as number[], asked: [] as string[] }
  const night = nightSitting('2026-11-20', bookId, 'The Glass Orchard')
  const quiet = { ...daySitting('2026-11-19', bookId, 'The Glass Orchard'), chapter_ends: [] }
  const day = (date: string, seconds: number, progress_pct: number) => ({ date, seconds, pages: Math.round(seconds / 60), progress_pct })
  const timeline = [day('2026-11-17', 880, 1), day('2026-11-19', 1500, 22.4), day('2026-11-20', 8420, 60)]
  const own = () => o.reading && !state.cleared ? {
    total_seconds: 10_800, sessions: 3, pages_turned: 180, avg_session_seconds: 3600, pace_pages_per_min: 1.2,
    first_read: '2026-11-17T18:00:00Z', last_read: '2026-11-20T23:58:00Z', finished_at: null, progress: 0.6, status: 'reading',
    session_timeline: timeline,
    by_source: [{ device: 'Kobo Clara', seconds: 9000, sessions: 2 }, { device: 'web', seconds: 1800, sessions: 1 }].slice(0, o.sources),
    momentum: { recent_seconds: 7200, prior_seconds: 6000, delta_pct: 20, direction: 'up' },
    estimated_finish_seconds: 7200, estimated_finish_date: '2026-11-28', hour_seconds: HOURS, longest_session_seconds: 6000,
  } : {
    total_seconds: 0, sessions: 0, pages_turned: 0, avg_session_seconds: 0, pace_pages_per_min: null, first_read: null, last_read: null,
    finished_at: null, progress: null, status: 'unread', session_timeline: [], by_source: [], momentum: null,
    estimated_finish_seconds: null, estimated_finish_date: null, hour_seconds: HOURS.map(() => 0), longest_session_seconds: null,
  }
  await page.route(new RegExp(`/api/books/${bookId}/reading-stats\\?`), (route) => json(route, {
    own: own(),
    aggregate: o.readers ? { total_seconds: 14_400, total_sessions: 5, distinct_readers: o.readers } : null,
    intensity: o.reading && o.pages && !state.cleared ? { bins: 60, curve: Array.from({ length: 60 }, (_, i) => (i < 36 ? 200 + i : 0)), total_seconds: 7830, total_pages: 400, pages_read: 240, pct_read: 60, reread_bins: 2 } : null,
    chapters: o.reading && o.pages && !state.cleared ? [30, 31, 32].map((n, i) => ({ idx: i, title: `Chapter ${n}`, start_fraction: i / 3, end_fraction: (i + 1) / 3, seconds: 1200 * (i + 1), sittings: [] })) : null,
  }))
  await page.route(new RegExp(`/api/books/${bookId}/imported-history`), (route) => { state.cleared++; return json(route, { deleted: 2 }) })
  await page.route(new RegExp(`/api/books/${bookId}/annotations\\?`), (route) => json(route, Array.from({ length: o.highlights }, (_, i) => ({
    id: 900 + i, anchor: `a${i}`, highlighted_text: `The lamps went out one by one, ${i + 1}.`, note: null, chapter: 'Chapter 31', color: null, datetime: '2026-11-20T22:30:00', updated_at: '2026-11-20T22:30:00Z',
  }))))
  await mockBook(page, o.pages ? BOOK_DEPTH : { available: false, deep: null, one_more: null })
  await mockSittings(page, o.pages ? [quiet, night] : [])
  const row = (over: object) => ({ kind: 'session', counted: true, book_id: bookId, book_title: 'The Glass Orchard', pages_turned: 60, device: 'Kobo Clara', progress_start: null, progress_end: null, suspect: false, suggested_seconds: null, ...over })
  const rows: [string, ReturnType<typeof row> & { id: number | string; duration_seconds: number }][] = [
    ['2026-11-20', { ...row({ counted: false }), id: 71, started_at: night.started_at, ended_at: night.ended_at, duration_seconds: 6520 }],
    ['2026-11-20', { ...row({ kind: 'imported' }), id: `ps-${bookId}-1`, started_at: night.started_at, ended_at: night.ended_at, duration_seconds: night.seconds }],
    ['2026-11-19', { ...row({ kind: 'imported' }), id: `ps-${bookId}-2`, started_at: quiet.started_at, ended_at: quiet.ended_at, duration_seconds: quiet.seconds }],
    ['2026-11-17', { ...row({ device: 'web' }), id: 72, started_at: '2026-11-17T18:00:00Z', ended_at: '2026-11-17T18:14:40Z', duration_seconds: 880 }],
  ]
  await page.route(/\/api\/stats\/sessions\?/, (route) => {
    const only = new URL(route.request().url()).searchParams.get('day')
    state.asked.push(only ?? 'all')
    const sessions = rows.filter(([d, r]) => (!only || d === only) && !(state.cleared && r.kind === 'imported')).map(([, r]) => r)
    return json(route, { total: sessions.length, counts: { counted: 3, not_counted: 1, all: 4 }, sessions })
  })
  await page.route(/\/api\/stats\/sessions\/\d+$/, (route) => {
    const seconds = route.request().postDataJSON().duration_seconds as number
    state.trims.push(seconds)
    const hit = rows.find(([, r]) => route.request().url().endsWith(`/${r.id}`))
    if (hit) hit[1].duration_seconds = seconds
    return json(route, { ok: true, duration_seconds: seconds })
  })
  return state
}
