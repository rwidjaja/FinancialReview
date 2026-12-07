/**
 * usePullToRefresh — iOS-style pull-to-refresh on a scroll container.
 *
 * Only engages when the container is scrolled to the very top and the finger
 * moves mostly downward. Drag distance is damped; releasing past `threshold`
 * calls `onRefresh` (the app's existing refresh). Listeners are passive, so
 * normal scrolling is never blocked; the container's own rubber-band bounce
 * stays native.
 *
 * Returns the current pull distance (px, damped) and whether it has passed
 * the threshold, for an indicator to render.
 */
import { useEffect, useRef, useState, type RefObject } from 'react'

export function usePullToRefresh(
  ref: RefObject<HTMLElement | null>,
  onRefresh: () => void,
  { enabled = true, threshold = 72, busy = false, resetKey }: {
    enabled?: boolean; threshold?: number; busy?: boolean
    /** Change when the scroller element is remounted (e.g. a shell swap) so listeners re-attach. */
    resetKey?: string
  } = {},
) {
  const [pull, setPull] = useState(0)
  const start = useRef<{ x: number; y: number } | null>(null)
  const active = useRef(false)
  const dist = useRef(0)
  const cb = useRef(onRefresh)
  const busyRef = useRef(busy)
  useEffect(() => { cb.current = onRefresh; busyRef.current = busy })

  useEffect(() => {
    const el = ref.current
    if (!el || !enabled) return
    const onStart = (e: TouchEvent) => {
      if (e.touches.length !== 1 || el.scrollTop > 0 || busyRef.current) { start.current = null; return }
      // Ignore drags that begin inside a dialog (or anything marked data-no-ptr).
      const t = e.target as HTMLElement | null
      if (t?.closest('[role="dialog"], [data-no-ptr]')) { start.current = null; return }
      // A nested vertical scroller that isn't at its top owns this drag.
      for (let n = t; n && n !== el; n = n.parentElement) {
        if (n.scrollTop > 0 && /(auto|scroll)/.test(getComputedStyle(n).overflowY)) { start.current = null; return }
      }
      start.current = { x: e.touches[0].clientX, y: e.touches[0].clientY }
      active.current = false
      dist.current = 0
    }
    const onMove = (e: TouchEvent) => {
      const s = start.current
      if (!s) return
      const dy = e.touches[0].clientY - s.y
      const dx = e.touches[0].clientX - s.x
      if (!active.current) {
        if (dy < 8) { if (dy < -4 || Math.abs(dx) > 12) start.current = null; return }
        if (Math.abs(dx) > dy) { start.current = null; return }
        if (el.scrollTop > 0) { start.current = null; return }
        active.current = true
      }
      // Rubber-band damping: fast at first, then resists.
      const d = Math.max(0, Math.min(140, dy * 0.5))
      dist.current = d
      setPull(d)
    }
    const onEnd = () => {
      const fire = active.current && dist.current >= threshold
      start.current = null
      active.current = false
      dist.current = 0
      setPull(0)
      if (fire) cb.current()
    }
    el.addEventListener('touchstart', onStart, { passive: true })
    el.addEventListener('touchmove', onMove, { passive: true })
    el.addEventListener('touchend', onEnd, { passive: true })
    el.addEventListener('touchcancel', onEnd, { passive: true })
    return () => {
      el.removeEventListener('touchstart', onStart)
      el.removeEventListener('touchmove', onMove)
      el.removeEventListener('touchend', onEnd)
      el.removeEventListener('touchcancel', onEnd)
    }
  }, [ref, enabled, threshold, resetKey])

  return { pull, armed: pull >= threshold }
}
