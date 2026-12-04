"""Benchmark-relative performance and return attribution (pure functions + Plotly figure builders).

Typical use (the notebook section does exactly this)::

    from fr_analysis import benchmark as bm
    raw = bm.load_benchmarks(b)                 # DataFrame or None (never raises)
    st  = bm.build_study(b, raw)                # flow inference + time-weighted returns + benchmark series
    r_p, r_b = st.window_returns(lo, hi, "SPY")
    bm.relative_stats(r_p, r_b, rf)             # beta, alpha, capture, TE, IR, Sharpe/Sortino ...

HOW CASH FLOWS ARE ESTIMATED (and what that cannot do)
------------------------------------------------------
``b.eq`` is the account balance, so a deposit looks like a gain and a withdrawal like a loss. We never see the
flows directly, so ``infer_flows`` estimates them as a *residual*::

    flow_t  ~=  (balance_t - balance_{t-1})  -  balance_{t-1} * expected_return_t

* expected_return from HOLDINGS (since ``eod_values`` begins): yesterday's weights x each holding's price return
  (== yesterday's shares x price change / balance). Cash-like symbols return 0. Buys/sells inside the account do
  not matter (they move value between holdings, not in or out). Because those rows are often mis-dated, the
  holdings estimate is combined with the market proxy below in one trimmed regression ('holdings+proxy').
* before that (or on days where eod_values is stale): expected_return from a PROXY, a regression of the balance
  return on benchmark returns (SMH and QQQ) fitted on the days the holdings estimate is reliable (or on all days,
  trimmed, if there are none). Without benchmarks the expectation is 0 and only outliers are flagged.
* a day is a flow day only if the residual is an outlier (|z| > ``z`` using the median absolute deviation of the
  residual, per regime) AND at least ``min_abs`` dollars. Everything smaller is treated as market noise.

LIMITS: small flows (below the noise floor, typically a few % of the balance in the proxy era, ~1-2% with holdings)
are invisible; dividends/interest are price-return blind so they appear in the residual (large ones get flagged
as 'flows'); stale eod rows add noise (``data.load`` re-dates ``eod_values`` rows to the session whose close they hold;
``eod_true_dates`` is only the fallback for bundles that were not re-dated); internal transfers between accounts cancel in the total and are
correctly ignored; the flow is assumed to arrive at the day's close so that day's TWR return equals the expected
return. Treat the flow table as leads to confirm against Schwab, not as ground truth.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import style

PERIODS = 252
BENCH_COLS = ["SPY", "QQQ", "SMH", "VTI", "AGG"]
CASH_SYMS = ("SWVXX",)
BLEND = "60/40"
OFFLINE_ENV = "FR_BENCH_OFFLINE"        # set to 1 to skip the live yfinance attempt
PATH_ENV = "FR_BENCHMARKS"              # explicit path to benchmarks.csv

HOWTO = ("Benchmark data is not available. On the Mac that owns the data run "
         "`python notebooks/fetch_benchmarks.py <dest>/data` (or the sync script, which does it) so that "
         "`data/benchmarks.csv` exists next to `dashboard.db`; Yahoo is rate-limited on this host, so the notebook "
         "cannot download it itself. The flow-adjusted return section above works without it.")


# =============================================================================== loading

def load_benchmarks(b, live_timeout: float = 6.0) -> pd.DataFrame | None:
    """``benchmarks.csv`` next to the database (env FR_BENCHMARKS overrides), else a short live yfinance try, else None."""
    cand = [Path(os.environ[PATH_ENV])] if os.environ.get(PATH_ENV) else []
    cand.append(Path(b.paths.db).parent / "benchmarks.csv")
    for p in cand:
        try:
            if p.exists():
                df = pd.read_csv(p, index_col=0, parse_dates=True).sort_index()
                df.index = pd.DatetimeIndex(df.index).tz_localize(None)
                return df if len(df) > 5 else None
        except Exception:
            return None
    if os.environ.get(OFFLINE_ENV, "") not in ("", "0"):
        return None
    try:                                                    # last resort, bounded
        import yfinance as yf
        start = (b.eq.index.min() - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
        cols = {}
        for name, sym in {**{c: c for c in BENCH_COLS}, "IRX": "^IRX"}.items():
            h = yf.Ticker(sym).history(start=start, auto_adjust=True, timeout=live_timeout)["Close"]
            if len(h) > 5:
                h.index = pd.DatetimeIndex(h.index).tz_localize(None).normalize()
                cols[name] = h
            elif name == "SPY":
                return None                                  # rate-limited: stop early
        return pd.DataFrame(cols).sort_index() if "SPY" in cols else None
    except Exception:
        return None


def prepare_benchmarks(raw: pd.DataFrame | None) -> tuple[pd.DataFrame, pd.Series]:
    """(prices incl. the 60/40 blend, annualised risk-free rate as a fraction, ffilled). Empty frame if raw is None."""
    if raw is None or raw.empty:
        return pd.DataFrame(), pd.Series(dtype=float)
    px = raw[[c for c in BENCH_COLS if c in raw]].copy().ffill()
    if {"SPY", "AGG"} <= set(px):
        r = 0.6 * px["SPY"].pct_change() + 0.4 * px["AGG"].pct_change()     # daily-rebalanced
        px[BLEND] = 100 * (1 + r.fillna(0)).cumprod()
    rf = (raw["IRX"].ffill() / 100) if "IRX" in raw else pd.Series(0.0, index=px.index)
    return px, rf


# =============================================================================== eod alignment

def eod_true_dates(px: pd.DataFrame, bench_px: pd.DataFrame, tol: float = 0.004) -> pd.Series:
    """Which market session each ``eod_values`` row really holds prices for.

    ``eod_values.trade_date`` is frequently the run date, i.e. one session after the close it stores, with stale
    duplicates and weekend rows. Each row's price of a symbol that is also a benchmark column is matched to the
    benchmark close that is nearest in value among the 5 calendar days up to the row date (unambiguous matches
    only). Returns a Series (index = eod rows, values = session date or NaT); ``attrs['match_rate']`` is set."""
    out = pd.Series(pd.NaT, index=px.index, dtype="datetime64[ns]")
    common = [c for c in bench_px.columns if c in px.columns and c != BLEND]
    best, best_rate = out, 0.0
    for sym in common:
        cur = out.copy()
        bs = bench_px[sym].dropna()
        for d, p in px[sym].dropna().items():
            win = bs[(bs.index <= d) & (bs.index > d - pd.Timedelta(days=5))]
            if len(win) < 1 or not p > 0:
                continue
            diff = (win / p - 1).abs().sort_values()
            if diff.iloc[0] < tol and (len(diff) == 1 or diff.iloc[1] > 3 * diff.iloc[0]):
                cur[d] = diff.index[0]
        rate = cur.notna().mean()
        if rate > best_rate:
            best, best_rate = cur, rate
    best.attrs["match_rate"] = best_rate
    return best


# =============================================================================== flow inference

def _row_returns(b_px: pd.DataFrame) -> pd.DataFrame:
    r = b_px.pct_change(fill_method=None)
    r = r.where(r.abs() < 0.25, 0.0)                         # price glitches (e.g. a 1.0 placeholder) -> no return
    for c in CASH_SYMS:
        if c in r:
            r[c] = 0.0
    return r


def implied_market_return(eq: pd.Series, px: pd.DataFrame, sh: pd.DataFrame,
                          true_dates: pd.Series | None = None, label: str = "benchmark-matched dates") -> tuple[pd.Series, dict]:
    """Holdings-implied balance return per ``eq`` date (NaN before eod data exists).

    Weights = shares x price of the previous eod row (all rows incl. cash-like), return = weighted price returns.
    Mapping eod rows -> eq dates: by ``true_dates`` (benchmark-matched, if >= 50% of rows match), otherwise by the
    lag in {0,1,2} rows that maximises correlation with the balance return. info: method, lag, corr."""
    info = {"method": "none", "lag": None, "corr": np.nan, "n": 0}
    if px is None or px.empty:
        return pd.Series(np.nan, index=eq.index), info
    sh = sh.ffill()
    val = (sh * px).reindex(columns=px.columns)
    w = val.div(val.sum(axis=1), axis=0).fillna(0)
    imp_row = (w.shift(1) * _row_returns(px).fillna(0)).sum(axis=1)
    rows = px.index
    ei = eq.index
    ret = eq.pct_change()
    start_ok = ei > rows[0] + pd.Timedelta(days=3)

    def from_cum(cum: pd.Series) -> pd.Series:
        return np.expm1(cum.diff()).where(start_ok)

    c_row = np.log1p(imp_row).cumsum()
    if true_dates is not None and true_dates.notna().mean() >= 0.5:
        td = true_dates.dropna()
        td = td[~td.duplicated(keep="first")]                 # stale duplicate rows
        c = c_row.loc[td.index]
        c.index = pd.DatetimeIndex(td.values)
        c = c[~c.index.duplicated(keep="last")].sort_index()
        cum = c.reindex(c.index.union(ei)).ffill().reindex(ei)
        imp = from_cum(cum)
        info.update(method=label, lag=None, corr=float(ret[start_ok].corr(imp[start_ok])))
    else:
        best = (-9, 0, None)
        for k in (0, 1, 2):
            j = np.clip(np.searchsorted(rows, ei, "left") + k, 0, len(rows) - 1)
            imp_k = from_cum(pd.Series(c_row.values[j], index=ei))
            cc = ret[start_ok].corr(imp_k[start_ok])
            if pd.notna(cc) and cc > best[0]:
                best = (cc, k, imp_k)
        if best[2] is None:
            return pd.Series(np.nan, index=ei), info
        imp = best[2]
        info.update(method="lag search", lag=best[1], corr=float(best[0]))
    info["n"] = int(imp.notna().sum())
    return imp.where(start_ok), info


def _fit_proxy(ret: pd.Series, X: pd.DataFrame, fit_mask: pd.Series, iters: int = 3) -> pd.Series:
    """OLS of ret on X (with intercept) over fit_mask days, trimming the 5% worst residuals each pass."""
    d = pd.concat([ret.rename("y"), X], axis=1).dropna()
    keep = d.index.intersection(ret.index[fit_mask.reindex(ret.index).fillna(False)])
    if len(keep) < 20:
        keep = d.index
    for _ in range(iters):
        A = np.column_stack([np.ones(len(keep)), d.loc[keep, X.columns].values])
        coef, *_ = np.linalg.lstsq(A, d.loc[keep, "y"].values, rcond=None)
        res = d["y"] - (coef[0] + d[X.columns].values @ coef[1:])
        thr = res.loc[keep].abs().quantile(0.95)
        keep = res.index[(res.abs() <= thr)].intersection(keep)
        if len(keep) < 20:
            break
    return coef[0] + X.reindex(ret.index).values @ coef[1:]


def infer_flows(eq: pd.Series, implied: pd.Series | None = None, proxy: pd.DataFrame | None = None,
                z: float = 4.0, min_abs: float = 25_000.0) -> pd.DataFrame:
    """Estimate external cash flows per ``eq`` date. Columns: balance, change, expected_ret, method, resid_ret,
    z, flow (estimated $; 0 unless flagged), flagged. See the module docstring for method and limits."""
    eq = eq.astype(float)
    ret = eq.pct_change()
    prev = eq.shift(1)
    hold = pd.Series(False, index=eq.index) if implied is None else (implied.notna() & (implied.abs() > 1e-12))
    exp = pd.Series(np.nan, index=eq.index)
    method = pd.Series("none", index=eq.index, dtype=object)
    X = None if proxy is None or not proxy.shape[1] else proxy.reindex(eq.index)
    if implied is not None and hold.any():
        if X is not None:           # holdings estimate is noisy (mis-dated eod rows): combine it with market proxies
            Xh = X.assign(holdings=implied)
            exp[hold] = pd.Series(_fit_proxy(ret, Xh, hold), index=eq.index)[hold]
            method[hold] = "holdings+proxy"
        else:
            exp[hold] = implied[hold]
            method[hold] = "holdings"
    rest = ~hold & ret.notna()
    if X is not None and rest.any():
        exp_p = pd.Series(_fit_proxy(ret, X, hold if hold.any() else pd.Series(True, index=eq.index)), index=eq.index)
        exp[rest] = exp_p[rest]
        method[rest] = "proxy"
    else:
        exp[rest] = float(ret[rest].median()) if rest.any() else 0.0
        method[rest] = "outlier"
    resid = ret - exp
    zs = pd.Series(np.nan, index=eq.index)
    for m in ("holdings", "holdings+proxy", "proxy", "outlier"):
        sel = (method == m) & resid.notna()
        if sel.sum() >= 5:
            mad = (resid[sel] - resid[sel].median()).abs().median() * 1.4826
            zs[sel] = (resid[sel] - resid[sel].median()) / max(mad, 1e-6)
    amount = resid * prev
    flagged = (zs.abs() > z) & (amount.abs() >= min_abs)
    # adjacent opposite-sign flags that nearly cancel are a one-day timing mismatch (a stale or mis-dated price
    # row), not two flows: drop both
    pos = np.flatnonzero(flagged.values)
    amt = amount.values
    for i, j in zip(pos[:-1], pos[1:]):
        if j == i + 1 and amt[i] * amt[j] < 0 and abs(amt[i] + amt[j]) < 0.35 * max(abs(amt[i]), abs(amt[j])):
            flagged.iloc[[i, j]] = False
    flow = amount.where(flagged, 0.0).fillna(0.0)
    return pd.DataFrame({"balance": eq, "change": eq.diff(), "expected_ret": exp, "method": method,
                         "resid_ret": resid, "z": zs, "flow": flow, "flagged": flagged})


def twr_returns(eq: pd.Series, flow: pd.Series) -> pd.Series:
    """Flow-adjusted daily return, flows arriving at the close: (E_t - F_t)/E_{t-1} - 1. First date dropped."""
    f = flow.reindex(eq.index).fillna(0.0)
    return ((eq - f) / eq.shift(1) - 1).dropna().rename("twr")


# =============================================================================== statistics

def _ann_rf(rf_ann: pd.Series | float, idx: pd.DatetimeIndex) -> pd.Series:
    if isinstance(rf_ann, (int, float)):
        return pd.Series(float(rf_ann) / PERIODS, index=idx)
    return (rf_ann.reindex(rf_ann.index.union(idx)).ffill().reindex(idx).fillna(0.0) / PERIODS)


def _maxdd(r: pd.Series) -> float:
    c = (1 + r).cumprod()
    return float((c / c.cummax() - 1).min())


def ols(y: np.ndarray, x: np.ndarray) -> tuple[float, float, float]:
    """(beta, alpha per period, R^2) of y = alpha + beta x."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    vx = x.var(ddof=1)
    if len(x) < 3 or vx <= 0:
        return np.nan, np.nan, np.nan
    beta = np.cov(x, y, ddof=1)[0, 1] / vx
    alpha = y.mean() - beta * x.mean()
    ss_res = ((y - alpha - beta * x) ** 2).sum()
    ss_tot = ((y - y.mean()) ** 2).sum()
    return float(beta), float(alpha), float(1 - ss_res / ss_tot) if ss_tot > 0 else np.nan


