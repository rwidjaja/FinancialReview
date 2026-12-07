/**
 * TabletShell — the iPad (touch, ≥700px) chrome. Desktop keeps AppHeader.
 *
 *   landscape:  ┌ sidebar (persistent) ┬ top bar ───────────────────┐
 *               │ grouped tabs, 48px   │ tab title · Find · ⟳ · S/A │
 *               │ rows, settings,      ├────────────────────────────┤
 *               │ theme, Schwab        │ content (scrolls)          │
 *   portrait:   sidebar becomes a slide-over drawer opened from the top
 *               bar's menu button; picking a tab closes it.
 *
 * Every control is ≥44px, chrome is non-selectable with no long-press
 * callout (see the html[data-device="tablet"] rules in index.css), and the
 * top bar / sidebar pad for the safe-area insets (viewport-fit=cover).
 */
import { useEffect, useRef, type ReactNode, type Ref } from 'react'
import { Menu, Search, RefreshCw, Moon, Sun, X, type LucideIcon } from 'lucide-react'
import { Segmented, mono } from '../ui/primitives'
import type { ViewMode } from '../ui/ModeToggle'
import type { TabId } from './AppHeader'
import { NAV_GROUPS, SETTINGS_ITEM, navGroupFor, navItemFor, type NavItem } from './navModel'
import { useMarketLabel } from './marketClock'

const SIDEBAR_W = 264

// ── Sidebar ──────────────────────────────────────────────────────────────────

export function TabletSidebar({ active, onTab, persistent, open, onClose, ground, onGround, schwabLive, onSchwabReconnect, schwabLabel, updatedTitle }: {
  active: TabId; onTab: (t: TabId) => void
  /** Landscape: always visible in the layout. Portrait: a drawer. */
  persistent: boolean; open: boolean; onClose: () => void
  ground: 'light' | 'dark'; onGround: () => void
  schwabLive?: boolean; onSchwabReconnect?: () => void; schwabLabel?: string; updatedTitle?: string
}) {
  const { clock, market } = useMarketLabel()

  // Drawer: close on Escape (hardware keyboards); move focus into the drawer on
  // open and back to whatever opened it on close. (App locks the page scroll.)
  const closeRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (persistent || !open) return
    const prev = document.activeElement as HTMLElement | null
    closeRef.current?.focus({ preventScroll: true })
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => { window.removeEventListener('keydown', onKey); prev?.focus?.({ preventScroll: true }) }
  }, [persistent, open, onClose])

  const pick = (id: TabId) => { onTab(id); if (!persistent) onClose() }

  // Keep the current tab visible in the (scrollable) list.
  const listRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>('[aria-current="page"]')?.scrollIntoView({ block: 'nearest' })
  }, [active, open])

  const panel = (
    <nav aria-label="Tabs" className="fd-chrome" style={{
      width: persistent ? SIDEBAR_W : Math.min(320, SIDEBAR_W + 40), height: '100%', flexShrink: 0,
      display: 'flex', flexDirection: 'column', background: 'var(--fd-page)',
      borderRight: persistent ? '1px solid var(--fd-hairline)' : '1px solid var(--fd-rule)',
      paddingTop: 'env(safe-area-inset-top)', paddingLeft: 'env(safe-area-inset-left)', paddingBottom: 'env(safe-area-inset-bottom)',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, padding: '0 8px 0 20px', minHeight: 64, borderBottom: '5px solid var(--fd-rule)' }}>
        <span style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
          <span style={{ fontSize: 17, fontWeight: 500, letterSpacing: '-0.005em', whiteSpace: 'nowrap' }}>Financial Dashboard</span>
          <span style={{ ...mono, fontSize: 11, color: 'var(--fd-muted)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={updatedTitle}>{market}</span>
        </span>
        {!persistent && <IconButton ref={closeRef} icon={X} label="Close menu" onClick={onClose} />}
      </div>

      <div ref={listRef} className="fd-noscroll" style={{ flex: 1, overflowY: 'auto', overscrollBehavior: 'contain', padding: '4px 0 12px' }}>
        {NAV_GROUPS.map(g => (
          <div key={g.id} style={{ display: 'flex', flexDirection: 'column', padding: '10px 0 2px' }}>
            <span style={{ ...mono, fontSize: 11, color: 'var(--fd-muted)', padding: '0 20px 4px' }}>{g.label}</span>
            {g.items.map(it => <NavRow key={it.id} item={it} on={it.id === active} onPick={pick} />)}
          </div>
        ))}
      </div>

      <div style={{ borderTop: '2px solid var(--fd-rule)', display: 'flex', flexDirection: 'column', padding: '4px 0 8px' }}>
        <NavRow item={SETTINGS_ITEM} on={active === 'settings'} onPick={pick} muted />
        {onSchwabReconnect && <SideAction label={schwabLabel ?? 'Reconnect Schwab'} alert onClick={onSchwabReconnect} />}
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, padding: '0 8px 0 20px' }}>
          <span style={{ ...mono, fontSize: 11, color: 'var(--fd-muted)', lineHeight: 1.4 }}>
            {schwabLive !== undefined && !onSchwabReconnect ? <>Schwab {schwabLive ? 'live' : 'config'}<br /></> : null}{clock}
          </span>
          <IconButton icon={ground === 'dark' ? Sun : Moon} label={ground === 'dark' ? 'Light ground' : 'Dark ground'} onClick={onGround} />
        </div>
      </div>
    </nav>
  )

  if (persistent) return panel
  return (
    <>
      <div onClick={onClose} aria-hidden style={{
        position: 'fixed', inset: 0, zIndex: 60, background: 'rgba(22,22,22,.40)',
        opacity: open ? 1 : 0, pointerEvents: open ? 'auto' : 'none', transition: 'opacity 200ms var(--ease)',
      }} />
      <div role="dialog" aria-modal={open} aria-label="Navigation" aria-hidden={!open} style={{
        position: 'fixed', top: 0, bottom: 0, left: 0, zIndex: 61,
        transform: open ? 'translateX(0)' : 'translateX(-102%)', transition: 'transform 260ms var(--ease)',
        visibility: open ? 'visible' : 'hidden',
      }}>
        {panel}
      </div>
    </>
  )
}

