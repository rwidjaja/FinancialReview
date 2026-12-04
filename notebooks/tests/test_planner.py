"""Unit tests for fr_analysis.planner (synthetic config: no private files needed)."""
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fr_analysis import planner as pl


def mkcfg(filing="mfj", birth_p=1960, birth_s=1962):
    cfg = pl.load_config([])                       # no files => built-in 2026 tables
    cfg.filing = filing
    cfg.birth_p, cfg.birth_s = birth_p, (birth_s if filing == "mfj" else None)
    return cfg


def yr(cfg, filing="mfj", idx=1.0, seniors=0, senior_on=False):
    br, lt = cfg.tables(filing)
    t1, t2 = (32000.0, 44000.0) if filing == "mfj" else (25000.0, 34000.0)
    std = cfg.std_ded[filing] * idx + cfg.age65_add * seniors * idx
    return pl._Yr(idx, std, seniors, senior_on, 150000.0, t1, t2, cfg.niit_thr[filing], br, lt)


def tc(cfg, ordinc, qual=0.0, ss=0.0, **kw):
    out = pl.tax_calc(np.array([ordinc], float), np.array([qual], float), ss, yr(cfg, **kw), cfg.senior_ded, np.array([qual], float))
    return {k: float(v[0]) if v is not None else None for k, v in out.items()}


# ------------------------------------------------------------------ tax
def test_mfj_ordinary_hand_computed():
    cfg = mkcfg()
    # 100,000 - 32,200 std = 67,800: 10% x 24,440 + 12% x 43,360
    assert tc(cfg, 100_000)["ord_tax"] == pytest.approx(2444 + 0.12 * (67_800 - 24_440))
    # 300,000 -> TI 267,800 spans the 24% bracket
    exp = 2444 + 0.12 * 75_090 + 0.22 * 112_420 + 0.24 * (267_800 - 211_950)
    r = tc(cfg, 300_000)
    assert r["ord_tax"] == pytest.approx(exp) and r["marg"] == 0.24


def test_deductions_65_and_senior_phaseout():
    cfg = mkcfg()
    y = yr(cfg, seniors=2, senior_on=True)
    r = pl.tax_calc(np.array([100_000.0]), np.array([0.0]), 0.0, y, cfg.senior_ded, np.array([0.0]))
    ded = 32_200 + 2 * 1_650 + 2 * 6_000                    # MAGI 100k < 150k phase-out start
    assert float(r["ti_ord"][0]) == pytest.approx(100_000 - ded)
    r = pl.tax_calc(np.array([200_000.0]), np.array([0.0]), 0.0, y, cfg.senior_ded, np.array([0.0]))
    ded = 32_200 + 3_300 + 12_000 - 0.06 * 50_000
    assert float(r["ti_ord"][0]) == pytest.approx(200_000 - ded)
    y2 = yr(cfg, seniors=2, senior_on=False)                 # after the senior deduction expires
    r = pl.tax_calc(np.array([100_000.0]), np.array([0.0]), 0.0, y2, cfg.senior_ded, np.array([0.0]))
    assert float(r["ti_ord"][0]) == pytest.approx(100_000 - 32_200 - 3_300)


def test_ltcg_stacked_on_ordinary():
    cfg = mkcfg()
    r = tc(cfg, 50_000, qual=60_000)                  # TI 77,800: ord 17,800; gains top out below 98,900 => 0%
    assert r["ltcg_tax"] == pytest.approx(0.0) and r["ord_tax"] == pytest.approx(1_780)
    r = tc(cfg, 50_000, qual=150_000)                 # gains span 17,800-167,800: 0% to 98,900 then 15%
    assert r["ltcg_tax"] == pytest.approx(0.15 * (167_800 - 98_900))


def test_niit_and_state():
    cfg = mkcfg()
    y = yr(cfg)
    r = pl.tax_calc(np.array([300_000.0]), np.array([100_000.0]), 0.0, y, 0.0, np.array([100_000.0]), 0.05, 0.038)
    assert float(r["niit"][0]) == pytest.approx(0.038 * min(100_000, 400_000 - 250_000))
    assert float(r["state"][0]) == pytest.approx(0.05 * (400_000 - 32_200))