def capture_ratios(rp: pd.Series, rb: pd.Series) -> tuple[float, float]:
    """(up capture, down capture) = mean portfolio return / mean benchmark return on benchmark up / down days."""
    up, dn = rb > 0, rb < 0
    uc = rp[up].mean() / rb[up].mean() if up.any() else np.nan
    dc = rp[dn].mean() / rb[dn].mean() if dn.any() else np.nan
    return float(uc), float(dc)


def sharpe(r: pd.Series, rf_d: pd.Series | float = 0.0) -> float:
    e = r - rf_d
    return float(e.mean() / e.std(ddof=1) * np.sqrt(PERIODS)) if e.std(ddof=1) > 0 else np.nan


def sortino(r: pd.Series, rf_d: pd.Series | float = 0.0) -> float:
    e = r - rf_d
    dd = np.sqrt((np.minimum(e, 0) ** 2).mean())
    return float(e.mean() / dd * np.sqrt(PERIODS)) if dd > 0 else np.nan


def relative_stats(rp: pd.Series, rb: pd.Series, rf_ann: pd.Series | float = 0.0) -> pd.Series:
    """Portfolio vs one benchmark on aligned daily returns. alpha = annualised intercept of the excess-return OLS."""
    d = pd.concat([rp.rename("p"), rb.rename("b")], axis=1).dropna()
    p, bb = d["p"], d["b"]
    rf_d = _ann_rf(rf_ann, d.index)
    beta, alpha, r2 = ols((p - rf_d).values, (bb - rf_d).values)
    active = p - bb
    te = active.std(ddof=1) * np.sqrt(PERIODS)
    n = len(d)
    tot_p, tot_b = (1 + p).prod() - 1, (1 + bb).prod() - 1
    ann = lambda t: (1 + t) ** (PERIODS / n) - 1 if n else np.nan
    uc, dc = capture_ratios(p, bb)
    rel = (1 + p).cumprod() / (1 + bb).cumprod()
    return pd.Series({
        "Days": n, "Portfolio return": tot_p, "Benchmark return": tot_b, "Excess return": tot_p - tot_b,
        "Portfolio CAGR": ann(tot_p), "Benchmark CAGR": ann(tot_b),
        "Beta": beta, "Alpha (ann.)": alpha * PERIODS, "R²": r2, "Correlation": float(np.corrcoef(p, bb)[0, 1]) if n > 2 else np.nan,
        "Tracking error": te, "Information ratio": (active.mean() * PERIODS) / te if te > 0 else np.nan,
        "Up capture": uc, "Down capture": dc,
        "Portfolio Sharpe": sharpe(p, rf_d), "Benchmark Sharpe": sharpe(bb, rf_d),
        "Portfolio Sortino": sortino(p, rf_d), "Benchmark Sortino": sortino(bb, rf_d),
        "Portfolio max DD": _maxdd(p), "Benchmark max DD": _maxdd(bb),
        "Max relative drawdown": float((rel / rel.cummax() - 1).min()),
    })


