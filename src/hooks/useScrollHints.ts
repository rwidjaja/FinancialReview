/**
 * useScrollHints — phone-only affordance for sideways-scrolling blocks.
 *
 * Finds every horizontally scrollable container inside the phone content
 * scroller (tables, fixed-width row grids, .fd-hscroll) and keeps a
 * `data-hs` attribute on it in sync with its scroll position:
 *   "r"  more content to the right   "l"  more to the left   "lr"  both
 * CSS (index.css, html[data-device="phone"] [data-hs]) turns that into a soft
 * edge fade via mask-image, so the block reads as scrollable without extra
 * chrome. Only mounted by PhoneFrame — desktop and tablet never run it.
 */
import { useEffect } from 'react'

const EDGE = 2   // px of slack before an edge counts as "reached"

function setHint(el: HTMLElement) {
  const max = el.scrollWidth - el.clientWidth
  let v = ''
  if (max > EDGE) {
    if (el.scrollLeft > EDGE) v += 'l'
    if (el.scrollLeft < max - EDGE) v += 'r'
    if (!v) v = ''
  }
  if (v) { if (el.dataset.hs !== v) el.dataset.hs = v } else if (el.dataset.hs) delete el.dataset.hs
}

export function useScrollHints(enabled = true) {
  useEffect(() => {
    if (!enabled) return
    const root = document.querySelector<HTMLElement>('.fd-phone-main')
    if (!root) return
    const tracked = new Set<HTMLElement>()
    const onScroll = (e: Event) => setHint(e.currentTarget as HTMLElement)

    const scan = () => {
      const seen = new Set<HTMLElement>()
      root.querySelectorAll<HTMLElement>('div, section, table, ul').forEach(el => {
        if (el.scrollWidth <= el.clientWidth + EDGE) return
        const ox = getComputedStyle(el).overflowX
        if (ox !== 'auto' && ox !== 'scroll') return
        seen.add(el)
        if (!tracked.has(el)) { tracked.add(el); el.addEventListener('scroll', onScroll, { passive: true }) }
        setHint(el)
      })
      tracked.forEach(el => {
        if (!seen.has(el)) { el.removeEventListener('scroll', onScroll); delete el.dataset.hs; tracked.delete(el) }
      })
    }

    let timer = 0
    const schedule = () => { window.clearTimeout(timer); timer = window.setTimeout(scan, 250) }
    const mo = new MutationObserver(schedule)
    mo.observe(root, { childList: true, subtree: true })
    window.addEventListener('resize', schedule)
    schedule()
    return () => {
      window.clearTimeout(timer); mo.disconnect(); window.removeEventListener('resize', schedule)
      tracked.forEach(el => { el.removeEventListener('scroll', onScroll); delete el.dataset.hs })
    }
  }, [enabled])
}
