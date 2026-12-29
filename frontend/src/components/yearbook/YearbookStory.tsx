// The Yearbook story: a reader's year as pages to click through. Renders from a
// payload alone (`data`), so the signed-in page and a public share page show the
// same thing. Two ways to render:
//  - <YearbookStory>: interactive, fills its positioned parent (the window).
//  - <YearbookFrame>: one page, still, at a fixed pixel size (saved images); the
//    layout is in container units of the stage, so it does not depend on the window.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode, type RefObject, type TouchEvent, type MouseEvent } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { BookOpen, ChevronLeft, ChevronRight, X } from 'lucide-react'
import type { PageId, YearbookData } from './types'
import { buildModel, type Model, type PageSpec } from './model'
import { StoryMotionContext } from './motion'
import { CoverContext, pageUrls, type CoverEnv, type Stage } from './covers'
import { useFinePointer, useMouseExtras, useReducedMotion } from './useMouseExtras'
import { BingePage, BooksPage, ComebackPage, ErasPage, GanttPage, GapsPage, OpenPage } from './StoryPagesA'
import { CardPage, DaysPage, FastPage, FavsPage, NightPage, OneMorePage, OneStarPage, PacePage, ProjPage } from './StoryPagesB'
import { WheelPager, inScroller } from './wheelPager'
import './yearbook.css'

/** Where the last page's thank-you line points. */
export const YEARBOOK_DISCUSSIONS_URL = 'https://github.com/bndct-devops/tome/discussions/350'

const PAGE_COMPONENTS: Record<PageId, (p: { m: Model }) => ReactNode> = {
  open: OpenPage, books: BooksPage, eras: ErasPage, gantt: GanttPage, gaps: GapsPage, binge: BingePage,
  comeback: ComebackPage, night: NightPage, onemore: OneMorePage, pace: PacePage, fast: FastPage, days: DaysPage, proj: ProjPage,
  favs: FavsPage, onestar: OneStarPage, card: CardPage,
}

function Page({ m, spec }: { m: Model; spec: PageSpec }) {
  const C = PAGE_COMPONENTS[spec.id]
  return <section className={`yb-page ${spec.cls}`} data-id={spec.id}><C m={m} /></section>
}

function Brand() {
  return (
    <div className="brand">
      <BookOpen aria-hidden />
      <Trans>Tome Yearbook</Trans>
      {/* eslint-disable-next-line lingui/no-unlocalized-strings -- web address, never translated */}
      <span className="site">&middot; tome.bndct.sh</span>
    </div>
  )
}

function Backdrop({ m, spec }: { m: Model; spec: PageSpec | undefined }) {
  const src = spec ? m.cover(spec.bg) : null
  if (!src) return <div className="yb-grad" />
  return <img className="yb-bg" src={src} alt="" aria-hidden draggable={false} />
}

/** How long the first page waits behind the loading spinner for its covers at most. */
export const FIRST_PAGE_WAIT_MS = 1000
/** Loading ahead moves on to the next page after this long even when the page before is not done. */
const AHEAD_STEP_MS = 1000

/** The Yearbook's type: Onest in the weights yearbook.css uses. Loaded while
 *  the first page waits, so its headline never shows in a fallback face first
 *  (on a busy connection the 800 weight came after the page was on screen). */
// eslint-disable-next-line lingui/no-unlocalized-strings -- CSS font shorthand
const PAGE_FONTS = [400, 500, 600, 700, 800].map(w => `${w} 16px Onest`)
function loadFonts(): Promise<unknown> {
  if (typeof document === 'undefined' || !document.fonts) return Promise.resolve()
  return Promise.all(PAGE_FONTS.map(f => document.fonts.load(f).catch(() => undefined)))
}

/** Loads and decodes cover files ahead of the pages that show them, each URL
 *  once. The Image objects are kept, so the browser keeps the decoded pictures
 *  and a page's <img> with the same URL is complete at once. `ready` holds the
 *  URLs decoded so far (a failed one never: the page shows its blank block). */
function useCoverLoader() {
  const loads = useRef(new Map<string, { im: HTMLImageElement; done: Promise<void> }>())
  const [ready] = useState(() => new Set<string>())
  const load = useCallback((url: string, urgent: boolean): Promise<void> => {
    const have = loads.current.get(url)
    if (have) {
      if (urgent) have.im.fetchPriority = 'high'
      return have.done
    }
    const im = new Image()
    im.decoding = 'async'
    im.fetchPriority = urgent ? 'high' : 'low'
    im.src = url
    const done = im.decode().then(() => { ready.add(url) }, () => undefined)
    loads.current.set(url, { im, done })
    return done
  }, [ready])
  return { load, ready }
}

