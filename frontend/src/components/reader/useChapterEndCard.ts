import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '@/lib/api'
import { ChapterEnds, countMore, isLate, moreTonight, type TocEntry } from '@/lib/bedtime'
import type { ReaderTurns } from './useReaderTurns'

const RETRY_MS = 5000

export interface ChapterAsk {
  /** When the chapter ended. */
  at: string
  title: string | null
  fraction: number
  /** Seconds this sitting has lasted. */
  sitting: number
  /** How often tonight's answer was "One more chapter" already. */
  more: number
}

function sendAnswer(bookId: number, choice: 'more' | 'night', ask: ChapterAsk) {
  const body = { events: [{
    uuid: newUuid(), book_id: bookId, at: Math.floor(Date.now() / 1000), choice,
    fraction: ask.fraction, chapter: ask.title, device: 'web',
  }] }
  const send = () => api.post('/reading/chapter-stops', body)
  // Same uuid both times, so an answer that did arrive is not counted twice.
  send().catch(() => { window.setTimeout(() => { send().catch(() => {}) }, RETRY_MS) })
}

/** `randomUUID` exists only on https and localhost; a Tome on a home network
 *  is often plain http. */
function newUuid(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const b = crypto.getRandomValues(new Uint8Array(16))
  b[6] = (b[6] & 0x0f) | 0x40
  b[8] = (b[8] & 0x3f) | 0x80
  const h = Array.from(b, x => x.toString(16).padStart(2, '0')).join('')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
}

/** After the reader's bedtime, asks at a chapter end whether this was the last
 *  one. No bedtime set, or preview: never asks. */
export function useChapterEndCard({ bookId, userId, enabled, turns }: {
  bookId: string | undefined
  userId: number | undefined
  enabled: boolean
  turns: ReaderTurns
}) {
  const [ask, setAsk] = useState<ChapterAsk | null>(null)
  const bedtime = useRef<string | null>(null)
  const ends = useRef(new ChapterEnds())
  const moreKey = `tome_bedtime_more:${userId}`

  useEffect(() => {
    ends.current = new ChapterEnds()
    bedtime.current = null
    if (!enabled || !bookId) return
    let current = true
    api.get<{ bedtime: string | null }>('/reading/bedtime')
      .then(r => { if (current) bedtime.current = r.bedtime })
      .catch(() => {})
    return () => { current = false; setAsk(null) }
  }, [bookId, enabled])

  /** Every page the reader comes to; see ChapterEnds.page. */
  const page = useCallback((entry: TocEntry | null, fraction: number, turned: boolean) => {
    const now = new Date()
    const late = isLate(bedtime.current, now)
    const ended = ends.current.page(entry, fraction, turned && late)
    if (!ended) return
    setAsk({
      at: now.toISOString(), title: ended.title, fraction: ended.fraction,
      sitting: turns.sittingSeconds(), more: moreTonight(localStorage, moreKey, now),
    })
    turns.cover()
  }, [turns, moreKey])

  const more = useCallback(() => {
    if (!ask) return
    countMore(localStorage, moreKey, new Date())
    sendAnswer(Number(bookId), 'more', ask)
    setAsk(null)
    turns.uncover()
  }, [ask, bookId, moreKey, turns])

  const night = useCallback(() => {
    if (!ask) return
    sendAnswer(Number(bookId), 'night', ask)
    setAsk(null)
  }, [ask, bookId])

  return { ask, page, more, night }
}
