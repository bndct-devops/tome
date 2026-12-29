import { useMemo } from 'react'
import { useLingui } from '@lingui/react/macro'
import { formatDuration } from '@/lib/utils'
import { useWidth } from '@/components/stats/kit/tokens'
import type { DepthState, Sitting } from './types'
import './picture.css'

/** One sitting drawn as a depth profile: the surface is the top line, every
 *  unbroken stretch hangs below it, deeper the longer it holds. A break is a
 *  gap where the reader came up. Under it, the chapter ends: a tick for each,
 *  a dot where the reader read on past bedtime ("one more chapter").
 *
 *  `compact` is the small form for rows and the day card: the profile and the
 *  dots, no labels. */
export interface SittingPictureProps {
  sitting: Sitting
  compact?: boolean
  /** Say under the picture what each state means (full form only). */
  legend?: boolean
  className?: string
}

// How far below the surface a state hangs, as a share of the plot's height.
const DEPTH: Record<DepthState, number> = { break: 0, flipping: 0.18, settling: 0.36, reading: 0.68, deep: 1 }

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
  const hasFlipping = blocks.some((b) => b.state === 'flipping')
  const thr = sitting.threshold
  // The threshold's time in the viewer's own clock format, like the axis under it.
  const thrClock = thr ? clock(ms(thr.at)) : ''
  const thrLabel = thr ? (thr.kind === 'bedtime' ? t`Bedtime ${thrClock}` : t`Usual lights-out ${thrClock}`) : ''
  const oneMore = sitting.chapter_ends.filter((c) => c.one_more).length

  // Geometry. The compact form has no gutter and no labels.
  const gutter = compact ? 0 : w < 480 ? 62 : 84
  const top = compact ? 1 : 18
  const plotH = compact ? 16 : 66
  const stripH = compact ? 8 : 18
  const axisH = compact ? 0 : 16
  const H = top + plotH + stripH + axisH
  const plotW = Math.max(0, w - gutter - (compact ? 0 : 1))
  const x = (tt: number) => gutter + ((tt - t0) / (t1 - t0)) * plotW
  const yOf = (st: DepthState) => top + DEPTH[st] * plotH

  const ticks = !compact && plotW > 0 ? timeTicks(t0, t1, x, clock(t0).length * 6.4) : []
  const thrX = thr ? x(ms(thr.at)) : null
  const thrIn = thrX != null && thrX >= gutter - 0.5 && thrX <= gutter + plotW + 0.5
  const lanes: DepthState[] = ['settling', 'reading', 'deep']

  // The profile's outline: one stepped line per run of blocks between two breaks,
  // down from the surface, along each block's depth, and back up.
  const outline = (() => {
    let d = ''
    let open = false
    let lastX = 0
    blocks.forEach((b) => {
      if (b.state === 'break') {
        if (open) { d += ` V${top}`; open = false }
        return
      }
      const xa = x(b.a)
      const xb = Math.max(x(b.b), xa + 1)
      const y = Math.max(yOf(b.state), top + 2)
      if (!open || Math.abs(xa - lastX) > 0.75) {
        if (open) d += ` V${top}`
        d += ` M${xa} ${top} V${y}`
        open = true
      } else d += ` V${y}`
      d += ` H${xb}`
      lastX = xb
    })
    if (open) d += ` V${top}`
    return d.trim()
  })()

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
          {/* What lies past the threshold: a quiet wash, so "after bedtime" reads at once. */}
          {thrIn && <rect className="sp-late" x={thrX!} y={top} width={Math.max(0, gutter + plotW - thrX!)} height={plotH + stripH} />}

          {!compact && lanes.map((st) => (
            <g key={st}>
              <line className="sp-guide" x1={gutter} x2={gutter + plotW} y1={yOf(st)} y2={yOf(st)} />
              <text className="sp-lane" x={gutter - 10} y={yOf(st)} textAnchor="end" dy={-3}>{names[st]}</text>
            </g>
          ))}

          {blocks.filter((b) => b.state !== 'break').map((b, i) => {
            const xa = x(b.a)
            const xb = x(b.b)
            return (
              <rect key={i} className={`sp-b sp-${b.state}`} x={xa} y={top} width={Math.max(xb - xa, 1)} height={Math.max(yOf(b.state) - top, 2)}>
                <title>{tipOf(b)}</title>
              </rect>
            )
          })}
          {/* A break: the reader is at the surface. Drawn as a gap, at least 2 px wide. */}
          {blocks.filter((b) => b.state === 'break').map((b, i) => {
            const xa = x(b.a)
            const wd = Math.max(x(b.b) - xa, 2)
            return (
              <rect key={i} className="sp-break" x={xa} y={top} width={wd} height={plotH}>
                <title>{tipOf(b)}</title>
              </rect>
            )
          })}

          {outline && <path className="sp-outline" d={outline} />}

          <line className="sp-surface" x1={gutter} x2={gutter + plotW} y1={top} y2={top} />
          {!compact && <text className="sp-lane" x={gutter - 10} y={top} textAnchor="end" dy={4}>{names.break}</text>}

          {/* Chapter ends: a tick each; a dot where the reader read on past the threshold. */}
          {sitting.chapter_ends.map((c, i) => {
            const cx = x(ms(c.at))
            const cy = top + plotH + (compact ? 4.5 : 9)
            return c.one_more ? (
              <circle key={i} className="sp-more" cx={cx} cy={cy} r={compact ? 1.75 : 2.75}><title>{endTip(c.at, c.title, true)}</title></circle>
            ) : compact ? null : (
              <line key={i} className="sp-tick" x1={cx} x2={cx} y1={cy - 3.5} y2={cy + 3.5}><title>{endTip(c.at, c.title, false)}</title></line>
            )
          })}

          {thrIn && (
            <>
              <line className="sp-thr" x1={thrX!} x2={thrX!} y1={compact ? top : top - 6} y2={top + plotH + stripH} />
              {!compact && (
                <text className="sp-thr-label" x={thrX! + (thrX! > gutter + plotW - 150 ? -6 : 6)} y={top - 7} textAnchor={thrX! > gutter + plotW - 150 ? 'end' : 'start'}>{thrLabel}</text>
              )}
            </>
          )}

          {!compact && (
            <g className="sp-axis">
              <text x={gutter} y={H - 2} textAnchor="start">{clock(t0)}</text>
              <text x={gutter + plotW} y={H - 2} textAnchor="end">{clock(t1)}</text>
              {ticks.map((tt) => (
                <g key={tt}>
                  <line className="sp-guide" x1={x(tt)} x2={x(tt)} y1={top + plotH + stripH - 3} y2={top + plotH + stripH} />
                  <text x={x(tt)} y={H - 2} textAnchor="middle">{clock(tt)}</text>
                </g>
              ))}
            </g>
          )}
        </svg>
      )}

      {legend && !compact && (
        <dl className="sp-legend">
          <div><dt><i className="sp-sw sp-deep" />{names.deep}</dt><dd>{t`An unbroken stretch of 20 minutes or more.`}</dd></div>
          <div><dt><i className="sp-sw sp-reading" />{names.reading}</dt><dd>{t`An unbroken stretch that has not reached 20 minutes.`}</dd></div>
          <div><dt><i className="sp-sw sp-settling" />{names.settling}</dt><dd>{t`The first three minutes of a stretch.`}</dd></div>
          {hasFlipping && <div><dt><i className="sp-sw sp-flipping" />{names.flipping}</dt><dd>{t`Pages turned much faster than you read them.`}</dd></div>}
          <div><dt><i className="sp-sw-break" />{names.break}</dt><dd>{t`A pause of more than 45 seconds, or a page left open far longer than usual.`}</dd></div>
          {sitting.chapter_ends.length > 0 && <div><dt><i className="sp-sw-tick" />{t`Chapter end`}</dt><dd>{t`A chapter you finished and read on from.`}</dd></div>}
          {oneMore > 0 && (
            <div><dt><i className="sp-sw-dot" />{t`One more chapter`}</dt>
              <dd>{thr?.kind === 'bedtime' ? t`A chapter end you read past after your bedtime.` : t`A chapter end you read past after your usual lights-out.`}</dd></div>
          )}
        </dl>
      )}
    </div>
  )
}
