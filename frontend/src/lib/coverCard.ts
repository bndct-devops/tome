// The cover card's logic (components/CoverCard.tsx): which back a card has,
// the bars of its reading chart, the hour strip's peak, the first highlight
// and the accent colour. Kept free of React and of path aliases so it runs
// under plain Node for its tests (tests/coverCard.test.ts).

// ── Which back ───────────────────────────────────────────────────────────────

export type BackKind = 'reading' | 'blurb' | null

/** "reading" when the user has something of their own on the book (reading
 *  time, a rating or highlights), else "blurb" when the book has a
 *  description, else no back at all. */
export function backKind(own: { totalSeconds: number; rating: number | null; highlights: number; description: string | null }): BackKind {
  if (own.totalSeconds > 0 || (own.rating ?? 0) > 0 || own.highlights > 0) return 'reading'
  if (own.description && own.description.trim()) return 'blurb'
  return null
}

// ── Bars ─────────────────────────────────────────────────────────────────────

export type BarUnit = 'day' | 'week' | 'month'

export interface TimelineDay { date: string; seconds: number; pages: number }

export interface Bar {
  unit: BarUnit
  /** First day the bar covers, 'YYYY-MM-DD'. */
  start: string
  /** Last day the bar covers (the same as start for a day). */
  end: string
  seconds: number
  pages: number
}

/** Up to this many days the chart has one bar per calendar day. */
export const MAX_DAY_BARS = 31
/** Up to this many weeks one bar per week, past it one per month. */
export const MAX_WEEK_BARS = 30

const DAY_MS = 86_400_000
const toMs = (iso: string) => Date.parse(`${iso}T00:00:00Z`)
const toIso = (ms: number) => new Date(ms).toISOString().slice(0, 10)

/**
 * The chart's bars from the per-day timeline: every calendar day from the
 * first reading day to the last when that span is `maxDays` (31) or less (days
 * without reading are zero bars), else weeks starting on `firstJsDay`
 * (0 = Sunday, 1 = Monday), else, when that is still more than 30 bars,
 * months. Days with no seconds at either end are left out of the span.
 */
export function buildBars(timeline: TimelineDay[], firstJsDay = 1, maxDays = MAX_DAY_BARS): Bar[] {
  const days = timeline.filter(d => d.seconds > 0 && !Number.isNaN(toMs(d.date)))
    .sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0))
  if (!days.length) return []
  const byDay = new Map<string, TimelineDay>()
  for (const d of days) {
    const e = byDay.get(d.date)
    byDay.set(d.date, e ? { date: d.date, seconds: e.seconds + d.seconds, pages: e.pages + d.pages } : d)
  }
  const first = toMs(days[0].date), last = toMs(days[days.length - 1].date)
  const span = Math.round((last - first) / DAY_MS) + 1

  if (span <= maxDays) {
    const out: Bar[] = []
    for (let k = 0; k < span; k++) {
      const iso = toIso(first + k * DAY_MS)
      const d = byDay.get(iso)
      out.push({ unit: 'day', start: iso, end: iso, seconds: d?.seconds ?? 0, pages: d?.pages ?? 0 })
    }
    return out
  }

  const weekStart = (ms: number) => ms - ((((new Date(ms).getUTCDay() - firstJsDay) % 7) + 7) % 7) * DAY_MS
  const w0 = weekStart(first), w1 = weekStart(last)
  const weeks = Math.round((w1 - w0) / (7 * DAY_MS)) + 1
  if (weeks <= MAX_WEEK_BARS) {
    const out: Bar[] = Array.from({ length: weeks }, (_, k) => ({
      unit: 'week' as const, start: toIso(w0 + k * 7 * DAY_MS), end: toIso(w0 + k * 7 * DAY_MS + 6 * DAY_MS), seconds: 0, pages: 0,
    }))
    for (const d of byDay.values()) {
      const b = out[Math.round((weekStart(toMs(d.date)) - w0) / (7 * DAY_MS))]
      b.seconds += d.seconds
      b.pages += d.pages
    }
    return out
  }

  const f = new Date(first), l = new Date(last)
  const months = (l.getUTCFullYear() - f.getUTCFullYear()) * 12 + l.getUTCMonth() - f.getUTCMonth() + 1
  const out: Bar[] = Array.from({ length: months }, (_, k) => {
    const s = Date.UTC(f.getUTCFullYear(), f.getUTCMonth() + k, 1)
    const e = Date.UTC(f.getUTCFullYear(), f.getUTCMonth() + k + 1, 0)
    return { unit: 'month' as const, start: toIso(s), end: toIso(e), seconds: 0, pages: 0 }
  })
  for (const d of byDay.values()) {
    const dt = new Date(toMs(d.date))
    const b = out[(dt.getUTCFullYear() - f.getUTCFullYear()) * 12 + dt.getUTCMonth() - f.getUTCMonth()]
    b.seconds += d.seconds
    b.pages += d.pages
  }
  return out
}

