// Shapes a book's reading for the "Your reading" tab. Pure functions, no React
// and no path aliases, so the unit tests load this file as it is.
import { buildBars, type Bar, type TimelineDay } from '../../lib/coverCard.ts'

/** Up to this many calendar days the time chart has a bar a day; a longer read gets weeks, then months. */
export const MAX_DAYS = 60

/** The time chart: every calendar day from the first reading day to the last, days without reading as zero. */
export const timeBars = (timeline: TimelineDay[], firstJsDay = 1): Bar[] => buildBars(timeline, firstJsDay, MAX_DAYS)

/** The reading days a bar stands for. */
export const daysIn = (bar: { start: string; end: string }, timeline: TimelineDay[]): string[] =>
  timeline.filter((d) => d.seconds > 0 && d.date >= bar.start && d.date <= bar.end).map((d) => d.date)

/** Index of the tallest bar (the first of equals), or -1 when there is none above zero. */
export function tallest(values: number[]): number {
  let best = -1
  values.forEach((v, i) => { if (v > 0 && (best < 0 || v > values[best])) best = i })
  return best
}

/** The curve through the book in about `target` steps, each the sum of the ones it stands for. */
export function foldCurve(curve: number[], target = 30): number[] {
  const step = Math.max(1, Math.round(curve.length / target))
  const out: number[] = []
  for (let i = 0; i < curve.length; i += step) out.push(curve.slice(i, i + step).reduce((a, b) => a + b, 0))
  return out
}

export interface ProgressPoint { date: string; pct: number }
/** Where each reading day ended, in percent; past `max` days, the last of every few. */
export function progressPoints(timeline: { date: string; progress_pct: number | null }[], max = MAX_DAYS): ProgressPoint[] {
  const all = timeline.flatMap((d) => (d.progress_pct != null ? [{ date: d.date, pct: Math.round(d.progress_pct) }] : []))
  const step = Math.ceil(all.length / max)
  // Counted back from the newest, so the last bar is where the reader is now.
  return step > 1 ? all.filter((_, i) => (all.length - 1 - i) % step === 0) : all
}

/** The four consecutive hours (round midnight too) that hold the most reading, and their share of it. Null without any. */
export function busiestHours(hours: number[], width = 4): { from: number; to: number; seconds: number; share: number } | null {
  const total = hours.reduce((a, b) => a + b, 0)
  if (total <= 0) return null
  let from = 0, seconds = -1
  for (let h = 0; h < 24; h++) {
    let sum = 0
    for (let k = 0; k < width; k++) sum += hours[(h + k) % 24] ?? 0
    // Of windows that hold the same, the one that starts where the reading does.
    if (sum > seconds || (sum === seconds && !hours[from] && hours[h] > 0)) { seconds = sum; from = h }
  }
  return { from, to: (from + width) % 24, seconds, share: seconds / total }
}

/** The hours from noon to noon, so an evening that runs past midnight stays in one piece in the middle. */
export const NOON_TO_NOON: number[] = Array.from({ length: 24 }, (_, k) => (k + 12) % 24)
