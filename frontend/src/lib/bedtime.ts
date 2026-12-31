/** The rules of the "One more chapter" card: when it is late, which night it
 *  is, and which page turn ends a chapter. The KOReader plugin's card follows
 *  the same ones. */

const ROLLOVER_MINUTES = 4 * 60

/** Minutes on the night's own clock, 04:00 to 04:00: half past midnight is
 *  later than 23:30. */
export function nightMinutes(minutes: number): number {
  return minutes < ROLLOVER_MINUTES ? minutes + 24 * 60 : minutes
}

/** Is it past the bedtime ("23:30"), and not yet 04:00? */
export function isLate(bedtime: string | null, now: Date): boolean {
  const m = /^(\d{2}):(\d{2})$/.exec(bedtime ?? '')
  if (!m) return false
  return nightMinutes(now.getHours() * 60 + now.getMinutes()) >= nightMinutes(Number(m[1]) * 60 + Number(m[2]))
}

/** The evening a moment belongs to, until 04:00, as a local date. */
export function nightOf(now: Date): string {
  const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (now.getHours() < 4 ? 1 : 0))
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

type Store = Pick<Storage, 'getItem' | 'setItem'>

/** How often "One more chapter" was the answer tonight, in this browser. */
export function moreTonight(store: Store, key: string, now: Date): number {
  try {
    const v = JSON.parse(store.getItem(key) ?? 'null')
    return v?.night === nightOf(now) && Number.isInteger(v.count) ? v.count : 0
  } catch { return 0 }
}

export function countMore(store: Store, key: string, now: Date): void {
  try { store.setItem(key, JSON.stringify({ night: nightOf(now), count: moreTonight(store, key, now) + 1 })) } catch { /* storage off */ }
}

/** Shorter entries of the contents (cover, title page, part title) are no
 *  chapters; the server counts chapters by the same share. */
export const CHAPTER_MIN_FRACTION = 0.004

export interface TocEntry { id: string; title: string | null; start: number }
export interface ChapterEnd { id: string; title: string | null; fraction: number }

/** Watches the page turns for the one that leaves a chapter behind. */
export class ChapterEnds {
  private entry: TocEntry | null = null
  private fraction = 0
  private readonly passed = new Set<string>()

  /** The page now up: its contents entry, where it begins, and whether one
   *  page turn led there. Returns the chapter that just ended, once each. */
  page(entry: TocEntry | null, fraction: number, turned: boolean): ChapterEnd | null {
    const before = this.entry, from = this.fraction
    this.entry = entry
    this.fraction = fraction
    if (!turned || !before || !entry || entry.id === before.id || fraction <= from) return null
    if (fraction - before.start < CHAPTER_MIN_FRACTION || this.passed.has(before.id)) return null
    this.passed.add(before.id)
    return { id: before.id, title: before.title, fraction }
  }
}