@pytest.mark.parametrize("other,ss,exp", [
    (10_000, 20_000, 0.0),                           # PI 20k <= 32k
    (25_000, 24_000, 2_500.0),                       # PI 37k: 50% x 5k
    (40_000, 30_000, 6_000 + 0.85 * 11_000),         # PI 55k > 44k: 6,000 + 85% x 11,000 = 15,350
    (200_000, 40_000, 34_000.0),                     # capped at 85%
])
def test_ss_provisional_income_mfj(other, ss, exp):
    assert float(pl.ss_taxable(np.array([float(other)]), ss, 32_000.0, 44_000.0)[0]) == pytest.approx(exp)


def test_ss_provisional_single():
    # PI = 30k + 10k = 40k; single thresholds 25k/34k: 0.5 x 9k + 0.85 x 6k = 9,600 (cap 0.85 x 20k = 17k)
    assert float(pl.ss_taxable(np.array([30_000.0]), 20_000, 25_000.0, 34_000.0)[0]) == pytest.approx(4_500 + 5_100)


def test_ss_curve_interpolation():
    cfg = mkcfg()
    a = cfg.ss_amounts
    assert pl.ss_curve(cfg, 62) == a[62] and pl.ss_curve(cfg, 70) == a[70]
    assert a[62] < pl.ss_curve(cfg, 64) < a[65]
    assert pl.ss_curve(cfg, 67, ref67=10_000) == pytest.approx(10_000)


# ------------------------------------------------------------------ RMD
def test_rmd_start_ages():
    assert pl.rmd_start_age(1950) == 72 and pl.rmd_start_age(1955) == 73 and pl.rmd_start_age(1959) == 73
    assert pl.rmd_start_age(1960) == 75 and pl.rmd_start_age(1975) == 75


def test_rmd_amount_and_start():
    cfg = mkcfg(birth_p=1960, birth_s=1962)
    base = pl.Params(start_year=1960 + 75, bal_taxable=0.0, bal_trad=1_000_000.0, bal_roth=0.0, spend0=0.0, inflation=0.0,
                     sigma=0.0, mu=0.0, n_paths=3, horizon_age=95, yield_taxable=0.0, use_irmaa=False, conv_amount=0.0)
    res = pl.simulate(base, cfg)
    assert res.arr["rmd"][0, 0] == pytest.approx(1_000_000 / 24.6)             # age 75, factor 24.6
    res = pl.simulate(replace(base, start_year=1960 + 74, horizon_age=95), cfg)
    assert res.arr["rmd"][0, 0] == 0.0 and res.arr["rmd"][0, 1] > 0            # none at 74, starts at 75
    cfg73 = mkcfg(birth_p=1955, birth_s=1957)
    res = pl.simulate(replace(base, start_year=1955 + 73, horizon_age=95), cfg73)
    assert res.arr["rmd"][0, 0] == pytest.approx(1_000_000 / 26.5)


# ------------------------------------------------------------------ simulation properties
def full_params(**kw):
    p = pl.Params(start_year=2027, bal_taxable=2_000_000, bal_trad=1_500_000, bal_roth=500_000, basis_ratio=0.6, spend0=180_000,
                  n_paths=300, conv_amount=100_000, conv_until_year=2030, state_rate=0.03, yield_taxable=0.03, horizon_age=90)
    return replace(p, **kw)


@pytest.mark.parametrize("strategy", list(pl.STRATEGIES))
@pytest.mark.parametrize("guard", [False, True])
def test_balance_conservation(strategy, guard):
    cfg = mkcfg()
    cfg.irmaa = {"mfj": (np.array([218000.0, 274000.0, np.inf]), np.array([202.9, 284.1, 405.8])),
                 "single": (np.array([109000.0, np.inf]), np.array([202.9, 284.1]))}
    res = pl.simulate(full_params(strategy=strategy, guardrails=guard, student_t=True, pre_magi=300_000), cfg)
    assert pl.balance_check(res) < 1e-4
    for k in ("T", "I", "R"):
        assert (res.arr[k] >= -1e-6).all()


