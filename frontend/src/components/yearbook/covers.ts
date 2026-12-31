// Which cover file the story asks for, and which covers each page shows (so the
// story can load a page's covers before it is shown, with the very URLs the
// page will ask for). The one place that decides cover sizes.
//
// The rule: a cover is never served at less than twice the CSS width it is
// drawn at. Big covers (the opening fan, the two cards of the fast page, the
// favourites, the comeback cover) always get the original file. Small ones
// get the smallest of the server's copies (`?w=`, cover_thumbs.WIDTHS) that is
// at least twice their widest drawn width on the current stage, or the
// original when none is. A still render (saved images, the link preview
// picture) has no stage and always uses the original files.
import { createContext } from 'react'
import type { BookId, PageId } from './types'
import { WALL_MIN, cardStrip, favourites, oneMoreCover, oneStar, type Model } from './model'

/** Where a cover sits. `big` is always the original file. */
export type CoverSlot = 'big' | 'grid' | 'era' | 'strip'

/** The story's stage in CSS px (the window). */
export interface Stage { w: number; h: number }

/** What the story tells its covers: the stage, and the URLs already loaded and
 *  decoded ahead (drawn at once, without the fade). Null: a still render
 *  (saved images, the link preview picture), which draws the original files. */
export interface CoverEnv { stage: Stage; ready: ReadonlySet<string> }
export const CoverContext = createContext<CoverEnv | null>(null)

/** The widths the server keeps copies at (backend/services/cover_thumbs.py WIDTHS). */
export const THUMB_WIDTHS = [160, 400] as const

/** The page's design unit in px (yearbook.css: `.yb-page` font-size, landscape and portrait). */
function em(s: Stage): number {
  return s.w <= s.h ? Math.min(2.22 * s.w, 1.1 * s.h) / 100 : Math.min(s.w, 1.72 * s.h) / 100
}

/** The widest a cover of each slot is drawn on this stage, in CSS px. An upper
 *  bound taken from yearbook.css (and measured at 393x852 to 3440x1440):
 *  - grid: the books page wall (10 columns, 8 on a tall stage) and the shelf
 *    (7 columns, 5 tall), both a share of the stage width;
 *  - era: the eras row, 6.3em at most;
 *  - strip: the binge rows (4.4em at most), the closing card (6.2em at most)
 *    and the small covers of the one-star page (6.2em at most). */
export function drawnWidth(slot: CoverSlot, s: Stage): number {
  switch (slot) {
    case 'grid': return (s.w <= s.h ? 0.18 : 0.068) * s.w
    case 'era': return 6.3 * em(s)
    case 'strip': return 6.2 * em(s)
    default: return Infinity
  }
}

/** The URL a cover is drawn from: the original `src`, or a smaller copy for a small slot. */
export function coverUrl(src: string, slot: CoverSlot, stage: Stage | null): string {
  if (!stage || slot === 'big') return src
  const need = 2 * drawnWidth(slot, stage)
  const w = THUMB_WIDTHS.find(x => x >= need)
  if (!w) return src
  return `${src}${src.includes('?') ? '&' : '?'}w=${w}`
}

/** The books page shows a wall (many finished books) or a shelf. */
export function wallIds(m: Model): BookId[] {
  const count = m.d.finished?.count ?? 0
  if (count < WALL_MIN || !m.frv.length) return []
  return Array.from({ length: Math.min(90, 3 * m.frv.length) }, (_, k) => m.frv[k % m.frv.length].book)
}

/** Binge rows on the binge page, and covers per row. */
export const BINGE_ROWS = 6
export const BINGE_STRIP = 12
/** Covers on the favourites page. */
export const FAVS_SHOWN = 6
/** Books on the one-star page: the big one and up to five small ones. */
export const ONESTAR_SHOWN = 6

/** The covers a page draws, in order, each once (the backdrop not included). */
export function pageCovers(m: Model, id: PageId): { id: BookId; slot: CoverSlot }[] {
  const out: { id: BookId; slot: CoverSlot }[] = []
  const add = (ids: (BookId | null | undefined)[], slot: CoverSlot) => {
    for (const b of ids) if (b != null && !out.some(o => o.id === b && o.slot === slot)) out.push({ id: b, slot })
  }
  const d = m.d
  switch (id) {
    case 'open': add(m.fan, 'big'); break
    case 'books': { const w = wallIds(m); add(w.length ? w : m.frv.map(b => b.book), 'grid'); break }
    case 'eras': add(m.eras.filter(e => !e.other).map(e => e.book), 'era'); break
    case 'binge': for (const x of (d.binges ?? []).slice(0, BINGE_ROWS)) add(x.books.slice(0, BINGE_STRIP), 'strip'); break
    case 'comeback': add([d.comeback?.book], 'big'); break
    case 'onemore': add([oneMoreCover(d)], 'big'); break
    case 'fast': add([d.spans?.fastest?.book, d.spans?.longest?.book], 'big'); break
    case 'favs': add(favourites(d).slice(0, FAVS_SHOWN), 'big'); break
    case 'onestar': { const o = oneStar(d); add([o[0]?.book], 'big'); add(o.slice(1, ONESTAR_SHOWN).map(x => x.book), 'strip'); break }
    case 'card': add(cardStrip(m), 'strip'); break
  }
  return out
}

/** Every URL a page needs on this stage: its backdrop (always the original,
 *  the largest thing on screen), then its covers in page order. */
export function pageUrls(m: Model, id: PageId, bg: BookId | null, stage: Stage | null): string[] {
  const urls: string[] = []
  const back = m.cover(bg)
  if (back) urls.push(back)
  for (const c of pageCovers(m, id)) {
    const src = m.cover(c.id)
    if (src) urls.push(coverUrl(src, c.slot, stage))
  }
  return [...new Set(urls)]
}