def rolling_beta_corr(rp: pd.Series, rb: pd.Series, window: int = 63) -> pd.DataFrame:
    d = pd.concat([rp.rename("p"), rb.rename("b")], axis=1).dropna()
    cov = d["p"].rolling(window).cov(d["b"])
    return pd.DataFrame({"beta": cov / d["b"].rolling(window).var(), "corr": d["p"].rolling(window).corr(d["b"])}).dropna()


def holding_betas(px: pd.DataFrame, weights: pd.Series, bench_px: pd.DataFrame, bench: str = "SPY",
                  true_dates: pd.Series | None = None) -> pd.DataFrame:
    """Beta of each holding vs ``bench`` and its contribution (weight x beta). Rows of ``px`` are mapped to the
    real session via ``true_dates`` (unmatched/duplicate rows dropped); without it rows are shifted back one
    business day. Columns: weight, beta, contribution, r2, n."""
    if true_dates is None or true_dates.notna().mean() < 0.3:
        td = pd.Series(px.index - pd.offsets.BDay(1), index=px.index)
    else:
        td = true_dates.dropna()
    td = td[~td.duplicated(keep="first")]
    p = px.loc[td.index].copy()
    p.index = pd.DatetimeIndex(td.values)
    p = p[~p.index.duplicated(keep="last")].sort_index()
    spy = bench_px[bench].reindex(p.index.union(bench_px.index)).ffill().reindex(p.index)
    rb = spy.pct_change()
    rows = []
    for s in weights.index:
        if s not in p or s in CASH_SYMS or weights[s] <= 0:
            if s in CASH_SYMS and weights.get(s, 0) > 0:
                rows.append((s, weights[s], 0.0, np.nan, 0))
            continue
        r = p[s].pct_change(fill_method=None)
        d = pd.concat([r.rename("y"), rb.rename("x")], axis=1).dropna()
        d = d[d.y.abs() < 0.25]
        beta, _, r2 = ols(d.y.values, d.x.values) if len(d) >= 15 else (np.nan, np.nan, np.nan)
        rows.append((s, weights[s], beta, r2, len(d)))
    df = pd.DataFrame(rows, columns=["symbol", "weight", "beta", "r2", "n"]).set_index("symbol")
    df["contribution"] = df.weight * df.beta.fillna(0)
    return df[["weight", "beta", "contribution", "r2", "n"]].sort_values("contribution", ascending=False)


