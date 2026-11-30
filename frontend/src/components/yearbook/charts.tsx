// The charts of the story pages, ported from the mockup. Hover details are
// `data-tip="title|detail"` attributes; the story shows them (mouse only).
import { useMemo, useRef, useState, type CSSProperties, type MouseEvent } from 'react'
import { useLingui } from '@lingui/react/macro'
import { plural } from '@lingui/core/macro'
import { Cover } from './Cover'
import type { Model } from './model'
import type { YbFinishedRow } from './types'
import {
  bookName, dateLong, dateShort, dateWeekdayShort, day, hh, hm, hours, idx, monthLetter, monthLong,
  monthShort, num, pct, secsPhrase,
} from './format'

const css = (o: Record<string, string | number>) => o as CSSProperties

// ── The year as days (Days with a book, The way back) ─────────────────────────

export function Heat({ m }: { m: Model }) {
  const { t } = useLingui()
  const daily = m.d.daily
  const { cells, labels, cols } = useMemo(() => {
    const vals = daily.map(d => d[1]).filter(v => v > 0).sort((a, b) => a - b)
    const p90 = vals[Math.floor(vals.length * 0.9)] || 1
    const pad = daily.length ? (day(daily[0][0]).getDay() + 6) % 7 : 0
    const cols = Math.ceil((pad + daily.length) / 7)
    const labels: { col: number; text: string }[] = []
    let lastMonth = -1
    let k = 0
    daily.forEach(([d], i) => {
      const mo = +d.slice(5, 7) - 1
      if (mo !== lastMonth && +d.slice(8, 10) <= 7) {
        if (k++ % 2 === 0) labels.push({ col: Math.floor((pad + i) / 7), text: monthShort(+d.slice(0, 4), mo) })
        lastMonth = mo
      }
    })
    return { cells: { pad, p90 }, labels, cols }
  }, [daily])
  return (
    <>
      <div className="heat" style={css({ '--cols': cols })}>
        {Array.from({ length: cells.pad }, (_, i) => <i key={'p' + i} style={{ visibility: 'hidden' }} />)}
        {daily.map(([d, v], i) => {
          const when = dateWeekdayShort(d)
          const readingTime = hm(v)
          const what = v ? t`${readingTime} of reading` : t`No reading`
          const a = v ? (0.22 + 0.78 * Math.min(1, v / cells.p90)).toFixed(2) : '0.07'
          return <i key={d} data-tip={`${when}|${what}`}
            style={css({ '--c': Math.floor((cells.pad + i) / 7), background: `oklch(0.88 0.12 var(--hue) / ${a})` })} />
        })}
      </div>
      <div className="heatm">
        {labels.map(l => <span key={l.col} style={{ left: `${(l.col / cols) * 100}%` }}>{l.text}</span>)}
      </div>
    </>
  )
}

// ── Books finished per month ─────────────────────────────────────────────────

export function MonthBars({ m, months }: { m: Model; months: number[] }) {
  const top = Math.max(1, ...months)
  return (
    <div className="mbars in" style={css({ '--i': 4 })}>
      {months.map((n, i) => {
        const name = monthLong(m.d.year, i)
        const what = plural(n, { one: '# book finished', other: '# books finished' })
        return (
          <div key={i} style={css({ '--n': i })} data-tip={`${name}|${what}`}>
            <i className={n === top ? 'hi' : ''} style={{ height: `${((n / top) * 100).toFixed(0)}%` }} />
            <span>{monthLetter(m.d.year, i)}</span>
          </div>
        )
      })}
    </div>
  )
}

// ── Eras: one series at a time ───────────────────────────────────────────────