function NavRow({ item, on, onPick, muted }: { item: NavItem; on: boolean; onPick: (id: TabId) => void; muted?: boolean }) {
  const Icon = item.icon
  return (
    <button onClick={() => onPick(item.id)} aria-current={on ? 'page' : undefined} className={on ? undefined : 'fd-press'} style={{
      display: 'flex', alignItems: 'center', gap: 14, minHeight: 46, padding: '0 20px', border: 'none', textAlign: 'left',
      background: on ? 'var(--fd-ink)' : 'transparent', color: on ? 'var(--fd-page)' : muted ? 'var(--fd-muted)' : 'var(--fd-ink)',
      fontSize: 16, fontWeight: on ? 500 : 400, cursor: 'pointer', width: '100%',
    }}>
      <Icon size={20} strokeWidth={1.6} aria-hidden style={{ flexShrink: 0, opacity: on ? 1 : 0.8 }} />
      <span style={{ whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{item.label}</span>
    </button>
  )
}

function SideAction({ icon: Icon, label, onClick, alert }: { icon?: LucideIcon; label: string; onClick: () => void; alert?: boolean }) {
  return (
    <button onClick={onClick} className="fd-press" style={{
      display: 'flex', alignItems: 'center', gap: 14, minHeight: 48, padding: '0 20px', border: 'none', background: 'transparent',
      color: alert ? 'var(--fd-alert)' : 'var(--fd-muted)', fontSize: 16, textAlign: 'left', cursor: 'pointer', width: '100%',
    }}>
      {Icon ? <Icon size={20} strokeWidth={1.6} aria-hidden style={{ flexShrink: 0 }} /> : <span style={{ width: 20 }} />}
      {label}
    </button>
  )
}

// ── Top bar ──────────────────────────────────────────────────────────────────

export function TabletTopBar({ active, showMenu, onMenu, mode, onMode, onFind, onRefresh, isRefreshing }: {
  active: TabId; showMenu: boolean; onMenu: () => void
  mode: ViewMode; onMode: (m: ViewMode) => void
  onFind: () => void; onRefresh: () => void; isRefreshing: boolean
}) {
  const item = navItemFor(active)
  const group = navGroupFor(active)
  return (
    <header className="fd-chrome" style={{
      position: 'sticky', top: 0, zIndex: 20, background: 'var(--fd-page)', borderBottom: '5px solid var(--fd-rule)',
      paddingTop: 'env(safe-area-inset-top)', paddingRight: 'max(16px, env(safe-area-inset-right))',
      paddingLeft: showMenu ? 'max(8px, env(safe-area-inset-left))' : 24,
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, height: 64 }}>
        {showMenu && <IconButton icon={Menu} label="Open menu" onClick={onMenu} />}
        <span style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0, flex: 1 }}>
          {group && <span style={{ ...mono, fontSize: 11, color: 'var(--fd-muted)' }}>{group.label}</span>}
          <span style={{ fontSize: 20, fontWeight: 500, letterSpacing: '-0.01em', lineHeight: 1.1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{item.label}</span>
        </span>
        <button onClick={onFind} aria-label="Find a section or metric" className="fd-press" style={{
          height: 44, padding: '0 14px', border: '1px solid var(--fd-ink)', background: 'transparent', color: 'var(--fd-ink)',
          display: 'inline-flex', alignItems: 'center', gap: 8, ...mono, cursor: 'pointer', flexShrink: 0,
        }}>
          <Search size={18} strokeWidth={1.8} aria-hidden />Find
        </button>
        <IconButton icon={RefreshCw} label={isRefreshing ? 'Refreshing' : 'Refresh data'} onClick={onRefresh} disabled={isRefreshing} spin={isRefreshing} bordered />
        <div style={{ flexShrink: 0 }}>
          <Segmented value={mode} onChange={onMode} options={[{ id: 'simple', label: 'Simple' }, { id: 'advanced', label: 'Advanced' }]} />
        </div>
      </div>
    </header>
  )
}

export function IconButton({ icon: Icon, label, onClick, disabled, spin, bordered, ref }: {
  icon: LucideIcon; label: string; onClick: () => void; disabled?: boolean; spin?: boolean; bordered?: boolean; ref?: Ref<HTMLButtonElement>
}) {
  return (
    <button ref={ref} onClick={onClick} disabled={disabled} aria-label={label} title={label} className="fd-press" style={{
      width: 44, height: 44, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0,
      border: bordered ? '1px solid var(--fd-hairline)' : 'none', background: 'transparent', color: 'var(--fd-ink)', cursor: 'pointer',
      // keep a disabled spinner readable
      ...(spin ? { opacity: 1 } : null),
    }}>
      <Icon size={20} strokeWidth={1.8} aria-hidden className={spin ? 'anim-spin' : undefined} />
    </button>
  )
}

// ── Pull-to-refresh indicator ────────────────────────────────────────────────

export function PullIndicator({ pull, armed }: { pull: number; armed: boolean }) {
  if (pull <= 0) return null
  return (
    <div aria-hidden className="fd-chrome" style={{
      height: pull, overflow: 'hidden', display: 'flex', alignItems: 'flex-end', justifyContent: 'center', paddingBottom: 10,
      ...mono, fontSize: 11, color: armed ? 'var(--fd-ink)' : 'var(--fd-muted)',
    }}>
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, opacity: Math.min(1, pull / 48) }}>
        <RefreshCw size={16} strokeWidth={2} style={{ transform: `rotate(${pull * 3}deg)` }} />
        {armed ? 'Release to refresh' : 'Pull to refresh'}
      </span>
    </div>
  )
}

/** Tablet content frame: sidebar + scrolling main column. */
export function TabletFrame({ sidebar, children }: { sidebar: ReactNode; children: ReactNode }) {
  return (
    <div className="fd-tablet-root" style={{ display: 'flex', height: '100%', overflow: 'hidden' }}>
      {sidebar}
      {children}
    </div>
  )
}
