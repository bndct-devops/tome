import { useMemo } from 'react'
import { useLingui } from '@lingui/react/macro'
import { formatDuration } from '@/lib/utils'
import { useWidth } from '@/components/stats/kit/tokens'
import type { DepthState, Sitting } from './types'
import './picture.css'

/** One sitting drawn as a track, like the app's other time tracks: solid where
 *  the reader was deep (an unbroken stretch of 20 minutes or more), lighter for
 *  shorter stretches, empty where they took a break. Under it the chapter ends:
 *  a tick for each, a dot where the reader read on past bedtime ("one more
 *  chapter"). A dashed line marks the bedtime.
 *
 *  `compact` is the small form for rows: the track and the dots, no labels. */
export interface SittingPictureProps {
  sitting: Sitting
  compact?: boolean
  /** Say under the picture what each state means (full form only). */
  legend?: boolean
  className?: string
}

const ms = (iso: string) => new Date(iso).getTime()
const clock = (t: number) => new Date(t).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })

/** Clock ticks between start and end on round local times. The step grows until
 *  the labels (about `labelW` px wide, the end ones anchored at the ends) cannot touch. */
function timeTicks(t0: number, t1: number, x: (t: number) => number, labelW: number): number[] {
  const first = new Date(t0)
  first.setMinutes(0, 0, 0)
  for (const minutes of [5, 10, 15, 30, 60, 120, 180, 360]) {
    const step = minutes * 60000
    if (x(t0 + step) - x(t0) < labelW * 2 + 20) continue
    const out: number[] = []
    for (let t = first.getTime(); t < t1; t += step) {
      if (t <= t0) continue
      if (x(t) - x(t0) < labelW * 1.5 + 10 || x(t1) - x(t) < labelW * 1.5 + 10) continue
      out.push(t)
    }
    return out
  }
  return []
}

interface Block { state: DepthState; a: number; b: number; seconds: number }

function useBlocks(s: Sitting): { t0: number; t1: number; blocks: Block[] } {
  return useMemo(() => {
    const t0 = ms(s.started_at)
    const t1 = Math.max(ms(s.ended_at), t0 + 1000)
    const blocks: Block[] = []
    s.segments.forEach((g, i) => {
      const a = Math.max(t0, ms(g.start))
      // A block runs to the next one's start, so a pause too short to be a break leaves no slit.
      const next = s.segments[i + 1]
      const b = Math.min(t1, next ? ms(next.start) : t1)
      if (b <= a) return
      const last = blocks[blocks.length - 1]
      if (last && last.state === g.state) { last.b = b; last.seconds += g.seconds } else blocks.push({ state: g.state, a, b, seconds: g.seconds })
    })
    return { t0, t1, blocks }
  }, [s])
}