export function Eras({ m }: { m: Model }) {
  const { t } = useLingui()
  const eras = m.eras
  const first = eras[0]?.from ?? m.d.range.from
  const last = eras[eras.length - 1]?.to ?? m.d.range.to ?? m.d.range.from
  const axis: number[] = []
  for (let mo = +first.slice(5, 7) - 1; mo <= +last.slice(5, 7) - 1; mo++) axis.push(mo)
  const maxW = Math.max(1, ...m.mainEras.map(e => e.weeks))
  return (
    <>
      <div className="months-ax">{axis.map(mo => <span key={mo}>{monthShort(m.d.year, mo)}</span>)}</div>
      <div className="eras" style={css({ '--wu': `${(100 / maxW).toFixed(2)}%` })}>
        {eras.map((e, n) => {
          const tiny = !m.isMain(e)
          // A grey bar names nothing when anything is private (see ErasPage).
          const seriesName = e.name ?? ''
          // A series the reader came back to after another one is named as a return,
          // so the second bar never reads as a different series (or as a book title).
          const name = e.other || (tiny && m.hasOtherEra) ? t`Other reading`
            : m.isReturn(e) ? t({ message: `Back to ${seriesName}`, comment: 'An era bar for a series the reader returned to after reading something else' })
              : seriesName
          const w = e.weeks
          const weekCount = w
          const hourCount = hours(e.seconds)
          const hoursShort = num(hourCount)
          const startDate = dateShort(e.from), endDate = dateShort(e.to)
          const span = t`${startDate} to ${endDate}`
          const weeks = t({
            message: `${plural(weekCount, { one: '# week', other: '# weeks' })}, ${plural(hourCount, { one: '# hour', other: '# hours' })}`,
            comment: 'Length of a reading era: "5 weeks, 35 hours"',
          })
          const label = t({
            message: `${plural(weekCount, { one: '# week', other: '# weeks' })}, ${hoursShort} h`,
            comment: 'Under an era bar: "5 weeks, 35 h"; h = hours',
          })
          return (
            <div key={n} className={`era${tiny ? ' tiny' : ''}`} data-tip={`${name}|${span}, ${weeks}`}
              style={css({ '--n': n, '--w': w, '--h': m.hue(e.book) })}>
              {!e.other && e.book != null ? <Cv m={m} id={e.book} slot="era" /> : <div className="nocv" />}
              <div className="bar" />
              <div className="lbl"><b>{name}</b><span>{label}</span></div>
            </div>
          )
        })}
      </div>
    </>
  )
}

// Covers inside an element that already has a tooltip carry none of their own.
function Cv(props: Parameters<typeof Cover>[0]) { return <Cover {...props} tip={false} /> }

// ── The year, book by book ───────────────────────────────────────────────────

/** Up to this many books the tall layout stacks title over bar. */
const GANTT_STACK_ROWS = 20

export function Gantt({ m }: { m: Model }) {
  const { t } = useLingui()
  const rows = useMemo(() => [...(m.d.finished?.books ?? [])].filter(b => b.from)
    .sort((a, b) => (a.from! < b.from! ? -1 : a.from! > b.from! ? 1 : 0)), [m])
  const y = m.d.year
  const startMonth = Math.max(0, Math.min(...rows.map(r => (r.from!.slice(0, 4) < String(y) ? 0 : +r.from!.slice(5, 7) - 1))))
  const endIso = m.d.range.to ?? `${y}-12-31`
  const endMonth = +endIso.slice(5, 7) - 1
  const t0 = new Date(y, startMonth, 1).getTime()
  const t1 = new Date(y, endMonth + 1, 1).getTime()
  const pos = (iso: string) => ((day(iso).getTime() - t0) / (t1 - t0)) * 100
  const months: number[] = []
  for (let mo = startMonth; mo <= endMonth; mo++) months.push(mo)
  // Many rows: the chart gets denser so every book still fits on the page.
  const scale = rows.length > 18 ? Math.max(0.55, 18 / rows.length) : 1
  const label = (r: YbFinishedRow) => (r.other ? t`Other reading` : bookName(m.book(r.book)))
  // A long title gives way before the volume number does, so rows of one series stay apart.
  const volumeLabel = (r: YbFinishedRow) => {
    const b = m.book(r.book)
    if (r.other || !b || b.index == null || /\d$/.test(b.title)) return <span className="tt">{label(r)}</span>
    return <><span className="tt">{b.title}</span><span className="ix">{idx(b.index)}</span></>
  }
  return (
    // On a tall stage up to STACK_ROWS books, each title sits on its own line
    // above its bar (full width for both, rows spread over the height).
    <div className={`gantt${rows.length <= GANTT_STACK_ROWS ? ' stack' : ''}`} style={css({ '--gz': `${scale}em` })}>
      {rows.map((r, n) => {
        const left = Math.max(0, pos(r.from!))
        const width = Math.max(0.8, pos(r.to) - left)
        const name = label(r)
        const startDate = dateShort(r.from!), endDate = dateShort(r.to)
        return (
          <div key={n} className="grow">
            <b className={r.other ? 'other' : ''}>{volumeLabel(r)}</b>
            <div className="track" style={css({ '--n': n })}>
              <i className={r.other ? 'other' : ''} data-tip={`${name}|${t`${startDate} to ${endDate}`}`}
                style={css({ '--h': m.hue(r.book), left: `${left.toFixed(1)}%`, width: `${Math.min(100 - left, width).toFixed(1)}%` })} />
            </div>
          </div>
        )
      })}
      <div className="ax">{months.map(mo => <span key={mo}>{monthShort(y, mo)}</span>)}</div>
    </div>
  )
}

