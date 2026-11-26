// Story pages, first half: open, books, eras / gantt, gaps, binge, comeback.
// Each renders its `.txt` and `.vis` blocks inside the page grid.
import type { CSSProperties } from 'react'
import { Trans, Plural, useLingui } from '@lingui/react/macro'
import type { Model } from './model'
import { WALL_MIN } from './model'
import { Cover } from './Cover'
import { Count } from './Count'
import { Eras, Gantt, Heat, MonthBars, Tiles } from './charts'
import { compactLong, dateLong, hours, idx, list, monthLong, num, pct, secsPhrase, dateShort } from './format'

const i = (n: number) => ({ '--i': n }) as CSSProperties

export function OpenPage({ m }: { m: Model }) {
  const d = m.d
  const tt = d.totals
  const hoursRead = hours(tt.seconds)
  const share = pct(Math.max(0.01, tt.share_of_year))
  const fullDays = tt.full_days
  const extraHours = tt.rest_hours
  const sittings = tt.sittings
  const soFar = tt.share_basis === 'so_far'
  const count = d.finished?.count ?? 0
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>Your reading year</Trans></div>
        <div className="big in" style={i(1)}>{d.year}</div>
        {m.reading ? (
          <>
            <div className="lead in" style={i(2)}>
              <Trans>You spent <b><Plural value={hoursRead} one="# hour" other="# hours" /></b> inside a book.</Trans>
            </div>
            <div className="sub in" style={i(3)}>
              {fullDays > 0
                ? (soFar
                  ? <Trans>That is <Plural value={fullDays} one="# full day" other="# full days" /> and <Plural value={extraHours} one="# hour" other="# hours" />, about {share} of the year so far, across <Plural value={sittings} one="# sitting" other="# sittings" />.</Trans>
                  : <Trans>That is <Plural value={fullDays} one="# full day" other="# full days" /> and <Plural value={extraHours} one="# hour" other="# hours" />, about {share} of the year, across <Plural value={sittings} one="# sitting" other="# sittings" />.</Trans>)
                : (soFar
                  ? <Trans>That is about {share} of the year so far, across <Plural value={sittings} one="# sitting" other="# sittings" />.</Trans>
                  : <Trans>That is about {share} of the year, across <Plural value={sittings} one="# sitting" other="# sittings" />.</Trans>)}
            </div>
          </>
        ) : (
          <>
            <div className="lead in" style={i(2)}>
              <Trans>You finished <b><Plural value={count} one="# book" other="# books" /></b> this year.</Trans>
            </div>
            <div className="sub in" style={i(3)}>
              <Trans>Tome has no reading time for this year, only the books you marked as read.</Trans>
            </div>
          </>
        )}
      </div>
      <div className="vis in" style={i(2)}>
        <div className="fan">
          {m.fan.map((id, k) => (
            <Cover key={id} m={m} id={id} className={m.fan.length === 3 ? `f${k}` : m.fan.length === 2 ? `f${k === 0 ? 0 : 2}` : 'f2'} />
          ))}
        </div>
      </div>
    </>
  )
}

