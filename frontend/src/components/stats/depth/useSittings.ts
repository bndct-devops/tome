import { useEffect, useRef, useState } from 'react'
import { api } from '@/lib/api'
import type { SessionEntry } from '@/components/stats/shared'
import { mayHavePages, sittingWindows } from './model'
import type { Sitting, SittingsAnswer } from './types'

/** The sittings behind the rows on screen, asked for once per row as pages arrive.
 *  Rows without page turns ask nothing, and while `on` is false none do. */
export function useSittings(rows: SessionEntry[] | undefined, on = true): Sitting[] {
  const [found, setFound] = useState<Sitting[]>([])
  const asked = useRef(new Set<string | number>())
  useEffect(() => {
    if (!on) return
    const todo = (rows ?? []).filter((r) => mayHavePages(r) && !asked.current.has(r.id))
    if (!todo.length) return
    for (const r of todo) asked.current.add(r.id)
    void (async () => {
      // One after the other: "Longest first" spreads its rows over many windows.
      for (const w of sittingWindows(todo)) {
        const q = new URLSearchParams({ from: w.from, to: w.to })
        await api.get<SittingsAnswer>(`/stats/depth/sittings?${q}&tz_offset=${new Date().getTimezoneOffset()}`)
          .then((r) => setFound((old) => {
            const has = new Set(old.map((s) => `${s.book_id}|${s.started_at}`))
            return [...old, ...r.sittings.filter((s) => !has.has(`${s.book_id}|${s.started_at}`))]
          }))
          .catch(() => {}) // the rows stay as they are
      }
    })()
  }, [rows, on])
  return found
}
