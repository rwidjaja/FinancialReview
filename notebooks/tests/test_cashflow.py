import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fr_analysis import cashflow as C
from fr_analysis.data import CATEGORY_MAP, CORE_GROUPS

ACC = "Checking - Ending in 1"
CARD = "Card - Ending in 2"


def mk(rows):
    """rows: (date, account, description, category, amount[+ income / - spending]) -> bundle-like frame."""
    df = pd.DataFrame(rows, columns=["date", "Account", "Description", "Category", "amount"])
    df["date"] = pd.to_datetime(df["date"])
    df["group"] = df["Category"].map(CATEGORY_MAP).fillna("Other")
    df["expense"] = -df["amount"]
    df["tier"] = np.where(df.group.str.startswith("_"), "", np.where(df.group.isin(CORE_GROUPS), "core", "discretionary"))
    return df


def bundle(tx, eq_value=1_000_000.0):
    tx = tx.sort_values("date").reset_index(drop=True)
    b = SimpleNamespace(tx=tx, eq=pd.Series([eq_value], index=[tx.date.max()]),
                        an=pd.DataFrame({"total_income": [60_000.0]}, index=[tx.date.max()]))
    b.spend = tx[~tx.group.str.startswith("_")].copy()
    b.income = tx[tx.group == "_income"]
    b.taxes = tx[tx.group == "_taxes"]
    return b


@pytest.fixture(autouse=True)
def _no_declared_quiet(monkeypatch):
    """The synthetic data starts in 2025-01, so the real declared travel window would overlap it: tests use none by default
    and pass ``quiet=`` explicitly where they test the feature."""
    monkeypatch.setattr(C, "KNOWN_QUIET", [])


def synthetic(months=18, mortgage_until=8, gap=()):
    """Mortgage for the first ``mortgage_until`` months, rent after; steady groceries; monthly dining; skip months in ``gap``
    except for a tiny spend (like a missing export)."""
    rows, start = [], pd.Timestamp("2025-01-01")
    rng = np.random.default_rng(0)
    for i in range(months):
        m = start + pd.DateOffset(months=i)
        if i in gap:
            rows.append((m + pd.Timedelta(days=9), CARD, "Corner Cafe", "Restaurants", -20.0))
            continue
        rows.append((m + pd.Timedelta(days=1), ACC, "Big Bank Mortgage Pmt" if i < mortgage_until else "Landlord Rent",
                     "Mortgages" if i < mortgage_until else "Rent", -3000.0 if i < mortgage_until else -1500.0))
        rows.append((m + pd.Timedelta(days=4), CARD, "Netflix", "Entertainment", -15.5))
        for d in (7, 14, 21):
            rows.append((m + pd.Timedelta(days=d), CARD, "Fresh Market", "Groceries", -float(rng.integers(80, 120))))
        rows.append((m + pd.Timedelta(days=11), CARD, f"Restaurant {i % 3}", "Restaurants", -float(rng.integers(50, 150))))
        rows.append((m + pd.Timedelta(days=2), ACC, "Employer Payroll", "Paychecks/Salary", 8000.0))
    return mk(rows)


# ---------------------------------------------------------------- one-offs

def test_oneoff_credit_separated_and_small_refund_nets():
    tx = synthetic(6)
    extra = mk([("2025-03-20", ACC, "Carvana", "Automotive", 8600.0),         # sale: large credit, no earlier charge
                ("2025-03-22", CARD, "Fresh Market", "Groceries", 12.0)])      # small refund nets
    s = C.separate_oneoffs(C.add_merchant(pd.concat([tx, extra]).pipe(lambda d: d[~d.group.str.startswith("_")])))
    car = s[s.Description == "Carvana"].iloc[0]
    assert car.oneoff_credit and car.expense_adj == 0 and car.expense == -8600
    small = s[(s.Description == "Fresh Market") & (s.expense == -12.0)].iloc[0]
    assert not small.oneoff_credit and small.expense_adj == -12.0
    # the month's spending is no longer negative because of the sale
    assert s[s.date.dt.month == 3].expense_adj.sum() > 0
    t = C.oneoff_table(s)
    assert len(t) == 1 and t.iloc[0].credit == 8600 and "excluded" in t.iloc[0].treatment