def test_balance_conservation_with_depletion():
    cfg = mkcfg()
    res = pl.simulate(full_params(spend0=600_000, sigma=0.2), cfg)
    assert res.failed.mean() > 0.3
    assert pl.balance_check(res) < 1e-4


def test_determinism_with_seed():
    cfg = mkcfg()
    a = pl.summary(pl.simulate(full_params(seed=7), cfg))
    b = pl.summary(pl.simulate(full_params(seed=7), cfg))
    c = pl.summary(pl.simulate(full_params(seed=8), cfg))
    assert a == b and a != c


def test_bootstrap_deterministic_and_recentred():
    cfg = mkcfg()
    hist = np.random.default_rng(0).normal(0.0005, 0.01, 400)
    p = full_params(model="bootstrap", mu=0.05)
    r1, r2 = pl.real_returns(p, 30, hist), pl.real_returns(p, 30, hist)
    assert np.array_equal(r1, r2)
    assert r1.mean() == pytest.approx(0.05, abs=0.01)


def test_parametric_return_moments():
    p = full_params(n_paths=20_000, mu=0.05, sigma=0.12)
    r = pl.real_returns(p, 10)
    assert r.mean() == pytest.approx(0.05, abs=0.003) and r.std() == pytest.approx(0.12, abs=0.004)
    rt = pl.real_returns(replace(p, student_t=True), 10)
    assert rt.std() == pytest.approx(0.12, abs=0.01)
    z = (rt - rt.mean()) / rt.std()
    assert (z ** 4).mean() > 3.5                                              # fat tails (normal = 3)


def test_solver_monotone_and_hits_target():
    cfg = mkcfg()
    p = full_params(n_paths=600)
    grid = [100_000, 160_000, 220_000, 300_000, 420_000]
    succ = [1 - pl.simulate(replace(p, spend0=s), cfg).failed.mean() for s in grid]
    assert all(x >= y - 1e-12 for x, y in zip(succ, succ[1:]))               # common random numbers => non-increasing
    s, pts = pl.solve_max_spend(p, cfg, target=0.9, n_paths=600)
    ok = 1 - pl.simulate(replace(p, spend0=s), cfg).failed.mean()
    over = 1 - pl.simulate(replace(p, spend0=s * 1.03), cfg).failed.mean()
    assert ok >= 0.9 and over <= ok + 1e-12


def det(strategy, **kw):
    """Deterministic returns, no dividends, single run."""
    return full_params(strategy=strategy, n_paths=2, sigma=0.0, mu=0.04, yield_taxable=0.0, conv_amount=0.0, state_rate=0.0, **kw)


def test_strategy_withdrawal_ordering():
    cfg = mkcfg()
    tf = pl.simulate(det("taxable_first"), cfg)
    assert tf.arr["w_taxable"][0, 0] > 100_000 and tf.arr["w_trad"][0, 0] == 0 and tf.arr["w_roth"][0, 0] == 0
    pr = pl.simulate(det("proportional"), cfg)
    a = pr.arr
    assert a["w_taxable"][0, 0] > 0 and a["w_trad"][0, 0] > 0 and a["w_roth"][0, 0] > 0
    assert a["w_taxable"][0, 0] / 2_000_000 == pytest.approx(a["w_trad"][0, 0] / 1_500_000, rel=1e-3)
    # taxable-first never touches Roth while traditional/taxable still hold money
    r = pl.simulate(full_params(strategy="taxable_first", n_paths=200), cfg)
    live = (r.arr["T"] + r.arr["I"] > 1.0)
    assert (r.arr["w_roth"][live] < 1_000).all()          # only tiny tax-settlement residuals


def test_bracket_fill_hits_ceiling():
    cfg = mkcfg(birth_p=1970, birth_s=1972)
    res = pl.simulate(det("bracket_fill", target_bracket=0.22), cfg)
    ceil = cfg.tables("mfj")[0].ceiling(0.22, 1.025 ** (2027 - cfg.tax_year))
    assert res.arr["ti_ord"][0, 0] == pytest.approx(ceil, rel=0.01)           # traditional filled up to the 22% ceiling
    assert res.arr["conv"][0, 0] > 0                                           # excess over spending needs went to Roth
    low = pl.simulate(det("taxable_first"), cfg)
    assert res.arr["ti_ord"][0, 0] > low.arr["ti_ord"][0, 0]


