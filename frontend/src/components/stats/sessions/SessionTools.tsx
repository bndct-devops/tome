// The trim and delete buttons of a session row and the trim panel under it,
// shared by the session log and the Sessions tab.
import { Trans } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'
import { Trash2, Scissors, Minus, Plus } from 'lucide-react'
import { cn, formatDuration } from '@/lib/utils'
import { InfoHint } from '@/components/InfoHint'
import { Pill, PRESS } from '@/components/page'
import { Unfold } from '@/components/motion'
import type { SessionEntry } from '@/components/stats/shared'
import { ROW_PANEL } from '@/components/stats/depth/panel'
import type { SessionActions } from './actions'

/**
 * Scissors (live sessions only) and the bin. With `keepSlot`, an imported row
 * keeps an empty space where the scissors would be, so the bins line up.
 */
// eslint-disable-next-line lingui/no-unlocalized-strings -- default size classes
export function SessionTools({ s, a, keepSlot = false, className, buttonClass = 'h-8 w-8' }: { s: SessionEntry; a: SessionActions; keepSlot?: boolean; className?: string; buttonClass?: string }) {
  return (
    <>
      {s.kind !== 'imported' ? (
        <button
          type="button"
          onClick={() => a.toggleTrim(s)}
          aria-expanded={a.trimId === s.id}
          className={cn('touch-feedback grid place-items-center rounded-full text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground', PRESS, buttonClass, className)}
          title={t`Trim session`}
          aria-label={t`Trim session`}
        >
          <Scissors className="h-3.5 w-3.5" />
        </button>
      ) : keepSlot ? (
        <span className={cn('block', buttonClass)} aria-hidden="true" />
      ) : null}
      <button
        type="button"
        onClick={() => a.remove(s)}
        disabled={a.deleting.has(s.id)}
        className={cn('touch-feedback grid place-items-center rounded-full text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive disabled:opacity-40', PRESS, buttonClass, className)}
        title={s.kind === 'imported' ? t`Delete this imported sitting` : t`Delete session`}
        aria-label={s.kind === 'imported' ? t`Delete this imported sitting` : t`Delete session`}
      >
        <Trash2 className="h-3.5 w-3.5" />
      </button>
    </>
  )
}

/** The trim under a row whose scissors are open: a stepper in the row's inset panel,
 *  in the place of its opened picture. Unfolds, and folds away on Cancel or Trim. */
export function TrimPanel({ s, a }: { s: SessionEntry; a: SessionActions }) {
  const n = Number(a.trimMinutes) || 0
  // The longest it can be in whole minutes: a trim only shortens (the server refuses the rest).
  const most = s.duration_seconds != null ? Math.max(1, Math.floor(s.duration_seconds / 60)) : Infinity
  const fits = n >= 1 && (s.duration_seconds == null || n * 60 < s.duration_seconds)
  const set = (to: number) => a.setTrimMinutes(String(Math.min(most, Math.max(1, to))))
  const round = cn('grid h-7 w-7 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-40')
  const suggested = s.suggested_seconds != null ? formatDuration(s.suggested_seconds) : null
  return (
    <Unfold open={a.trimId === s.id}>
      <div className="pb-3" data-trim>
        <div className={cn(ROW_PANEL, 'flex flex-wrap items-center gap-x-4 gap-y-3 py-3.5 text-[14px]')}>
          <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
            <Trans>Shorten to</Trans>
            <InfoHint text={t`Trimming only shortens this session's length and end time. Page turns, progress and every other session stay untouched, and the previous duration is kept in the audit log. The suggestion re-prices this session's page turns at your usual reading pace.`} />
          </span>
          <span className="inline-flex h-9 items-center rounded-full bg-background px-1">
            <button type="button" aria-label={t`One minute less`} className={round} disabled={n <= 1} onClick={() => set(n - 1)}><Minus className="h-3.5 w-3.5" /></button>
            <input
              value={a.trimMinutes}
              onChange={(e) => a.setTrimMinutes(e.target.value.replace(/[^0-9]/g, '').slice(0, 4))}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && fits && !a.trimBusy) a.applyTrim(s)
                else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') { e.preventDefault(); set(n + (e.key === 'ArrowUp' ? 1 : -1)) }
              }}
              inputMode="numeric"
              aria-label={t`New duration in minutes`}
              className="w-10 rounded-sm bg-transparent text-center text-[15px] font-semibold tabular-nums text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
            />
            <span className="px-1.5 text-muted-foreground"><Trans>min</Trans></span>
            <button type="button" aria-label={t`One minute more`} className={round} disabled={n >= most} onClick={() => set(n + 1)}><Plus className="h-3.5 w-3.5" /></button>
          </span>
          {suggested != null && (
            <button
              type="button"
              onClick={() => set(Math.floor(s.suggested_seconds! / 60))}
              className="inline-flex h-8 items-center rounded-full bg-background px-3 text-[13.5px] font-medium text-foreground transition-colors hover:bg-background/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              title={t`Your page turns at your usual reading pace`}
            >
              <Trans>Suggested {suggested}</Trans>
            </button>
          )}
          <div className="ml-auto flex gap-1.5">
            <Pill variant="quiet" onClick={a.closeTrim}><Trans>Cancel</Trans></Pill>
            <Pill variant="primary" onClick={() => a.applyTrim(s)} disabled={a.trimBusy || !fits}><Trans>Trim</Trans></Pill>
          </div>
        </div>
      </div>
    </Unfold>
  )
}
