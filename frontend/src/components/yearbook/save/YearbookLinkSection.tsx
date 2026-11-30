// The share panel's "Link" section: one frozen, public, read-only link per
// year, served by this server (backend/api/share.py). Same expiry presets,
// copy and revoke as the other share links; "Refresh link" replaces the
// stored copy with the year as it is now (with the current keep-private
// choice), under the same address and expiry.
//
// After create or refresh the link also gets its preview picture (what a
// chat app shows when the link is pasted): the summary card drawn here at
// 1200x630 from the copy the server just stored (fetched back through the
// public route, so it can show nothing the link does not) and uploaded. The
// link works without it; a failure says so and offers to try again.
import { useCallback, useEffect, useRef, useState } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { Check, Copy } from 'lucide-react'
import { api } from '@/lib/api'
import { copyToClipboard } from '@/lib/utils'
import type { SharedYearbook } from '../YearbookShareView'
import { renderPreviewCard } from './render'

export interface YearbookLinkCard {
  title: string
  description: string
  image: { url: string; width: number; height: number } | null
}

export interface YearbookLink {
  token: string | null
  expires_at: string | null
  year: number
  snapshot_at: string | null
  card: YearbookLinkCard | null
}

type PictureState = 'idle' | 'making' | 'failed'

function zoneBody() {
  let tz: string | undefined
  try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || undefined } catch { tz = undefined }
  return { tz_offset: new Date().getTimezoneOffset(), ...(tz ? { tz } : {}) }
}