def test_fixed_conversion_moves_money_and_is_taxed():
    cfg = mkcfg()
    base = pl.simulate(full_params(conv_amount=0.0, sigma=0.0, n_paths=2), cfg)
    conv = pl.simulate(full_params(conv_amount=100_000, conv_until_year=2028, sigma=0.0, n_paths=2), cfg)
    assert conv.arr["conv"][0, 0] == pytest.approx(100_000 * 1.0)
    assert conv.arr["conv"][0, 2] == 0
    assert conv.arr["tax_ord"][0, 0] > base.arr["tax_ord"][0, 0]
    assert conv.arr["R"][0, 0] > base.arr["R"][0, 0]


def test_irmaa_two_year_lookback():
    cfg = mkcfg("single", birth_p=1960)
    cfg.irmaa["single"] = (np.array([109000.0, 137000.0, 171000.0, np.inf]), np.array([202.9, 297.0, 438.9, 600.0]))
    cfg.irmaa_ok = True
    p = pl.Params(start_year=1960 + 65, filing="single", bal_taxable=3e6, bal_trad=0.0, bal_roth=0.0, spend0=50_000, inflation=0.0,
                  index_brackets=False, n_paths=2, sigma=0.0, mu=0.04, yield_taxable=0.0, pre_magi=150_000, horizon_age=75)
    res = pl.simulate(p, cfg)
    assert res.arr["tier"][0, 0] == 2 and res.arr["tier"][0, 1] == 2           # lookback = assumed pre-plan MAGI
    assert res.arr["irmaa"][0, 0] == pytest.approx(12 * (438.9 - 202.9))
    assert res.arr["tier"][0, 2] == 0                                           # MAGI two years earlier was the plan's own (low)
    off = pl.simulate(replace(p, use_irmaa=False), cfg)
    assert off.arr["irmaa"].sum() == 0


def test_irmaa_missing_tiers_skipped_with_note():
    cfg = pl.load_config([])
    assert not cfg.irmaa_ok and any("IRMAA" in n for n in cfg.notes)
    res = pl.simulate(full_params(n_paths=10), cfg)
    assert res.arr["irmaa"].sum() == 0


def test_ss_claim_age_shifts_income_and_cut():
    cfg = mkcfg(birth_p=1960, birth_s=1960)
    p = full_params(n_paths=2, sigma=0.0, ss_claim_p=62, ss_claim_s=70, ss_s67=30_000, inflation=0.0, start_year=2020)
    r = pl.simulate(p, cfg)
    i62 = 1960 + 62 - 2020
    assert r.arr["ss"][0, i62 - 1] == 0 and r.arr["ss"][0, i62] == pytest.approx(pl.ss_curve(cfg, 62))
    i70 = 1960 + 70 - 2020
    # spousal benefit: no delayed credits after 67, so claiming at 70 pays the 67 amount (and the primary claimed earlier)
    assert r.arr["ss"][0, i70] == pytest.approx(pl.ss_curve(cfg, 62) + 30_000)
    own = pl.simulate(replace(p, ss_s_spousal=False), cfg)                     # own-record mode keeps the delayed-credit curve
    assert own.arr["ss"][0, i70] == pytest.approx(pl.ss_curve(cfg, 62) + pl.ss_curve(cfg, 70, 30_000))
    c = pl.simulate(replace(p, ss_cut_pct=0.2, ss_cut_year=2025), cfg)
    assert c.arr["ss"][0, i70] == pytest.approx(0.8 * r.arr["ss"][0, i70])


