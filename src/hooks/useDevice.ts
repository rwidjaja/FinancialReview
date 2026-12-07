/**
 * useDevice — the single source of truth for "what kind of device is this?".
 *
 * Gating is by INPUT first, width second: a touch-first device (coarse pointer,
 * no hover) is a tablet when the viewport is ≥ 700px wide, a phone below that.
 * Width alone is wrong: an iPad Pro in landscape is 1366px wide, which overlaps
 * desktop windows. A desktop with a mouse is always 'desktop', at any width.
 *
 *   kind        'desktop' | 'tablet' | 'phone'
 *   touch       coarse pointer + no hover (iPad, phone)
 *   standalone  launched from the home screen (no browser chrome)
 *   landscape   orientation
 *
 * `applyDeviceAttributes()` mirrors the result onto <html> as
 * data-device / data-standalone so CSS can scope touch rules with
 * `html[data-device="tablet"] …` — desktop never matches, so its styles are
 * untouched. main.tsx calls it once before the first render (no flash) and the
 * hook keeps it current on rotation / Split View resizes.
 *
 * Phone (kind === 'phone') renders PhoneShell (bottom tab bar + compact top
 * bar); its CSS is scoped under html[data-device="phone"] in index.css.
 */
import { useEffect, useState } from 'react'

export type DeviceKind = 'desktop' | 'tablet' | 'phone'

export interface DeviceInfo {
  kind: DeviceKind
  touch: boolean
  standalone: boolean
  landscape: boolean
  width: number
  height: number
}

export const TOUCH_QUERY = '(pointer: coarse) and (hover: none)'
export const TABLET_MIN_WIDTH = 700

const mq = (q: string) => typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia(q).matches

export function detectDevice(): DeviceInfo {
  if (typeof window === 'undefined') return { kind: 'desktop', touch: false, standalone: false, landscape: true, width: 1440, height: 900 }
  const touch = mq(TOUCH_QUERY)
  const width = window.innerWidth
  const height = window.innerHeight
  const standalone = mq('(display-mode: standalone)') || (navigator as Navigator & { standalone?: boolean }).standalone === true
  const kind: DeviceKind = !touch ? 'desktop' : width >= TABLET_MIN_WIDTH ? 'tablet' : 'phone'
  return { kind, touch, standalone, landscape: width > height, width, height }
}

export function applyDeviceAttributes(d: DeviceInfo = detectDevice()) {
  if (typeof document === 'undefined') return
  const el = document.documentElement
  if (d.kind === 'desktop') delete el.dataset.device
  else el.dataset.device = d.kind
  if (d.standalone) el.dataset.standalone = 'true'
  else delete el.dataset.standalone
}

const same = (a: DeviceInfo, b: DeviceInfo) =>
  a.kind === b.kind && a.touch === b.touch && a.standalone === b.standalone && a.landscape === b.landscape && a.width === b.width && a.height === b.height

/** Live device info; re-evaluates on resize, rotation and pointer changes. */
export function useDevice(): DeviceInfo {
  const [d, setD] = useState(detectDevice)
  useEffect(() => {
    let raf = 0
    const update = () => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => {
        const next = detectDevice()
        applyDeviceAttributes(next)
        setD(prev => (same(prev, next) ? prev : next))
      })
    }
    const touchMq = window.matchMedia(TOUCH_QUERY)
    window.addEventListener('resize', update)
    window.addEventListener('orientationchange', update)
    touchMq.addEventListener('change', update)
    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('resize', update)
      window.removeEventListener('orientationchange', update)
      touchMq.removeEventListener('change', update)
    }
  }, [])
  return d
}

/** Generic media-query hook (shared so components don't each roll their own). */
export function useMediaQuery(q: string): boolean {
  const [m, setM] = useState(() => mq(q))
  useEffect(() => {
    const list = window.matchMedia(q)
    const on = () => setM(list.matches)
    list.addEventListener('change', on)
    return () => list.removeEventListener('change', on)
  }, [q])
  return m
}

const isEditable = (el: Element | null) =>
  !!el && (el.tagName === 'TEXTAREA' || (el as HTMLElement).isContentEditable ||
    (el.tagName === 'INPUT' && !/^(checkbox|radio|range|button|submit|reset|file|color)$/i.test((el as HTMLInputElement).type)))

/**
 * Phone only: tracks the on-screen keyboard through the VisualViewport API.
 * iOS (and Chrome ≥108) overlay the keyboard on the layout viewport instead of
 * resizing it, so a full-height app would put its bottom edge behind the
 * keyboard. While a text field is focused and the visual viewport is clearly
 * shorter than the layout viewport, this publishes
 *   --fd-vvh   visual viewport height (px)
 *   --fd-vvtop how far the browser has panned the page down (px)
 * on <html> for the phone root to size itself to, and returns true so the
 * shell can hide its bottom bar. Pinch-zoom (scale > 1) is ignored.
 */
export function useKeyboardViewport(enabled: boolean): boolean {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    const vv = window.visualViewport
    const root = document.documentElement
    const clear = () => { root.style.removeProperty('--fd-vvh'); root.style.removeProperty('--fd-vvtop') }
    if (!enabled || !vv) { clear(); return }
    let raf = 0
    const update = () => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => {
        const kb = vv.scale < 1.01 && isEditable(document.activeElement) && window.innerHeight - vv.height > 120
        if (kb) {
          root.style.setProperty('--fd-vvh', `${Math.round(vv.height)}px`)
          root.style.setProperty('--fd-vvtop', `${Math.max(0, Math.round(vv.offsetTop))}px`)
        } else clear()
        setOpen(kb)
      })
    }
    vv.addEventListener('resize', update)
    vv.addEventListener('scroll', update)
    document.addEventListener('focusin', update)
    document.addEventListener('focusout', update)
    update()
    return () => {
      cancelAnimationFrame(raf)
      vv.removeEventListener('resize', update)
      vv.removeEventListener('scroll', update)
      document.removeEventListener('focusin', update)
      document.removeEventListener('focusout', update)
      clear()
    }
  }, [enabled])
  return enabled && open
}
