// The mouse-only extras of the story: hover details (`data-tip`), covers that
// lean toward the pointer, and the closing card's slight tilt. Off on touch
// screens; never part of a still render. Hover details are information, so
// they stay on under reduced motion; the tilts are motion and switch off there.
import { useEffect, useState, type RefObject } from 'react'

const TILT = '.fan .cv,.favs .cv,.shelf .cv,.dcard .cv,.tiltbox .cv,.era .cv'

/** True when the pointer can hover (a mouse or trackpad). */
export function useFinePointer(): boolean {
  const query = '(hover: hover) and (pointer: fine)'
  const get = () => typeof window !== 'undefined' && window.matchMedia(query).matches
  const [fine, setFine] = useState(get)
  useEffect(() => {
    const a = window.matchMedia(query)
    const on = () => setFine(get())
    a.addEventListener('change', on)
    return () => a.removeEventListener('change', on)
  }, [])
  return fine
}

export function useReducedMotion(): boolean {
  const q = '(prefers-reduced-motion: reduce)'
  const [r, setR] = useState(() => typeof window !== 'undefined' && window.matchMedia(q).matches)
  useEffect(() => {
    const mq = window.matchMedia(q)
    const on = () => setR(mq.matches)
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [])
  return r
}

/** `enabled`: hover details (a hovering pointer). `tilt`: also the covers and the card lean (no reduced motion). */
export function useMouseExtras(stage: RefObject<HTMLElement | null>, tip: RefObject<HTMLDivElement | null>, enabled: boolean, tilt: boolean) {
  useEffect(() => {
    const el = stage.current
    const tp = tip.current
    if (!el || !tp || !enabled) return
    // Leaving a labelled thing hides the label after a moment, so crossing the
    // gap between two covers on the wall does not blink it off and on.
    let hideTimer = 0
    const hideTip = () => { clearTimeout(hideTimer); hideTimer = 0; tp.classList.remove('on') }
    const hideSoon = () => { if (!hideTimer && tp.classList.contains('on')) hideTimer = window.setTimeout(() => { hideTimer = 0; tp.classList.remove('on') }, 140) }
    // On the document, so a React handler (the projection scrub) has updated its
    // element's tooltip before it is read here.
    function move(e: MouseEvent) {
      const target = e.target as Element | null
      if (!target || !el!.contains(target)) { leave(); return }
      // hover details
      const t = target?.closest?.('[data-tip]') as HTMLElement | SVGElement | null
      if (!t || !tp) { hideSoon() } else {
        clearTimeout(hideTimer); hideTimer = 0
        // "title|detail|detail": the first line, then each further line small.
        const text = t.dataset.tip ?? ''
        if (tp.dataset.text !== text) {
          const [a, ...rest] = text.split('|')
          tp.replaceChildren(document.createTextNode(a))
          for (const line of rest) { if (!line) continue; const s = document.createElement('small'); s.textContent = line; tp.appendChild(s) }
          tp.dataset.text = text
        }
        tp.classList.add('on')
        const w = tp.offsetWidth, h = tp.offsetHeight
        tp.style.left = `${Math.min(window.innerWidth - w - 8, Math.max(8, e.clientX - w / 2))}px`
        // Above the pointer; below it when there is no room above, so the label never lies over the pointer.
        const above = e.clientY - h - 14
        tp.style.top = `${above >= 8 ? above : Math.min(window.innerHeight - h - 8, e.clientY + 24)}px`
      }
      if (!tilt) return
      // covers lean toward the pointer
      const im = target?.closest?.(TILT) as HTMLElement | null
      el!.querySelectorAll<HTMLElement>('.cv.hot').forEach(o => {
        if (o !== im) { o.classList.remove('hot'); o.style.rotate = ''; o.style.scale = '' }
      })
      if (im) {
        const r = im.getBoundingClientRect()
        const x = (e.clientX - r.left) / r.width - 0.5, y = (e.clientY - r.top) / r.height - 0.5
        im.classList.add('hot')
        im.style.rotate = `${(-y).toFixed(3)} ${x.toFixed(3)} 0 ${(Math.hypot(x, y) * 26).toFixed(1)}deg`
        im.style.scale = '1.06'
      }
      // the closing card follows a little
      const card = el!.querySelector<HTMLElement>('.card')
      if (card) {
        if (target?.closest?.('.card')) {
          const r = card.getBoundingClientRect()
          const x = (e.clientX - r.left) / r.width - 0.5, y = (e.clientY - r.top) / r.height - 0.5
          card.style.rotate = `${(-y).toFixed(3)} ${x.toFixed(3)} 0 ${(Math.hypot(x, y) * 5).toFixed(1)}deg`
        } else card.style.rotate = ''
      }
    }
    function leave() {
      hideTip()
      el!.querySelectorAll<HTMLElement>('.cv.hot').forEach(o => { o.classList.remove('hot'); o.style.rotate = ''; o.style.scale = '' })
      const card = el!.querySelector<HTMLElement>('.card')
      if (card) card.style.rotate = ''
    }
    document.addEventListener('mousemove', move)
    document.addEventListener('mouseleave', leave)
    return () => {
      document.removeEventListener('mousemove', move)
      document.removeEventListener('mouseleave', leave)
      hideTip()
    }
  }, [stage, tip, enabled, tilt])
}