def test_phase_multipliers_and_guardrails_reduce_failures():
    cfg = mkcfg(birth_p=1962, birth_s=1962)
    r = pl.simulate(full_params(n_paths=2, sigma=0.0, inflation=0.0, spend0=100_000, mult_go=1, mult_slow=0.5, mult_nogo=0.25,
                                go_end_age=70, slow_end_age=80), cfg)
    s = r.arr["spend_target"][0]
    assert s[0] == 100_000 and s[(1962 + 75) - 2027] == 50_000 and s[(1962 + 85) - 2027] == 25_000
    p = full_params(spend0=240_000, sigma=0.18, n_paths=1500, mu=0.04)
    assert pl.simulate(replace(p, guardrails=True), cfg).failed.mean() < pl.simulate(p, cfg).failed.mean()


def test_sweep_and_sequence_risk_shapes():
    cfg = mkcfg()
    sw = pl.sweep_conversions(full_params(n_paths=100), cfg, [0, 100_000, 200_000], n_paths=100)
    assert list(sw.conversion) == [0, 100_000, 200_000] and sw.tax_median.notna().all()
    res = pl.simulate(full_params(n_paths=500, spend0=260_000), cfg)
    sr = pl.sequence_risk(res)
    assert len(sr) == 5 and sr.n.sum() == 500
    assert sr.success.iloc[0] <= sr.success.iloc[-1]                         # worst early returns -> lowest success
    assert pl.median_table(res).shape[0] == len(res.years)


def test_config_fallback_never_raises(tmp_path):
    (tmp_path / "personal.json").write_text("{not json")
    cfg = pl.load_config([tmp_path])
    assert cfg.brackets["mfj"].tax(100_000, 1.0) > 0


def test_config_ignores_target_alloc_and_engine_conversion_figures(tmp_path):
    import json
    (tmp_path / "personal.json").write_text(json.dumps({"_PERSONAL": {}, "_TARGET_ALLOC": {"annual_conversion": 217598}}))
    (tmp_path / "retirement_engine.json").write_text(json.dumps({"_RETIREMENT_ENGINE": {"plan_year": 2026, "monthly_to_roth": 35650}}))
    cfg = pl.load_config([tmp_path])
    assert not hasattr(cfg, "annual_conversion") and not hasattr(cfg, "engine_conversion")
    assert not any("conversion" in n.lower() for n in cfg.notes)
    assert pl.default_params(cfg).conv_amount == 200_000                 # guidance, not 217,598 / 427,800


def test_actual_prior_conversion_raises_irmaa_lookback_magi():
    cfg = mkcfg()
    rows = pl._DEF_IRMAA["mfj"]
    cfg.irmaa["mfj"] = (np.array([r[0] if r[0] is not None else np.inf for r in rows], float), np.array([r[1] + r[2] for r in rows], float))
    cfg.irmaa_ok = True
    base = full_params(n_paths=2, sigma=0.0, start_year=2027, pre_magi=100_000.0)
    a = pl.simulate(base, cfg)
    b = pl.simulate(replace(base, prior_conv=(0.0, 316_198.0)), cfg)      # 2026 actual conversion -> 2028 IRMAA MAGI
    j = list(a.years).index(2028)
    assert b.arr["irmaa"][0, j] > a.arr["irmaa"][0, j]
    assert b.arr["irmaa"][0, list(b.years).index(2027)] == a.arr["irmaa"][0, list(a.years).index(2027)]


# ------------------------------------------------------------------ Roth conversion default (gap years)
def _cfg_1966(month=11, dated=True):
    cfg = mkcfg(birth_p=1966, birth_s=1966)
    cfg.retirement_year = 2027
    cfg.birth_month_p = cfg.birth_month_s = month
    cfg.ss_start_p = {67: (2033, 12), 62: (2029, 1), 65: (2031, 12), 70: (2036, 12)} if dated else {}
    return cfg