def test_matching_refund_still_nets():
    tx = mk([("2025-01-05", CARD, "CapitalOne Travel", "Travel", -2900.0), ("2025-01-20", CARD, "CapitalOne Travel", "Travel", 2900.0)])
    s = C.separate_oneoffs(C.add_merchant(tx))
    assert s.refund_matched.sum() == 1 and s.oneoff_credit.sum() == 0 and s.expense_adj.sum() == 0
    assert C.ONE_OFF_CREDIT_MIN > 0


# ---------------------------------------------------------------- recurring

def test_recurring_detects_ended_and_started():
    tx = synthetic(18, mortgage_until=8)
    sp = C.separate_oneoffs(C.add_merchant(tx[~tx.group.str.startswith("_")]))
    rec = C.detect_recurring(sp).set_index("merchant")
    mort = rec[rec.category == "Mortgages"].iloc[0]
    assert mort.status == "ended" and mort.cadence == "monthly" and mort.regime == "stopped"
    assert abs(mort.typical - 3000) < 1 and abs(mort.annual_cost - 3000 * 365.25 / 30.44) < 5
    rent = rec[rec.category == "Rent"].iloc[0]
    assert rent.status == "active" and rent.regime == "started" and pd.notna(rent.next_expected)
    assert rent.next_expected > sp.date.max()
    nf = rec.loc["NETFLIX"]
    assert nf.status == "active" and nf.n == 18
    assert "FRESH MARKET" not in rec.index or rec.loc["FRESH MARKET"].cadence != "monthly"   # random weekly grocery amounts


def test_merchant_normalisation_merges_variants():
    assert C.merchant_key("Bps*bilt Rent New York Ny", "Rent") == C.merchant_key("Bilt Rewards", "Apartment") == "BILT RENT"
    assert C.merchant_key("SQ *Blue Bottle #123") == "BLUE BOTTLE"


# ---------------------------------------------------------------- coverage

def test_gap_detection_and_account_status():
    tx = synthetic(14, mortgage_until=14, gap=(6, 7))
    sp = C.separate_oneoffs(C.add_merchant(tx[~tx.group.str.startswith("_")]))
    cov = C.coverage(tx, sp)
    gaps = cov.gap_months
    assert [m.strftime("%Y-%m") for m in gaps] == ["2025-07", "2025-08"]
    assert len(cov.covered_months) == 11      # 14 months - 2 gaps - partial last month
    assert cov.months.loc["2025-07-01", "no_housing"]
    # the checking account has no rows in the gap months: flagged missing there; ok elsewhere
    assert cov.status.loc[ACC, pd.Timestamp("2025-07-01")] == "missing"
    assert cov.status.loc[ACC, pd.Timestamp("2025-05-01")] == "ok"


def test_partial_last_month_not_a_gap():
    tx = synthetic(6)
    tx = tx[~((tx.date > "2025-06-10"))]      # data stops mid-June
    sp = C.separate_oneoffs(C.add_merchant(tx[~tx.group.str.startswith("_")]))
    cov = C.coverage(tx, sp)
    assert cov.months.partial.iloc[-1] and not cov.months.gap.iloc[-1] and not cov.months.covered.iloc[-1]


# ---------------------------------------------------------------- baseline contract

def test_baseline_excludes_ended_recurring_and_gap_months_and_oneoffs():
    tx = synthetic(18, mortgage_until=8, gap=(10, 11))
    extra = mk([("2025-05-20", ACC, "Carvana", "Automotive", 8600.0)])
    b = bundle(pd.concat([tx, extra], ignore_index=True))
    out = C.baseline_spending(b)
    assert set(out) == {"core", "discretionary", "total", "notes"}
    assert all(isinstance(out[k], float) for k in ("core", "discretionary", "total"))
    assert isinstance(out["notes"], list) and all(isinstance(n, str) for n in out["notes"])
    assert abs(out["total"] - (out["core"] + out["discretionary"])) < 1e-6
    # core = rent run-rate (1500/mo) + groceries (~100 x 3/mo) -- the 3000/mo mortgage must not be in it
    rent_year = 1500 * 365.25 / 30.44
    assert rent_year < out["core"] < rent_year + 12 * 600
    assert out["core"] < 12 * 3000                                  # would be >= 36K if the mortgage leaked in
    # discretionary is Netflix + restaurants (~15 + ~100 per month); gap months' $20 cafes and the car sale don't distort it
    assert 12 * 60 < out["discretionary"] < 12 * 200
    text = " ".join(out["notes"])
    assert "coverage-gap" in text and "ended recurring" in text and "one-off credit" in text


