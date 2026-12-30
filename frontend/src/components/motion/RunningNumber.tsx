/**
 * RunningNumber: a figure that runs from the value it shows to a new one.
 *
 *   <RunningNumber value={minutes} format={n => formatDuration(n)} />
 *
 * About 300 ms, ease-out, driven by requestAnimationFrame. The first render
 * shows the value as is (no counting up from zero on arrival, unless `arrive`
 * asks for it: then it runs up from zero over 700 ms); under reduced
 * motion every value shows at once. Digits are tabular and the box keeps the
 * width of the wider of the start and end values while it runs, so nothing
 * beside it shifts. A change mid-run carries on from where it is. `format`
 * turns the number into text (default: rounded integer); `className` goes on
 * the wrapping span.
 */
import { useEffect, useState } from 'react'
import { cn } from '@/lib/utils'
import './motion.css'

const MS = 300
const ARRIVE_MS = 700
// eslint-disable-next-line lingui/no-unlocalized-strings -- media query
const still = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

const plain = (n: number) => String(Math.round(n))

export function RunningNumber({ value, format = plain, arrive = false, className }: {
  value: number
  format?: (n: number) => string
  arrive?: boolean
  className?: string
}) {
  // Where the first run starts: at the value itself, or at zero when it runs up on arrival.
  const [first] = useState(() => (arrive && !still() ? 0 : value))
  const [shown, setShown] = useState(first)
  const [run, setRun] = useState({ from: first, to: value, ms: arrive ? ARRIVE_MS : MS })
  // NaN never equals itself, so a non-finite value shows as is and starts no run.
  const finite = Number.isFinite(value)
  const moving = Number.isFinite(run.from) && Number.isFinite(run.to) && run.from !== run.to
  // A new value starts a run from what is on screen now.
  if (finite && run.to !== value) {
    const now = moving ? shown : run.to
    setRun({ from: Number.isFinite(now) ? now : value, to: value, ms: MS })
  }

  useEffect(() => {
    const { from, to, ms } = run
    if (from === to || !Number.isFinite(from) || !Number.isFinite(to)) return
    const instant = still()
    // performance.now(), not the rAF timestamp: that can lie before t0.
    const t0 = performance.now()
    let raf = 0
    const tick = () => {
      const k = instant ? 1 : Math.min(1, (performance.now() - t0) / ms)
      const e = 1 - Math.pow(1 - k, 3)
      setShown(k < 1 ? from + (to - from) * e : to)
      if (k < 1) raf = requestAnimationFrame(tick)
      else setRun({ from: to, to, ms: MS })
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [run])

  // On the way, an integer run shows integers.
  const mid = Number.isInteger(run.from) && Number.isInteger(run.to) ? Math.round(shown) : shown
  return (
    <span
      className={cn('running-number tabular-nums', className)}
      data-reserve={moving && finite ? `${format(run.from)}\n${format(run.to)}` : undefined}
    >
      {format(moving && finite ? mid : value)}
    </span>
  )
}
