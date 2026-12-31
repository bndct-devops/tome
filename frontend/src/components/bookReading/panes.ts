// The tabs of the book page and the swipe that turns them.
import { useRef, type TouchEvent } from 'react'

export type Pane = 'book' | 'reading' | 'highlights'
export const PANES: Pane[] = ['book', 'reading', 'highlights']

/** Whether something between `el` and `root` scrolls sideways itself (the series strip). */
function inScroller(el: Element | null, root: Element): boolean {
  for (; el && el !== root; el = el.parentElement) {
    if (el.scrollWidth > el.clientWidth + 4 && /(auto|scroll)/.test(getComputedStyle(el).overflowX)) return true
  }
  return false
}

/** Touch handlers for a sideways swipe: 1 to the next tab (a swipe to the left), -1 back.
 *  One finger, clearly sideways, not from something that scrolls sideways or takes text. */
export function useSwipe(onSwipe: (dir: 1 | -1) => void) {
  const from = useRef<{ x: number; y: number } | null>(null)
  return {
    onTouchStart: (e: TouchEvent) => {
      const el = e.target as Element
      from.current = e.touches.length === 1 && !el.closest('input, textarea, select') && !inScroller(el, e.currentTarget)
        ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null
    },
    onTouchEnd: (e: TouchEvent) => {
      const a = from.current
      from.current = null
      if (!a) return
      const dx = e.changedTouches[0].clientX - a.x, dy = e.changedTouches[0].clientY - a.y
      if (Math.abs(dx) > 56 && Math.abs(dx) > 1.8 * Math.abs(dy)) onSwipe(dx < 0 ? 1 : -1)
    },
    onTouchCancel: () => { from.current = null },
  }
}