def test_baseline_without_transactions():
    out = C.baseline_spending(SimpleNamespace(tx=None, spend=None))
    assert out["total"] == 0.0 and set(out) == {"core", "discretionary", "total", "notes"}


def test_forecast_matches_baseline_and_schedules_active_only():
    b = bundle(synthetic(18, mortgage_until=8))
    cf = C.prepare(b)
    fc = C.forecast(cf)
    assert len(fc) == 12 and fc.index[0] == pd.Timestamp("2026-07-01")
    assert (fc.recurring_core >= 1500 - 1e-6).all()                 # rent every month, no mortgage
    assert (fc.lo <= fc.total + 1e-9).all() and (fc.total <= fc.hi + 1e-9).all()
    base = C.baseline_from(cf)
    assert abs(fc.total.sum() - base["total"]) / base["total"] < 0.05    # seasonal index is normalised to mean 1


def test_robust_level():
    assert C.robust_level([]) == 0.0
    assert C.robust_level([1, 2, 3]) == 2
    assert C.robust_level([1, 1, 1, 1, 1000]) == 1.0


def test_trailing_spending_annualises_covered_months_only():
    from types import SimpleNamespace
    months = pd.period_range("2026-01", "2026-12", freq="M").to_timestamp()
    cov = SimpleNamespace(covered_months=[m for m in months if m.month != 6], months=pd.DataFrame(index=months))
    rows = [(m, "core", 1000.0) for m in months] + [(m, "discretionary", 500.0) for m in months] + [(pd.Timestamp("2026-06-01"), "core", 99999.0)]
    spend = pd.DataFrame(rows, columns=["month", "tier", "expense_adj"])
    t = C.trailing_spending(SimpleNamespace(cov=cov, spend=spend))
    assert t["n_months"] == 11 and t["core"] == pytest.approx(12_000) and t["discretionary"] == pytest.approx(6_000)   # June gap excluded
    assert t["total"] == pytest.approx(18_000)


# ---------------------------------------------------------------- known quiet periods (travel)

QUIET = [("2025-11", "2025-12", "travel")]


def test_known_quiet_months_are_covered_not_gaps():
    tx = synthetic(14, mortgage_until=14, gap=(10, 11))          # Nov + Dec 2025 have only a $20 cafe
    sp = C.separate_oneoffs(C.add_merchant(tx[~tx.group.str.startswith("_")]))
    auto = C.coverage(tx, sp, quiet=[])
    assert [m.strftime("%Y-%m") for m in auto.gap_months] == ["2025-11", "2025-12"]        # detector still works elsewhere
    cov = C.coverage(tx, sp, quiet=QUIET)
    assert cov.gap_months == [] and [m.strftime("%Y-%m") for m in cov.quiet_months] == ["2025-11", "2025-12"]
    assert cov.months.loc["2025-11-01", "covered"] and cov.months.loc["2025-11-01", "quiet_label"] == "travel"
    assert "travel" in cov.months.loc["2025-11-01", "reason"] and "gap" not in cov.months.loc["2025-11-01", "reason"]
    assert len(cov.covered_months) == len(auto.covered_months) + 2
    # a gap outside the declared window is still detected
    tx2 = synthetic(14, mortgage_until=14, gap=(6, 7, 10, 11))
    sp2 = C.separate_oneoffs(C.add_merchant(tx2[~tx2.group.str.startswith("_")]))
    assert [m.strftime("%Y-%m") for m in C.coverage(tx2, sp2, quiet=QUIET).gap_months] == ["2025-07", "2025-08"]


