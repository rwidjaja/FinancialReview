"""
push_notify.py — Web Push notifications for the installed PWA.

Delivers short alerts to subscribed devices (iPad / Android / desktop
browsers) even when the app is closed.

Design rules
────────────
* Never block the data refresh. Every entry point used from the refresh path
  (notify_price_alert, notify_signals) only enqueues a job; prefs lookups,
  dedupe, encryption and HTTP all happen on one background daemon thread, and
  every HTTP call to a push service has a timeout.
* Minimal payloads. Web Push payloads are end-to-end encrypted to the device
  (RFC 8291, done by pywebpush) but still transit Apple / Google / Mozilla
  push servers, so notifications carry only a category + ticker, never
  dollar amounts or balances ("Concentration alert: SMH").
* Dedupe. A signal finding (kind, symbol) notifies at most once per local day;
  a price alert notifies once per trigger; the daily summary once per day.
* Quiet hours (default 22:00–07:00 server-local time) suppress pushes.
* Dead subscriptions (push service answers 404/410) are deleted.

Storage: subscriptions, dedupe ledger and prefs live in dashboard.db
(db_manager push_* helpers). The VAPID keypair is generated on first use and
stored in server/vapid_keys.json (gitignored; override with PUSH_VAPID_PATH).
"""

from __future__ import annotations

import base64
import json
import os
import queue
import threading
import time
from datetime import datetime, time as dtime, timedelta
from typing import Any, Callable, Optional

import db_manager as _db

_DIR = os.path.dirname(os.path.abspath(__file__))
_VAPID_PATH = os.environ.get("PUSH_VAPID_PATH") or os.path.join(_DIR, "vapid_keys.json")
# Apple's push service rejects VAPID JWTs whose `sub` is not a mailto:/https:
# URL. Editable in vapid_keys.json ("subject").
_DEFAULT_SUBJECT = "mailto:financialreview-push@example.com"

# Push services cap the encrypted record at 4 KB; keep well under that.
MAX_PAYLOAD_BYTES = 1024
_TITLE_MAX = 60
_BODY_MAX = 140
_SEND_TIMEOUT = 10          # seconds per push-service HTTP request
_MAX_SIGNAL_PUSHES = 3      # individual pushes per batch; more are summarised

DEFAULT_PREFS: dict = {
    "price_alerts":        True,     # newly triggered price alerts
    "signals":             True,     # new high-severity signal findings
    "signal_min_severity": "crit",   # "crit" (default) or "warn"
    "daily_summary":       False,    # once-a-day digest (off by default)
    "daily_summary_time":  "16:30",  # server-local HH:MM
    "quiet_enabled":       True,
    "quiet_start":         "22:00",  # server-local HH:MM
    "quiet_end":           "07:00",
}

_SIGNAL_LABELS = {
    "concentration_top1":       "Concentration",
    "concentration_top3":       "Concentration",
    "vol_budget_breach":        "Volatility budget",
    "tax_bracket_pressure":     "Tax bracket",
    "spending_pace_drift":      "Spending pace",
    "income_coverage_gap":      "Income coverage",
    "outsized_mover":           "Outsized move",
    "drawdown_breach":          "Drawdown",
    "income_reversal":          "Income reversal",
    "nav_discount_widening":    "NAV discount",
    "headline_sentiment_drift": "Headline sentiment",
}

# Detector `tab` values → App tab ids (see src/components/layout/AppHeader.tsx).
_TAB_MAP = {"cash_flow": "cashflow"}
_KNOWN_TABS = {
    "overview", "roadmap", "portfolio", "risk", "returns", "tax", "cashflow",
    "forecast", "drawdown", "simulate", "research", "trade_sim", "ai",
    "balance_history", "settings",
}

_SEV_RANK = {"info": 0, "warn": 1, "crit": 2}


# ── Availability ─────────────────────────────────────────────────────────────

def available() -> bool:
    try:
        import pywebpush  # noqa: F401
        return True
    except Exception:
        return False