def counterfactual(eq: pd.Series, flow: pd.Series, bench_ret: pd.DataFrame, lo, hi) -> pd.DataFrame:
    """Value path if the starting balance and the same (inferred) flows had gone into each benchmark:
    V_t = V_{t-1}(1 + r_b,t) + F_t. Column 'Actual' is the real balance. Window [lo, hi] of ``eq`` dates."""
    e = eq.loc[lo:hi]
    if len(e) < 2:
        return pd.DataFrame()
    f = flow.reindex(e.index).fillna(0.0)
    out = {"Actual": e}
    for c in bench_ret.columns:
        v = [e.iloc[0]]
        for t in e.index[1:]:
            rb = bench_ret[c].get(t, 0.0)
            v.append(v[-1] * (1 + (0.0 if pd.isna(rb) else rb)) + f[t])
        out[c] = pd.Series(v, index=e.index)
    return pd.DataFrame(out)


def monthly_attribution(eq: pd.Series, flow: pd.Series, implied: pd.Series | None) -> pd.DataFrame:
    """Per calendar month: start balance, price P&L (holdings era), income & unexplained (dividends, small flows,
    estimation noise: the rest of the non-flow change), net flows (flagged), end balance.
    Before eod data exists everything that is not a flow is 'market' (price P&L + income, not separable)."""
    f = flow.reindex(eq.index).fillna(0.0)
    d_bal = eq.diff()
    market_total = d_bal - f
    if implied is not None:
        price = (eq.shift(1) * implied).where(implied.notna())
        # a flagged day's price P&L is the expected one by construction; keep it
        other = (market_total - price).where(price.notna(), 0.0)
        price = price.fillna(market_total)
    else:
        price, other = market_total, market_total * 0
    g = pd.DataFrame({"price": price, "other": other, "flows": f}).dropna(how="all").fillna(0.0)
    m = g.resample("ME").sum()
    m["start"] = eq.resample("ME").last().shift(1).reindex(m.index)
    first = eq.index[0]
    m.loc[m.index[0], "start"] = eq.iloc[0]
    m["end"] = eq.resample("ME").last().reindex(m.index)
    m.columns = ["Market (price) P&L", "Income & unexplained", "Net flows", "Start", "End"]
    m.index = m.index.strftime("%Y-%m")
    return m[["Start", "Market (price) P&L", "Income & unexplained", "Net flows", "End"]]