export function BooksPage({ m }: { m: Model }) {
  const d = m.d
  const f = d.finished!
  const count = f.count
  const words = compactLong(d.totals.words)
  const never = f.never_marked
  const noReading = f.marked_no_reading
  const shortOf = f.marked_not_counted
  const lastMonth = d.range.is_current && d.range.to ? +d.range.to.slice(5, 7) : 12
  const months = f.by_month.slice(0, lastMonth)
  const top = Math.max(...months)
  const topMonth = monthLong(d.year, months.indexOf(top))
  const topMonthCount = top
  const wall = count >= WALL_MIN && m.frv.length > 0
  const wallIds = wall ? Array.from({ length: Math.min(90, 3 * m.frv.length) }, (_, k) => m.frv[k % m.frv.length].book) : []
  return (
    <>
      <div className="txt">
        <div className="kicker in">{m.reading ? <Trans>Read to the last page</Trans> : <Trans>Marked as read</Trans>}</div>
        <div className="big in" style={i(1)}><Count value={count} /></div>
        <div className="unit in" style={i(2)}><Plural value={count} one="book" other="books" /></div>
        <div className="sub in" style={i(3)}>
          {d.totals.words > 0 && <><Trans><b>{words}</b> words on the way.</Trans>{' '}</>}
          {never > 0 && <><Plural value={never}
            one="# of them you never marked as read; Tome counted it from your reading."
            other="# of them you never marked as read; Tome counted them from your reading." />{' '}</>}
          {noReading > 0 && <><Plural value={noReading}
            one="# more is marked read with no reading this year, so it is not counted here."
            other="# more are marked read with no reading this year, so they are not counted here." />{' '}</>}
          {shortOf > 0 && <><Plural value={shortOf}
            one="# more is marked read with too little reading this year to count as read to the end."
            other="# more are marked read with too little reading this year to count as read to the end." />{' '}</>}
          {!m.reading && <Trans>Counted from the books you marked as read.</Trans>}
        </div>
        {top > 0 && (
          <>
            <MonthBars m={m} months={months} />
            <div className="mcap in" style={i(4)}><Trans>Books finished per month. Most in {topMonth}: {topMonthCount}.</Trans></div>
          </>
        )}
      </div>
      {wall ? (
        <div className="wallbox in" style={i(2)}>
          <div className="wall">{wallIds.map((id, k) => <Cover key={k} m={m} id={id} />)}</div>
        </div>
      ) : (
        <div className="vis in" style={i(2)}>
          <div className="shelf">{m.frv.map(b => <Cover key={b.book} m={m} id={b.book} />)}</div>
        </div>
      )}
    </>
  )
}

export function ErasPage({ m }: { m: Model }) {
  const { t } = useLingui()
  const n = m.mainSeriesCount
  const share = pct(m.d.eras!.mean_share)
  const tiny = m.tinyEras
  const detourCount = tiny.length
  const detours = list(tiny.map(e => {
    const seriesName = e.name ?? ''
    const startDate = dateShort(e.from)
    return t({ message: `${seriesName} (${startDate})`, comment: 'A short detour in the eras page: series name and the date it started' })
  }))
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>The shape of your year</Trans></div>
        <div className="unit head in" style={i(1)}>
          <Plural value={n} _3="Three series. One at a time." _4="Four series. One at a time." _5="Five series. One at a time."
            _6="Six series. One at a time." _7="Seven series. One at a time." _8="Eight series. One at a time."
            _9="Nine series. One at a time." _10="Ten series. One at a time." one="# series. One at a time." other="# series. One at a time." />
        </div>
        <div className="sub wide in" style={i(2)}>
          <Trans>In an average week, <b>{share}</b> of your reading was a single series. You finished one world and moved into the next.</Trans>
        </div>
      </div>
      <div className="vis in" style={i(3)}>
        <Eras m={m} />
        {/* With anything private, every grey bar is just "Other reading": naming the
            visible detours would point at the one bar that is not one of them. */}
        {m.hasOtherEra
          ? <div className="detour"><i /><Trans>Other reading</Trans></div>
          : tiny.length > 0 && <div className="detour"><i />{tiny.every(e => e.weeks === 1)
            ? <Plural value={detourCount} one={`A one-week detour: ${detours}`} other={`One-week detours: ${detours}`} />
            : <Plural value={detourCount} one={`A short detour: ${detours}`} other={`Short detours: ${detours}`} />}</div>}
      </div>
    </>
  )
}

export function GanttPage({ m }: { m: Model }) {
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>The shape of your year</Trans></div>
        <div className="unit head in" style={i(1)}><Trans>Your year, book by book.</Trans></div>
        <div className="sub wide in" style={i(2)}>
          <Trans>Each bar runs from the first sitting to the last. Where the bars stop, so did you.</Trans>
        </div>
      </div>
      <div className="vis in" style={i(3)}><Gantt m={m} /></div>
    </>
  )
}

