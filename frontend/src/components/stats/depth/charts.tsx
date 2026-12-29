// The charts of "One more chapter" and "Deep reading" on Stats > Habits: plain
// SVG at a measured width in a box of fixed height, with the page's own tips,
// entry and range motion (kit/). Shaping is in model.ts.
import { t, plural } from '@lingui/core/macro'
import { formatDuration } from '@/lib/utils'
import { K, stagger, type Entry } from '@/components/stats/kit/motion'
import { useCrossFade, useTween } from '@/components/stats/kit/tween'
import { useTips } from '@/components/stats/kit/tip'
import { num } from '@/components/stats/kit/tokens'
import { fmtDay as fmtShortDay } from '@/components/stats/range'
import { DAY_TICKS, dayAxis, monthStarts, paceTicks } from '@/components/stats/habits/model'
import { addDays, wholePct, type HourCol, type NightChart } from './model'

const GRID = 'color-mix(in oklch, var(--border) 70%, transparent)'
// Opaque, so the lines behind a faint bar do not show through it.
const FAINT = 'color-mix(in oklab, var(--chart-accent) 35%, var(--background))'
const TICK = 'color-mix(in oklch, var(--muted-foreground) 60%, transparent)'
const SVG = 'block fill-muted-foreground text-[11px] tabular-nums [&_text]:pointer-events-none'
const LAB_H = 22
const VAL_H = 18
const PAD_T = 8
// Onest at 11 px with tabular figures: at most about 0.6 em per character.
const textW = (s: string) => Math.ceil(s.length * 11 * 0.6)
const hh = (h: number) => `${String(h % 24).padStart(2, '0')}:00`
const long = (iso: string) => new Date(iso + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' })

const roundedTop = (x: number, yt: number, w: number, h: number, r: number) =>
  // eslint-disable-next-line lingui/no-unlocalized-strings -- SVG path
  `M${x},${yt + h} V${yt + r} Q${x},${yt} ${x + r},${yt} H${x + w - r} Q${x + w},${yt} ${x + w},${yt + r} V${yt + h} Z`

function Blank({ W, H, x = 0, w = W, top = VAL_H }: { W: number; H: number; x?: number; w?: number; top?: number }) {
  return (
    <svg className="block" width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
      <rect x={x} y={top} width={w} height={H - top - LAB_H} rx={8} fill="var(--muted)" />
    </svg>
  )
}

/** Axis labels of the span: its months, or a few days; over a long span only every few months, January as its year. */
function spanTicks(c: NightChart, W: number) {
  const days = Array.from({ length: c.nDays }, (_, i) => ({ date: addDays(c.from, i) }))
  const months = monthStarts(days)
  // A narrow chart names every other month, rather than dropping whichever collides.
  if (months.length <= 13) return months.length > 2 && W / months.length < 38 ? months.filter((_, i) => i % 2 === 0) : paceTicks(days)
  const every = months.length > 40 ? 12 : months.length > 20 ? 6 : 3
  return months
    .filter((m) => (Number(days[m.index].date.slice(5, 7)) - 1) % every === 0)
    .map((m) => (days[m.index].date.slice(5, 7) === '01' ? { ...m, label: days[m.index].date.slice(0, 4) } : m))
}

/** Chapters read past lights-out: a bar a night (a week, a month on long ranges), the tallest with its count. */
export function Nights({ entry, W, H, chart, loading }: { entry: Entry; W: number; H: number; chart: NightChart | null; loading: boolean }) {
  const bars = chart?.bars ?? []
  const tips = useTips((i) => {
    const b = bars[i]
    if (!b) return null
    const value = plural(b.count, { one: '# more chapter', other: '# more chapters' })
    const until = b.until
    const nights = b.nights === 1 && until ? t`until ${until}` : plural(b.nights, { one: '# night', other: '# nights' })
    if (chart?.unit === 'night') return { title: long(b.from), value, note: nights }
    const from = fmtShortDay(b.from), to = fmtShortDay(b.to)
    const title = chart?.unit === 'month'
      ? new Date(b.from + 'T00:00:00').toLocaleDateString(undefined, { month: 'long', year: 'numeric' })
      : t`${from} to ${to}`
    return { title, value, note: nights }
  })
  const xf = useCrossFade(entry, chart ? `${chart.from}:${chart.to}:${bars.map((b) => `${b.i0}/${b.count}`).join(',')}` : null, `${W}:${H}`)
  if (loading || !chart) return <Blank W={W} H={H} />
  const base = H - LAB_H
  const plotH = base - VAL_H
  const slot = W / chart.nDays
  const max = Math.max(1, ...bars.map((b) => b.count))
  const top = bars.findIndex((b) => b.count === max)
  const place = (i0: number, i1: number) => {
    const x = i0 * slot, w = (i1 - i0 + 1) * slot
    const bw = Math.max(2, Math.min(24, w * 0.68))
    return { x: x + (w - bw) / 2, w: bw, hx: x, hw: w }
  }
  let lastEnd = -Infinity
  const ticks = spanTicks(chart, W)
  const shown = ticks.filter((m) => {
    const x = m.index * slot
    const end = x + 4 + textW(m.label)
    if (x + 4 < lastEnd + 8 || end > W) return false
    lastEnd = end
    return true
  })
  return (
    <svg {...tips} className={SVG} width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={t`Chapters read past lights-out, night by night`}>
      <g ref={xf}>
        <g className="k-bars">
          {bars.map((b, i) => {
            const p = place(b.i0, b.i1)
            const h = Math.max(2, Math.round((b.count / max) * plotH))
            const label = num(b.count)
            const half = textW(label) / 2
            return (
              <g key={b.i0} className="k-col">
                <rect className="k-hit" data-tip-i={i} x={p.hx} y={VAL_H} width={p.hw} height={plotH} />
                <path className={`${K.grow} k-bar k-nohit`} style={stagger(i, bars.length)} d={roundedTop(p.x, base - h, p.w, h, Math.min(2, h, p.w / 2))} fill="var(--chart-accent)" />
                {i === top && <text className={K.fade} x={Math.min(W - half, Math.max(half, p.x + p.w / 2))} y={base - h - 5} textAnchor="middle" fill="var(--foreground)" fontWeight={500}>{label}</text>}
              </g>
            )
          })}
        </g>
        <line className="k-nohit" x1={0} x2={W} y1={base + 0.5} y2={base + 0.5} stroke="var(--border)" shapeRendering="crispEdges" />
        {shown.map((m) => {
          const x = Math.round(m.index * slot) + 0.5
          return (
            <g key={m.index} className="k-nohit">
              <line x1={x} x2={x} y1={base} y2={base + 5} stroke={TICK} shapeRendering="crispEdges" />
              <text x={x + 4} y={H - 5}>{m.label}</text>
            </g>
          )
        })}
      </g>
    </svg>
  )
}

/** The day from 04:00 to 04:00 on the axis of Last 14 days: how much of each hour's reading was deep. */
export function DeepHours({ entry, W, H, cols, phone, loading }: { entry: Entry; W: number; H: number; cols: HourCol[]; phone: boolean; loading: boolean }) {
  const { x0, w: axisW, x: xm } = dayAxis(W, phone)
  const tips = useTips((i) => {
    const c = cols[i]
    if (!c) return null
    const title = `${hh(c.hour)}–${hh(c.hour + 1)}`
    if (c.share == null) return { title, value: t`No reading` }
    const pct = wholePct(c.share)
    const deep = formatDuration(c.deep), all = formatDuration(c.seconds)
    return { title, value: t`${pct} % deep`, note: t`${deep} of ${all}` }
  })
  const tw = useTween(entry, loading ? null : cols.map((c) => c.share), `${W}:${phone}`)
  if (loading) return <Blank W={W} H={H} x={x0} w={axisW} top={PAD_T} />
  const base = H - LAB_H
  const plotH = base - PAD_T
  const gap = phone ? 2 : 3
  const edge = (k: number) => Math.round(xm(k * 60))
  const y = (share: number) => Math.round(base - share * plotH) + 0.5
  return (
    <svg {...tips} ref={tw} className={SVG} width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={t`Share of deep reading by hour, 04:00 to 04:00`}>
      {[0, 25, 50, 75, 100].map((pct) => (
        <g key={pct} className="k-nohit">
          <line x1={x0} x2={x0 + axisW} y1={y(pct / 100)} y2={y(pct / 100)} stroke={pct ? GRID : 'var(--border)'} shapeRendering="crispEdges" />
          {pct % 50 === 0 && <text x={x0 - 8} y={y(pct / 100) + 4} textAnchor="end">{pct ? t`${pct} %` : pct}</text>}
        </g>
      ))}
      <g className="k-bars">
        {cols.map((c, k) => {
          const x = edge(k) + Math.floor(gap / 2), w = edge(k + 1) - Math.ceil(gap / 2) - x
          const h = c.share ? Math.max(2, Math.round(c.share * plotH)) : 0
          return (
            <g key={c.hour} className="k-col">
              <rect className="k-hit" data-tip-i={k} x={edge(k)} y={PAD_T} width={edge(k + 1) - edge(k)} height={plotH} />
              {h > 0 && (
                <path className={`${K.grow} k-bar k-nohit`} data-k={`h${c.hour}`} style={stagger(k, 24)} d={roundedTop(x, base - h, w, h, Math.min(2, h))} fill={c.thin ? FAINT : 'var(--chart-accent)'} />
              )}
            </g>
          )
        })}
      </g>
      {DAY_TICKS.map((k) => <text key={k.m} x={Math.round(xm(k.m))} y={H - 5} textAnchor={k.anchor} fontSize={12}>{k.label}</text>)}
    </svg>
  )
}
