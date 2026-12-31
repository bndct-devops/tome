// Story pages, second half: night, onemore, pace, fast, days, proj, favs, onestar, card.
import type { CSSProperties, ReactNode } from 'react'
import { Trans, Plural } from '@lingui/react/macro'
import { BookOpen, Star } from 'lucide-react'
import type { Model } from './model'
import { cardStrip, favourites, oneMoreCover, oneStar, COMEBACK_MIN_DAYS } from './model'
import type { YbOneStar, YbSpan } from './types'
import { Cover } from './Cover'
import { FAVS_SHOWN, ONESTAR_SHOWN } from './covers'
import { Count } from './Count'
import { Clock, DaySquares, Heat, PaceBars, Projection } from './charts'
import {
  bookName, clock, compact, dateLong, dateWeekday, dateYear, hm, hours, num, pct, secsPhrase,
} from './format'

const i = (n: number) => ({ '--i': n }) as CSSProperties

export function NightPage({ m }: { m: Model }) {
  const n = m.d.night!
  const title = bookName(m.book(n.book))
  const when = dateWeekday(n.end_at)
  const start = clock(n.start_at)
  const sittings = n.sittings
  // A night sitting can start at 19:00 and end before midnight, so this can be 0;
  // then the line is left out and the profile sentence stands alone.
  const pastMidnight = n.after_midnight
  const profile = m.d.dna?.archetype
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>Your latest night</Trans></div>
        <div className="big in" style={i(1)}>{clock(n.end_at)}</div>
        <div className="lead in" style={i(2)}>
          {title
            ? <Trans>{when}. You picked up <b>{title}</b> at {start} and kept going.</Trans>
            : <Trans>{when}. You started at {start} and kept going.</Trans>}
        </div>
        <div className="sub in" style={i(3)}>
          {pastMidnight > 0 && <><Trans><b>{pastMidnight}</b> of your <Plural value={sittings} one="# sitting" other="# sittings" /> ran past midnight.</Trans>{' '}</>}
          {profile && <Trans>Your reading profile: {profile}.</Trans>}
        </div>
      </div>
      <div className="vis in" style={i(3)}><Clock m={m} /></div>
    </>
  )
}

export function OneMorePage({ m }: { m: Model }) {
  const o = m.d.one_more!
  const count = o.count
  const rec = o.record
  const recordDate = rec ? dateLong(rec.date) : ''
  const recordUntil = rec?.until ?? ''
  const recordTitle = rec ? bookName(m.book(rec.book)) : ''
  const nights = o.nights
  const most = o.books[0]
  const cover = oneMoreCover(m.d)
  const deepShare = pct(o.deep.share ?? 0)
  const longest = o.deep.longest ? hm(o.deep.longest.seconds) : ''
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>One more chapter</Trans></div>
        <Trans comment="A big number, then the sentence it starts: 936 / times you reached the end of a chapter...">
          <div className="big in" style={i(1)}><Count value={count} /></div>
          <div className="lead in" style={i(2)}>times you reached the end of a chapter after <span className="nb">lights-out</span> and kept reading.</div>
        </Trans>
        {o.deep.seconds > 0 && (
          <div className="sub in" style={i(3)}>
            {longest
              ? <Trans><b>{deepShare}</b> of your reading this year was in unbroken stretches of 20 minutes or more; the longest ran <span className="nb">{longest}</span>.</Trans>
              : <Trans><b>{deepShare}</b> of your reading this year was in unbroken stretches of 20 minutes or more.</Trans>}
          </div>
        )}
      </div>
      <div className="vis in" style={i(3)}>
        {cover != null && <div className="tiltbox onemore-cv"><Cover m={m} id={cover} slot="big" style={{ width: '100%' }} /></div>}
        <div className="facts">
          {rec && (
            <div className="fact">
              <div><span><Trans>Your record in one night</Trans></span><small><Trans comment="The record night: its date, the clock time the reading ended, the book">{recordDate}, until {recordUntil}, {recordTitle}</Trans></small></div>
              <b>{num(rec.count)}</b>
            </div>
          )}
          <div className="fact">
            <div><span><Trans>Read on past the first one</Trans></span><small><Plural value={nights} one="on # night" other="on # nights" /></small></div>
            <b>{secsPhrase(o.past_seconds)}</b>
          </div>
          {most && (
            <div className="fact">
              <div><span><Trans>The book that did it most</Trans></span><small>{bookName(m.book(most.book))}</small></div>
              <b>{num(most.count)}</b>
            </div>
          )}
        </div>
      </div>
    </>
  )
}

