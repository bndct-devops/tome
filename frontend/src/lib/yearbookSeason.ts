// Yearbook is seasonal (the rule is backend/services/yearbook_offer.py:
// season_status). The browser never works the dates out itself: a closed
// season reaches it as a 403 refusal with reason "out_of_season" and the day
// it opens again, from whichever Yearbook request met it.
import { useEffect } from 'react'
import { REFUSED_EVENT, type Refusal } from '@/lib/api'

export const OUT_OF_SEASON = 'out_of_season'

/** The day Yearbook opens again (YYYY-MM-DD) when `err` is the closed-season refusal, else null. */
export function closedUntil(err: unknown): string | null {
  const e = err as { reason?: unknown; body?: { opens_on?: unknown } } | null
  if (!e || e.reason !== OUT_OF_SEASON) return null
  return typeof e.body?.opens_on === 'string' ? e.body.opens_on : ''
}

/** Calls `onClosed(opensOn)` whenever any request on the page is refused because the season is closed. */
export function useSeasonClosed(onClosed: (opensOn: string) => void) {
  useEffect(() => {
    const on = (e: Event) => {
      const body = (e as CustomEvent<Refusal>).detail
      if (body?.reason === OUT_OF_SEASON) onClosed(typeof body.opens_on === 'string' ? body.opens_on : '')
    }
    window.addEventListener(REFUSED_EVENT, on)
    return () => window.removeEventListener(REFUSED_EVENT, on)
  }, [onClosed])
}
