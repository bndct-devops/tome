import { Fragment, useMemo, type ReactNode } from 'react'
import { useLingui } from '@lingui/react/macro'
import { plural } from '@lingui/core/macro'
import { formatDuration } from '@/lib/utils'
import type { Sitting } from './types'
import './picture.css'

/** One sitting as its chapter ends: a dot for each, in the order they were
 *  read. A ring is a chapter end; a filled dot is one the reader read on past
 *  after bedtime ("one more chapter"). The ends before bedtime and those after
 *  it stand in two groups, so a night can be counted at a glance. A line of
 *  text under the dots says how much of the sitting was deep reading and how
 *  many breaks it had.
 *
 *  `compact` is the small form for rows: the dots alone, on one line. */
export interface SittingPictureProps {
  sitting: Sitting
  compact?: boolean
  className?: string
}

const ms = (iso: string) => new Date(iso).getTime()
const clock = (t: number) => new Date(t).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })

interface End { at: number; title: string | null; more: boolean }

function useEnds(s: Sitting): { before: End[]; after: End[]; breaks: number } {
  return useMemo(() => {
    const ends = s.chapter_ends.map((c) => ({ at: ms(c.at), title: c.title, more: c.one_more }))
    const thr = s.threshold ? ms(s.threshold.at) : null
    // Without a bedtime near the sitting there is one group, and nothing in it is "after".
    const split = thr == null ? -1 : ends.findIndex((e) => e.at >= thr || e.more)
    const cut = split < 0 ? ends.length : split
    // A break is every run of break segments.
    const breaks = s.segments.filter((g, i) => g.state === 'break' && s.segments[i - 1]?.state !== 'break').length
    return { before: ends.slice(0, cut), after: ends.slice(cut), breaks }
  }, [s])
}

export function SittingPicture({ sitting, compact = false, className, panel = false }: SittingPictureProps & { /** PROTO */ panel?: boolean }) {
  const { t } = useLingui()
  const { before, after, breaks } = useEnds(sitting)
  const thr = sitting.threshold
  const thrClock = thr ? clock(ms(thr.at)) : ''
  const more = after.filter((e) => e.more).length

  const deepTime = formatDuration(sitting.deep_seconds)
  const allTime = formatDuration(sitting.seconds)
  const deep = t`Deep reading: ${deepTime} of ${allTime}`
  const tip = (e: End) => `${e.more ? t`One more chapter` : t`Chapter end`} · ${clock(e.at)}${e.title ? ` · ${e.title}` : ''}`
  const dots = (list: End[]) => list.map((e, i) => <i key={i} className={e.more ? 'sp-dot sp-more' : 'sp-dot'} title={compact ? undefined : tip(e)} />)

  if (compact) {
    return (
      <div className={`sp sp-compact ${className ?? ''}`} data-sitting-picture data-compact role="img" aria-label={deep}>
        {before.length > 0 && <span className="sp-run">{dots(before)}</span>}
        {after.length > 0 && <span className="sp-run">{dots(after)}</span>}
      </div>
    )
  }

  const afterLabel = thr?.kind === 'bedtime' ? t`After bedtime ${thrClock}` : t`After lights-out ${thrClock}`
  const facts: ReactNode[] = []
  if (more > 0) {
    facts.push(thr?.kind === 'bedtime'
      ? plural(more, { one: '# more chapter after bedtime', other: '# more chapters after bedtime' })
      : plural(more, { one: '# more chapter after lights-out', other: '# more chapters after lights-out' }))
  }
  facts.push(deep)
  facts.push(breaks === 0 ? t`no break` : plural(breaks, { one: '# break', other: '# breaks' }))

  /* PROTO: the dots and the facts side by side in one inset panel; the facts as small labelled values. */
  /* eslint-disable lingui/no-unlocalized-strings */
  if (panel) {
    const fact = (label: string, value: ReactNode) => (
      <div key={label} className="min-w-0">
        <div className="text-[13px] text-muted-foreground">{label}</div>
        <div className="mt-0.5 text-[15px] tabular-nums text-foreground">{value}</div>
      </div>
    )
    return (
      <div className={`sp flex flex-wrap items-start gap-x-12 gap-y-4 rounded-2xl bg-muted/50 px-5 py-4 ${className ?? ''}`} data-sitting-picture>
        {before.length + after.length > 0 && (
          <div className="sp-groups min-w-0 flex-1 basis-[280px]">
            {before.length > 0 && (
              <div className="sp-group">
                <div className="sp-label">{after.length > 0 ? 'Before' : 'Chapter ends'}</div>
                <div className="sp-run">{dots(before)}</div>
              </div>
            )}
            {before.length > 0 && after.length > 0 && <div className="sp-rule" aria-hidden="true" />}
            {after.length > 0 && (
              <div className="sp-group sp-group-after">
                <div className="sp-label">{afterLabel}</div>
                <div className="sp-run">{dots(after)}</div>
              </div>
            )}
          </div>
        )}
        <div className="flex shrink-0 gap-x-10">
          {more > 0 && fact('One more chapter', more)}
          {fact('Deep reading', <>{deepTime} <span className="text-muted-foreground">of {allTime}</span></>)}
          {fact('Breaks', breaks === 0 ? 'none' : breaks)}
        </div>
      </div>
    )
  }
  /* eslint-enable lingui/no-unlocalized-strings */

  return (
    <div className={`sp ${className ?? ''}`} data-sitting-picture>
      {before.length + after.length > 0 && (
        <div className="sp-groups">
          {before.length > 0 && (
            <div className="sp-group">
              <div className="sp-label">{after.length > 0 ? t`Before` : t`Chapter ends`}</div>
              <div className="sp-run">{dots(before)}</div>
            </div>
          )}
          {before.length > 0 && after.length > 0 && <div className="sp-rule" aria-hidden="true" />}
          {after.length > 0 && (
            <div className="sp-group sp-group-after">
              <div className="sp-label">{afterLabel}</div>
              <div className="sp-run">{dots(after)}</div>
            </div>
          )}
        </div>
      )}
      <p className="sp-facts">
        {facts.map((f, i) => <Fragment key={i}>{i > 0 && <span aria-hidden="true"> · </span>}{f}</Fragment>)}
      </p>
    </div>
  )
}