export function PacePage({ m }: { m: Model }) {
  const p = m.d.pace!
  const dark = p.dark_wpm!, light = p.light_wpm!
  const faster = dark > light
  const diff = Math.round((Math.max(dark, light) / Math.min(dark, light) - 1) * 100)
  const darkWpm = Math.round(dark), daylightWpm = Math.round(light)
  // "It holds inside each series" only when every series with enough of both says the same.
  const within = p.within
  const holds = within.length > 0 && within.every(w => (w.dark_wpm > w.light_wpm) === faster)
  const ex = within[0]
  const seriesName = ex?.name ?? ''
  const seriesDarkWpm = num(Math.round(ex?.dark_wpm ?? 0)), seriesDaylightWpm = num(Math.round(ex?.light_wpm ?? 0))
  const fastest = p.series[0], slowest = p.series[p.series.length - 1]
  const fastestWpm = num(Math.round(fastest.wpm)), slowestWpm = num(Math.round(slowest.wpm))
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>How fast you read</Trans></div>
        {faster
          ? <Trans comment="A big percentage, then the line under it: 34% faster / after dark">
            <div className="big mid in" style={i(1)}><Count value={diff} format={n => pct(n / 100)} /><small>faster</small></div>
            <div className="unit in" style={i(2)}>after dark</div>
          </Trans>
          : <Trans comment="A big percentage, then the line under it: 34% faster / in daylight">
            <div className="big mid in" style={i(1)}><Count value={diff} format={n => pct(n / 100)} /><small>faster</small></div>
            <div className="unit in" style={i(2)}>in daylight</div>
          </Trans>}
        <div className="lead in" style={i(3)}>
          <Trans><b>{darkWpm}</b> words a minute after 21:00, <b>{daylightWpm}</b> in daylight.</Trans>
        </div>
        <div className="sub in" style={i(4)}>
          <Trans>Counted in words, from where each sitting started and ended in the book.</Trans>{' '}
          {holds && <Trans>It holds inside each series ({seriesName}: {seriesDarkWpm} against {seriesDaylightWpm}).</Trans>}
        </div>
      </div>
      <div className="vis in" style={i(3)}>
        <PaceBars m={m} />
        <div className="mcap"><Trans>Words a minute by the hour a sitting started. Hours with under three hours of reading are left out.</Trans></div>
        {p.series.length >= 2 && (
          <div className="facts">
            <div className="fact"><div><span><Trans>Fastest series</Trans></span><small>{fastest.name}</small></div><b><Trans>{fastestWpm} wpm</Trans></b></div>
            <div className="fact"><div><span><Trans>Slowest series</Trans></span><small>{slowest.name}</small></div><b><Trans>{slowestWpm} wpm</Trans></b></div>
          </div>
        )}
      </div>
    </>
  )
}

