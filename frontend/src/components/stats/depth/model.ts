// Shapes the /api/stats/depth* answers into what the pages draw. Pure functions,
// no React and no runtime imports, so the unit tests load this file as it is.
import type { OneMoreNight, Sitting } from './types'

const DAY = 86_400_000
const dayNo = (iso: string) => Math.round(Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +iso.slice(8, 10)) / DAY)
const isoOf = (n: number) => new Date(n * DAY).toISOString().slice(0, 10)
export const addDays = (iso: string, n: number) => isoOf(dayNo(iso) + n)

/** A share as a whole percent; never 100 while something is missing, never 0 while there is some. */
export function wholePct(share: number): number {
  const p = Math.round(share * 100)
  if (p >= 100 && share < 1) return 99
  if (p <= 0 && share > 0) return 1
  return Math.min(100, Math.max(0, p))
}

// ── One more chapter, night by night ──────────────────────────────────────────
export type NightUnit = 'night' | 'week' | 'month'
/** One bar: the days it covers (indices into the range), its chapters and nights. */
export type NightBar = { from: string; to: string; i0: number; i1: number; count: number; nights: number; until: string | null }
export type NightChart = { unit: NightUnit; from: string; to: string; nDays: number; bars: NightBar[] }

/** The days the chart covers: the page's range up to today, or for all time from the first night on. */
export function nightSpan(nights: OneMoreNight[], days: number, custom: { start: string; end: string } | null, today: string) {
  const first = nights[0]?.date ?? null
  let from: string, to: string
  if (custom) {
    from = custom.start
    to = custom.end < today ? custom.end : today
    if (to < from) to = from
  } else {
    to = today
    from = days > 0 ? addDays(today, 1 - days) : first ?? addDays(today, -29)
  }
  if (first && first < from) from = first
  const last = nights.length ? nights[nights.length - 1].date : null
  if (last && last > to) to = last
  return { from, to }
}

/** Bars over the span: one a night while a night gets 3 px or more, else one a week, else one a month. */
export function nightChart(nights: OneMoreNight[], span: { from: string; to: string }, plotW: number): NightChart {
  const a = dayNo(span.from), z = dayNo(span.to)
  const nDays = z - a + 1
  const unit: NightUnit = plotW / nDays >= 3 ? 'night' : plotW / (nDays / 7) >= 4 ? 'week' : 'month'
  const bars = new Map<number | string, NightBar>()
  for (const n of nights) {
    const d = dayNo(n.date)
    if (d < a || d > z || n.count <= 0) continue
    // Weeks are counted back from the span's last day, so the newest one is whole.
    const key = unit === 'night' ? d : unit === 'week' ? Math.floor((z - d) / 7) : n.date.slice(0, 7)
    let bar = bars.get(key)
    if (!bar) {
      let i0 = d, i1 = d
      if (unit === 'week') { i1 = z - 7 * (key as number); i0 = i1 - 6 }
      else if (unit === 'month') {
        i0 = dayNo(`${key}-01`)
        i1 = Math.round(Date.UTC(+n.date.slice(0, 4), +n.date.slice(5, 7), 1) / DAY) - 1
      }
      i0 = Math.max(a, i0)
      i1 = Math.min(z, i1)
      bar = { from: isoOf(i0), to: isoOf(i1), i0: i0 - a, i1: i1 - a, count: 0, nights: 0, until: null }
      bars.set(key, bar)
    }
    bar.count += n.count
    bar.nights += 1
    bar.until = bar.nights === 1 ? n.until : null
  }
  return { unit, ...span, nDays, bars: [...bars.values()].sort((p, q) => p.i0 - q.i0) }
}