# ── VAPID keys ───────────────────────────────────────────────────────────────

_vapid_lock = threading.Lock()
_vapid_cache: Optional[dict] = None


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


_SMTP_PATH = os.path.join(_DIR, "smtp-credentials.json")


def _smtp_subject() -> Optional[str]:
    """mailto: contact for the VAPID `sub` claim, from the email-briefing
    config (to_email, else smtp_user). None if unavailable."""
    try:
        with open(_SMTP_PATH) as f:
            cfg = json.load(f)
        for key in ("to_email", "smtp_user"):
            addr = (cfg.get(key) or "").strip()
            if "@" in addr and " " not in addr:
                return "mailto:" + addr
    except Exception:
        pass
    return None


def load_vapid(path: Optional[str] = None) -> dict:
    """Return {private_key_pem, public_key, subject}; generate + persist on first run."""
    global _vapid_cache
    path = path or _VAPID_PATH
    with _vapid_lock:
        if _vapid_cache is not None and _vapid_cache.get("_path") == path:
            return _vapid_cache
        data = None
        if os.path.exists(path):
            with open(path) as f:
                data = json.load(f)
        if not data or not data.get("private_key_pem") or not data.get("public_key"):
            from py_vapid import Vapid02
            from cryptography.hazmat.primitives import serialization
            v = Vapid02()
            v.generate_keys()
            pub = v.public_key.public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint)
            data = {
                "private_key_pem": v.private_pem().decode(),
                "public_key": _b64url(pub),
                "subject": (data or {}).get("subject") or _DEFAULT_SUBJECT,
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            tmp = path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, path)
            print(f"[push] generated VAPID keypair → {path}")
        if not data.get("subject") or data["subject"] == _DEFAULT_SUBJECT:
            data["subject"] = _smtp_subject() or _DEFAULT_SUBJECT
        data["_path"] = path
        _vapid_cache = data
        return data


def public_key() -> str:
    return load_vapid()["public_key"]


def vapid_signer():
    """py_vapid instance for pywebpush (it can't parse a PEM *string* itself)."""
    data = load_vapid()
    if data.get("_signer") is None:
        from py_vapid import Vapid02
        data["_signer"] = Vapid02.from_pem(data["private_key_pem"].encode())
    return data["_signer"]


# ── Prefs ────────────────────────────────────────────────────────────────────

def _valid_hhmm(v: Any) -> bool:
    try:
        h, m = str(v).split(":")
        return 0 <= int(h) <= 23 and 0 <= int(m) <= 59 and len(m) == 2
    except Exception:
        return False


def get_prefs() -> dict:
    stored = _db.push_state_get("prefs") or {}
    return {**DEFAULT_PREFS, **{k: v for k, v in stored.items() if k in DEFAULT_PREFS}}


def set_prefs(patch: dict) -> dict:
    """Validate + merge a partial prefs dict. Raises ValueError on bad input."""
    if not isinstance(patch, dict):
        raise ValueError("prefs must be an object")
    cur = get_prefs()
    for k, v in patch.items():
        if k not in DEFAULT_PREFS:
            continue  # ignore unknown keys
        default = DEFAULT_PREFS[k]
        if isinstance(default, bool):
            if not isinstance(v, bool):
                raise ValueError(f"{k} must be true/false")
        elif k == "signal_min_severity":
            if v not in ("crit", "warn"):
                raise ValueError("signal_min_severity must be 'crit' or 'warn'")
        elif not _valid_hhmm(v):
            raise ValueError(f"{k} must be HH:MM")
        cur[k] = v
    _db.push_state_set("prefs", cur)
    return cur


def _parse_hhmm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


def in_quiet_hours(now: datetime, prefs: dict) -> bool:
    """True if `now` (naive local) falls in [quiet_start, quiet_end). Wraps midnight."""
    if not prefs.get("quiet_enabled"):
        return False
    try:
        start, end = _parse_hhmm(prefs["quiet_start"]), _parse_hhmm(prefs["quiet_end"])
    except Exception:
        return False
    t = now.time().replace(second=0, microsecond=0)
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


