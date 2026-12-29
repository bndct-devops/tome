// Saving and sharing the Yearbook as images: the split Save button (placed in
// the story's `actions` slot), the panel behind its arrow, and the loading
// screen. The images are always made from the payload the story shows, so a
// series kept private is left out of them as it is left out of the pages.
//
// Nothing here is counted or reported anywhere, and nothing asks to be shared.
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { msg, plural } from '@lingui/core/macro'
import type { MessageDescriptor } from '@lingui/core'
import { ChevronDown, Download, X } from 'lucide-react'
import { api } from '@/lib/api'
import type { PageId, YearbookData } from '../types'
import { buildModel } from '../model'
import { LightUp, type LightUpCover } from './LightUp'
import { SIZES, combine, combinedFileName, download, pageFileName, renderPages, zipFileName, type Shape } from './render'
import { zipStore } from './zip'

type What = 'this' | 'all' | 'one'
interface Prefs { what: What; shape: Shape }
interface OutFile { name: string; blob: Blob }

const PREFS_KEY = 'tome_yearbook_save'
/** A single image that takes longer than this gets the loading screen; a quick one gets none. */
const SINGLE_VEIL_AFTER_MS = 700
/** A keep-private change that gets no answer in this time releases the list (see setPrivate). */
const PRIVATE_WAIT_MS = 20000

/** Short names for the tick list of pages. */
export const PAGE_NAMES: Record<PageId, MessageDescriptor> = {
  open: msg`Your year`,
  books: msg`Books read`,
  eras: msg`Series by series`,
  gantt: msg`Book by book`,
  gaps: msg`Next volume`,
  binge: msg`Biggest binge`,
  comeback: msg`The way back`,
  night: msg`Latest night`,
  onemore: msg`One more chapter`,
  pace: msg`Reading pace`,
  fast: msg`Fastest and longest`,
  days: msg`Days with a book`,
  proj: msg`End of the year`,
  favs: msg`Favourites`,
  onestar: msg`One star`,
  card: msg`Summary card`,
}

function readPrefs(): Prefs {
  // eslint-disable-next-line lingui/no-unlocalized-strings -- media query
  const portrait = typeof window !== 'undefined' && window.matchMedia('(max-aspect-ratio: 1/1)').matches
  const fallback: Prefs = { what: 'this', shape: portrait ? 'tall' : 'wide' }
  try {
    const raw = JSON.parse(localStorage.getItem(PREFS_KEY) ?? 'null') as Partial<Prefs> | null
    return {
      what: raw?.what === 'all' || raw?.what === 'one' || raw?.what === 'this' ? raw.what : fallback.what,
      shape: raw?.shape === 'wide' || raw?.shape === 'tall' ? raw.shape : fallback.shape,
    }
  } catch { return fallback }
}

function writePrefs(p: Prefs) {
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(p)) } catch { /* private window: not remembered */ }
}

function canShareFiles(): boolean {
  try {
    return typeof navigator !== 'undefined' && typeof navigator.canShare === 'function' && typeof navigator.share === 'function'
      && navigator.canShare({ files: [new File([new Uint8Array(1)], 'a.png', { type: 'image/png' })] })
  } catch { return false }
}

function canCopyImages(): boolean {
  return typeof navigator !== 'undefined' && !!navigator.clipboard && typeof navigator.clipboard.write === 'function'
    && typeof ClipboardItem !== 'undefined'
}

interface Options {
  data: YearbookData
  /** The page the story shows. */
  currentId: PageId | null
  /** Fetches the payload again after the private list changed; resolves when the story has it. */
  reload: () => Promise<void>
  /** The panel's link section; `privateRev` counts changes to the keep-private list in this visit,
   *  `privateSaving` is true while such a change has not been answered yet. */
  linkSection?: (ctx: { privateRev: number; privateSaving: boolean }) => ReactNode
}