// ── Next volume within five minutes ──────────────────────────────────────────

export function Tiles({ m }: { m: Model }) {
  const { t } = useLingui()
  const list = m.d.gaps?.list ?? []
  const cols = list.length <= 75 ? 15 : Math.ceil(list.length / 5)
  // A tall stage has the height for bigger tiles: fewer columns.
  const tall = list.length <= 20 ? 9 : cols
  return (
    <div className="tiles" style={css({ '--cols': cols, '--pcols': tall })}>
      {list.map((g, n) => {
        const fromVolume = g.from_index != null ? idx(g.from_index) : ''
        const toVolume = g.to_index != null ? idx(g.to_index) : ''
        const series = g.series
        const head = series
          ? t({ message: `${series} ${fromVolume} to ${toVolume}`, comment: 'A series and two of its volume numbers: Series 3 to 4' })
          : t`Next volume`
        const when = dateLong(g.at)
        const time = g.at.slice(11, 16)
        const gap = secsPhrase(g.seconds)
        return <i key={n} className={g.seconds < 300 ? '' : 'no'} style={css({ '--n': n })}
          data-tip={`${head}|${t`${when} at ${time}: ${gap} between the two`}`} />
      })}
    </div>
  )
}

// ── Reading by the hour, as a clock ──────────────────────────────────────────

