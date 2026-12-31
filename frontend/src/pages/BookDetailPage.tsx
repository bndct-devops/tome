import { Suspense, lazy, useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type MouseEvent as ReactMouseEvent, type ReactNode, type RefObject } from 'react'
import { flushSync } from 'react-dom'
import { useParams, useNavigate, useLocation, Link } from 'react-router-dom'
import { AnimatePresence, m } from 'motion/react'
import {
  Maximize2, Download, Edit2, X, Trash2, Loader2, Sparkles, Library as LibraryIcon, Check,
  ChevronLeft, ChevronRight, StickyNote, ChevronDown, Play, Link2, RefreshCw,
  History as HistoryIcon, Share2, Eye,
  ExternalLink, CalendarCheck,
} from 'lucide-react'
import { useAuth, isAdmin, isMember } from '@/contexts/AuthContext'
import { useSidebarLists } from '@/lib/sidebarLists'
import { refreshDeviceInventories, useDeviceInventories } from '@/lib/deviceBooks'
import { useToast } from '@/contexts/ToastContext'
import { FinishByPill } from '@/components/goals/FinishByPill'
import { Trans, useLingui } from '@lingui/react/macro'
import { MetadataFetchModal } from '@/components/MetadataFetchModal'
import { CoverPickerModal } from '@/components/CoverPickerModal'
import { PositionHistoryModal } from '@/components/PositionHistoryModal'
import { MoveReadingDialog } from '@/components/MoveReadingDialog'
import { ShareModal } from '@/components/ShareShelfModal'
import { SendButton } from '@/components/SendButton'
import { DevicePills } from '@/components/DevicePills'
import { StarRating } from '@/components/StarRating'
import { CoverImage } from '@/components/CoverImage'
import { AutocompleteInput } from '@/components/AutocompleteInput'
import { AppShell } from '@/components/AppShell'
import { QuickLook } from '@/components/QuickLook'
import { Glide, GlideGroup, PageBody, SectionTitle, Field, Pill, Input, Select, Swap, Textarea, FormLabel, INPUT_CLASS, PRESS, PRESS_LABEL } from '@/components/page'
import { BookLink, CoverLift, EASE, EASE_CSS, Pop, RunningNumber, SeriesLink, Unfold, listItem, useBookNav, useSeriesNav, type BookPreview } from '@/components/motion'
import { bookRequests, dropBookSeed, fetchBookDepth, fetchBookSeed, heroCoverSrc, hintSeries, libraryMatchUrl, peekBookSeed, prefetchSeries, seriesDetailUrl, type BookSeed, type BookSeedKey } from '@/components/motion/nav'
import { isModalOpen } from '@/components/ModalShell'
import { NamedIcon } from '@/lib/icons'
import { coverSrc } from '@/lib/covers'
import { isPlainClick, readPreview } from '@/lib/coverTransition'
import { TipLayer } from '@/components/stats/kit/TipLayer'
import { BookTabs } from '@/components/bookReading/BookTabs'
import { PANES, useSwipe, type Pane } from '@/components/bookReading/panes'
import { ManualLogControls } from '@/components/bookReading/ManualLog'
import { ReadingFacts } from '@/components/bookReading/ReadingFacts'
import { AllReaders, ReadingTab } from '@/components/bookReading/ReadingTab'
import type { ReadingStatsResponse } from '@/components/bookReading/types'
import type { BookDepthAnswer } from '@/components/stats/depth/types'
import { api } from '@/lib/api'
import type { BookBrief, BookDetail, BookFile, Library as LibraryType, LibraryMatch, LikelyBook, BookStatus, ReadingStatus } from '@/lib/books'
import { formatBytes } from '@/lib/books'
import { useBookTypes } from '@/lib/bookTypes'
import { progressPercent, cn } from '@/lib/utils'
import { describePace, formatEstimateDays, formatEstimateHours, type BookEstimate, type EstimatePace } from '@/lib/backlog'

// The large cover (a click on the page cover): its own chunk, asked for ahead
// when the pointer or focus reaches the cover so it opens at once.
const loadCoverCard = () => import('@/components/CoverCard')
const CoverCard = lazy(loadCoverCard)

interface Facets {
  authors: string[]
  series: string[]
  tags: string[]
  formats: string[]
}

interface Annotation {
  id: number | string  // "clipping:<n>" for a CrossInk clipping
  anchor: string | null
  // Set on CrossInk clippings: the reader owns them, so Tome only shows them.
  source?: 'crossink'
  read_only?: boolean
  highlighted_text: string | null
  note: string | null
  chapter: string | null
  color: string | null
  datetime: string | null
  updated_at: string
}

interface KosyncUnlinkedDoc {
  document: string
  percentage: number
  device: string | null
  timestamp: number
  /** What the reader called the file, when it sent metadata. */
  title?: string | null
}

interface KosyncStatus {
  linked: boolean
  device?: string
  percentage?: number | null
  timestamp?: number | null
  unlinked_documents?: KosyncUnlinkedDoc[]
}

interface SeriesVolume {
  id: number
  title: string
  series_index: number | null
  cover_path: string | null
  cover_color?: string | null
  updated_at: string | null
  reading_status: string | null
}