# ── Payloads ─────────────────────────────────────────────────────────────────

def _clip(s: str, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def build_payload(title: str, body: str, url: str = "/", tag: str = "") -> str:
    """Compact JSON payload for the service worker; always ≤ MAX_PAYLOAD_BYTES."""
    if not isinstance(url, str) or not url.startswith("/") or url.startswith("//"):
        url = "/"   # same-origin relative paths only
    obj = {"title": _clip(title, _TITLE_MAX), "body": _clip(body, _BODY_MAX),
           "url": url[:200], "tag": _clip(tag, 80), "ts": int(time.time())}
    out = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    while len(out.encode()) > MAX_PAYLOAD_BYTES and obj["body"]:
        obj["body"] = obj["body"][: max(0, len(obj["body"]) - 20)]
        out = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    return out


def _tab_url(tab: Optional[str]) -> str:
    t = _TAB_MAP.get(tab or "", tab or "")
    return f"/?tab={t}" if t in _KNOWN_TABS else "/"


def signal_payload(sig: dict) -> str:
    kind = sig.get("kind", "") or ""
    label = _SIGNAL_LABELS.get(kind) or kind.replace("_", " ").capitalize() or "Signal"
    sym = sig.get("symbol")
    sev = "critical" if sig.get("severity") == "crit" else "warning"
    title = f"{label} alert: {sym}" if sym else f"{label} alert"
    body = f"New {sev} finding. Tap to review."
    return build_payload(title, body, _tab_url(sig.get("tab")), tag=f"sig:{kind}:{sym or ''}")


def price_alert_payload(alert: dict) -> str:
    sym = str(alert.get("symbol") or "").upper()
    direction = "above" if alert.get("direction") == "above" else "below"
    kind = "price" if alert.get("mode", "price") == "price" else "% change"
    return build_payload(
        f"Price alert: {sym}",
        f"Moved {direction} your {kind} alert level.",
        f"/?research={sym}" if sym.replace(".", "").replace("-", "").isalnum() else "/",
        tag=f"alert:{alert.get('id', '')}",
    )


# ── Sending ──────────────────────────────────────────────────────────────────

def send_to_all(payload: str, ttl: int = 6 * 3600, urgency: str = "normal") -> dict:
    """Send one payload to every subscription. Synchronous; each call times out.

    Returns {"sent", "failed", "removed", "results": [{endpoint_host, status, ok}]}.
    """
    from urllib.parse import urlparse
    from pywebpush import webpush, WebPushException

    vapid = load_vapid()
    subs = _db.push_subs_get_all()
    out = {"sent": 0, "failed": 0, "removed": 0, "results": []}
    for s in subs:
        host = urlparse(s["endpoint"]).netloc
        status: Optional[int] = None
        try:
            resp = webpush(
                subscription_info={"endpoint": s["endpoint"],
                                   "keys": {"p256dh": s["p256dh"], "auth": s["auth"]}},
                data=payload,
                vapid_private_key=vapid_signer(),
                # Fresh dict per call: pywebpush writes `aud`/`exp` into it, and
                # `aud` differs per push service (Apple vs FCM vs Mozilla).
                vapid_claims={"sub": vapid["subject"]},
                timeout=_SEND_TIMEOUT,
                ttl=ttl,
                headers={"Urgency": urgency},
            )
            status = getattr(resp, "status_code", None)
            _db.push_sub_mark(s["endpoint"], True)
            out["sent"] += 1
            out["results"].append({"endpoint_host": host, "status": status, "ok": True})
        except WebPushException as e:
            resp = getattr(e, "response", None)
            status = getattr(resp, "status_code", None)
            if status in (404, 410):
                _db.push_sub_delete(s["endpoint"])
                out["removed"] += 1
                print(f"[push] removed expired subscription ({host}, HTTP {status})")
            else:
                _db.push_sub_mark(s["endpoint"], False, f"HTTP {status}: {e}")
                print(f"[push] send failed ({host}, HTTP {status}): {e}")
            out["failed"] += 1
            out["results"].append({"endpoint_host": host, "status": status, "ok": False})
        except Exception as e:  # network error / timeout
            _db.push_sub_mark(s["endpoint"], False, str(e))
            print(f"[push] send error ({host}): {e}")
            out["failed"] += 1
            out["results"].append({"endpoint_host": host, "status": None, "ok": False,
                                   "error": type(e).__name__})
    return out


# ── Background dispatcher ────────────────────────────────────────────────────

_jobs: "queue.Queue[Callable[[], None]]" = queue.Queue(maxsize=200)
_worker_lock = threading.Lock()
_worker: Optional[threading.Thread] = None


def _worker_loop() -> None:
    while True:
        job = _jobs.get()
        try:
            job()
        except Exception as e:
            print(f"[push] job error: {e}")
        finally:
            _jobs.task_done()


def _enqueue(job: Callable[[], None]) -> None:
    """Hand a job to the push thread. Never blocks; drops if the queue is full."""
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_worker_loop, daemon=True, name="push-sender")
            _worker.start()
    try:
        _jobs.put_nowait(job)
    except queue.Full:
        print("[push] queue full — dropping notification")