# =============================================================================== study object

@dataclass
class Study:
    eq: pd.Series
    flows: pd.DataFrame                 # infer_flows() output
    r_naive: pd.Series
    r_twr: pd.Series
    implied: pd.Series
    info: dict
    bench_px: pd.DataFrame              # benchmark prices (incl. 60/40) on their own calendar
    bench_ret: pd.DataFrame             # benchmark returns between consecutive eq dates
    rf: pd.Series                       # annualised risk-free (fraction) on eq dates
    true_dates: pd.Series | None = None
    notes: list = field(default_factory=list)

    @property
    def available(self) -> bool:
        return not self.bench_px.empty

    @property
    def names(self) -> list[str]:
        return list(self.bench_ret.columns)

    def window_returns(self, lo, hi, bench: str) -> tuple[pd.Series, pd.Series]:
        r = self.r_twr.loc[lo:hi]
        return r, self.bench_ret[bench].reindex(r.index)


def build_study(b, raw: pd.DataFrame | None, z: float = 4.0, min_abs: float = 25_000.0) -> Study:
    eq = b.eq.astype(float)
    bpx, rf = prepare_benchmarks(raw)
    label = "benchmark-matched dates"
    if getattr(b, "eod_redated", False) and b.px is not None and len(b.px):
        # data.load already re-dated every eod row to the session whose close it holds: rows map to themselves.
        td = pd.Series(b.px.index, index=b.px.index)
        td.attrs["match_rate"] = 1.0
        label = "session-dated eod rows (re-dated in data.load)"
    else:                                               # legacy bundles: infer the dates from the benchmark closes
        td = eod_true_dates(b.px, bpx) if (not bpx.empty and b.px is not None and len(b.px)) else None
    implied, info = implied_market_return(eq, b.px, b.sh, td, label)
    if td is not None:
        info["row_match_rate"] = float(td.attrs.get("match_rate", np.nan))
    on_eq = pd.DataFrame()
    proxy = None
    if not bpx.empty:
        aligned = bpx.reindex(bpx.index.union(eq.index)).ffill().reindex(eq.index)
        on_eq = aligned.pct_change()
        cols = [c for c in ("SMH", "QQQ") if c in on_eq]
        proxy = on_eq[cols] if cols else None
    flows = infer_flows(eq, implied if implied.notna().any() else None, proxy, z=z, min_abs=min_abs)
    r_twr = twr_returns(eq, flows["flow"])
    r_naive = eq.pct_change().dropna()
    rf_eq = rf.reindex(rf.index.union(eq.index)).ffill().reindex(eq.index) if len(rf) else pd.Series(0.0, index=eq.index)
    return Study(eq, flows, r_naive, r_twr, implied, info, bpx, on_eq.drop(index=eq.index[:1], errors="ignore") if len(on_eq) else on_eq,
                 rf_eq, td)