export function useYearbookSaver({ data, currentId, reload, linkSection }: Options) {
  const { t, i18n } = useLingui()
  const year = data.year
  const pages = useMemo(() => buildModel(data).pages, [data])
  const [prefs, setPrefs] = useState<Prefs>(readPrefs)
  const [excluded, setExcluded] = useState<Set<PageId>>(() => new Set())
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [toast, setToast] = useState('')
  const [veil, setVeil] = useState<{ covers: LightUpCover[]; lit: number; shown: boolean } | null>(null)
  const [priv, setPriv] = useState<{ private: string[]; choices: string[] } | null>(null)
  const [privBusy, setPrivBusy] = useState(false)
  const [privateRev, setPrivateRev] = useState(0)
  // Unanswered keep-private saves (also after the list was released as late).
  const [privSaving, setPrivSaving] = useState(0)
  const cache = useRef<{ key: string; data: YearbookData; files: OutFile[] } | null>(null)
  const moreRef = useRef<HTMLButtonElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const secure = typeof window !== 'undefined' && window.isSecureContext
  const shareOk = useMemo(() => secure && canShareFiles(), [secure])
  const copyOk = useMemo(() => secure && canCopyImages(), [secure])

  useEffect(() => { writePrefs(prefs) }, [prefs])

  const chosen = useMemo(() => {
    if (prefs.what === 'this') {
      const k = Math.max(0, pages.findIndex(p => p.id === currentId))
      return pages[k] ? [{ id: pages[k].id, index: k }] : []
    }
    return pages.map((p, index) => ({ id: p.id, index })).filter(p => !excluded.has(p.id))
  }, [prefs.what, pages, currentId, excluded])
  const many = prefs.what === 'all' && chosen.length > 1

  // The private list, once the panel is first opened.
  useEffect(() => {
    if (!open || priv) return
    api.get<{ private: string[]; choices: string[] }>(`/stats/yearbook/private?year=${year}&tz_offset=${new Date().getTimezoneOffset()}`)
      .then(setPriv)
      .catch(() => setPriv({ private: [], choices: [] }))
  }, [open, priv, year])

  // The cover shown for each chosen page on the loading screen (no cover twice when another is free).
  const veilCovers = useCallback((list: { id: PageId; index: number }[]): LightUpCover[] => {
    const m = buildModel(data)
    const used = new Set<number>()
    const spare = m.frv.map(b => b.book).filter(id => m.cover(id))
    return list.map(p => {
      const spec = pages[p.index]
      let id = spec?.bg ?? null
      if (id == null || used.has(id) || !m.cover(id)) id = spare.find(s => !used.has(s)) ?? id
      if (id != null) used.add(id)
      return { key: `${p.id}-${p.index}`, src: m.cover(id), hue: spec?.hue ?? 20 }
    })
  }, [data, pages])

  /** Renders what the panel says; the same choice twice is served from the last result. */
  const produce = useCallback(async (): Promise<OutFile[]> => {
    if (!chosen.length) throw new Error(t`Choose at least one page.`)
    const key = [prefs.what, prefs.shape, chosen.map(p => p.id).join(',')].join('|')
    const c = cache.current
    if (c && c.key === key && c.data === data) return c.files
    const covers = veilCovers(chosen)
    const several = chosen.length > 1
    setVeil({ covers, lit: 0, shown: several })
    const timer = several ? 0 : window.setTimeout(() => setVeil(v => (v ? { ...v, shown: true } : v)), SINGLE_VEIL_AFTER_MS)
    try {
      const items = await renderPages(data, chosen, prefs.shape, k => setVeil(v => (v ? { ...v, lit: k + 1 } : v)))
      const files: OutFile[] = prefs.what === 'one'
        ? [{ name: combinedFileName(year, prefs.shape), blob: await combine(items.map(i => i.blob), prefs.shape, t`My ${year} in books`, t`Tome Yearbook · tome.bndct.sh`) }]
        : items.map(it => ({ name: pageFileName(year, it.index, it.id, prefs.shape), blob: it.blob }))
      cache.current = { key, data, files }
      return files
    } finally {
      window.clearTimeout(timer)
      setVeil(v => (v ? { ...v, shown: false } : v))
      window.setTimeout(() => setVeil(v => (v && !v.shown ? null : v)), 250)
    }
  }, [chosen, prefs, data, year, veilCovers, t])

  const run = useCallback(async (job: () => Promise<string>, viaToast = false) => {
    if (busy) return
    setBusy(true)
    setStatus('')
    try {
      const done = await job()
      setStatus(done)
      if (viaToast && done) setToast(done)
    } catch (e) {
      const text = e instanceof Error ? e.message : String(e)
      setStatus(text)
      if (viaToast) setToast(text)
    } finally {
      setBusy(false)
    }
  }, [busy])

  const save = useCallback(() => run(async () => {
    const files = await produce()
    if (files.length === 1) {
      const fileName = files[0].name
      download(files[0].blob, fileName)
      return t`Saved ${fileName}.`
    }
    const entries = await Promise.all(files.map(async f => ({ name: f.name, data: new Uint8Array(await f.blob.arrayBuffer()) })))
    const zipName = zipFileName(year, prefs.shape)
    download(zipStore(entries), zipName)
    const imageCount = files.length
    return plural(imageCount, { one: `Saved # image as ${zipName}.`, other: `Saved # images as ${zipName}.` })
  }, !open), [run, produce, t, year, prefs.shape, open])

  const copy = useCallback(() => run(async () => {
    try {
      // The promise goes into the item at once, so Safari keeps the click's permission while the image renders.
      const png = produce().then(f => f[0].blob)
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': png })])
      await png
      return t`Copied. Paste it into a post or a message.`
    } catch (e) {
      const why = e instanceof Error ? e.message : String(e)
      throw new Error(t`Could not copy: ${why}`)
    }
  }), [run, produce, t])

  const share = useCallback(() => run(async () => {
    const files = await produce()
    try {
      await navigator.share({ files: files.map(f => new File([f.blob], f.name, { type: 'image/png' })), title: t`My ${year} in books` })
      return ''
    } catch (e) {
      const name = e instanceof Error ? e.name : ''
      if (name === 'AbortError') return ''
      // The click's permission ran out while the images were made; they are kept, so the next press is instant.
      if (name === 'NotAllowedError') return t`The images are ready. Press Share once more.`
      throw e
    }
  }), [run, produce, t, year])

  const setPrivate = useCallback(async (series: string, on: boolean) => {
    if (!priv || privBusy) return
    const before = priv
    const next = on ? [...priv.private, series] : priv.private.filter(s => s !== series)
    setPriv({ ...priv, private: next })
    setPrivBusy(true)
    setStatus(t`Updating your Yearbook...`)
    // While a change is saved every tick is disabled and dimmed. A request that
    // never answers (a phone that lost its network) must not leave the list so:
    // after PRIVATE_WAIT_MS it is released and fetched again (setPriv(null)
    // reloads it), so it shows what the server really has.
    let timer = 0
    const late = new Promise<'late'>(resolve => { timer = window.setTimeout(() => resolve('late'), PRIVATE_WAIT_MS) })
    setPrivSaving(n => n + 1)
    const work = (async () => {
      await api.put(`/stats/yearbook/private?tz_offset=${new Date().getTimezoneOffset()}`, { series: next })
      cache.current = null
      await reload()
      return 'done' as const
    })()
    work.then(() => setPrivSaving(n => n - 1), () => setPrivSaving(n => n - 1))
    try {
      if (await Promise.race([work, late]) === 'late') {
        setPriv(null)
        setStatus(t`Tome did not answer in time. The list shows what is saved; try again if needed.`)
        // A late answer has already swapped the new payload in; the link section still hears of it.
        work.then(() => setPrivateRev(r => r + 1), () => {})
        return
      }
      setPrivateRev(r => r + 1)
      setStatus('')
    } catch (e) {
      setPriv(before)
      setStatus(e instanceof Error ? e.message : String(e))
    } finally {
      window.clearTimeout(timer)
      setPrivBusy(false)
    }
  }, [priv, privBusy, reload, t])

  const close = useCallback(() => {
    setOpen(false)
    requestAnimationFrame(() => moreRef.current?.focus())
  }, [])

  // While the panel is open: Esc closes it (before it could close the story) and Tab stays inside.
  useEffect(() => {
    if (!open) return
    function key(e: KeyboardEvent) {
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        if (!busy) close()
        return
      }
      if (e.key !== 'Tab') return
      const panel = panelRef.current
      if (!panel) return
      const all = [...panel.querySelectorAll<HTMLElement>('button, input, a[href], select, textarea, [tabindex]:not([tabindex="-1"])')]
        .filter(el => !(el as HTMLButtonElement).disabled && !(el instanceof HTMLInputElement && el.type === 'radio' && !el.checked) && el.offsetParent !== null)
      if (!all.length) return
      const first = all[0], last = all[all.length - 1]
      const active = document.activeElement as HTMLElement | null
      if (!active || !panel.contains(active)) { e.preventDefault(); first.focus(); return }
      if (e.shiftKey && active === first) { e.preventDefault(); last.focus() }
      else if (!e.shiftKey && active === last) { e.preventDefault(); first.focus() }
    }
    window.addEventListener('keydown', key, true)
    return () => window.removeEventListener('keydown', key, true)
  }, [open, busy, close])

  useEffect(() => {
    if (!open) return
    const r = requestAnimationFrame(() => panelRef.current?.querySelector<HTMLElement>('[data-autofocus]')?.focus())
    return () => cancelAnimationFrame(r)
  }, [open])

  useEffect(() => {
    if (!toast) return
    const id = window.setTimeout(() => setToast(''), 2600)
    return () => window.clearTimeout(id)
  }, [toast])

  const mainLabel = prefs.what === 'this' ? t`Save image` : prefs.what === 'all' ? t`Save all pages` : t`Save as one image`
  const notes: string[] = []
  if (!secure) notes.push(t`Share and Copy need Tome opened over https.`)
  else {
    if (!shareOk) notes.push(t`This browser has no share sheet for images. On a phone, Share opens it with the images attached.`)
    if (!copyOk) notes.push(t`This browser cannot copy images.`)
    else if (many) notes.push(t`Copy takes one image at a time: choose This page or One image.`)
  }
  if (!chosen.length) notes.push(t`Choose at least one page.`)
  const [width, height] = SIZES[prefs.shape]
  const blocked = busy || privBusy || !chosen.length

  const button = (
    <div className="yb-split" data-no-nav>
      <button type="button" className="btn main" onClick={save} disabled={busy || privBusy || !chosen.length} aria-busy={busy}>
        <Download aria-hidden /><span>{mainLabel}</span>
      </button>
      <button ref={moreRef} type="button" className="btn more" onClick={() => setOpen(o => !o)}
        aria-haspopup="dialog" aria-expanded={open} aria-label={t`Save and share options`} title={t`Save and share options`}>
        <ChevronDown aria-hidden />
      </button>
    </div>
  )

  const seg = <V extends string>(name: string, value: V, options: [V, string][], set: (v: V) => void) => (
    <div className="seg" role="radiogroup">
      {options.map(([v, label]) => (
        <label key={v} className={value === v ? 'on' : ''}>
          <input type="radio" name={name} value={v} checked={value === v} onChange={() => set(v)} />
          {label}
        </label>
      ))}
    </div>
  )

  const overlay = (
    <>
      {open && <div className="yb-scrim" onClick={() => { if (!busy) close() }} aria-hidden />}
      <div ref={panelRef} className={`yb-sheet${open ? ' on' : ''}`} role="dialog" aria-modal="true" aria-labelledby="yb-sheet-title"
        aria-hidden={!open} inert={!open}>
        <h2 id="yb-sheet-title">
          <Trans>Share</Trans>
          <button type="button" className="x" onClick={close} aria-label={t`Close`} data-autofocus><X aria-hidden /></button>
        </h2>
        <h3 id="yb-what"><Trans>What</Trans></h3>
        {seg('yb-what', prefs.what, [['this', t`This page`], ['all', t`All pages`], ['one', t`One image`]], v => setPrefs(p => ({ ...p, what: v })))}
        <h3><Trans>Shape</Trans></h3>
        {seg('yb-shape', prefs.shape, [['wide', t`Wide`], ['tall', t`Tall`]], v => setPrefs(p => ({ ...p, shape: v })))}
        <p className="note">{prefs.shape === 'wide' ? <Trans>{width} by {height} pixels, for a screen or a post.</Trans> : <Trans>{width} by {height} pixels, for a phone or stories.</Trans>}</p>
        {prefs.what !== 'this' && (
          <>
            <h3><Trans>Pages to include</Trans></h3>
            <div className="plist">
              {pages.map(p => (
                <label key={p.id}>
                  <input type="checkbox" checked={!excluded.has(p.id)} onChange={e => {
                    const on = e.target.checked
                    setExcluded(s => { const n = new Set(s); if (on) n.delete(p.id); else n.add(p.id); return n })
                  }} />
                  <span>{i18n._(PAGE_NAMES[p.id])}</span>
                </label>
              ))}
            </div>
          </>
        )}
        {priv && priv.choices.length > 0 && (
          <>
            <h3><Trans>Keep private</Trans></h3>
            <div className="priv">
              {priv.choices.map(s => (
                <label key={s}>
                  <input type="checkbox" checked={priv.private.includes(s)} disabled={privBusy || busy}
                    onChange={e => setPrivate(s, e.target.checked)} />
                  <span>{s}</span>
                </label>
              ))}
            </div>
            <p className="note"><Trans>A series you keep private still counts in your totals. It is not named and its covers are not shown, on these pages or in any image. Tome remembers this for every year.</Trans></p>
          </>
        )}
        {linkSection?.({ privateRev, privateSaving: privSaving > 0 })}
        <div className="foot">
        <div className="acts">
          <button type="button" className="pri" onClick={share} disabled={blocked || !shareOk}><Trans>Share</Trans></button>
          <button type="button" onClick={copy} disabled={blocked || !copyOk || many}><Trans>Copy</Trans></button>
          <button type="button" onClick={save} disabled={blocked}>{many ? <Trans>Save as zip</Trans> : <Trans>Save</Trans>}</button>
        </div>
        <div className="status" role="status" aria-live="polite">{status}</div>
        {notes.length > 0 && <p className="note">{notes.join(' ')}</p>}
        </div>
      </div>
      {veil && <LightUp covers={veil.covers} lit={veil.lit} shown={veil.shown} />}
      <div className={`yb-toast${toast ? ' on' : ''}`} role="status" aria-live="polite">{toast}</div>
    </>
  )

  return { button, overlay, blocking: open || busy }
}
