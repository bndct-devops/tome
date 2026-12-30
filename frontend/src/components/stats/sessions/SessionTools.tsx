// The trim and delete buttons of a session row and the trim panel under it,
// shared by the session log and the Sessions tab.
import { Trans } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'
import { Trash2, Scissors, Minus, Plus } from 'lucide-react'
import { cn, formatDuration } from '@/lib/utils'
import { InfoHint } from '@/components/InfoHint'
import { Input, Pill, PRESS } from '@/components/page'
import { Unfold } from '@/components/motion'
import type { SessionEntry } from '@/components/stats/shared'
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

/** The new-duration form under a row whose scissors are open: unfolds in place, folds away on Cancel or Trim. */
export function TrimPanel({ s, a, className, proto = false }: { s: SessionEntry; a: SessionActions; className?: string; /** PROTO */ proto?: boolean }) {
  /* PROTO: a stepper in the same inset panel as the opened row. */
  /* eslint-disable lingui/no-unlocalized-strings */
  if (proto) {
    const n = Math.max(1, Number(a.trimMinutes) || 1)
    const round = 'grid h-7 w-7 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-muted hover:text-foreground'
    return (
      <Unfold open={a.trimId === s.id}>
        <div className={cn('mb-3 flex flex-wrap items-center gap-x-4 gap-y-3 rounded-2xl bg-muted/50 px-5 py-3.5 text-[14px]', className)}>
          <span className="inline-flex items-center gap-1.5 font-medium text-foreground">Shorten to
            <InfoHint text="Trimming only shortens this session's length and end time. Page turns, progress and every other session stay untouched." />
          </span>
          <span className="inline-flex h-9 items-center rounded-full bg-background px-1">
            <button type="button" aria-label="One minute less" className={round} onClick={() => a.setTrimMinutes(String(Math.max(1, n - 1)))}><Minus className="h-3.5 w-3.5" /></button>
            <input value={a.trimMinutes} onChange={(e) => a.setTrimMinutes(e.target.value.replace(/[^0-9]/g, ''))} inputMode="numeric" aria-label="New duration in minutes"
              className="w-9 bg-transparent text-center text-[15px] font-semibold tabular-nums text-foreground outline-none" />
            <span className="pr-1.5 text-muted-foreground">min</span>
            <button type="button" aria-label="One minute more" className={round} onClick={() => a.setTrimMinutes(String(n + 1))}><Plus className="h-3.5 w-3.5" /></button>
          </span>
          {s.suggested_seconds != null && (
            <button type="button" onClick={() => a.setTrimMinutes(String(Math.max(1, Math.round(s.suggested_seconds! / 60))))}
              className="inline-flex h-8 items-center rounded-full bg-background px-3 text-[13.5px] font-medium text-foreground transition-colors hover:bg-background/70" title="Your page turns at your usual reading pace">
              Suggested {formatDuration(s.suggested_seconds)}
            </button>
          )}
          <div className="ml-auto flex gap-1.5">
            <Pill variant="quiet" onClick={a.closeTrim}>Cancel</Pill>
            <Pill variant="primary" onClick={() => a.applyTrim(s)} disabled={a.trimBusy}>Trim</Pill>
          </div>
        </div>
      </Unfold>
    )
  }
  /* eslint-enable lingui/no-unlocalized-strings */
  return (
    <Unfold open={a.trimId === s.id}>
    <div className={cn('flex flex-wrap items-center gap-2 pb-3 text-[14px]', className)}>
      <span className="text-muted-foreground"><Trans>New duration</Trans></span>
      <InfoHint text={t`Trimming only shortens this session's length and end time. Page turns, progress and every other session stay untouched, and the previous duration is kept in the audit log. The suggestion re-prices this session's page turns at your usual reading pace.`} />
      <Input
        type="number"
        min={1}
        value={a.trimMinutes}
        onChange={(e) => a.setTrimMinutes(e.target.value)}
        aria-label={t`New duration in minutes`}
        className="w-20 text-right tabular-nums"
      />
      <span className="text-muted-foreground"><Trans>min</Trans></span>
      {s.suggested_seconds != null && (
        <button
          type="button"
          onClick={() => a.setTrimMinutes(String(Math.max(1, Math.round(s.suggested_seconds! / 60))))}
          className="text-[13px] text-primary transition-colors hover:underline underline-offset-4"
          title={t`Your page turns at your usual reading pace`}
        >
          {(() => { const d = formatDuration(s.suggested_seconds); return t`Suggested: ${d}` })()}
        </button>
      )}
      <div className="ml-auto flex gap-1.5">
        <Pill variant="quiet" onClick={a.closeTrim}><Trans>Cancel</Trans></Pill>
        <Pill variant="primary" onClick={() => a.applyTrim(s)} disabled={a.trimBusy}>
          <Trans>Trim</Trans>
        </Pill>
      </div>
    </div>
    </Unfold>
  )
}