def flow_table(st: Study) -> pd.DataFrame:
    f = st.flows[st.flows.flagged].copy()
    out = pd.DataFrame({"date": f.index.strftime("%Y-%m-%d"), "est. flow $": f["flow"].round(0),
                        "balance change $": f["change"].round(0), "naive return": st.r_naive.reindex(f.index),
                        "flow-adjusted return": st.r_twr.reindex(f.index), "z": f["z"], "basis": f["method"].values})
    return out.reset_index(drop=True)


def summary_stats(st: Study, lo, hi) -> pd.Series:
    """Naive vs flow-adjusted headline numbers over a window."""
    n, t = st.r_naive.loc[lo:hi], st.r_twr.loc[lo:hi]
    fl = st.flows.loc[lo:hi]
    return pd.Series({"Naive return (balance based)": (1 + n).prod() - 1, "Flow-adjusted return (TWR)": (1 + t).prod() - 1,
                      "Naive ann. vol": n.std() * np.sqrt(PERIODS), "TWR ann. vol": t.std() * np.sqrt(PERIODS),
                      "Detected flow days": int(fl.flagged.sum()), "Net inferred flows $": fl.flow.sum()})


# =============================================================================== figures

def _rebased(r: pd.Series, start_value: float = 100.0) -> pd.Series:
    c = (1 + r).cumprod() * start_value
    first = r.index[0] - pd.Timedelta(days=1)
    return pd.concat([pd.Series([start_value], index=[first]), c])


def _color(name: str) -> str:
    return {"SPY": "#4e79a7", "QQQ": "#f28e2b", "SMH": "#59a14f", "VTI": "#76b7b2", "AGG": "#bab0ac", BLEND: "#b07aa1"}.get(name, "#9ca3af")


def fig_flow_adjusted(st: Study, lo=None, hi=None):
    lo = lo or st.eq.index[0]
    hi = hi or st.eq.index[-1]
    n, t = st.r_naive.loc[lo:hi], st.r_twr.loc[lo:hi]
    fl = st.flows.loc[lo:hi]
    fl = fl[fl.flagged]
    fig = style.new_fig(2, 1, shared_x=True, titles=["Cumulative return: naive balance vs flow-adjusted (TWR)",
                                                     "Estimated external flows (grey = proxy-era estimate)"],
                        row_heights=[0.66, 0.34], vspace=0.14)
    cn, ct = _rebased(n) / 100 - 1, _rebased(t) / 100 - 1
    fig.add_scatter(x=cn.index, y=cn, name="Naive (includes flows)", line=dict(color=style.NEG, width=1.6, dash="dot"),
                    hovertemplate="%{y:+.1%}", row=1, col=1)
    fig.add_scatter(x=ct.index, y=ct, name="Flow-adjusted (TWR)", line=dict(color=style.INK, width=2.4),
                    hovertemplate="%{y:+.1%}", row=1, col=1)
    col = [style.ACCENT if m.startswith("holdings") else "#9ca3af" for m in fl["method"]]
    # Explicit ~1.5-day width: with only a handful of sparse single-day bars on a date axis, Plotly otherwise
    # auto-sizes each bar to roughly two months wide.
    fig.add_bar(x=fl.index, y=fl["flow"], name="Inferred flow", marker_color=col, showlegend=False,
                width=1.5 * 86400000, hovertemplate="%{x|%b %d, %Y}: %{y:+$,.0f}<extra></extra>", row=2, col=1)
    style.pct_axis(fig, row=1, col=1)
    style.usd_axis(fig, row=2, col=1)
    style.range_selector(fig, row=1, col=1)
    style.finalize(fig, None, height=style.H_TWO_ROW, legend=True)
    fig.update_layout(bargap=0.2)
    return fig


