/** Market clock shared by the desktop header and the touch (iPad) shell. */
import { useEffect, useState } from 'react'
import { useMarketStatus } from '../../hooks/useDashboardData'
import type { MarketStatus } from '../../types/dashboard'

// ── Market clock ─────────────────────────────────────────────────────────────
// Calendar-aware via useMarketStatus(); naive Mon–Fri 9:30–16:00 ET fallback
// only before the first fetch resolves.
function naiveMarketIsOpen(): boolean {
  const et = new Date(new Date().toLocaleString('en-US', { timeZone: 'America/New_York' }))
  const day = et.getDay()
  if (day === 0 || day === 6) return false
  const mins = et.getHours() * 60 + et.getMinutes()
  return mins >= 9 * 60 + 30 && mins < 16 * 60
}

function secondsToNextEvent(status: MarketStatus | undefined): number | null {
  if (!status) return null
  const target = status.is_open ? status.market_close_utc : status.next_open_utc
  return target ? Math.max(0, Math.floor((new Date(target).getTime() - Date.now()) / 1000)) : null
}

function fmtCountdown(secs: number): string {
  const h = Math.floor(secs / 3600), m = Math.floor((secs % 3600) / 60)
  if (h > 0) return `${h}h ${m}m`
  return `${m}m`
}

function fmtNow(d: Date): string {
  const day = d.toLocaleDateString('en-US', { weekday: 'short', timeZone: 'America/New_York' })
  const date = d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'America/New_York' })
  const time = d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'America/New_York' })
  return `${day} ${date} · ${time} ET`
}

export function useMarketLabel() {
  const { data: status } = useMarketStatus()
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 15_000)
    return () => clearInterval(id)
  }, [])
  const open = status ? status.is_open : naiveMarketIsOpen()
  const secs = secondsToNextEvent(status)
  const market = `Market ${open ? 'open' : 'closed'}${secs != null ? ` · ${fmtCountdown(secs)}${open ? '' : ' to open'}` : ''}`
  return { clock: fmtNow(now), market }
}
