// /yearbook and /yearbook/:year: the signed-in reader's Yearbook, full-bleed over
// the app (its own dark surface in every theme). Fetches the payload and hands
// it to <YearbookStory>; loading, empty and error states share the same stage so
// nothing jumps when the story arrives. Outside the Yearbook season the server
// refuses (403 out_of_season, with the day it opens again): any request of this
// page that meets that refusal, also one made while the story is open, turns
// the page into the closed page.
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { Trans, useLingui } from '@lingui/react/macro'
import { BookOpen, X } from 'lucide-react'
import { api } from '@/lib/api'
import { closedUntil, useSeasonClosed } from '@/lib/yearbookSeason'
import { YearbookStory } from '@/components/yearbook/YearbookStory'
import { useYearbookScreen } from '@/components/yearbook/useYearbookScreen'
import { useYearbookSaver } from '@/components/yearbook/save/useYearbookSaver'
import { YearbookLinkSection } from '@/components/yearbook/save/YearbookLinkSection'
import type { PageId, YearbookData } from '@/components/yearbook/types'
import '@/components/yearbook/yearbook.css'

type State =
  | { kind: 'loading' }
  | { kind: 'error'; message: string }
  | { kind: 'closed'; opensOn: string }
  | { kind: 'ready'; data: YearbookData }

function tzQuery(): string {
  return `tz_offset=${new Date().getTimezoneOffset()}`
}

export function YearbookPage() {
  const { t } = useLingui()
  const { year: yearParam } = useParams()
  const [search, setSearch] = useSearchParams()
  const navigate = useNavigate()
  const year = yearParam && /^\d{4}$/.test(yearParam) ? Number(yearParam) : null
  const [state, setState] = useState<State>({ kind: 'loading' })
  const [years, setYears] = useState<number[]>([])
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    if (yearParam && year == null) { setState({ kind: 'error', message: t`That is not a year.` }); return }
    const ctrl = new AbortController()
    setState({ kind: 'loading' })
    api.get<YearbookData>(`/stats/yearbook?${year != null ? `year=${year}&` : ''}${tzQuery()}`, ctrl.signal)
      .then(data => setState({ kind: 'ready', data }))
      .catch(err => {
        if (ctrl.signal.aborted) return
        const opensOn = closedUntil(err)
        setState(opensOn != null ? { kind: 'closed', opensOn } : { kind: 'error', message: err instanceof Error ? err.message : String(err) })
      })
    return () => ctrl.abort()
  }, [year, yearParam, attempt, t])

  useSeasonClosed(useCallback((opensOn: string) => setState({ kind: 'closed', opensOn }), []))

  const empty = state.kind === 'ready' && state.data.basis === 'none'
  useEffect(() => {
    if (!empty) return
    api.get<{ years: number[]; status_only: number[] }>(`/stats/yearbook/years?${tzQuery()}`)
      .then(r => setYears([...new Set([...(r.years ?? []), ...(r.status_only ?? [])])].sort((a, b) => b - a)))
      .catch(() => setYears([]))
  }, [empty])

  // Back to wherever the reader came from; straight to Stats when the Yearbook was opened directly.
  // (history.state.idx is the router's own count of entries inside the app;
  // replacing the ?p= page number keeps it.)
  const close = useCallback(() => {
    const idx = (window.history.state as { idx?: number } | null)?.idx ?? 0
    if (idx > 0) navigate(-1)
    else navigate('/stats', { replace: true })
  }, [navigate])

  const pageParam = Number(search.get('p'))
  const initialPage = Number.isFinite(pageParam) && pageParam >= 1 ? pageParam - 1 : 0
  const [currentId, setCurrentId] = useState<PageId | null>(null)
  const onPageChange = useCallback((index: number, id: PageId) => {
    setCurrentId(id)
    setSearch(prev => {
      const next = new URLSearchParams(prev)
      if (index === 0) next.delete('p'); else next.set('p', String(index + 1))
      return next
    }, { replace: true })
  }, [setSearch])

  useEffect(() => {
    const shownYear = state.kind === 'ready' ? state.data.year : year
    document.title = shownYear ? t`Yearbook ${shownYear} - Tome` : t`Yearbook - Tome`
  }, [state, year, t])

  const rootRef = useRef<HTMLDivElement>(null)
  useYearbookScreen(rootRef)

  return (
    <div ref={rootRef} className="yb-root">
      {state.kind === 'ready' && !empty ? (
        <Story data={state.data} onClose={close} initialPage={initialPage} onPageChange={onPageChange}
          currentId={currentId} onData={data => setState({ kind: 'ready', data })} />
      ) : (
        <div className="yb-stage">
          <div className="yb-grad" />
          <div className="brand"><BookOpen aria-hidden /><Trans>Tome Yearbook</Trans></div>
          <div className="ctl">
            <button type="button" className="btn ic" onClick={close} aria-label={t`Close Yearbook`} title={t`Close (Esc)`}><X aria-hidden /></button>
          </div>
          <EscToClose onClose={close} />
          {state.kind === 'loading' && (
            <div className="yb-state yb-loading" role="status" aria-label={t`Loading your Yearbook`}><i /></div>
          )}
          {state.kind === 'error' && (
            <div className="yb-state">
              <div className="box">
                <h1><Trans>The Yearbook did not load</Trans></h1>
                <p>{state.message}</p>
                <div className="row">
                  <button type="button" className="btn" onClick={() => setAttempt(a => a + 1)}><Trans>Try again</Trans></button>
                  <button type="button" className="btn" onClick={close}><Trans>Go back</Trans></button>
                </div>
              </div>
            </div>
          )}
          {state.kind === 'closed' && <ClosedSeason opensOn={state.opensOn} onClose={close} />}
          {empty && state.kind === 'ready' && (
            <EmptyYear year={state.data.year} years={years.filter(y => y !== state.data.year)} onClose={close} />
          )}
        </div>
      )}
    </div>
  )
}

