/**
 * PhoneShell — the phone (touch, <700px) chrome. Desktop keeps AppHeader,
 * iPad keeps TabletShell; this reuses the same nav model, market clock,
 * pull-to-refresh indicator and icon buttons.
 *
 *   ┌ top bar (sticky in the scroller) ──────────┐
 *   │ group · tab title            Find  ⟳        │
 *   ├─────────────────────────────────────────────┤
 *   │ content (single column, scrolls)            │
 *   ├─────────────────────────────────────────────┤
 *   │ Today · Portfolio · Cash flow · AI · More   │  ← bottom tab bar
 *   └ home-indicator safe area ───────────────────┘
 *
 * "More" opens a bottom sheet with every other tab, display settings
 * (Simple/Advanced, light/dark), Find, and the Schwab / market status.
 * The bar hides while the on-screen keyboard is up so inputs sit right
 * above it (see useKeyboardViewport in hooks/useDevice.ts).
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { MoreHorizontal, Search, RefreshCw, Moon, Sun, X, ChevronRight, type LucideIcon } from 'lucide-react'
import { Segmented, mono } from '../ui/primitives'
import type { ViewMode } from '../ui/ModeToggle'
import type { TabId } from './AppHeader'
import { NAV_GROUPS, SETTINGS_ITEM, navGroupFor, navItemFor, type NavItem } from './navModel'
import { useMarketLabel } from './marketClock'
import { useScrollHints } from '../../hooks/useScrollHints'
import { IconButton } from './TabletShell'

type Slot = NavItem['phone']

/** Bottom-bar destinations, in order. Each slot opens its tab directly. */
const BAR: { slot: Exclude<Slot, 'more'>; tab: TabId; label: string }[] = [
  { slot: 'today', tab: 'overview', label: 'Today' },
  { slot: 'portfolio', tab: 'portfolio', label: 'Portfolio' },
  { slot: 'cashflow', tab: 'cashflow', label: 'Cash flow' },
  { slot: 'ai', tab: 'ai', label: 'AI' },
]
const BAR_TABS = new Set<TabId>(BAR.map(b => b.tab))

/** Every tab that isn't a bar destination, grouped as on the iPad sidebar. */
const MORE_GROUPS = [
  ...NAV_GROUPS.map(g => ({ id: g.id, label: g.label, items: g.items.filter(i => !BAR_TABS.has(i.id)) })).filter(g => g.items.length),
  { id: 'app', label: 'App', items: [SETTINGS_ITEM] },
]

/** Which bar slot lights up for a tab: its navModel slot (Risk → Portfolio, Tax → More…). */
const phoneSlotFor = (id: TabId): Slot => navItemFor(id).phone

// ── Top bar ──────────────────────────────────────────────────────────────────

export function PhoneTopBar({ active, mode, onFind, onRefresh, isRefreshing }: {
  active: TabId; mode: ViewMode
  onFind: () => void; onRefresh: () => void; isRefreshing: boolean
}) {
  const item = navItemFor(active)
  const group = navGroupFor(active)
  const eyebrow = [group?.label ?? 'App', mode === 'advanced' ? 'Advanced' : null].filter(Boolean).join(' · ')
  return (
    <header className="fd-chrome fd-phone-top" style={{
      position: 'sticky', top: 0, zIndex: 20, background: 'var(--fd-page)', borderBottom: '5px solid var(--fd-rule)',
      paddingTop: 'env(safe-area-inset-top)',
      paddingLeft: 'max(var(--fd-gutter, 16px), env(safe-area-inset-left))', paddingRight: 'max(4px, env(safe-area-inset-right))',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 4, height: 56 }}>
        <span style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0, flex: 1 }}>
          <span style={{ ...mono, fontSize: 11, color: 'var(--fd-muted)', whiteSpace: 'nowrap' }}>{eyebrow}</span>
          <span style={{ fontSize: 20, fontWeight: 500, letterSpacing: '-0.01em', lineHeight: 1.1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{item.label}</span>
        </span>
        <IconButton icon={Search} label="Find a section or metric" onClick={onFind} />
        <IconButton icon={RefreshCw} label={isRefreshing ? 'Refreshing' : 'Refresh data'} onClick={onRefresh} disabled={isRefreshing} spin={isRefreshing} />
      </div>
    </header>
  )
}

