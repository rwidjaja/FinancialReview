"""Loading and cleaning for the FinancialReview analysis notebook.

Everything that touches files lives here so the notebook stays about analysis. The cleaning rules are
deliberately conservative and every correction is recorded in ``Bundle.notes``.

Pure helpers (``glitch_mask``, ``parse_tx_date``, ``perf_stats``, ``align_to_sessions`` ...) take and
return pandas objects only, so they are unit-testable without a database.
"""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------- constants

CATEGORY_MAP = {
    "Apartment": "Housing", "Mortgages": "Housing", "Rent": "Housing", "HOA": "Housing", "Home Security": "Housing",
    "Home Improvement": "Housing", "Home Maintenance": "Housing",
    "Utilities": "Utilities", "Telephone": "Utilities", "Cable/Satellite": "Utilities", "Online Services": "Utilities",
    "Groceries": "Groceries", "Insurance": "Insurance", "Healthcare/Medical": "Healthcare",
    "Gasoline/Fuel": "Transportation", "Automotive": "Transportation", "Taxi": "Transportation",
    "Parking": "Transportation", "toll": "Transportation", "Restaurants": "Dining",
    "General Merchandise": "Shopping", "Clothing/Shoes": "Shopping", "Electronics": "Shopping",
    "Travel": "Travel", "Airfare": "Travel", "Hotel": "Travel", "Entertainment": "Entertainment",
    "Other Expenses": "Other", "ATM/Cash": "Other", "Postage & Shipping": "Other", "Checks": "Other", "moving": "Other",
    "Taxes": "_taxes", "Paychecks/Salary": "_income", "Deposits": "_income", "Interest": "_income",
    "Refunds & Reimbursements": "_income", "Rewards": "_income", "Other Income": "_income",
    "Service Charges/Fees": "Fees",
}
CORE_GROUPS = {"Housing", "Utilities", "Groceries", "Insurance"}
SKIP_ACCT = ("401k", "ira", "brokerage")   # internal/retirement accounts, same rule as the app
CASHLIKE = {"CASH", "SWVXX"}
SEV_RANK = {"info": 0, "warn": 1, "crit": 2}
SHOCK_THRESHOLD = 1500.0


# --------------------------------------------------------------------------- paths / sqlite

@dataclass
class Paths:
    db: Path
    sim_db: Path
    tx: Path

    @classmethod
    def resolve(cls, here: Path | None = None) -> "Paths":
        """data/dashboard.db first, then ../server/..., env FR_DB / FR_SIM_DB / FR_TX override."""
        here = Path(here) if here else Path.cwd()
        default_db = next((p for p in [here / "data/dashboard.db", here / "../server/dashboard.db",
                                       here / "server/dashboard.db", here / "dashboard.db"] if p.exists()),
                          here / "dashboard.db")
        db = Path(os.environ.get("FR_DB", default_db)).expanduser().resolve()
        sim = Path(os.environ.get("FR_SIM_DB", db.parent / "sim_portfolios.db")).expanduser().resolve()
        tx = Path(os.environ.get("FR_TX", db.parent / "transactions.csv")).expanduser().resolve()
        return cls(db, sim, tx)


def connect(path: Path) -> sqlite3.Connection:
    """Read-only connection; never writes to the app's database.
    Falls back to immutable mode for copied WAL files in read-only directories."""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.execute("select 1 from sqlite_master limit 1")
        return con
    except sqlite3.OperationalError:
        return sqlite3.connect(f"file:{path}?immutable=1", uri=True)


# --------------------------------------------------------------------------- pure helpers

def glitch_mask(s: pd.Series, tol: float = 0.5) -> pd.Series:
    """True where a value is more than ``tol`` (relative) away from the rolling median of its neighbours
    (7 wide, centred, >=3 obs), e.g. a snapshot that recorded $0 prices or a stray $257K close."""
    med = s.rolling(7, center=True, min_periods=3).median()
    return ((s / med - 1).abs() > tol).fillna(False)


