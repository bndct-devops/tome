// The bedtime under "One more chapter": what it is, and setting, changing or
// clearing it in place. The reader asks at chapter ends after this time.
import { useState, type FormEvent } from 'react'
import { Trans } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'
import { useToast } from '@/contexts/ToastContext'
import { Input, Pill } from '@/components/page'

const FALLBACK = '23:30'

export function Bedtime({ bedtime, usual, desktop, onSaved }: { bedtime: string | null; usual: string | null; desktop: boolean; onSaved: (bedtime: string | null) => void }) {
  const { toast } = useToast()
  const [draft, setDraft] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const save = (next: string | null) => {
    if (busy) return
    setBusy(true)
    api.put<{ bedtime: string | null }>(`/reading/bedtime?tz_offset=${new Date().getTimezoneOffset()}`, { bedtime: next })
      .then((r) => { setDraft(null); onSaved(r.bedtime) })
      .catch(() => toast.error(t`Could not save the bedtime`))
      .finally(() => setBusy(false))
  }
  // eslint-disable-next-line lingui/no-unlocalized-strings -- class names
  const link = 'rounded-sm font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50'
  return (
    <div data-box="bedtime" className={cn('mt-2 flex items-center text-[14px] leading-[1.4] text-muted-foreground', desktop ? 'min-h-[40px]' : 'min-h-[60px]')}>
      {draft == null ? (
        <p>
          {bedtime
            ? <Trans>Bedtime <b className="font-semibold tabular-nums text-foreground">{bedtime}</b>. Your reader asks at chapter ends after it.</Trans>
            : <Trans>No bedtime set. With one, your reader asks at chapter ends after it.</Trans>}{' '}
          <span className="whitespace-nowrap">
            <button type="button" className={link} onClick={() => setDraft(bedtime ?? usual ?? FALLBACK)}>{bedtime ? <Trans>Change</Trans> : <Trans>Set bedtime</Trans>}</button>
            {bedtime && <button type="button" disabled={busy} className={cn(link, 'ml-3')} onClick={() => save(null)}><Trans>Clear</Trans></button>}
          </span>
        </p>
      ) : (
        <form
          className="flex items-center gap-2"
          onSubmit={(e: FormEvent) => { e.preventDefault(); if (draft) save(draft) }}
          onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); setDraft(null) } }}
        >
          <label htmlFor="stats-bedtime"><Trans>Bedtime</Trans></label>
          <Input id="stats-bedtime" type="time" required autoFocus value={draft} onChange={(e) => setDraft(e.target.value)} className="w-[120px] tabular-nums dark:[color-scheme:dark]" />
          <Pill type="submit" variant="primary" disabled={busy || !draft}><Trans>Save</Trans></Pill>
          <Pill variant="quiet" onClick={() => setDraft(null)}><Trans>Cancel</Trans></Pill>
        </form>
      )}
    </div>
  )
}