/** Index of the bar with the most reading (the first of equals), or -1. */
export function bestBar(bars: Bar[]): number {
  let best = -1
  for (let k = 0; k < bars.length; k++) if (bars[k].seconds > 0 && (best < 0 || bars[k].seconds > bars[best].seconds)) best = k
  return best
}

/** Which bars get a label under them: all up to 16, else every n-th so about 12 show. */
export function labelledBars(n: number): boolean[] {
  if (n <= 16) return Array(n).fill(true)
  const step = Math.ceil(n / 12)
  return Array.from({ length: n }, (_, k) => k % step === 0)
}

/** Days with any reading in the timeline. */
export function readingDays(timeline: TimelineDay[]): number {
  return new Set(timeline.filter(d => d.seconds > 0).map(d => d.date)).size
}

// ── Hours ────────────────────────────────────────────────────────────────────

/** The hour of day with the most reading, or -1 when there is none. */
export function peakHour(hours: number[]): number {
  let best = -1
  for (let h = 0; h < hours.length; h++) if (hours[h] > 0 && (best < 0 || hours[h] > hours[best])) best = h
  return best
}

/** Opacity of an hour cell: faint for nothing, then by share of the busiest hour. */
export function hourOpacity(seconds: number, max: number): number {
  if (!seconds || max <= 0) return 0.1
  return 0.22 + 0.78 * (seconds / max)
}

// ── First highlight ──────────────────────────────────────────────────────────

export interface HighlightLike { highlighted_text: string | null; datetime: string | null; updated_at: string; chapter?: string | null }

/** Cut text longer than `max` characters at the last word boundary before it, with an ellipsis. */
export function cutAtWord(text: string, max = 160): string {
  const s = text.replace(/\s+/g, ' ').trim()
  if (s.length <= max) return s
  const cut = s.slice(0, max + 1)
  const space = cut.lastIndexOf(' ')
  const head = (space > max * 0.5 ? cut.slice(0, space) : s.slice(0, max)).replace(/[\s,;:.-]+$/, '')
  return `${head}\u2026`
}

const when = (a: HighlightLike) => {
  const t = Date.parse(a.datetime ?? '') || Date.parse(a.updated_at) || Number.POSITIVE_INFINITY
  return t
}

/** The earliest highlight that has text, its text cut to about 160 characters. */
export function firstHighlight<T extends HighlightLike>(items: T[], max = 160): (T & { text: string }) | null {
  let best: T | null = null
  for (const a of items) {
    if (!a.highlighted_text || !a.highlighted_text.trim()) continue
    if (!best || when(a) < when(best)) best = a
  }
  return best ? { ...best, text: cutAtWord(best.highlighted_text as string, max) } : null
}

// ── Accent ───────────────────────────────────────────────────────────────────

export type Rgb = [number, number, number]

export function parseHex(hex: string | null | undefined): Rgb | null {
  const m = /^#?([0-9a-f]{6}|[0-9a-f]{3})$/i.exec((hex ?? '').trim())
  if (!m) return null
  const h = m[1].length === 3 ? m[1].split('').map(c => c + c).join('') : m[1]
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]
}

function luminance([r, g, b]: Rgb): number {
  const ch = (v: number) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }
  return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)
}

