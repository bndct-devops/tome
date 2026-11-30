// Numbers, dates and durations in the app's language, for the Yearbook pages.
// Dates in the payload are reading days ("YYYY-MM-DD") or local wall-clock
// times ("YYYY-MM-DDTHH:MM"); both are read as local times, never as UTC.
import { t, plural } from '@lingui/core/macro'
import { i18n } from '@lingui/core'
import type { YbBook } from './types'

const loc = () => i18n.locale || 'en'

/** A reading day or wall-clock time as a local Date (noon for a bare day). */
export const day = (iso: string) => new Date(iso.length > 10 ? iso : iso + 'T12:00:00')

// Formatters are cached per language and options: a page can format a few
// hundred values at once (the days page has one hover detail per day), and
// building an Intl formatter each time cost a long first frame on that page.
const formatters = new Map<string, Intl.NumberFormat | Intl.DateTimeFormat>()
function numberFormat(opts: Intl.NumberFormatOptions): Intl.NumberFormat {
  const key = `n|${loc()}|${JSON.stringify(opts)}`
  let f = formatters.get(key) as Intl.NumberFormat | undefined
  if (!f) { f = new Intl.NumberFormat(loc(), opts); formatters.set(key, f) }
  return f
}
function dateFormat(opts: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = `d|${loc()}|${JSON.stringify(opts)}`
  let f = formatters.get(key) as Intl.DateTimeFormat | undefined
  if (!f) { f = new Intl.DateTimeFormat(loc(), opts); formatters.set(key, f) }
  return f
}

export const num = (n: number, digits = 0) =>
  numberFormat({ maximumFractionDigits: digits, minimumFractionDigits: digits }).format(n)

/** At most one decimal, none when whole ("4", "1.5"): series indexes. */
export const idx = (n: number) => numberFormat({ maximumFractionDigits: 1 }).format(n)

export const pct = (share: number) =>
  numberFormat({ style: 'percent', maximumFractionDigits: 0 }).format(share)

/** "6.2M" */
export const compact = (n: number) =>
  numberFormat({ notation: 'compact', maximumFractionDigits: 1 }).format(n)

/** "6.2 million" */
export const compactLong = (n: number) =>
  numberFormat({ notation: 'compact', compactDisplay: 'long', maximumFractionDigits: 1 }).format(n)

/** "29 September" */
export const dateLong = (iso: string) => dateFormat({ day: 'numeric', month: 'long' }).format(day(iso))
/** "29 September 2026" */
export const dateYear = (iso: string) => dateFormat({ day: 'numeric', month: 'long', year: 'numeric' }).format(day(iso))
/** "29 Sep" */
export const dateShort = (iso: string) => dateFormat({ day: 'numeric', month: 'short' }).format(day(iso))
/** "Tuesday, 29 September" */
export const dateWeekday = (iso: string) => dateFormat({ weekday: 'long', day: 'numeric', month: 'long' }).format(day(iso))
/** "Tue, 29 September" */
export const dateWeekdayShort = (iso: string) => dateFormat({ weekday: 'short', day: 'numeric', month: 'long' }).format(day(iso))

const monthDate = (year: number, m: number) => new Date(year, m, 15, 12)
/** "September" for month 0..11 */
export const monthLong = (year: number, m: number) => dateFormat({ month: 'long' }).format(monthDate(year, m))
/** "Sep" */
export const monthShort = (year: number, m: number) => dateFormat({ month: 'short' }).format(monthDate(year, m))
/** "S" */
export const monthLetter = (year: number, m: number) => dateFormat({ month: 'narrow' }).format(monthDate(year, m))

/** The clock time of a wall-clock string, 24-hour as the clock face is ("05:48"). */
export function clock(iso: string): string {
  const d = day(iso)
  return dateFormat({ hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(d)
}

/** An hour of the day as on the clock face ("04"). */
export const hh = (h: number) => String(((h % 24) + 24) % 24).padStart(2, '0')

/** "4 h 10 min", "38 min" */
export function hm(seconds: number): string {
  const total = Math.round(seconds / 60)
  const h = Math.floor(total / 60)
  const m = total % 60
  const hourCount = num(h)
  const minuteCount = num(m)
  if (!h) return t`${minuteCount} min`
  return t`${hourCount} h ${minuteCount} min`
}

/** Whole hours, rounded. */
export const hours = (seconds: number) => Math.round(seconds / 3600)

/** "12 seconds", "24 minutes", "25 hours" */
export function secsPhrase(s: number): string {
  if (s < 90) { const n = Math.round(s); return plural(n, { one: '# second', other: '# seconds' }) }
  if (s < 5400) { const n = Math.round(s / 60); return plural(n, { one: '# minute', other: '# minutes' }) }
  const n = Math.round(s / 3600)
  return plural(n, { one: '# hour', other: '# hours' })
}

/** A list in the app's language: "A, B and C". */
export function list(items: string[]): string {
  try {
    return new Intl.ListFormat(loc(), { style: 'long', type: 'conjunction' }).format(items)
  } catch {
    return items.join(', ')
  }
}

/** A book's name as the pages show it: the title, plus the volume when the title does not end in it. */
export function bookName(b: YbBook | undefined | null): string {
  if (!b) return ''
  if (b.index == null || /\d$/.test(b.title)) return b.title
  return `${b.title} ${idx(b.index)}`
}

/** The hover label of a book's cover, as `data-tip` lines ("a|b|c"): the
 *  title; the series and volume when it has a series; one line of what the
 *  year holds for it (finished on, reading time), left out when it holds
 *  neither. Never a description. */
export function coverTip(b: YbBook | undefined | null): string {
  if (!b) return ''
  const clean = (s: string) => s.replace(/\|/g, '/')
  const lines = [clean(b.title)]
  if (b.series) {
    const series = clean(b.series)
    const volume = b.index != null ? idx(b.index) : ''
    lines.push(volume ? t({ message: `${series}, volume ${volume}`, comment: 'Hover label on a cover: series and volume number' }) : series)
  }
  const facts: string[] = []
  if (b.finished_on) { const date = dateLong(b.finished_on); facts.push(t({ message: `Finished ${date}`, comment: 'Hover label on a cover: the day it was read to the end this year' })) }
  if (b.seconds && b.seconds > 0) facts.push(secsPhrase(b.seconds))
  if (facts.length) lines.push(facts.join(' \u00b7 '))
  return lines.join('|')
}

/** The hue (OKLCH degrees) of a cover colour, for the page accents. */
export function hueOf(hex: string | null | undefined, fallback = 20): number {
  if (!hex) return fallback
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim())
  if (!m) return fallback
  const v = parseInt(m[1], 16)
  const lin = (c: number) => { const x = c / 255; return x <= 0.04045 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4) }
  const r = lin((v >> 16) & 255), g = lin((v >> 8) & 255), b = lin(v & 255)
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const mm = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  const A = 1.9779984951 * l - 2.4285922050 * mm + 0.4505937099 * s
  const B = 0.0259040371 * l + 0.7827717662 * mm - 0.8086757660 * s
  if (Math.hypot(A, B) < 0.01) return fallback
  return ((Math.atan2(B, A) * 180) / Math.PI + 360) % 360
}