export function GapsPage({ m }: { m: Model }) {
  const g = m.d.gaps!
  const total = g.count
  const typical = secsPhrase(g.median_seconds)
  const longest = secsPhrase(g.longest_seconds)
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>No bookmark needed</Trans></div>
        <Trans comment="A big number, then the sentence it starts: 36 of 50 / times, you opened the next volume...">
          <div className="big in" style={i(1)}><Count value={g.under_5_min} /><small>of {total}</small></div>
          <div className="lead in" style={i(2)}>times, you opened the next volume <b>within five minutes</b> of the last page of the one before, and kept reading.</div>
        </Trans>
        <div className="sub in" style={i(3)}>
          <Trans>The typical gap was {typical}. The longest you ever waited was {longest}.</Trans>
        </div>
      </div>
      <div className="vis in" style={i(3)}>
        <Tiles m={m} />
        <div className="legend">
          <span><i /><Trans>next volume within 5 minutes</Trans></span>
          <span><i className="no" /><Trans>took a break first</Trans></span>
        </div>
        <div className="facts">
          {m.picks.map(p => {
            const series = p.series ?? ''
            const fromVolume = p.from_index != null ? idx(p.from_index) : ''
            const toVolume = p.to_index != null ? idx(p.to_index) : ''
            const when = dateLong(p.at)
            const time = p.at.slice(11, 16)
            const more = Math.round(p.then_seconds / 60)
            return (
              <div className="fact" key={p.at}>
                <div>
                  <span><Trans comment="A series and two of its volume numbers: Series 3 to 4">{series} {fromVolume} to {toVolume}</Trans></span>
                  <small><Trans>{when} at {time}, then <Plural value={more} one="# more minute" other="# more minutes" /> of reading</Trans></small>
                </div>
                <b>{secsPhrase(p.seconds)}</b>
              </div>
            )
          })}
        </div>
      </div>
    </>
  )
}

export const BINGE_ROWS = 6

export function BingePage({ m }: { m: Model }) {
  const b = m.bbig!
  const series = b.series
  const daysPerVolume = Math.round(b.days_per_volume * 10) / 10
  const volumeCount = b.volumes, dayCount = b.days
  const from = dateLong(b.from)
  const to = dateLong(b.to)
  const hoursRead = hours(b.seconds)
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>Your biggest binge</Trans></div>
        <div className="big mid in" style={i(1)}><Count value={volumeCount} /><small><Plural value={volumeCount} one="volume" other="volumes" /></small></div>
        <div className="unit in" style={i(2)}><Plural value={dayCount} one="in # day" other="in # days" /></div>
        <div className="lead in" style={i(3)}><Trans><b>{series}</b>, <Plural value={daysPerVolume} one="one volume a day" other="one volume every # days" />.</Trans></div>
        <div className="sub in" style={i(4)}><Trans>{from} to {to}, <Plural value={hoursRead} one="# hour" other="# hours" /> of reading.</Trans></div>
      </div>
      <div className="vis in" style={i(3)}>
        {(m.d.binges ?? []).slice(0, BINGE_ROWS).map((x, k) => {
          const everyDays = num(x.days_per_volume, 1)
          const volumeCount = x.volumes, dayCount = x.days
          return (
            <div className="binge" key={k}>
              <b>{x.series}</b>
              <div className="strip">{x.books.slice(0, 12).map(id => <Cover key={id} m={m} id={id} />)}</div>
              <span><Trans comment="A binge row: 6 volumes in 9 days, one every 1.5 (days)"><em><Plural value={volumeCount} one="# volume" other="# volumes" /></em> in <Plural value={dayCount} one="# day" other="# days" />, one every {everyDays}</Trans></span>
            </div>
          )
        })}
      </div>
    </>
  )
}

export function ComebackPage({ m }: { m: Model }) {
  const c = m.d.comeback!
  const title = m.book(c.book)?.title ?? ''
  const when = dateLong(c.to)
  const since = hours(c.seconds_since)
  const daysWithout = c.days
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>The way back</Trans></div>
        <Trans comment="A big number, then the line under it: 23 days / without a book">
          <div className="big mid in" style={i(1)}><Count value={daysWithout} /><small><Plural value={daysWithout} one="day" other="days" /></small></div>
          <div className="unit in" style={i(2)}>without a book</div>
        </Trans>
        <div className="lead in" style={i(3)}>
          {title ? <Trans>Then <b>{title}</b> got you reading again on {when}.</Trans> : <Trans>Then you were reading again on {when}.</Trans>}
        </div>
        <div className="sub in" style={i(4)}><Trans>You have read <Plural value={since} one="# hour" other="# hours" /> since.</Trans></div>
      </div>
      <div className="vis in" style={i(3)}>
        {c.book != null && (
          <div style={{ display: 'flex', gap: '3em', alignItems: 'center', justifyContent: 'center' }}>
            <div className="tiltbox" style={{ width: '17em' }}><Cover m={m} id={c.book} style={{ width: '100%' }} /></div>
          </div>
        )}
        <div style={{ marginTop: c.book != null ? '3em' : 0 }}><Heat m={m} /></div>
      </div>
    </>
  )
}