export function SittingPicture({ sitting, compact = false, legend = false, className }: SittingPictureProps) {
  const { t } = useLingui()
  const [ref, w] = useWidth<HTMLDivElement>()
  const { t0, t1, blocks } = useBlocks(sitting)

  const names: Record<DepthState, string> = {
    deep: t`Deep`, reading: t`Reading`, settling: t`Settling in`, flipping: t`Flipping`, break: t`Break`,
  }
  const thr = sitting.threshold
  // The threshold's time in the viewer's own clock format, like the axis under it.
  const thrClock = thr ? clock(ms(thr.at)) : ''
  const thrLabel = thr ? (thr.kind === 'bedtime' ? t`Bedtime ${thrClock}` : t`Usual lights-out ${thrClock}`) : ''
  const oneMore = sitting.chapter_ends.filter((c) => c.one_more).length

  // Geometry: [bedtime label] track, marks, clock labels. The compact form is the track and the dots.
  const top = compact ? 0 : thr ? 17 : 2
  const trackH = compact ? 10 : 24
  const marksH = compact ? (oneMore > 0 ? 8 : 0) : sitting.chapter_ends.length > 0 ? 14 : 4
  const axisH = compact ? 0 : 15
  const H = top + trackH + marksH + axisH
  const x = (tt: number) => ((tt - t0) / (t1 - t0)) * w
  const r = trackH / 2 > 6 ? 6 : trackH / 2
  const clip = `sp-clip-${sitting.started_at}-${compact ? 'c' : 'f'}`.replace(/[^a-zA-Z0-9-]/g, '')

  const ticks = !compact && w > 0 ? timeTicks(t0, t1, x, clock(t0).length * 6.4) : []
  const thrX = thr ? x(ms(thr.at)) : null
  const thrIn = thrX != null && thrX >= -0.5 && thrX <= w + 0.5
  const thrRight = thrIn && thrX! > w - 170

  const deepTime = formatDuration(sitting.deep_seconds)
  const allTime = formatDuration(sitting.seconds)
  const summary = t`Deep reading: ${deepTime} of ${allTime}`
  const tipOf = (b: Block) => `${names[b.state]} · ${clock(b.a)} - ${clock(b.b)} · ${formatDuration(Math.max(b.seconds, 60))}`
  const endTip = (at: string, title: string | null, more: boolean) =>
    `${more ? t`One more chapter` : t`Chapter end`} · ${clock(ms(at))}${title ? ` · ${title}` : ''}`

  return (
    <div ref={ref} className={`sp ${compact ? 'sp-compact' : ''} ${className ?? ''}`} data-sitting-picture data-compact={compact || undefined}>
      {w > 0 && (
        <svg width={w} height={H} viewBox={`0 0 ${w} ${H}`} role="img" aria-label={summary} className="block">
          <defs><clipPath id={clip}><rect x={0} y={top} width={w} height={trackH} rx={r} /></clipPath></defs>
          <g clipPath={`url(#${clip})`}>
            <rect className="sp-track" x={0} y={top} width={w} height={trackH} />
            {blocks.filter((b) => b.state !== 'break').map((b, i) => (
              <rect key={i} className={`sp-b ${b.state === 'deep' ? 'sp-deep' : 'sp-light'}`} x={x(b.a)} y={top} width={Math.max(x(b.b) - x(b.a), 1)} height={trackH}>
                <title>{tipOf(b)}</title>
              </rect>
            ))}
            {/* A break is the empty track. Drawn over the blocks so even a short one leaves a visible gap. */}
            {blocks.filter((b) => b.state === 'break').map((b, i) => (
              <rect key={i} className="sp-track" x={x(b.a)} y={top} width={Math.max(x(b.b) - x(b.a), 1.5)} height={trackH}>
                <title>{tipOf(b)}</title>
              </rect>
            ))}
          </g>

          {/* Chapter ends: a tick each; a dot where the reader read on past the threshold. */}
          {sitting.chapter_ends.map((c, i) => {
            const cx = Math.min(Math.max(x(ms(c.at)), 2.5), w - 2.5)
            const cy = top + trackH + (compact ? 5 : 8)
            return c.one_more ? (
              <circle key={i} className="sp-more" cx={cx} cy={cy} r={compact ? 1.75 : 2.5}><title>{endTip(c.at, c.title, true)}</title></circle>
            ) : compact ? null : (
              <line key={i} className="sp-tick" x1={cx} x2={cx} y1={cy - 3} y2={cy + 3}><title>{endTip(c.at, c.title, false)}</title></line>
            )
          })}

          {thrIn && (
            <>
              <line className="sp-thr" x1={thrX!} x2={thrX!} y1={compact ? 0 : top - 4} y2={top + trackH + marksH} />
              {!compact && <text className="sp-thr-label" x={thrX! + (thrRight ? -5 : 5)} y={11} textAnchor={thrRight ? 'end' : 'start'}>{thrLabel}</text>}
            </>
          )}

          {!compact && (
            <g className="sp-axis">
              <text x={0} y={H - 2} textAnchor="start">{clock(t0)}</text>
              <text x={w} y={H - 2} textAnchor="end">{clock(t1)}</text>
              {ticks.map((tt) => <text key={tt} x={x(tt)} y={H - 2} textAnchor="middle">{clock(tt)}</text>)}
            </g>
          )}
        </svg>
      )}

      {legend && !compact && (
        <ul className="sp-legend">
          <li><i className="sp-sw sp-deep" />{t`Deep: 20 minutes or more without a break`}</li>
          <li><i className="sp-sw sp-light" />{t`Shorter stretches`}</li>
          <li><i className="sp-sw sp-track" />{t`Break`}</li>
          {sitting.chapter_ends.length > oneMore && <li><i className="sp-sw-tick" />{t`Chapter end`}</li>}
          {oneMore > 0 && <li><i className="sp-sw-dot" />{thr?.kind === 'bedtime' ? t`One more chapter, after your bedtime` : t`One more chapter, after your usual lights-out`}</li>}
        </ul>
      )}
    </div>
  )
}
