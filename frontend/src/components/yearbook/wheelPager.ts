// Scrolling turns pages: one wheel gesture is one page. A trackpad swipe sends
// dozens of wheel events and then a momentum tail of more; a mouse wheel sends
// one event per notch. Events closer together than WHEEL_QUIET_MS belong to
// one gesture, and a gesture turns at most one page, once its movement passes
// WHEEL_MIN_PX (so a trace of a touch does nothing). Only vertical gestures
// page: a gesture that starts sideways is left to the browser (on a Mac a
// two-finger sideways swipe is the browser's back gesture), and so is
// everything else in it. Pure (no DOM), so it can be tested with a clock.

/** A pause longer than this ends a gesture (the momentum tail of a flick has no gaps this long). */
export const WHEEL_QUIET_MS = 220
/** Movement in px a gesture needs before it turns a page. */
export const WHEEL_MIN_PX = 24

/** WheelEvent.deltaMode: 0 pixels, 1 lines, 2 pages. */
const MODE_PX = [1, 16, 400]

export interface WheelInput { dx: number; dy: number; mode?: number; t: number }
/** `own`: the event belongs to a vertical gesture the story pages with (cancel it). `step`: turn this many pages now. */
export interface WheelOutcome { own: boolean; step: -1 | 0 | 1 }

export class WheelPager {
  private lastT = -Infinity
  private axis: 'x' | 'y' | null = null
  private acc = 0
  private fired = false
  private readonly quiet: number
  private readonly min: number

  constructor(quiet = WHEEL_QUIET_MS, min = WHEEL_MIN_PX) {
    this.quiet = quiet
    this.min = min
  }

  feed(e: WheelInput): WheelOutcome {
    const k = MODE_PX[e.mode ?? 0] ?? 1
    const dx = e.dx * k, dy = e.dy * k
    if (e.t - this.lastT > this.quiet) {
      this.axis = null
      this.acc = 0
      this.fired = false
    }
    this.lastT = e.t
    if (this.axis === null && (dx !== 0 || dy !== 0)) this.axis = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y'
    if (this.axis !== 'y') return { own: false, step: 0 }
    if (this.fired) return { own: true, step: 0 }
    this.acc += dy
    if (Math.abs(this.acc) < this.min) return { own: true, step: 0 }
    this.fired = true
    return { own: true, step: this.acc > 0 ? 1 : -1 }
  }

  /** Forget the gesture under way (the story was paused or a page was turned another way). */
  reset(): void {
    this.lastT = -Infinity
    this.axis = null
    this.acc = 0
    this.fired = false
  }
}

/** True when the wheel event's target sits in something inside `stop` that
 *  scrolls on its own: it keeps the wheel. */
export function inScroller(target: EventTarget | null, stop: Element): boolean {
  for (let el = target instanceof Element ? target : null; el && el !== stop; el = el.parentElement) {
    const oy = getComputedStyle(el).overflowY
    if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight + 1) return true
  }
  return false
}