// ── Sittings ──────────────────────────────────────────────────────────────────
type Span = { book_id: number | null; started_at: string | null; ended_at: string | null; duration_seconds?: number | null }
const ms = (iso: string) => Date.parse(iso)
function spanOf(r: Span): [number, number] | null {
  if (!r.started_at) return null
  const a = ms(r.started_at)
  const b = r.ended_at ? ms(r.ended_at) : a + (r.duration_seconds ?? 0) * 1000
  return Number.isFinite(a) && Number.isFinite(b) ? [a, Math.max(a, b)] : null
}

/** The sitting of the same book that shares the most time with a session row; null when none does. */
export function matchSitting(row: Span, sittings: Sitting[]): Sitting | null {
  const r = spanOf(row)
  if (!r || row.book_id == null) return null
  let best: Sitting | null = null
  let most = 0
  for (const s of sittings) {
    if (s.book_id !== row.book_id) continue
    const shared = Math.min(r[1], ms(s.ended_at)) - Math.max(r[0], ms(s.started_at))
    if (shared > most) { most = shared; best = s }
  }
  return best
}

/** That sitting when its row opens to it: one without a chapter end has nothing to show. */
export function matchOpenable(row: Span, sittings: Sitting[]): Sitting | null {
  const s = matchSitting(row, sittings)
  return s && s.chapter_ends.length > 0 ? s : null
}

/** Rows page turns can describe: imported history, and a live session that history covers too. */
export const mayHavePages = (r: { kind: string; counted: boolean }) => r.kind === 'imported' || !r.counted

const PAD = 6 * 3_600_000 // a live session may start well into its sitting
const WINDOW = 14 * DAY
/** The from/to windows to ask for so every row is covered: neighbours share one, at most
 *  14 days long, so no window runs into the server's limit of 200 sittings. */
export function sittingWindows(rows: Span[]): { from: string; to: string }[] {
  const spans = rows.map(spanOf).filter((s): s is [number, number] => !!s).sort((p, q) => p[0] - q[0])
  const out: [number, number][] = []
  for (const [a, b] of spans) {
    const last = out[out.length - 1]
    if (last && b - last[0] <= WINDOW) last[1] = Math.max(last[1], b)
    else out.push([a, b])
  }
  return out.map(([a, b]) => ({ from: new Date(a - PAD).toISOString(), to: new Date(b).toISOString() }))
}

// ── The bedtime track: 20:00 to 04:00 in quarter hours ───────────────────────

export const TRACK_FROM = 20 * 60, TRACK_SPAN = 8 * 60, TRACK_STEP = 15
const clockMinutes = (hhmm: string) => { const [h, m] = hhmm.split(':').map(Number); return h * 60 + m }
const hhmm = (minutes: number) => { const t = ((minutes % 1440) + 1440) % 1440; return `${String(Math.floor(t / 60)).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}` }

/** Where a clock time sits on the track, in minutes after 20:00. A time outside it is held at
 *  the nearer end: an afternoon at the start, a morning at the end. */
export function trackAt(time: string): number {
  const t = clockMinutes(time), n = (t - TRACK_FROM + 1440) % 1440
  if (n <= TRACK_SPAN) return n
  return t >= 12 * 60 ? 0 : TRACK_SPAN
}

export const trackTime = (at: number) => hhmm(TRACK_FROM + Math.max(0, Math.min(TRACK_SPAN, at)))

/** The time on the track's nearest quarter hour. */
export const trackSnap = (time: string) => trackTime(Math.round(trackAt(time) / TRACK_STEP) * TRACK_STEP)

/** How many of the nights (the times their reading ended) ran to the bedtime or past it. A night
 *  ends in the evening or after midnight, so an end before 20:00 is the morning after; a bedtime
 *  before 04:00 is after midnight, as the server reads it. */
export function nightsPast(nights: string[], bedtime: string): number {
  const b = clockMinutes(bedtime), limit = b < 4 * 60 ? b + 1440 : b
  return nights.filter((n) => { const t = clockMinutes(n); return (t < TRACK_FROM ? t + 1440 : t) >= limit }).length
}
