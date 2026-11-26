// What the Yearbook's full-screen root (.yb-root) needs on a phone besides its
// CSS (see yearbook.css, "Phone screens" and "the band"):
//  - Safari's own pinch gesture events are cancelled inside it, so a pinch
//    does not zoom the page (iOS ignores user-scalable=no; touch-action in the
//    CSS covers the other engines and the double tap). The rest of the app
//    keeps pinch zoom; the system Zoom (accessibility) is not affected.
//  - The page background (html and body) and the theme-color take the band
//    colour while it is open. An iPhone in Home Screen mode shows a strip of
//    that background under the page, and the stage's bottom fades into the
//    same colour, so the strip reads as the end of the fade, in every theme.
//    All three are put back when the Yearbook closes.
import { useEffect, type RefObject } from 'react'

const GESTURES = ['gesturestart', 'gesturechange', 'gestureend'] as const
/** The same colour as --yb-band in yearbook.css. */
const YEARBOOK_BAND = '#0c0b0a'

export function useYearbookScreen(root: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const el = root.current
    const stop = (e: Event) => e.preventDefault()
    for (const g of GESTURES) el?.addEventListener(g, stop, { passive: false })
    const html = document.documentElement, body = document.body
    const before = { html: html.style.backgroundColor, body: body.style.backgroundColor }
    html.style.backgroundColor = YEARBOOK_BAND
    body.style.backgroundColor = YEARBOOK_BAND
    const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')
    const themeBefore = meta?.getAttribute('content') ?? null
    meta?.setAttribute('content', YEARBOOK_BAND)
    return () => {
      for (const g of GESTURES) el?.removeEventListener(g, stop)
      html.style.backgroundColor = before.html
      body.style.backgroundColor = before.body
      if (meta && themeBefore != null) meta.setAttribute('content', themeBefore)
    }
  }, [root])
}
