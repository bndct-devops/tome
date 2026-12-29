/** The timing of a reader's page turns: which page was up when, and for how
 *  long. Deep reading and "One more chapter" are computed from it on the
 *  server; reading time is not (the reader's session already carries that).
 *
 *  Pure: the reader feeds positions and clock times, finished turns come out
 *  through `emit`. A position is where the page or screen begins in the book,
 *  0..1, and `screen` how much of the book it holds. */

export interface Place { fraction: number; screen: number }
export interface Turn extends Place { at: number; seconds: number }

/** The server keeps no more than this for one page. */
export const MAX_TURN_SECONDS = 120
/** Anything shorter is leafing through. */
export const MIN_TURN_SECONDS = 2
/** A longer pause starts a new sitting, as on the server. */
export const SITTING_GAP_MS = 30 * 60_000

const share = (v: number) => Math.round(Math.min(Math.max(v, 0), 1) * 1e6) / 1e6
const valid = (p: Place) => Number.isFinite(p.fraction) && Number.isFinite(p.screen) && p.screen > 0

export class TurnRecorder {
  private readonly emit: (turn: Turn) => void
  /** Where the reader is, also while the clock stands still. */
  private place: Place | null = null
  /** When the current turn came up; null while the clock stands still. */
  private since: number | null = null
  /** Paused until `resume`; a soft pause also ends with the next move. */
  private held = false
  private sittingStart: number | null = null
  private lastActive = 0

  constructor(emit: (turn: Turn) => void) { this.emit = emit }

  /** Paged: this page is on screen now. The same page again changes nothing. */
  shown(place: Place, now: number): void {
    if (!valid(place)) return
    if (this.place && this.place.fraction === place.fraction && (this.since !== null || this.held)) {
      this.place = place
      return
    }
    this.moveTo(place, now)
  }

  /** Scrolled: the text begins here now. A turn is over once the text has moved
   *  a full screen, forward or back, since the turn began. */
  scrolled(place: Place, now: number): void {
    if (!valid(place)) return
    const from = this.place
    if (from && Math.abs(place.fraction - from.fraction) < place.screen * 0.999) {
      // Still the same screenful; its size settles while pages load.
      this.place = { fraction: from.fraction, screen: place.screen }
      if (this.since === null && !this.held && place.fraction !== from.fraction) this.moveTo(place, now)
      return
    }
    this.moveTo(place, now)
  }

  /** The layout changed under the reader (font size, window): same text, same turn. */
  relaid(place: Place, now: number): void {
    if (!valid(place)) return
    if (!this.place) this.moveTo(place, now)
    else this.place = place
  }

  /** The clock stops at `at`: hidden, closed, or a dialog over the page. With
   *  `soft` (the window lost focus) the next move starts it again. */
  pause(at: number, soft = false): void {
    this.close(at)
    if (!soft) this.held = true
  }

  /** The clock runs again, on the page that is up. */
  resume(now: number): void {
    this.held = false
    if (this.since === null && this.place) this.open(now)
  }

  get running(): boolean { return this.since !== null }

  /** Seconds since this sitting began, 0 before the first page. */
  sittingSeconds(now: number): number {
    return this.sittingStart === null ? 0 : Math.max(0, Math.floor((now - this.sittingStart) / 1000))
  }

  private moveTo(place: Place, now: number): void {
    this.close(now)
    this.place = place
    if (!this.held) this.open(now)
  }

  private open(now: number): void {
    if (this.sittingStart === null || now - this.lastActive > SITTING_GAP_MS) this.sittingStart = now
    this.lastActive = now
    this.since = now
  }

  private close(now: number): void {
    if (this.since === null || !this.place) return
    const at = Math.floor(this.since / 1000)
    this.since = null
    // Whole seconds of the clock, so one turn never reaches into the next.
    const seconds = Math.min(Math.floor(now / 1000) - at, MAX_TURN_SECONDS)
    if (now > this.lastActive) this.lastActive = Math.min(now, this.lastActive + MAX_TURN_SECONDS * 1000)
    if (seconds < MIN_TURN_SECONDS) return
    this.emit({ at, seconds, fraction: share(this.place.fraction), screen: share(this.place.screen) })
  }
}

// ── Where a page of the EPUB view begins ─────────────────────────────────────

/** What foliate's renderer says when a page comes up. `fraction` is where the
 *  page begins within its section, `size` how much of the section it holds.
 *  (The view's own `relocate` only has the END of the page.) */
export interface RendererRelocate { reason?: string | null; index: number; fraction?: number; size?: number }

export type Move =
  /** One page turn, forward or back. */
  | 'turn'
  /** A jump: contents, a link, a saved position. */
  | 'jump'
  /** Laid out again, the reader did nothing. */
  | 'layout'

export class EpubPages {
  /** Set while a turn runs over the edge of a section: foliate first shows an
   *  empty page there and then goes to the next section like for a jump. */
  private overEdge = false
  private section = -1

  /** `sections`: the book fraction each section begins at, plus the end. */
  read(d: RendererRelocate, sections: number[]): (Place & { move: Move }) | null {
    const { index, fraction, size, reason } = d
    const from = sections[index], to = sections[index + 1]
    if (fraction === undefined || size === undefined || from === undefined || to === undefined) return null
    if (!Number.isFinite(fraction) || !Number.isFinite(size)) return null
    if (fraction < 0 || fraction >= 1 - 1e-9) { this.overEdge = true; return null }
    let move: Move
    if (reason === 'anchor') {
      // A section being laid out before foliate has gone to its place in it.
      if (index !== this.section || this.overEdge) return null
      move = 'layout'
    } else {
      move = reason === 'page' || reason === 'snap' || this.overEdge ? 'turn' : 'jump'
      this.overEdge = false
      this.section = index
    }
    return { fraction: from + fraction * (to - from), screen: size * (to - from), move }
  }
}

// ── Where a scrolled page stack is ───────────────────────────────────────────

/** The place of a scrolled stack of pages. Counted in pages rather than pixels:
 *  pages still loading have no height yet, and the text must not seem to move
 *  when they get one. `null` until something is on screen. */
export function stackPlace(top: number, height: number, pages: { top: number; height: number }[]): Place | null {
  const n = pages.length
  if (!n || height <= 0) return null
  const pageAt = (y: number) => {
    let lo = 0, hi = n - 1
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1
      if (pages[mid].top <= y) lo = mid
      else hi = mid - 1
    }
    const p = pages[lo]
    const within = p.height > 0 ? Math.min(Math.max((y - p.top) / p.height, 0), 1) : 0
    return lo + within
  }
  const first = pageAt(top)
  const screen = (pageAt(top + height) - first) / n
  return screen > 0 ? { fraction: first / n, screen } : null
}
