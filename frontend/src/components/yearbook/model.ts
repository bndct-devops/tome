// What the story derives from the payload: which pages it shows (each page has a
// condition; some have a stand-in for a lighter year), each page's accent hue
// and backdrop cover, and the few figures more than one page uses. Pure: the
// same payload always gives the same pages, so a stored payload renders alike.
import type { BookId, PageId, YbBinge, YbEra, YbFinishedRow, YbGap, YbBook, YbOneStar, YearbookData } from './types'
import { hueOf } from './format'

export interface PageSpec {
  id: PageId
  /** Accent hue (OKLCH degrees) for the kicker and the charts. */
  hue: number
  /** The cover blurred behind the page. */
  bg: BookId | null
  cls: 'split' | 'full'
}

export interface Model {
  d: YearbookData
  book: (id: BookId | null | undefined) => YbBook | undefined
  cover: (id: BookId | null | undefined) => string | null
  hue: (id: BookId | null | undefined, fallback?: number) => number
  reading: boolean
  /** The days the days page counts: from 1 January, or from the reader's first recorded reading inside the year. */
  daysCounted: number
  missed: number
  /** Visible books read to the end, by first sitting. */
  frv: (YbFinishedRow & { book: BookId })[]
  eras: YbEra[]
  mainEras: YbEra[]
  /** Distinct real series among the main eras: a series the reader came back to counts once, a standalone book not at all. */
  mainSeriesCount: number
  /** Main eras that return to a series after another main era came between (labelled "Back to ..."). */
  isReturn: (e: YbEra) => boolean
  /** Visible eras too short to carry a cover and a name: the detours. */
  tinyEras: YbEra[]
  /** Whether an era is drawn with its cover and name. */
  isMain: (e: YbEra) => boolean
  hasOtherEra: boolean
  erasQualify: boolean
  gapsQualify: boolean
  /** Quickest and longest handover, without repeats. */
  picks: YbGap[]
  bbig: YbBinge | null
  /** Three covers for the opening fan: left, right, front. */
  fan: BookId[]
  /** Share of the reading between 22:00 and 04:00 / between 20:00 and midnight. */
  nightShare: number
  eveShare: number
  pages: PageSpec[]
}

export const ERA_MIN_MAIN = 3
/** Of the main eras, at least this many must be real series (a standalone book is not one). */
export const ERA_MIN_SERIES = 2
export const ERA_MIN_SHARE = 0.7
/** The share of the row an era needs for its cover and name (a cover is about 7 of the row's 87 units). */
export const ERA_LABEL_SHARE = 0.08
export const GAPS_MIN = 10
export const GAPS_MIN_QUICK = 0.4
export const BINGE_MIN = 4
export const COMEBACK_MIN_DAYS = 21
export const PACE_MIN_SECONDS = 10 * 3600
export const PACE_MIN_DIFF = 0.08
export const FAVS_MIN = 3
export const WALL_MIN = 24
export const GANTT_MIN = 4