function SpanCard({ m, s, kind }: { m: Model; s: YbSpan; kind: 'fast' | 'long' }) {
  const b = m.book(s.book)
  const n = s.days < 10 ? num(s.days, 1) : num(Math.round(s.days))
  const dayCount = s.days < 10 ? Math.round(s.days * 10) / 10 : Math.round(s.days)
  const words = num(Math.round((s.words ?? b?.words ?? 0) / 1000))
  const time = hm(s.seconds)
  const from = dateLong(s.from), to = dateLong(s.to)
  return (
    <div className="dcard">
      <div className="top">
        <Cover m={m} id={s.book} slot="big" />
        <div>
          <div className="lab">{kind === 'fast' ? <Trans>Devoured</Trans> : <Trans>Longest haul</Trans>}</div>
          <div className="n">{n}<small><Plural value={dayCount} one="day" other="days" /></small></div>
        </div>
      </div>
      <div>
        <h3>{bookName(b)}</h3>
        <p>{(s.words ?? b?.words) ? <Trans>{words}k words, {time} of reading</Trans> : <Trans>{time} of reading</Trans>}</p>
      </div>
      <DaySquares total={s.total_days} read={s.read_days} />
      <p className="note">{kind === 'fast' ? <Trans>{from} to {to}</Trans> : <Trans>Started {from}, finished {to}</Trans>}</p>
    </div>
  )
}

export function FastPage({ m }: { m: Model }) {
  const f = m.d.spans!.fastest!, l = m.d.spans!.longest!
  const fastestDays = Math.max(1, Math.round(f.days)), longestDays = Math.max(1, Math.round(l.days))
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>Fastest and longest</Trans></div>
        <div className="unit in" style={{ ...i(1), fontSize: '4.4em' }}>
          <Trans>Your fastest book took <Plural value={fastestDays} one="a day" other="# days" />. Your longest took <Plural value={longestDays} one="a day" other="# days" />.</Trans>
        </div>
        <div className="sub in" style={i(2)}>
          <Trans>Each square is a day between the first and the last page. Filled squares are days you read it. Sittings under five minutes are ignored.</Trans>
        </div>
      </div>
      <div className="vis in" style={i(3)}>
        <div className="duel"><SpanCard m={m} s={f} kind="fast" /><SpanCard m={m} s={l} kind="long" /></div>
      </div>
    </>
  )
}

export function DaysPage({ m }: { m: Model }) {
  const d = m.d
  const tt = d.totals
  const s = d.streak
  const bd = d.best_day
  const all = m.missed === 0
  const total = m.daysCounted
  const countedFrom = tt.counted_from ? dateLong(tt.counted_from) : ''
  const longest = s?.longest_days ?? 0
  const longestStart = s?.longest_start ? dateLong(s.longest_start) : ''
  const runStart = s?.running_start ? dateYear(s.running_start) : ''
  const running = s?.running_days ?? 0
  const bestTitle = bd?.books[0] ? bookName(m.book(bd.books[0].book)) : ''
  const bestDate = bd ? dateLong(bd.date) : ''
  const daysRead = tt.days_read
  return (
    <>
      <div className="txt">
        <div className="kicker in">{all ? <Trans>Every day</Trans> : <Trans>Days with a book</Trans>}</div>
        <div className="big in" style={i(1)}><Count value={tt.days_read} /></div>
        <div className="unit in" style={i(2)}><Plural value={total} one="of # day" other="of # days" /></div>
        <div className="lead in" style={i(3)}>
          {all
            ? <Trans>You did <b>not miss a single day</b>.</Trans>
            : longest > 0 && <Trans>Your longest run was <b><Plural value={longest} one="# day" other="# days" /></b> in a row, starting {longestStart}.</Trans>}
        </div>
        {countedFrom && (
          <div className="sub in" style={i(4)}><Trans>Counted from {countedFrom}, your first day of reading in Tome.</Trans></div>
        )}
      </div>
      <div className="vis in" style={i(3)}>
        <Heat m={m} />
        <div className="facts">
          {all && s && running > 0
            ? <div className="fact"><div><span><Trans>Current streak</Trans></span><small><Trans>running since {runStart}</Trans></small></div><b><Plural value={running} one="# day" other="# days" /></b></div>
            : daysRead > 0 && <div className="fact"><div><span><Trans>On a day you read</Trans></span><small><Plural value={daysRead} one="average across # day" other="average across # days" /></small></div><b>{hm(tt.seconds / daysRead)}</b></div>}
          {bd && (
            <div className="fact">
              <div><span><Trans>Biggest day</Trans></span><small>{bestTitle ? <Trans>{bestDate}, {bestTitle}</Trans> : bestDate}</small></div>
              <b>{hm(bd.seconds)}</b>
            </div>
          )}
        </div>
      </div>
    </>
  )
}