def _now() -> datetime:
    return datetime.now()


def _should_send(prefs: dict, now: datetime) -> bool:
    return available() and not in_quiet_hours(now, prefs) and bool(_db.push_subs_get_all())


def _deliver(key: str, day: str, payload: str, urgency: str = "high") -> bool:
    """Claim the dedupe slot then send. Releases the claim if nothing was delivered."""
    if not _db.push_sent_claim(key, day):
        return False
    res = send_to_all(payload, urgency=urgency)
    if res["sent"] == 0:
        _db.push_sent_release(key, day)
        return False
    return True


def process_price_alert(alert: dict, now: Optional[datetime] = None) -> bool:
    now = now or _now()
    prefs = get_prefs()
    if not prefs["price_alerts"] or not _should_send(prefs, now):
        return False
    key = f"price_alert:{alert.get('id')}:{alert.get('triggered_at') or ''}"
    return _deliver(key, now.date().isoformat(), price_alert_payload(alert))


def process_signals(signals: list, now: Optional[datetime] = None) -> int:
    """Notify NEW findings at/above the severity threshold. Returns pushes sent."""
    now = now or _now()
    prefs = get_prefs()
    if not prefs["signals"] or not _should_send(prefs, now):
        return 0
    floor = _SEV_RANK.get(prefs["signal_min_severity"], 2)
    day = now.date().isoformat()
    fresh = []
    for s in signals or []:
        if _SEV_RANK.get(s.get("severity", "info"), 0) < floor:
            continue
        key = f"signal:{s.get('kind', '')}:{s.get('symbol') or ''}"
        if _db.push_sent_claim(key, day):
            fresh.append((key, s))
    if not fresh:
        return 0
    if len(fresh) <= _MAX_SIGNAL_PUSHES:
        payloads = [(k, signal_payload(s)) for k, s in fresh]
    else:
        n = len(fresh)
        payloads = [(None, build_payload(f"{n} new portfolio signals",
                                         "Tap to review in the dashboard.",
                                         "/?tab=overview", tag="sig:batch"))]
    sent = 0
    for key, p in payloads:
        if send_to_all(p, urgency="high")["sent"]:
            sent += 1
        elif key:   # nothing delivered — allow a retry on a later refresh
            _db.push_sent_release(key, day)
    if sent == 0 and payloads[0][0] is None:
        for k, _ in fresh:
            _db.push_sent_release(k, day)
    return sent


def notify_price_alert(alert: dict) -> None:
    """Called from price_alerts.check_alerts on a new trigger. Non-blocking."""
    a = dict(alert)
    _enqueue(lambda: process_price_alert(a))


