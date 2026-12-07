/**
 * Settings → Notifications: Web Push opt-in for this device + server-side
 * trigger preferences (server/push_notify.py, /api/push/*).
 *
 * iOS/iPadOS only exposes Web Push to a PWA opened from the Home Screen, and
 * permission must be requested from a tap — so the Enable button calls
 * Notification.requestPermission() first, before any other await.
 */
import { useCallback, useEffect, useState } from 'react'
import { PanelHeader } from './PanelHeader'

interface PushPrefs {
  price_alerts: boolean
  signals: boolean
  signal_min_severity: 'crit' | 'warn'
  daily_summary: boolean
  daily_summary_time: string
  quiet_enabled: boolean
  quiet_start: string
  quiet_end: string
}

type Status = 'checking' | 'unsupported' | 'needs-install' | 'denied' | 'off' | 'enabled'

const MUTED = 'var(--fd-muted)'
const mono: React.CSSProperties = { fontFamily: 'var(--font-mono)', fontSize: 12, letterSpacing: '0.03em', textTransform: 'uppercase' }
const btn: React.CSSProperties = { ...mono, height: 40, padding: '0 20px', cursor: 'pointer' }
const primaryBtn: React.CSSProperties = { ...btn, background: 'var(--as-cobalt)', color: 'var(--as-warm-white)', border: 'none' }
const ghostBtn: React.CSSProperties = { ...btn, background: 'transparent', color: 'var(--fd-ink)', border: '1px solid var(--fd-hairline)' }
const timeInput: React.CSSProperties = { padding: '6px 8px', background: 'var(--panel)', border: '1px solid var(--fd-hairline)',
  color: 'var(--text)', fontSize: 14, fontFamily: 'var(--font-mono)', borderRadius: 0, outline: 'none' }

const isIOS = () =>
  /iPad|iPhone|iPod/.test(navigator.userAgent) ||
  (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)   // iPadOS reports as Mac

const isStandalone = () =>
  window.matchMedia?.('(display-mode: standalone)').matches ||
  (navigator as Navigator & { standalone?: boolean }).standalone === true

const pushSupported = () =>
  window.isSecureContext && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window

function b64urlToBytes(s: string): Uint8Array<ArrayBuffer> {
  const pad = '='.repeat((4 - (s.length % 4)) % 4)
  const raw = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'))
  const out = new Uint8Array(new ArrayBuffer(raw.length))
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i)
  return out
}

/** The app's SW registration, or null if none (e.g. `vite dev`, where the PWA SW is not built). */
async function getRegistration(): Promise<ServiceWorkerRegistration | null> {
  const reg = await navigator.serviceWorker.getRegistration()
  if (!reg) return null
  return Promise.race([
    navigator.serviceWorker.ready,
    new Promise<ServiceWorkerRegistration>((_, rej) => setTimeout(() => rej(new Error('Service worker not active yet — reload and retry')), 8000)),
  ])
}

async function postJSON(url: string, body: unknown) {
  const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const j = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(j.error || `HTTP ${res.status}`)
  return j
}

function Toggle({ label, hint, checked, disabled, onChange }: {
  label: string; hint?: string; checked: boolean; disabled?: boolean; onChange: (v: boolean) => void
}) {
  return (
    <label style={{ display: 'flex', gap: 12, alignItems: 'flex-start', padding: '12px 0', borderBottom: '1px solid var(--fd-hairline)',
      cursor: disabled ? 'not-allowed' : 'pointer', opacity: disabled ? 0.5 : 1, minHeight: 44 }}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={e => onChange(e.target.checked)}
        style={{ width: 18, height: 18, marginTop: 2, accentColor: 'var(--as-cobalt)' }} />
      <span style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
        <span style={{ fontSize: 14 }}>{label}</span>
        {hint && <span style={{ fontSize: 12, color: MUTED }}>{hint}</span>}
      </span>
    </label>
  )
}

