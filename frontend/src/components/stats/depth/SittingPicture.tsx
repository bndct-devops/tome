import type { Sitting } from './types'
import './picture.css'

/** One sitting drawn as its stretches, breaks and chapter ends.
 *  `compact` is the small form for rows and the day card (no legend, no axis labels). */
export interface SittingPictureProps {
  sitting: Sitting
  compact?: boolean
  /** Show the legend that says what each state means (full form only). */
  legend?: boolean
  className?: string
}

export function SittingPicture({ sitting, compact = false, className }: SittingPictureProps) {
  return <div className={className} data-sitting-picture data-compact={compact || undefined} data-segments={sitting.segments.length} />
}