/** WCAG contrast ratio of two colours (1 to 21). */
export function contrast(a: Rgb, b: Rgb): number {
  const la = luminance(a), lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

/** HSL saturation (0 to 1). */
export function saturation([r, g, b]: Rgb): number {
  const max = Math.max(r, g, b) / 255, min = Math.min(r, g, b) / 255
  const l = (max + min) / 2
  if (max === min) return 0
  return (max - min) / (1 - Math.abs(2 * l - 1))
}

/** A graphic against its background wants 3:1 (WCAG 1.4.11). */
export const ACCENT_MIN_CONTRAST = 3
/** Below this the cover colour is a grey and makes a dull accent. */
export const ACCENT_MIN_SATURATION = 0.25

/** The cover's colour as the card's accent when it has colour and enough
 *  contrast on the card, else null (the caller uses the theme's chart accent). */
export function pickAccent(coverHex: string | null | undefined, card: Rgb | null): string | null {
  const c = parseHex(coverHex)
  if (!c || !card) return null
  if (saturation(c) < ACCENT_MIN_SATURATION) return null
  if (contrast(c, card) < ACCENT_MIN_CONTRAST) return null
  return `#${c.map(v => v.toString(16).padStart(2, '0')).join('')}`
}

// ── The blurb back: paper, ink, copy ───────────────────────────────

const LIGHT_INK: Rgb = [247, 241, 230]
const DARK_INK: Rgb = [26, 20, 15]
/** Body text on the back's paper wants comfortable contrast, above the 4.5:1 floor. */
export const PAPER_MIN_CONTRAST = 7
const hexOf = (c: Rgb) => `#${c.map(v => Math.round(v).toString(16).padStart(2, '0')).join('')}`

/** The back of a book is the colour of its front: the cover's colour as the
 *  paper, and a light or dark ink, whichever reads better. A mid-tone paper is
 *  moved away from its ink until the text reads comfortably. Null without a colour. */
export function backPaper(coverHex: string | null | undefined): { paper: string; ink: string; dark: boolean } | null {
  const c = parseHex(coverHex)
  if (!c) return null
  const dark = contrast(c, LIGHT_INK) >= contrast(c, DARK_INK)
  const ink = dark ? LIGHT_INK : DARK_INK
  const toward = dark ? 0 : 255
  let paper: Rgb = c
  for (let i = 0; i < 24 && contrast(paper, ink) < PAPER_MIN_CONTRAST; i++) {
    paper = paper.map(v => v + (toward - v) * 0.08) as Rgb
  }
  return { paper: hexOf(paper), ink: hexOf(ink), dark }
}

const ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', '#39': "'" }
/** The longest a first sentence may be and still be set as the hook. */
export const HOOK_MAX = 150

/** A description as back-cover copy: its first sentence as the hook (when it is
 *  a sentence of a fitting length), and the rest with its
 *  paragraphs kept, separated by a blank line. Markup is dropped. */
export function blurbParts(description: string | null | undefined, hookMax = HOOK_MAX): { hook: string | null; body: string } {
  const text = (description ?? '')
    .replace(/<\s*br\s*\/?>|<\/\s*(p|div|li|h\d)\s*>/gi, '\n')
    .replace(/<[^>]+>/g, '')
    .replace(/&(#39|[a-z]+);/gi, (m, n: string) => ENTITIES[n.toLowerCase()] ?? m)
  const paras = text.split(/\n+/).map(p => p.replace(/\s+/g, ' ').trim()).filter(Boolean)
  if (!paras.length) return { hook: null, body: '' }
  // A description that is one short line is the hook itself.
  if (paras.length === 1 && paras[0].length <= hookMax) return { hook: paras[0], body: '' }
  const m = new RegExp(`^(.{20,${hookMax}}?[.!?\u2026]["'\u201d\u2019)]?)(?:\\s+|$)`).exec(paras[0])
  if (!m) return { hook: null, body: paras.join('\n\n') }
  const rest = paras[0].slice(m[0].length).trim()
  const body = [...(rest ? [rest] : []), ...paras.slice(1)]
  if (!body.length) return { hook: null, body: paras.join('\n\n') }
  return { hook: m[1], body: body.join('\n\n') }
}

// ── Card shape and the turn ──────────────────────────────────────────────────

/** The card's box: the cover's own aspect (width / height) held between
 *  these, so a very wide or very tall picture still makes a usable card (the
 *  picture is shown whole inside it, never cropped). */
export const ASPECT_MIN = 0.6
export const ASPECT_MAX = 0.8
export function cardAspect(naturalW: number, naturalH: number): number {
  if (!naturalW || !naturalH) return 2 / 3
  return Math.min(ASPECT_MAX, Math.max(ASPECT_MIN, naturalW / naturalH))
}

/** The time where an eased transition reaches `progress`, for a CSS
 *  cubic-bezier(x1, y1, x2, y2). Used to switch the turning faces at the
 *  moment the card stands edge-on. */
export function bezierTimeAt(progress: number, x1: number, y1: number, x2: number, y2: number): number {
  const at = (t: number, a: number, b: number) => 3 * a * t * (1 - t) ** 2 + 3 * b * t * t * (1 - t) + t ** 3
  let lo = 0, hi = 1
  for (let k = 0; k < 40; k++) {
    const mid = (lo + hi) / 2
    // y as a function of the curve parameter is monotonic for the app's curves
    if (at(mid, y1, y2) < progress) lo = mid
    else hi = mid
  }
  return at((lo + hi) / 2, x1, x2)
}
