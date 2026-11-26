import { useContext, useEffect, useState } from 'react'
import { num } from './format'
import { StoryMotionContext } from './motion'

/** A whole number that counts up when its page opens (as the mockup: whole
 *  numbers of 10 or more). The final text is always the formatted value. */
export function Count({ value, format = num }: { value: number; format?: (n: number) => string }) {
  const { animate } = useContext(StoryMotionContext)
  const run = animate && Number.isInteger(value) && value >= 10
  const [counted, setCounted] = useState(0)
  useEffect(() => {
    if (!run) return
    const t0 = performance.now()
    const dur = 900
    let raf = 0
    const step = (now: number) => {
      const k = Math.min(1, (now - t0) / dur)
      setCounted(Math.round(value * (1 - Math.pow(1 - k, 3))))
      if (k < 1) raf = requestAnimationFrame(step)
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
  }, [run, value])
  const shown = run ? counted : value
  // Digits of one width (as the mockup's counted numbers), so the line does not wobble
  // while counting and looks the same in a still render.
  return Number.isInteger(value) && value >= 10
    ? <data value={value} style={{ fontVariantNumeric: 'tabular-nums', font: 'inherit' }}>{format(shown)}</data>
    : <>{format(shown)}</>
}
