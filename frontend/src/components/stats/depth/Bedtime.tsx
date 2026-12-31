// The bedtime under "One more chapter": a track from 20:00 to 04:00 to set it on,
// with the reader's newest nights marked where their reading ended, so the time
// is chosen next to what it is measured against. A change is saved as it is made.
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Moon } from 'lucide-react'
import { Plural, Trans } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'
import { useToast } from '@/contexts/ToastContext'
import { PRESS } from '@/components/page'
import { TRACK_SPAN, TRACK_STEP, nightsPast, trackAt, trackSnap, trackTime } from './model'
import type { RecentNight } from './types'
import { tipAttrs } from '@/components/stats/kit/tip'

const FALLBACK = '23:30'
const SAVE_AFTER_MS = 500
const HOURS = ['20:00', '22:00', '00:00', '02:00', '04:00']
const pct = (at: number) => `${(at / TRACK_SPAN) * 100}%`

// The box both the control and its placeholder fill, so nothing moves when the answer lands.
const bedtimeBox = (desktop: boolean) => cn('mt-2 flex flex-wrap items-start gap-x-4 gap-y-1 text-[14px] text-muted-foreground', desktop ? 'min-h-[64px]' : 'min-h-[108px]')
const nightLabel = (iso: string) => new Date(iso + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })

/** What stands in for the control until the answer is there. */
export function BedtimePlaceholder({ desktop, children }: { desktop: boolean; children: ReactNode }) {
  return <div className={bedtimeBox(desktop)}><span className={desktop ? 'flex h-[50px] items-center' : 'flex h-10 items-center'}>{children}</span></div>
}