export function buildModel(d: YearbookData): Model {
  const book = (id: BookId | null | undefined) => (id == null ? undefined : d.books[String(id)])
  const cover = (id: BookId | null | undefined) => book(id)?.cover ?? null
  const hue = (id: BookId | null | undefined, fallback = 20) => hueOf(book(id)?.color, fallback)
  const reading = d.basis === 'reading'
  const daysCounted = d.totals.days_counted ?? d.totals.days_total
  const missed = daysCounted - d.totals.days_read

  const frv = (d.finished?.books ?? []).filter((b): b is YbFinishedRow & { book: BookId } => b.book != null && !b.other)
  const eras = d.eras?.list ?? []
  // An era is drawn with its cover and name when its bar is wide enough to hold
  // them (the bars share the row by weeks); a narrower one is a detour.
  const allWeeks = eras.reduce((a, e) => a + e.weeks, 0) || 1
  const labelled = (e: YbEra) => !e.other && e.weeks > 1 && e.weeks / allWeeks >= ERA_LABEL_SHARE
  const mainEras = eras.filter(labelled)
  const mainEraCount = new Set(mainEras.map(e => e.series ?? e.name)).size
  const mainSeriesCount = new Set(mainEras.filter(e => e.series != null).map(e => e.series)).size
  // A main era of a series that already had one, with another main era in between: a return.
  const returns = new Set<YbEra>()
  mainEras.forEach((e, k) => {
    if (e.series == null || k === 0) return
    const before = mainEras.slice(0, k)
    const last = before[before.length - 1]
    if (last.series !== e.series && before.some(x => x.series === e.series)) returns.add(e)
  })
  const isReturn = (e: YbEra) => returns.has(e)
  const tinyEras = eras.filter(e => !e.other && !labelled(e))
  const hasOtherEra = eras.some(e => e.other)
  const erasQualify = !!d.eras && mainEraCount >= ERA_MIN_MAIN && mainSeriesCount >= ERA_MIN_SERIES
    && d.eras.mean_share >= ERA_MIN_SHARE
  const g = d.gaps
  const gapsQualify = !!g && g.count >= GAPS_MIN && g.under_5_min / g.count >= GAPS_MIN_QUICK
  const picks: YbGap[] = []
  for (const p of [g?.quickest, g?.longest]) if (p && !picks.some(q => q.at === p.at)) picks.push(p)
  const bbig = d.binges?.[0] ?? null

  // The fan: the first volume of the three series read most, the top one in front.
  const fanIds: BookId[] = []
  const add = (id: BookId | null | undefined) => { if (id != null && !fanIds.includes(id) && book(id)) fanIds.push(id) }
  for (const s of d.top_series ?? []) add(s.books[0])
  for (const b of d.top_books ?? []) add(b.book)
  for (const b of frv) add(b.book)
  const top3 = fanIds.slice(0, 3)
  const fan = top3.length === 3 ? [top3[1], top3[2], top3[0]] : top3.length === 2 ? [top3[1], top3[0]] : top3

  const totalH = d.hours.reduce((a, b) => a + b, 0) || 1
  const nightShare = (d.hours.slice(22).concat(d.hours.slice(0, 4)).reduce((a, b) => a + b, 0)) / totalH
  const eveShare = d.hours.slice(20, 24).reduce((a, b) => a + b, 0) / totalH

  const topHue = hue(d.top_books?.[0]?.book ?? fan[fan.length - 1], 160)
  const firstCover = (ids: (BookId | null | undefined)[]) => ids.find(id => id != null && cover(id)) ?? null
  const fanFront = fan[fan.length - 1] ?? null
  const lastFrv = frv[frv.length - 1]?.book ?? null
  const fin = d.finished
  const p = d.pace
  const sp = d.spans
  const r = d.ratings
  const favIds = favourites(d)
  const ones = oneStar(d)

  const pages: PageSpec[] = []
  const push = (id: PageId, when: boolean, hueV: number, bg: BookId | null, cls: 'split' | 'full' = 'split') => {
    if (when) pages.push({ id, hue: hueV, bg: bg ?? fan[0] ?? fanFront, cls })
  }
  const hasAny = reading || d.basis === 'status'
  push('open', hasAny, topHue, firstCover(fan))
  push('books', !!fin && fin.count > 0, hue(lastFrv), firstCover(frv.map(b => b.book)))
  push('eras', reading && erasQualify, hue(mainEras[mainEras.length - 1]?.book), firstCover(eras.map(e => e.book)), 'full')
  push('gantt', reading && !erasQualify && !!fin && fin.count >= GANTT_MIN && fin.books.some(b => b.from), 200, frv[0]?.book ?? null, 'full')
  push('gaps', reading && gapsQualify, hue(bbig?.books[0]), fanFront)
  push('binge', reading && !!bbig && bbig.volumes >= BINGE_MIN, hue(bbig?.books[0]), firstCover(bbig?.books ?? []))
  push('comeback', reading && !!d.comeback && d.comeback.days >= COMEBACK_MIN_DAYS, hue(d.comeback?.book), d.comeback?.book ?? null)
  push('night', reading && !!d.night, 275, d.night?.book ?? null)
  const omBook = oneMoreCover(d)
  push('onemore', reading && !!d.one_more, hue(omBook, 275), omBook)
  push('pace', reading && !!p && p.dark_wpm != null && p.light_wpm != null && p.light_seconds >= PACE_MIN_SECONDS
    && p.dark_seconds >= PACE_MIN_SECONDS && Math.abs(p.dark_wpm / p.light_wpm - 1) >= PACE_MIN_DIFF,
  250, frv[Math.floor(frv.length / 2)]?.book ?? null)
  push('fast', reading && !!sp?.fastest && !!sp.longest && sp.books >= 2 && sp.fastest.book !== sp.longest.book,
    hue(sp?.fastest?.book), sp?.fastest?.book ?? null)
  push('days', reading && daysCounted > 0, 38, d.best_day?.books[0]?.book ?? null)
  push('proj', reading && d.range.is_current && !!d.projection, 150, lastFrv)
  push('favs', !!r && favIds.length >= FAVS_MIN, hue(favIds[favIds.length - 1]), firstCover(favIds))
  push('onestar', ones.length > 0, hue(ones[0]?.book, 20), firstCover(ones.map(o => o.book)))
  push('card', hasAny, topHue, firstCover(cardStrip({ mainEras, frv } as Model)), 'full')

  return {
    d, book, cover, hue, reading, daysCounted, missed, frv, eras, mainEras, mainSeriesCount, isReturn, tinyEras, isMain: labelled, hasOtherEra, erasQualify,
    gapsQualify, picks, bbig, fan, nightShare, eveShare, pages,
  }
}

/** The cover of the one-more-chapter page: the record night's book, else the book that did it most. */
export function oneMoreCover(d: YearbookData): BookId | null {
  return d.one_more?.record?.book ?? d.one_more?.books[0]?.book ?? null
}

/** The covers of the Favourites page: the five-star books, else the top rated. */
export function favourites(d: YearbookData): BookId[] {
  const r = d.ratings
  if (!r) return []
  const ids = r.five_star.length >= FAVS_MIN ? r.five_star : r.top.map(x => x.book)
  return ids.filter(id => d.books[String(id)])
}

/** The books of the one-star page, most reading time first (the server's order):
 *  the first is the big one. Only books the payload names. */
export function oneStar(d: YearbookData): YbOneStar[] {
  return (d.one_star?.books ?? []).filter(o => d.books[String(o.book)])
}

/** The cover strip of the closing card: the series' faces, then the last books read. */
export function cardStrip(m: Pick<Model, 'mainEras' | 'frv'>): BookId[] {
  const out: BookId[] = []
  for (const id of m.mainEras.map(e => e.book).concat(m.frv.slice(-9).map(b => b.book))) {
    if (id != null && !out.includes(id)) out.push(id)
  }
  return out.slice(0, 9)
}
