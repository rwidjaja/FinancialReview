/**
 * SchwabReauthModal — paste-back Schwab re-login (the server is headless).
 *   1. "Get Schwab login link" asks the server for a login URL.
 *   2. The user opens it, signs in, and is redirected to https://127.0.0.1:8182/?code=…
 *      (that page fails to load — expected). They copy the full URL from the address
 *      bar and paste it here; the server exchanges it for a token.
 * The pasted URL contains a one-time auth code: it is never logged.
 */

import { useState } from 'react'
import { mono } from './primitives'
import type { SchwabAuthStatus } from '../../types/dashboard'

interface Props {
  status: SchwabAuthStatus
  /** Ask the server for a (fresh) login link. */
  onReconnect: () => Promise<SchwabAuthStatus>
  /** Submit the pasted redirect URL; the resolved status carries `error` on failure. */
  onComplete: (receivedUrl: string) => Promise<SchwabAuthStatus>
  /** Hide for now — the header keeps a Schwab button. */
  onLater: () => void
  /** Called once the new token has been accepted. */
  onConnected: () => void
}

export function SchwabReauthModal({ status, onReconnect, onComplete, onLater, onConnected }: Props) {
  const [pasted, setPasted] = useState('')
  const [busy, setBusy] = useState(false)
  const [localError, setLocalError] = useState<string | null>(null)

  const expired = status.needs_auth
  const authUrl = status.auth_url
  const error = localError ?? status.error

  const getLink = async () => {
    setBusy(true); setLocalError(null)
    try { await onReconnect() } catch { setLocalError('Could not reach the server. Try again.') }
    finally { setBusy(false) }
  }

  const connect = async () => {
    const value = pasted.trim()
    if (!value.includes('code=')) {
      setLocalError('That does not look like the redirected URL — it should contain "code=".')
      return
    }
    setBusy(true); setLocalError(null)
    try {
      const res = await onComplete(value)
      if (!res.needs_auth && !res.in_progress && !res.error) { setPasted(''); onConnected(); return }
    } catch { setLocalError('Could not reach the server. Try again.') }
    setBusy(false)
  }

  const newLink = async () => { setPasted(''); await getLink() }

  return (
    <div role="dialog" aria-modal="true" aria-labelledby="schwab-reauth-title" style={{
      position: 'fixed', inset: 0, zIndex: 9999, background: 'rgba(0,0,0,0.45)',
      display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 16,
    }}>
      <div style={{
        display: 'grid', gridTemplateColumns: '8px 1fr', background: 'var(--fd-card)', maxWidth: 520, width: '100%',
        maxHeight: '100%', overflowY: 'auto',
      }}>
        <div style={{ background: expired ? 'var(--fd-alert)' : 'var(--fd-hairline)' }} />
        <div style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 14, minWidth: 0 }}>
          <span id="schwab-reauth-title" style={{ ...mono, color: 'var(--fd-ink)' }}>
            {expired ? 'Schwab session expired' : 'Renew Schwab login'}
          </span>

          {!authUrl ? (
            <span style={{ fontSize: 14, lineHeight: 1.5, color: 'var(--fd-muted)' }}>
              {expired
                ? 'Schwab needs you to sign in again. Until then the dashboard shows the last cached positions with yfinance prices.'
                : 'Renew the Schwab login before it expires so live positions keep flowing.'}
              {' '}You will sign in on Schwab, then paste the address you land on back here.
            </span>
          ) : (
            <>
              <a href={authUrl} target="_blank" rel="noopener noreferrer" style={{
                ...btn(true), display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                textDecoration: 'none', boxSizing: 'border-box',
              }}>Open Schwab login ↗</a>
              <ol style={{ margin: 0, paddingLeft: 20, fontSize: 13, lineHeight: 1.5, color: 'var(--fd-muted)' }}>
                <li>Sign in and approve on Schwab.</li>
                <li>You will land on a page that fails to load (127.0.0.1) — that is expected.</li>
                <li>Copy the full URL from the address bar and paste it below, promptly (the code expires within minutes).</li>
              </ol>
              <textarea
                value={pasted}
                onChange={e => { setPasted(e.target.value); setLocalError(null) }}
                placeholder="https://127.0.0.1:8182/?code=…"
                rows={3}
                autoCapitalize="off" autoCorrect="off" autoComplete="off" spellCheck={false}
                aria-label="Redirected URL"
                style={{
                  width: '100%', boxSizing: 'border-box', resize: 'vertical', padding: 8, ...mono,
                  textTransform: 'none', fontSize: 16, wordBreak: 'break-all',
                  border: '1px solid var(--fd-hairline)', background: 'transparent', color: 'var(--fd-ink)',
                }}
              />
            </>
          )}

          {error && <span style={{ fontSize: 13, color: 'var(--fd-alert)', wordBreak: 'break-word' }}>{error}</span>}

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, justifyContent: 'flex-end', marginTop: 6 }}>
            <button className="fd-ghost" onClick={onLater} style={btn(false)}>{authUrl ? 'Hide' : 'Later'}</button>
            {authUrl ? (
              <>
                <button className="fd-ghost" onClick={() => void newLink()} disabled={busy} style={btn(false, busy)}>New link</button>
                <button onClick={() => void connect()} disabled={busy || !pasted.trim()} style={btn(true, busy || !pasted.trim())}>
                  {busy ? 'Connecting…' : 'Connect'}
                </button>
              </>
            ) : (
              <button onClick={() => void getLink()} disabled={busy} style={btn(true, busy)}>
                {busy ? 'Requesting…' : 'Get Schwab login link'}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

function btn(primary: boolean, disabled = false): React.CSSProperties {
  return {
    height: 34, padding: '0 16px', ...mono, cursor: disabled ? 'wait' : 'pointer',
    border: '1px solid ' + (primary ? 'var(--fd-ink)' : 'var(--fd-hairline)'),
    background: primary ? 'var(--fd-ink)' : 'transparent',
    color: primary ? 'var(--fd-page)' : 'var(--fd-ink)',
    opacity: disabled ? 0.7 : 1,
  }
}