def test_default_conversion_is_200k_and_ends_in_last_gap_year():
    assert pl.DEFAULT_ANNUAL_CONVERSION == 200_000
    cfg = _cfg_1966()
    P = pl.default_params(cfg)
    assert P.conv_amount == 200_000 and P.ss_claim_p == 67
    assert pl.ss_start_primary(cfg, 67) == (2033, 12)
    assert P.conv_until_year == 2033 == pl.gap_end_year(cfg, 67)        # only 1 month of SS in 2033: still a gap year
    # follows the primary's claim age (dated anchors, then birth-month derivation for other ages)
    assert pl.default_params(cfg, ss_claim_p=62).conv_until_year == 2028
    assert pl.gap_end_year(cfg, 62) == 2028                                # personal.json date 2029-01: 12 months -> year before
    assert pl.gap_end_year(cfg, 65) == 2031 and pl.gap_end_year(cfg, 70) == 2036
    assert pl.default_params(cfg, ss_claim_p=70).conv_until_year == 2036
    assert pl.gap_end_year(cfg, 66) == 2032                                # derived: Dec 2032 start (1 month) -> 2032
    # no month information: SS assumed to start in January -> year before
    assert pl.gap_end_year(_cfg_1966(month=None, dated=False), 67) == 2032
    # more than 6 months of SS in the claim year -> the year before (birth month Jan -> first payment Feb 2033, 11 months)
    assert pl.gap_end_year(_cfg_1966(month=1, dated=False), 67) == 2032
    # an explicit override still wins
    assert pl.default_params(cfg, conv_until_year=2040, conv_amount=1.0).conv_until_year == 2040


def test_first_ss_year_is_prorated_and_gap_year_converts():
    cfg = _cfg_1966()
    P = replace(pl.default_params(cfg), n_paths=2, sigma=0.0, start_year=2027, inflation=0.0, bal_trad=5_000_000.0)
    assert P.conv_until_year == 2033
    r = pl.simulate(P, cfg)
    yrs = list(r.years)
    ss0 = pl.ss_curve(cfg, 67) + P.ss_s67                  # primary + (same-age) spouse, who cannot start before the primary
    assert r.arr["ss"][0, yrs.index(2032)] == 0
    assert r.arr["ss"][0, yrs.index(2033)] == pytest.approx(ss0 * 1 / 12)          # Dec only
    assert r.arr["ss"][0, yrs.index(2034)] == pytest.approx(ss0)
    assert r.arr["conv"][0, yrs.index(2033)] > 0 and r.arr["conv"][0, yrs.index(2034)] == 0


def test_ss_fraction_and_start_months():
    assert pl.ss_first_year_fraction((2033, 12), 2032) == 0 and pl.ss_first_year_fraction((2033, 12), 2033) == pytest.approx(1 / 12)
    assert pl.ss_first_year_fraction((2033, 1), 2033) == 1.0 and pl.ss_first_year_fraction((2033, 7), 2040) == 1.0
    assert pl.ss_first_year_fraction((2033, 7), 2033) == pytest.approx(6 / 12)
    cfg = _cfg_1966(month=11, dated=False)
    assert pl.ss_start_primary(cfg, 67) == (2033, 12)                       # birth month + 1
    cfg.birth_month_p = 12
    assert pl.ss_start_primary(cfg, 67) == (2034, 1)                        # wraps into the next year
    assert pl.ss_start_label((2033, 12)) == "Dec 2033"


def test_spouse_first_year_prorated_and_waits_for_primary():
    cfg = mkcfg(birth_p=1960, birth_s=1960)
    cfg.birth_month_p, cfg.birth_month_s = 3, 8
    p = full_params(n_paths=2, sigma=0.0, ss_claim_p=70, ss_claim_s=62, ss_s67=24_024, inflation=0.0, start_year=2020, conv_amount=0.0)
    assert pl.ss_start_spouse(cfg, 62, 70) == max((2022, 9), (2030, 4)) == (2030, 4)
    r = pl.simulate(p, cfg)
    i70 = 1960 + 70 - 2020
    assert r.arr["ss"][0, i70] == pytest.approx(pl.ss_curve(cfg, 70) * 9 / 12 + pl.spousal_curve(62, 24_024) * 9 / 12)
    own = pl.simulate(replace(p, ss_s_spousal=False), cfg)
    assert own.arr["ss"][0, 1960 + 62 - 2020 + 1] > 0                              # own-record spouse starts at her own date


# ------------------------------------------------------------------ spousal Social Security
@pytest.mark.parametrize("claim,factor", [(62, 0.65), (63, 0.70), (64, 0.75), (65, 1 - (25 / 36 * 24) / 100),
                                          (66, 1 - (25 / 36 * 12) / 100), (67, 1.0), (68, 1.0), (70, 1.0)])
