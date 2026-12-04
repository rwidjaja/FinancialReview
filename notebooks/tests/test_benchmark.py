import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FR_STATIC"] = "1"
from fr_analysis import benchmark as bm

N = 400
IDX = pd.bdate_range("2025-01-02", periods=N)


def _bench(seed=0, sigma=0.01, mu=0.0004):
    return pd.Series(np.random.default_rng(seed).normal(mu, sigma, N), index=IDX)


def test_beta_alpha_recovery():
    rb = _bench()
    noise = pd.Series(np.random.default_rng(1).normal(0, 0.0005, N), index=IDX)
    rp = 0.0002 + 1.4 * rb + noise                  # alpha 2bp/day = 5.04%/yr
    s = bm.relative_stats(rp, rb, 0.0)
    assert s["Beta"] == pytest.approx(1.4, abs=0.05)
    assert s["Alpha (ann.)"] == pytest.approx(0.0002 * 252, abs=0.02)
    assert s["R²"] > 0.9
    assert s["Correlation"] > 0.95


def test_risk_free_shifts_alpha_not_beta():
    rb = _bench(2)
    rp = 1.0 * rb
    s0, s1 = bm.relative_stats(rp, rb, 0.0), bm.relative_stats(rp, rb, 0.04)
    assert s0["Beta"] == pytest.approx(s1["Beta"], abs=1e-9)
    assert s0["Alpha (ann.)"] == pytest.approx(0, abs=1e-9)


def test_capture_ratios_exact_for_scaled_series():
    rb = _bench(3)
    up, dn = bm.capture_ratios(1.5 * rb, rb)
    assert up == pytest.approx(1.5) and dn == pytest.approx(1.5)
    rp = rb.where(rb < 0, 0.5 * rb)                 # half the upside, full downside
    up, dn = bm.capture_ratios(rp, rb)
    assert up == pytest.approx(0.5) and dn == pytest.approx(1.0)


def test_tracking_error_and_information_ratio():
    rb = _bench(4)
    rp = rb + 0.0004                                  # constant 4bp/day active return, zero tracking error
    s = bm.relative_stats(rp, rb)
    assert s["Tracking error"] == pytest.approx(0, abs=1e-9)
    act = pd.Series(np.random.default_rng(5).normal(0.0003, 0.003, N), index=IDX)
    s = bm.relative_stats(rb + act, rb)
    assert s["Tracking error"] == pytest.approx(act.std() * np.sqrt(252))
    assert s["Information ratio"] == pytest.approx(act.mean() * 252 / (act.std() * np.sqrt(252)))


def test_rolling_beta():
    rb = _bench(6)
    rp = 0.8 * rb
    rc = bm.rolling_beta_corr(rp, rb, 63)
    assert rc["beta"].iloc[-1] == pytest.approx(0.8) and rc["corr"].iloc[-1] == pytest.approx(1.0)


def _synthetic_balance(deposit_day=250, deposit=400_000.0, seed=7):
    """Balance driven by a hidden market return plus one injected deposit (flows arrive at the close)."""
    mkt = _bench(seed, 0.012)
    proxy = pd.DataFrame({"SMH": mkt + np.random.default_rng(8).normal(0, 0.002, N)}, index=IDX)
    true_ret = 1.1 * mkt
    bal, v = [], 3_000_000.0
    for i, r in enumerate(true_ret):
        v = v * (1 + r) + (deposit if i == deposit_day else 0.0)
        bal.append(v)
    return pd.Series(bal, index=IDX), proxy, true_ret, deposit_day, deposit


def test_flow_inference_recovers_injected_deposit_proxy_only():
    eq, proxy, _, day, dep = _synthetic_balance()
    f = bm.infer_flows(eq, None, proxy)
    assert f.flagged.sum() == 1 and f.flagged.iloc[day]
    assert f.flow.iloc[day] == pytest.approx(dep, rel=0.15)


def test_flow_inference_with_holdings_estimate_is_tight():
    eq, proxy, true_ret, day, dep = _synthetic_balance()
    implied = true_ret + np.random.default_rng(9).normal(0, 0.001, N)       # noisy holdings-implied return
    implied.iloc[0] = np.nan
    f = bm.infer_flows(eq, implied, None)
    assert list(f.index[f.flagged]) == [IDX[day]]
    assert f.flow.iloc[day] == pytest.approx(dep, rel=0.1)
    assert (f.method[1:] == "holdings").all()


def test_withdrawal_detected_with_negative_sign():
    eq, proxy, _, day, _ = _synthetic_balance(deposit=-500_000.0)
    f = bm.infer_flows(eq, None, proxy)
    assert f.flow.iloc[day] < -400_000


def test_twr_unaffected_by_flows_but_naive_is():
    eq, proxy, true_ret, day, dep = _synthetic_balance()
    f = bm.infer_flows(eq, None, proxy)
    twr = bm.twr_returns(eq, f.flow)
    naive = eq.pct_change().dropna()
    truth = true_ret.iloc[1:]
    assert (1 + twr).prod() == pytest.approx((1 + truth).prod(), rel=0.02)    # recovers the market-driven return
    assert abs(naive.iloc[day - 1] - truth.iloc[day - 1]) > 0.05              # naive shows the deposit as a 12% day
    assert abs(twr.iloc[day - 1] - truth.iloc[day - 1]) < 0.01


def test_twr_exact_given_true_flows():
    eq, _, true_ret, day, dep = _synthetic_balance()
    flow = pd.Series(0.0, index=IDX); flow.iloc[day] = dep
    pd.testing.assert_series_equal(bm.twr_returns(eq, flow), true_ret.iloc[1:].rename("twr"), check_freq=False, rtol=1e-9)