async function downloadFile(book: BookDetail, f: BookFile) {
  const token = localStorage.getItem('tome_token')
  const resp = await fetch(`/api/books/${book.id}/download/${f.id}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
   
  if (!resp.ok) throw new Error('download failed')
  const blob = await resp.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = f.filename || `${book.title}.${f.format.toLowerCase()}`
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

// The page frame, shared by the page and its preview (below) so the hero cover
// sits in the same place in both and React keeps the same element.
const HEADER_CLS = 'flex min-h-9 flex-wrap items-center justify-between gap-x-4 gap-y-2'
const GRID_CLS = 'grid items-start gap-10 lg:grid-cols-[220px_minmax(0,1fr)] lg:grid-rows-[auto_1fr]'
const RAIL_COVER_CLS = 'mx-auto w-[200px] sm:w-[220px] lg:mx-0 lg:col-start-1 lg:row-start-1'
const COVER_CLS = 'relative aspect-[2/3] overflow-hidden rounded-[12px] bg-muted'
const MAIN_COL_CLS = 'order-2 flex min-w-0 flex-col gap-7 lg:order-none lg:col-start-2 lg:row-start-1 lg:row-span-2'
const HERO_CLS = 'min-w-0 max-w-[680px]'
// min-h-9: the previous/next buttons arrive later and must not grow the row,
// and the crumbs sit at the actions' height whether or not those share their line.
// Counts as 14rem wide when the row decides whether to wrap, then takes the
// room that is left: a long series name is cut with an ellipsis (it is printed
// in full above the title) before the actions drop to a second line.
const CRUMBS_CLS = 'flex min-h-9 min-w-0 flex-1 basis-56 items-center gap-1.5 text-[13px] text-muted-foreground'
const SERIES_LINE_CLS = 'block text-left text-[12px] font-bold uppercase tracking-[0.1em] text-primary hover:underline underline-offset-4'
const TITLE_CLS = 'mt-2 font-display text-[30px] sm:text-[34px] font-bold leading-[1.05] text-foreground'
const AUTHOR_CLS = 'mt-1.5 block text-left text-[16px] text-muted-foreground hover:text-primary transition-colors'
// The sections under the hero, arriving after it: a short rise from partly there.
const RISE_FROM = { opacity: 0.5, y: 10 }
const RISE_TO = { opacity: 1, y: 0, transition: { duration: 0.24, ease: EASE } }

// The header row's height at a viewport width, as the last page drew it: its
// actions wrap at narrow widths, so the preview reserves what the page used.
// Kept across visits (per browser) so the first book of a visit reserves it too.
const HEADER_ROW_KEY = 'tome_book_header_row'
let headerRow: { width: number; height: number } | null = (() => {
  try { return JSON.parse(localStorage.getItem(HEADER_ROW_KEY) ?? 'null') } catch { return null }
})()
// The hero's title block as this book drew it: while the next book's lines
// stand in, the block keeps at least this height, so the rows under it (and
// the status pills' indicator) do not move before the page changes.
let heroTitleH = 0

/** The finish-by pill's usual label, unseen, so its slot is held on books that have none.
 *  A goal's day ("Finish by Sep 28") is wider and is not reserved: that width would wrap
 *  the header in a narrow window on every book. */
function FinishByReserve() {
  return (
    <Pill variant="quiet" tabIndex={-1}>
      <CalendarCheck className="h-4 w-4" />
      <span className="hidden whitespace-nowrap sm:inline"><Trans>Finish by…</Trans></span>
    </Pill>
  )
}

const REDUCED = '(prefers-reduced-motion: reduce)'
const reduced = () => window.matchMedia(REDUCED).matches

// The title block as last drawn (mid-glide too) and when its page went: the
// next book's page, mounting in the same commit, glides from that height
// instead of moving the rows under it in one jump.
let titleDrawn = { h: 0, at: 0 }
const TITLE_GLIDE_MS = 240

/** The hero's title block: when its height changes (a title on more or fewer
 *  lines) the block glides to the new height. `innerRef` is the block itself. */
function TitleGlide({ innerRef, style, children }: {
  innerRef: RefObject<HTMLDivElement | null>
  style?: CSSProperties
  children: ReactNode
}) {
  const outerRef = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const box = outerRef.current, el = innerRef.current
    if (!box || !el) return
    let last = el.offsetHeight
    let run: Animation | null = null
    const glide = (from: number, to: number) => {
      run?.cancel()
      run = null
      if (Math.abs(from - to) < 1 || reduced()) return
      box.style.overflow = 'clip'
      run = box.animate([{ height: `${from}px` }, { height: `${to}px` }], { duration: TITLE_GLIDE_MS, easing: EASE_CSS })
      const mine = run
      const end = () => { if (run === mine) { run = null; box.style.overflow = '' } }
      mine.onfinish = end
      mine.oncancel = () => { if (run === mine || run === null) box.style.overflow = '' }
    }
    if (titleDrawn.h && performance.now() - titleDrawn.at < 100) glide(titleDrawn.h, last)
    titleDrawn = { h: 0, at: 0 }
    const ro = new ResizeObserver(() => {
      const h = el.offsetHeight
      if (h === last) return
      const from = run ? box.getBoundingClientRect().height : last
      last = h
      glide(from, h)
    })
    ro.observe(el)
    return () => {
      titleDrawn = { h: run && box.isConnected ? box.getBoundingClientRect().height : last, at: performance.now() }
      ro.disconnect()
      run?.cancel()
    }
  }, [innerRef])
  return (
    <div ref={outerRef}>
      <div ref={innerRef} style={style}>{children}</div>
    </div>
  )
}

// A step to the previous or next volume with the arrows: the arriving cover
// and title come in from the side stepped towards. Played once per step,
// across the dimmed wait and the page that follows it (which picks it up at
// the same point rather than starting over).
const CUE_MS = 200
const CUE_PX = 10
let cue: { id: number; dir: 1 | -1; at: number; started: number } | null = null
function playCue(id: number, els: (HTMLElement | null)[]) {
  if (!cue || cue.id !== id || reduced()) return
  const now = performance.now()
  if (!cue.started && now - cue.at > 2000) { cue = null; return }
  const elapsed = cue.started ? now - cue.started : 0
  if (elapsed >= CUE_MS) return
  if (!cue.started) cue.started = now
  const { dir } = cue
  for (const el of els) {
    if (!el) continue
    const a = el.animate(
      [{ transform: `translateX(${dir * CUE_PX}px)`, opacity: 0.6 }, { transform: 'none', opacity: 1 }],
      { duration: CUE_MS, easing: EASE_CSS },
    )
    a.currentTime = elapsed
  }
}

/** The hero cover. Opened from a card it starts with the card's thumbnail
 *  (already in the cache, so it paints at once) and the full-size image fades
 *  in over it once loaded; a direct visit shows the full image as before. */
function cached(src: string): boolean {
  const img = new Image()
  img.src = src
  return img.complete && img.naturalWidth > 0
}

// A series link asks for the series' answers again when they are older than this.
const SERIES_WARM_MS = 3000

/** The series' first cover in the "In this series" strip of the section
 *  holding `link`, when it shows whole (not scrolled out of the strip). */
function stripCover(link: Element): HTMLElement | null {
  const el = link.closest('section')?.querySelector<HTMLElement>('[data-series-cover]')
  const strip = el?.parentElement?.closest<HTMLElement>('.overflow-x-auto')
  if (!el || !strip) return null
  const r = el.getBoundingClientRect(), s = strip.getBoundingClientRect()
  return r.left >= s.left - 1 && r.right <= s.right + 1 ? el : null
}

function HeroCover({ thumb, full, alt, color }: { thumb?: string | null; full: string | null; alt: string; color?: string | null }) {
  // Already fetched (asked for ahead): shown at once instead of fading in over the thumbnail.
  const [readySrc, setReadySrc] = useState<string | null>(() => (full && cached(full) ? full : null))
  if (!thumb) return <CoverImage src={full} alt={alt} loading="eager" color={color} iconClassName="w-12 h-12" />
  return (
    <>
      {color && <div className="absolute inset-0" style={{ backgroundColor: color }} />}
      <img src={thumb} alt="" decoding="sync" className="absolute inset-0 h-full w-full object-cover" />
      {full && (
        <img
          key={full}
          src={full}
          alt={alt}
          ref={el => { if (el?.complete && el.naturalWidth) setReadySrc(full) }}
          onLoad={() => setReadySrc(full)}
          className={cn('absolute inset-0 h-full w-full object-cover transition-opacity duration-300', readySrc === full ? 'opacity-100' : 'opacity-0')}
        />
      )}
    </>
  )
}

// What a book page loads (components/motion/nav.ts): asked for ahead when a
// link to the book is pressed or hovered, else on arrival; moving from one
// book to another fetches them while the old page stays up.
type SeedKey = BookSeedKey
interface Seed extends Pick<BookSeed, 'values' | 'pending'> {
  /** Handed over by a move from another book, which has waited for it already. */
  waited?: boolean
}
const SEED_KEYS: SeedKey[] = ['book', 'status', 'adjacent', 'kosync', 'annotations', 'stats', 'estimate', 'series', 'match']
const complete = (s: BookSeed) => SEED_KEYS.every(k => k in s.values)

// The longest the old page waits, dimmed, for the next book's answers.
const SWAP_CAP_MS = 1200
// The longest a page that arrived on its own holds its sections back for the
// late answers (reading stats, highlights) so they land together.
const REVEAL_CAP_MS = 900
const NO_MATCH: LibraryMatch = { suggestion: null, candidates: [], more: false }

// Held per login (the token the answer was asked with), like useKosyncStatus:
// signing out or impersonating does not reload the page, and another account's
// libraries or pace must never show.
const currentToken = () => localStorage.getItem('tome_token')
const mine = <T,>(c: { token: string | null; value: T } | null): T | null =>
  (c && c.token === currentToken() ? c.value : null)

// Libraries change rarely: the last answer draws the Libraries pill at once on
// the next book instead of it arriving and moving the actions beside it.
let lastLibraries: { token: string | null; value: LibraryType[] } | null = null

// Whether this visit has asked for the device lists (see devicesIn).
let devicesAsked = false
const DEVICES_CAP_MS = 500

// The reader's pace from the last estimate (it is the same for every book):
// a book with a word count shows its estimate from it at once, the way the
// server works it out (backend/services/backlog_estimate.py), until its own answer lands.
let lastPace: { token: string | null; value: EstimatePace } | null = null
function estimateFromPace(words: number, pace: EstimatePace): BookEstimate {
  const seconds = Math.round(words / (pace.wpm || pace.default_wpm) * 60)
  return {
    seconds,
    days: pace.minutes_per_day ? Math.round(seconds / 60 / pace.minutes_per_day * 10) / 10 : null,
    method: pace.wpm ? 'words' : 'default',
    pace,
  }
}

/**
 * One book page. Moving to another book keeps the page up: the next book's
 * cover, title and series take the hero at once (from the preview the link
 * handed over), the rest dims, and once its answers are in (or after
 * SWAP_CAP_MS) a fresh page for it mounts with them. Each book still gets its
 * own mount (keyed on the id), so nothing of the old book survives and a late
 * answer for it can never land on the new one.
 */
export function BookDetailPage() {
  const { id } = useParams<{ id: string }>()
  const location = useLocation()
  const [pane, setPane] = useState<Pane>('book')
  // Opened from a link that asked ahead: the page mounts with what is in.
  const [page, setPage] = useState<{ id: string | undefined; seed: Seed | null }>(() => {
    const s = id ? peekBookSeed(Number(id)) : null
    // A copy: the page reads which answers came with it once, at its mount.
    return { id, seed: s && { values: { ...s.values }, pending: s.pending } }
  })
  // A move whose answers are all in already swaps in this render, without a dimmed frame.
  const ready = id && id !== page.id ? peekBookSeed(Number(id)) : null
  if (id && ready && complete(ready)) setPage({ id, seed: { values: { ...ready.values }, pending: ready.pending, waited: true } })
  useEffect(() => {
    if (!id || id === page.id) return
    let live = true
    const s = peekBookSeed(Number(id)) ?? fetchBookSeed(id)
    const swap = () => { if (live) { live = false; setPage({ id, seed: { values: { ...s.values }, pending: s.pending, waited: true } }) } }
    const timer = setTimeout(swap, SWAP_CAP_MS)
    s.all.then(swap)
    return () => { live = false; clearTimeout(timer) }
  }, [id, page.id])
  const next = id && id !== page.id ? (readPreview(location.state, Number(id)) ?? { id: Number(id), title: '' }) : null
  // The shell stays across books (its sidebar asks nothing again); each book gets its own mount.
  return (
    <AppShell>
      <BookDetailView key={page.id} id={page.id ?? ''} pane={pane} onPane={setPane} seed={page.seed} next={next} />
      <TipLayer />
    </AppShell>
  )
}

function BookDetailView({ id, pane, onPane, seed, next }: {
  id: string
  /** The tab the reader is on, kept from book to book. */
  pane: Pane
  onPane: (p: Pane) => void
  seed: Seed | null
  /** The book being moved to while its answers load: its preview takes the hero, the rest dims. */
  next: BookPreview | null
}) {
  const { t, i18n } = useLingui()
  const navigate = useNavigate()
  const openSeries = useSeriesNav()
  const openBook = useBookNav()
  const location = useLocation()
  // What the card that opened this page knew: the hero paints from it at once.
  // Read once: the router state moves on to the next book before this page goes.
  const [preview] = useState(() => readPreview(location.state, Number(id)))
  const seeded = <T,>(k: SeedKey): T | undefined => seed?.values[k] as T | undefined
  const known = (k: SeedKey) => !!seed && k in seed.values
  const seedStatus = seeded<BookStatus>('status')
  const seedKosync = seeded<KosyncStatus>('kosync')
  const headerRef = useRef<HTMLDivElement>(null)
  const [heldHeader] = useState(() => (headerRow?.width === window.innerWidth ? headerRow.height : null))
  useLayoutEffect(() => {
    const el = headerRef.current
    if (!el || (headerRow?.width === window.innerWidth && headerRow.height === el.offsetHeight)) return
    headerRow = { width: window.innerWidth, height: el.offsetHeight }
    try { localStorage.setItem(HEADER_ROW_KEY, JSON.stringify(headerRow)) } catch { /* storage off */ }
  })
  const { user } = useAuth()
  const { toast } = useToast()
  const [book, setBook] = useState<BookDetail | null>(() => seeded<BookDetail>('book') ?? null)
  const [loading, setLoading] = useState(() => !known('book'))
  // The "On <device>" pills sit in the hero above the status row: the first
  // page of a visit waits (briefly) for the device lists so they do not arrive
  // later and push everything under them down.
  const devicesNow = useDeviceInventories()
  const [devicesIn, setDevicesIn] = useState(() => devicesAsked || devicesNow.length > 0)
  useEffect(() => {
    if (devicesIn) return
    devicesAsked = true
    let live = true
    const done = () => { if (live) setDevicesIn(true) }
    const cap = setTimeout(done, DEVICES_CAP_MS)
    refreshDeviceInventories().finally(done)
    return () => { live = false; clearTimeout(cap) }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per mount
  }, [])
  const bookTypes = useBookTypes()
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [downloadingId, setDownloadingId] = useState<number | null>(null)
  const [draft, setDraft] = useState<Partial<BookDetail>>(() => seeded<BookDetail>('book') ?? {})
  const [draftBookTypeId, setDraftBookTypeId] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [fetchModalOpen, setFetchModalOpen] = useState(false)
  const [coverPickerOpen, setCoverPickerOpen] = useState(false)
  const [coverCardOpen, setCoverCardOpen] = useState(false)
  // The sidebar's copy of the libraries (same answer) draws the Libraries pill at
  // once when this page has none yet; it is refreshed below either way.
  const sidebarLibraries = useSidebarLists(user?.id).libraries
  const [libraries, setLibraries] = useState<LibraryType[]>(() => mine(lastLibraries) ?? sidebarLibraries)
  const [librariesIn, setLibrariesIn] = useState(() => mine(lastLibraries) != null || sidebarLibraries.length > 0)
  const [libMenuOpen, setLibMenuOpen] = useState(false)
  const libMenuRef = useRef<HTMLDivElement>(null)
  const [libPending, setLibPending] = useState<Set<number>>(new Set())
  // optimistic local library_ids so UI updates instantly
  const [localLibIds, setLocalLibIds] = useState<number[]>(() => seeded<BookDetail>('book')?.library_ids ?? [])
  const [bookStatus, setBookStatus] = useState<ReadingStatus>(() => seedStatus?.status ?? 'unread')
  const [statusKnown, setStatusKnown] = useState(() => known('status'))
  const [progressPct, setProgressPct] = useState<number | null>(() => seedStatus?.progress_pct ?? null)
  const [cfi, setCfi] = useState<string | null>(() => seedStatus?.cfi ?? null)
  // A page that mounted with its answers shows the bar at its value (another
  // book's bar is not this one's to grow from); one that waited grows it.
  const [progressAnimated, setProgressAnimated] = useState(() => known('status'))
  const [statusSaving, setStatusSaving] = useState(false)
  const [rating, setRating] = useState<number | null>(() => seedStatus?.rating ?? null)
  // The stars' fill-in runs only once the pointer is on them, not on load.
  const [ratingSettled, setRatingSettled] = useState(true)
  const [review, setReview] = useState(() => seedStatus?.review ?? '')       // saved review text
  const [reviewDraft, setReviewDraft] = useState('')  // in-progress edit
  const [editingReview, setEditingReview] = useState(false)
  const [kosyncDevice, setKosyncDevice] = useState<string | null>(() => (seedKosync?.linked && seedKosync.device) || null)
  // Where the linked KOSync position stands, for the "Synced from" pill.
  const [kosyncLinked, setKosyncLinked] = useState<{ percentage: number | null; timestamp: number | null } | null>(() =>
    seedKosync?.linked ? { percentage: seedKosync.percentage ?? null, timestamp: seedKosync.timestamp ?? null } : null)
  // Manual KOSync linking (#156): sync documents pushed by a KOSync client
  // (stock KOReader / Readest) that aren't attached to any Tome book yet.
  const [kosyncUnlinked, setKosyncUnlinked] = useState<KosyncUnlinkedDoc[]>(() => (!seedKosync?.linked && seedKosync?.unlinked_documents) || [])
  const [kosyncPickerOpen, setKosyncPickerOpen] = useState(false)
  const [kosyncLinkDoc, setKosyncLinkDoc] = useState('')
  const [kosyncLinking, setKosyncLinking] = useState(false)
  // The library book an entry without a file probably is; null until the answer is in.
  const [libraryMatch, setLibraryMatch] = useState<LibraryMatch | null>(() => seeded<LibraryMatch | null>('match') ?? null)
  const matchAsk = useRef(0)  // counts the questions: only the last one's answer is taken
  const [moveOpen, setMoveOpen] = useState<{ target: BookBrief | null } | null>(null)
  const [annotations, setAnnotations] = useState<Annotation[]>(() => seeded<Annotation[]>('annotations') ?? [])
  const [confirmingHighlight, setConfirmingHighlight] = useState<number | string | null>(null)
  const [highlightsOpen, setHighlightsOpen] = useState(true)
  const tabsId = useId()
  // The side the shown tab was opened from; 0 until one is opened on this page.
  const [turn, setTurn] = useState<1 | -1 | 0>(0)
  const [readingStats, setReadingStats] = useState<ReadingStatsResponse | null>(() => seeded<ReadingStatsResponse>('stats') ?? null)
  const [depth, setDepth] = useState<BookDepthAnswer | null>(() => seeded<BookDepthAnswer>('depth') ?? null)
  const [estimate, setEstimate] = useState<BookEstimate | null>(() => { const e = seeded<BookEstimate>('estimate'); if (e) lastPace = { token: currentToken(), value: e.pace }; return e ?? null })
  // The late answers: the sections under the hero wait for them (or REVEAL_CAP_MS)
  // and arrive together, so none of them lands later and pushes the others.
  const [settled, setSettled] = useState(() => ({ stats: known('stats'), annotations: known('annotations'), estimate: known('estimate'), depth: known('depth') }))
  const settle = (k: keyof typeof settled) => setSettled(v => (v[k] ? v : { ...v, [k]: true }))
  // A page handed its answers by the move from another book has waited already.
  const [capped, setCapped] = useState(() => !!seed?.waited)
  // Mounted with everything a block needs: it just appears with the page.
  const [rise] = useState(() => !(known('book') && known('stats') && known('depth') && known('annotations')))
  const [riseRail] = useState(() => rise || !known('estimate'))
  const [showPositionHistory, setShowPositionHistory] = useState(false)
  const [showShare, setShowShare] = useState(false)
  const [editingNoteId, setEditingNoteId] = useState<number | string | null>(null)
  const [editingNoteDraft, setEditingNoteDraft] = useState('')
  const [descExpanded, setDescExpanded] = useState(false)
  // "Show more" only when the 4-line clamp actually hides text.
  const descRef = useRef<HTMLParagraphElement>(null)
  const [descClamped, setDescClamped] = useState(false)
  // While the description opens or closes it is unclamped and its height runs.
  const [descMoving, setDescMoving] = useState(false)
  const descRun = useRef<Animation | null>(null)
  const descShortH = useRef(0)
  const [downloadMenuOpen, setDownloadMenuOpen] = useState(false)
  const downloadMenuRef = useRef<HTMLDivElement>(null)
  const [seriesVolumes, setSeriesVolumes] = useState<SeriesVolume[]>(() => seeded<SeriesVolume[]>('series') ?? [])
  const [seriesIn, setSeriesIn] = useState(() => known('series'))
  // eslint-disable-next-line lingui/no-unlocalized-strings -- media query (Tailwind lg)
  const [railBeside] = useState(() => window.matchMedia('(min-width: 64rem)').matches)
  const seriesSeeded = useRef(known('series'))
  const seriesPending = useRef(seed && !known('series') ? (seed.pending.series as Promise<SeriesVolume[]> | undefined) ?? null : null)
  const [quickLookId, setQuickLookId] = useState<number | null>(null)
  const [quickLookFrom, setQuickLookFrom] = useState<{ origin?: DOMRect; cover?: string | null }>({})
  const [facets, setFacets] = useState<Facets>({ authors: [], series: [], tags: [], formats: [] })
  const [draftTags, setDraftTags] = useState<string[]>([])
  const [tagInput, setTagInput] = useState('')
  const [adjacent, setAdjacent] = useState<{
    prev: { id: number; title: string; series_index?: number } | null
    next: { id: number; title: string; series_index?: number } | null
    mode: 'series' | 'author' | null
  } | null>(() => seeded('adjacent') ?? null)

  // The late answers in order: past the cap a part never lands above one already shown.
  const below = (settled.stats && settled.depth && settled.annotations) || capped
  const statsIn = settled.stats
  const depthIn = statsIn && settled.depth
  const notesIn = depthIn && settled.annotations
  // The tabs this book has. A tab kept from the last book that this one lacks shows the book.
  const hasReading = !!readingStats && readingStats.own.sessions > 0
  const panes = PANES.filter(p => p === 'book' || (p === 'reading' ? depthIn && hasReading : notesIn && annotations.length > 0))
  // The kept tab may still turn out to be there: its place waits rather than showing the book first.
  const paneWaits = !panes.includes(pane) && (pane === 'reading' ? !depthIn : pane === 'highlights' && !notesIn)
  const shown: Pane = panes.includes(pane) ? pane : 'book'
  // A row drawn while answers were still out stays, so nothing under it moves up.
  const [rowHeld, setRowHeld] = useState(false)
  if (below && !notesIn && !rowHeld) setRowHeld(true)
  const tabRow = panes.length > 1 || rowHeld
  const goPane = (to: Pane) => {
    if (to === shown) return
    setTurn(panes.indexOf(to) > panes.indexOf(shown) ? 1 : -1)
    onPane(to)
  }
  const swipe = useSwipe(d => { const to = panes[panes.indexOf(shown) + d]; if (to) goPane(to) })

  const isDirty = editing && book != null && JSON.stringify(draft) !== JSON.stringify(book)
  // Same rule as the server: an admin changes any book, a member only the
  // books they uploaded. Libraries and sharing stay open to every member.
  const member = isMember(user)
  const canEdit = isAdmin(user) || (member && book != null && user != null && book.added_by === user.id)
  const canDelete = canEdit

  useEffect(() => {
    if (!isDirty) return
    function handleBeforeUnload(e: BeforeUnloadEvent) {
      e.preventDefault()
    }
    window.addEventListener('beforeunload', handleBeforeUnload)
    return () => window.removeEventListener('beforeunload', handleBeforeUnload)
  }, [isDirty])


  useEffect(() => {
    if (!libMenuOpen) return
    function onMouseDown(e: MouseEvent) {
      if (libMenuRef.current && !libMenuRef.current.contains(e.target as Node)) {
        setLibMenuOpen(false)
      }
    }
    // Escape closes the menu and stops there: the page's own Escape (go back)
    // listens on window in the bubble phase and never sees it.
    function onKey(e: KeyboardEvent) {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      setLibMenuOpen(false)
    }
    document.addEventListener('mousedown', onMouseDown)
    window.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      window.removeEventListener('keydown', onKey, true)
    }
  }, [libMenuOpen])

  useEffect(() => {
    if (!downloadMenuOpen) return
    function onMouseDown(e: MouseEvent) {
      if (downloadMenuRef.current && !downloadMenuRef.current.contains(e.target as Node)) {
        setDownloadMenuOpen(false)
      }
    }
    function onKey(e: KeyboardEvent) {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      setDownloadMenuOpen(false)
    }
    document.addEventListener('mousedown', onMouseDown)
    window.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      window.removeEventListener('keydown', onKey, true)
    }
  }, [downloadMenuOpen])

  // Only the entry's owner can move its reading; an admin looking at it is not asked for a match.
  const ownEntry = book?.status === 'no_file' && user != null && book.added_by === user.id
  useEffect(() => {
    if (!ownEntry || libraryMatch) return
    const nth = ++matchAsk.current
    const asked = (seed?.pending.match as Promise<LibraryMatch | null> | undefined) ?? api.get<LibraryMatch>(libraryMatchUrl(id))
    asked.catch(() => null).then(r => { if (matchAsk.current === nth) setLibraryMatch(r ?? NO_MATCH) })
    return () => { matchAsk.current++ }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, when the entry is in
  }, [ownEntry])
  /** Asks again for the edited entry: its title, author, ISBN and volume decide the match. The
   *  answer lands when it comes; without one the page keeps the match it had. */
  function askMatchAgain() {
    if (!ownEntry) return
    const nth = ++matchAsk.current
    api.get<LibraryMatch>(libraryMatchUrl(id)).catch(() => null)
      .then(r => { if (matchAsk.current === nth) setLibraryMatch(had => r ?? had ?? NO_MATCH) })
  }
  // The hero waits for that answer (briefly) so its lines do not change under the reader.
  const matchIn = !ownEntry || libraryMatch != null || capped

  // Before paint: "Show more" arriving a frame late would push the sections under it.
  useLayoutEffect(() => {
    const el = descRef.current
    if (!el) { setDescClamped(false); return }
    // Not while it moves: it is unclamped then; it measures again when the clamp is back.
    const measure = () => { if (!descExpanded && !descMoving) setDescClamped(el.scrollHeight > el.clientHeight + 1) }
    measure()
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [book?.description, editing, descExpanded, descMoving, loading, devicesIn, matchIn, settled, capped, shown])

  const bookIn = book != null
  useEffect(() => {
    if (!bookIn) return
    const name = book?.series
    // The first answer came with the page, or is on its way with it.
    if (seriesSeeded.current) { seriesSeeded.current = false; return }
    const first = seriesPending.current
    seriesPending.current = null
    if (!name) { setSeriesVolumes([]); setSeriesIn(true); return }
    ;(first ?? api.get<{ books: SeriesVolume[] }>(seriesDetailUrl(name)).then(d => d.books ?? []))
      .then(setSeriesVolumes)
      .catch(() => setSeriesVolumes([]))
      .finally(() => setSeriesIn(true))
  }, [bookIn, book?.series])

  // The series page's hero (its first volume with a cover), fetched and decoded
  // once this page is idle: every link to the series hands it on, so the series
  // page paints it in its first frame, hovered first or not.
  const seriesHeroId = seriesVolumes.find(v => v.cover_path)?.id
  useEffect(() => {
    const name = book?.series
    if (!name || seriesHeroId == null) return
    const hint = () => { hintSeries(name, coverSrc(seriesHeroId, { w: 400 })); prefetchSeries(name) }
    if (typeof window.requestIdleCallback !== 'function') {
      const timer = setTimeout(hint, 300)
      return () => clearTimeout(timer)
    }
    const idle = window.requestIdleCallback(hint, { timeout: 1500 })
    return () => window.cancelIdleCallback(idle)
  }, [book?.series, seriesHeroId])

  // Waiting to swap to another book: this page is on its way out, so its
  // shortcuts (r, e, Escape) must not act on the outgoing book.
  const swapping = next != null
  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if (e.defaultPrevented || swapping) return
      // A dialog (ModalShell, the quick look) owns the keyboard while open.
      if (isModalOpen() || quickLookId != null) return
      const tag = (e.target as HTMLElement).tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      if (e.key === 'Escape') {
        // The page's own overlays first: an open menu closes itself (capture
        // listeners above); the inline delete confirm cancels; Edit mode never
        // leaves the page with unsaved changes behind.
        if (libMenuOpen || downloadMenuOpen || kosyncPickerOpen) return
        if (confirmDelete) { e.preventDefault(); setConfirmDelete(false); return }
        if (editing) return
        e.preventDefault()
        navigate(-1)
        return
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return
      if (e.key === 'r' && book) {
        const hasReadableFile = book.files?.some(f => ['epub', 'cbz', 'cbr', 'pdf'].includes(f.format))
        if (hasReadableFile) {
          navigate(`/reader/${book.id}`)
        }
        return
      }
      if (e.key === 'e' && canEdit) {
        e.preventDefault()
        if (editing) {
          cancelEdit()
        } else {
          startEdit()
        }
        return
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [navigate, book, editing, canEdit, quickLookId, libMenuOpen, downloadMenuOpen, kosyncPickerOpen, confirmDelete, swapping, shown])

  useEffect(() => {
    if (!id) return
    dropBookSeed(Number(id))
    // The shell scrolls inside <main>; a new book starts at its top.
    document.querySelector('main')?.scrollTo(0, 0)
    const urls = bookRequests(id)
    // An answer that came with the page is in its state already; one on its way is taken, not asked again.
    const load = <T,>(k: Exclude<SeedKey, 'series' | 'depth' | 'match'>): Promise<T> | null =>
      known(k) ? null : ((seed?.pending[k] as Promise<T> | undefined) ?? api.get<T>(urls[k]))
    load<BookDetail>('book')
      ?.then(b => { setBook(b); setDraft(b); setLocalLibIds(b.library_ids ?? []) })
      .catch(() => setError(t`Book not found`))
      .finally(() => setLoading(false))
    // With a copy from the last book the refresh waits until the page is in (one request fewer while it loads).
    const libs = () => { const token = currentToken(); return api.get<LibraryType[]>('/libraries').then(l => { lastLibraries = { token, value: l }; setLibraries(l); setLibrariesIn(true) }).catch(() => toast.error(t`Failed to load libraries`)) }
    const libsLater = librariesIn ? setTimeout(libs, 1500) : (libs(), undefined)
    load<BookStatus>('status')?.then(s => { setBookStatus(s.status); setStatusKnown(true); setProgressPct(s.progress_pct); setCfi(s.cfi ?? null); setProgressAnimated(false); setRating(s.rating ?? null); setReview(s.review ?? ''); setEditingReview(false) }).catch(() => setStatusKnown(true))
    load<typeof adjacent>('adjacent')?.then(setAdjacent).catch(() => {})
    load<KosyncStatus>('kosync')
      ?.then(r => {
        if (r.linked && r.device) setKosyncDevice(r.device)
        setKosyncLinked(r.linked ? { percentage: r.percentage ?? null, timestamp: r.timestamp ?? null } : null)
        setKosyncUnlinked(!r.linked && r.unlinked_documents ? r.unlinked_documents : [])
      })
      .catch(() => {})  // KOSync is optional - silent fail is fine
    load<Annotation[]>('annotations')?.then(setAnnotations).catch(() => {}).finally(() => settle('annotations'))
    load<ReadingStatsResponse>('stats')?.then(setReadingStats).catch(() => {}).finally(() => settle('stats'))
    if (!known('depth')) ((seed?.pending.depth as Promise<BookDepthAnswer> | undefined) ?? fetchBookDepth(id)).then(setDepth).catch(() => {}).finally(() => settle('depth'))
    const paceToken = currentToken()
    load<BookEstimate>('estimate')?.then(e => { lastPace = { token: paceToken, value: e.pace }; setEstimate(e) }).catch(() => {}).finally(() => settle('estimate'))
    const cap = setTimeout(() => setCapped(true), REVEAL_CAP_MS)
    return () => { clearTimeout(cap); clearTimeout(libsLater) }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per mount (the page is keyed on the book)
  }, [id])

  // The neighbours' covers, fetched ahead so previous/next paints its cover at once.
  useEffect(() => {
    for (const n of [adjacent?.prev, adjacent?.next]) {
      const v = n && seriesVolumes.find(x => x.id === n.id)
      if (v?.cover_path) new Image().src = coverSrc(v.id, { w: 160, v: v.updated_at })
    }
  }, [adjacent, seriesVolumes])

  // Moving to another book: its hero shows at the top while the rest loads.
  const heroTitleRef = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (!next && heroTitleRef.current) heroTitleH = heroTitleRef.current.offsetHeight
  })
  const nextId = next?.id
  useLayoutEffect(() => {
    if (nextId != null) document.querySelector('main')?.scrollTo(0, 0)
  }, [nextId])
  // The step's cue, on the book shown now (the one moved to, or this one once it is in).
  const coverRef = useRef<HTMLDivElement>(null)
  const shownId = nextId ?? book?.id
  useLayoutEffect(() => {
    if (shownId != null) playCue(shownId, [coverRef.current, heroTitleRef.current])
  }, [shownId])

  // Animate progress bar from 0 after it loads (one frame at 0 first)
  useEffect(() => {
    if (progressPct != null && progressPct > 0 && !progressAnimated) {
      const t = setTimeout(() => setProgressAnimated(true), 20)
      return () => clearTimeout(t)
    }
  }, [progressPct, progressAnimated])

  async function toggleLibrary(libId: number) {
    if (!book || libPending.has(libId)) return
    const inLib = localLibIds.includes(libId)
    // optimistic update
    setLocalLibIds(prev => inLib ? prev.filter(x => x !== libId) : [...prev, libId])
    setLibPending(prev => new Set(prev).add(libId))
    try {
      if (inLib) {
        await api.delete(`/libraries/${libId}/books/${book.id}`)
      } else {
        await api.post(`/libraries/${libId}/books`, { book_ids: [book.id] })
      }
    } catch {
      // revert on error
      setLocalLibIds(prev => inLib ? [...prev, libId] : prev.filter(x => x !== libId))
    } finally {
      setLibPending(prev => { const s = new Set(prev); s.delete(libId); return s })
    }
  }

  // The bar keeps its width and moves to the new one (progressAnimated stays
  // set); only a bar that was not shown yet grows from zero.
  function applyStatus(s: BookStatus) {
    setBookStatus(s.status)
    setProgressPct(s.progress_pct)
    setCfi(s.cfi ?? null)
  }

  async function restoreStatus(prev: { status: ReadingStatus; progress_pct: number | null; cfi: string | null }) {
    if (!id) return
    try {
      // Send progress + cfi back too, so undoing an "unread" (which clears them) restores your position.
      const restored = await api.put<BookStatus>(`/books/${id}/status`, prev)
      applyStatus(restored)
    } catch {
      toast.error(t`Failed to undo`)
    }
  }

  const STATUS_LABEL: Record<ReadingStatus, string> = {
    unread: t`Marked unread, reading progress cleared`,
    reading: t`Marked as reading`,
    read: t`Marked as read`,
    shelved: t`Put on hold, kept your progress`,
    want_to_read: t`Added to Want to Read`,
  }

  async function handleStatusChange(s: ReadingStatus) {
    if (!id || statusSaving || s === bookStatus) return
    const prev = { status: bookStatus, progress_pct: progressPct, cfi }
    setStatusSaving(true)
    setBookStatus(s)
    try {
      const updated = await api.put<BookStatus>(`/books/${id}/status`, { status: s })
      applyStatus(updated)
      toast.info(STATUS_LABEL[s], { action: { label: t`Undo`, onClick: () => restoreStatus(prev) } })
    } catch {
      setBookStatus(prev.status)
      toast.error(t`Failed to update reading status`)
    } finally {
      setStatusSaving(false)
    }
  }

  async function linkKosyncDocument() {
    if (!id || !kosyncLinkDoc || kosyncLinking) return
    setKosyncLinking(true)
    try {
      await api.post(`/books/${id}/link-kosync`, { document: kosyncLinkDoc })
      // Linking applies the synced progress to this book - refresh both.
      const [ks, s] = await Promise.all([
        api.get<KosyncStatus>(`/books/${id}/kosync-progress`),
        api.get<BookStatus>(`/books/${id}/status`),
      ])
      if (ks.linked && ks.device) setKosyncDevice(ks.device)
      setKosyncLinked(ks.linked ? { percentage: ks.percentage ?? null, timestamp: ks.timestamp ?? null } : null)
      setKosyncUnlinked(!ks.linked && ks.unlinked_documents ? ks.unlinked_documents : [])
      applyStatus(s)
      // The reading recorded for that document (sessions, highlights) is on
      // this book now: show it without a reload.
      refreshStats()
      api.get<Annotation[]>(`/books/${id}/annotations?include_clippings=1&tz_offset=${new Date().getTimezoneOffset()}`).then(setAnnotations).catch(() => {})
      setKosyncPickerOpen(false)
      toast.info(t`KOReader sync linked`)
    } catch {
      toast.error(t`Failed to link sync document`)
    } finally {
      setKosyncLinking(false)
    }
  }

  async function saveRating(next: number | null) {
    if (!id) return
    const prev = rating
    setRating(next)                  // optimistic
    try {
      await api.put<BookStatus>(`/books/${id}/rating`, { rating: next })
    } catch {
      setRating(prev)
      toast.error(t`Failed to save rating`)
    }
  }

  function startEditingReview() {
    setReviewDraft(review)
    setEditingReview(true)
  }

  async function saveReview() {
    if (!id) return
    const next = reviewDraft.trim()
    setReview(next)                  // optimistic - collapse to rendered view
    setEditingReview(false)
    try {
      await api.put<BookStatus>(`/books/${id}/rating`, { review: next || null })
    } catch {
      toast.error(t`Failed to save review`)
    }
  }

  async function handleDelete() {
    if (!book) return
    setDeleting(true)
    try {
      await api.delete(`/books/${book.id}`)
      toast.success(t`Book deleted`)
      navigate('/')
    } catch (err) {
      const msg = err instanceof Error ? err.message : t`Delete failed`
      setError(msg)
      toast.error(msg)
      setDeleting(false)
      setConfirmDelete(false)
    }
  }

  function startEdit() {
    if (!book) return
    setDraft({ ...book })
    setDraftTags(book.tags.map(t => t.tag))
    setDraftBookTypeId(book.book_type_id ?? null)
    setEditing(true)
    // The fields to edit are the book's own.
    goPane('book')
    api.get<Facets>('/books/facets').then(setFacets).catch(() => toast.error(t`Failed to load facets`))
  }
  function cancelEdit() {
    if (!book) return
    setDraft({ ...book })
    setDraftTags(book.tags.map(t => t.tag))
    setDraftBookTypeId(book.book_type_id ?? null)
    setTagInput('')
    setEditing(false)
  }

  async function saveEdit() {
    if (!book) return
    setSaving(true)
    try {
      const updated = await api.put<BookDetail>(`/books/${book.id}`, {
        title: draft.title,
        subtitle: draft.subtitle,
        author: draft.author,
        series: draft.series,
        series_index: draft.series_index,
        isbn: draft.isbn,
        publisher: draft.publisher,
        description: draft.description,
        language: draft.language,
        year: draft.year,
        tags: draftTags,
        book_type_id: draftBookTypeId,
        content_type: draft.content_type,
      })
      askMatchAgain()
      setBook(updated)
      setDraftTags(updated.tags.map(t => t.tag))
      setDraftBookTypeId(updated.book_type_id ?? null)
      setEditing(false)
      toast.success(t`Metadata saved`)
    } catch (err) {
      setError(err instanceof Error ? err.message : t`Save failed`)
      toast.error(err instanceof Error ? err.message : t`Save failed`)
    } finally {
      setSaving(false)
    }
  }

  function field(key: keyof BookDetail) {
    return (draft as Record<string, unknown>)[key] as string | undefined
  }
  function setField(key: keyof BookDetail, value: string) {
    setDraft(d => ({ ...d, [key]: value || null }))
  }

  // Until the book is in: the page frame, its hero from the preview when a
  // link handed one over, else the cover's box and the title's lines held
  // empty (no loader in the middle of an empty page).
  if (loading || !devicesIn || !matchIn) return (
    <>
      <PageBody width="wide">
        <div className={cn(HEADER_CLS, 'content-start')} style={heldHeader ? { minHeight: heldHeader } : undefined}>
          <nav className={CRUMBS_CLS} aria-label={t`Breadcrumb`}>
            <Link to="/?tab=books" className="shrink-0 hover:text-foreground transition-colors"><Trans>All books</Trans></Link>
            {preview?.fromNoSeries && !preview.series && (
              <>
                <span aria-hidden>/</span>
                <Link to="/?tab=books&no_series=true" className="shrink-0 hover:text-foreground transition-colors"><Trans>No series</Trans></Link>
              </>
            )}
          </nav>
        </div>
        <div className={GRID_CLS} aria-busy>
          <div className={RAIL_COVER_CLS}>
            <div className={COVER_CLS} style={preview ? { boxShadow: 'var(--cover-bloom-hero)' } : undefined} data-hero-cover={preview?.id}>
              {preview && <HeroCover thumb={preview.cover} full={null} alt={preview.title} color={preview.coverColor} />}
            </div>
          </div>
          <div className={MAIN_COL_CLS}>
            {!preview ? (
              <div className={HERO_CLS}>
                <div className="mt-2 h-[34px] w-3/5 rounded-[8px] bg-muted" />
                <div className="mt-3 h-[18px] w-2/5 rounded-[6px] bg-muted/70" />
              </div>
            ) : (
            <div className={HERO_CLS}>
              {preview.series && (
                <button type="button" className={SERIES_LINE_CLS}>
                  {preview.series}{preview.series_index != null && (() => { const v = preview.series_index; return <> · <Trans>Volume {v}</Trans></> })()}
                </button>
              )}
              <h1 className={TITLE_CLS}>{preview.title}</h1>
              {preview.author && <button type="button" className={AUTHOR_CLS}>{preview.author}</button>}
            </div>
            )}
          </div>
        </div>
      </PageBody>
      {/* The page's children are a list (PageBody, then its dialogs); the same
          shape here lets React keep the hero element when the page arrives. */}
      {null}
    </>
  )

  if (error || !book) return (
    <>
      <div className="flex h-full min-h-[60vh] flex-col items-center justify-center gap-3 text-center">
        <p className="text-muted-foreground">{error ?? t`Book not found`}</p>
        <Link to="/" className="text-sm text-primary hover:underline"><Trans>Back to library</Trans></Link>
      </div>
    </>
  )

  // ── Pieces ──────────────────────────────────────────────────────────────────

  // Show more / less: the paragraph's height runs from where it is to the
  // other state (220 ms); a second click turns it around midway. The clamp
  // (with its ellipsis) is off while it moves and comes back when it is short.
  function toggleDescription() {
    const el = descRef.current
    const open = !descExpanded
    // eslint-disable-next-line lingui/no-unlocalized-strings -- media query
    if (!el || window.matchMedia('(prefers-reduced-motion: reduce)').matches) { setDescExpanded(open); return }
    const from = el.getBoundingClientRect().height
    if (open && !descMoving) descShortH.current = from
    descRun.current?.cancel()
    flushSync(() => { setDescExpanded(open); setDescMoving(true) })
    const short = descShortH.current || 4 * parseFloat(getComputedStyle(el).lineHeight)
    const to = open ? el.scrollHeight : short
    el.style.overflow = 'hidden'
     
    const run = el.animate([{ height: `${from}px` }, { height: `${to}px` }], { duration: 220, easing: EASE_CSS })
    descRun.current = run
    run.onfinish = () => {
      if (descRun.current !== run) return
      el.style.overflow = ''
      descRun.current = null
      setDescMoving(false)
    }
  }

  const refreshStats = () => {
    if (id) fetchBookDepth(id).then(setDepth).catch(() => {})
    return api.get<ReadingStatsResponse>(`/books/${id}/reading-stats?tz_offset=${new Date().getTimezoneOffset()}`).then(setReadingStats).catch(() => {})
  }

  async function deleteHighlight(annotationId: number | string) {
    try {
      await api.delete(`/annotations/${annotationId}`)
      setAnnotations(prev => prev.filter(a => a.id !== annotationId))
      setConfirmingHighlight(null)
      toast.success(t`Highlight deleted`)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : t`Failed to delete highlight`)
    }
  }

  async function saveHighlightNote(annotationId: number | string) {
    try {
      const note = editingNoteDraft.trim() || null
      await api.put(`/annotations/${annotationId}`, { note })
      setAnnotations(prev => prev.map(a => (a.id === annotationId ? { ...a, note } : a)))
      setEditingNoteId(null)
      toast.success(note ? t`Note saved, syncs to your devices` : t`Note removed`)
    } catch (e) {
      toast.error(e instanceof Error ? e.message : t`Failed to save note`)
    }
  }

  async function downloadOne(f: BookFile) {
    if (!book) return
    setDownloadMenuOpen(false)
    setDownloadingId(f.id)
    try { await downloadFile(book, f) }
    catch { toast.error(t`Download failed`) }
    finally { setDownloadingId(null) }
  }

  // A book with a word count always gets an estimate: its slot is held (filled
  // at once from the last pace seen), so the rail need not wait for the answer.
  const pace = mine(lastPace)
  const shownEstimate = estimate ?? (book.word_count && pace ? estimateFromPace(book.word_count, pace) : null)
  // On a phone the rail comes after the whole column, the series strip included.
  const belowRail = railBeside
    ? (below && (settled.estimate || !!book.word_count)) || capped
    : notesIn && seriesIn && (settled.estimate || !!book.word_count || capped)
  // While the next book loads, everything of this one but the hero's lines dims and stops taking input.
  const dim = cn('transition-opacity duration-150', next && 'pointer-events-none opacity-40')
  const readable = book.files.some(f => ['epub', 'cbz', 'cbr', 'pdf'].includes(f.format))
  const showProgress = progressPct != null && progressPct > 0 && bookStatus !== 'unread'
  const pctShown = Math.round(progressPercent(progressPct))
  const typeLabel = bookTypes.find(bt => bt.id === book.book_type_id)?.label
  const seriesHref = book.series ? `/?tab=series&series_detail=${encodeURIComponent(book.series)}` : null
  const shortDay = (d: Date) => d.toLocaleDateString(i18n.locale, { month: 'short', day: 'numeric' })
  /* eslint-disable lingui/no-unlocalized-strings -- Tailwind classes */
  const inputCls = INPUT_CLASS
  const smallCaps = 'text-[12px] font-bold uppercase tracking-[0.1em] text-muted-foreground'
  const menuCls = 'absolute top-full mt-1.5 z-40 min-w-52 max-w-[calc(100vw-2rem)] overflow-hidden rounded-xl bg-card p-1 shadow-lg ring-1 ring-panel-ring'
  /* eslint-enable lingui/no-unlocalized-strings */

  const STATUS_PILLS: { id: ReadingStatus; label: string; title?: string }[] = [
    { id: 'unread', label: t`Unread` },
    { id: 'reading', label: t`Reading` },
    { id: 'read', label: t`Read` },
    { id: 'want_to_read', label: t`Want to read`, title: t`Queue this book up next` },
    { id: 'shelved', label: t`On hold`, title: t`Set aside, keeps your progress` },
  ]

  // ── Header line: where you are, previous/next volume, the page's actions ────

  // What the next page's hero starts with: the neighbour's title in this
  // series and the cover thumbnail the strip shows (fetched ahead above).
  const neighbour = (n: { id: number; title: string; series_index?: number }): BookPreview => {
    const v = seriesVolumes.find(x => x.id === n.id)
    const sameSeries = adjacent?.mode === 'series' && !!book.series
    return {
      id: n.id, title: n.title,
      author: adjacent?.mode ? book.author : undefined,
      series: sameSeries ? book.series : undefined,
      series_index: sameSeries ? (n.series_index ?? v?.series_index ?? null) : undefined,
      cover: v ? (v.cover_path ? coverSrc(v.id, { w: 160, v: v.updated_at }) : null) : undefined,
      coverColor: v?.cover_color ?? null,
      // Stepping on from a book opened from the "No series" list keeps the way back to it.
      ...(preview?.fromNoSeries && { fromNoSeries: true }),
    }
  }

  // Pointed at or pressed before this page went idle: the series hero is asked for then.
  // Its answers are asked for again then when a few seconds old (a status may have changed).
  const warm = () => {
    if (!book.series) return
    if (seriesHeroId != null) hintSeries(book.series, coverSrc(seriesHeroId, { w: 400 }))
    prefetchSeries(book.series, SERIES_WARM_MS)
  }
  // Opening the series: the cover nearest the link grows into the series
  // hero (the crumb: this book's hero; "Open series": the series' first
  // cover in the strip below it); going back it lands on this hero.
  const toSeries = (from: 'hero' | 'strip') => (e: ReactMouseEvent<HTMLAnchorElement>) => {
    if (!book.series || !isPlainClick(e)) return
    e.preventDefault()
    prefetchSeries(book.series, SERIES_WARM_MS)
    const el = from === 'hero' ? coverRef.current : stripCover(e.currentTarget) ?? coverRef.current
    openSeries(book.series, el, {
      near: e.currentTarget,
      from: {
        id: book.id, title: book.title, author: book.author, series: book.series, series_index: book.series_index,
        cover: book.cover_path ? heroCoverSrc(book) : null, coverColor: book.cover_color,
      },
    })
  }
  const warmSeries = { onPointerEnter: warm, onPointerDown: warm, onFocus: warm }

  const crumbs = (
    <nav className={CRUMBS_CLS} aria-label={t`Breadcrumb`}>
      <Link to="/?tab=books" className="shrink-0 hover:text-foreground transition-colors"><Trans>All books</Trans></Link>
      {preview?.fromNoSeries && !book.series && (
        <>
          <span aria-hidden>/</span>
          <Link to="/?tab=books&no_series=true" className="shrink-0 hover:text-foreground transition-colors"><Trans>No series</Trans></Link>
        </>
      )}
      {book.series && seriesHref ? (
        <>
          <span aria-hidden>/</span>
          <SeriesLink name={book.series} {...warmSeries} onClick={toSeries('hero')} className="truncate hover:text-foreground transition-colors">{book.series}</SeriesLink>
        </>
      ) : adjacent?.mode === 'author' && book.author ? (
        <>
          <span aria-hidden>/</span>
          <Link to={`/?tab=books&author=${encodeURIComponent(book.author)}`} className="truncate hover:text-foreground transition-colors">{book.author}</Link>
        </>
      ) : null}
      {adjacent && (adjacent.prev || adjacent.next) && (
        <span className="ml-1 inline-flex shrink-0 items-center">
          {adjacent.prev ? (
            <BookLink book={neighbour(adjacent.prev)} cover={null} title={adjacent.prev.title} aria-label={t`Previous volume`}
              onClick={() => { cue = { id: adjacent.prev!.id, dir: -1, at: performance.now(), started: 0 } }}
              className={cn('grid h-7 w-7 place-items-center rounded-full hover:bg-secondary hover:text-foreground touch-feedback', PRESS)}>
              <ChevronLeft className="h-4 w-4" />
            </BookLink>
          ) : <span className="grid h-7 w-7 place-items-center opacity-30" aria-hidden><ChevronLeft className="h-4 w-4" /></span>}
          {adjacent.next ? (
            <BookLink book={neighbour(adjacent.next)} cover={null} title={adjacent.next.title} aria-label={t`Next volume`}
              onClick={() => { cue = { id: adjacent.next!.id, dir: 1, at: performance.now(), started: 0 } }}
              className={cn('grid h-7 w-7 place-items-center rounded-full hover:bg-secondary hover:text-foreground touch-feedback', PRESS)}>
              <ChevronRight className="h-4 w-4" />
            </BookLink>
          ) : <span className="grid h-7 w-7 place-items-center opacity-30" aria-hidden><ChevronRight className="h-4 w-4" /></span>}
        </span>
      )}
    </nav>
  )

  const actionsMode = editing ? 'edit' : confirmDelete ? 'confirm' : 'view'
  const pageActions = editing ? (
    <div className="flex items-center gap-1.5">
      <Pill variant="quiet" onClick={cancelEdit}><X className="h-4 w-4" /><Trans>Cancel</Trans></Pill>
      <Pill variant="primary" onClick={saveEdit} disabled={saving}>
        {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
        {saving ? t`Saving…` : t`Save`}
      </Pill>
    </div>
  ) : confirmDelete ? (
    <div className="flex items-center gap-1.5">
      {(() => { const title = book.title; return <span className="hidden max-w-[220px] truncate text-[14px] text-muted-foreground sm:inline"><Trans>Delete "{title}"?</Trans></span> })()}
      <Pill variant="quiet" onClick={() => setConfirmDelete(false)}><Trans>Cancel</Trans></Pill>
      <Pill onClick={handleDelete} disabled={deleting} className="bg-destructive text-white hover:bg-destructive/90">
        {deleting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
        {deleting ? t`Deleting…` : t`Delete`}
      </Pill>
    </div>
  ) : (
    <div className="-mr-2 ml-auto flex flex-wrap items-center justify-end gap-0.5">
      {/* First, so its late arrival or longer label ("Finish by Dec 31") moves nothing to its right. */}
      {/* Its slot is held on every book at its widest label (unseen under it), so a read volume,
          which has none, or one with a goal leaves the actions and the previous/next arrows where they were. */}
      {book.content_type !== 'chapter' && (
        <span className="grid">
          <span className="invisible col-start-1 row-start-1 flex justify-end" aria-hidden inert>
            <FinishByReserve />
          </span>
          <span className="col-start-1 row-start-1 flex justify-end">
            <FinishByPill target={{ bookId: book.id, title: book.title, cover: book.cover_path ? book.id : null }} done={bookStatus === 'read'} pending={!statusKnown} iconOnPhone />
          </span>
        </span>
      )}
      {canEdit && (
        <Pill variant="quiet" onClick={startEdit} aria-label={t`Edit`}>
          <Edit2 className="h-4 w-4" /><span className="hidden sm:inline"><Trans>Edit</Trans></span>
        </Pill>
      )}
      {canEdit && book.content_type !== 'chapter' && (
        <Pill variant="quiet" onClick={() => setFetchModalOpen(true)} aria-label={t`Fetch metadata`}>
          <Sparkles className="h-4 w-4" /><span className="hidden sm:inline"><Trans>Fetch metadata</Trans></span>
        </Pill>
      )}
      {/* A book without a file is a personal reading record: it never goes into a library. */}
      {/* An admin edits every library: until the list is in, the pill holds its place unseen. */}
      {member && book.status !== 'no_file' && (libraries.some(l => l.can_edit) || (!librariesIn && isAdmin(user))) && (
        <div className="relative" ref={libMenuRef}>
          <Pill variant="quiet" onClick={() => setLibMenuOpen(o => !o)} aria-expanded={libMenuOpen} aria-label={t`Libraries`}
            disabled={!librariesIn} aria-hidden={!librariesIn || undefined} tabIndex={librariesIn ? undefined : -1}
            className={cn(libMenuOpen && 'bg-secondary text-foreground', !librariesIn && 'invisible')}>
            <LibraryIcon className="h-4 w-4" /><span className="hidden sm:inline"><Trans>Libraries</Trans></span>
            {localLibIds.length > 0 && (
              <span className="ml-0.5 grid h-5 min-w-5 place-items-center rounded-full bg-secondary px-1.5 text-[12px] font-semibold tabular-nums text-foreground">
                <RunningNumber value={localLibIds.length} />
              </span>
            )}
          </Pill>
          <Pop open={libMenuOpen} origin="top" role="menu" className={cn(menuCls, 'left-0 w-60 origin-top-left sm:left-auto sm:right-0 sm:origin-top-right')}>
              <p className="px-3 pb-1.5 pt-2 text-[12px] font-bold uppercase tracking-[0.1em] text-muted-foreground">
                <Trans>Add to library</Trans>
              </p>
              {libraries.filter(l => l.can_edit).map(lib => {
                const inLib = localLibIds.includes(lib.id)
                const pending = libPending.has(lib.id)
                return (
                  <div key={lib.id} className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-[14px] hover:bg-secondary transition-colors">
                    {pending
                      ? <Loader2 className="h-4 w-4 shrink-0 animate-spin text-muted-foreground" />
                      : <NamedIcon icon={lib.icon} className="h-4 w-4 shrink-0 text-muted-foreground" />}
                    <Link to={`/?tab=books&library_id=${lib.id}`} onClick={() => setLibMenuOpen(false)}
                      className="min-w-0 flex-1 truncate text-foreground hover:text-primary transition-colors">
                      {lib.name}
                    </Link>
                    <button type="button" role="menuitemcheckbox" aria-checked={inLib}
                      onClick={() => toggleLibrary(lib.id)} disabled={pending}
                      className="grid h-7 w-7 shrink-0 place-items-center rounded-full hover:bg-surface-hover transition-colors disabled:opacity-60"
                      title={inLib ? t`Remove from library` : t`Add to library`}
                      aria-label={inLib ? t`Remove from library` : t`Add to library`}>
                      <span className={cn('grid h-[18px] w-[18px] place-items-center rounded-[5px] transition-colors',
                        inLib ? 'bg-primary' : 'ring-1 ring-border')}>
                        {inLib && <Check className="h-3 w-3 text-primary-foreground" strokeWidth={3} />}
                      </span>
                    </button>
                  </div>
                )
              })}
          </Pop>
        </div>
      )}
      {member && book.status !== 'no_file' && (
        <Pill variant="quiet" onClick={() => setShowShare(true)} title={t`Share this book as a public page with its metadata only`} aria-label={t`Share`}>
          <Share2 className="h-4 w-4" /><span className="hidden sm:inline"><Trans>Share</Trans></span>
        </Pill>
      )}
      {canDelete && (
        <Pill variant="destructive" icon onClick={() => setConfirmDelete(true)} aria-label={t`Delete`} title={t`Delete`}>
          <Trash2 className="h-4 w-4" />
        </Pill>
      )}
    </div>
  )

  // ── Rail: cover, files, details, genres ─────────────────────────────────────

  // Moving to another book: its cover takes the hero now (keyed, so the old
  // picture is gone at once instead of lingering under a loading one).
  const openCoverCard = () => { if (!next) setCoverCardOpen(true) }
  const cover = (
    <div
      className={cn(COVER_CLS, !next && 'group cursor-zoom-in outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background')}
      style={{ boxShadow: 'var(--cover-bloom-hero)' }}
      onClick={openCoverCard}
      onKeyDown={e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openCoverCard() }
      }}
      onPointerEnter={() => { void loadCoverCard() }}
      onFocus={() => { void loadCoverCard() }}
      role={next ? undefined : 'button'}
      tabIndex={next ? undefined : 0}
      aria-label={next ? undefined : t`Show the cover large`}
      data-hero-cover={next?.id ?? book.id}
      ref={coverRef}
    >
      {next ? (
        next.cover !== undefined
          ? <HeroCover key={next.id} thumb={next.cover} full={null} alt={next.title} color={next.coverColor} />
          : <CoverImage key={next.id} src={coverSrc(next.id, { w: 400 })} alt={next.title} loading="eager" color={next.coverColor} iconClassName="w-12 h-12" />
      ) : (
      <HeroCover
        thumb={book.cover_path ? preview?.cover : null}
        full={book.cover_path ? heroCoverSrc(book) : null}
        alt={book.title}
        color={book.cover_color ?? preview?.coverColor}
      />
      )}
      {!next && (
        <div aria-hidden className="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/30 opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100">
          <Maximize2 className="h-7 w-7 text-white drop-shadow" />
        </div>
      )}
    </div>
  )

  const fileLines = book.files.length > 0 ? (
    <div className="mt-4 space-y-1 px-1">
      {book.files.map(f => (
        <div key={f.id} className="flex items-center justify-between gap-3 text-[13px] text-muted-foreground">
          <span className="flex min-w-0 items-baseline gap-2">
            <span className="uppercase">{f.format}</span>
            {/* Imported from Calibre to use in place: Tome only reads this file. */}
            {f.external && <span data-file-external className="truncate text-muted-foreground/80"><Trans>In Calibre folder</Trans></span>}
          </span>
          {f.file_size ? <span className="tabular-nums">{formatBytes(f.file_size)}</span> : null}
        </div>
      ))}
    </div>
  ) : null

  // The label says "Words"; the value is the number alone.
  const wordsValue = book.word_count != null ? book.word_count.toLocaleString(i18n.locale) : null

  const details = editing ? (
    <div className="grid grid-cols-1 gap-y-3">
      <EditField label={t`Year`} value={field('year') ?? ''} onChange={v => setField('year', v)} type="number" placeholder="2024" />
      <EditField label={t`Language`} value={field('language') ?? ''} onChange={v => setField('language', v)} placeholder="en" />
      <EditField label={t`ISBN`} value={field('isbn') ?? ''} onChange={v => setField('isbn', v)} placeholder="978-..." />
      <EditField label={t`Publisher`} value={field('publisher') ?? ''} onChange={v => setField('publisher', v)} placeholder={t`Publisher`} />
      <div>
        <FormLabel htmlFor="edit-type"><Trans>Type</Trans></FormLabel>
        <Select id="edit-type" value={draftBookTypeId ?? ''} onChange={e => setDraftBookTypeId(e.target.value ? Number(e.target.value) : null)}>
          <option value="">{t`No type`}</option>
          {bookTypes.map(bt => <option key={bt.id} value={bt.id}>{bt.label}</option>)}
        </Select>
      </div>
      <div>
        <FormLabel htmlFor="edit-content"><Trans>Content</Trans></FormLabel>
        <Select id="edit-content" value={draft.content_type ?? 'volume'} onChange={e => setDraft(d => ({ ...d, content_type: e.target.value }))}>
          <option value="volume">{t`Volume`}</option>
          <option value="chapter">{t`Chapter`}</option>
        </Select>
      </div>
    </div>
  ) : (
    <div className="grid grid-cols-2 gap-x-4 gap-y-4">
      {book.year != null && <Field label={t`Year`} value={String(book.year)} />}
      {book.language && <Field label={t`Language`} value={book.language} />}
      {book.files.length > 0 && <Field label={t`Format`} value={book.files.map(f => f.format.toUpperCase()).join(', ')} />}
      {/* How long the whole book would take at your pace (#187). In-progress
          books additionally get "Est. remaining" among the reading facts. */}
      {shownEstimate?.seconds != null ? (
        <Field label={t`Est. read time`} value={
          <span title={[shownEstimate.days != null ? formatEstimateDays(shownEstimate.days) : null, describePace(shownEstimate.pace, shownEstimate.method)].filter(Boolean).join(' · ')}>
            {formatEstimateHours(shownEstimate.seconds)}
          </span>
        } />
      ) : !settled.estimate && book.word_count ? (
        <Field label={t`Est. read time`} value={<span className="invisible">{formatEstimateHours(3600)}</span>} />
      ) : null}
      {/* Hardcover match, only when the sync matcher has linked this book */}
      {book.hardcover_slug && (
        // eslint-disable-next-line lingui/no-unlocalized-strings -- product name
        <Field label="Hardcover" value={
          <a href={`https://hardcover.app/books/${book.hardcover_slug}`} target="_blank" rel="noopener noreferrer"
            title={book.hardcover_slug}
            className="inline-flex items-center gap-1 text-primary hover:underline underline-offset-4">
            <Trans>Open</Trans>
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        } />
      )}
      {typeLabel && <Field label={t`Type`} value={typeLabel} />}
      <Field label={t`Content`} value={book.content_type === 'chapter' ? t`Chapter` : t`Volume`} />
      {wordsValue && <Field label={t`Words`} value={<span className="tabular-nums">{wordsValue}</span>} />}
      {book.publisher && <Field label={t`Publisher`} value={book.publisher} />}
      {book.isbn && <Field label={t`ISBN`} value={<span className="break-all tabular-nums">{book.isbn}</span>} />}
    </div>
  )

  const genres = editing ? (
    <div>
      <FormLabel><Trans>Genres</Trans></FormLabel>
      {draftTags.length > 0 && (
        <div className="mb-2 flex flex-wrap gap-1.5">
          {draftTags.map(tag => (
            <span key={tag} className="inline-flex h-7 items-center gap-1 rounded-full bg-secondary pl-3 pr-2 text-[13px] text-foreground">
              {tag}
              <button type="button" onClick={() => setDraftTags(prev => prev.filter(x => x !== tag))}
                aria-label={t`Remove`} className="text-muted-foreground hover:text-destructive transition-colors">
                <X className="h-3 w-3" />
              </button>
            </span>
          ))}
        </div>
      )}
      <AutocompleteInput
        value={tagInput}
        onChange={setTagInput}
        suggestions={facets.tags.filter(x => !draftTags.includes(x))}
        placeholder={t`Add tag…`}
        onSelect={tag => {
          if (tag && !draftTags.includes(tag)) {
            setDraftTags(prev => [...prev, tag])
            setTagInput('')
          }
        }}
        onEnter={val => {
          const trimmed = val.trim()
          if (trimmed && !draftTags.includes(trimmed)) {
            setDraftTags(prev => [...prev, trimmed])
            setTagInput('')
          }
        }}
        className={inputCls}
      />
    </div>
  ) : book.tags.length > 0 ? (
    <div>
      <div className="mb-2 text-[13px] text-muted-foreground"><Trans>Genres</Trans></div>
      <div className="flex flex-wrap gap-1.5">
        {book.tags.map(tg => (
          <button key={tg.id} type="button" onClick={() => navigate(`/?tab=books&tag=${encodeURIComponent(tg.tag)}`)}
            className={cn('inline-flex h-7 items-center rounded-full bg-secondary px-3 text-[13px] text-foreground hover:bg-surface-hover hover:text-primary touch-feedback', PRESS)}>
            {tg.tag}
          </button>
        ))}
      </div>
    </div>
  ) : null

  // The rail is two grid children so phones can read cover, then the hero,
  // then details; on desktop both sit in the left column.
  const railCover = (
    <div className={RAIL_COVER_CLS}>
      {cover}
      {fileLines}
    </div>
  )
  const rail = (
    <m.aside className="order-3 mx-auto w-full max-w-[420px] lg:order-none lg:mx-0 lg:max-w-none lg:col-start-1 lg:row-start-2"
      initial={riseRail ? RISE_FROM : false} animate={RISE_TO}>
      <div className={dim} inert={!!next}>
      {/* On "Your reading" the facts of the reading stand here in the same form. */}
      <Swap id={shown === 'reading' ? 'reading' : 'book'}>
      {paneWaits ? null : shown === 'reading' && readingStats ? (
        <ReadingFacts own={readingStats.own} depth={depth} headClass={cn(smallCaps, 'mb-3')} />
      ) : (
        <>
          <div className={cn(smallCaps, 'mb-3')}><Trans>Details</Trans></div>
          <Swap id={editing ? 'edit' : 'view'}>{details}</Swap>
          {genres && <Swap id={editing ? 'edit' : 'view'} className="mt-6">{genres}</Swap>}
        </>
      )}
      </Swap>
      </div>
    </m.aside>
  )

  // ── Hero: series, title, author, status, progress, actions, sync, rating ───

  // The hero's lines for the book being moved to, from its preview.
  const nextTitle = next && next.title ? (
    <>
      {next.series && (
        <button type="button" className={SERIES_LINE_CLS} tabIndex={-1}>
          {next.series}{next.series_index != null && (() => { const v = next.series_index; return <> · <Trans>Volume {v}</Trans></> })()}
        </button>
      )}
      <h1 className={TITLE_CLS}>{next.title}</h1>
      {next.author && <button type="button" className={AUTHOR_CLS} tabIndex={-1}>{next.author}</button>}
    </>
  ) : null

  const heroTitle = nextTitle ?? (editing ? (
    <div className="flex flex-col gap-4">
      <div>
        <FormLabel htmlFor="edit-title"><Trans>Title</Trans></FormLabel>
        <Input id="edit-title" value={field('title') ?? ''} onChange={e => setField('title', e.target.value)} placeholder={t`Title`}
          className="h-12 font-display text-[22px] font-bold" />
      </div>
      <div>
        <FormLabel htmlFor="edit-subtitle" hint={t`optional`}><Trans>Subtitle</Trans></FormLabel>
        <Input id="edit-subtitle" value={field('subtitle') ?? ''} onChange={e => setField('subtitle', e.target.value)} placeholder={t`Subtitle`} />
      </div>
      <div>
        <FormLabel><Trans>Author</Trans></FormLabel>
        <AutocompleteInput value={field('author') ?? ''} onChange={v => setField('author', v)} suggestions={facets.authors}
          placeholder={t`Author`} className={inputCls} />
      </div>
      <div className="grid grid-cols-[minmax(0,1fr)_96px] gap-3">
        <div className="min-w-0">
          <FormLabel><Trans>Series</Trans></FormLabel>
          <AutocompleteInput value={field('series') ?? ''} onChange={v => setField('series', v)} suggestions={facets.series}
            placeholder={t`Series name`} className={inputCls} />
        </div>
        <div>
          <FormLabel htmlFor="edit-volume"><Trans>Volume</Trans></FormLabel>
          <Input id="edit-volume" value={field('series_index') ?? ''} onChange={e => setField('series_index', e.target.value)} type="number" step="0.1"
            placeholder="#" className="tabular-nums" />
        </div>
      </div>
    </div>
  ) : (
    <>
      {book.series && (
        <button type="button" onClick={() => navigate(`/?tab=books&series=${encodeURIComponent(book.series!)}`)}
          className={SERIES_LINE_CLS}>
          {book.series}{book.series_index != null && (() => { const v = book.series_index; return <> · <Trans>Volume {v}</Trans></> })()}
        </button>
      )}
      <h1 className={TITLE_CLS}>
        {book.title}
        {book.content_type === 'chapter' && (
          <span className="ml-3 inline-flex h-6 -translate-y-1 items-center rounded-full bg-secondary px-2.5 align-middle font-sans text-[12px] font-bold uppercase tracking-[0.1em] text-muted-foreground">
            <Trans>Chapter</Trans>
          </span>
        )}
      </h1>
      {book.subtitle && <p className="mt-1.5 text-[16px] text-foreground/80">{book.subtitle}</p>}
      {book.author && (
        <button type="button" onClick={() => navigate(`/?tab=books&author=${encodeURIComponent(book.author!)}`)}
          className={AUTHOR_CLS}>
          {book.author}
        </button>
      )}
      <DevicePills bookId={book.id} className="mt-3 flex" />
    </>
  ))

  // One indicator glides to the chosen status (it moves on the click; the
  // request follows and undoes it on failure).
  const statusRow = (
    <GlideGroup value={bookStatus}>
      <div className="isolate mt-5 flex flex-wrap items-center gap-2">
        {STATUS_PILLS.map(s => (
          <button
            key={s.id}
            type="button"
            disabled={statusSaving}
            onClick={() => handleStatusChange(s.id)}
            title={s.title}
            aria-pressed={bookStatus === s.id}
            className={cn(
              'group/pg relative h-8 rounded-full bg-secondary px-3.5 text-[13px] font-medium transition-colors duration-200 disabled:cursor-default',
              bookStatus === s.id ? 'text-background' : 'text-muted-foreground hover:text-foreground',
            )}
          >
            {bookStatus === s.id && <Glide className="bg-foreground" />}
            <span className={cn('relative z-[1]', PRESS_LABEL)}>{s.label}</span>
          </button>
        ))}
        {statusSaving && <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />}
      </div>
    </GlideGroup>
  )

  const progressRow = showProgress ? (
    <div className="mt-5 max-w-[560px]">
      <div className="flex items-center gap-3">
        <div className="h-[6px] flex-1 overflow-hidden rounded-full" style={{ background: 'var(--rail)' }}>
          <div className="h-full rounded-full bg-primary transition-[width] duration-300 ease-(--spring)"
            style={{ width: progressAnimated ? `${Math.min(100, pctShown)}%` : '0%' }} />
        </div>
        <span className="min-w-[3.25em] text-right text-[17px] font-bold proportional-nums text-foreground"><RunningNumber value={pctShown} className="proportional-nums" />%</span>
      </div>
      {book.hardcover_pages != null && book.hardcover_pages > 0 && (() => {
        // Print-edition pagination (from the matched Hardcover edition):
        // font-size agnostic, unlike the device's reflowed page count.
        const page = Math.max(1, Math.round(progressPercent(progressPct) / 100 * book.hardcover_pages))
        const totalPages = book.hardcover_pages
        return <div className="mt-1.5 text-[13px] text-muted-foreground"><Trans>p. {page} of {totalPages}</Trans></div>
      })()}
    </div>
  ) : null

  const downloadPill = book.files.length === 1 ? (
    <Pill size="lg" icon onClick={() => downloadOne(book.files[0])} disabled={downloadingId != null}
      aria-label={t`Download`} title={(() => { const fmt = book.files[0].format.toUpperCase(); return t`Download ${fmt}` })()}>
      {downloadingId != null ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
    </Pill>
  ) : book.files.length > 1 ? (
    <div className="relative" ref={downloadMenuRef}>
      <Pill size="lg" icon onClick={() => setDownloadMenuOpen(o => !o)} aria-expanded={downloadMenuOpen} aria-label={t`Download`} title={t`Download`}>
        {downloadingId != null ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
      </Pill>
      <Pop open={downloadMenuOpen} origin="top-left" className={cn(menuCls, 'left-0 min-w-44')}>
          {book.files.map(f => (
            <button key={f.id} type="button" onClick={() => downloadOne(f)} disabled={downloadingId === f.id}
              className="flex w-full items-center justify-between gap-4 rounded-lg px-3 py-2 text-[14px] text-foreground hover:bg-secondary transition-colors disabled:opacity-60">
              <span className="flex items-center gap-2 font-medium uppercase"><Download className="h-3.5 w-3.5 text-muted-foreground" />{f.format}</span>
              {f.file_size ? <span className="text-[13px] tabular-nums text-muted-foreground">{formatBytes(f.file_size)}</span> : null}
            </button>
          ))}
      </Pop>
    </div>
  ) : null

  // A book Tome only knows from a reader's sync: nothing to read or download here.
  const suggested = libraryMatch?.suggestion ?? null
  /** A library book by name, with its volume when the server says the title leaves it out.
   *  A book found by search comes without that word and keeps its plain title. */
  const bookName = (b: BookBrief & Partial<LikelyBook>) => {
    const { title, series_index: idx } = b
    return idx != null && b.volume_in_title === false ? t`${title}, Vol. ${idx}` : title
  }
  const actionRow = book.status === 'no_file' ? (
    <div className="mt-5 max-w-[60ch]" aria-busy={ownEntry && !libraryMatch}>
      {ownEntry && !libraryMatch ? (
        // The answer is late: its lines and buttons keep their room.
        <div className="h-[101px]" />
      ) : (
        <>
          <p className="text-[14px] leading-relaxed text-muted-foreground text-pretty">
            {suggested ? (
              (() => { const title = bookName(suggested); return <Trans>Tome has no file for this book. Looks like <span className="font-medium text-foreground">{title}</span> in your library.</Trans> })()
            ) : ownEntry ? (
              <Trans>Tome has no file for this book. It was added from your reader's sync so the reading has a place. If the book is in your library, you can move the reading there.</Trans>
            ) : (
              <Trans>Tome has no file for this book. It was added from a reader's sync so the reading has a place.</Trans>
            )}
          </p>
          {ownEntry && (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {suggested && (
                <Pill variant="primary" size="lg" onClick={() => setMoveOpen({ target: suggested })}><Trans>Move my reading there</Trans></Pill>
              )}
              {/* On a phone it wraps under the button: its text lines up with it there. */}
              <Pill variant={suggested ? 'quiet' : 'secondary'} size="lg" className={cn(suggested && 'max-[440px]:-ml-5')} onClick={() => setMoveOpen({ target: null })}>
                {suggested ? <Trans>Choose another book</Trans> : <Trans>Choose a book</Trans>}
              </Pill>
            </div>
          )}
        </>
      )}
    </div>
  ) : (readable || book.files.length > 0) ? (
    <div className="mt-5 flex flex-wrap items-center gap-2">
      {readable && (
        <Pill variant="primary" size="lg" onClick={() => navigate(`/reader/${book.id}`)}>
          <Play className="h-4 w-4 fill-current" />
          {bookStatus === 'read' && pctShown >= 100 ? <Trans>Read again</Trans> : showProgress ? <Trans>Resume</Trans> : <Trans context="action">Read</Trans>}
        </Pill>
      )}
      {readable && (
        <Pill
          variant="quiet"
          size="lg"
          onClick={() => navigate(`/reader/${book.id}?preview=1`)}
          title={t`Open in the reader without updating progress or stats`}
        >
          <Eye className="h-4 w-4" />
          <Trans>Preview</Trans>
        </Pill>
      )}
      {isMember(user) && book.files.length > 0 && (
        <SendButton books={[{ id: book.id, title: book.title, files: book.files }]} variant="pill" />
      )}
      {downloadPill}
    </div>
  ) : null

  const syncMode = kosyncDevice && kosyncLinked ? 'linked' : kosyncUnlinked.length > 0 && !kosyncDevice ? 'unlinked' : 'none'
  const syncRow = kosyncDevice && kosyncLinked ? (
    <div className="mt-4">
      <span className="inline-flex h-9 max-w-full items-center gap-2 rounded-full bg-secondary px-4 text-[14px] font-medium text-foreground">
        <RefreshCw className="h-3.5 w-3.5 shrink-0" />
        <span className="truncate">
          {(() => { const device = kosyncDevice; return <Trans>Synced from {device}</Trans> })()}
          <span className="text-muted-foreground">
            {kosyncLinked.percentage != null && ` · ${Math.round(kosyncLinked.percentage * 100)}%`}
            {kosyncLinked.timestamp ? ` · ${shortDay(new Date(kosyncLinked.timestamp * 1000))}` : ''}
          </span>
        </span>
      </span>
    </div>
  ) : kosyncUnlinked.length > 0 && !kosyncDevice ? (
    <div className="mt-4">
      <Swap id={kosyncPickerOpen ? 'picker' : 'link'}>
      {!kosyncPickerOpen ? (
        <Pill variant="quiet" className="-ml-3"
          onClick={() => { setKosyncPickerOpen(true); setKosyncLinkDoc(kosyncUnlinked[0]?.document ?? '') }}
          title={t`Attach progress synced from a KOReader-compatible app to this book`}>
          <Link2 className="h-4 w-4" /><Trans>Link KOReader sync</Trans>
        </Pill>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[14px] text-muted-foreground"><Trans>Synced document</Trans></span>
          <Select value={kosyncLinkDoc} onChange={e => setKosyncLinkDoc(e.target.value)} aria-label={t`Synced document`}
            className="w-auto max-w-[18rem]">
            {kosyncUnlinked.map(d => (
              <option key={d.document} value={d.document}>
                {d.title ? `${d.title} · ` : ''}{d.device || t`unknown device`} · {Math.round(d.percentage * 100)}% · {shortDay(new Date(d.timestamp * 1000))}
              </option>
            ))}
          </Select>
          <Pill disabled={kosyncLinking || !kosyncLinkDoc} onClick={linkKosyncDocument}>
            {kosyncLinking ? t`Linking…` : t`Link`}
          </Pill>
          <Pill variant="quiet" onClick={() => setKosyncPickerOpen(false)}><Trans>Cancel</Trans></Pill>
        </div>
      )}
      </Swap>
    </div>
  ) : null

  const ratingRow = (
    <div className="mt-5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {/* Stars fill one after another up to the pointer (styles/view-transitions.css)
            once the pointer is on them; the clicked star pops. */}
        <div
          className="rating-motion"
          data-settled={ratingSettled ? '' : undefined}
          onPointerEnter={() => setRatingSettled(false)}
          onClickCapture={e => {
            const star = (e.target as Element).closest('button')
            if (star && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
              star.animate([{ transform: 'scale(1)' }, { transform: 'scale(1.3)' }, { transform: 'scale(1)' }], { duration: 240, easing: EASE_CSS })
            }
          }}
        >
          <StarRating value={rating} onChange={saveRating} />
        </div>
        <span className="text-[13px] text-muted-foreground">
          {rating ? t`You rated this ${rating}/5` : t`Rate this book`}
        </span>
        {!review && !editingReview && (
          <button type="button" onClick={startEditingReview} className="text-[13px] text-primary hover:underline underline-offset-4">
            <Trans>Add a review</Trans>
          </button>
        )}
      </div>
      {/* The review opens under the stars, and its text and its editor swap in place. */}
      <Unfold open={editingReview || !!review}>
      <Swap id={editingReview ? 'edit' : 'text'}>
      {editingReview ? (
        <Textarea
          value={reviewDraft}
          onChange={e => setReviewDraft(e.target.value)}
          onBlur={saveReview}
          autoFocus
          rows={3}
          placeholder={t`What did you think? (optional, saved automatically)`}
          className="mt-3 text-[15px]"
        />
      ) : review ? (
        <div className="group/review relative mt-3 border-l-2 border-primary/30 pl-3">
          <p className="whitespace-pre-wrap pr-7 text-[15px] leading-relaxed text-foreground/90">{review}</p>
          <button type="button" onClick={startEditingReview} aria-label={t`Edit review`} title={t`Edit review`}
            className="absolute right-0 top-0 p-1 text-muted-foreground/50 transition-colors hover:text-foreground">
            <Edit2 className="h-3.5 w-3.5" />
          </button>
        </div>
      ) : null}
      </Swap>
      </Unfold>
    </div>
  )

  const hero = (
    <div className={HERO_CLS}>
      <TitleGlide innerRef={heroTitleRef} style={next ? { minHeight: heroTitleH } : undefined}>
        <Swap id={editing && !next ? 'edit' : 'view'}>{heroTitle}</Swap>
      </TitleGlide>
      <div className={dim} inert={!!next}>
        {statusRow}
        {progressRow}
        {actionRow}
        <Swap id={syncMode}>{syncRow}</Swap>
        {ratingRow}
      </div>
    </div>
  )

  // ── Sections ────────────────────────────────────────────────────────────────

  const descriptionSection = (
    <section className="max-w-[720px]">
      <SectionTitle size={20}><Trans>Description</Trans></SectionTitle>
      <Swap id={editing ? 'edit' : 'view'}>
      {editing ? (
        <Textarea value={field('description') ?? ''} onChange={e => setField('description', e.target.value)} rows={8}
          placeholder={t`No description`} className="mt-3 text-[15px]" aria-label={t`Description`} />
      ) : book.description ? (
        <>
          <p ref={descRef} className={cn('mt-3 text-[15px] leading-relaxed text-foreground/85', !descExpanded && !descMoving && 'line-clamp-4')}>
            {book.description}
          </p>
          {(descClamped || descExpanded) && (
            <button type="button" onClick={toggleDescription}
              className="mt-2 text-[14px] font-medium text-primary hover:underline underline-offset-4">
              {descExpanded ? t`Show less` : t`Show more`}
            </button>
          )}
        </>
      ) : (
        <p className="mt-3 text-[15px] text-muted-foreground"><Trans>No description</Trans></p>
      )}
      </Swap>
    </section>
  )

  // A book nobody read yet has no reading tab: the way to log a session by hand stands here.
  const unreadSection = readingStats ? (
    <section>
      <SectionTitle size={20} action={
        <Pill variant="quiet" className="-my-2 -mr-3" onClick={() => setShowPositionHistory(true)} title={t`Restore an earlier reading position after a bad sync`}>
          <HistoryIcon className="h-4 w-4" /><Trans>Position history</Trans>
        </Pill>
      }>
        <Trans>Reading</Trans>
      </SectionTitle>
      <div className="mt-3 flex flex-col items-start gap-3">
        <p className="max-w-[60ch] text-[15px] text-muted-foreground">
          <Trans>No reading logged yet. Track time by hand, handy for a paper copy or a device that isn&apos;t synced.</Trans>
        </p>
        <ManualLogControls bookId={Number(id)} onChange={refreshStats} />
        <AllReaders stats={readingStats} />
      </div>
    </section>
  ) : null

  const highlightsSection = annotations.length > 0 ? (
    <section>
      <div className="flex items-baseline justify-between gap-4">
        <button type="button" onClick={() => setHighlightsOpen(o => !o)} aria-expanded={highlightsOpen}
          className="flex items-center gap-2 text-left">
          <h2 className="font-display text-[20px] font-bold leading-none text-foreground">
            {(() => { const n = annotations.length; return <Trans>Highlights and notes <span className="font-semibold text-muted-foreground">({n})</span></Trans> })()}
          </h2>
          <ChevronDown className={cn('h-5 w-5 text-muted-foreground transition-transform duration-200 ease-(--spring)', highlightsOpen && 'rotate-180')} />
        </button>
        <Link to="/highlights" className="shrink-0 text-[15px] font-medium text-primary hover:underline underline-offset-4">
          <Trans>All highlights</Trans>
        </Link>
      </div>
      <Unfold open={highlightsOpen}>
        <ul className="pt-2">
          <AnimatePresence initial={false}>
          {annotations.map((a, i) => (
            <m.li key={a.id} {...listItem} className={cn('group py-4', i > 0 && 'border-t border-border/70')}>
              {a.highlighted_text && (
                <p className="max-w-[720px] text-[15px] leading-relaxed text-foreground/90">{a.highlighted_text}</p>
              )}
              <Unfold open={editingNoteId === a.id}>
                <div className="flex max-w-[720px] flex-col gap-2 pt-2.5">
                  <Textarea value={editingNoteDraft} onChange={e => setEditingNoteDraft(e.target.value)} autoFocus rows={2}
                    placeholder={t`Your note, syncs back to KOReader on the next sync`}
                    className="min-h-[64px]" />
                  <span className="flex items-center gap-1.5">
                    <Pill variant="primary" onClick={() => saveHighlightNote(a.id)}><Trans>Save note</Trans></Pill>
                    <Pill variant="quiet" onClick={() => setEditingNoteId(null)}><Trans>Cancel</Trans></Pill>
                  </span>
                </div>
              </Unfold>
              {editingNoteId !== a.id && a.note ? (
                <p className="mt-1.5 flex max-w-[720px] items-start gap-1.5 text-[14px] text-muted-foreground">
                  <StickyNote className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span className="leading-relaxed">{a.note}</span>
                </p>
              ) : null}
              <div className="mt-1.5 flex items-center justify-between gap-3">
                <span className="min-w-0 truncate text-[12px] text-muted-foreground/80">
                  {[a.chapter, a.datetime ? shortDay(new Date(a.datetime)) : null].filter(Boolean).join(' · ')}
                </span>
                {a.read_only ? (
                  <span className="shrink-0 text-[12px] text-muted-foreground/80" title={t`Clippings are changed on the reader that made them`}>
                    <Trans>CrossInk clipping</Trans>
                  </span>
                ) : confirmingHighlight === a.id ? (
                  <m.span key="confirm" initial={{ opacity: 0.6, x: 4 }} animate={{ opacity: 1, x: 0 }} transition={{ duration: 0.16, ease: EASE }}
                    className="flex shrink-0 items-center gap-3 text-[13px]">
                    <button onClick={() => deleteHighlight(a.id)} className="font-medium text-destructive hover:underline">
                      <Trans>Delete</Trans>
                    </button>
                    <button onClick={() => setConfirmingHighlight(null)} className="text-muted-foreground hover:text-foreground">
                      <Trans>Cancel</Trans>
                    </button>
                  </m.span>
                ) : (
                  <span className="flex shrink-0 items-center gap-0.5">
                    <button
                      onClick={() => { setEditingNoteDraft(a.note ?? ''); setEditingNoteId(prev => (prev === a.id ? null : a.id)) }}
                      title={a.note ? t`Edit note` : t`Add a note`}
                      aria-label={a.note ? t`Edit note` : t`Add a note`}
                      className="rounded p-1 text-muted-foreground/60 opacity-60 transition-all hover:text-foreground focus:opacity-100 sm:opacity-0 sm:group-hover:opacity-100"
                    >
                      <Edit2 className="h-3.5 w-3.5" />
                    </button>
                    <button
                      onClick={() => setConfirmingHighlight(a.id)}
                      title={t`Delete this highlight`}
                      aria-label={t`Delete this highlight`}
                      className="rounded p-1 text-muted-foreground/60 opacity-60 transition-all hover:text-destructive focus:opacity-100 sm:opacity-0 sm:group-hover:opacity-100"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </span>
                )}
              </div>
            </m.li>
          ))}
          </AnimatePresence>
        </ul>
      </Unfold>
    </section>
  ) : null

  const seriesSection = seriesVolumes.length > 1 && book.series ? (
    <section>
      <SectionTitle size={20} action={
        <SeriesLink name={book.series} {...warmSeries} onClick={toSeries('strip')} className="text-primary hover:underline underline-offset-4"><Trans>Open series</Trans></SeriesLink>
      }>
        <Trans>In this series</Trans>
      </SectionTitle>
      <div className="-mx-1 mt-4 flex gap-4 overflow-x-auto px-1 pb-2 pt-1">
        {seriesVolumes.map(v => {
          const here = v.id === book.id
          const idx = v.series_index
          return (
            <div key={v.id} className="w-[104px] shrink-0">
              {/* A cover opens the quick look; the caption opens the book, its cover growing into the hero. */}
              <CoverLift disabled={here}>
              <button type="button" aria-label={v.title} title={v.title}
                onClick={e => {
                  if (here) return
                  setQuickLookFrom({ origin: e.currentTarget.getBoundingClientRect(), cover: v.cover_path ? coverSrc(v.id, { w: 400, v: v.updated_at }) : null })
                  setQuickLookId(v.id)
                }}
                data-cover-id={here ? undefined : v.id}
                data-series-cover={v.id === seriesHeroId ? book.series : undefined}
                className={cn(
                  'relative block aspect-[2/3] w-full overflow-hidden rounded-[8px] bg-muted transition-opacity duration-150',
                  here ? 'cursor-default ring-2 ring-primary ring-offset-2 ring-offset-background'
                    : v.reading_status === 'read' ? 'opacity-55 hover:opacity-100' : '',
                )}
                style={{ boxShadow: 'var(--cover-bloom-fan)' }}>
                <CoverImage src={v.cover_path ? coverSrc(v.id, { w: 160, v: v.updated_at }) : null} alt="" color={v.cover_color} iconClassName="w-5 h-5" />
              </button>
              </CoverLift>
              {here ? (
                <div className="mt-2 truncate text-[13px] font-medium text-foreground">{idx != null ? t`Vol. ${idx}` : v.title}</div>
              ) : (
                <BookLink book={{ id: v.id, title: v.title, author: book.author, series: book.series, series_index: v.series_index, coverColor: v.cover_color }}
                  title={v.title}
                  className="mt-2 block truncate text-[13px] text-muted-foreground hover:text-foreground transition-colors">
                  {idx != null ? t`Vol. ${idx}` : v.title}
                </BookLink>
              )}
            </div>
          )
        })}
      </div>
    </section>
  ) : null

  return (
    <>
      <PageBody width="wide">
        {/* The page header for a book: where you are on the left, the page's
            actions on the right. The hero's h1 is the title. */}
        {/* Opened from a card, the row keeps the height the preview reserved
            while its later parts (previous/next, Finish by) arrive. */}
        <div ref={headerRef} className={cn(HEADER_CLS, 'content-start')} style={preview && heldHeader ? { minHeight: heldHeader } : undefined}>
          {crumbs}
          <div className={cn('ml-auto min-w-0', dim)} inert={!!next}><Swap id={actionsMode}>{pageActions}</Swap></div>
        </div>

        <div className={GRID_CLS}>
          {railCover}
          <div className={MAIN_COL_CLS}>
            {hero}
            {/* What is under the title arrives together once the late answers are in,
                rising a little; arriving with the page from another book, it just shows. */}
            {below && (
              <div className={dim} inert={!!next}>
                <m.div className="flex flex-col gap-7" initial={rise ? RISE_FROM : false} animate={RISE_TO} {...swipe}>
                  {tabRow && <BookTabs id={tabsId} panes={panes} shown={shown} highlights={annotations.length} onPick={goPane} />}
                  {/* A tab's content comes in from the side it was opened from. */}
                  <m.div
                    key={shown}
                    id={`${tabsId}-panel`}
                    data-pane={shown}
                    {...(tabRow ? { role: 'tabpanel', 'aria-labelledby': `${tabsId}-${shown}` } : {})}
                    className="flex min-w-0 flex-col gap-7"
                    initial={turn && !reduced() ? { x: turn * 28, opacity: 0.3 } : false}
                    animate={{ x: 0, opacity: 1 }}
                    transition={{ duration: 0.2, ease: EASE }}
                  >
                    {paneWaits ? null : shown === 'highlights' ? highlightsSection
                      : shown === 'reading' && readingStats ? (
                        <ReadingTab stats={readingStats} depth={depth} bookId={Number(id)} onChange={refreshStats} onHistory={() => setShowPositionHistory(true)} />
                      ) : (
                        <>
                          {descriptionSection}
                          {statsIn && !hasReading && unreadSection}
                          {notesIn && seriesSection}
                        </>
                      )}
                  </m.div>
                </m.div>
              </div>
            )}
          </div>
          {belowRail && rail}
        </div>
      </PageBody>

      <AnimatePresence>
        {quickLookId != null && (() => {
          const v = seriesVolumes.find(x => x.id === quickLookId)
          return <QuickLook key={quickLookId} bookId={quickLookId} origin={quickLookFrom.origin} cover={quickLookFrom.cover}
            preview={v ? { title: v.title, author: book.author, series: book.series, series_index: v.series_index } : undefined}
            onClose={() => setQuickLookId(null)} />
        })()}
      </AnimatePresence>
      <MetadataFetchModal
        book={book}
        open={fetchModalOpen}
        onClose={() => setFetchModalOpen(false)}
        onApplied={updated => { setBook(updated); setDraft(updated); askMatchAgain() }}
      />
      <Suspense fallback={null}>
        {coverCardOpen && (
          <CoverCard
            book={book}
            own={readingStats?.own ?? null}
            rating={rating}
            annotations={annotations}
            username={user?.username ?? ''}
            canEdit={canEdit}
            origin={coverRef.current}
            onClose={() => setCoverCardOpen(false)}
            onChangeCover={() => { setCoverCardOpen(false); setCoverPickerOpen(true) }}
          />
        )}
      </Suspense>
      {ownEntry && (
        <MoveReadingDialog
          entry={book}
          open={moveOpen != null}
          target={moveOpen?.target ?? null}
          candidates={libraryMatch?.candidates ?? []}
          more={libraryMatch?.more ?? false}
          onClose={() => setMoveOpen(null)}
          onMoved={to => {
            const title = bookName(to)
            setMoveOpen(null)
            toast.success(t`Reading moved to ${title}`)
            // The entry is gone: Back must not lead to it.
            openBook({
              id: to.id, title: to.title, author: to.author, series: to.series, series_index: to.series_index,
              cover: to.cover_path ? coverSrc(to.id, { w: 160, v: to.updated_at }) : null, coverColor: to.cover_color,
            }, null, { replace: true })
          }}
          onGone={() => {
            setMoveOpen(null)
            toast.info(t`This entry is gone. Its reading may already have been moved.`)
            navigate('/?tab=books', { replace: true })
          }}
        />
      )}
      <CoverPickerModal
        book={book}
        open={coverPickerOpen}
        onClose={() => setCoverPickerOpen(false)}
        onApplied={updated => { setBook(updated); setDraft(updated) }}
      />
      <AnimatePresence>
      {showShare && (
        <ShareModal
          key="share"
          title={book.title}
          endpoint={`/books/${book.id}/share`}
          noun="book"
          onClose={() => setShowShare(false)}
        />
      )}
      {showPositionHistory && (
        <PositionHistoryModal
          key="positions"
          bookId={Number(id)}
          onClose={() => setShowPositionHistory(false)}
          onRestored={() => {
            refreshStats()
            api.get<BookStatus>(`/books/${id}/status`)
              .then(s => { setBookStatus(s.status); setProgressPct(s.progress_pct); setCfi(s.cfi ?? null) })
              .catch(() => {})
          }}
        />
      )}
      </AnimatePresence>
    </>
  )
}

function EditField({ label, value, onChange, type = 'text', placeholder = '' }: {
  label: string
  value: string
  onChange: (v: string) => void
  type?: string
  placeholder?: string
}) {
  const id = useId()
  return (
    <div>
      <FormLabel htmlFor={id}>{label}</FormLabel>
      <Input id={id} type={type} value={value} onChange={e => onChange(e.target.value)} placeholder={placeholder} />
    </div>
  )
}
