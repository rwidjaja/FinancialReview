"""Spending & cash-flow analysis (notebook 03_spending): cleaning, recurring-payment detection, baselines,
forecast, and the figure builders. Everything takes the ``Bundle`` (``data.load``) or plain DataFrames.

Pipeline::

    cf = cashflow.prepare(b)            # Cashflow: cleaned spend rows, one-off credits, coverage, recurring streams
    cashflow.baseline_spending(b)       # {core, discretionary, total, notes}  <- contract used by other sections
    cashflow.forecast(cf)               # 12-month schedule + seasonal discretionary with a band
    cashflow.fig_*(...)                 # Plotly builders (display with style.show)

Data problems handled (all thresholds are the named constants below):

* **One-off credits.** A large positive amount in an expense category (car sale, big refund, reimbursement) would
  net against spending and can make a month negative. Credits larger than ``ONE_OFF_CREDIT_MIN`` are separated into
  ``Cashflow.oneoffs`` and contribute 0 to spending, *unless* they reverse an earlier charge from the same merchant for
  the same amount within ``REFUND_MATCH_DAYS`` (then they net normally). Small credits always net.
* **Coverage gaps.** Months where spending collapses or housing vanishes are flagged ``gap`` (an account export may be
  missing). Baselines, seasonality and the forecast ignore gap months instead of treating them as "cheap" months.
  The last month is ``partial`` if the data stops before its end.
* **Known quiet periods** (``KNOWN_QUIET``, e.g. travel). The owner has confirmed these months are real: they are
  labelled with their reason (never "coverage gap"), count as covered months with their actual (low / zero) spend, and
  stay in every average, run-rate and the baseline. The automatic detector still runs for all other months.
* **Regime changes.** Recurring payments (merchant, cadence, typical amount) are detected and labelled active / ended;
  an ended stream (the mortgage) is excluded from run-rates.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from . import style
from .data import CORE_GROUPS

# --------------------------------------------------------------------------- thresholds

ONE_OFF_CREDIT_MIN = 500.0      # a credit (negative expense) above this in an expense category is a one-off, not spending
REFUND_MATCH_DAYS = 120         # ... unless it reverses a same-merchant charge of the same amount this recently
REFUND_MATCH_TOL = 0.02         # relative amount tolerance for that match
# Declared quiet periods: (first month, last month, label), inclusive, "YYYY-MM". Owner-confirmed: no spending was
# recorded because of travel, so these are real months (see ``coverage(..., quiet=...)`` to override per call).
KNOWN_QUIET = [("2025-11", "2026-03", "travel")]
GAP_SPEND_FRAC = 0.45           # month spending below this x median month => suspected coverage gap
GAP_HOUSING_FRAC = 0.25         # month housing below this x median housing month => housing payment missing
LOW_COUNT_FRAC = 0.25           # account-month with < this x the account's median count => "low"
PARTIAL_DAYS = 3                # last month is partial if data ends > this many days before month end
REC_AMOUNT_BAND = 0.35          # recurring stream = charges within +-35% of the merchant's median amount
REC_MIN_COVER = 0.6             # ... and that stream must be >= 60% of the merchant's charges
REC_MIN_HITS = 3                # occurrences needed (2 for yearly)
REC_END_GRACE = 2.0             # stream ended if silent > 2 x cadence (+10 days); silent > 1.25 x is only "late"
REC_MIN_AMOUNT = 5.0            # ignore streams with a typical charge below this
REC_CV_MAX_SPARSE = 0.15        # weekly/biweekly/quarterly/semiannual streams must have near-identical amounts
CORE_TRIM = 0.25                # core run-rate uses an interquartile-style mean (home-furnishing months are lumpy)
TRIM = 0.10                     # trimmed-mean fraction (each tail) for robust monthly levels
CORE_WINDOW_MONTHS = 12         # core non-recurring run-rate looks at the last N covered months
SEASON_SHRINK = 3.0             # shrink calendar-month seasonal index toward 1 with this many pseudo-observations
ANOM_Z = 3.5                    # robust z-score for anomalous group-months
ANOM_MIN_MONTH = 300.0          # ... and at least this many dollars above nothing
ANOM_TX_MIN = 1500.0            # a transaction is anomalous if >= this and >= ANOM_TX_MULT x its group's median charge
ANOM_TX_MULT = 8.0

_CADENCES = [("weekly", 7.0, 7), ("biweekly", 14.0, 14), ("monthly", 30.44, "M1"), ("quarterly", 91.31, "M3"),
             ("semiannual", 182.62, "M6"), ("annual", 365.25, "M12")]
_NOISE = {"BPS", "SQ", "TST", "SP", "PAYPAL", "COT", "DEBIT", "POS", "WWW", "COM", "PAID", "CHECK", "PURCHASE", "ONLINE"}


# --------------------------------------------------------------------------- small helpers

def month_start(s: pd.Series) -> pd.Series:
    return s.dt.to_period("M").dt.to_timestamp()


def merchant_key(desc: str, category: str = "") -> str:
    """Normalised merchant: upper-case letters only, noise prefixes (``Bps*``, ``SQ *``) dropped, first two tokens.
    Rent/mortgage payments collapse to one key per payee so card and checking variants of the same payment match."""
    toks = [t for t in re.sub(r"[^A-Z]+", " ", str(desc).upper()).split() if len(t) > 1 and t not in _NOISE]
    if not toks:
        toks = [t for t in re.sub(r"[^A-Z]+", " ", str(desc).upper()).split() if len(t) > 1]
    if not toks:
        return "UNKNOWN"
    if category in ("Rent", "Apartment") and "BILT" in toks:
        return "BILT RENT"
    if category == "Mortgages":
        return " ".join(toks[:2]) + " (MORTGAGE)"
    return " ".join(toks[:2])


def add_merchant(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["merchant"] = [merchant_key(d, c) for d, c in zip(out["Description"], out["Category"])]
    return out


def robust_level(s, trim: float = TRIM) -> float:
    """Trimmed mean of a monthly series (median when < 5 values). 0 for an empty series."""
    v = np.sort(np.asarray(pd.Series(s).dropna(), dtype=float))
    n = len(v)
    if n == 0:
        return 0.0
    if n < 5:
        return float(np.median(v))
    k = max(1, int(np.floor(trim * n)))
    return float(v[k:n - k].mean())


# --------------------------------------------------------------------------- one-off credits

def separate_oneoffs(spend: pd.DataFrame, threshold: float = ONE_OFF_CREDIT_MIN) -> pd.DataFrame:
    """Adds ``expense_adj`` (spending with one-off credits zeroed), ``oneoff_credit`` and ``refund_matched`` flags.

    Needs columns ``date, merchant, expense``. Credits <= -threshold are one-offs unless they reverse an earlier
    same-merchant charge (same amount within ``REFUND_MATCH_TOL`` within ``REFUND_MATCH_DAYS``), which keeps them netting."""
    out = spend.copy() if spend.index.is_unique else spend.reset_index(drop=True)
    out["oneoff_credit"], out["refund_matched"] = False, False
    out["expense_adj"] = out["expense"].astype(float)
    for i in out.index[out["expense"] <= -threshold]:
        r = out.loc[i]
        prior = out[(out["merchant"] == r["merchant"]) & (out["date"] <= r["date"]) &
                    (out["date"] >= r["date"] - pd.Timedelta(days=REFUND_MATCH_DAYS)) & (out["expense"] > 0)]
        if ((prior["expense"] + r["expense"]).abs() <= REFUND_MATCH_TOL * abs(r["expense"])).any():
            out.loc[i, "refund_matched"] = True
        else:
            out.loc[i, ["oneoff_credit", "expense_adj"]] = [True, 0.0]
    return out


def oneoff_table(df: pd.DataFrame) -> pd.DataFrame:
    """What was reclassified: one-off credits (excluded from spending) and large matched refunds (still netted)."""
    t = df[df["oneoff_credit"] | df["refund_matched"]].copy()
    t["treatment"] = np.where(t["oneoff_credit"], "one-off credit (excluded)", "matched refund (nets)")
    t["credit"] = -t["expense"]
    return t.sort_values("date", ascending=False)[["date", "Account", "Description", "Category", "credit", "treatment"]]


# --------------------------------------------------------------------------- coverage / gaps

@dataclass
class Coverage:
    counts: pd.DataFrame      # account x month: transaction counts
    spend: pd.DataFrame       # account x month: adjusted spending $
    status: pd.DataFrame      # account x month: 'ok' | 'low' | 'missing' | 'quiet' (no/low activity in a known quiet period) | 'n/a' (outside the account's active span)
    months: pd.DataFrame      # per month: spend, housing, n_tx, n_accounts, low_spend, no_housing, partial, quiet, quiet_label, gap, covered, reason
    accounts: pd.DataFrame    # per account: first, last, active_months, median_count, stopped_early

    @property
    def gap_months(self) -> list[pd.Timestamp]:
        return list(self.months.index[self.months["gap"]])

    @property
    def quiet_months(self) -> list[pd.Timestamp]:
        """Months inside a declared quiet period (counted as covered, unless partial)."""
        return list(self.months.index[self.months["quiet"]])

    @property
    def covered_months(self) -> list[pd.Timestamp]:
        return list(self.months.index[self.months["covered"]])


def _quiet_labels(idx: pd.DatetimeIndex, quiet) -> pd.Series:
    """Label per month from the declared quiet periods ('' outside them)."""
    out = pd.Series("", index=idx, dtype=object)
    for start, end, label in (KNOWN_QUIET if quiet is None else quiet):
        lo, hi = pd.Timestamp(start).to_period("M").to_timestamp(), pd.Timestamp(end).to_period("M").to_timestamp()
        out[(idx >= lo) & (idx <= hi)] = label
    return out


def coverage(tx: pd.DataFrame, spend: pd.DataFrame, expense_col: str = "expense_adj", quiet=None) -> Coverage:
    """Account x month coverage and month-level gap flags. ``tx`` = all rows (Account, date); ``spend`` = spending rows.
    ``quiet`` = declared quiet periods ``[(first "YYYY-MM", last "YYYY-MM", label)]`` (default ``KNOWN_QUIET``); months in
    them are never ``gap``: they are ``quiet`` and ``covered`` (unless partial)."""
    idx = pd.date_range(month_start(tx["date"]).min(), month_start(tx["date"]).max(), freq="MS")
    tm = month_start(tx["date"])
    counts = tx.groupby(["Account", tm]).size().unstack(fill_value=0).reindex(columns=idx, fill_value=0)
    sm = month_start(spend["date"])
    sp_acc = spend.groupby(["Account", sm])[expense_col].sum().unstack(fill_value=0).reindex(index=counts.index, columns=idx, fill_value=0)
    status = pd.DataFrame("n/a", index=counts.index, columns=idx)
    qlab = _quiet_labels(idx, quiet)
    acc_rows = []
    last_month = idx[-1]
    for a in counts.index:
        c = counts.loc[a]
        act = c[c > 0]
        first, last = act.index.min(), act.index.max()
        med = float(act.median())
        span = (idx >= first) & (idx <= last)
        for m in idx[span]:
            n = c[m]
            st = "missing" if n == 0 else ("low" if med >= 4 and n < LOW_COUNT_FRAC * med else "ok")
            status.loc[a, m] = "quiet" if (st != "ok" and qlab[m] != "") else st      # declared travel etc.: not missing data
        acc_rows.append(dict(account=a, first=first, last=last, active_months=int((c > 0).sum()), median_count=med,
                             stopped_early=(last < last_month)))
    for m in idx[qlab != ""]:                  # declared quiet period (travel): any non-ok cell, incl. cards idle / not yet used, is "quiet"
        status.loc[status[m] != "ok", m] = "quiet"
    mo = pd.DataFrame(index=idx)
    mo["spend"] = spend.groupby(sm)[expense_col].sum().reindex(idx, fill_value=0.0)
    mo["housing"] = spend[spend["group"] == "Housing"].groupby(sm)[expense_col].sum().reindex(idx, fill_value=0.0)
    mo["n_tx"] = counts.sum()
    mo["n_accounts"] = (counts > 0).sum()
    base_s = mo["spend"].median()
    hv = mo["housing"][mo["housing"] > 0]
    base_h = hv.median() if len(hv) >= max(3, len(mo) / 2) else 0.0
    mo["low_spend"] = mo["spend"] < GAP_SPEND_FRAC * base_s
    mo["no_housing"] = (mo["housing"] < GAP_HOUSING_FRAC * base_h) if base_h > 0 else False
    last_day = tx["date"].max()
    mo["partial"] = False
    mo.loc[last_month, "partial"] = (last_month + pd.offsets.MonthEnd(0) - last_day).days > PARTIAL_DAYS
    mo["quiet_label"] = qlab
    mo["quiet"] = mo["quiet_label"] != ""
    mo["gap"] = (mo["low_spend"] | mo["no_housing"]) & ~mo["partial"] & ~mo["quiet"]
    mo["covered"] = ~(mo["gap"] | mo["partial"])
    mo["reason"] = [", ".join(r for r, f in [(f"known quiet period: {x.quiet_label}", x.quiet),
                                             (f"spend < {GAP_SPEND_FRAC:.0%} of median (${base_s:,.0f})", x.low_spend),
                                             ("no housing payment", x.no_housing), ("partial month", x.partial)] if f)
                    for x in mo.itertuples()]
    return Coverage(counts, sp_acc, status, mo, pd.DataFrame(acc_rows).set_index("account"))


# --------------------------------------------------------------------------- recurring payments

def _classify_cadence(gap_days: float):
    for name, days, step in _CADENCES:
        if abs(gap_days - days) <= 0.25 * days:
            return name, days, step
    return None


def detect_recurring(spend: pd.DataFrame, asof=None, data_start=None, expense_col: str = "expense_adj") -> pd.DataFrame:
    """Recurring payments. Needs ``date, merchant, Category, group, Account`` + ``expense_col`` (debits > 0).

    A merchant's *stream* = charges within +-REC_AMOUNT_BAND of its median amount; it must hold >= REC_MIN_COVER of the
    merchant's charges, >= REC_MIN_HITS occurrences (2 yearly) and regular gaps (multiples of the cadence are fine, so
    months lost to a coverage gap don't break it). ``status`` is ``ended`` when silent > REC_END_GRACE x cadence."""
    cols = ["merchant", "category", "group", "tier", "cadence", "cadence_days", "n", "typical", "first_seen", "last_seen",
            "status", "late", "regime", "next_expected", "annual_cost", "missed", "accounts"]
    asof = pd.Timestamp(asof) if asof is not None else spend["date"].max()
    data_start = pd.Timestamp(data_start) if data_start is not None else spend["date"].min()
    rows = []
    for m, g in spend[spend[expense_col] > 0].groupby("merchant"):
        if len(g) < 2:
            continue
        med = g[expense_col].median()
        s = g[(g[expense_col] - med).abs() <= REC_AMOUNT_BAND * med].sort_values("date")
        if len(s) < 2 or len(s) / len(g) < REC_MIN_COVER:
            continue
        gaps = s["date"].diff().dt.days.dropna().to_numpy(dtype=float)
        gaps = gaps[gaps >= 4]                       # same-week duplicates carry no cadence information
        if len(gaps) == 0:
            continue
        cad = _classify_cadence(float(np.median(gaps)))
        if cad is None:
            continue
        name, days, step = cad
        sparse = name in ("weekly", "biweekly", "quarterly", "semiannual")
        if len(s) < (2 if name == "annual" else 5 if name in ("weekly", "biweekly") else 4 if sparse else REC_MIN_HITS):
            continue
        if sparse and s[expense_col].std() > REC_CV_MAX_SPARSE * s[expense_col].mean():
            continue
        if s[expense_col].median() < REC_MIN_AMOUNT:
            continue
        k = np.round(gaps / days)
        regular = ((k >= 1) & (np.abs(gaps - k * days) <= 0.25 * days)).mean()
        if regular < 0.6:
            continue
        first, last = s["date"].iloc[0], s["date"].iloc[-1]
        slots = np.round((s["date"] - first).dt.days / days).astype(int).nunique()
        expected = int(round((last - first).days / days)) + 1
        typical = float(s[expense_col].median())
        ended = (asof - last).days > REC_END_GRACE * days + 10
        late = (not ended) and (asof - last).days > 1.25 * days + 5
        nxt = last + pd.Timedelta(days=days)
        if not ended:
            while nxt <= asof:
                nxt += pd.Timedelta(days=days)
        regime = "stopped" if ended else ("started" if first > data_start + pd.Timedelta(days=90) else "")
        rows.append(dict(merchant=m, category=s["Category"].mode().iat[0], group=s["group"].mode().iat[0],
                         tier="core" if s["group"].mode().iat[0] in CORE_GROUPS else "discretionary",
                         cadence=name, cadence_days=days, n=len(s), typical=typical, first_seen=first, last_seen=last,
                         status="ended" if ended else "active", late=late, regime=regime, next_expected=pd.NaT if ended else nxt,
                         annual_cost=typical * 365.25 / days, missed=max(expected - slots, 0),
                         accounts=", ".join(sorted(s["Account"].str.extract(r"(\d{3,4})\s*$")[0].dropna().unique()))))
    if not rows:
        return pd.DataFrame(columns=cols)
    return pd.DataFrame(rows, columns=cols).sort_values(["status", "annual_cost"], ascending=[True, False]).reset_index(drop=True)