/** The stage's size in CSS px, which decides the cover files (covers.ts). */
function useStageSize(stage: RefObject<HTMLDivElement | null>): Stage {
  const [size, setSize] = useState<Stage>(() => ({ w: window.innerWidth, h: window.innerHeight }))
  useLayoutEffect(() => {
    const el = stage.current
    if (!el) return
    const read = () => {
      const w = Math.round(el.clientWidth), h = Math.round(el.clientHeight)
      if (w > 0 && h > 0) setSize(s => (s.w === w && s.h === h ? s : { w, h }))
    }
    read()
    const ro = new ResizeObserver(read)
    ro.observe(el)
    return () => ro.disconnect()
  }, [stage])
  return size
}

export interface YearbookStoryProps {
  data: YearbookData
  /** A stored payload shown to someone else: no thank-you line (it speaks to the owner); the
   *  caller passes no actions and no close. */
  readOnly?: boolean
  /** Shows the close control and is called by it and by Esc. */
  onClose?: () => void
  /** Zero-based page to open on. */
  initialPage?: number
  onPageChange?: (index: number, id: PageId) => void
  /** Controls placed in the bottom-right chrome before previous/next (the Save button). */
  actions?: ReactNode
  /** While true (a panel or the loading screen is over the story) keys, clicks and swipes do not page. */
  paused?: boolean
  /** A quiet line under the brand (a shared copy: whose and as of when). */
  note?: ReactNode
}

/** Every page kind in story order, so a page that disappears (a series made
 *  private) gives way to the next one that is still there. */
const PAGE_ORDER: PageId[] = ['open', 'books', 'eras', 'gantt', 'gaps', 'binge', 'comeback', 'night', 'onemore', 'pace', 'fast', 'days', 'proj', 'favs', 'onestar', 'card']

function indexFor(pages: PageSpec[], id: PageId | null, fallback: number): number {
  if (!pages.length) return 0
  if (id) {
    const k = pages.findIndex(p => p.id === id)
    if (k >= 0) return k
    const at = PAGE_ORDER.indexOf(id)
    const next = pages.findIndex(p => PAGE_ORDER.indexOf(p.id) > at)
    return next >= 0 ? next : pages.length - 1
  }
  return Math.max(0, Math.min(pages.length - 1, fallback))
}

