import { useMemo } from 'react'
import { useLingui } from '@lingui/react/macro'
import { formatDuration } from '@/lib/utils'
import { useWidth } from '@/components/stats/kit/tokens'
import type { Sitting } from './types'
import './picture.css'

/** One sitting drawn as a climb: the line rises with every page read and runs
 *  flat through a break, so it shows how far the reader got and when. A stretch
 *  of 20 minutes or more unbroken (deep reading) is the heavy line, a shorter one
 *  the light line. Chapter ends are notches across the line, in the accent where
 *  the reader read on past bedtime ("one more chapter"). The time past bedtime is
 *  tinted, with a dashed line where it begins.
 *
 *  `compact` is the small form for rows: the line, the tint and the accent notches. */
export interface SittingPictureProps {
  sitting: Sitting
  compact?: boolean
  /** Say under the picture what the marks mean (full form only). */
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

type Kind = 'deep' | 'light' | 'break'
type Pt = [number, number]
/** A stretch between two breaks, or a break: its points as [time, pages so far]. */
interface Piece { kind: Kind; a: number; b: number; seconds: number; pts: Pt[] }

/** The value of a rising line of points at `t`. */
function valueAt(line: Pt[], t: number): number {
  if (line.length === 0) return 0
  if (t <= line[0][0]) return line[0][1]
  for (let i = 1; i < line.length; i++) {
    const [ta, va] = line[i - 1], [tb, vb] = line[i]
    if (t <= tb) return tb === ta ? vb : va + ((t - ta) / (tb - ta)) * (vb - va)
  }
  return line[line.length - 1][1]
}

function useClimb(s: Sitting): { t0: number; t1: number; total: number; line: Pt[]; pieces: Piece[] } {
  return useMemo(() => {
    const t0 = ms(s.started_at)
    const t1 = Math.max(ms(s.ended_at), t0 + 1000)
    // What is drawn where: stretches and breaks, each to the next one's start, so a
    // pause too short to be a break leaves no gap.
    const spans: Omit<Piece, 'pts'>[] = []
    s.segments.forEach((g, i) => {
      const a = Math.max(t0, ms(g.start))
      const next = s.segments[i + 1]
      const b = Math.min(t1, next ? ms(next.start) : t1)
      if (b <= a) return
      const rest = g.state === 'break'
      const last = spans[spans.length - 1]
      if (last && (last.kind === 'break') === rest) {
        last.b = b
        last.seconds += g.seconds
        if (g.state === 'deep') last.kind = 'deep'
      } else spans.push({ kind: rest ? 'break' : g.state === 'deep' ? 'deep' : 'light', a, b, seconds: g.seconds })
    })
    // The line itself. A server that sends none: it then rises with the reading time.
    let line: Pt[] = (s.climb ?? []).map(([k, n]) => [t0 + k * 1000, n])
    if (line.length < 2) {
      let v = 0
      line = [[t0, 0]]
      for (const p of spans) { if (p.kind !== 'break') v += p.b - p.a; line.push([p.b, v]) }
    }
    const pieces = spans.map((p) => ({
      ...p,
      pts: [[p.a, valueAt(line, p.a)], ...line.filter(([tt]) => tt > p.a && tt < p.b), [p.b, valueAt(line, p.b)]] as Pt[],
    }))
    return { t0, t1, total: Math.max(line[line.length - 1][1], 1), line, pieces }
  }, [s])
}

export function SittingPicture({ sitting, compact = false, legend = false, className }: SittingPictureProps) {
  const { t } = useLingui()
  const [ref, w] = useWidth<HTMLDivElement>()
  const { t0, t1, total, line, pieces } = useClimb(sitting)

  const names: Record<Kind, string> = { deep: t`Deep`, light: t`Reading`, break: t`Break` }
  const thr = sitting.threshold
  // The threshold's time in the viewer's own clock format, like the axis under it.
  const thrClock = thr ? clock(ms(thr.at)) : ''
  const thrLabel = thr ? (thr.kind === 'bedtime' ? t`Bedtime ${thrClock}` : t`Usual lights-out ${thrClock}`) : ''
  const oneMore = sitting.chapter_ends.filter((c) => c.one_more).length

  // Geometry: [bedtime label] the climb over its baseline, clock labels.
  const top = compact ? 0 : thr ? 17 : 2
  const plotH = compact ? 22 : 76
  const axisH = compact ? 0 : 17
  const H = top + plotH + axisH
  const base = top + plotH - 0.5
  // Room over the line's end and under its start for a notch.
  const head = compact ? 4 : 6
  const foot = compact ? 1.5 : 6
  const x = (tt: number) => ((tt - t0) / (t1 - t0)) * w
  const y = (v: number) => base - foot - (v / total) * (plotH - head - foot)
  const path = (pts: Pt[]) => pts.map(([tt, v]) => `${x(tt).toFixed(1)},${y(v).toFixed(1)}`).join(' ')
  const all = pieces.flatMap((p) => p.pts)
  // eslint-disable-next-line lingui/no-unlocalized-strings -- SVG path data
  const area = all.length > 0 ? `M0,${base} L${path(all).replace(/ /g, ' L')} L${w},${base} Z` : ''
  const id = `${sitting.started_at}-${compact ? 'c' : 'f'}`.replace(/[^a-zA-Z0-9-]/g, '')

  const ticks = !compact && w > 0 ? timeTicks(t0, t1, x, clock(t0).length * 6.4) : []
  const thrX = thr ? x(ms(thr.at)) : null
  const thrIn = thrX != null && thrX >= -0.5 && thrX <= w + 0.5
  // Past bedtime from the threshold on; a sitting that began after it is past bedtime throughout.
  const pastX = thrX == null ? null : Math.min(Math.max(thrX, 0), w)
  const thrRight = thrIn && thrX! > w - 170

  const deepTime = formatDuration(sitting.deep_seconds)
  const allTime = formatDuration(sitting.seconds)
  const summary = t`Deep reading: ${deepTime} of ${allTime}`
  const tipOf = (p: Piece) => `${names[p.kind]} · ${clock(p.a)} - ${clock(p.b)} · ${formatDuration(Math.max(p.seconds, 60))}`
  const endTip = (at: string, title: string | null, more: boolean) =>
    `${more ? t`One more chapter` : t`Chapter end`} · ${clock(ms(at))}${title ? ` · ${title}` : ''}`

  return (
    <div ref={ref} className={`sp ${compact ? 'sp-compact' : ''} ${className ?? ''}`} data-sitting-picture data-compact={compact || undefined}>
      {w > 0 && (
        <svg width={w} height={H} viewBox={`0 0 ${w} ${H}`} role="img" aria-label={summary} className="block overflow-visible">
          {pastX != null && (
            <defs>
              <clipPath id={`sp-before-${id}`}><rect x={0} y={0} width={pastX} height={H} /></clipPath>
              <clipPath id={`sp-past-${id}`}><rect x={pastX} y={0} width={w - pastX} height={H} /></clipPath>
            </defs>
          )}
          {pastX == null ? <path className="sp-area" d={area} /> : (
            <>
              <path className="sp-area" d={area} clipPath={`url(#sp-before-${id})`} />
              <path className="sp-area sp-area-past" d={area} clipPath={`url(#sp-past-${id})`} />
            </>
          )}
          <line className="sp-base" x1={0} x2={w} y1={base} y2={base} />

          {pieces.map((p, i) => <polyline key={i} className={`sp-line sp-line-${p.kind}`} points={path(p.pts)} />)}
          {/* The same lines again, wide and unseen, so a thin line is easy to point at. */}
          {pieces.map((p, i) => <polyline key={i} className="sp-hit" points={path(p.pts)}><title>{tipOf(p)}</title></polyline>)}

          {thrIn && (
            <>
              <line className="sp-thr" x1={thrX!} x2={thrX!} y1={compact ? 0 : top - 4} y2={base} />
              {!compact && <text className="sp-thr-label" x={thrX! + (thrRight ? -5 : 5)} y={11} textAnchor={thrRight ? 'end' : 'start'}>{thrLabel}</text>}
            </>
          )}

          {/* Chapter ends: a notch across the line, in the accent where the reader read on past the threshold. */}
          {sitting.chapter_ends.map((c, i) => {
            if (compact && !c.one_more) return null
            const at = Math.min(Math.max(ms(c.at), t0), t1)
            const cx = x(at), cy = y(valueAt(line, at))
            const up = compact ? 3.5 : 5, down = compact ? 0 : 5
            return (
              <line key={i} className={c.one_more ? 'sp-more' : 'sp-end'} x1={cx} x2={cx} y1={cy - up} y2={cy + down}>
                <title>{endTip(c.at, c.title, c.one_more)}</title>
              </line>
            )
          })}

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
          <li><i className="sp-sw sp-sw-deep" />{t`Deep: 20 minutes or more unbroken`}</li>
          {sitting.chapter_ends.length > oneMore && <li><i className="sp-sw sp-sw-end" />{t`Chapter end`}</li>}
          {oneMore > 0 && <li><i className="sp-sw sp-sw-more" />{t`One more chapter`}</li>}
          <li>{t`The line climbs as you read and runs flat in a break.`}</li>
        </ul>
      )}
    </div>
  )
}