def stream_members(spend: pd.DataFrame, rec: pd.DataFrame, expense_col: str = "expense_adj") -> pd.Series:
    """Per row: the recurring stream (merchant key) the charge belongs to, else ''."""
    out = pd.Series("", index=spend.index)
    for r in rec.itertuples():
        m = (spend["merchant"] == r.merchant) & ((spend[expense_col] - r.typical).abs() <= REC_AMOUNT_BAND * r.typical)
        out[m] = r.merchant
    return out


# --------------------------------------------------------------------------- Cashflow bundle

@dataclass
class Cashflow:
    spend: pd.DataFrame        # b.spend + merchant, expense_adj, oneoff_credit, refund_matched, stream, month, cat_label
    income: pd.DataFrame
    taxes: pd.DataFrame
    oneoffs: pd.DataFrame      # reclassified credits (see oneoff_table)
    cov: Coverage
    rec: pd.DataFrame
    asof: pd.Timestamp
    port_income_m: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))   # app's projected annual income / 12, by month
    port_value: float = float("nan")

    @property
    def months(self) -> pd.DataFrame:
        return self.cov.months


def prepare(b, threshold: float = ONE_OFF_CREDIT_MIN, quiet=None) -> Cashflow:
    """Clean ``b.tx`` into a ``Cashflow``. Pure given the Bundle; nothing is written."""
    sp = separate_oneoffs(add_merchant(b.spend), threshold)
    cov = coverage(b.tx, sp, quiet=quiet)
    asof = b.tx["date"].max()
    rec = detect_recurring(sp, asof=asof, data_start=b.tx["date"].min())
    sp["stream"] = stream_members(sp, rec)
    sp["month"] = month_start(sp["date"])
    sp["cat_label"] = sp["group"] + " › " + sp["Category"]
    pim = pd.Series(dtype=float)
    try:
        ti = b.an["total_income"].replace(0, np.nan).dropna()
        pim = ti.resample("MS").median() / 12
    except Exception:
        pass
    pv = float(b.eq.iloc[-1]) if getattr(b, "eq", None) is not None and len(b.eq) else float("nan")
    return Cashflow(sp, b.income, b.taxes, oneoff_table(sp), cov, rec, asof, pim, pv)