export function ProjPage({ m }: { m: Model }) {
  const p = m.d.projection!
  const year = m.d.year
  const rate = hm(p.rate_seconds_per_day)
  const left = p.days_left
  const projectedHours = hours(p.total_seconds)
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>The year is not over</Trans></div>
        <Trans comment="A big number, then the sentence it starts: 1,240 hours / is where 2026 lands...">
          <div className="big in" style={i(1)}><Count value={projectedHours} /><small><Plural value={projectedHours} one="hour" other="hours" /></small></div>
          <div className="lead in" style={i(2)}>is where {year} lands if you keep your pace.</div>
        </Trans>
        <div className="sub in" style={i(3)}>
          <Trans>Based on your last 60 days: <b>{rate}</b> a day, with <Plural value={left} one="# day" other="# days" /> to go.</Trans>
        </div>
      </div>
      <div className="vis proj in" style={i(3)}><Projection m={m} /></div>
    </>
  )
}

export function FavsPage({ m }: { m: Model }) {
  const r = m.d.ratings!
  const ids = favourites(m.d).slice(0, FAVS_SHOWN)
  const rated = r.count
  const avg = num(r.average, 1)
  const fiveStarCount = r.five_star_count
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>Favourites</Trans></div>
        {r.five_star_count >= 3
          ? <>
            <div className="big mid in" style={i(1)}><Count value={fiveStarCount} /></div>
            <div className="unit in" style={i(2)}><Plural value={fiveStarCount} one="five-star book" other="five-star books" /></div>
          </>
          : <div className="unit head in" style={i(1)}><Trans>Your top rated</Trans></div>}
        <div className="sub in" style={i(3)}><Trans>You rated <Plural value={rated} one="# book" other="# books" /> this year, {avg} on average.</Trans></div>
      </div>
      <div className="vis in" style={i(3)}>
        <div className="favs">{ids.map(id => <Cover key={id} m={m} id={id} slot="big" />)}</div>
      </div>
    </>
  )
}

/** The one dry line under a one-star book, from what Tome knows of the reading. */
function OneStarLine({ o }: { o: YbOneStar }) {
  const time = secsPhrase(o.seconds)
  if (o.seconds < 60) return <Trans>One star, and nothing more to say.</Trans>
  if (o.finished) return <Trans>One star. You read all {time} of it anyway.</Trans>
  if (o.marked) return <Trans>One star, after {time} of reading.</Trans>
  return <Trans>One star. You stopped after {time}.</Trans>
}

export function OneStarPage({ m }: { m: Model }) {
  const ones = oneStar(m.d)
  const lead = ones[0]
  const rest = ones.slice(1, ONESTAR_SHOWN)
  const total = Math.max(m.d.one_star?.count ?? ones.length, ones.length)
  const more = total - 1 - rest.length
  const otherCount = total - 1
  return (
    <>
      <div className="txt">
        <div className="kicker in"><Trans>Not for you</Trans></div>
        <div className="unit head in" style={i(1)}>{bookName(m.book(lead.book))}</div>
        <div className="lead onestar-line in" style={i(2)}>
          <Star className="star" aria-hidden />
          <span><OneStarLine o={lead} /></span>
        </div>
        {otherCount > 0 && (
          <div className="sub in" style={i(3)}>
            <Plural value={otherCount} one="One more book got one star from you this year." other="# more books got one star from you this year." />
          </div>
        )}
      </div>
      <div className="vis in" style={i(3)}>
        <div className="onestar">
          <div className="tiltbox lead-cv"><Cover m={m} id={lead.book} slot="big" style={{ width: '100%' }} /></div>
          {rest.length > 0 && (
            <div className="also">
              {rest.map(o => <Cover key={o.book} m={m} id={o.book} slot="strip" />)}
              {more > 0 && <span className="more"><Trans>and {more} more</Trans></span>}
            </div>
          )}
        </div>
      </div>
    </>
  )
}