export function NotificationsPanel() {
  const [status, setStatus] = useState<Status>('checking')
  const [publicKey, setPublicKey] = useState<string>('')
  const [serverAvailable, setServerAvailable] = useState(true)
  const [prefs, setPrefs] = useState<PushPrefs | null>(null)
  const [devices, setDevices] = useState<number>(0)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)

  const refresh = useCallback(async () => {
    try {
      const r = await fetch('/api/push/prefs')
      if (r.ok) {
        const j = await r.json()
        setPrefs(j.prefs); setDevices(j.subscriptions ?? 0); setServerAvailable(!!j.available)
      }
    } catch { /* offline — leave as is */ }

    if (isIOS() && !isStandalone()) { setStatus('needs-install'); return }
    if (!pushSupported()) { setStatus('unsupported'); return }
    if (Notification.permission === 'denied') { setStatus('denied'); return }
    try {
      const k = await fetch('/api/push/public-key')
      if (k.ok) setPublicKey((await k.json()).public_key)
      const reg = await navigator.serviceWorker.getRegistration()
      const sub = reg ? await reg.pushManager.getSubscription() : null
      if (sub && Notification.permission === 'granted') {
        // Re-sync: harmless upsert, and restores the row if the server DB was reset.
        postJSON('/api/push/subscribe', sub.toJSON()).catch(() => {})
        setStatus('enabled')
      } else {
        setStatus('off')
      }
    } catch {
      setStatus('off')
    }
  }, [])

  // Deferred a microtask so no setState runs synchronously in the effect body.
  useEffect(() => { void Promise.resolve().then(refresh) }, [refresh])

  const enable = async () => {
    setMsg(null)
    // Must be the first await inside the tap handler (iOS user-gesture rule).
    const perm = await Notification.requestPermission()
    if (perm !== 'granted') {
      setStatus(perm === 'denied' ? 'denied' : 'off')
      setMsg({ ok: false, text: 'Permission was not granted.' })
      return
    }
    setBusy(true)
    try {
      let key = publicKey
      if (!key) {
        const k = await fetch('/api/push/public-key')
        const j = await k.json()
        if (!k.ok) throw new Error(j.error || `HTTP ${k.status}`)
        key = j.public_key
        setPublicKey(key)
      }
      const reg = await getRegistration()
      if (!reg) throw new Error('No service worker — notifications need the installed/production app')
      let sub = await reg.pushManager.getSubscription()
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64urlToBytes(key) })
      const j = await postJSON('/api/push/subscribe', sub.toJSON())
      setDevices(j.count ?? devices)
      setStatus('enabled')
      setMsg({ ok: true, text: 'Notifications enabled on this device.' })
    } catch (e: unknown) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally { setBusy(false) }
  }

  const disable = async () => {
    setBusy(true); setMsg(null)
    try {
      const reg = await navigator.serviceWorker.getRegistration()
      const sub = reg ? await reg.pushManager.getSubscription() : null
      if (sub) {
        await postJSON('/api/push/unsubscribe', { endpoint: sub.endpoint }).catch(() => {})
        await sub.unsubscribe()
      }
      setStatus('off')
      setMsg({ ok: true, text: 'Notifications turned off for this device.' })
      void refresh()
    } catch (e: unknown) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally { setBusy(false) }
  }

  const sendTest = async () => {
    setBusy(true); setMsg(null)
    try {
      const j = await postJSON('/api/push/test', {})
      const removed = j.removed ? ` · ${j.removed} expired device(s) removed` : ''
      setMsg({ ok: j.sent > 0, text: `Test sent to ${j.sent} of ${j.sent + j.failed} device(s)${removed}.` })
      void refresh()
    } catch (e: unknown) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) })
    } finally { setBusy(false) }
  }

  const savePrefs = async (patch: Partial<PushPrefs>) => {
    if (!prefs) return
    const prev = prefs
    setPrefs({ ...prefs, ...patch })
    try {
      const j = await postJSON('/api/push/prefs', patch)
      setPrefs(j.prefs)
    } catch (e: unknown) {
      setPrefs(prev)
      setMsg({ ok: false, text: `Could not save: ${e instanceof Error ? e.message : String(e)}` })
    }
  }

  const statusText: Record<Status, string> = {
    'checking': 'Checking…',
    'unsupported': 'Not supported in this browser',
    'needs-install': 'Add to Home Screen first',
    'denied': 'Blocked in browser settings',
    'off': 'Off on this device',
    'enabled': 'On for this device',
  }
  const statusColor = status === 'enabled' ? 'var(--fd-positive, var(--green))'
    : status === 'denied' || status === 'unsupported' ? 'var(--fd-negative, var(--red))' : MUTED

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <PanelHeader>This device</PanelHeader>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 16 }}>
        <span style={{ ...mono, color: statusColor }}>● {statusText[status]}</span>
        <span style={{ ...mono, color: MUTED }}>{devices} device{devices === 1 ? '' : 's'} subscribed</span>
      </div>

      {status === 'needs-install' && (
        <div style={{ fontSize: 14, lineHeight: 1.5, padding: '12px 16px', border: '1px solid var(--fd-hairline)', background: 'var(--fd-card)' }}>
          On iPhone and iPad, notifications only work from the installed app. In Safari tap the
          Share button, choose <b>Add to Home Screen</b>, then open FinancialReview from the Home Screen
          icon and come back to Settings → Notifications.
        </div>
      )}
      {status === 'denied' && (
        <div style={{ fontSize: 14, lineHeight: 1.5, color: MUTED }}>
          Notifications are blocked for this site. Allow them in the browser or system settings
          (iOS: Settings → Notifications → FinancialReview), then reload.
        </div>
      )}
      {status === 'unsupported' && (
        <div style={{ fontSize: 14, lineHeight: 1.5, color: MUTED }}>
          This browser does not support Web Push{window.isSecureContext ? '' : ' (the page must be served over HTTPS)'}.
        </div>
      )}
      {!serverAvailable && (
        <div style={{ fontSize: 14, color: 'var(--fd-negative, var(--red))' }}>
          The server is missing <code>pywebpush</code> — run <code>pip install -r server/requirements.txt</code> and restart it.
        </div>
      )}

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, marginTop: 8 }}>
        {(status === 'off' || status === 'checking') && (
          <button className="fd-primary" style={primaryBtn} disabled={busy || status === 'checking' || !serverAvailable} onClick={enable}>
            {busy ? 'Enabling…' : 'Enable notifications'}
          </button>
        )}
        {status === 'enabled' && (
          <>
            <button className="fd-primary" style={primaryBtn} disabled={busy} onClick={sendTest}>
              {busy ? 'Sending…' : 'Send test'}
            </button>
            <button className="fd-ghost" style={ghostBtn} disabled={busy} onClick={disable}>Turn off on this device</button>
          </>
        )}
        {status !== 'enabled' && devices > 0 && (
          <button className="fd-ghost" style={ghostBtn} disabled={busy || !serverAvailable} onClick={sendTest}>
            Send test to other devices
          </button>
        )}
      </div>
      {msg && (
        <div style={{ fontSize: 14, color: msg.ok ? 'inherit' : 'var(--fd-negative, var(--red))' }}>
          <span style={{ fontFamily: 'var(--font-mono)' }}>{msg.ok ? '✓' : '✗'}</span> {msg.text}
        </div>
      )}

      <PanelHeader>What to send (all devices)</PanelHeader>
      {!prefs ? (
        <div style={{ ...mono, color: MUTED }}>Loading preferences…</div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column' }}>
          <Toggle label="Price alerts" hint="When one of your price alerts triggers."
            checked={prefs.price_alerts} onChange={v => savePrefs({ price_alerts: v })} />
          <Toggle label="New portfolio signals" hint="New high-severity findings (concentration, drawdown, …). Each finding notifies at most once a day."
            checked={prefs.signals} onChange={v => savePrefs({ signals: v })} />
          <label style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '12px 0 12px 30px', borderBottom: '1px solid var(--fd-hairline)',
            opacity: prefs.signals ? 1 : 0.5 }}>
            <span style={{ fontSize: 14 }}>Severity</span>
            <select value={prefs.signal_min_severity} disabled={!prefs.signals}
              onChange={e => savePrefs({ signal_min_severity: e.target.value as PushPrefs['signal_min_severity'] })}
              style={{ ...timeInput, cursor: 'pointer' }}>
              <option value="crit">Critical only</option>
              <option value="warn">Critical + warnings</option>
            </select>
          </label>
          <Toggle label="Daily summary" hint="One short digest per trading day (signal and alert counts only)."
            checked={prefs.daily_summary} onChange={v => savePrefs({ daily_summary: v })} />
          <label style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '12px 0 12px 30px', borderBottom: '1px solid var(--fd-hairline)',
            opacity: prefs.daily_summary ? 1 : 0.5 }}>
            <span style={{ fontSize: 14 }}>Send at</span>
            <input type="time" value={prefs.daily_summary_time} disabled={!prefs.daily_summary}
              onChange={e => e.target.value && savePrefs({ daily_summary_time: e.target.value })} style={timeInput} />
          </label>
          <Toggle label="Quiet hours" hint="Suppress all notifications in this window (server's local time)."
            checked={prefs.quiet_enabled} onChange={v => savePrefs({ quiet_enabled: v })} />
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 12, padding: '12px 0 12px 30px',
            borderBottom: '1px solid var(--fd-hairline)', opacity: prefs.quiet_enabled ? 1 : 0.5 }}>
            <span style={{ fontSize: 14 }}>From</span>
            <input type="time" aria-label="Quiet hours start" value={prefs.quiet_start} disabled={!prefs.quiet_enabled}
              onChange={e => e.target.value && savePrefs({ quiet_start: e.target.value })} style={timeInput} />
            <span style={{ fontSize: 14 }}>to</span>
            <input type="time" aria-label="Quiet hours end" value={prefs.quiet_end} disabled={!prefs.quiet_enabled}
              onChange={e => e.target.value && savePrefs({ quiet_end: e.target.value })} style={timeInput} />
          </div>
          <div style={{ fontSize: 12, color: MUTED, marginTop: 12, lineHeight: 1.5 }}>
            Notifications show only a category and ticker (e.g. “Concentration alert: SMH”), never balances or
            dollar amounts. They are end-to-end encrypted to your device but pass through Apple’s or Google’s push service.
          </div>
        </div>
      )}
    </div>
  )
}