def notify_signals(signals: list) -> None:
    """Called after run_all_detectors on each refresh. Non-blocking."""
    if not signals:
        return
    sigs = [dict(s) for s in signals]
    _enqueue(lambda: process_signals(sigs))


# ── Daily summary ────────────────────────────────────────────────────────────

def build_daily_summary(day: str) -> str:
    sigs = [s for s in _db.signals_get_latest() if (s.get("as_of") or "")[:10] == day]
    n_crit = sum(1 for s in sigs if s.get("severity") == "crit")
    n_warn = sum(1 for s in sigs if s.get("severity") == "warn")
    n_alert = sum(1 for a in _db.alerts_get_all()
                  if a.get("triggered") and (a.get("triggered_at") or "")[:10] == day)
    parts = []
    if n_crit:
        parts.append(f"{n_crit} critical")
    if n_warn:
        parts.append(f"{n_warn} warning")
    body = (", ".join(parts) + " signal" + ("s" if n_crit + n_warn != 1 else "")) if parts \
        else "No critical or warning signals"
    if n_alert:
        body += f" · {n_alert} price alert{'s' if n_alert != 1 else ''} triggered"
    return build_payload("Daily portfolio summary", body + ".", "/?tab=overview",
                         tag=f"summary:{day}")


def maybe_send_daily_summary(now: Optional[datetime] = None) -> bool:
    now = now or _now()
    prefs = get_prefs()
    if not prefs["daily_summary"] or not available():
        return False
    try:
        at = _parse_hhmm(prefs["daily_summary_time"])
    except Exception:
        return False
    target = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    # Fire within 2h after the target (covers a sleeping Mac); never later.
    if not (target <= now < target + timedelta(hours=2)):
        return False
    day = now.date().isoformat()
    try:
        import market_calendar
        if not market_calendar.is_trading_day(day):
            return False
    except Exception:
        pass
    if in_quiet_hours(now, prefs):
        _db.push_sent_claim("daily_summary", day)   # suppressed for today
        return False
    if not _db.push_subs_get_all():
        return False
    return _deliver("daily_summary", day, build_daily_summary(day), urgency="normal")


def check_schwab_login(now: Optional[datetime] = None) -> bool:
    """Push when the Schwab login is about to expire / has expired. Never raises.

    Deduped once per token (key = kind + token creation time), not per day. A
    push suppressed by prefs / quiet hours / no subscribers is never claimed, so
    it is retried on a later scheduler tick.
    """
    try:
        now = now or _now()
        import schwab_client
        st = schwab_client.auth_status()
        created = st.get("token_created_at")
        expires = st.get("token_expires_at")
        if st.get("needs_auth"):
            kind, title, body = "expired", "Schwab login expired", "Tap to reconnect Schwab."
        elif expires is not None and expires - time.time() <= 86400:
            kind, title, body = "expiring", "Schwab login expires soon", "Reconnect Schwab within 24 hours."
        else:
            return False
        prefs = get_prefs()
        if not _should_send(prefs, now):
            return False
        key = f"schwab_auth:{kind}:{int(created) if created else 0}"
        return _deliver(key, "token", build_payload(title, body, "/?schwab_reauth=1",
                                                    tag="schwab_auth"), urgency="high")
    except Exception as e:
        print(f"[push] schwab login check error: {type(e).__name__}")
        return False


_scheduler_started = False


def start_scheduler() -> None:
    """Start the once-a-minute daily-summary + ledger-prune thread (idempotent)."""
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True

    def _loop():
        last_prune = 0.0
        while True:
            try:
                maybe_send_daily_summary()
                check_schwab_login()
                if time.time() - last_prune > 86400:
                    _db.push_sent_prune()
                    last_prune = time.time()
            except Exception as e:
                print(f"[push] scheduler error: {e}")
            time.sleep(60)

    threading.Thread(target=_loop, daemon=True, name="push-scheduler").start()
