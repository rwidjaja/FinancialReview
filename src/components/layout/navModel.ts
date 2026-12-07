/**
 * Navigation model shared by the touch layouts (iPad sidebar now; the phone
 * bottom bar later). The desktop header keeps its flat numbered strip.
 *
 * Groups follow the questions a retiree asks, not the analyst's taxonomy:
 *   Today      — what's happening with my money right now
 *   Portfolio  — what I hold and how it's doing
 *   Plan       — cash, tax and the years ahead
 *   Assistant  — AI briefing / chat
 *   (Settings is pinned at the foot of the sidebar)
 *
 * `phone` marks the suggested bottom-bar destination for each tab, so the
 * phone layout (Today · Portfolio · Cash flow · AI · More) can reuse this
 * without re-deciding where every tab lives.
 */
import type { LucideIcon } from 'lucide-react'
import {
  LayoutDashboard, Route, History, ChartPie, ShieldAlert, TrendingUp, Telescope, FlaskConical,
  Wallet, Receipt, ChartLine, ArrowDownToLine, Dices, Sparkles, Settings,
} from 'lucide-react'
import { TABS, type TabId } from './AppHeader'

export interface NavItem { id: TabId; label: string; icon: LucideIcon; phone: 'today' | 'portfolio' | 'cashflow' | 'ai' | 'more' }
export interface NavGroup { id: string; label: string; items: NavItem[] }

const label = (id: TabId) => TABS.find(t => t.id === id)?.label ?? id
const item = (id: TabId, icon: LucideIcon, phone: NavItem['phone']): NavItem => ({ id, label: label(id), icon, phone })

export const NAV_GROUPS: NavGroup[] = [
  { id: 'today', label: 'Today', items: [
    item('overview', LayoutDashboard, 'today'),
    item('roadmap', Route, 'today'),
    item('balance_history', History, 'more'),
  ] },
  { id: 'portfolio', label: 'Portfolio', items: [
    item('portfolio', ChartPie, 'portfolio'),
    item('risk', ShieldAlert, 'portfolio'),
    item('returns', TrendingUp, 'portfolio'),
    item('research', Telescope, 'more'),
    item('trade_sim', FlaskConical, 'more'),
  ] },
  { id: 'plan', label: 'Plan', items: [
    item('cashflow', Wallet, 'cashflow'),
    item('tax', Receipt, 'more'),
    item('forecast', ChartLine, 'more'),
    item('drawdown', ArrowDownToLine, 'more'),
    item('simulate', Dices, 'more'),
  ] },
  { id: 'assistant', label: 'Assistant', items: [
    item('ai', Sparkles, 'ai'),
  ] },
]

export const SETTINGS_ITEM: NavItem = item('settings', Settings, 'more')

export const ALL_NAV_ITEMS: NavItem[] = [...NAV_GROUPS.flatMap(g => g.items), SETTINGS_ITEM]

export const navItemFor = (id: TabId): NavItem => ALL_NAV_ITEMS.find(i => i.id === id) ?? SETTINGS_ITEM
export const navGroupFor = (id: TabId): NavGroup | undefined => NAV_GROUPS.find(g => g.items.some(i => i.id === id))
