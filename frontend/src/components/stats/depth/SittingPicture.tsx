import { useMemo, type ReactNode } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { Unfold } from '@/components/motion'
import { cn, formatDuration } from '@/lib/utils'
import { ROW_PANEL } from './panel'
import type { Sitting } from './types'
import './picture.css'

/** One sitting as its chapter ends: a dot for each, in the order they were
 *  read. A ring is a chapter end; a filled dot is one the reader read on past
 *  after bedtime ("one more chapter"). The ends before bedtime and those after
 *  it stand in two groups, so a night can be counted at a glance. Beside the
 *  dots (under them where it is narrow): how many more chapters it was, how much
 *  of the sitting was deep reading and how many breaks it had.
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

export function SittingPicture({ sitting, compact = false, className }: SittingPictureProps) {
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
      <div className={cn('sp sp-compact', className)} data-sitting-picture data-compact role="img" aria-label={deep}>
        {before.length > 0 && <span className="sp-run">{dots(before)}</span>}
        {after.length > 0 && <span className="sp-run">{dots(after)}</span>}
      </div>
    )
  }

  const afterLabel = thr?.kind === 'bedtime' ? t`After bedtime ${thrClock}` : t`After lights-out ${thrClock}`
  const fact = (label: string, value: ReactNode) => (
    <div className="min-w-0">
      <div className="text-[13px] text-muted-foreground">{label}</div>
      <div className="mt-0.5 text-[15px] tabular-nums text-foreground">{value}</div>
    </div>
  )
  return (
    <div className={cn('sp flex flex-wrap items-start gap-x-12 gap-y-4', className)} data-sitting-picture>
      {before.length + after.length > 0 && (
        <div className="sp-groups min-w-0 flex-1 basis-[280px]">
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
      <div className="flex min-w-0 flex-wrap gap-x-[clamp(1rem,5cqw,2.5rem)] gap-y-3">
        {more > 0 && fact(t`One more chapter`, more)}
        {fact(t`Deep reading`, <Trans>{deepTime} <span className="text-muted-foreground">of {allTime}</span></Trans>)}
        {fact(t`Breaks`, breaks === 0 ? t({ message: 'none', context: 'breaks' }) : breaks)}
      </div>
    </div>
  )
}

/** The opened picture under a session row, in its inset panel. */
export function SittingPanel({ sitting, open }: { sitting: Sitting; open: boolean }) {
  return (
    <Unfold open={open}>
      <div className="pb-3"><div className={ROW_PANEL}><SittingPicture sitting={sitting} /></div></div>
    </Unfold>
  )
}