def fig_relative(rp: pd.Series, rbs: dict[str, pd.Series], title="Growth of 100: portfolio (TWR) vs benchmarks"):
    fig = style.new_fig(2, 1, shared_x=True, titles=[title, "Relative strength (portfolio ÷ benchmark) and relative drawdown"],
                        row_heights=[0.6, 0.4], vspace=0.14)
    p = _rebased(rp)
    fig.add_scatter(x=p.index, y=p, name="Portfolio", line=dict(color=style.INK, width=2.6), hovertemplate="%{y:.1f}", row=1, col=1)
    for name, r in rbs.items():
        r = r.reindex(rp.index).fillna(0)
        c = _rebased(r)
        fig.add_scatter(x=c.index, y=c, name=name, line=dict(color=_color(name), width=1.6), hovertemplate="%{y:.1f}", row=1, col=1)
        rel = (p / c)
        fig.add_scatter(x=rel.index, y=rel / rel.iloc[0] - 1, name=f"vs {name}", showlegend=False, mode="lines",
                        line=dict(color=_color(name), width=1.6), hovertemplate="%{y:+.1%}", row=2, col=1)
    fig.add_hline(y=0, line=dict(color=style.MUTED, width=1), row=2, col=1)
    fig.update_yaxes(title_text="rebased to 100", row=1, col=1)
    style.pct_axis(fig, row=2, col=1)
    style.finalize(fig, None, height=style.H_TWO_ROW + 40)
    return fig


def fig_rolling(rp: pd.Series, rb: pd.Series, name: str, window: int = 63):
    rc = rolling_beta_corr(rp, rb, window)
    fig = style.new_fig(2, 1, shared_x=True, titles=[f"Rolling {window}-day beta vs {name}", f"Rolling {window}-day correlation"],
                        vspace=0.14)
    if len(rc):
        fig.add_scatter(x=rc.index, y=rc["beta"], name="beta", showlegend=False, line=dict(color=style.ACCENT, width=2),
                        hovertemplate="%{y:.2f}", row=1, col=1)
        fig.add_hline(y=1, line=dict(color=style.MUTED, dash="dash", width=1), row=1, col=1)
        fig.add_scatter(x=rc.index, y=rc["corr"], name="corr", showlegend=False, line=dict(color="#f28e2b", width=2),
                        hovertemplate="%{y:.2f}", row=2, col=1)
        fig.update_yaxes(range=[max(-1.0, rc["corr"].min() - 0.1), 1.02], row=2, col=1)
    style.finalize(fig, None, height=style.H_TWO_ROW - 80, legend=False)
    return fig


def fig_scatter(rp: pd.Series, rb: pd.Series, name: str, rf_ann=0.0):
    d = pd.concat([rp.rename("p"), rb.rename("b")], axis=1).dropna()
    beta, alpha, r2 = ols(d.p.values, d.b.values)
    fig = style.new_fig()
    fig.add_scatter(x=d.b, y=d.p, mode="markers", name="days", showlegend=False,
                    marker=dict(size=6, color=style.rgba(style.ACCENT, 0.55)),
                    hovertemplate="bench %{x:+.2%}<br>portfolio %{y:+.2%}<extra></extra>")
    xs = np.array([d.b.min(), d.b.max()])
    fig.add_scatter(x=xs, y=alpha + beta * xs, mode="lines", name=f"β = {beta:.2f}, R² = {r2:.2f}",
                    line=dict(color=style.NEG, width=2))
    fig.add_scatter(x=xs, y=xs, mode="lines", name="β = 1", line=dict(color=style.MUTED, width=1, dash="dash"))
    style.pct_axis(fig, "x"); style.pct_axis(fig, "y")
    fig.update_layout(hovermode="closest")
    fig.update_xaxes(title_text=f"{name} daily return")
    fig.update_yaxes(title_text="Portfolio daily return (TWR)")
    style.finalize(fig, f"Daily returns vs {name}", height=style.H_SINGLE)
    return fig


