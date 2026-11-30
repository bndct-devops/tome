// A shared Yearbook (/share/:token with kind "yearbook"): the same story from
// the payload stored when the link was made, read-only. Nothing here calls
// an authenticated endpoint; covers come from the public cover endpoint the
// payload already points at. No save panel, no keep-private list, no close
// into Tome, no links into the app. Saving images is left to the owner (the
// images say "My <year> in books"), see DECISIONS.md.
import { useEffect, useRef } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { YearbookStory } from './YearbookStory'
import { useYearbookScreen } from './useYearbookScreen'
import type { YearbookData } from './types'
import './yearbook.css'

export interface SharedYearbook {
  kind: 'yearbook'
  year: number
  snapshot_at: string | null
  expires_at: string | null
  yearbook: YearbookData
}

export default function YearbookShareView({ share }: { share: SharedYearbook }) {
  const { t, i18n } = useLingui()
  const year = share.year
  useEffect(() => { document.title = t`Yearbook ${year} - Tome` }, [year, t])
  const asOf = share.snapshot_at
    ? new Date(share.snapshot_at).toLocaleDateString(i18n.locale, { day: 'numeric', month: 'long', year: 'numeric' })
    : null
  const rootRef = useRef<HTMLDivElement>(null)
  useYearbookScreen(rootRef)
  return (
    <div ref={rootRef} className="yb-root">
      <YearbookStory data={share.yearbook} readOnly
        note={asOf ? <Trans>A reader's Yearbook, as it was on {asOf}</Trans> : <Trans>A reader's Yearbook</Trans>} />
    </div>
  )
}
