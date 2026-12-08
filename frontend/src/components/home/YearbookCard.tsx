// The Yearbook card at the top of Home. Shown only when the server offers a
// Yearbook today (the rule is backend/services/yearbook_offer.py) and the
// reader has not closed it for that year; closing it is remembered on the
// server, per reader and year. No counting of opens, no prompt to share.
import { Link } from 'react-router-dom'
import { Trans, useLingui } from '@lingui/react/macro'
import { ArrowRight, BookOpen, X } from 'lucide-react'
import { Unfold } from '@/components/motion'

/** `reading` false: the year has books marked read but no reading time (older servers send none). */
export interface YearbookOffer { year: number; running: boolean; reading?: boolean }

export function YearbookCard({ offer, shown, onDismiss }: { offer: YearbookOffer | null; shown: boolean; onDismiss: () => void }) {
  const { t } = useLingui()
  const year = offer?.year
  return (
    <Unfold open={shown && !!offer} gap={20}>
      {offer && (
        <div className="relative flex flex-wrap items-start gap-x-4 gap-y-3 sm:items-center rounded-[var(--radius-panel)] bg-card py-4 pl-5 pr-12">
          <div className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-primary/15 text-primary">
            <BookOpen className="h-5 w-5" />
          </div>
          <div className="min-w-[12rem] flex-1">
            <p className="text-[15px] font-semibold text-foreground">
              {offer.running ? <Trans>Your {year} so far, as a Yearbook</Trans> : <Trans>Your Yearbook for {year} is ready</Trans>}
            </p>
            <p className="mt-0.5 text-[14px] leading-relaxed text-muted-foreground">
              {offer.reading === false
                ? <Trans>The books you marked as read in {year}, as pages to click through.</Trans>
                : <Trans>Your reading year as pages to click through: the hours, the books and the series.</Trans>}
            </p>
          </div>
          <Link to={`/yearbook/${offer.year}`}
            className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full bg-primary px-4 text-[14px] font-semibold text-primary-foreground transition-[filter] hover:brightness-110 max-sm:ml-14">
            <Trans>Open Yearbook</Trans><ArrowRight className="h-4 w-4" />
          </Link>
          <button type="button" onClick={onDismiss} aria-label={t`Hide the Yearbook card`} title={t`Hide`}
            className="absolute right-3 top-3 grid h-8 w-8 sm:top-1/2 sm:-translate-y-1/2 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground">
            <X className="h-4 w-4" />
          </button>
        </div>
      )}
    </Unfold>
  )
}