def test_spousal_factor(claim, factor):
    assert pl.spousal_factor(claim) == pytest.approx(factor)


def test_spousal_curve_values_from_24024():
    s67 = 24_024.0
    assert pl.spousal_curve(62, s67) == pytest.approx(0.65 * s67) == pytest.approx(15_615.6)      # 32.5% of the 48,048 PIA
    assert pl.spousal_curve(64, s67) == pytest.approx(0.75 * s67) == pytest.approx(18_018.0)
    assert pl.spousal_curve(67, s67) == pytest.approx(s67)
    assert pl.spousal_curve(70, s67) == pytest.approx(s67)                                          # no delayed credits


def test_spousal_start_not_before_primary_claim():
    cfg = mkcfg(birth_p=1960, birth_s=1960)
    p = full_params(n_paths=2, sigma=0.0, ss_claim_p=70, ss_claim_s=62, ss_s67=24_024, inflation=0.0, start_year=2020)
    r = pl.simulate(p, cfg)
    i62, i70 = 1960 + 62 - 2020, 1960 + 70 - 2020
    assert r.arr["ss"][0, i62:i70].max() == 0                                                       # spouse waits for the primary
    assert r.arr["ss"][0, i70] == pytest.approx(pl.ss_curve(cfg, 70) + pl.spousal_curve(62, 24_024))
    # own-record mode (not spousal) would start at 62
    own = pl.simulate(replace(p, ss_s_spousal=False), cfg)
    assert own.arr["ss"][0, i62] > 0


def test_collect_medicare_false_turns_irmaa_off_by_default():
    """Owner lives abroad (Taiwan), Part B/D not elected: personal.json collect_medicare=false -> no IRMAA by default."""
    from fr_analysis import planner as pl
    cfg = pl.load_config([])
    cfg.medicare_enrolled = False
    assert pl.default_params(cfg).use_irmaa is False
    cfg.medicare_enrolled = True
    assert pl.default_params(cfg).use_irmaa is True


def test_medicare_people_caps_irmaa_not_deductions():
    from fr_analysis import planner as pl
    from dataclasses import replace
    cfg = pl.load_config([]); cfg.filing = "mfj"; cfg.birth_p = 1950; cfg.birth_s = 1950
    import numpy as np
    for f, rows in pl._DEF_IRMAA.items():   # built-in tiers (rules.json absent in tests)
        cfg.irmaa[f] = (np.array([r[0] if r[0] is not None else np.inf for r in rows], float), np.array([r[1] + r[2] for r in rows], float))
    cfg.irmaa_ok = True
    P = replace(pl.default_params(cfg), start_year=2027, n_paths=50, pre_magi=2_000_000.0, conv_amount=0.0, use_irmaa=True)
    cfg.medicare_people = 2; two = pl.simulate(P, cfg).arr["irmaa"][:, 0].mean()
    cfg.medicare_people = 1; one = pl.simulate(P, cfg).arr["irmaa"][:, 0].mean()
    cfg.medicare_people = 0; zero = pl.simulate(P, cfg).arr["irmaa"][:, 0].mean()
    assert two > 0 and abs(one - two / 2) < 1e-6 * two and zero == 0


# ------------------------------------------------------------------ Taiwan basic income tax
def tw(overseas_usd, us_tax=0.0, fx=32.0, ded=7_500_000.0, ftc=True, regular=0.0):
    t, incl, basic = pl.taiwan_tax(np.array([overseas_usd], float), np.array([us_tax], float), fx, ded, 1_000_000.0, 0.20, regular, ftc)
    return float(t[0]) * fx, float(incl[0]), float(basic[0])         # tax in NT$


def test_taiwan_below_floor_excluded_and_below_deduction_zero():
    assert tw(30_000)[:2] == (0.0, 0.0)                              # NT$960k < 1M: none included
    t, incl, basic = tw(40_000)                                      # NT$1.28M: included, but basic income < 7.5M
    assert incl == pytest.approx(1_280_000) and basic == 0.0 and t == 0.0