// ── Bottom tab bar ───────────────────────────────────────────────────────────

export function PhoneTabBar({ active, onTab, onMore, moreOpen, hidden, moreRef }: {
  active: TabId; onTab: (t: TabId) => void; onMore: () => void; moreOpen: boolean
  /** Hidden while the on-screen keyboard is up. */
  hidden?: boolean
  moreRef?: React.Ref<HTMLButtonElement>
}) {
  const slot = phoneSlotFor(active)
  return (
    <nav aria-label="Tabs" className="fd-chrome fd-phone-bar" hidden={hidden} style={{
      flexShrink: 0, display: hidden ? 'none' : 'flex', background: 'var(--fd-page)', borderTop: '2px solid var(--fd-rule)',
      paddingBottom: 'env(safe-area-inset-bottom)', paddingLeft: 'env(safe-area-inset-left)', paddingRight: 'env(safe-area-inset-right)',
    }}>
      {BAR.map(b => {
        const it = navItemFor(b.tab)
        const on = !moreOpen && slot === b.slot
        return <BarButton key={b.slot} icon={it.icon} label={b.label} on={on} current={on && active === b.tab} onClick={() => onTab(b.tab)} />
      })}
      <BarButton ref={moreRef} icon={MoreHorizontal} label="More" on={moreOpen || slot === 'more'} onClick={onMore}
        expanded={moreOpen} current={!moreOpen && slot === 'more'} />
    </nav>
  )
}

function BarButton({ icon: Icon, label, on, current, onClick, expanded, ref }: {
  icon: LucideIcon; label: string; on: boolean; current?: boolean; onClick: () => void; expanded?: boolean; ref?: React.Ref<HTMLButtonElement>
}) {
  return (
    <button ref={ref} onClick={onClick} aria-current={current ? 'page' : undefined}
      aria-haspopup={expanded !== undefined ? 'dialog' : undefined} aria-expanded={expanded}
      style={{
        flex: '1 1 0', minWidth: 0, minHeight: 58, padding: '7px 2px 6px', border: 'none', background: 'transparent', cursor: 'pointer',
        display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 4,
        color: on ? 'var(--fd-ink)' : 'var(--fd-muted)',
      }}>
      <span aria-hidden style={{
        width: 52, height: 28, display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
        background: on ? 'var(--fd-ink)' : 'transparent', color: on ? 'var(--fd-page)' : 'inherit',
        transition: 'background-color 160ms var(--ease), color 160ms var(--ease)',
      }}>
        <Icon size={20} strokeWidth={on ? 2 : 1.7} />
      </span>
      <span style={{ fontSize: 11, lineHeight: 1, fontWeight: on ? 600 : 400, letterSpacing: '0.01em', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: '100%' }}>{label}</span>
    </button>
  )
}

// ── More sheet ───────────────────────────────────────────────────────────────

