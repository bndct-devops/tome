import type { CSSProperties } from 'react'
import type { BookId } from './types'
import type { Model } from './model'
import { bookName } from './format'

/** One cover. Its name is the hover tooltip (unless `tip` is false, where the
 *  element around it already says what it is). A book without a cover is a
 *  plain coloured block with its title. */
export function Cover({ m, id, className = '', tip = true, style }: {
  m: Model
  id: BookId | null | undefined
  className?: string
  tip?: boolean
  style?: CSSProperties
}) {
  const b = m.book(id)
  const name = bookName(b)
  const src = b?.cover
  if (!src) {
    return (
      <div className={`cv blank ${className}`} data-tip={tip && name ? name : undefined}
        style={{ ...style, ['--h' as string]: m.hue(id) }}>
        <span>{name}</span>
      </div>
    )
  }
  return (
    <img className={`cv ${className}`} src={src} alt={name} draggable={false}
      data-tip={tip && name ? name : undefined} decoding="async" style={style} />
  )
}
