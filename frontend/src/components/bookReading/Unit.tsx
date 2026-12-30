// One figure of the "Your reading" tab: its label, the figure, a bar chart, the
// two ends of its axis and a line of text. Every unit has the same form.
import { useRef, type KeyboardEvent, type MouseEvent, type PointerEvent, type ReactNode } from 'react'
import { m } from 'motion/react'
import { EASE } from '@/components/motion'
import { Stat } from '@/components/page'
import { reducedMotion } from '@/components/stats/kit/motion'
import { useTips, type Tip } from '@/components/stats/kit/tip'
import { cn } from '@/lib/utils'
import { tallest } from './model'

export interface UnitBar { value: number; tip: Tip }

export function Unit({ id, label, value, unit, chart, bars, peak, from, mid, to, note, onOpen }: {
  id: string
  label: string
  value: ReactNode
  unit?: string
  /** What the chart shows, for a screen reader. */
  chart: string
  bars: UnitBar[]
  /** What stands over the tallest bar. */
  peak?: (value: number) => string
  from: string
  mid?: string
  to: string
  note: ReactNode
  /** A click on a bar above zero; on touch the first tap shows its tip and the next one opens it, as does Enter. */
  onOpen?: (i: number) => void
}) {
  // The mark is the whole column; its tip stands over the bar itself.
  const tips = useTips((i, el) => (bars[i] ? { ...bars[i].tip, anchor: el.querySelector('[data-bar]') } : null))
  const tap = useRef({ touch: false, hot: false })
  const markOf = (el: EventTarget | null) => (el instanceof Element ? el.closest('[data-tip-i]') : null)
  const open = (mark: Element | null) => {
    const i = mark ? Number(mark.getAttribute('data-tip-i')) : -1
    if (i >= 0 && bars[i].value > 0) onOpen?.(i)
  }
  const opens = {
    onPointerDown: (e: PointerEvent) => { tap.current = { touch: e.pointerType !== 'mouse', hot: !!markOf(e.target)?.hasAttribute('data-hot') } },
    onClick: (e: MouseEvent) => { if (!tap.current.touch || tap.current.hot) open(markOf(e.target)) },
  }
  const onKeyDown = (e: KeyboardEvent) => {
    const hot = e.currentTarget.querySelector('[data-hot]')
    if (e.key === 'Enter') open(hot)
    // Escape puts the tip away first; it does not leave the page with it.
    if (e.key === 'Escape' && hot) e.preventDefault()
  }

  const n = bars.length
  const values = bars.map((b) => b.value)
  const top = tallest(values)
  const max = top < 0 ? 1 : values[top]
  const still = reducedMotion()
  const peakText = peak && top >= 0 ? peak(max) : null
  // The label stands over its bar and is held inside the chart: about as wide as its text at 12 px.
  const peakW = peakText ? Math.ceil(peakText.length * 7.2) + 4 : 0
  const width = `min(100%, ${n * 33}px)`
  return (
    <div className="min-w-0" data-unit={id}>
      <Stat size={30} label={label} value={value} unit={unit} />
      <div
        {...tips}
        {...(onOpen ? opens : {})}
        onKeyDown={onKeyDown}
        role="img"
        aria-label={chart}
        className={cn('relative mt-7 flex h-[132px] items-end', n > 40 ? 'gap-px' : 'gap-[3px]')}
        style={{ width }}
      >
        {bars.map((b, i) => (
          <span key={i} data-tip-i={i} className={cn('group/bar flex h-full min-w-0 max-w-[30px] flex-1 items-end', onOpen && b.value > 0 && 'cursor-pointer')}>
            <m.span
              data-bar
              className={cn(
                // A new height (a log, a trim, a delete) runs to its place.
                'w-full origin-bottom rounded-t-[3px] transition-[background-color,height] duration-200 ease-(--spring) motion-reduce:transition-none',
                b.value <= 0 ? 'bg-muted' : i === top ? 'bg-primary' : 'bg-primary/40 group-data-[hot]/bar:bg-primary/75',
              )}
              style={{ height: b.value > 0 ? `${Math.max(4, (b.value / max) * 100)}%` : 2 }}
              initial={still || b.value <= 0 ? false : { scaleY: 0 }}
              animate={{ scaleY: 1 }}
              transition={{ duration: 0.5, ease: EASE, delay: (i / n) * 0.45 }}
            />
          </span>
        ))}
        {peakText && (
          <m.span
            data-peak
            className="pointer-events-none absolute bottom-[calc(100%+5px)] whitespace-nowrap text-center text-[12px] font-medium leading-[1.4] tabular-nums text-foreground"
            style={{ width: peakW, left: `clamp(0px, calc(${((top + 0.5) / n) * 100}% - ${peakW / 2}px), max(0px, calc(100% - ${peakW}px)))` }}
            initial={still ? false : { opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ duration: 0.25, delay: 0.55 }}
          >
            {peakText}
          </m.span>
        )}
      </div>
      <div className="border-t border-border" />
      <div className="flex justify-between gap-3 pt-1.5 text-[12px] text-muted-foreground/80" style={{ width: `min(100%, ${Math.max(n * 33, 150)}px)` }}>
        <span>{from}</span>{mid && <span>{mid}</span>}<span>{to}</span>
      </div>
      <div className="mt-2 text-[14px] leading-[1.4] text-muted-foreground">{note}</div>
    </div>
  )
}