export function CardPage({ m }: { m: Model }) {
  const d = m.d
  const tt = d.totals
  const year = d.year
  const lines: ReactNode[] = []
  if (m.erasQualify) { const n = m.mainSeriesCount; lines.push(<Trans><b><Plural value={n} one="# series" other="# series" /></b>, one at a time</Trans>) }
  if (m.gapsQualify) { const quickCount = d.gaps!.under_5_min, handoverCount = d.gaps!.count; lines.push(<Trans>Next volume within 5 minutes, <b>{quickCount} of {handoverCount}</b> times</Trans>) }
  if (d.comeback && d.comeback.days >= COMEBACK_MIN_DAYS) {
    const n = d.comeback.days
    const title = m.book(d.comeback.book)?.title
    lines.push(title
      ? <Trans>Back after <b><Plural value={n} one="# day" other="# days" /></b> with {title}</Trans>
      : <Trans>Back after <b><Plural value={n} one="# day" other="# days" /></b></Trans>)
  }
  if (d.night) { const endTime = clock(d.night.end_at); lines.push(<Trans>Latest night: <b>{endTime}</b></Trans>) }
  if (m.reading && m.missed !== 0 && d.streak?.longest_days) { const n = d.streak.longest_days; lines.push(<Trans>Longest run: <b><Plural value={n} one="# day" other="# days" /></b></Trans>) }
  const strip = cardStrip(m)
  const count = d.finished?.count ?? 0
  // No book read yet: the books started instead (never a zero), or nothing.
  const started = tt.books_started ?? 0
  const throughDate = d.range.to ? dateLong(d.range.to) : ''
  const hoursRead = hours(tt.seconds)
  const ratedCount = d.ratings?.count ?? 0
  const daysCell = m.missed === 0 ? `${num(tt.days_read)}/${num(m.daysCounted)}` : num(tt.days_read)
  return (
    <>
      <div className="txt"><div className="kicker in"><Trans>That was your year</Trans></div></div>
      <div className="vis in" style={i(1)}>
        <div className="card">
          <div>
            <h2><Trans>My <span>{year}</span><br />in books</Trans></h2>
            {d.dna?.archetype && <div className="arch">{d.dna.archetype}</div>}
            {lines.length > 0 && <ol>{lines.map((l, k) => <li key={k}>{l}</li>)}</ol>}
          </div>
          <div className="quad">
            {m.reading && <div><b><Count value={hoursRead} /></b><span><Plural value={hoursRead} one="hour read" other="hours read" /></span></div>}
            {count > 0
              ? <div><b><Count value={count} /></b><span><Plural value={count} one="book read" other="books read" /></span></div>
              : started > 0 && <div><b><Count value={started} /></b><span><Plural value={started} one="book started" other="books started" /></span></div>}
            {m.reading && <div><b>{daysCell}</b><span><Trans>days with a book</Trans></span></div>}
            {tt.words > 0 && <div><b>{compact(tt.words)}</b><span><Trans>words</Trans></span></div>}
            {!m.reading && d.ratings && <div><b>{num(ratedCount)}</b><span><Plural value={ratedCount} one="book rated" other="books rated" /></span></div>}
          </div>
          {strip.length > 0 && <div className="strip">{strip.map(id => <Cover key={id} m={m} id={id} slot="strip" />)}</div>}
          <footer>
            <span>{d.range.is_current ? <Trans>Through {throughDate}</Trans> : <Trans>The whole of {year}</Trans>}</span>
            <b><BookOpen aria-hidden />Tome</b>
          </footer>
        </div>
      </div>
    </>
  )
}