def fig_holding_beta(df: pd.DataFrame, bench: str, port_beta: float | None = None):
    d = df[df.weight > 0.005].sort_values("contribution")
    fig = style.new_fig(1, 2, titles=[f"Beta vs {bench}", "Contribution to portfolio beta (weight × beta)"],
                        col_widths=[0.45, 0.55], hspace=0.05)
    fig.update_layout(hovermode="closest")
    fig.add_bar(y=d.index, x=d.beta, orientation="h", showlegend=False, marker_color=style.ACCENT,
                text=[f"{v:.2f}" if pd.notna(v) else "n/a" for v in d.beta], textposition="outside",
                hovertemplate="%{y}: %{x:.2f}<extra></extra>", row=1, col=1)
    fig.add_bar(y=d.index, x=d.contribution, orientation="h", showlegend=False, marker_color="#f28e2b",
                text=[f"{v:.2f}  ({w:.0%})" for v, w in zip(d.contribution, d.weight)], textposition="outside",
                hovertemplate="%{y}: %{x:.2f}<extra></extra>", row=1, col=2)
    fig.update_yaxes(showgrid=False, row=1, col=1)
    fig.update_yaxes(showticklabels=False, showgrid=False, row=1, col=2)
    top = max(1.0, float(d.beta.max()) if len(d) else 1.0)
    fig.update_xaxes(range=[0, top * 1.25], row=1, col=1)
    fig.update_xaxes(range=[0, max(d.contribution.max() * 1.6, 0.05)], row=1, col=2)
    ttl = f"Holding betas (sum of weight × beta over the table = {df.contribution.sum():.2f}"
    ttl += f"; portfolio regression beta {port_beta:.2f})" if port_beta is not None and pd.notna(port_beta) else ")"
    style.finalize(fig, ttl, height=int(max(style.H_SINGLE - 100, 150 + 34 * len(d))), legend=False)
    return fig


def fig_counterfactual(cf: pd.DataFrame):
    fig = style.new_fig()
    for c in cf.columns:
        fig.add_scatter(x=cf.index, y=cf[c], name=("Actual portfolio" if c == "Actual" else f"All in {c}"),
                        line=dict(color=style.INK if c == "Actual" else _color(c), width=2.8 if c == "Actual" else 1.6),
                        hovertemplate="%{y:$,.0f}")
    style.usd_axis(fig)
    style.finalize(fig, "What if the same start balance and the same flows had gone into a benchmark?", height=style.H_SINGLE)
    return fig


def counterfactual_table(cf: pd.DataFrame) -> pd.DataFrame:
    end = cf.iloc[-1]
    return pd.DataFrame({"Ending value": end, "vs actual $": end - end["Actual"], "vs actual %": end / end["Actual"] - 1})


def fig_waterfall(row: pd.Series, month: str):
    labels = ["Start", "Market (price) P&L", "Income & unexplained", "Net flows", "End"]
    vals = [row["Start"], row["Market (price) P&L"], row["Income & unexplained"], row["Net flows"], row["End"]]
    fig = style.new_fig()
    fig.add_trace(__import__("plotly.graph_objects", fromlist=["Waterfall"]).Waterfall(
        x=labels, y=vals, measure=["absolute", "relative", "relative", "relative", "total"],
        text=[style.usd(v, signed=(0 < i < 4)) for i, v in enumerate(vals)], textposition="outside",
        increasing=dict(marker_color=style.POS), decreasing=dict(marker_color=style.NEG),
        totals=dict(marker_color=style.INK), connector=dict(line=dict(color=style.MUTED, width=1)),
        hovertemplate="%{x}: %{y:$,.0f}<extra></extra>"))
    lo = min(vals[0], vals[-1], vals[0] + vals[1], vals[0] + vals[1] + vals[2])
    hi = max(vals[0], vals[-1], vals[0] + vals[1], vals[0] + vals[1] + vals[2])
    pad = max((hi - lo) * 0.35, 1.0)
    fig.update_yaxes(range=[lo - pad, hi + pad])
    style.usd_axis(fig)
    fig.update_layout(showlegend=False, hovermode="closest")
    style.finalize(fig, f"{month}: how the balance got from start to end", height=style.H_SINGLE - 40, legend=False)
    return fig


def fig_monthly_stack(m: pd.DataFrame):
    fig = style.new_fig()
    for col, c in (("Market (price) P&L", style.ACCENT), ("Income & unexplained", "#edc948"), ("Net flows", "#9ca3af")):
        fig.add_bar(x=m.index, y=m[col], name=col, marker_color=c, hovertemplate="%{y:$,.0f}")
    fig.update_layout(barmode="relative")
    style.usd_axis(fig)
    style.finalize(fig, "Monthly change in balance by source", height=style.H_SINGLE - 60)
    return fig
