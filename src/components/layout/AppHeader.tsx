/**
 * AppHeader — replaces layout/Header.tsx + layout/TabNav.tsx + the per-tab
 * SystemRibbon/ModeToggle/TickerStrip. One sticky header for the whole app;
 * Simple/Advanced is GLOBAL (state lives in App.tsx).
 */
import { type ReactNode } from 'react'
import { Segmented, mono } from '../ui/primitives'
import type { ViewMode } from '../ui/ModeToggle'
import { useMarketLabel } from './marketClock'

export const TABS = [
  { id: 'overview', label: 'Overview' }, { id: 'roadmap', label: 'Roadmap' },
  { id: 'portfolio', label: 'Portfolio' }, { id: 'risk', label: 'Risk' },
  { id: 'returns', label: 'Returns' }, { id: 'tax', label: 'Tax' },
  { id: 'cashflow', label: 'Cash flow' }, { id: 'forecast', label: 'Forecast' },
  { id: 'drawdown', label: 'Drawdown' }, { id: 'simulate', label: 'Simulate' },
  { id: 'research', label: 'Research' }, { id: 'trade_sim', label: 'Trade sim' },
  { id: 'ai', label: 'AI' }, { id: 'balance_history', label: 'Balance' },
  { id: 'settings', label: 'Settings' },
  // 'signals' intentionally removed in the redesign
] as const
export type TabId = typeof TABS[number]['id']
const TOOLS = new Set<TabId>(['balance_history', 'settings'])

// Legacy tab IDs stored in localStorage — map to current IDs on load
const LEGACY_MAP: Record<string, TabId> = {
  summary: 'overview', detail: 'portfolio', performance: 'returns', conversion: 'tax',
  spending: 'cashflow', predictions: 'forecast', intelligence: 'risk', simulations: 'simulate',
  signals: 'overview',
}

export function resolveLegacyTabId(id: string): TabId {
  if (LEGACY_MAP[id]) return LEGACY_MAP[id]
  return TABS.some(t => t.id === id) ? (id as TabId) : 'overview'
}

export const tabLabel = (id: string) => TABS.find(t => t.id === id)?.label ?? id

interface Props {
  active: TabId; onTab: (t: TabId) => void
  mode: ViewMode; onMode: (m: ViewMode) => void
  ground: 'light' | 'dark'; onGround: () => void
  updatedTitle?: string; schwabLive?: boolean
  onRefresh: () => void; isRefreshing: boolean
  onFind?: () => void
  /** Set while Schwab needs re-auth — shows a button that reopens the prompt. */
  onSchwabReconnect?: () => void
  /** Overrides the 'Reconnect Schwab' label (e.g. early-renewal hint). */
  schwabLabel?: string
}

export function AppHeader(p: Props) {
  const { clock, market } = useMarketLabel()
  return (
    <header style={{ position: 'sticky', top: 0, zIndex: 20, background: 'var(--fd-page)', padding: '0 48px', borderBottom: '5px solid var(--fd-rule)' }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 24, height: 64 }}>
        <span style={{ fontSize: 18, fontWeight: 500, letterSpacing: '-0.005em', whiteSpace: 'nowrap', flexShrink: 0 }}>Financial Dashboard</span>
        <div style={{ display: 'flex', alignItems: 'center', gap: 16, ...mono, color: 'var(--fd-muted)', whiteSpace: 'nowrap', minWidth: 0 }}>
          {p.onFind && (
            <button className="fd-ws-fill" onClick={p.onFind} aria-label="Find a section or metric (⌘K)" style={{
              height: 32, padding: '0 10px 0 14px', border: '1px solid var(--fd-ink)', background: 'transparent', color: 'var(--fd-ink)',
              ...mono, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: 24,
            }}>
              Find<span style={{ border: '1px solid var(--fd-hairline)', padding: '2px 6px', color: 'var(--fd-muted)' }}>⌘K</span>
            </button>
          )}
          <span title={p.updatedTitle} className="fd-hide-narrow">{clock}</span>
          <span style={{ color: 'var(--fd-ink)' }}>{market}</span>
          {p.onSchwabReconnect
            ? <HeaderButton onClick={p.onSchwabReconnect}><span style={{ color: 'var(--fd-alert)' }}>{p.schwabLabel ?? 'Reconnect Schwab'}</span></HeaderButton>
            : p.schwabLive !== undefined && <span>Schwab {p.schwabLive ? 'live' : 'config'}</span>}
          <HeaderButton onClick={p.onRefresh} disabled={p.isRefreshing}>{p.isRefreshing ? 'Refreshing…' : 'Refresh'}</HeaderButton>
          <HeaderButton onClick={p.onGround}>{p.ground === 'dark' ? 'Light' : 'Dark'}</HeaderButton>
        </div>
      </div>
      <div style={{ display: 'flex', alignItems: 'stretch', justifyContent: 'space-between', gap: 16 }}>
        <nav className="fd-noscroll" style={{ display: 'flex', overflowX: 'auto', marginLeft: -8 }}>
          {TABS.map((t, i) => {
            const on = t.id === p.active
            return (
              <button key={t.id} className={on ? undefined : 'fd-tab'} onClick={() => p.onTab(t.id)} aria-current={on ? 'page' : undefined} style={{
                display: 'flex', alignItems: 'baseline', gap: 4, height: 44, padding: '0 8px', border: 'none', cursor: 'pointer', whiteSpace: 'nowrap',
                paddingTop: 14,
                background: on ? 'var(--fd-ink)' : 'transparent',
                color: on ? 'var(--fd-page)' : TOOLS.has(t.id) ? 'var(--fd-muted)' : 'var(--fd-ink)',
              }}>
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, letterSpacing: '0.03em', opacity: 0.64 }}>{String(i + 1).padStart(2, '0')}</span>
                <span style={{ fontSize: 13, fontWeight: on ? 500 : 400 }}>{t.label}</span>
              </button>
            )
          })}
        </nav>
        <div style={{ display: 'flex', alignItems: 'center', flexShrink: 0 }}>
          <Segmented size="sm" value={p.mode} onChange={p.onMode} options={[{ id: 'simple', label: 'Simple' }, { id: 'advanced', label: 'Advanced' }]} />
        </div>
      </div>
    </header>
  )
}

function HeaderButton({ children, onClick, disabled }: { children: ReactNode; onClick: () => void; disabled?: boolean }) {
  return (
    <button className="fd-ghost" onClick={onClick} disabled={disabled} style={{
      height: 32, padding: '0 14px', border: '1px solid var(--fd-hairline)', background: 'transparent', color: 'var(--fd-ink)',
      ...mono, cursor: disabled ? 'not-allowed' : 'pointer',
    }}>{children}</button>
  )
}
