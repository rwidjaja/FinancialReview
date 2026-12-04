"""
drawdown_breach — flag when the portfolio has dropped significantly from its
recent high-water mark.

Compares today's total portfolio value against the highest recorded daily
CLOSE (balance_snapshots, label='close') in the lookback window. Only closes
are used -- not intraday session_high, and not synthetic reconstructions --
and glitched closes (far from the window median, e.g. a $0-priced day) are
ignored so one bad datapoint cannot fabricate or hide a drawdown.

Thresholds:
  ≥  5% from recent high : warn  (soft pullback — worth monitoring)
  ≥ 10% from recent high : crit  (correction territory)

Emits nothing when there is not enough recorded history. (An older fallback
reconstructed a "peak" from the weighted sum of per-symbol 6M max drawdowns;
that is not a portfolio high-water mark -- the peak moved with the current
value -- so it was removed.)
"""

from typing import Any, Dict, List

_WARN_PCT = 0.05   # 5% drawdown
_CRIT_PCT = 0.10   # 10% drawdown

_LOOKBACK_DAYS = 90        # calendar days of closes considered "recent"
_MIN_CLOSES    = 5         # need at least this many valid closes
_GLITCH_LOW    = 0.5       # ignore closes < 50% of the window median
_GLITCH_HIGH   = 1.5       # ignore closes > 150% of the window median


def _recent_peak(closes: List[float]) -> float | None:
    """Highest plausible close; None if too little data."""
    vals = sorted(v for v in closes if v and v > 0)
    if len(vals) < _MIN_CLOSES:
        return None
    median = vals[len(vals) // 2]
    ok = [v for v in vals if _GLITCH_LOW * median <= v <= _GLITCH_HIGH * median]
    return max(ok) if len(ok) >= _MIN_CLOSES else None


def detect(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    summary  = (data or {}).get("summary") or {}
    as_of    = ((data or {}).get("timestamp") or "")[:10]

    current_value = summary.get("total_value")
    try:
        current_v = float(current_value) if current_value is not None else None
    except (TypeError, ValueError):
        return []
    if not current_v or current_v <= 0:
        return []

    peak_v: float | None = None
    try:
        import db_manager as _dbm
        snaps = _dbm.balance_snapshots_get(days=_LOOKBACK_DAYS)
        peak_v = _recent_peak(
            [r["total_value"] for r in snaps if r.get("label") == "close"]
        )
    except Exception:
        pass

    if peak_v is None or peak_v <= current_v:
        return []

    # A live total under half the recent peak is a broken price feed, not a crash.
    if current_v < _GLITCH_LOW * peak_v:
        return []

    drawdown_pct = (peak_v - current_v) / peak_v
    if drawdown_pct < _WARN_PCT:
        return []

    severity = "crit" if drawdown_pct >= _CRIT_PCT else "warn"
    dollar_drop = peak_v - current_v

    return [{
        "kind":     "drawdown_breach",
        "symbol":   None,
        "severity": severity,
        "headline": f"Portfolio down {drawdown_pct*100:.1f}% from recent high (−${dollar_drop:,.0f})",
        "details": {
            "drawdown_pct":    round(drawdown_pct, 4),
            "current_value":   round(current_v, 0),
            "peak_value":      round(peak_v, 0),
            "dollar_drop":     round(dollar_drop, 0),
            "threshold_warn":  _WARN_PCT,
            "threshold_crit":  _CRIT_PCT,
        },
        "as_of": as_of,
        "tab":   "returns",
    }]