/** The story with its Save button, panel and loading screen. A change to the
 *  private list fetches the payload again and swaps it in without a loading
 *  state, so the reader stays on the page (or the next one still there). */
function Story({ data, onClose, initialPage, onPageChange, currentId, onData }: {
  data: YearbookData
  onClose: () => void
  initialPage: number
  onPageChange: (index: number, id: PageId) => void
  currentId: PageId | null
  onData: (data: YearbookData) => void
}) {
  const reload = useCallback(async () => {
    const next = await api.get<YearbookData>(`/stats/yearbook?year=${data.year}&${tzQuery()}`)
    onData(next)
  }, [data.year, onData])
  const linkSection = useCallback(({ privateRev, privateSaving }: { privateRev: number; privateSaving: boolean }) =>
    <YearbookLinkSection year={data.year} privateRev={privateRev} privateSaving={privateSaving} />, [data.year])
  const saver = useYearbookSaver({ data, currentId, reload, linkSection })
  return (
    <>
      <YearbookStory key={data.year} data={data} onClose={onClose} initialPage={initialPage} onPageChange={onPageChange}
        actions={saver.button} paused={saver.blocking} />
      {saver.overlay}
    </>
  )
}

function EscToClose({ onClose }: { onClose: () => void }) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [onClose])
  return null
}

function EmptyYear({ year, years, onClose }: { year: number; years: number[]; onClose: () => void }) {
  return (
    <div className="yb-state">
      <div className="box">
        <h1><Trans>Nothing to look back on in {year}</Trans></h1>
        <p><Trans>Tome has no reading time and no finished books for this year. Once you read with Tome, your Yearbook fills itself.</Trans></p>
        <div className="row">
          {years.map(y => <Link key={y} className="btn" to={`/yearbook/${y}`} replace>{y}</Link>)}
          <button type="button" className="btn" onClick={onClose}><Trans>Go back</Trans></button>
        </div>
      </div>
    </div>
  )
}

/** The Yearbook is out of its season: when it comes back, and the way out. */
function ClosedSeason({ opensOn, onClose }: { opensOn: string; onClose: () => void }) {
  const { i18n } = useLingui()
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(opensOn)
  const back = m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])).toLocaleDateString(i18n.locale, { day: 'numeric', month: 'long' }) : null
  return (
    <div className="yb-state">
      <div className="box">
        <h1>{back ? <Trans>Yearbook comes back on {back}</Trans> : <Trans>Yearbook is away for now</Trans>}</h1>
        <p><Trans>Yearbook looks back on your reading year around the turn of the year, and is not here the rest of the year. Your reading is still counted, and links you already shared keep working.</Trans></p>
        <div className="row">
          <button type="button" className="btn" onClick={onClose}><Trans>Go back</Trans></button>
        </div>
      </div>
    </div>
  )
}