# --------------------------------------------------------------------------- baseline / levels

def _monthly(cf: Cashflow, mask: pd.Series, months: list) -> pd.Series:
    s = cf.spend[mask].groupby("month")["expense_adj"].sum()
    return s.reindex(pd.DatetimeIndex(months), fill_value=0.0)


def _levels(cf: Cashflow) -> dict:
    """Monthly robust levels of non-recurring core / discretionary spending over covered months only."""
    cm = cf.cov.covered_months
    nonrec = cf.spend["stream"] == ""
    core_m = _monthly(cf, nonrec & (cf.spend["tier"] == "core"), cm)
    disc_m = _monthly(cf, nonrec & (cf.spend["tier"] == "discretionary"), cm)
    core_recent = core_m.iloc[-CORE_WINDOW_MONTHS:]
    act = cf.rec[cf.rec["status"] == "active"]
    return dict(core_m=core_m, disc_m=disc_m, core_level=robust_level(core_recent, CORE_TRIM), disc_level=robust_level(disc_m),
                rec_core=float(act.loc[act["tier"] == "core", "annual_cost"].sum()),
                rec_disc=float(act.loc[act["tier"] == "discretionary", "annual_cost"].sum()), core_window=len(core_recent))


def baseline_from(cf: Cashflow) -> dict:
    L = _levels(cf)
    core = L["rec_core"] + 12 * L["core_level"]
    disc = L["rec_disc"] + 12 * L["disc_level"]
    cov, rec = cf.cov, cf.rec
    notes = []
    gm = cov.gap_months
    if gm:
        notes.append(f"Excluded {len(gm)} suspected coverage-gap months from run-rates: "
                     + ", ".join(f"{m:%b %Y}" for m in gm) + " (spending collapsed and/or no housing payment).")
    qm = cov.quiet_months
    if qm:
        lab = ", ".join(sorted({cov.months.loc[m, "quiet_label"] for m in qm}))
        notes.append(f"Included {len(qm)} known quiet month(s) ({lab}: {qm[0]:%b %Y} - {qm[-1]:%b %Y}) at their actual, low spend; "
                     "they are real months, not missing data.")
    pm = list(cov.months.index[cov.months["partial"]])
    if pm:
        notes.append("Excluded partial last month: " + ", ".join(f"{m:%b %Y}" for m in pm) + ".")
    notes.append(f"Run-rates use {len(cov.covered_months)} covered months of {len(cov.months)}.")
    if len(cov.covered_months) < 6:
        notes.append("WARNING: fewer than 6 covered months; baseline is unreliable.")
    ended = rec[rec["status"] == "ended"]
    for r in ended.itertuples():
        notes.append(f"Excluded ended recurring payment: {r.merchant} (${r.typical:,.0f}/{r.cadence}, ${r.annual_cost:,.0f}/yr, "
                     f"last seen {r.last_seen:%b %Y}).")
    act = rec[rec["status"] == "active"]
    for tier, tot in (("core", L["rec_core"]), ("discretionary", L["rec_disc"])):
        a = act[act["tier"] == tier]
        if len(a):
            top = ", ".join(f"{r.merchant} ${r.annual_cost:,.0f}" for r in a.head(4).itertuples())
            notes.append(f"Active recurring {tier}: {len(a)} payments at current run-rate = ${tot:,.0f}/yr (largest: {top}).")
    notes.append(f"Core variable (non-recurring Housing/Utilities/Groceries/Insurance): interquartile-style ({CORE_TRIM:.0%} per tail) monthly mean "
                 f"${L['core_level']:,.0f} over the last {L['core_window']} covered months x 12 = ${12 * L['core_level']:,.0f}/yr.")
    dm = L["disc_m"]
    notes.append(f"Discretionary non-recurring: trimmed ({TRIM:.0%} per tail) monthly mean ${L['disc_level']:,.0f} "
                 f"(plain mean ${dm.mean():,.0f}, median ${dm.median():,.0f}) over {len(dm)} covered months x 12 = ${12 * L['disc_level']:,.0f}/yr; "
                 f"lumpy months (e.g. big trips) are trimmed, so travel is likely understated.")
    n_one = int(cf.spend["oneoff_credit"].sum())
    if n_one:
        notes.append(f"Separated {n_one} one-off credit(s) totalling ${-cf.spend.loc[cf.spend['oneoff_credit'], 'expense'].sum():,.0f} "
                     f"(credits > ${ONE_OFF_CREDIT_MIN:,.0f}); they do not reduce spending.")
    last12 = [m for m in cov.covered_months if m > cov.months.index[-1] - pd.DateOffset(months=12)]
    if last12:
        ttm = cf.spend[cf.spend["month"].isin(last12)]["expense_adj"].sum() * 12 / len(last12)
        notes.append(f"For comparison, actual covered-month spending of the last 12 months annualises to ${ttm:,.0f}; the baseline is lower "
                     f"because one-off purchases (furnishing, trips, a $10K check) are damped rather than extrapolated.")
    notes.append("Taxes, income and retirement/brokerage accounts are not spending. Large one-off debits are not removed, "
                 "only damped by the trimmed mean.")
    return dict(core=float(core), discretionary=float(disc), total=float(core + disc), notes=notes)