def test_taiwan_basic_tax_no_ftc_and_fx():
    assert tw(10_000_000 / 32, ftc=False)[0] == pytest.approx((10_000_000 - 7_500_000) * 0.20)      # NT$500,000
    assert tw(10_000_000 / 40, fx=40.0, ftc=False)[0] == pytest.approx(500_000)
    assert tw(10_000_000 / 32, fx=32.0, ded=9_000_000, ftc=False)[0] == pytest.approx(200_000)       # larger deduction
    assert tw(10_000_000 / 32, regular=1_000_000, ftc=False)[0] == pytest.approx(700_000)


def test_taiwan_ftc_cap_and_difference():
    ov = 10_000_000 / 32
    assert tw(ov, us_tax=100_000)[0] == 0.0                          # credit (NT$3.2M) exceeds basic tax (NT$500k)
    assert tw(ov, us_tax=10_000)[0] == pytest.approx(500_000 - 320_000)
    assert tw(ov, us_tax=10_000, ftc=False)[0] == pytest.approx(500_000)


def tw_P(**kw):
    return full_params(use_taiwan=True, tw_ftc=False, n_paths=200, conv_amount=200_000, **kw)


def test_taiwan_off_is_identical_and_zero():
    cfg = mkcfg()
    a = pl.simulate(full_params(n_paths=200, conv_amount=200_000), cfg)
    b = pl.simulate(replace(full_params(n_paths=200, conv_amount=200_000), use_taiwan=False, tw_fx=40.0, tw_inc_ss=True), cfg)
    for k in a.arr:
        assert np.array_equal(a.arr[k], b.arr[k]), k
    assert not a.arr["tw_tax"].any() and not a.arr["tw_overseas"].any()


def test_taiwan_on_costs_tax_and_conversion_flag():
    cfg = mkcfg()
    off = pl.simulate(replace(tw_P(), use_taiwan=False), cfg)
    on = pl.simulate(tw_P(), cfg)
    assert (on.arr["tw_tax"] >= 0).all() and on.arr["tw_tax"].any()
    assert (pl.lifetime_tax(on) >= pl.lifetime_tax(off) - 1e-6).all()
    assert pl.balance_check(on) < 1.0
    no_conv = pl.simulate(replace(tw_P(), tw_inc_conv=False), cfg)
    cy = (on.years <= on.P.conv_until_year)
    assert np.median(no_conv.arr["tw_tax"][:, cy].sum(axis=1)) < np.median(on.arr["tw_tax"][:, cy].sum(axis=1))
    assert (no_conv.arr["tw_overseas"][:, cy] < on.arr["tw_overseas"][:, cy] + 1e-6).all()


def test_taiwan_ftc_reduces_tax_in_simulation():
    cfg = mkcfg()
    a = pl.simulate(tw_P(), cfg)
    b = pl.simulate(replace(tw_P(), tw_ftc=True), cfg)
    assert b.arr["tw_tax"].sum() <= a.arr["tw_tax"].sum() and b.arr["tw_tax"].sum() < a.arr["tw_tax"].sum() + 1e-9


def test_taiwan_indexing_and_headroom_table():
    cfg = mkcfg()
    res = pl.simulate(tw_P(), cfg)
    ded = pl.tw_deduction_series(res, cfg)
    assert ded[0] == pytest.approx(7_500_000 * (1.025) ** (res.years[0] - cfg.tax_year))
    flat = pl.simulate(replace(tw_P(), tw_index=False), cfg)
    assert (pl.tw_deduction_series(flat, cfg) == 7_500_000).all()
    tab = pl.taiwan_table(res, cfg)
    assert list(tab.columns[:3]) == ["Year", "Overseas income (NT$)", "Deduction (NT$)"] and len(tab) == len(res.years)
    assert "Taiwan tax" in pl.median_table(res).columns and "Taiwan tax" not in pl.median_table(replace(res, P=replace(res.P, use_taiwan=False))).columns


def test_taiwan_sweep_column():
    sw = pl.sweep_conversions(tw_P(), mkcfg(), [0.0, 300_000.0], n_paths=100)
    assert "tw_median" in sw and sw.tw_median.iloc[1] >= sw.tw_median.iloc[0]