def parse_tx_date(s) -> tuple[pd.Timestamp, bool]:
    """Parse a transactions.csv date. Returns (timestamp, was_repaired).

    Handles ``m/d/yy``, ``Y/m/d`` and the mangled ``20MM/D/YY`` form where ``2011/2/26`` means
    Nov 2, 2026 (``20`` + month / day / 2-digit year)."""
    a, b, c = (int(x) for x in str(s).strip().replace("-", "/").split("/"))
    if a >= 1000:
        if 2001 <= a <= 2012:                         # mangled: 20 + month / day / yy
            return pd.Timestamp(2000 + c, a - 2000, b), True
        return pd.Timestamp(a, b, c), False          # real Y/m/d
    return pd.Timestamp(c + 2000 if c < 100 else c, a, b), False


def perf_stats(r: pd.Series, periods: int = 252) -> pd.Series:
    """Return/risk summary of a periodic simple-return series."""
    eqc = (1 + r).cumprod()
    dd = eqc / eqc.cummax() - 1
    years = len(r) / periods
    var95 = r.quantile(0.05)
    cagr = eqc.iloc[-1] ** (1 / years) - 1 if years > 0 else np.nan
    return pd.Series({
        "Total return": eqc.iloc[-1] - 1,
        "CAGR": cagr,
        "Ann. volatility": r.std() * np.sqrt(periods),
        "Sharpe (rf=0)": r.mean() / r.std() * np.sqrt(periods),
        "Sortino (rf=0)": r.mean() / r[r < 0].std() * np.sqrt(periods),
        "Max drawdown": dd.min(),
        "Calmar": cagr / abs(dd.min()) if dd.min() < 0 else np.nan,
        "Hit rate (up days)": (r > 0).mean(),
        "Best day": r.max(), "Worst day": r.min(),
        "VaR 95% (1d)": var95, "CVaR 95% (1d)": r[r <= var95].mean(),
        "Skew": r.skew(), "Excess kurtosis": r.kurt(),
    })