def trailing_spending(cf: Cashflow, months: int = 12) -> dict:
    """ACTUAL (not normalised) spending of the last ``months`` calendar months, covered months only, annualised:
    ``dict(core, discretionary, total, n_months, notes)``. One-off purchases are included as they happened, so this is
    the upper reference next to ``baseline_from``'s damped figure. Coverage-gap/partial months are skipped."""
    cm = [m for m in cf.cov.covered_months if m > cf.cov.months.index[-1] - pd.DateOffset(months=months)]
    if not cm:
        return dict(core=0.0, discretionary=0.0, total=0.0, n_months=0, notes=["No covered months in the trailing window."])
    d = cf.spend[cf.spend["month"].isin(cm)]
    g = d.groupby("tier")["expense_adj"].sum() * (12 / len(cm))
    core, disc = float(g.get("core", 0.0)), float(g.get("discretionary", 0.0))
    return dict(core=core, discretionary=disc, total=core + disc, n_months=len(cm),
                notes=[f"Actual spending in {len(cm)} covered month(s) of the last {months} ({cm[0]:%b %Y} - {cm[-1]:%b %Y}), annualised x{12 / len(cm):.2f}; "
                       "includes one-offs, excludes gap months, taxes and income."])


def baseline_spending(b) -> dict:
    """Normalised ANNUAL spending for planning: ``dict(core, discretionary, total, notes)`` (floats and list[str]).

    core = active recurring core payments at their current amounts (ended ones such as the mortgage excluded)
           + robust monthly level of other core spending x 12 (last 12 covered months).
    discretionary = robust (trimmed-mean) monthly level of discretionary spending x 12 over covered months only, plus
           active recurring discretionary payments. One-off credits and coverage-gap months never enter. See ``notes``."""
    if getattr(b, "tx", None) is None or b.spend is None or b.spend.empty:
        return dict(core=0.0, discretionary=0.0, total=0.0, notes=["No transactions loaded."])
    return baseline_from(prepare(b))


def burn_kpis(cf: Cashflow, base: dict | None = None) -> dict:
    base = base or baseline_from(cf)
    cm = cf.cov.covered_months
    last12 = [m for m in cm if m > cf.cov.months.index[-1] - pd.DateOffset(months=12)]
    ttm = cf.spend[cf.spend["month"].isin(last12)]["expense_adj"].sum() * (12 / len(last12)) if last12 else np.nan
    pi = cf.port_income_m.iloc[-1] * 12 if len(cf.port_income_m) else np.nan
    return dict(monthly_runrate=base["total"] / 12, annual=base["total"], pct_core=base["core"] / base["total"] if base["total"] else np.nan,
                withdrawal_rate=base["total"] / cf.port_value if cf.port_value else np.nan, ttm_covered_annualised=ttm,
                portfolio_income=pi, income_coverage=pi / base["total"] if base["total"] and pd.notna(pi) else np.nan,
                gap_months=len(cf.cov.gap_months), oneoff_credits=float(-cf.spend.loc[cf.spend["oneoff_credit"], "expense"].sum()))


def kpi_html(k: dict) -> str:
    cards = [("Monthly run-rate", style.usd(k["monthly_runrate"]), "normalised, covered months"),
             ("Annual baseline", style.usd(k["annual"]), "what planning should use"),
             ("Core share", f"{k['pct_core']:.0%}", "housing, utilities, groceries, insurance"),
             ("Withdrawal rate", f"{k['withdrawal_rate']:.2%}", "baseline / portfolio value"),
             ("Portfolio income covers", f"{k['income_coverage']:.0%}" if pd.notna(k["income_coverage"]) else "n/a", "app's projected income / baseline"),
             ("Gap months ignored", f"{k['gap_months']}", "suspected missing data"),
             ("One-off credits", style.usd(k["oneoff_credits"]), "kept out of spending")]
    html = "".join(f"<div style='flex:1 1 150px;border:1px solid #e5e7eb;border-radius:8px;padding:10px 12px;background:#fafafa'>"
                   f"<div style='color:#6b7280;font-size:12px'>{t}</div><div style='font-size:24px;font-weight:600;color:#1f2937'>{v}</div>"
                   f"<div style='color:#9ca3af;font-size:11px'>{s}</div></div>" for t, v, s in cards)
    return f"<div style='display:flex;flex-wrap:wrap;gap:10px;margin:6px 0'>{html}</div>"


# --------------------------------------------------------------------------- seasonality / forecast / anomalies

def seasonal_index(cf: Cashflow) -> pd.DataFrame:
    """Calendar-month index for non-recurring discretionary spend (covered months only). ``idx`` is shrunk toward 1 by
    SEASON_SHRINK pseudo-observations (1-2 observations per month is thin) and normalised to mean 1."""
    d = _levels(cf)["disc_m"]
    tab = d.groupby(d.index.month).agg(["mean", "count"]).reindex(range(1, 13))
    tab["count"] = tab["count"].fillna(0)
    overall = d.mean() if len(d) else 1.0
    raw = (tab["mean"] / overall).fillna(1.0) if overall else pd.Series(1.0, index=tab.index)
    idx = (tab["count"] * raw + SEASON_SHRINK) / (tab["count"] + SEASON_SHRINK)
    return pd.DataFrame({"mean": tab["mean"], "n": tab["count"].astype(int), "raw": raw, "idx": idx / idx.mean()})


def _step(step):
    return pd.DateOffset(days=step) if isinstance(step, int) else pd.DateOffset(months=int(step[1:]))