export function Bedtime({ bedtime, usual, nights, desktop, onSaved }: { bedtime: string | null; usual: string | null; nights: RecentNight[]; desktop: boolean; onSaved: (bedtime: string | null) => void }) {
  const { toast } = useToast()
  // What the hand set and the server has not answered yet; without one, the server's value shows.
  const [draft, setDraft] = useState<{ value: string | null } | null>(null)
  const value = draft ? draft.value : bedtime
  const waiting = useRef<{ timer: number; next: string | null } | null>(null)
  const asked = useRef(0)

  const send = useCallback((next: string | null) => {
    const mine = ++asked.current
    api.put<{ bedtime: string | null }>(`/reading/bedtime?tz_offset=${new Date().getTimezoneOffset()}`, { bedtime: next })
      .then((r) => {
        if (mine !== asked.current) return
        onSaved(r.bedtime)
        if (!waiting.current) setDraft(null)
      })
      .catch(() => {
        if (mine !== asked.current) return
        if (!waiting.current) setDraft(null)
        toast.error(t`Could not save the bedtime`)
      })
  }, [onSaved, toast])

  const flush = useCallback(() => {
    const w = waiting.current
    if (!w) return
    window.clearTimeout(w.timer)
    waiting.current = null
    send(w.next)
  }, [send])

  // A drag is many changes: the last one is sent once the hand rests.
  const change = (next: string | null, now = false) => {
    setDraft({ value: next })
    if (waiting.current) window.clearTimeout(waiting.current.timer)
    waiting.current = { next, timer: window.setTimeout(flush, SAVE_AFTER_MS) }
    if (now) flush()
  }
  // Leaving the page does not lose a change that was still waiting.
  const flushRef = useRef(flush)
  useEffect(() => { flushRef.current = flush }, [flush])
  useEffect(() => () => flushRef.current(), [])

  const on = value != null
  const start = trackSnap(usual ?? FALLBACK)
  const at = trackAt(value ?? start)
  const count = nights.length
  const past = nightsPast(nights.map((n) => n.until), value ?? start)
  const what = t`Your reader asks at chapter ends after this time.`
  // The moon, the time and the switch sit on the line of the track's bar.
  // eslint-disable-next-line lingui/no-unlocalized-strings -- class names
  const onBar = desktop ? 'flex h-[50px] shrink-0 items-center' : 'flex h-10 shrink-0 items-center'

  return (
    <div data-box="bedtime" data-on={on || undefined} className={bedtimeBox(desktop)}>
      <span className={cn(onBar, 'gap-2')} title={what}>
        <Moon className={cn('h-[18px] w-[18px] transition-colors duration-200', on ? 'fill-primary/15 text-primary' : 'text-muted-foreground')} aria-hidden="true" />
        <span id="stats-bedtime-label" className="text-[15px] font-medium text-foreground"><Trans>Bedtime</Trans></span>
      </span>

      <div data-box="bedtime-track" className={cn('relative h-[64px] min-w-0', desktop ? 'flex-1' : 'order-last basis-full')}>
        {/* The newest nights, each where its reading ended; a mark says which night it is. */}
        <div className="absolute inset-x-0 top-0 h-[18px]">
          {nights.map((n) => {
            const x = trackAt(n.until), day = nightLabel(n.date), until = n.until
            return (
              <span key={n.date} {...tipAttrs({ title: day, value: t`Read until ${until}` })} className="group absolute top-0 h-[18px] w-[9px] -translate-x-1/2" style={{ left: pct(x) }}>
                <i className={cn('absolute left-[3px] top-[2px] h-[14px] w-[3px] origin-bottom rounded-full transition-[background-color,transform] duration-200 group-data-[hot]:scale-y-[1.2] group-data-[hot]:bg-foreground motion-reduce:transition-none', on && x >= at ? 'bg-primary/70' : 'bg-foreground/20')} />
              </span>
            )
          })}
        </div>
        <div className="absolute inset-x-0 top-[22px] h-[6px] rounded-full bg-muted" aria-hidden="true">
          {on && <div className="absolute inset-y-0 right-0 rounded-full bg-primary/35" style={{ left: pct(at) }} />}
        </div>
        <input
          type="range" min={0} max={TRACK_SPAN} step={TRACK_STEP} value={at}
          aria-labelledby="stats-bedtime-label" aria-valuetext={on ? value : t`Off`} aria-description={what}
          onChange={(e) => change(trackTime(Number(e.target.value)))}
          onPointerUp={flush} onKeyUp={flush} onBlur={flush}
          className="peer absolute inset-x-0 top-[14px] z-10 m-0 h-[22px] w-full cursor-pointer opacity-0"
        />
        {on && (
          <span aria-hidden="true" style={{ left: pct(at) }} className="pointer-events-none absolute top-[16px] h-[18px] w-[18px] -translate-x-1/2 rounded-full border-2 border-background bg-primary shadow-sm transition-[left,box-shadow] duration-150 ease-(--spring) peer-focus-visible:ring-2 peer-focus-visible:ring-ring motion-reduce:transition-none" />
        )}
        <div className="absolute inset-x-0 top-[34px] h-3 text-[10.5px] tabular-nums text-muted-foreground/80" aria-hidden="true">
          {HOURS.map((h, i) => (
            <span key={h} className={cn('absolute top-0', i === 0 ? '' : i === HOURS.length - 1 ? '-translate-x-full' : '-translate-x-1/2')} style={{ left: `${(i / (HOURS.length - 1)) * 100}%` }}>{h}</span>
          ))}
        </div>
        <p data-box="bedtime-hint" className="absolute inset-x-0 top-[50px] truncate text-[11.5px] leading-[1.2] text-muted-foreground">
          {!on
            ? <Trans>With a bedtime, your reader asks at chapter ends after it.</Trans>
            : count > 0
              ? <Plural value={count} one={`${past} of your last # night ran later`} other={`${past} of your last # nights ran later`} />
              : what}
        </p>
      </div>

      {/* A fixed width, so the track keeps its own when the switch flips. */}
      <span data-box="bedtime-value" className={cn(onBar, 'w-[46px] justify-end whitespace-nowrap', !desktop && 'ml-auto')}>
        {on ? <b className="text-[16px] font-semibold tabular-nums text-foreground">{value}</b> : <Trans>Off</Trans>}
      </span>

      <span className={onBar}>
        <button
          type="button" role="switch" aria-checked={on} aria-labelledby="stats-bedtime-label"
          onClick={() => change(on ? null : start, true)}
          className={cn('relative h-5 w-9 shrink-0 rounded-full transition-colors duration-200 touch-feedback', PRESS, on ? 'bg-primary' : 'bg-muted-foreground/30')}
        >
          <span className={cn('absolute left-0 top-0.5 h-4 w-4 rounded-full bg-white shadow-sm transition-transform duration-200 ease-(--spring) motion-reduce:transition-none', on ? 'translate-x-[18px]' : 'translate-x-0.5')} />
        </button>
      </span>
    </div>
  )
}