export function YearbookLinkSection({ year, privateRev, privateSaving = false }: {
  year: number; privateRev: number
  /** A keep-private change is still being saved: a link made now would hold the old list. */
  privateSaving?: boolean
}) {
  const { t, i18n } = useLingui()
  const [link, setLink] = useState<YearbookLink | null | undefined>(undefined) // undefined = loading
  const [expiryDays, setExpiryDays] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState('')
  // The keep-private choice changed after the copy was taken: say the link still shows the old one.
  const [changedSince, setChangedSince] = useState(false)
  const [picture, setPicture] = useState<PictureState>('idle')
  const pictureRun = useRef(0)

  useEffect(() => {
    let live = true
    api.get<YearbookLink>(`/stats/yearbook/${year}/share`)
      .then(r => { if (live) setLink(r) })
      .catch(() => { if (live) setLink(null) })
    return () => { live = false }
  }, [year])

  useEffect(() => { if (privateRev > 0) setChangedSince(true) }, [privateRev])

  const run = useCallback(async (job: () => Promise<void>) => {
    setBusy(true)
    setError('')
    try { await job() } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }, [])

  // Draws the card from the stored public copy and uploads it. Only the
  // latest run may land (a refresh while one is drawing starts another).
  const makePicture = useCallback(async (made: YearbookLink) => {
    if (!made.token) return
    const runId = ++pictureRun.current
    setPicture('making')
    try {
      const shared = await api.get<SharedYearbook>(`/share/${made.token}`)
      if (!shared.snapshot_at) { setPicture('failed'); return }
      const blob = await renderPreviewCard(shared.yearbook)
      const zone = zoneBody()
      const r = await api.putBytes<YearbookLink>(
        `/stats/yearbook/${year}/share/preview?snapshot=${encodeURIComponent(shared.snapshot_at)}&tz_offset=${zone.tz_offset}`,
        blob, 'image/jpeg')
      if (runId !== pictureRun.current) return
      setLink(r)
      setPicture('idle')
    } catch {
      if (runId === pictureRun.current) setPicture('failed')
    }
  }, [year])

  const create = () => privateSaving ? undefined : run(async () => {
    const r = await api.post<YearbookLink>(`/stats/yearbook/${year}/share`, { ...zoneBody(), ...(expiryDays ? { expires_in_days: expiryDays } : {}) })
    setLink(r)
    setChangedSince(false)
    if (!r.card?.image) void makePicture(r)
  })
  const refresh = () => privateSaving ? undefined : run(async () => {
    const r = await api.post<YearbookLink>(`/stats/yearbook/${year}/share/refresh`, zoneBody())
    setLink(r)
    setChangedSince(false)
    void makePicture(r)
  })
  const revoke = () => run(async () => {
    pictureRun.current++
    await api.delete(`/stats/yearbook/${year}/share`)
    setLink({ token: null, expires_at: null, year, snapshot_at: null, card: null })
    setChangedSince(false)
    setPicture('idle')
  })

  const url = link?.token ? `${window.location.origin}/share/${link.token}` : null
  async function copy() {
    if (!url) return
    if (await copyToClipboard(url)) {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } else {
      const el = document.querySelector('[data-yb-link-url]')
      if (el) {
        const range = document.createRange()
        range.selectNodeContents(el)
        const sel = window.getSelection()
        sel?.removeAllRanges()
        sel?.addRange(range)
      }
    }
  }

  const fmtDate = (iso: string) => new Date(iso).toLocaleDateString(i18n.locale, { day: 'numeric', month: 'long', year: 'numeric' })
  const fmtTime = (iso: string) => new Date(iso).toLocaleTimeString(i18n.locale, { hour: '2-digit', minute: '2-digit', hour12: false })
  const expired = !!link?.expires_at && new Date(link.expires_at).getTime() < Date.now()
  const options: [string, string][] = [['never', t`Never expires`], ['1', t`1 day`], ['7', t`7 days`], ['30', t`30 days`]]

  return (
    <section className="yb-link" aria-labelledby="yb-link-title">
      <h3 id="yb-link-title"><Trans>Link</Trans></h3>
      {link === undefined ? (
        <p className="note"><Trans>Loading…</Trans></p>
      ) : !link?.token ? (
        <>
          <p className="note">
            <Trans>A link opens these pages in a browser, read-only, no account needed. It shows the year as it is when you make the link; reading after that does not change it until you refresh the link.</Trans>
          </p>
          <div className="seg" role="radiogroup" aria-label={t`Link expires`} style={{ marginTop: 10 }}>
            {options.map(([v, label]) => {
              const on = (expiryDays == null ? 'never' : String(expiryDays)) === v
              return (
                <label key={v} className={on ? 'on' : ''}>
                  <input type="radio" name="yb-link-expiry" value={v} checked={on}
                    onChange={() => setExpiryDays(v === 'never' ? null : Number(v))} />
                  {label}
                </label>
              )
            })}
          </div>
          <div className="lbtns">
            <button type="button" className="lbtn pri" onClick={create} disabled={busy || privateSaving}><Trans>Create link</Trans></button>
          </div>
        </>
      ) : (
        <>
          <div className="lurl">
            <code data-yb-link-url>{url}</code>
            <button type="button" className="lbtn ic" onClick={copy} aria-label={t`Copy link`} title={t`Copy link`}>
              {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
            </button>
          </div>
          <p className="note">
            {link.snapshot_at && (() => { const snapshotDate = fmtDate(link.snapshot_at), snapshotTime = fmtTime(link.snapshot_at); return <Trans>Shows your year as it was on {snapshotDate} at {snapshotTime}.</Trans> })()}{' '}
            {expired
              ? <Trans>Expired: the link no longer opens.</Trans>
              : link.expires_at
                ? (() => { const expiryDate = fmtDate(link.expires_at); return <Trans>Expires {expiryDate}.</Trans> })()
                : <Trans>Never expires.</Trans>}{' '}
            <Trans>To change the expiry, revoke and create a new one.</Trans>
          </p>
          {changedSince && <p className="note warn"><Trans>You changed what is kept private. The link still shows the earlier copy until you refresh it.</Trans></p>}
          {!expired && link.card && (
            <LinkPreview card={link.card} state={picture} busy={busy}
              onRetry={() => { void makePicture(link) }} />
          )}
          <div className="lbtns">
            <button type="button" className="lbtn" onClick={refresh} disabled={busy || privateSaving}><Trans>Refresh link</Trans></button>
            <button type="button" className="lbtn danger" onClick={revoke} disabled={busy}><Trans>Revoke link</Trans></button>
            {copied && <span className="lok" role="status"><Trans>Copied</Trans></span>}
          </div>
        </>
      )}
      <p className="note"><Trans>The link only works for people who can reach this server.</Trans></p>
      {error && <p className="note warn" role="alert">{error}</p>}
    </section>
  )
}

/** The link as a chat app unfurls it: picture, title, line, this server's host. */
function LinkPreview({ card, state, busy, onRetry }: {
  card: YearbookLinkCard; state: PictureState; busy: boolean; onRetry: () => void
}) {
  const { t } = useLingui()
  const host = window.location.host
  return (
    <div className="yb-unfurl">
      <div className="ucard" aria-label={t`Link preview`} role="group">
        {card.image
          ? <img src={card.image.url} width={card.image.width} height={card.image.height} alt="" />
          : <div className="uimg none" aria-hidden />}
        <div className="utext">
          <span className="uhost">{host}</span>
          <b>{card.title}</b>
          <span>{card.description}</span>
        </div>
      </div>
      {state === 'making' ? (
        <p className="note" role="status"><Trans>Making the preview picture…</Trans></p>
      ) : state === 'failed' ? (
        <p className="note warn" role="alert">
          <Trans>The preview picture could not be made. The link works without it.</Trans>{' '}
          <button type="button" className="lretry" onClick={onRetry} disabled={busy}><Trans>Try again</Trans></button>
        </p>
      ) : !card.image ? (
        <p className="note">
          <Trans>This link has no preview picture.</Trans>{' '}
          <button type="button" className="lretry" onClick={onRetry} disabled={busy}><Trans>Make it</Trans></button>
        </p>
      ) : null}
      <p className="note"><Trans>The preview only appears in apps whose servers can reach this server.</Trans></p>
    </div>
  )
}
