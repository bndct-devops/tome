// The years that have a Yearbook (GET /stats/yearbook/years), asked once per
// visit and shared by the Stats entry and the Year in review tile. Outside the
// Yearbook season (the server says so in the offer answer, and refuses the
// list) there are no years, so neither shows.
import { useCallback, useEffect, useState } from 'react'
import { api } from '@/lib/api'
import { useSeasonClosed } from '@/lib/yearbookSeason'

interface YearsAnswer { years: number[]; status_only: number[] }

let cached: number[] | null = null
let inflight: Promise<number[]> | null = null

function loadYears(): Promise<number[]> {
  if (cached) return Promise.resolve(cached)
  const tz = new Date().getTimezoneOffset()
  // The season first (GET /stats/yearbook/offer carries it), so a closed
  // season costs no refused request on every Stats visit.
  inflight ??= api.get<{ season?: { open: boolean } }>(`/stats/yearbook/offer?tz_offset=${tz}`)
    .then(o => o.season?.open === false ? { years: [], status_only: [] } : api.get<YearsAnswer>(`/stats/yearbook/years?tz_offset=${tz}`))
    .then(r => {
      cached = [...new Set([...(r.years ?? []), ...(r.status_only ?? [])])].sort((a, b) => b - a)
      return cached
    })
    .finally(() => { inflight = null })
  return inflight
}

/** The years that have a Yearbook, newest first (null while loading). */
export function useYearbookYears(): number[] | null {
  const [years, setYears] = useState<number[] | null>(cached)
  // The season closed during this visit (a Yearbook request was refused): drop the list.
  useSeasonClosed(useCallback(() => { cached = null; setYears([]) }, []))
  useEffect(() => {
    let live = true
    loadYears().then(y => { if (live) setYears(y) }).catch(() => { if (live) setYears([]) })
    return () => { live = false }
  }, [])
  return years
}


/** The calendar year most of the days in `dates` fall in (the Year in review tile's year). */
export function mainYear(dates: string[]): number | null {
  const count = new Map<number, number>()
  for (const d of dates) { const y = Number(d.slice(0, 4)); if (y) count.set(y, (count.get(y) ?? 0) + 1) }
  let best: number | null = null
  for (const [y, n] of count) if (best === null || n > (count.get(best) ?? 0) || (n === count.get(best) && y > best)) best = y
  return best
}