export function MoreSheet({ open, onClose, active, onTab, mode, onMode, ground, onGround, onFind, schwabLive, onSchwabReconnect, schwabLabel, updatedTitle }: {
  open: boolean; onClose: (restoreFocus?: boolean) => void
  active: TabId; onTab: (t: TabId) => void
  mode: ViewMode; onMode: (m: ViewMode) => void
  ground: 'light' | 'dark'; onGround: () => void
  onFind: () => void
  schwabLive?: boolean; onSchwabReconnect?: () => void; schwabLabel?: string; updatedTitle?: string
}) {
  const { clock, market } = useMarketLabel()
  const closeRef = useRef<HTMLButtonElement>(null)
  const sheetRef = useRef<HTMLDivElement>(null)

  // Focus into the sheet on open; Escape closes; Tab stays inside the sheet.
  // (Focus is returned to the More button by the caller.)
  useEffect(() => {
    if (!open) return
    closeRef.current?.focus({ preventScroll: true })
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); onClose(true); return }
      if (e.key !== 'Tab' || !sheetRef.current) return
      const f = [...sheetRef.current.querySelectorAll<HTMLElement>('button:not(:disabled), [href], input, select, [tabindex]:not([tabindex="-1"])')]
      if (!f.length) return
      const first = f[0], last = f[f.length - 1]
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus() }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])

  // Drag the handle/header down to dismiss.
  const [drag, setDrag] = useState(0)
  const dragStart = useRef<number | null>(null)
  const onTouchStart = (e: React.TouchEvent) => { dragStart.current = e.touches[0].clientY }
  const onTouchMove = (e: React.TouchEvent) => { if (dragStart.current != null) setDrag(Math.max(0, e.touches[0].clientY - dragStart.current)) }
  const onTouchEnd = () => { if (drag > 80) onClose(true); dragStart.current = null; setDrag(0) }

  const pick = (id: TabId) => { onTab(id); onClose(false) }

  return (
    <>
      <div onClick={() => onClose(true)} aria-hidden style={{
        position: 'fixed', inset: 0, zIndex: 60, background: 'rgba(22,22,22,.40)',
        opacity: open ? 1 : 0, pointerEvents: open ? 'auto' : 'none', transition: 'opacity 200ms var(--ease)',
      }} />
      <div ref={sheetRef} role="dialog" aria-modal={open} aria-label="More" aria-hidden={!open} className="fd-chrome fd-phone-sheet" style={{
        position: 'fixed', left: 0, right: 0, bottom: 0, zIndex: 61, maxHeight: 'min(86%, calc(100% - env(safe-area-inset-top) - 24px))',
        display: 'flex', flexDirection: 'column', background: 'var(--fd-page)', borderTop: '5px solid var(--fd-rule)',
        transform: open ? `translateY(${drag}px)` : 'translateY(102%)', transition: drag ? 'none' : `transform 260ms var(--ease), visibility 0s linear ${open ? '0s' : '260ms'}`,
        visibility: open ? 'visible' : 'hidden',
        paddingBottom: 'env(safe-area-inset-bottom)', paddingLeft: 'env(safe-area-inset-left)', paddingRight: 'env(safe-area-inset-right)',
      }}>
        <div onTouchStart={onTouchStart} onTouchMove={onTouchMove} onTouchEnd={onTouchEnd} onTouchCancel={onTouchEnd}
          style={{ flexShrink: 0, display: 'flex', flexDirection: 'column', alignItems: 'stretch', touchAction: 'none' }}>
          <span aria-hidden style={{ alignSelf: 'center', width: 40, height: 4, marginTop: 8, background: 'var(--fd-hairline)' }} />
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, padding: '2px 4px 4px var(--fd-gutter, 16px)' }}>
            <span style={{ display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }}>
              <span style={{ fontSize: 20, fontWeight: 500, letterSpacing: '-0.01em' }}>More</span>
              <span style={{ ...mono, fontSize: 11, color: 'var(--fd-muted)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={updatedTitle}>{market}</span>
            </span>
            <IconButton ref={closeRef} icon={X} label="Close" onClick={() => onClose(true)} />
          </div>
        </div>

        <div className="fd-noscroll" style={{ flex: '1 1 auto', minHeight: 0, overflowY: 'auto', overscrollBehavior: 'contain', paddingBottom: 8 }}>
          {/* Display: Simple/Advanced + ground, then Find */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '8px var(--fd-gutter, 16px) 12px', borderBottom: '1px solid var(--fd-hairline)' }}>
            <div style={{ flex: 1, minWidth: 0 }}>
              <Segmented value={mode} onChange={m => { onMode(m) }} options={[{ id: 'simple', label: 'Simple' }, { id: 'advanced', label: 'Advanced' }]} />
            </div>
            <button onClick={onGround} aria-label={ground === 'dark' ? 'Switch to light ground' : 'Switch to dark ground'} className="fd-press" style={{
              height: 44, padding: '0 14px', border: '1px solid var(--fd-hairline)', background: 'transparent', color: 'var(--fd-ink)',
              display: 'inline-flex', alignItems: 'center', gap: 8, ...mono, cursor: 'pointer', flexShrink: 0,
            }}>
              {ground === 'dark' ? <Sun size={18} strokeWidth={1.8} aria-hidden /> : <Moon size={18} strokeWidth={1.8} aria-hidden />}
              {ground === 'dark' ? 'Light' : 'Dark'}
            </button>
          </div>
          <SheetRow icon={Search} label="Find a section or metric" onClick={() => { onClose(false); onFind() }} />

          {MORE_GROUPS.map(g => (
            <div key={g.id} style={{ display: 'flex', flexDirection: 'column', paddingTop: 12 }}>
              <span style={{ ...mono, fontSize: 11, color: 'var(--fd-muted)', padding: '0 var(--fd-gutter, 16px) 4px' }}>{g.label}</span>
              {g.items.map(it => <SheetRow key={it.id} icon={it.icon} label={it.label} on={it.id === active} onClick={() => pick(it.id)} chevron />)}
            </div>
          ))}

          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, padding: '16px var(--fd-gutter, 16px) 8px', marginTop: 12, borderTop: '2px solid var(--fd-rule)' }}>
            {onSchwabReconnect && (
              <button onClick={() => { onClose(false); onSchwabReconnect() }} className="fd-press" style={{
                minHeight: 44, padding: '0 14px', border: '1px solid var(--fd-alert)', background: 'transparent', color: 'var(--fd-alert)',
                ...mono, cursor: 'pointer', textAlign: 'left',
              }}>{schwabLabel ?? 'Reconnect Schwab'}</button>
            )}
            <span style={{ ...mono, fontSize: 11, color: 'var(--fd-muted)', lineHeight: 1.5 }}>
              {schwabLive !== undefined && !onSchwabReconnect ? <>Schwab {schwabLive ? 'live' : 'config'} · </> : null}{clock}
              {updatedTitle ? <><br />{updatedTitle}</> : null}
            </span>
          </div>
        </div>
      </div>
    </>
  )
}