def test_known_quiet_default_is_module_list(monkeypatch):
    monkeypatch.setattr(C, "KNOWN_QUIET", QUIET)
    tx = synthetic(14, mortgage_until=14, gap=(10, 11))
    sp = C.separate_oneoffs(C.add_merchant(tx[~tx.group.str.startswith("_")]))
    assert len(C.coverage(tx, sp).quiet_months) == 2
    assert C.KNOWN_QUIET == QUIET


def test_declared_default_is_the_travel_window(monkeypatch):
    monkeypatch.undo()                                  # drop the autouse override: the shipped declaration
    assert C.KNOWN_QUIET == [("2025-11", "2026-03", "travel")]


def test_quiet_months_enter_baseline_and_averages():
    b = bundle(synthetic(18, mortgage_until=0, gap=(10, 11)))
    cf_gap = C.prepare(b, quiet=[])
    cf_quiet = C.prepare(b, quiet=QUIET)
    n_gap, n_q = len(cf_gap.cov.covered_months), len(cf_quiet.cov.covered_months)
    assert n_q == n_gap + 2
    base_gap, base_q = C.baseline_from(cf_gap), C.baseline_from(cf_quiet)
    # the $20 months are real low months now: they pull the trimmed discretionary level down and are named in the notes
    assert base_q["discretionary"] < base_gap["discretionary"]
    assert any("known quiet" in n and "travel" in n for n in base_q["notes"])
    assert not any("coverage-gap" in n for n in base_q["notes"]) and any("coverage-gap" in n for n in base_gap["notes"])
    assert f"{n_q} covered months" in " ".join(base_q["notes"])
    # monthly average over covered months includes the quiet months' near-zero spend
    d = cf_quiet.spend
    avg_q = d[d.month.isin(cf_quiet.cov.covered_months)].expense_adj.sum() / n_q
    avg_gap = d[d.month.isin(cf_gap.cov.covered_months)].expense_adj.sum() / n_gap
    assert avg_q < avg_gap


def test_quiet_labels_in_figures():
    cf = C.prepare(bundle(synthetic(18, mortgage_until=0, gap=(10, 11))), quiet=QUIET)
    fig = C.fig_coverage(cf)
    assert any("travel" in str(getattr(t, "text", "")) for t in fig.data)
    fm = C.fig_monthly(cf, cf.spend)
    assert "travel" in [a.text for a in fm.layout.annotations] and "known quiet" in fm.layout.title.text


def test_account_status_honours_known_quiet_in_heatmap():
    tx = synthetic(14, mortgage_until=14, gap=(10, 11))          # Nov + Dec 2025: checking account has no rows
    sp = C.separate_oneoffs(C.add_merchant(tx[~tx.group.str.startswith("_")]))
    auto = C.coverage(tx, sp, quiet=[])
    cov = C.coverage(tx, sp, quiet=QUIET)
    nov = pd.Timestamp("2025-11-01")
    assert auto.status.loc[ACC, nov] == "missing" and cov.status.loc[ACC, nov] == "quiet"
    assert cov.status.loc[ACC, pd.Timestamp("2025-05-01")] == "ok"
    tx2 = synthetic(14, mortgage_until=14, gap=(6, 7, 10, 11))   # a real gap outside the window stays "missing"
    sp2 = C.separate_oneoffs(C.add_merchant(tx2[~tx2.group.str.startswith("_")]))
    c2 = C.coverage(tx2, sp2, quiet=QUIET)
    assert c2.status.loc[ACC, pd.Timestamp("2025-07-01")] == "missing" and c2.status.loc[ACC, nov] == "quiet"
    cf = C.prepare(bundle(tx), quiet=QUIET)
    fig = C.fig_coverage(cf)
    hm = fig.data[0]
    assert "travel" in set(np.asarray(hm.text).ravel())
    assert "known quiet" in " ".join(a.text or "" for a in fig.layout.annotations)
    assert "travel" in " ".join(str(x) for x in np.asarray(hm.customdata).ravel())