def forecast(cf: Cashflow, horizon: int = 12) -> pd.DataFrame:
    """Monthly forecast. Columns: recurring_core, recurring_disc (scheduled from next_expected), core_var, disc (level x
    seasonal index), total, lo, hi. Band = per-month 10th-90th percentile spread of historical non-recurring spending."""
    L = _levels(cf)
    last = cf.cov.months.index[-1]
    start = last + pd.DateOffset(months=1)      # always the month after the data ends (a partial last month is not forecast)
    months = pd.date_range(start, periods=horizon, freq="MS")
    out = pd.DataFrame(0.0, index=months, columns=["recurring_core", "recurring_disc"])
    for r in cf.rec[cf.rec["status"] == "active"].itertuples():
        step = next(s for n, _, s in _CADENCES if n == r.cadence)
        d, col = r.next_expected, "recurring_core" if r.tier == "core" else "recurring_disc"
        while d < months[0]:
            d = d + _step(step)
        while d < months[-1] + pd.DateOffset(months=1):
            out.loc[d.to_period("M").to_timestamp(), col] += r.typical
            d = d + _step(step)
    si = seasonal_index(cf)["idx"]
    out["core_var"] = L["core_level"]
    out["disc"] = L["disc_level"] * si.reindex(months.month).to_numpy()
    out["total"] = out[["recurring_core", "recurring_disc", "core_var", "disc"]].sum(axis=1)
    hist = (L["core_m"] + L["disc_m"])
    if len(hist) >= 4:
        lo_sp, hi_sp = hist.median() - hist.quantile(0.10), hist.quantile(0.90) - hist.median()
    else:
        lo_sp = hi_sp = 0.0
    out["lo"] = (out["total"] - lo_sp).clip(lower=out["recurring_core"] + out["recurring_disc"])
    out["hi"] = out["total"] + hi_sp
    return out