def test_opposite_adjacent_flags_are_cancelled_as_timing_noise():
    eq, proxy, _, day, _ = _synthetic_balance(deposit=0.0)
    eq = eq.copy()
    eq.iloc[day:] *= 1.0
    eq.iloc[day] *= 1.06                               # one-day blip that reverses next day
    f = bm.infer_flows(eq, None, proxy)
    assert not f.flagged.any()


def test_counterfactual_reproduces_actual_when_benchmark_is_the_portfolio():
    eq, proxy, true_ret, day, dep = _synthetic_balance()
    flow = pd.Series(0.0, index=IDX); flow.iloc[day] = dep
    cf = bm.counterfactual(eq, flow, pd.DataFrame({"X": true_ret}), IDX[0], IDX[-1])
    assert cf["X"].iloc[-1] == pytest.approx(cf["Actual"].iloc[-1], rel=1e-9)


def test_counterfactual_zero_return_benchmark_is_start_plus_flows():
    eq, _, _, day, dep = _synthetic_balance()
    flow = pd.Series(0.0, index=IDX); flow.iloc[day] = dep
    cf = bm.counterfactual(eq, flow, pd.DataFrame({"CASH0": pd.Series(0.0, index=IDX)}), IDX[0], IDX[-1])
    assert cf["CASH0"].iloc[-1] == pytest.approx(eq.iloc[0] + dep)


def test_monthly_attribution_sums_to_balance_change():
    eq, _, _, day, dep = _synthetic_balance()
    flow = pd.Series(0.0, index=IDX); flow.iloc[day] = dep
    m = bm.monthly_attribution(eq, flow, None)
    chg = m["Market (price) P&L"] + m["Income & unexplained"] + m["Net flows"]
    assert (m["Start"] + chg - m["End"]).abs().max() < 1e-6 * eq.iloc[-1] + 1
    assert m["Net flows"].sum() == pytest.approx(dep)


def test_monthly_attribution_with_holdings_split_still_ties():
    eq, _, true_ret, day, dep = _synthetic_balance()
    flow = pd.Series(0.0, index=IDX); flow.iloc[day] = dep
    implied = (true_ret + 0.001).copy(); implied.iloc[:3] = np.nan
    m = bm.monthly_attribution(eq, flow, implied)
    chg = m["Market (price) P&L"] + m["Income & unexplained"] + m["Net flows"]
    assert (m["Start"] + chg - m["End"]).abs().max() < 1


def test_prepare_benchmarks_blend_and_rf():
    raw = pd.DataFrame({"SPY": 100 * (1 + _bench(10)).cumprod(), "AGG": 100 * (1 + _bench(11, 0.003)).cumprod(),
                        "IRX": 4.0}, index=IDX)
    px, rf = bm.prepare_benchmarks(raw)
    assert "60/40" in px and rf.iloc[0] == pytest.approx(0.04)
    r = px["60/40"].pct_change().dropna()
    exp = 0.6 * raw.SPY.pct_change() + 0.4 * raw.AGG.pct_change()
    pd.testing.assert_series_equal(r, exp.dropna(), check_names=False, atol=1e-12)
    assert bm.prepare_benchmarks(None)[0].empty


def test_load_benchmarks_missing_is_none(tmp_path, monkeypatch):
    class P: db = tmp_path / "dashboard.db"
    class B: paths = P(); eq = pd.Series([1.0, 2.0], index=IDX[:2])
    monkeypatch.setenv(bm.OFFLINE_ENV, "1")
    monkeypatch.delenv(bm.PATH_ENV, raising=False)
    assert bm.load_benchmarks(B()) is None
    raw = pd.DataFrame({"SPY": np.arange(10.0) + 100}, index=IDX[:10])
    raw.to_csv(tmp_path / "benchmarks.csv")
    assert list(bm.load_benchmarks(B()).columns) == ["SPY"]


def test_holding_beta_recovery_and_contribution():
    spy = 100 * (1 + _bench(12)).cumprod()
    r = spy.pct_change().fillna(0)
    px = pd.DataFrame({"AAA": 50 * (1 + 2.0 * r).cumprod(), "BBB": 20 * (1 + 0.5 * r).cumprod(), "SWVXX": 1.0}, index=IDX)
    w = pd.Series({"AAA": 0.5, "BBB": 0.3, "SWVXX": 0.2})
    td = pd.Series(IDX, index=IDX)                      # rows already on true dates
    h = bm.holding_betas(px, w, pd.DataFrame({"SPY": spy}), "SPY", td)
    assert h.loc["AAA", "beta"] == pytest.approx(2.0, abs=0.01)
    assert h.loc["BBB", "beta"] == pytest.approx(0.5, abs=0.01)
    assert h.loc["SWVXX", "beta"] == 0
    assert h.contribution.sum() == pytest.approx(0.5 * 2 + 0.3 * 0.5, abs=0.01)


def test_eod_true_dates_matches_lagged_rows():
    bench = pd.DataFrame({"SMH": 100 * (1 + _bench(13, 0.02)).cumprod()}, index=IDX)
    rows = IDX[100:160]
    px = pd.DataFrame({"SMH": bench["SMH"].shift(1).reindex(rows).values * 1.0001}, index=rows)   # row date = session + 1
    td = bm.eod_true_dates(px, bench)
    ok = (td.dropna().values == (rows[td.notna().values] - pd.offsets.BDay(1)).values)
    assert td.notna().mean() > 0.5 and ok.all()
