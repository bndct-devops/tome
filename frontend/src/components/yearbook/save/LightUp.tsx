// The loading screen while saved images render ("light up"): one cover per
// chosen page, grey until that page is actually drawn, over a backdrop made of
// the same covers, each strip fading in with its page. No artificial delay: it
// shows the real progress and goes when the last page is done.
import { useEffect, useState, type CSSProperties } from 'react'
import { useLingui } from '@lingui/react/macro'

export interface LightUpCover { key: string; src: string | null; hue: number }

export function LightUp({ covers, lit, shown }: { covers: LightUpCover[]; lit: number; shown: boolean }) {
  const { t } = useLingui()
  // Mounted hidden, then shown on the next frame, so the 0.2 s fade runs.
  const [on, setOn] = useState(false)
  useEffect(() => {
    if (!shown) { setOn(false); return }
    const r = requestAnimationFrame(() => setOn(true))
    return () => cancelAnimationFrame(r)
  }, [shown])
  const n = covers.length
  const cols = Math.min(n, n > 12 ? 7 : 6)
  const many = n > 1
  const pageNo = Math.min(n, lit + 1), pageCount = n
  return (
    <div className={`yb-veil${on ? ' on' : ''}`} role="status" aria-live="polite">
      <div className="vbg" aria-hidden>
        {covers.map((c, k) => c.src
          ? <img key={c.key} src={c.src} alt="" className={k < lit ? 'on' : ''} style={{ order: (k * 5) % n }} />
          : <i key={c.key} className={k < lit ? 'on' : ''} style={{ order: (k * 5) % n, '--h': c.hue } as CSSProperties} />)}
      </div>
      <div className="vbox">
        <div className="vshelf" style={{ gridTemplateColumns: `repeat(${cols}, 46px)` }} aria-hidden>
          {covers.map((c, k) => c.src
            ? <img key={c.key} src={c.src} alt="" className={k < lit ? 'lit' : ''} />
            : <i key={c.key} className={k < lit ? 'lit' : ''} style={{ '--h': c.hue } as CSSProperties} />)}
        </div>
        <div className="vtitle">{many ? t`Making your images` : t`Making your image`}</div>
        <div className="vsub">{many ? t`Page ${pageNo} of ${pageCount}` : t`One moment`}</div>
      </div>
    </div>
  )
}