function SheetRow({ icon: Icon, label, on, onClick, chevron }: { icon: LucideIcon; label: string; on?: boolean; onClick: () => void; chevron?: boolean }) {
  return (
    <button onClick={onClick} aria-current={on ? 'page' : undefined} className={on ? undefined : 'fd-press'} style={{
      display: 'flex', alignItems: 'center', gap: 14, minHeight: 48, padding: '0 var(--fd-gutter, 16px)', border: 'none', textAlign: 'left', width: '100%',
      background: on ? 'var(--fd-ink)' : 'transparent', color: on ? 'var(--fd-page)' : 'var(--fd-ink)', fontSize: 16, fontWeight: on ? 500 : 400, cursor: 'pointer',
    }}>
      <Icon size={20} strokeWidth={1.6} aria-hidden style={{ flexShrink: 0, opacity: on ? 1 : 0.8 }} />
      <span style={{ flex: 1, minWidth: 0, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{label}</span>
      {chevron && <ChevronRight size={18} strokeWidth={1.6} aria-hidden style={{ flexShrink: 0, opacity: 0.5 }} />}
    </button>
  )
}

/** Phone frame: fills the visual viewport; content scroller above the bottom bar. */
export function PhoneFrame({ children, bar, overlay }: { children: ReactNode; bar: ReactNode; overlay?: ReactNode }) {
  useScrollHints()
  return (
    <div className="fd-phone-root" style={{ display: 'flex', flexDirection: 'column' }}>
      {children}
      {bar}
      {overlay}
    </div>
  )
}