def anomalies(cf: Cashflow) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(group-months far above the group's robust baseline, individual charges far above their group's usual charge).
    Gap months are not used to form baselines."""
    sp, cm = cf.spend, cf.cov.covered_months
    gm = sp[sp["month"].isin(cm) & (sp["stream"] == "")].groupby(["group", "month"])["expense_adj"].sum().unstack(fill_value=0).reindex(columns=cm, fill_value=0)
    rows = []
    for g, r in gm.iterrows():
        med = r.median()
        mad = (r - med).abs().median()
        scale = 1.4826 * max(mad, 0.1 * abs(med), 50.0)
        for m, v in r.items():
            z = (v - med) / scale
            if z >= ANOM_Z and v >= ANOM_MIN_MONTH:
                rows.append(dict(month=m, group=g, amount=v, typical=med, excess=v - med, z=z))
    mon = pd.DataFrame(rows, columns=["month", "group", "amount", "typical", "excess", "z"]).sort_values("excess", ascending=False)
    deb = sp[sp["expense_adj"] > 0]
    med_tx = deb.groupby("group")["expense_adj"].transform("median")
    tx = deb[(deb["expense_adj"] >= ANOM_TX_MIN) & (deb["expense_adj"] >= ANOM_TX_MULT * med_tx) & (deb["stream"] == "")]
    tx = tx.assign(typical=med_tx[tx.index]).sort_values("expense_adj", ascending=False)
    return mon.reset_index(drop=True), tx[["date", "Account", "Description", "Category", "group", "expense_adj", "typical"]].reset_index(drop=True)


def top_merchants(df: pd.DataFrame, n: int = 15, col: str = "expense_adj") -> pd.DataFrame:
    t = df.groupby("merchant").agg(total=(col, "sum"), charges=(col, "size"), avg=(col, "mean"),
                                   first=("date", "min"), last=("date", "max"), category=("Category", lambda s: s.mode().iat[0]))
    t["share"] = t["total"] / t["total"].sum() if t["total"].sum() else 0
    return t.sort_values("total", ascending=False).head(n)


def yoy_like_for_like(cf: Cashflow) -> pd.DataFrame:
    """Per group: covered months of the latest year vs the same calendar months a year earlier, only where both are covered."""
    cm = set(cf.cov.covered_months)
    cur = [m for m in sorted(cm) if m > cf.cov.months.index[-1] - pd.DateOffset(months=12) and (m - pd.DateOffset(years=1)) in cm]
    if not cur:
        return pd.DataFrame(columns=["this year", "prior year", "delta"])
    prev = [m - pd.DateOffset(years=1) for m in cur]
    s = cf.spend
    a = s[s["month"].isin(cur)].groupby("group")["expense_adj"].sum()
    p = s[s["month"].isin(prev)].groupby("group")["expense_adj"].sum()
    t = pd.DataFrame({"this year": a, "prior year": p}).fillna(0)
    t["delta"] = t["this year"] - t["prior year"]
    t.attrs["months"] = cur
    return t.sort_values("this year", ascending=False)


# --------------------------------------------------------------------------- figures

def _shade_gaps(fig, cf: Cashflow, row=None, col=None):
    """Shade runs of suspected-gap / partial months in red and known quiet periods (e.g. travel) in blue with their label
    (runs are merged, so no seams) and fit the x range to the data months."""
    mo = cf.cov.months
    kw = dict(row=row, col=col) if row else {}

    def runs_of(flagged):
        runs, cur = [], []
        for m in flagged:
            if cur and (m - cur[-1]).days > 31:
                runs.append(cur); cur = []
            cur.append(m)
        if cur:
            runs.append(cur)
        return runs

    for r in runs_of(list(mo.index[mo["gap"] | mo["partial"]])):
        fig.add_vrect(x0=r[0] - pd.Timedelta(days=15), x1=r[-1] + pd.Timedelta(days=15), fillcolor=style.NEG, opacity=0.10,
                      line_width=0, layer="below", **kw)
    for r in runs_of(list(mo.index[mo["quiet"]])):
        fig.add_vrect(x0=r[0] - pd.Timedelta(days=15), x1=r[-1] + pd.Timedelta(days=15), fillcolor=style.ACCENT, opacity=0.08,
                      line_width=0, layer="below", annotation_text=mo.loc[r[0], "quiet_label"], annotation_position="top left",
                      annotation_font=dict(size=11, color=style.ACCENT), **kw)
    fig.update_xaxes(range=[mo.index[0] - pd.Timedelta(days=20), mo.index[-1] + pd.Timedelta(days=20)], **kw)


def fig_monthly(cf: Cashflow, df: pd.DataFrame, title: str = "Monthly spending by group") -> go.Figure:
    """Stacked monthly bars (one-off credits excluded). Red = suspected coverage gaps / partial month, blue = known quiet period."""
    mo = df.groupby(["month", "group"])["expense_adj"].sum().unstack(fill_value=0)
    mo = mo[mo.sum().sort_values(ascending=False).index]
    tot = mo.sum(axis=1)
    fig = style.new_fig()
    for g in mo.columns:
        fig.add_bar(x=mo.index, y=mo[g], name=g, marker_color=style.color("group", g), hovertemplate="%{y:$,.0f}")
    fig.add_scatter(x=tot.index, y=mo.clip(lower=0).sum(axis=1), mode="text", text=[style.usd(v) for v in tot], textposition="top center",
                    textfont=dict(size=11, color=style.INK), showlegend=False, hoverinfo="skip")
    fig.update_layout(barmode="stack", bargap=0.2)
    _shade_gaps(fig, cf)
    fig.update_xaxes(tickformat="%b %y", dtick="M1" if len(mo) <= 26 else "M3", tickangle=-45)
    style.usd_axis(fig)
    if len(mo):
        fig.update_yaxes(range=[min(0, mo.clip(upper=0).sum(axis=1).min() * 1.15), max(mo.clip(lower=0).sum(axis=1).max() * 1.12, 1)])
    return style.finalize(fig, title + " (red = suspected missing data, blue = known quiet period)", height=560)


def fig_coverage(cf: Cashflow) -> go.Figure:
    """Account x month heatmap (cell = transaction count; colour = status) over a monthly adjusted-spend bar strip."""
    cov = cf.cov
    code = {"n/a": 0, "missing": 1, "low": 2, "ok": 3, "quiet": 4}
    z = cov.status.replace(code).astype(int)
    qlab = cov.months["quiet_label"]
    txt = cov.counts.where(cov.status != "n/a").map(lambda v: "" if pd.isna(v) else str(int(v)))
    hov = txt.copy()
    for m in txt.columns:
        isq = (cov.status[m] == "quiet").to_numpy()
        if isq.any():
            txt.loc[isq, m] = qlab[m]                       # "travel" instead of a red 0
            hov.loc[isq, m] = [f"{n} transactions ({qlab[m]}, known quiet period)" for n in cov.counts.loc[isq, m]]
    hov = hov.map(lambda t: t if "(" in t or t == "" else f"{t} transactions")
    names = [re.sub(r"\s*-?\s*Ending in\s*", " ..", a).replace("World Elite Mastercard", "MC") for a in z.index]
    fig = style.new_fig(2, 1, shared_x=True, row_heights=[0.62, 0.38], vspace=0.07)
    cs = [[0, "#f3f4f6"], [0.2, "#f3f4f6"], [0.2, "#fecaca"], [0.4, "#fecaca"], [0.4, "#fde68a"], [0.6, "#fde68a"],
          [0.6, "#bfdbfe"], [0.8, "#bfdbfe"], [0.8, "#c7d2fe"], [1, "#c7d2fe"]]
    fig.add_trace(go.Heatmap(z=z.to_numpy(), x=z.columns, y=names, text=txt.to_numpy(), customdata=hov.to_numpy(), texttemplate="%{text}",
                             zmin=0, zmax=4, colorscale=cs, showscale=False, xgap=2, ygap=2,
                             hovertemplate="%{y}<br>%{x|%b %Y}: %{customdata}<extra></extra>"), row=1, col=1)
    mo = cov.months
    colors = [style.NEG if g else (style.MUTED if p else ("#93c5fd" if q else style.ACCENT)) for g, p, q in zip(mo["gap"], mo["partial"], mo["quiet"])]
    fig.add_bar(x=mo.index, y=mo["spend"], marker_color=colors, showlegend=False, hovertemplate="%{y:$,.0f}<extra></extra>", row=2, col=1)
    flagged = mo[mo["gap"]]
    if len(flagged):
        fig.add_scatter(x=flagged.index, y=flagged["spend"], mode="text", text=["gap?"] * len(flagged), textposition="top center",
                        textfont=dict(color=style.NEG, size=11), showlegend=False, hoverinfo="skip", row=2, col=1)
    quiet = mo[mo["quiet"]]
    if len(quiet):
        fig.add_scatter(x=quiet.index, y=quiet["spend"], mode="text", text=quiet["quiet_label"], textposition="top center",
                        textfont=dict(color=style.ACCENT, size=11), showlegend=False, hoverinfo="skip", row=2, col=1)
    style.usd_axis(fig, row=2, col=1)
    fig.update_yaxes(autorange="reversed", showgrid=False, row=1, col=1)
    fig.update_xaxes(tickformat="%b %y", dtick="M1", tickangle=-45, row=2, col=1)
    fig.update_layout(hovermode="closest")
    fig.add_annotation(text="Cell = transactions. <span style='color:#dc2626'>red</span> missing, "
                            "<span style='color:#b45309'>amber</span> low, blue ok, <span style='color:#4338ca'>indigo</span> known quiet period (e.g. travel), "
                            "grey outside the account's active span. "
                            "Bars: monthly spending (red = suspected gap, light blue = known quiet period such as travel)", xref="paper", yref="paper", x=0, y=1.04, showarrow=False,
                       xanchor="left", font=dict(size=12, color=style.MUTED))
    return style.finalize(fig, "Data coverage: account x month", height=int(max(520, 220 + 36 * len(z) + 200)), legend=False)


def period_months(cf: Cashflow) -> dict[str, list]:
    """Selectable Sankey periods: label -> list of month starts."""
    mo = cf.cov.months
    idx = list(mo.index)
    out = {"All data": idx, "Covered months only": cf.cov.covered_months,
           "Last 12 months": idx[-12:], "Last 6 months": idx[-6:], "Last 3 months": idx[-3:]}
    for y in sorted({m.year for m in idx}):
        out[str(y)] = [m for m in idx if m.year == y]
    return out


def sankey_flows(cf: Cashflow, months: list) -> dict:
    """Income sources -> Cash in -> (spending groups, taxes, net saved) for ``months``; a deficit is shown as a draw."""
    ms = set(months)
    inc = cf.income[month_start(cf.income["date"]).isin(ms)]
    src = inc.groupby("Category")["amount"].sum()
    src = src[src > 0]
    oo = cf.spend[cf.spend["oneoff_credit"] & cf.spend["month"].isin(ms)]
    oneoff = float(-oo["expense"].sum())
    sp = cf.spend[cf.spend["month"].isin(ms)].groupby("group")["expense_adj"].sum()
    sp = sp[sp > 0].sort_values(ascending=False)
    tax = float(-cf.taxes[month_start(cf.taxes["date"]).isin(ms)]["amount"].sum())
    return dict(sources=src.to_dict(), oneoff=oneoff, spend=sp.to_dict(), taxes=max(tax, 0.0))


def fig_sankey(cf: Cashflow, months: list, label: str = "") -> go.Figure:
    f = sankey_flows(cf, months)
    nodes, colors, links = [], [], []

    def node(name, color):
        if name not in nodes:
            nodes.append(name); colors.append(color)
        return nodes.index(name)

    hub = node("Cash in", "#9ca3af")
    inflow = 0.0
    for k, v in f["sources"].items():
        links.append((node(k, "#86bc86"), hub, v, "#86bc86")); inflow += v
    if f["oneoff"] > 0:
        links.append((node("One-off credits", "#bab0ac"), hub, f["oneoff"], "#bab0ac")); inflow += f["oneoff"]
    outflow = sum(f["spend"].values()) + f["taxes"]
    if outflow > inflow:
        links.append((node("Drawn from savings / portfolio", style.NEG), hub, outflow - inflow, style.NEG))
    for g, v in f["spend"].items():
        links.append((hub, node(g, style.color("group", g)), v, style.color("group", g)))
    if f["taxes"] > 0:
        links.append((hub, node("Taxes", "#7f1d1d"), f["taxes"], "#7f1d1d"))
    if inflow > outflow:
        links.append((hub, node("Net saved", style.POS), inflow - outflow, style.POS))
    labels = []
    for i, n in enumerate(nodes):
        v = sum(v for s, t, v, _ in links if t == i) or sum(v for s, t, v, _ in links if s == i)
        labels.append(f"{n}  {style.usd(v)}")
    fig = go.Figure(go.Sankey(
        arrangement="snap", node=dict(label=labels, color=colors, pad=18, thickness=18, line=dict(width=0)),
        link=dict(source=[l[0] for l in links], target=[l[1] for l in links], value=[l[2] for l in links],
                  color=[style.rgba(l[3], 0.35) for l in links])))
    gaps = [m for m in months if m in set(cf.cov.gap_months)]
    sub = f" | includes {len(gaps)} suspected gap month(s), so inflows/outflows may be incomplete" if gaps else ""
    qn = [m for m in months if m in set(cf.cov.quiet_months)]
    sub += f" | includes {len(qn)} known quiet month(s) (real, low spend)" if qn else ""
    net = inflow - outflow
    return style.finalize(fig, f"Where the money went: {label or 'period'} ({len(months)} months, net {style.usd(net, signed=True)}){sub}",
                          height=560, legend=False)


def fig_seasonality(cf: Cashflow) -> go.Figure:
    """Left: monthly non-recurring spending by calendar month, one line per year (gap months blank). Right: shrunk seasonal index."""
    L = _levels(cf)
    tot = (L["core_m"] + L["disc_m"])
    full = tot.reindex(cf.cov.months.index)          # NaN for gap / partial months
    si = seasonal_index(cf)
    mn = pd.date_range("2000-01-01", periods=12, freq="MS").strftime("%b")
    fig = style.new_fig(1, 2, titles=["Non-recurring spending by calendar month", "Seasonal index (discretionary)"], col_widths=[0.62, 0.38], hspace=0.12)
    for i, (y, g) in enumerate(full.groupby(full.index.year)):
        fig.add_scatter(x=[mn[m - 1] for m in g.index.month], y=g.values, mode="lines+markers", name=str(y), connectgaps=False,
                        line=dict(width=2.5, color=style.CATEGORICAL[i]), hovertemplate="%{y:$,.0f}", row=1, col=1)
    fig.add_bar(x=mn, y=si["idx"], showlegend=False, marker_color=[style.ACCENT if n else "#cbd5e1" for n in si["n"]],
                text=[f"n={n}" for n in si["n"]], textposition="outside", cliponaxis=False,
                hovertemplate="index %{y:.2f}<extra></extra>", row=1, col=2)
    fig.add_hline(y=1, line_dash="dot", line_color=style.MUTED, row=1, col=2)
    style.usd_axis(fig, row=1, col=1)
    fig.update_yaxes(tickformat=".1f", row=1, col=2)
    fig.update_xaxes(categoryorder="array", categoryarray=list(mn))
    fig.update_layout(hovermode="x unified")
    return style.finalize(fig, "Seasonality (only 1-2 observations per month: index is shrunk toward 1)", height=500)


def fig_trends(cf: Cashflow, top: int = 6) -> go.Figure:
    """Rolling 3-month average by group over covered months (lines break where data is missing)."""
    s = cf.spend[cf.spend["month"].isin(cf.cov.covered_months)]
    mo = s.groupby(["month", "group"])["expense_adj"].sum().unstack(fill_value=0).reindex(cf.cov.months.index)
    mo.loc[~cf.cov.months["covered"]] = np.nan
    roll = mo.rolling(3, min_periods=2).mean()
    groups = mo.sum().sort_values(ascending=False).index[:top]
    fig = style.new_fig()
    for g in groups:
        fig.add_scatter(x=roll.index, y=roll[g], name=g, mode="lines+markers", connectgaps=False,
                        line=dict(color=style.color("group", g), width=2.5), marker=dict(size=5), hovertemplate="%{y:$,.0f}")
    _shade_gaps(fig, cf)
    fig.update_xaxes(tickformat="%b %y", dtick="M2", tickangle=-45)
    style.usd_axis(fig)
    return style.finalize(fig, f"Category trends: rolling 3-month average, top {top} groups (red = gap, blue = known quiet)", height=520)


def fig_yoy(cf: Cashflow) -> go.Figure | None:
    t = yoy_like_for_like(cf)
    if t.empty:
        return None
    t = t.sort_values("this year")
    fig = style.new_fig()
    fig.add_bar(y=t.index, x=t["prior year"], orientation="h", name="Same months, a year earlier", marker_color="#bab0ac", hovertemplate="%{x:$,.0f}")
    fig.add_bar(y=t.index, x=t["this year"], orientation="h", name="Latest 12 months (matched months only)", marker_color=style.ACCENT, hovertemplate="%{x:$,.0f}")
    fig.update_layout(barmode="group", hovermode="y unified")
    style.usd_axis(fig, "x"); fig.update_yaxes(showgrid=False)
    n = len(t.attrs.get("months", []))
    return style.finalize(fig, f"Year over year, like-for-like ({n} months covered in both years)", height=int(max(480, 170 + 46 * len(t))))


def fig_anomalies(cf: Cashflow) -> go.Figure:
    mon, tx = anomalies(cf)
    deb = cf.spend[(cf.spend["expense_adj"] >= 100) & (cf.spend["stream"] == "")]
    fig = style.new_fig()
    fig.update_layout(hovermode="closest")
    fig.add_scatter(x=deb["date"], y=deb["expense_adj"], mode="markers", name="Non-recurring charges >= $100", marker=dict(size=5, color="#cbd5e1"),
                    customdata=deb[["Description", "Category"]].to_numpy(), hovertemplate="%{customdata[0]} (%{customdata[1]})<br>%{x|%b %d %Y}: %{y:$,.0f}<extra></extra>")
    if len(tx):
        pos = ["top center", "bottom center"] * len(tx)
        fig.add_scatter(x=tx["date"], y=tx["expense_adj"], mode="markers+text", name="Unusually large", textposition=pos[:len(tx)],
                        text=[f"{d[:16]} {style.usd(v)}" for d, v in zip(tx["Description"], tx["expense_adj"])], textfont=dict(size=10),
                        marker=dict(size=10, color=style.NEG, line=dict(color="white", width=1)), cliponaxis=False,
                        hovertemplate="%{text}<extra></extra>")
    _shade_gaps(fig, cf)
    style.usd_axis(fig)
    fig.update_yaxes(range=[0, max(deb["expense_adj"].max() * 1.15, 1)])
    fig.update_xaxes(tickformat="%b %y", dtick="M2", tickangle=-45)
    return style.finalize(fig, f"Unusually large charges (>= {style.usd(ANOM_TX_MIN)} and >= {ANOM_TX_MULT:g}x the group's usual charge)", height=560)


def fig_recurring(cf: Cashflow, top: int = 22) -> go.Figure:
    rec = cf.rec.sort_values("annual_cost", ascending=False).head(top).iloc[::-1]
    sp = cf.spend
    fig = style.new_fig()
    fig.update_layout(hovermode="closest")
    labels = []
    for r in rec.itertuples():
        col = style.POS if r.status == "active" else style.MUTED
        end = cf.asof if r.status == "active" else r.last_seen
        lab = f"{r.merchant.title()}  ${r.typical:,.0f}/{r.cadence[:2] if r.cadence != 'monthly' else 'mo'}"
        labels.append(lab)
        fig.add_scatter(x=[r.first_seen, end], y=[lab, lab], mode="lines", line=dict(color=col, width=3), showlegend=False, hoverinfo="skip")
        m = sp[sp["stream"] == r.merchant]
        fig.add_scatter(x=m["date"], y=[lab] * len(m), mode="markers", marker=dict(size=7, color=col), showlegend=False,
                        hovertemplate=f"{lab}<br>%{{x|%b %d %Y}}<extra></extra>")
    fig.add_scatter(x=[None], y=[None], mode="lines", name="Active", line=dict(color=style.POS, width=3))
    fig.add_scatter(x=[None], y=[None], mode="lines", name="Ended", line=dict(color=style.MUTED, width=3))
    _shade_gaps(fig, cf)
    fig.update_yaxes(showgrid=True, categoryorder="array", categoryarray=labels)
    fig.update_xaxes(tickformat="%b %y", dtick="M2", tickangle=-45)
    return style.finalize(fig, "Recurring payments: first to last seen (red = coverage gap, blue = known quiet period)", height=int(max(460, 170 + 26 * len(rec))))


def fig_forecast(cf: Cashflow, fc: pd.DataFrame | None = None, base: dict | None = None) -> go.Figure:
    fc = forecast(cf) if fc is None else fc
    base = base or baseline_from(cf)
    L = _levels(cf)
    hist = cf.spend.groupby("month")["expense_adj"].sum().reindex(cf.cov.months.index)
    hist[~cf.cov.months["covered"]] = np.nan          # gap / partial months are blank, not "cheap"
    hist = hist.iloc[-8:]
    fig = style.new_fig()
    parts = [("recurring_core", "Recurring core (scheduled)", style.color("tier", "core")), ("core_var", "Other core (run-rate)", "#a6bddb"),
             ("recurring_disc", "Recurring discretionary", "#e6a35c"), ("disc", "Discretionary (seasonal)", style.color("tier", "discretionary"))]
    for c, n, col in parts:
        fig.add_bar(x=fc.index, y=fc[c], name=n, marker_color=col, hovertemplate="%{y:$,.0f}")
    fig.add_scatter(x=fc.index, y=fc["hi"], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip")
    fig.add_scatter(x=fc.index, y=fc["lo"], mode="lines", line=dict(width=0), fill="tonexty", fillcolor="rgba(31,41,55,0.12)",
                    name="10-90% band (non-recurring)", hoverinfo="skip")
    fig.add_scatter(x=fc.index, y=fc["total"], mode="lines+markers+text", name="Forecast total", line=dict(color=style.INK, width=2),
                    text=[style.usd(v) for v in fc["total"]], textposition="top center", textfont=dict(size=10), hovertemplate="%{y:$,.0f}")
    fig.add_scatter(x=hist.index, y=hist.values, mode="lines+markers", connectgaps=False, name="Actual (covered months)", line=dict(color=style.MUTED, dash="dot"),
                    marker=dict(size=5), hovertemplate="%{y:$,.0f}")
    fig.update_layout(barmode="stack", bargap=0.25)
    fig.update_xaxes(tickformat="%b %y", dtick="M1", tickangle=-45)
    style.usd_axis(fig)
    return style.finalize(fig, f"12-month forecast: {style.usd(fc['total'].sum())} (annual baseline {style.usd(base['total'])})".replace("$", "&#36;"), height=560)


def income_coverage(cf: Cashflow) -> pd.DataFrame:
    """Monthly: rolling-3 spending (covered months), portfolio income per month, coverage ratio."""
    mo = cf.cov.months
    sp = cf.spend.groupby("month")["expense_adj"].sum().reindex(mo.index)
    sp[~mo["covered"]] = np.nan
    out = pd.DataFrame({"spend": sp.rolling(3, min_periods=2).mean(), "income": cf.port_income_m.reindex(mo.index)})
    out["coverage"] = out["income"] / out["spend"]
    return out


def fig_income_coverage(cf: Cashflow, base: dict | None = None) -> go.Figure:
    t = income_coverage(cf)
    fig = style.new_fig(2, 1, shared_x=True, row_heights=[0.62, 0.38], vspace=0.1)
    fig.add_scatter(x=t.index, y=t["income"], name="Portfolio income / month (app projection)", mode="lines+markers",
                    line=dict(color=style.POS, width=2.5), marker=dict(size=5), hovertemplate="%{y:$,.0f}", row=1, col=1)
    fig.add_scatter(x=t.index, y=t["spend"], name="Spending, rolling 3-mo (covered)", mode="lines+markers", connectgaps=False,
                    line=dict(color=style.NEG, width=2.5), marker=dict(size=5), hovertemplate="%{y:$,.0f}", row=1, col=1)
    if base:
        fig.add_hline(y=base["total"] / 12, line_dash="dash", line_color=style.INK, row=1, col=1,
                      annotation_text=f"baseline {style.usd(base['total'] / 12)}/mo", annotation_position="top left")
    fig.add_bar(x=t.index, y=t["coverage"], showlegend=False, marker_color=[style.POS if (v or 0) >= 1 else style.NEG for v in t["coverage"]],
                hovertemplate="%{y:.0%}", row=2, col=1)
    fig.add_hline(y=1, line_dash="dot", line_color=style.MUTED, row=2, col=1)
    style.usd_axis(fig, row=1, col=1); style.pct_axis(fig, row=2, col=1)
    fig.update_xaxes(tickformat="%b %y", dtick="M2", tickangle=-45, row=2, col=1)
    _shade_gaps(fig, cf, 1, 1); _shade_gaps(fig, cf, 2, 1)
    return style.finalize(fig, f"Does portfolio income cover spending? (app projection recorded since {t['income'].first_valid_index():%b %Y})", height=620)


def drill_figure(df: pd.DataFrame, group: str | None, category: str | None, merchant: str | None) -> tuple[go.Figure, pd.DataFrame, str]:
    """Drill chain group -> category -> merchant. Returns (figure, filtered transactions, level label).
    Left panel = breakdown one level below the selection; right = top merchants (or the merchant's monthly history)."""
    d = df
    if group:
        d = d[d["group"] == group]
    if category:
        d = d[d["cat_label"] == category]
    if merchant:
        d = d[d["merchant"] == merchant]
    col = style.color("group", group) if group else style.ACCENT
    if merchant:
        lvl, left_title = "merchant", f"{merchant.title()}: monthly"
        left = d.groupby("month")["expense_adj"].sum()
        left_x = left.index
    else:
        key, lvl = ("cat_label", "category") if group or category else ("group", "group")
        left_title = {"group": "Spending by group", "category": "Spending by category"}[lvl]
        left = d.groupby(key)["expense_adj"].sum().sort_values().tail(15)
    mer = d.groupby("merchant")["expense_adj"].agg(["sum", "count"]).sort_values("sum").tail(15)
    fig = style.new_fig(1, 2, titles=[left_title, "Top merchants"], hspace=0.28)
    fig.update_layout(hovermode="closest")
    if merchant:
        fig.add_bar(x=left_x, y=left.values, marker_color=col, showlegend=False, hovertemplate="%{x|%b %Y}: %{y:$,.0f}<extra></extra>", row=1, col=1)
        style.usd_axis(fig, row=1, col=1)
        fig.update_xaxes(tickformat="%b %y", tickangle=-45, row=1, col=1)
    else:
        fig.add_bar(y=[str(i) for i in left.index], x=left.values, orientation="h", showlegend=False, text=[style.usd(v) for v in left.values],
                    marker_color=[style.color("group", str(i).split(" › ")[0]) for i in left.index], textposition="outside", cliponaxis=False,
                    hovertemplate="%{y}: %{x:$,.0f}<extra></extra>", row=1, col=1)
        style.usd_axis(fig, "x", row=1, col=1)
        fig.update_xaxes(range=[0, max(left.max() if len(left) else 1, 1) * 1.3], row=1, col=1)
    fig.add_bar(y=mer.index, x=mer["sum"], orientation="h", marker_color=col, showlegend=False, customdata=mer["count"],
                text=[style.usd(v) for v in mer["sum"]], textposition="outside", cliponaxis=False,
                hovertemplate="%{y}: %{x:$,.0f} (%{customdata} charges)<extra></extra>", row=1, col=2)
    style.usd_axis(fig, "x", row=1, col=2)
    fig.update_xaxes(range=[0, max(mer["sum"].max() if len(mer) else 1, 1) * 1.3], row=1, col=2)
    fig.update_yaxes(showgrid=False, row=1, col=2)
    if not merchant:
        fig.update_yaxes(showgrid=False, row=1, col=1)
    h = int(max(style.H_SINGLE, 170 + 30 * max(len(left), len(mer))))
    title = " > ".join(x for x in [group or "all groups", category.split(" › ")[-1] if category else None, merchant.title() if merchant else None] if x)
    return style.finalize(fig, f"Drill-down: {title} ({style.usd(d['expense_adj'].sum())}, {len(d)} charges)", height=h, legend=False), d, lvl