export function YearbookStory({ data, readOnly = false, onClose, initialPage = 0, onPageChange, actions, paused = false, note }: YearbookStoryProps) {
  const { t } = useLingui()
  const m = useMemo(() => buildModel(data), [data])
  const pages = m.pages
  // The open page is kept by its id, so a new payload (a series made private)
  // keeps the reader on the same page, or on the next one still there.
  const [curId, setCurId] = useState<PageId | null>(() => pages[indexFor(pages, null, initialPage)]?.id ?? null)
  const cur = indexFor(pages, curId, initialPage)
  const stage = useRef<HTMLDivElement>(null)
  const tip = useRef<HTMLDivElement>(null)
  const fine = useFinePointer()
  const reduced = useReducedMotion()
  useMouseExtras(stage, tip, fine && !paused, !reduced)
  const size = useStageSize(stage)
  const covers = useCoverLoader()
  const { load } = covers
  const coverEnv = useMemo<CoverEnv>(() => ({ stage: size, ready: covers.ready }), [size, covers.ready])

  // The first page waits behind the loading spinner until its covers and the
  // Yearbook's fonts are loaded and decoded, at most FIRST_PAGE_WAIT_MS (a
  // slow or failing server never holds the Yearbook back). Its entrance plays
  // once it is shown.
  const [shown, setShown] = useState(false)
  const openedAt = useRef(performance.now())
  const firstSpec = pages[cur]
  useEffect(() => {
    if (shown || !firstSpec) return
    let live = true
    const show = () => { if (live) setShown(true) }
    const left = Math.max(0, FIRST_PAGE_WAIT_MS - (performance.now() - openedAt.current))
    const timer = setTimeout(show, left)
    Promise.all([loadFonts(), ...pageUrls(m, firstSpec.id, firstSpec.bg, size).map(u => load(u, true))]).then(show)
    return () => { live = false; clearTimeout(timer) }
  }, [shown, firstSpec, m, size, load])

  const go = useCallback((n: number) => {
    const k = Math.max(0, Math.min(pages.length - 1, n))
    if (pages[k]) setCurId(pages[k].id)
  }, [pages])
  const step = useCallback((d: number) => go(cur + d), [go, cur])

  useEffect(() => {
    const id = pages[cur]?.id
    if (!id) return
    if (id !== curId) setCurId(id)
    onPageChange?.(cur, id)
  }, [cur, curId, pages, onPageChange])

  useEffect(() => {
    if (paused) return
    function key(e: KeyboardEvent) {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return
      // Behind the loading spinner only Esc does anything.
      if (!shown && e.key !== 'Escape') return
      const tag = (e.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      // A and D by position (e.code), so they sit where WASD sits on any keyboard layout.
      if (e.key === 'ArrowRight' || e.code === 'KeyD' || (e.key === ' ' && tag !== 'BUTTON' && tag !== 'A')) { e.preventDefault(); step(1) }
      else if (e.key === 'ArrowLeft' || e.code === 'KeyA') { e.preventDefault(); step(-1) }
      else if (e.key === 'Escape' && onClose) { e.preventDefault(); onClose() }
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [step, onClose, paused, shown])

  // Scrolling turns pages: a wheel or trackpad gesture over the story is one
  // page down or up (wheelPager.ts). Never with Ctrl or Cmd held (pinch zoom),
  // never while paused (the save panel or the loading screen is up), never in
  // something that scrolls on its own, never sideways (the browser's back
  // swipe). A listener of its own, since React's wheel handler cannot cancel.
  // (The step goes through a ref: re-adding the listener on every page would
  // start a new gesture in the middle of a flick's momentum.)
  const wheel = useRef(new WheelPager())
  const stepRef = useRef(step)
  useEffect(() => { stepRef.current = step }, [step])
  useEffect(() => {
    const el = stage.current
    const pager = wheel.current
    pager.reset()
    if (!el || paused || !shown) return
    function onWheel(e: WheelEvent) {
      if (e.ctrlKey || e.metaKey || e.defaultPrevented) return
      if (inScroller(e.target, el!)) return
      const r = pager.feed({ dx: e.deltaX, dy: e.deltaY, mode: e.deltaMode, t: performance.now() })
      if (!r.own) return
      e.preventDefault()
      if (r.step) stepRef.current(r.step)
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [paused, shown])

  // A hover detail belongs to the page it was shown on: paging by click or key
  // leaves the pointer still, so without this it stays over the next page.
  useEffect(() => { tip.current?.classList.remove('on') }, [cur])

  // The covers (and backdrops) of this page, then of the next page, then of
  // the one after it, so paging never waits on a cover. One page at a time:
  // the next starts when the one before has loaded (or after AHEAD_STEP_MS),
  // so the page on screen never shares the connection with pages to come.
  useEffect(() => {
    let live = true
    let timer = 0
    const order = [cur, cur + 1, cur + 2].filter(k => pages[k])
    const advance = (n: number) => {
      if (!live || n >= order.length) {
        const back = live && pages[cur - 1] ? m.cover(pages[cur - 1].bg) : null
        if (back) load(back, false)
        return
      }
      const p = pages[order[n]]
      let moved = false
      const next = () => { if (!moved) { moved = true; clearTimeout(timer); advance(n + 1) } }
      timer = window.setTimeout(next, AHEAD_STEP_MS)
      Promise.all(pageUrls(m, p.id, p.bg, size).map(u => load(u, n === 0))).then(next)
    }
    advance(0)
    return () => { live = false; clearTimeout(timer) }
  }, [cur, pages, m, size, load])

  // Click zones: the left 30% goes back, the rest forward (not over a control or link).
  function click(e: MouseEvent<HTMLDivElement>) {
    if (paused || !shown) return
    const target = e.target as Element
    if (target.closest('a,button,input,label,select,textarea,[data-no-nav]')) return
    if (window.getSelection()?.toString()) return
    const r = e.currentTarget.getBoundingClientRect()
    step((e.clientX - r.left) / r.width < 0.3 ? -1 : 1)
  }
  const touch = useRef<{ x: number; y: number } | null>(null)
  function touchStart(e: TouchEvent) { const p = e.touches[0]; touch.current = { x: p.clientX, y: p.clientY } }
  function touchEnd(e: TouchEvent) {
    const s = touch.current
    touch.current = null
    const p = e.changedTouches[0]
    if (!s || !p || paused || !shown) return
    const dx = p.clientX - s.x, dy = p.clientY - s.y
    if (Math.abs(dx) > 40 && Math.abs(dx) > Math.abs(dy) * 1.3) {
      // Stops the click that follows a tap-like swipe. Once the browser has
      // taken the gesture as a scroll the event cannot be cancelled (and no
      // click follows), so only cancel when allowed: else Chrome logs an error.
      if (e.cancelable) e.preventDefault()
      step(dx < 0 ? 1 : -1)
    }
  }

  const spec = pages[cur]
  const pageNo = cur + 1, pageCount = pages.length
  const last = cur === pages.length - 1
  const motion = useMemo(() => ({ animate: !reduced }), [reduced])
  const year = data.year
  if (!spec) return null
  // Until the first page is shown, the stage holds the loading screen the page
  // had while the payload came (YearbookPage), so nothing changes in between.
  const loadingLabel = readOnly ? t`Loading…` : t`Loading your Yearbook`
  const closeButton = onClose && (
    <div className="ctl">
      <button type="button" className="btn ic" onClick={onClose} aria-label={t`Close Yearbook`} title={t`Close (Esc)`}><X aria-hidden /></button>
    </div>
  )
  return (
    <StoryMotionContext.Provider value={motion}>
      <CoverContext.Provider value={coverEnv}>
        <div ref={stage} className={`yb-stage${fine ? ' fine' : ''}${fine && !reduced ? ' tilt' : ''}${note ? ' noted' : ''}`} style={shown ? { '--hue': spec.hue } as CSSProperties : undefined}
          onClick={click} onTouchStart={touchStart} onTouchEnd={touchEnd}
          role="region" aria-roledescription={t`story`} aria-label={t`Yearbook ${year}`}>
          {!shown ? (
            <>
              <div className="yb-grad" />
              <Brand />
              {closeButton}
              <div className="yb-state yb-loading" role="status" aria-label={loadingLabel}><i /></div>
            </>
          ) : (
            <>
              <Backdrop m={m} spec={spec} />
              <div className="bars" aria-hidden>
                {pages.map((p, k) => <i key={p.id} className={k < cur ? 'done' : k === cur ? 'cur' : ''} />)}
              </div>
              <Brand />
              {note && <div className="asof">{note}</div>}
              {closeButton}
              <Page key={spec.id} m={m} spec={spec} />
              <div className="count" aria-live="polite">{t({ message: `${pageNo} / ${pageCount}`, comment: 'Page counter: 3 / 12' })}</div>
              {/* The thank-you line speaks to the reader whose year it is, so a shared copy leaves it out. */}
              {!readOnly && (
                <div className={`thanks${last ? ' on' : ''}`} aria-hidden={!last}>
                  <Trans>Thank you for reading with Tome this year. If you want to show yours or see what others read, there is a <a href={YEARBOOK_DISCUSSIONS_URL} target="_blank" rel="noopener noreferrer" tabIndex={last ? 0 : -1}>Yearbook thread</a>.</Trans>
                </div>
              )}
              <div className="chrome">
                {actions}
                <button type="button" className="btn ic" onClick={() => go(cur - 1)} disabled={cur === 0} aria-label={t`Previous page`}><ChevronLeft aria-hidden /></button>
                <button type="button" className="btn ic" onClick={() => go(cur + 1)} disabled={last} aria-label={t`Next page`}><ChevronRight aria-hidden /></button>
              </div>
            </>
          )}
        </div>
        <div ref={tip} className="yb-tip" aria-hidden />
      </CoverContext.Provider>
    </StoryMotionContext.Provider>
  )
}

/** One page, still, at a fixed size in px (for saved images). No controls, no
 *  motion, no hover extras; the brand line carries the site. */
/** `preview`: the link preview picture (chat apps show it 300 to 400 px
 *  wide): the page alone, larger, without the brand line or the kicker. */
export function YearbookFrame({ data, page, width, height, preview = false }: { data: YearbookData; page: PageId | number; width: number; height: number; preview?: boolean }) {
  const m = useMemo(() => buildModel(data), [data])
  const spec = typeof page === 'number' ? m.pages[page] : m.pages.find(p => p.id === page)
  if (!spec) return null
  return (
    <StoryMotionContext.Provider value={{ animate: false }}>
      <div className={`yb-stage fixed still export${preview ? ' og' : ''}`} style={{ width, height, '--hue': spec.hue } as CSSProperties}>
        <Backdrop m={m} spec={spec} />
        <Brand />
        <Page m={m} spec={spec} />
      </div>
    </StoryMotionContext.Provider>
  )
}