def align_to_sessions(idx: pd.DatetimeIndex, sessions: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Map calendar dates (weekends included) to the most recent session at or before them."""
    pos = sessions.searchsorted(idx, side="right") - 1
    return pd.DatetimeIndex([sessions[p] if p >= 0 else pd.NaT for p in pos])


def nyse_sessions(start, end, extra: pd.DatetimeIndex | None = None) -> tuple[pd.DatetimeIndex, str]:
    """NYSE trading sessions in [start, end] (normalised, tz-naive) and the source used.

    Uses ``pandas_market_calendars`` when installed (holidays and early closes known). Otherwise weekdays plus ``extra``
    (e.g. the dates of balance_snapshots closes, which are real sessions): weekday holidays are then treated as sessions
    unless they are absent from ``extra``'s span, i.e. the fallback cannot know holidays that ``extra`` never saw."""
    start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    try:
        import pandas_market_calendars as pmc
        sched = pmc.get_calendar("NYSE").schedule(start_date=start, end_date=end)
        return pd.DatetimeIndex(sched.index).tz_localize(None).normalize(), "pandas_market_calendars NYSE"
    except Exception:
        days = pd.bdate_range(start, end)
        if extra is not None and len(extra):
            ex = pd.DatetimeIndex(extra).normalize()
            lo, hi = ex.min(), ex.max()
            days = days[~((days >= lo) & (days <= hi) & ~days.isin(ex))]       # inside the observed span, only seen sessions
            days = days.union(ex[(ex >= start) & (ex <= end)])
        return pd.DatetimeIndex(days), "weekdays + balance_snapshots dates (fallback)"


def redate_eod(eod: pd.DataFrame, sessions: pd.DatetimeIndex) -> tuple[pd.DataFrame, dict]:
    """Re-date ``eod_values`` rows to the session whose close they hold.

    The app writes a row either at market open (holding the PREVIOUS session's close as that day's baseline) or after
    the close (holding that day's close). So: ``updated_at`` (America/New_York) before 16:00 on ``trade_date`` -> the
    last session strictly before ``trade_date``; otherwise ``trade_date`` itself if it is a session, else the row is
    dropped (after-close write on a weekend/holiday only repeats the prior close). Rows that land on the same
    (symbol, session) keep the latest ``updated_at`` (rows with a valid price win over zero/NaN ones).

    ``eod`` needs columns symbol, trade_date (datetime), updated_at, price. Returns (frame with ``session`` column,
    stats dict: n, moved, same_day, dropped_nonsession, duplicates)."""
    e = eod.copy()
    ts = pd.to_datetime(e["updated_at"], utc=True, format="mixed", errors="coerce").dt.tz_convert("America/New_York")
    td = e["trade_date"].dt.normalize()
    cutoff = (td + pd.Timedelta(hours=16)).dt.tz_localize("America/New_York", nonexistent="shift_forward", ambiguous="NaT")
    before_close = (ts < cutoff).where(ts.notna() & cutoff.notna(), False).astype(bool)
    sess = pd.DatetimeIndex(sessions).normalize().sort_values()
    pos = sess.searchsorted(td.values, side="left") - 1                  # last session strictly before trade_date
    prev = pd.Series([sess[p] if p >= 0 else pd.NaT for p in pos], index=e.index)
    new = td.where(~before_close, prev)
    is_sess = new.isin(sess)
    stats = dict(n=len(e), moved=int((before_close & is_sess).sum()), same_day=int((~before_close & is_sess).sum()),
                 dropped_nonsession=int((~is_sess).sum()))
    e["session"] = new
    e = e[is_sess].copy()
    e["_ok"] = (e["price"].fillna(0) > 0).astype(int)
    e["_ts"] = ts[e.index]
    e = e.sort_values(["_ok", "_ts"], kind="stable")
    n0 = len(e)
    e = e.drop_duplicates(["symbol", "session"], keep="last")
    stats["duplicates"] = n0 - len(e)
    return e.drop(columns=["_ok", "_ts"]).sort_values(["session", "symbol"]).reset_index(drop=True), stats


def adjust_splits(px: pd.DataFrame, sh: pd.DataFrame, tol: float = 0.06) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """Back-adjust stock splits so price and share history are continuous (market value is unchanged).

    A split is a row where shares and price jump by reciprocal, (near-)integer factors on the same day, e.g. shares x3 with
    price / 3 (or a reverse split). Rows before it get price / k and shares x k. A plain buy never matches: it would need a
    price drop of exactly 1/k at the same time. Returns (px, sh, notes)."""
    px, sh, notes = px.copy(), sh.copy(), []
    shf = sh.ffill()
    for sym in px.columns.intersection(sh.columns):
        p, q = px[sym], shf[sym]
        rp, rs = p / p.shift(1), q / q.shift(1)
        for d in rs.index[(rs.fillna(1) - 1).abs() > 0.4]:
            r_s, r_p = rs[d], rp[d]
            if not (np.isfinite(r_s) and np.isfinite(r_p)) or r_s <= 0 or r_p <= 0 or abs(r_s * r_p - 1) > tol:
                continue
            k = r_s if r_s > 1 else 1 / r_s
            if abs(k - round(k)) > 0.03 * k or round(k) < 2:
                continue
            f = r_s                                           # shares multiply by f at d, price divides by f
            before = px.index < d
            px.loc[before, sym] = px.loc[before, sym] / f
            sh.loc[before, sym] = sh.loc[before, sym] * f
            notes.append(f"{sym}: {round(f) if f > 1 else '1-for-' + str(round(1 / f))}{'-for-1' if f > 1 else ''} split on {d:%Y-%m-%d} "
                         "(earlier prices / shares back-adjusted so P&L has no phantom jump)")
    return px, sh, notes


def drawdown(eq: pd.Series) -> pd.Series:
    return eq / eq.cummax() - 1


def drawdown_episodes(dd: pd.Series, top: int | None = 5) -> pd.DataFrame:
    """Peak-to-recovery episodes of a drawdown series (<= 0). Columns: start, trough, recovered (NaT if open),
    depth, days_to_trough. Sorted deepest first."""
    episodes, start = [], None
    for d, flag in (dd < 0).items():
        if flag and start is None:
            start = d
        if not flag and start is not None:
            seg = dd[start:d]
            episodes.append((start, seg.idxmin(), d, seg.min()))
            start = None
    if start is not None:
        seg = dd[start:]
        episodes.append((start, seg.idxmin(), pd.NaT, seg.min()))
    ep = pd.DataFrame(episodes, columns=["start", "trough", "recovered", "depth"]).sort_values("depth")
    if top:
        ep = ep.head(top)
    ep["days_to_trough"] = (ep.trough - ep.start).dt.days
    return ep.reset_index(drop=True)


def monthly_return_grid(eq: pd.Series) -> pd.DataFrame:
    """Year x month grid of month-end-to-month-end returns."""
    monthly = eq.resample("ME").last().pct_change().dropna()
    mt = monthly.to_frame("r")
    mt["year"], mt["month"] = mt.index.year, mt.index.strftime("%b")
    grid = mt.pivot(index="year", columns="month", values="r")
    order = [m for m in pd.date_range("2000-01-01", periods=12, freq="MS").strftime("%b") if m in grid.columns]
    return grid[order]


def spearman_ic(metrics: pd.DataFrame, fwd: pd.DataFrame) -> pd.DataFrame:
    """Spearman rank correlation of each metric column with each forward-return column (Pearson on ranks;
    avoids a scipy dependency). Both frames must share an index."""
    rm, rf = metrics.rank(), fwd.rank()
    return rm.apply(lambda col: rf.corrwith(col)).T


# --------------------------------------------------------------------------- bundle

@dataclass
class Bundle:
    paths: Paths
    notes: list[str]
    inventory: pd.DataFrame            # table, rows, first, last
    eq: pd.Series                      # close total_value, DatetimeIndex (glitch-filtered), name "close"
    opn: pd.Series                     # open total_value, DatetimeIndex (glitch-filtered), name "open"
    acct: pd.DataFrame                 # per-account close value, columns = account name (NaN->0)
    ret: pd.Series                     # eq.pct_change().dropna()  (balance based: includes cash flows)
    mv: pd.DataFrame                   # eod market value, index trade_date x symbol (NaN where masked)
    px: pd.DataFrame                   # eod price, same shape, forward-filled
    sh: pd.DataFrame                   # eod shares (all accounts summed)
    an: pd.DataFrame                   # analytics_history flattened, index as_of (calendar days)
    sig_daily: pd.DataFrame            # signals deduped per day: as_of, kind, symbol, sev (0 info/1 warn/2 crit)
    trades: pd.DataFrame               # realized_trade_txns ex-SWVXX: trade_date, symbol, shares, net_amount, side, gross
    lots: pd.DataFrame                 # tax lots priced at last eod: symbol, account, acquired_date, quantity, ...
    sim: pd.DataFrame | None           # paper portfolios summary (None if sim db missing)
    tx: pd.DataFrame | None            # transactions.csv rows (non-internal accounts) w/ repaired dates (None if missing)
    asof: pd.Timestamp = field(default=None)   # last eod date used for pricing
    eod_redated: bool = True                   # mv/px/sh rows are dated by the session whose close they hold (redate_eod)
    conversions: pd.DataFrame = field(default_factory=lambda: empty_conversions())   # ACTUAL Roth conversions (see load_conversions)

    schwab_tx_first: pd.Timestamp | None = None   # first tx_date in schwab_transactions: years before it are UNKNOWN, not zero

    @property
    def conversions_by_year(self) -> pd.Series:
        return conversions_by_year(self.conversions)

    # --- convenient views -------------------------------------------------
    @property
    def weights(self) -> pd.DataFrame:
        """Daily weight by symbol (rows sum to 1)."""
        return self.mv.div(self.mv.sum(axis=1), axis=0).fillna(0)

    @property
    def latest_weights(self) -> pd.Series:
        return self.weights.iloc[-1].sort_values(ascending=False)

    @property
    def an_num_cols(self) -> list[str]:
        return list(self.an.select_dtypes("number").columns.drop(["portfolio_value"], errors="ignore"))

    @property
    def spend(self) -> pd.DataFrame | None:
        """Lifestyle spending rows: tx without income/taxes. ``expense`` = -amount (refunds net against group)."""
        if self.tx is None:
            return None
        return self.tx[~self.tx.group.str.startswith("_")].copy()

    @property
    def income(self) -> pd.DataFrame | None:
        return None if self.tx is None else self.tx[self.tx.group == "_income"]

    @property
    def taxes(self) -> pd.DataFrame | None:
        return None if self.tx is None else self.tx[self.tx.group == "_taxes"]


# --------------------------------------------------------------------------- loaders

def _fmt_glitches(s: pd.Series, mask: pd.Series, label: str) -> list[str]:
    return [f"Dropped glitched {label} snapshot {d:%Y-%m-%d}: ${v:,.0f} (far from neighbours)"
            for d, v in s[mask].items()]


def _load_balances(con, notes):
    bal = pd.read_sql_query("select date, label, total_value, accounts from balance_snapshots", con)
    bal["date"] = pd.to_datetime(bal["date"])
    close = bal[bal.label == "close"].set_index("date").sort_index()
    opn = bal[bal.label == "open"].set_index("date").sort_index()
    bad_c, bad_o = glitch_mask(close.total_value), glitch_mask(opn.total_value)
    notes += _fmt_glitches(close.total_value, bad_c, "close") + _fmt_glitches(opn.total_value, bad_o, "open")
    close, opn = close[~bad_c], opn[~bad_o]
    eq = close["total_value"].rename("close")
    acct = close["accounts"].dropna().map(json.loads).apply(pd.Series).fillna(0)
    return eq, opn["total_value"].rename("open"), acct


def _load_eod(con, notes, eq_dates=None):
    eod = pd.read_sql_query("select symbol, trade_date, market_value, shares, price, updated_at from eod_values", con)
    eod["trade_date"] = pd.to_datetime(eod["trade_date"])
    # CASH is a pseudo-symbol the app prices with an unrelated ticker (~$72-90): its ``shares`` column is the cash balance in
    # dollars and its market_value (= shares x that bogus price) is meaningless. SWVXX is a money fund (shares == value).
    is_cash = eod.symbol == "CASH"
    eod.loc[is_cash, "market_value"] = eod.loc[is_cash, "shares"]
    is_mm = eod.symbol.isin(CASHLIKE - {"CASH"})
    eod.loc[is_mm, "shares"] = eod.loc[is_mm, "market_value"]
    eod.loc[is_cash | is_mm, "price"] = 1.0
    if (is_cash | is_mm).any():
        notes.append(f"Cash-like symbols ({', '.join(sorted(CASHLIKE))}): price 1.0, zero return. CASH's stored market_value is shares x an "
                     "unrelated ticker price, so its dollar value is taken from its shares column (the cash balance); SWVXX shares = value")
    bad_px = eod.price.fillna(0) <= 0
    bad_dates = sorted(eod.loc[bad_px, "trade_date"].dt.strftime("%Y-%m-%d").unique())
    n_bad = int(bad_px.sum())
    eod.loc[bad_px, ["price", "market_value"]] = np.nan
    sessions, src = nyse_sessions(eod.trade_date.min() - pd.Timedelta(days=10), eod.trade_date.max() + pd.Timedelta(days=5), eq_dates)
    eod, st = redate_eod(eod, sessions)
    notes.append(f"eod_values re-dated to the session whose close each row holds ({src}): {st['moved']} morning-run rows moved to the "
                 f"previous session, {st['same_day']} after-close rows kept, {st['duplicates']} duplicate (symbol, session) rows dropped "
                 f"(latest write wins), {st['dropped_nonsession']} weekend/holiday after-close rows dropped, of {st['n']}")
    if n_bad:
        notes.append(f"Masked {n_bad} eod_values rows with zero/missing price (written on: {', '.join(bad_dates)}); prices forward-filled")
    eod["trade_date"] = eod["session"]
    mv = eod.pivot_table(index="trade_date", columns="symbol", values="market_value", aggfunc="sum").sort_index()
    px = eod.pivot_table(index="trade_date", columns="symbol", values="price", aggfunc="last").sort_index()
    mv = mv[mv.sum(axis=1, min_count=1).notna()]
    day_bad = glitch_mask(mv.sum(axis=1))
    if day_bad.any():
        notes.append("Dropped broken eod days: " + ", ".join(f"{d:%Y-%m-%d}" for d in mv.index[day_bad]))
    mv = mv[~day_bad]
    px = px.reindex(mv.index).ffill()
    sh = eod.pivot_table(index="trade_date", columns="symbol", values="shares", aggfunc="sum").sort_index().reindex(mv.index)
    px, sh, split_notes = adjust_splits(px, sh)
    notes += split_notes
    return mv, px, sh


def _load_analytics(con, notes):
    ah = pd.read_sql_query("select as_of, snapshot_json from analytics_history order by as_of", con)
    an = pd.json_normalize(ah["snapshot_json"].map(json.loads))
    an.index = pd.to_datetime(ah["as_of"])
    if "total_income" in an:                      # the app writes a spurious 0.0 on days its income feed failed
        zero = an["total_income"] == 0
        if zero.any():
            notes.append(f"analytics_history.total_income: {int(zero.sum())} zero values treated as missing "
                         f"({', '.join(f'{d:%Y-%m-%d}' for d in an.index[zero][:6])}{', ...' if zero.sum() > 6 else ''})")
            an.loc[zero, "total_income"] = np.nan
    return an


def _load_signals(con):
    sig = pd.read_sql_query("select as_of, kind, coalesce(symbol,'') symbol, severity from signals_history", con)
    sig["as_of"] = pd.to_datetime(sig["as_of"])
    sig["sev"] = sig.severity.map(SEV_RANK)
    return sig.groupby(["as_of", "kind", "symbol"], as_index=False)["sev"].max()   # dedupe repeated runs per day


def _load_trades(con):
    tx = pd.read_sql_query("select trade_date, symbol, shares, net_amount from realized_trade_txns", con)
    tx["trade_date"] = pd.to_datetime(tx["trade_date"])
    tx = tx[~tx.symbol.isin(["SWVXX"])].copy()
    tx["side"] = np.where(tx.net_amount < 0, "buy", "sell")
    tx["gross"] = tx.net_amount.abs()
    return tx.reset_index(drop=True)


def _load_lots(con, px, notes):
    lots = pd.read_sql_query("select symbol, account, acquired_date, quantity, cost_per_share from lots", con)
    lots["acquired_date"] = pd.to_datetime(lots["acquired_date"], format="mixed")   # table mixes ISO and m/d/yy
    last_px = px.ffill().iloc[-1]
    asof = px.index[-1]
    lots["price"] = lots.symbol.map(last_px)
    unpriced = lots.price.isna()
    if unpriced.any():
        notes.append(f"{unpriced.sum()} tax lots have no eod price (symbols: {', '.join(sorted(lots.symbol[unpriced].unique()))})")
    lots["cost"] = lots.quantity * lots.cost_per_share
    lots["value"] = lots.quantity * lots.price
    lots["unrealized"] = lots.value - lots.cost
    lots["long_term_on"] = lots.acquired_date + pd.DateOffset(years=1) + pd.Timedelta(days=1)
    lots["days_to_LT"] = (lots.long_term_on - asof).dt.days.clip(lower=0)
    lots["term"] = np.where(lots.days_to_LT == 0, "long", "short")
    return lots, asof


def _load_sim(paths: Paths):
    if not paths.sim_db.exists():
        return None
    sc = connect(paths.sim_db)
    q = lambda sql: pd.read_sql_query(sql, sc)
    ports = q("""select p.portfolio_id, p.name, p.is_active, p.seed_capital, p.current_cash,
                        coalesce(sum(h.market_value),0) holdings_value, coalesce(sum(h.total_cost),0) cost,
                        count(h.symbol) positions, min(p.created_at) created
                 from portfolios p left join holdings h on h.portfolio_id = p.portfolio_id and h.total_shares > 0
                 group by p.portfolio_id""")
    divs = q("select portfolio_id, sum(total_amount) dividends from dividends group by 1")
    ntx = q("select portfolio_id, count(*) trades from transactions group by 1")
    ports = ports.merge(divs, how="left").merge(ntx, how="left").fillna({"dividends": 0, "trades": 0})
    ports["total_value"] = ports.current_cash + ports.holdings_value
    ports["return"] = ports.total_value / ports.seed_capital - 1
    return ports


CONV_COLS = ["date", "symbol", "shares", "value", "description"]


def empty_conversions() -> pd.DataFrame:
    return pd.DataFrame({"date": pd.Series(dtype="datetime64[ns]"), "symbol": pd.Series(dtype=object),
                         "shares": pd.Series(dtype=float), "value": pd.Series(dtype=float), "description": pd.Series(dtype=object)})


def conversions_from_rows(rows: pd.DataFrame) -> pd.DataFrame:
    """ACTUAL Roth conversions from ``schwab_transactions`` rows: journals (JOURNALED_SHARES / JOURNAL cash) from rollover_ira
    to roth_ira. Schwab records each journal in BOTH accounts (same date / symbol / shares / value); every journal is counted
    once: per (date, symbol, shares, value) key the larger of the two sides' row counts is kept, so two genuinely identical
    journals on one day are still two conversions. Rows whose raw_json does not say rollover_ira -> roth_ira are ignored."""
    if rows is None or len(rows) == 0:
        return empty_conversions()
    r = rows.copy()
    r = r[r["tx_type"].astype(str).str.upper().str.startswith("JOURNAL")]
    if r.empty:
        return empty_conversions()

    def _route(x):
        try:
            j = json.loads(x) if isinstance(x, str) else {}
        except Exception:
            j = {}
        return str(j.get("from_account", "")), str(j.get("to_account", ""))

    rt = r["raw_json"].map(_route)
    r = r[[a == "rollover_ira" and (t in ("roth_ira", "")) for a, t in rt]]
    if r.empty:
        return empty_conversions()
    val = pd.to_numeric(r["value"], errors="coerce")
    if "price" in r:
        val = val.fillna(pd.to_numeric(r["shares"], errors="coerce") * pd.to_numeric(r["price"], errors="coerce"))
    out = pd.DataFrame({"date": pd.to_datetime(r["tx_date"], errors="coerce"), "symbol": r["symbol"].fillna("").astype(str),
                        "shares": pd.to_numeric(r["shares"], errors="coerce"), "value": val.abs(),
                        "description": r["description"].fillna("").astype(str), "side": r["account_type"].astype(str)})
    out = out.dropna(subset=["date", "value"])
    key = ["date", "symbol", "shares", "value"]
    keep = []
    for _, g in out.groupby(key, dropna=False, sort=False):
        n_side = g["side"].value_counts()
        n = int(n_side.max())
        first_side = n_side.idxmax()
        keep.append(g[g["side"] == first_side].head(n))
    out = pd.concat(keep) if keep else out.iloc[0:0]
    return out[CONV_COLS].sort_values(["date", "symbol", "value"]).reset_index(drop=True)


def conversions_by_year(conv: pd.DataFrame) -> pd.Series:
    """Total converted $ per calendar year (int index), 0-length Series when there are none."""
    if conv is None or len(conv) == 0:
        return pd.Series(dtype=float, name="converted")
    return conv.groupby(conv["date"].dt.year)["value"].sum().rename("converted")


def _load_conversions(con, notes) -> pd.DataFrame:
    """Read-only; absent or empty ``schwab_transactions`` -> empty frame (never raises)."""
    try:
        rows = pd.read_sql_query("select account_type, tx_date, tx_type, symbol, description, shares, price, value, raw_json "
                                 "from schwab_transactions where upper(tx_type) like 'JOURNAL%'", con)
    except Exception:
        notes.append("schwab_transactions table not found: actual Roth conversions unavailable")
        return empty_conversions()
    return conversions_from_rows(rows)


def _load_schwab_first(con):
    try:
        v = con.execute("select min(tx_date) from schwab_transactions").fetchone()[0]
        return pd.Timestamp(v) if v else None
    except Exception:
        return None


def conversion_years(by_year: pd.Series, first_date, years) -> list[tuple[int, float | None]]:
    """[(year, converted $ or None)] for ``years``: None = no transaction data for that year (before ``first_date``), which is
    unknown rather than $0. With no table at all (first_date None) every year is unknown."""
    out = []
    for y in years:
        known = first_date is not None and pd.notna(first_date) and int(y) >= pd.Timestamp(first_date).year
        out.append((int(y), float(by_year.get(int(y), 0.0)) if known else None))
    return out


def _load_tx(path: Path, notes):
    if not path.exists():
        return None
    txr = pd.read_csv(path, dtype=str).fillna("")
    parsed = [parse_tx_date(d) for d in txr["Date"]]
    txr["date"] = pd.to_datetime([p[0] for p in parsed])
    txr["repaired"] = [p[1] for p in parsed]
    txr["amount"] = pd.to_numeric(txr["Amount"].str.replace(",", ""), errors="coerce")
    txr["group"] = txr["Category"].map(CATEGORY_MAP).fillna("Other")
    txr = txr[~txr["Account"].str.lower().str.contains("|".join(SKIP_ACCT))].copy()
    txr["expense"] = -txr.amount            # refunds and sales (e.g. a car sold) net against their group
    txr["tier"] = np.where(txr.group.str.startswith("_"), "",
                           np.where(txr.group.isin(CORE_GROUPS), "core", "discretionary"))
    rep = txr[txr.repaired]
    notes.append(f"{path.name}: {len(txr)} rows, {txr.date.min():%Y-%m-%d} to {txr.date.max():%Y-%m-%d}")
    if len(rep):
        spend_rep = -rep[~rep.group.str.startswith("_")].amount.sum()
        notes.append(f"Repaired {len(rep)} mangled dates (20MM/D/YY), net {'-' if rep.amount.sum() < 0 else ''}${abs(rep.amount.sum()):,.0f} "
                     f"(spending ${spend_rep:,.0f}) that the app currently drops")
    return txr.reset_index(drop=True)


def _inventory(con) -> pd.DataFrame:
    tables = pd.read_sql_query("select name from sqlite_master where type='table' and name not like 'sqlite_%' order by name", con)["name"]
    date_cols = {"balance_snapshots": "date", "eod_values": "trade_date", "analytics_history": "as_of",
                 "signals_history": "as_of", "realized_trade_txns": "trade_date", "lots": "acquired_date",
                 "schwab_transactions": "tx_date"}
    rows = []
    for t in tables:
        r = {"table": t, "rows": int(con.execute(f"select count(*) from {t}").fetchone()[0])}
        if t in date_cols:
            lo, hi = con.execute(f"select min({date_cols[t]}), max({date_cols[t]}) from {t}").fetchone()
            r.update(first=lo, last=hi)
        rows.append(r)
    return pd.DataFrame(rows).set_index("table")


def load(paths: Paths | None = None) -> Bundle:
    """Load and clean everything. All corrections are listed in ``Bundle.notes``."""
    paths = paths or Paths.resolve()
    notes: list[str] = []
    con = connect(paths.db)
    eq, opn, acct = _load_balances(con, notes)
    mv, px, sh = _load_eod(con, notes, eq.index)
    lots, asof = _load_lots(con, px, notes)
    b = Bundle(
        paths=paths, notes=notes, inventory=_inventory(con),
        eq=eq, opn=opn, acct=acct, ret=eq.pct_change().dropna(),
        mv=mv, px=px, sh=sh, an=_load_analytics(con, notes), sig_daily=_load_signals(con),
        trades=_load_trades(con), lots=lots, sim=_load_sim(paths), tx=_load_tx(paths.tx, notes), asof=asof,
        conversions=_load_conversions(con, notes), schwab_tx_first=_load_schwab_first(con),
    )
    if b.sim is None:
        notes.append(f"{paths.sim_db.name} not found next to the database; paper-portfolio section (01 section 8) skipped")
    if b.tx is None:
        notes.append(f"{paths.tx.name} not found; spending notebook (03) has nothing to show")
    from . import style
    style.register("account", sorted(b.acct.columns))
    style.register("symbol", list(b.latest_weights.index))
    return b
