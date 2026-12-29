import { useEffect, useMemo, useRef } from 'react'
import { authHeaders } from '@/lib/readerToken'
import { TurnRecorder, type Place, type Turn } from '@/lib/readerTurns'
import { TurnSender, type PostResult } from '@/lib/readerTurnsSender'

const FOCUS_CHECK_MS = 5000
const FOCUS_GRACE_MS = 30_000

/** A plain fetch, not `api`: a failed batch must never sign the reader out or
 *  drop what the pages behind keep, and it has to outlive a closing page. */
async function postTurns(bookId: number, turns: Turn[], keepalive: boolean): Promise<PostResult> {
  const res = await fetch('/api/reading/turns', {
    method: 'POST',
    keepalive,
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ book_id: bookId, source: 'web', turns }),
  })
  if (res.ok) return 'ok'
  return [400, 403, 404, 405, 413, 422].includes(res.status) ? 'refused' : 'failed'
}

function tabStorage(): Storage | null {
  try { return window.sessionStorage } catch { return null }
}

export interface ReaderTurns {
  shown(place: Place): void
  scrolled(place: Place): void
  relaid(place: Place): void
  /** A dialog lies over the page: the clock stands still until `uncover`. */
  cover(): void
  uncover(): void
  sittingSeconds(): number
}

/** Records the page turns of the open book and sends them to Tome. The clock
 *  runs only while the reader is on screen. Off in preview: every call is then
 *  a no-op. The returned object never changes. */
export function useReaderTurns(bookId: string | undefined, userId: number | undefined, enabled: boolean): ReaderTurns {
  const recorder = useRef<TurnRecorder | null>(null)
  const covered = useRef(false)

  useEffect(() => {
    const book = Number(bookId)
    if (!enabled || !Number.isInteger(book) || userId === undefined) return
    const sender = new TurnSender({
      post: postTurns, storage: tabStorage(), storageKey: `tome_reader_turns:${userId}`,
    })
    const rec = new TurnRecorder(turn => sender.add(book, turn))
    recorder.current = rec
    covered.current = false
    const hidden = () => document.visibilityState === 'hidden'
    if (hidden()) rec.pause(Date.now())

    const leave = () => { rec.pause(Date.now()); void sender.flush(true) }
    const back = () => { if (!hidden() && !covered.current) rec.resume(Date.now()) }
    const onVisibility = () => { if (hidden()) leave(); else back() }

    // Focus going into the book's own frame also blurs the window, so ask the
    // document, which counts its frames, rather than trust the event.
    let focusedAt = Date.now(), away = false
    const checkFocus = () => {
      const now = Date.now()
      if (document.hasFocus()) {
        focusedAt = now
        if (away) { away = false; back() }
      } else if (!away && now - focusedAt > FOCUS_GRACE_MS) {
        away = true
        rec.pause(focusedAt, true)
      }
    }
    const onBlur = () => { if (!away) focusedAt = Date.now() }
    const timer = window.setInterval(checkFocus, FOCUS_CHECK_MS)

    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('pagehide', leave)
    window.addEventListener('pageshow', back)
    window.addEventListener('blur', onBlur)
    window.addEventListener('focus', checkFocus)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('pagehide', leave)
      window.removeEventListener('pageshow', back)
      window.removeEventListener('blur', onBlur)
      window.removeEventListener('focus', checkFocus)
      leave()
      sender.stop()
      recorder.current = null
    }
  }, [bookId, userId, enabled])

  return useMemo<ReaderTurns>(() => ({
    shown: place => recorder.current?.shown(place, Date.now()),
    scrolled: place => recorder.current?.scrolled(place, Date.now()),
    relaid: place => recorder.current?.relaid(place, Date.now()),
    cover: () => { covered.current = true; recorder.current?.pause(Date.now()) },
    uncover: () => { covered.current = false; recorder.current?.resume(Date.now()) },
    sittingSeconds: () => recorder.current?.sittingSeconds(Date.now()) ?? 0,
  }), [])
}