export function Clock({ m }: { m: Model }) {
  const { t } = useLingui()
  const hrs = m.d.hours
  const mx = Math.max(1, ...hrs)
  const R = 104, r0 = 38
  const nightMode = m.nightShare >= 0.4
  const hot = (h: number) => (nightMode ? h >= 22 || h < 4 : h >= 20)
  const end = m.d.night?.end_at
  const eh = end ? +end.slice(11, 13) + +end.slice(14, 16) / 60 : null
  const lab = (h: number, s: string) => {
    const a = (h / 24) * Math.PI * 2 - Math.PI / 2
    return <text key={'h' + h} x={120 + Math.cos(a) * 121} y={120 + Math.sin(a) * 121 + 3.5} textAnchor="middle" fontSize="9"
      fill="rgba(255,255,255,.55)" fontFamily="Onest" fontWeight="500">{s}</text>
  }
  return (
    <svg className="clock" viewBox="-14 -14 268 268" role="img" aria-label={t`Reading by the hour of the day`}>
      <circle cx="120" cy="120" r="106" fill="none" stroke="rgba(255,255,255,.1)" />
      {hrs.map((v, h) => {
        const a = (h / 24) * Math.PI * 2 - Math.PI / 2
        const len = 3 + Math.sqrt(v / mx) * (R - r0 - 10)
        const fromHour = hh(h), toHour = hh(h + 1)
        const readingTime = hm(v)
        const what = v ? t`${readingTime} of reading this year` : t`No reading`
        return <line key={h} style={css({ '--n': h })} data-tip={`${t`${fromHour}:00 to ${toHour}:00`}|${what}`}
          x1={(120 + Math.cos(a) * r0).toFixed(1)} y1={(120 + Math.sin(a) * r0).toFixed(1)}
          x2={(120 + Math.cos(a) * (r0 + len)).toFixed(1)} y2={(120 + Math.sin(a) * (r0 + len)).toFixed(1)}
          stroke={hot(h) ? 'oklch(0.84 0.12 var(--hue))' : 'rgba(255,255,255,.26)'} strokeWidth="7.5" strokeLinecap="round" />
      })}
      {lab(0, '00')}{lab(6, '06')}{lab(12, '12')}{lab(18, '18')}
      {eh != null && (() => {
        const ea = (eh / 24) * Math.PI * 2 - Math.PI / 2
        return <circle cx={120 + Math.cos(ea) * 106} cy={120 + Math.sin(ea) * 106} r="4.5" fill="#fff" />
      })()}
      <text x="120" y="117" textAnchor="middle" fontFamily="Onest" fontWeight="800" fontSize="15" fill="#fff">
        {pct(nightMode ? m.nightShare : m.eveShare)}
      </text>
      <text x="120" y="130" textAnchor="middle" fontFamily="Onest" fontSize="6.5" fill="rgba(255,255,255,.6)">
        {nightMode ? t`22:00 to 04:00` : t`20:00 to midnight`}
      </text>
    </svg>
  )
}

// ── Words a minute by the hour ───────────────────────────────────────────────

export function PaceBars({ m }: { m: Model }) {
  const { t } = useLingui()
  const hrs = m.d.pace?.hours ?? []
  const mx = Math.max(...hrs.map(h => h.wpm))
  const base = Math.min(180, Math.floor(Math.min(...hrs.map(h => h.wpm)) * 0.85))
  return (
    <div className="pacebars">
      {hrs.map((h, n) => {
        const w = Math.round(h.wpm)
        const wordsPerMinute = num(w)
        const fromHour = hh(h.hour), toHour = hh(h.hour + 1)
        const hoursRead = hours(h.seconds)
        const dark = h.hour >= 21 || h.hour < 5
        return (
          <div key={h.hour} style={css({ '--n': n })} className={dark ? 'dk' : ''}
            data-tip={`${t`${fromHour}:00 to ${toHour}:00`}|${plural(hoursRead, { one: `${wordsPerMinute} words a minute, from # hour of reading`, other: `${wordsPerMinute} words a minute, from # hours of reading` })}`}>
            <b>{num(w)}</b>
            <i style={{ height: `${Math.max(3, ((h.wpm - base) / Math.max(1, mx - base)) * 78).toFixed(0)}%` }} />
            <span>{fromHour}</span>
          </div>
        )
      })}
    </div>
  )
}

// ── Projection to 31 December ────────────────────────────────────────────────

export function Projection({ m }: { m: Model }) {
  const { t } = useLingui()
  const p = m.d.projection!
  const y = m.d.year
  const w = 600, h = 300
  const y0 = new Date(y, 0, 1, 12).getTime(), y1 = new Date(y, 11, 31, 12).getTime()
  const top = Math.max(1, p.total_seconds * 1.06)
  const x = (iso: string) => ((day(iso).getTime() - y0) / (y1 - y0)) * w
  const yy = (v: number) => h - (v / top) * h
  const cum = useMemo(() => {
    let s = 0
    return m.d.daily.map(([d, v]) => { s += v; return [d, s] as [string, number] })
  }, [m])
  const pts = cum.map(c => `${x(c[0]).toFixed(1)},${yy(c[1]).toFixed(1)}`).join(' ')
  const lastIso = p.last_day
  const lx = x(lastIso), ly = yy(m.d.totals.seconds), ex = w, ey = yy(p.total_seconds)
  const [scrub, setScrub] = useState<{ x: number; y: number } | null>(null)
  const ref = useRef<SVGSVGElement>(null)
  const hoursSoFar = num(hours(m.d.totals.seconds))
  const hoursAtYearEnd = num(hours(p.total_seconds))
  function move(e: MouseEvent<SVGSVGElement>) {
    const sv = ref.current
    const ctm = sv?.getScreenCTM()
    if (!sv || !ctm || !cum.length) return
    const pt = new DOMPoint(e.clientX, e.clientY).matrixTransform(ctm.inverse())
    const tt = y0 + Math.min(1, Math.max(0, pt.x / w)) * (y1 - y0)
    let c = cum[0]
    for (const k of cum) { if (day(k[0]).getTime() <= tt) c = k; else break }
    const when = dateLong(c[0])
    const hoursRead = hours(c[1])
    sv.dataset.tip = `${t`By ${when}`}|${plural(hoursRead, { one: '# hour read', other: '# hours read' })}`
    setScrub({ x: x(c[0]), y: yy(c[1]) })
  }
  return (
    <svg ref={ref} viewBox={`-10 -24 ${w + 70} ${h + 56}`} preserveAspectRatio="xMidYMid meet"
      onMouseMove={move} onMouseLeave={() => setScrub(null)} role="img" aria-label={t`Hours read through the year, and where the year lands`}>
      <polygon points={`0,${h} ${pts} ${lx.toFixed(1)},${h}`} fill="oklch(0.84 0.12 var(--hue) / .14)" />
      <line x1="0" y1={h} x2={w} y2={h} stroke="rgba(255,255,255,.18)" />
      <polyline className="line" pathLength={1} points={pts} fill="none" stroke="oklch(0.86 0.12 var(--hue))" strokeWidth="3.5" strokeLinejoin="round" strokeLinecap="round" />
      <g className="scrub" style={{ opacity: scrub ? undefined : 0 }}>
        <line x1={scrub?.x ?? 0} x2={scrub?.x ?? 0} y1="0" y2={h} stroke="rgba(255,255,255,.5)" />
        <circle cx={scrub?.x ?? 0} cy={scrub?.y ?? 0} r="5" fill="#fff" />
      </g>
      <line className="fut" x1={lx} y1={ly} x2={ex} y2={ey} stroke="#fff" strokeWidth="3" strokeDasharray="2 8" strokeLinecap="round" />
      <circle cx={lx} cy={ly} r="6" fill="oklch(0.86 0.12 var(--hue))" stroke="#111" strokeWidth="2" />
      <circle cx={ex} cy={ey} r="7" fill="#fff" />
      <text className="now" x={lx - 10} y={ly - 14} textAnchor="end" fontFamily="Onest" fontWeight="500" fontSize="13" fill="rgba(255,255,255,.8)">
        {t({ message: `${hoursSoFar} h so far`, comment: 'Label on the projection curve; h = hours' })}
      </text>
      <text className="end" x={ex + 12} y={ey + 5} fontFamily="Onest" fontWeight="800" fontSize="17" fill="#fff">
        {t({ message: `${hoursAtYearEnd} h`, comment: 'Projected hours at the end of the year; h = hours' })}
      </text>
      {Array.from({ length: 12 }, (_, i) => (
        <text key={i} className="mo" x={(i + 0.5) * w / 12} y={h + 22} textAnchor="middle" fontFamily="Onest" fontWeight="500" fontSize="11" fill="rgba(255,255,255,.45)">
          {monthShort(y, i)}
        </text>
      ))}
    </svg>
  )
}

// ── Days between the first and the last page ─────────────────────────────────

export function DaySquares({ total, read }: { total: number; read: number[] }) {
  const set = new Set(read)
  return <div className="days">{Array.from({ length: total }, (_, i) => <i key={i} className={set.has(i) ? 'r' : ''} />)}</div>
}
