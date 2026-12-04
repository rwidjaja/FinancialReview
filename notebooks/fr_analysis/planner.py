"""Retirement spending & drawdown planner engine (pure numpy, no widgets).

    from fr_analysis import planner
    cfg = planner.load_config([data_dir, repo/'server'])            # tax tables, SS amounts, DOB years, ... (missing -> defaults)
    P   = planner.default_params(cfg, balances={"taxable": ..., "trad": ..., "roth": ...}, spend0=190_000)
    res = planner.simulate(P, cfg)                                  # Monte Carlo, vectorised over paths, annual steps
    planner.summary(res)                                            # success %, median legacy, lifetime tax ...
    planner.median_table(res, real=True)                            # per-year DataFrame (medians across paths)
    planner.solve_max_spend(P, cfg, target=0.90)                    # bisection on spending for a success target
    planner.sweep_conversions(P, cfg, [0, 5e4, 1e5, ...])           # lifetime tax / legacy / success vs conversion

Model (annual steps, all dollars nominal inside, reported real = start-year dollars):
  * Household: ages = year - birth year. Horizon = year the younger spouse reaches ``horizon_age``. Both alive throughout.
  * Accounts: taxable (basis tracked, LTCG on gains realised by sales, cash dividends taxed), traditional (rollover IRA +
    external 401k, owned by the primary => RMDs), Roth. One portfolio return applies to all accounts.
  * Order inside a year: spending is funded at the start of the year from SS + dividends + RMD + withdrawals, then the
    remaining balances earn the year's return (sequence risk is therefore slightly conservative).
  * Taxes: federal ordinary brackets, standard + 65+ + senior deduction (phase-out), SS provisional income, LTCG 0/15/20
    stacked on ordinary income, NIIT, optional flat state rate, IRMAA surcharge on a 2-year MAGI lookback. Tax is paid out of
    the same pool as spending, solved by fixed-point iteration (so withdrawals "gross up" for tax).
Not modelled: ACA subsidies, mortality / survivor events, state specifics, AMT, Medicare base premiums (assumed to be in spending).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import pandas as pd

STRATEGIES = {"taxable_first": "Taxable -> Traditional -> Roth",
              "proportional": "Proportional to balances",
              "bracket_fill": "Bracket-fill (traditional up to target bracket)"}

# --------------------------------------------------------------------------- defaults (used when JSON files are missing)
_DEF_BRACKETS = {
    "mfj": [(0.10, 0, 24440), (0.12, 24440, 99530), (0.22, 99530, 211950), (0.24, 211950, 398950),
            (0.32, 398950, 505800), (0.35, 505800, 768700), (0.37, 768700, None)],
    "single": [(0.10, 0, 12220), (0.12, 12220, 49765), (0.22, 49765, 105975), (0.24, 105975, 199475),
               (0.32, 199475, 252800), (0.35, 252800, 633650), (0.37, 633650, None)]}
_DEF_LTCG = {"mfj": [(0.0, 0, 98900), (0.15, 98900, 613700), (0.20, 613700, None)],
             "single": [(0.0, 0, 49450), (0.15, 49450, 545500), (0.20, 545500, None)]}
_DEF_IRMAA = {  # magi_to, full Part B monthly, full Part D surcharge monthly (per person)
    "mfj": [(218000, 202.9, 0.0), (274000, 284.1, 12.9), (342000, 405.8, 33.3), (410000, 527.5, 53.8),
            (750000, 649.2, 74.2), (None, 689.9, 81.0)],
    "single": [(109000, 202.9, 0.0), (137000, 284.1, 12.9), (171000, 405.8, 33.3), (205000, 527.5, 53.8),
               (500000, 649.2, 74.2), (None, 689.9, 81.0)]}
_DEF_RMD = {72: 27.4, 73: 26.5, 74: 25.5, 75: 24.6, 76: 23.7, 77: 22.9, 78: 22.0, 79: 21.1, 80: 20.2, 81: 19.4, 82: 18.5,
            83: 17.7, 84: 16.8, 85: 16.0, 86: 15.2, 87: 14.4, 88: 13.7, 89: 12.9, 90: 12.2, 91: 11.5, 92: 10.8, 93: 10.1,
            94: 9.5, 95: 8.9, 96: 8.4, 97: 7.8, 98: 7.3, 99: 6.8, 100: 6.4}
# User decision: Roth conversions are sized to the low-income "gap years" between retirement and the primary's Social
# Security start; $200K/yr (today's $) is GUIDANCE for those future years. Conversions already done are ACTUAL records
# (data.load -> Bundle.conversions, from schwab_transactions) and feed the IRMAA lookback via Params.prior_conv.
# personal.json's _TARGET_ALLOC.annual_conversion and retirement_engine.json's monthly_to_roth are NOT conversion
# records (the latter is a monthly transfer setting) and are no longer read.
DEFAULT_ANNUAL_CONVERSION = 200_000.0
SPOUSAL_FRA = 67                        # full retirement age for anyone born 1960 or later
_DEF_SS = {62: 32544.0, 65: 41124.0, 67: 48048.0, 70: 60084.0}      # placeholder shape if personal.json lacks amounts


# --------------------------------------------------------------------------- config
class BracketTable:
    """Piecewise-linear tax function: ``tax(x, idx)`` with thresholds scaled by ``idx`` (inflation indexing)."""

    def __init__(self, rows):
        rows = [(float(r), float(lo), (None if hi is None else float(hi))) for r, lo, hi in rows]
        self.rates = np.array([r for r, _, _ in rows])
        self.lo = np.array([lo for _, lo, _ in rows] + [1e13])
        self.hi = np.array([(h if h is not None else np.inf) for _, _, h in rows])
        cum = [0.0]
        for i, r in enumerate(self.rates):
            cum.append(cum[-1] + r * (self.lo[i + 1] - self.lo[i]))
        self.cum = np.array(cum)

    def tax(self, x, idx=1.0):
        return idx * np.interp(np.asarray(x, dtype=float) / idx, self.lo, self.cum)

    def rate_at(self, x, idx=1.0):
        k = np.searchsorted(self.lo[:-1], np.asarray(x, dtype=float) / idx, side="right") - 1
        return np.where(np.asarray(x) <= 0, 0.0, self.rates[np.clip(k, 0, len(self.rates) - 1)])

    def ceiling(self, rate: float, idx=1.0) -> float:
        """Top of the bracket whose rate is ``rate`` (inf for the top bracket)."""
        k = int(np.argmin(np.abs(self.rates - rate)))
        return float(self.hi[k] * idx)


@dataclass
class Config:
    """Everything the engine reads from the JSON files (or defaults). Holds birth *years* only (no names / full DOBs)."""
    filing: str = "mfj"
    birth_p: int = 1966
    birth_s: int | None = 1966
    ss_amounts: dict = field(default_factory=lambda: dict(_DEF_SS))     # primary, annual, today's $, by claim age
    ss_claim_p: int = 67
    ss_claim_s: int = 67
    birth_month_p: int | None = None        # 1-12 (month only, never the full DOB); None -> benefits start in January of the claim year
    birth_month_s: int | None = None
    ss_start_p: dict = field(default_factory=dict)   # primary: claim age -> (year, month) of the first benefit month (personal.json dates)
    est_spending: float = 120_000.0
    medicare_enrolled: bool = True      # personal.json _PERSONAL.collect_medicare; False = Part B/D not elected -> no IRMAA
    medicare_people: int = 2            # personal.json _PERSONAL.medicare_people: max people who pay Part B/D premiums
    retirement_year: int = 2027
    conv_until_year: int | None = None
    external_trad: float = 0.0
    external_roth: float = 0.0
    tax_year: int = 2026
    std_ded: dict = field(default_factory=lambda: {"single": 15000.0, "mfj": 32200.0})
    age65_add: float = 1650.0
    senior_ded: float = 6000.0
    senior_expiry: int = 2028
    target_bracket: float = 0.24
    brackets: dict = field(default_factory=dict)       # filing -> BracketTable
    ltcg: dict = field(default_factory=dict)
    irmaa: dict = field(default_factory=dict)          # filing -> (thresholds array(len K-1 + inf), base_pb_pd(K,))
    irmaa_ok: bool = True
    niit_rate: float = 0.038
    niit_thr: dict = field(default_factory=lambda: {"mfj": 250000.0, "single": 200000.0})
    rmd: dict = field(default_factory=lambda: dict(_DEF_RMD))
    notes: list = field(default_factory=list)
    sources: dict = field(default_factory=dict)

    def tables(self, filing: str):
        return self.brackets[filing], self.ltcg[filing]


def _read(dirs, name):
    for d in dirs:
        p = Path(d) / name
        if p.exists():
            try:
                return json.loads(p.read_text()), str(p.parent)
            except Exception:
                return None, None
    return None, None


def _year(s):
    try:
        return int(str(s)[:4])
    except Exception:
        return None


def _month(s):
    """Month (1-12) of an ISO-like date string, or None."""
    try:
        m = int(str(s)[5:7])
        return m if 1 <= m <= 12 else None
    except Exception:
        return None


def load_config(dirs) -> Config:
    """Read personal.json / tax_brackets.json / rules.json from the first dir containing them.
    Never raises: every missing piece falls back to a documented default and adds a note."""
    cfg = Config()
    n = cfg.notes
    pj, src = _read(dirs, "personal.json")
    P = (pj or {}).get("_PERSONAL", {})
    if pj is None:
        n.append("personal.json not found: using placeholder household (two people age ~60), SS and spending are editable below")
    else:
        cfg.sources["personal"] = "found"
        cfg.filing = "mfj" if str(P.get("filing_status", "MFJ")).lower().startswith("m") else "single"
        cfg.birth_p = _year(P.get("dob")) or cfg.birth_p
        cfg.birth_month_p = _month(P.get("dob"))
        sp = P.get("spouse") or {}
        cfg.birth_month_s = _month(sp.get("dob"))
        cfg.birth_s = _year(sp.get("dob")) if cfg.filing == "mfj" else None
        if cfg.filing == "mfj" and cfg.birth_s is None:
            cfg.birth_s = cfg.birth_p
            n.append("spouse DOB missing: assumed same age as primary")
        cfg.ss_claim_p = int(P.get("ss_start_age", 67) or 67)
        cfg.ss_claim_s = int(sp.get("ss_start_age", cfg.ss_claim_p) or cfg.ss_claim_p)
        cfg.est_spending = float(P.get("estimated_spending", cfg.est_spending) or cfg.est_spending)
        if "collect_medicare" in P:
            cfg.medicare_enrolled = bool(P.get("collect_medicare"))
            if not cfg.medicare_enrolled:
                n.append("personal.json collect_medicare = false: Medicare Part B/D not elected (living abroad), IRMAA off by default")
        cfg.medicare_people = int(P.get("medicare_people", cfg.medicare_people) or 0)
        cfg.retirement_year = int(P.get("retirement_year", cfg.retirement_year) or cfg.retirement_year)
        ss = {}
        for k, v in (P.get("social_security") or {}).items():
            try:
                ss[int(k.split("_")[1])] = float(v["annual"])
            except Exception:
                continue
            try:
                d = str(v["date"])
                cfg.ss_start_p[int(k.split("_")[1])] = (int(d[:4]), int(d[5:7]))
            except Exception:
                pass
        if len(ss) >= 2:
            cfg.ss_amounts = dict(sorted(ss.items()))
        else:
            n.append("personal.json has no social_security amounts: using placeholder SS curve")
        ta = pj.get("_TARGET_ALLOC", {}) or {}
        ext = ta.get("external_accounts", {}) or {}
        cfg.external_trad = float(ext.get("k401", 0) or 0)
        cfg.external_roth = float(ext.get("k401_roth", 0) or 0)
        cfg.target_bracket = float((pj.get("_TAX_SETTINGS", {}) or {}).get("target_bracket_rate", 24) or 24) / 100
    cfg.conv_until_year = None      # derived in default_params (the year before the primary's SS claim year)
    tj, _ = _read(dirs, "tax_brackets.json")
    T = (tj or {}).get("_TAX_BRACKETS")
    if T:
        cfg.sources["tax_brackets"] = "found"
        cfg.tax_year = int(T.get("year", cfg.tax_year))
        cfg.std_ded = {"single": float(T.get("standard_deduction_single", 15000)), "mfj": float(T.get("standard_deduction_mfj", 32200))}
        cfg.age65_add = float(T.get("age_65_additional_deduction_per_person", cfg.age65_add))
        cfg.senior_ded = float(T.get("senior_deduction_per_person", cfg.senior_ded))
        cfg.senior_expiry = int(T.get("senior_deduction_expires_year", cfg.senior_expiry))
    else:
        n.append("tax_brackets.json not found: using built-in 2026 federal brackets")
    rj, _ = _read(dirs, "rules.json")
    eng = (rj or {}).get("_TAX_RULE_ENGINE", {}) or {}
    for f in ("mfj", "single"):
        b = (T or {}).get(f"brackets_{f}")
        cfg.brackets[f] = BracketTable([(x["rate"], x["min"], x["max"]) for x in b]) if b else BracketTable(_DEF_BRACKETS[f])
        lt = eng.get(f"ltcg_brackets_{f}")
        cfg.ltcg[f] = BracketTable([(x["rate"], x["min"], x["max"]) for x in lt]) if lt else BracketTable(_DEF_LTCG[f])
    if not eng.get("ltcg_brackets_mfj"):
        n.append("rules.json LTCG brackets missing: using built-in 2026 0/15/20 thresholds")
    cfg.niit_rate = float(eng.get("niit_rate", cfg.niit_rate))
    cfg.niit_thr = {"mfj": float(eng.get("niit_threshold_mfj", 250000)), "single": float(eng.get("niit_threshold_single", 200000))}
    tiers = (rj or {}).get("_IRMAA_TIERS")
    if tiers and tiers.get("mfj") and tiers.get("single"):
        for f in ("mfj", "single"):
            rows = tiers[f]
            thr = np.array([(r["magi_to"] if r.get("magi_to") is not None else np.inf) for r in rows], dtype=float)
            cfg.irmaa[f] = (thr, np.array([r["part_b_monthly"] + r["part_d_monthly"] for r in rows], dtype=float))
    else:
        cfg.irmaa_ok = False
        n.append("rules.json _IRMAA_TIERS missing: IRMAA surcharge skipped")
        for f in ("mfj", "single"):
            cfg.irmaa[f] = (np.array([np.inf]), np.array([0.0]))
    rm = (rj or {}).get("_RMD_FACTORS")
    if rm:
        cfg.rmd = {int(k): float(v) for k, v in rm.items() if str(k).isdigit()}
    else:
        n.append("rules.json _RMD_FACTORS missing: using IRS Uniform Lifetime Table defaults")
    return cfg


def rmd_start_age(birth_year: int) -> int:
    """SECURE 2.0: 73 for birth years 1951-1959, 75 for 1960+ (72 for 1950 and earlier; rare here)."""
    return 75 if birth_year >= 1960 else 73 if birth_year >= 1951 else 72


def rmd_factor(cfg: Config, age: int) -> float:
    ks = sorted(cfg.rmd)
    return cfg.rmd[min(max(age, ks[0]), ks[-1])]


# --------------------------------------------------------------------------- parameters
@dataclass(frozen=True)
class Params:
    start_year: int = 2027
    horizon_age: int = 95
    horizon_basis: str = "younger"          # whose age ``horizon_age`` refers to: younger / older spouse
    filing: str = "mfj"
    # balances at plan start (today's $)
    bal_taxable: float = 3_200_000.0
    bal_trad: float = 1_000_000.0
    bal_roth: float = 800_000.0
    basis_ratio: float = 0.85
    # social security
    ss_claim_p: int = 67
    ss_claim_s: int = 67
    ss_s67: float = 24_000.0               # spouse annual benefit at 67, today's $ (assumption when not provided)
    ss_s_spousal: bool = True              # ss_s67 is a SPOUSAL benefit: reduced if early, no credits after 67, not before the primary claims
    ss_cut_pct: float = 0.0                 # benefit haircut from ss_cut_year (trust fund scenario)
    ss_cut_year: int = 2034
    # spending (real, start-year $)
    spend0: float = 190_000.0
    go_end_age: int = 75
    slow_end_age: int = 85
    mult_go: float = 1.0
    mult_slow: float = 0.90
    mult_nogo: float = 0.80
    guardrails: bool = False
    gk_band: float = 0.20
    gk_step: float = 0.10
    # macro / tax switches
    inflation: float = 0.025
    index_brackets: bool = True
    state_rate: float = 0.0
    use_niit: bool = True
    use_irmaa: bool = True
    pre_magi: float = 300_000.0            # MAGI assumed (excluding Roth conversions) for the two years before the plan (IRMAA lookback)
    prior_conv: tuple = (0.0, 0.0)         # ACTUAL Roth conversions ($, nominal) in the 2 years before start_year (start-2, start-1); added to that year's MAGI
    yield_taxable: float = 0.03
    qual_frac: float = 0.60
    heir_tax: float = 0.24
    # Taiwan basic income tax (所得基本稅額, estimate; OFF by default)
    use_taiwan: bool = False
    tw_fx: float = 32.0                     # NT$ per US$
    tw_deduction_ntd: float = 7_500_000.0
    tw_floor_ntd: float = 1_000_000.0       # overseas income below this: none of it is included
    tw_rate: float = 0.20
    tw_regular_income_ntd: float = 0.0      # Taiwan regular taxable income (assumed none: no Taiwan-source income)
    tw_index: bool = True                   # index the deduction with inflation
    tw_ftc: bool = True                     # foreign tax credit for US federal tax
    tw_inc_div: bool = True                 # overseas income counted: dividends & interest of the taxable account
    tw_inc_gains: bool = True               # realised capital gains
    tw_inc_trad: bool = True                # traditional IRA withdrawals / RMDs
    tw_inc_conv: bool = True                # Roth conversions
    tw_inc_ss: bool = False                 # Social Security benefits
    tw_inc_roth: bool = False               # Roth withdrawals
    # withdrawal strategy
    strategy: str = "taxable_first"
    target_bracket: float = 0.24
    conv_amount: float = 0.0               # gross, today's $ per year
    conv_until_year: int = 2032             # default_params derives it: the last gap year before the primary's SS income (gap_end_year)
    # returns
    model: str = "parametric"              # or "bootstrap"
    mu: float = 0.05                       # arithmetic mean REAL return
    sigma: float = 0.12
    student_t: bool = False
    t_df: float = 5.0
    boot_block: int = 21
    boot_recenter: bool = True
    n_paths: int = 2000
    seed: int = 12345


def default_params(cfg: Config, balances: dict | None = None, spend0: float | None = None, **kw) -> Params:
    bal = balances or {}
    p = Params(start_year=cfg.retirement_year, filing=cfg.filing,
               bal_taxable=float(bal.get("taxable", 3_200_000)), bal_trad=float(bal.get("trad", 1_000_000)) + cfg.external_trad,
               bal_roth=float(bal.get("roth", 800_000)) + cfg.external_roth, basis_ratio=float(bal.get("basis_ratio", 0.85)),
               ss_claim_p=int(np.clip(cfg.ss_claim_p, 62, 70)), ss_claim_s=int(np.clip(cfg.ss_claim_s, 62, 70)),
               ss_s67=0.5 * float(np.interp(67, *zip(*sorted(cfg.ss_amounts.items())))) if cfg.birth_s else 0.0,
               spend0=float(spend0 if spend0 else cfg.est_spending), target_bracket=cfg.target_bracket,
               conv_amount=DEFAULT_ANNUAL_CONVERSION, use_irmaa=bool(cfg.medicare_enrolled))
    p = replace(p, **kw) if kw else p
    if "conv_until_year" not in kw:      # follows the (possibly overridden) primary claim age
        p = replace(p, conv_until_year=cfg.conv_until_year or gap_end_year(cfg, p.ss_claim_p))
    return p


def _start_ym(birth_year: int, birth_month: int | None, claim: int) -> tuple[int, int]:
    """First benefit (year, month) for a claim age: the month after the claim-age birthday month (January when unknown)."""
    if not birth_month:
        return int(birth_year) + int(claim), 1
    return (int(birth_year) + int(claim) + (1 if birth_month == 12 else 0), birth_month % 12 + 1)


def ss_start_primary(cfg: Config, claim: int) -> tuple[int, int]:
    """(year, month) of the primary's first SS payment: the personal.json date for that claim age when present
    (e.g. age_67 -> 2033-12), else birth month + 1 of the claim-age year."""
    return cfg.ss_start_p.get(int(claim)) or _start_ym(cfg.birth_p, cfg.birth_month_p, claim)


def ss_start_spouse(cfg: Config, claim_s: int, claim_p: int, spousal: bool = True) -> tuple[int, int]:
    """Spouse's first SS month: own claim month, but a spousal benefit never starts before the primary's (lexicographic max)."""
    own = _start_ym(cfg.birth_s, cfg.birth_month_s, claim_s)
    return max(own, ss_start_primary(cfg, claim_p)) if spousal else own


def ss_first_year_fraction(start: tuple[int, int], year: int) -> float:
    """Share of a calendar year's SS paid: 0 before the start year, (13 - month)/12 in it, 1 afterwards."""
    return 0.0 if year < start[0] else (13 - start[1]) / 12.0 if year == start[0] else 1.0


def ss_start_label(start: tuple[int, int]) -> str:
    import calendar
    return f"{calendar.month_abbr[start[1]]} {start[0]}"


def gap_end_year(cfg: Config, ss_claim_p: int) -> int:
    """Last Roth-conversion "gap year": the primary's SS claim year itself when SS covers at most 6 months of it
    (e.g. first payment Dec 2033 -> 2033 still has 1 month of SS, so it is a gap year), else the year before.
    Needs the first-benefit month (personal.json date, or birth month + 1); with no month known SS is assumed to start in
    January and the gap ends the year before."""
    y, m = ss_start_primary(cfg, ss_claim_p)
    return y if (13 - m) <= 6 else y - 1


def spousal_factor(claim: float, fra: int = SPOUSAL_FRA) -> float:
    """Fraction of the full (age-FRA) spousal benefit paid when the spouse claims at ``claim`` (62..).
    SSA rules: no delayed-retirement credits after FRA (factor stays 1.0); before FRA the benefit is reduced by 25/36 of
    1% per month for the first 36 months and 5/12 of 1% per month beyond that. FRA 67 -> age 62 (60 months early) pays
    100% - 25% - 10% = 65% of the full spousal amount (= 32.5% of the worker's PIA)."""
    m = max(0.0, (fra - float(claim)) * 12.0)
    red = (25.0 / 36.0) * min(m, 36.0) + (5.0 / 12.0) * max(m - 36.0, 0.0)
    return 1.0 - red / 100.0


def spousal_curve(claim: int, s67: float, fra: int = SPOUSAL_FRA) -> float:
    """Annual spousal benefit (today's $) at claim age ``claim`` given the full spousal amount ``s67`` at FRA
    (default assumption: 50% of the primary's age-67 benefit). Reduced if early, never increased after FRA."""
    return float(s67) * spousal_factor(claim, fra)


def ss_curve(cfg: Config, claim: int, ref67: float | None = None) -> float:
    """Annual real benefit when claiming at ``claim`` (62..70, interpolated between the provided anchor ages).
    ``ref67`` rescales the primary's curve to another person's age-67 benefit."""
    ages, vals = zip(*sorted(cfg.ss_amounts.items()))
    v = float(np.interp(claim, ages, vals))
    if ref67 is not None:
        v *= ref67 / float(np.interp(67, ages, vals))
    return v


# --------------------------------------------------------------------------- tax kernel (vectorised)
@dataclass
class _Yr:
    """Per-year scalars shared by every path."""
    idx: float            # bracket indexing factor
    std: float
    seniors: int          # people 65+
    senior_on: bool
    senior_thr: float
    ss_t1: float
    ss_t2: float
    niit_thr: float
    br: BracketTable
    lt: BracketTable


def ss_taxable(other, ss, t1, t2):
    """Taxable Social Security (provisional-income formula). ``other`` = AGI excluding SS (+ tax-exempt interest)."""
    pi = other + 0.5 * ss
    tier1 = np.minimum(np.clip(pi - t1, 0, t2 - t1) * 0.5, 0.5 * ss)
    tier2 = np.clip(pi - t2, 0, None) * 0.85
    return np.minimum(0.85 * ss, tier1 + tier2)


def _core(ordinc, qual, ss, y: _Yr, senior_amt: float):
    other = ordinc + qual
    tss = ss_taxable(other, ss, y.ss_t1, y.ss_t2)
    agi = other + tss
    ded = y.std + (np.maximum(senior_amt * y.seniors - 0.06 * np.maximum(agi - y.senior_thr, 0), 0.0) if y.senior_on else 0.0)
    ti = np.maximum(agi - ded, 0.0)
    qti = np.minimum(qual, ti)
    return tss, agi, ded, ti, ti - qti, qti


def tax_calc(ordinc, qual, ss, y: _Yr, senior_amt: float, nii, state_rate=0.0, niit_rate=0.0, marg=True):
    """Federal tax on ordinary income ``ordinc`` (excl SS), qualified income ``qual`` (LTCG + qualified dividends) and gross SS.
    Returns dict of arrays: ord_tax, ltcg_tax, niit, state, agi, ti_ord, marg, tss."""
    tss, agi, ded, ti, ord_ti, qti = _core(ordinc, qual, ss, y, senior_amt)
    ord_tax = y.br.tax(ord_ti, y.idx)
    lt_tax = y.lt.tax(ord_ti + qti, y.idx) - y.lt.tax(ord_ti, y.idx)
    niit = niit_rate * np.minimum(nii, np.maximum(agi - y.niit_thr, 0)) if niit_rate else 0.0 * agi
    state = state_rate * np.maximum(agi - tss - y.std, 0) if state_rate else 0.0 * agi
    return dict(ord_tax=ord_tax, ltcg_tax=lt_tax, niit=niit, state=state, agi=agi, ti_ord=ord_ti, tss=tss,
                marg=y.br.rate_at(ord_ti, y.idx) if marg else None, total=ord_tax + lt_tax + niit + state)


def taiwan_tax(overseas, us_tax, fx=32.0, deduction_ntd=7_500_000.0, floor_ntd=1_000_000.0, rate=0.20,
               regular_ntd=0.0, ftc=True):
    """Taiwan basic income tax (estimate). ``overseas`` and ``us_tax`` in US$ (arrays); ``deduction_ntd`` already indexed.
    Overseas income below ``floor_ntd`` is excluded entirely, at or above it ALL is included.
    basic tax = max(0, regular + included - deduction) * rate; credit = min(US tax in NT$, basic tax) when ``ftc``;
    tax due = basic tax - credit. Returns (tax_usd, included_overseas_ntd, basic_tax_ntd)."""
    ov = np.asarray(overseas, float) * fx
    incl = np.where(ov >= floor_ntd, ov, 0.0)
    basic = np.maximum(regular_ntd + incl - deduction_ntd, 0.0) * rate
    credit = np.minimum(np.asarray(us_tax, float) * fx, basic) if ftc else 0.0
    return np.maximum(basic - credit, 0.0) / fx, incl, basic


# --------------------------------------------------------------------------- return generation
_SHOCK_CACHE: dict = {}


def _shocks(P: Params, years: int, hist: np.ndarray | None):
    """Seeded standardised annual shocks: parametric z (N, Y) or bootstrap annual log-returns (demeaned unless disabled)."""
    key = (P.model, P.n_paths, years, P.seed, P.student_t, P.t_df, P.boot_block, None if hist is None else (len(hist), float(hist.sum())))
    if key in _SHOCK_CACHE:
        return _SHOCK_CACHE[key]
    rng = np.random.default_rng(P.seed)
    N = P.n_paths
    if P.model == "bootstrap" and hist is not None and len(hist) > P.boot_block * 2:
        lr = np.log1p(hist)
        cs = np.concatenate([[0.0], np.cumsum(lr)])
        blocks = 252 // P.boot_block
        starts = rng.integers(0, len(lr) - P.boot_block + 1, size=(N, years, blocks))
        out = (cs[starts + P.boot_block] - cs[starts]).sum(axis=2)
        out = out * (252 / (blocks * P.boot_block))                   # exact 252-day year when block does not divide 252
    else:
        z = rng.standard_t(P.t_df, size=(N, years)) * np.sqrt((P.t_df - 2) / P.t_df) if P.student_t else rng.standard_normal((N, years))
        out = z
    if len(_SHOCK_CACHE) > 12:
        _SHOCK_CACHE.clear()
    _SHOCK_CACHE[key] = out
    return out


def real_returns(P: Params, years: int, hist: np.ndarray | None = None) -> np.ndarray:
    """(N, years) simple REAL annual returns. Parametric: mu + sigma*z. Bootstrap: resampled history blocks, optionally
    re-centred so the arithmetic mean equals ``mu`` (keeps the sample's volatility/shape)."""
    s = _shocks(P, years, hist)
    if P.model == "bootstrap" and hist is not None and len(hist) > P.boot_block * 2:
        if P.boot_recenter:
            m = np.log1p(P.mu) - 0.5 * s.var() - s.mean()
            return np.maximum(np.expm1(s + m), -0.9)
        return np.maximum(np.expm1(s), -0.9)
    return np.maximum(P.mu + P.sigma * s, -0.9)


# --------------------------------------------------------------------------- simulation
@dataclass
class Result:
    P: Params
    years: np.ndarray
    age_p: np.ndarray
    age_s: np.ndarray
    defl: np.ndarray                 # (Y,) price level, 1 at start year
    arr: dict                        # name -> (N, Y) nominal arrays
    start_total: np.ndarray          # (N, Y+1) total balances incl. initial (nominal)
    ret_real: np.ndarray
    failed: np.ndarray               # (N,) bool
    fail_idx: np.ndarray             # (N,) year index of first shortfall (-1 none)
    notes: list = field(default_factory=list)

    @property
    def N(self):
        return self.P.n_paths


def _phase(P: Params, age: int) -> float:
    return P.mult_go if age < P.go_end_age else P.mult_slow if age < P.slow_end_age else P.mult_nogo


def simulate(P: Params, cfg: Config, hist: np.ndarray | None = None, rets: np.ndarray | None = None) -> Result:
    """Monte Carlo over ``P.n_paths`` paths. ``rets`` (N, Y) real returns may be supplied for tests."""
    f = P.filing
    br, lt = cfg.tables(f)
    byp, bys = cfg.birth_p, (cfg.birth_s if f == "mfj" else None)
    last_birth = (min if P.horizon_basis == "older" else max)(byp, bys or byp)
    end_year = last_birth + P.horizon_age
    years = np.arange(P.start_year, end_year + 1)
    Y = len(years)
    if Y < 1:
        raise ValueError("horizon before start year")
    N = P.n_paths
    rr = real_returns(P, Y, hist) if rets is None else rets
    pi = P.inflation
    defl = (1 + pi) ** np.arange(Y)
    rn = (1 + rr) * (1 + pi) - 1
    rn = np.maximum(rn, -0.9)

    T = np.full(N, float(P.bal_taxable)); B = T * float(np.clip(P.basis_ratio, 0, 1))
    I = np.full(N, float(P.bal_trad)); R = np.full(N, float(P.bal_roth))
    tot0 = T + I + R
    lvl = np.full(N, float(P.spend0)); iwr = lvl / np.maximum(tot0, 1.0)
    magi_hist = [np.full(N, P.pre_magi + float(P.prior_conv[0])), np.full(N, P.pre_magi + float(P.prior_conv[1]))]
    keys = ["spend_target", "spend_met", "ss", "div", "rmd", "w_taxable", "w_trad", "w_roth", "conv", "agi", "ti_ord",
            "tax_ord", "tax_ltcg", "niit", "state", "irmaa", "marg", "tier", "T", "I", "R", "gain", "growth", "w_total",
            "tw_tax", "tw_overseas"]
    A = {k: np.zeros((N, Y)) for k in keys}
    start_total = np.zeros((N, Y + 1)); start_total[:, 0] = tot0
    fail_idx = np.full(N, -1)
    strat = P.strategy
    ceil_rate = P.target_bracket
    thr_irm, prem_irm = cfg.irmaa[f]
    q, yld = P.qual_frac, float(np.clip(P.yield_taxable, 0, 0.06))
    ss0_p = ss_curve(cfg, P.ss_claim_p)
    st_p = ss_start_primary(cfg, P.ss_claim_p)
    st_s = ss_start_spouse(cfg, P.ss_claim_s, P.ss_claim_p, P.ss_s_spousal) if bys else (9999, 1)
    if not bys:
        ss0_s = 0.0
    elif P.ss_s_spousal:
        ss0_s = spousal_curve(P.ss_claim_s, P.ss_s67)
    else:
        ss0_s = ss_curve(cfg, P.ss_claim_s, P.ss_s67)

    for j, yr in enumerate(years):
        ap, as_ = yr - byp, (yr - bys if bys else -1)
        infl = defl[j]
        idx = (1 + pi) ** (yr - cfg.tax_year) if P.index_brackets else 1.0
        idx = max(idx, 1.0) if P.index_brackets else 1.0
        seniors = int(ap >= 65) + int(bool(bys) and as_ >= 65)            # 65+ count: tax deductions
        on_medicare = min(seniors, int(cfg.medicare_people))               # only enrolled people pay IRMAA
        thr_sen = 150000.0 if f == "mfj" else 75000.0
        t1, t2 = (32000.0, 44000.0) if f == "mfj" else (25000.0, 34000.0)
        y = _Yr(idx, cfg.std_ded[f] * idx + cfg.age65_add * seniors * idx, seniors, yr <= cfg.senior_expiry, thr_sen, t1, t2,
                cfg.niit_thr[f], br, lt)
        # ---- spending
        phase = _phase(P, max(ap, as_))
        Ptot = T + I + R
        if P.guardrails:
            if j > 0:
                new = lvl * (1 + pi)
                wr = new / np.maximum(Ptot, 1.0)
                skip = (rn[:, j - 1] < 0) & (wr > iwr)
                new = np.where(skip, lvl, new)
                wr = new / np.maximum(Ptot, 1.0)
                cut = (wr > iwr * (1 + P.gk_band)) & (Y - j > 15)
                up = wr < iwr * (1 - P.gk_band)
                lvl = new * np.where(cut, 1 - P.gk_step, np.where(up, 1 + P.gk_step, 1.0))
            S = lvl * phase
        else:
            S = np.full(N, P.spend0 * infl * phase)
        # ---- social security (scalar per year, nominal)
        ss = 0.0
        ss += ss0_p * ss_first_year_fraction(st_p, yr)          # first year pro-rated by the start month
        if bys:                                                 # spousal: never before the primary's start (ss_start_spouse)
            ss += ss0_s * ss_first_year_fraction(st_s, yr)
        ss *= infl * (1 - P.ss_cut_pct if yr >= P.ss_cut_year else 1.0)
        # ---- RMD (primary owns traditional), conversions
        rmd = I / rmd_factor(cfg, ap) if ap >= rmd_start_age(byp) else np.zeros(N)
        cap_fix = np.maximum(I - rmd, 0.0)
        cfix_amt = P.conv_amount * infl if yr <= P.conv_until_year else 0.0
        cfix = np.minimum(cfix_amt, cap_fix)
        I_av = cap_fix - cfix
        # ---- IRMAA from MAGI two years ago (people on Medicare = those 65+)
        irm = np.zeros(N); tier = np.zeros(N)
        if P.use_irmaa and cfg.irmaa_ok and on_medicare:
            mg = magi_hist[j]
            tier = np.searchsorted(thr_irm, mg / idx, side="left").astype(float)
            irm = on_medicare * 12.0 * (prem_irm[tier.astype(int)] - prem_irm[0]) * idx
        tw_ded = P.tw_deduction_ntd * (max((1 + pi) ** (yr - cfg.tax_year), 1.0) if P.tw_index else 1.0)

        def tw_calc(tx, Div, gains, xIe, xR):
            """Taiwan basic tax from this year's decisions; the US federal tax (ord+LTCG+NIIT) is the foreign tax credit."""
            ov = (P.tw_inc_div * Div + P.tw_inc_gains * gains + P.tw_inc_trad * (rmd + xIe) + P.tw_inc_conv * cfix
                  + P.tw_inc_ss * ss + P.tw_inc_roth * xR)
            tw, _, _ = taiwan_tax(ov, tx["ord_tax"] + tx["ltcg_tax"] + tx["niit"], P.tw_fx, tw_ded, P.tw_floor_ntd, P.tw_rate,
                                  P.tw_regular_income_ntd, P.tw_ftc)
            return tw, ov

        # ---- fixed point on (tax, withdrawals)
        tau = np.zeros(N); xT = np.zeros(N); gains = np.zeros(N)
        g_frac = np.clip(1 - B / np.maximum(T, 1.0), 0, 1)
        for it in range(5):
            Div = yld * (T - xT)
            Dq = q * Div; Do = Div - Dq
            need = np.maximum(S + tau + irm - (ss + Div + rmd), 0.0)
            if strat == "proportional":
                tot = T + I_av + R
                take = np.minimum(need, tot); fr = take / np.where(tot > 0, tot, 1.0)
                xT, xIe, xR = T * fr, I_av * fr, R * fr
                short = need - take; Xe = xIe
            elif strat == "bracket_fill":
                lo = rmd + cfix
                X = _solve_fill(lo, I, Do, Dq + gains, ss, y, ceil_rate, cfg, P)
                Xe = np.clip(X - lo, 0, I_av)
                n1 = need - Xe
                n1 = np.maximum(n1, 0.0)
                xT = np.minimum(T, n1); n2 = n1 - xT
                xR = np.minimum(R, n2); n3 = n2 - xR
                xI2 = np.minimum(I_av - Xe, n3); short = n3 - xI2
                xIe = Xe + xI2
            else:
                xT = np.minimum(T, need); n1 = need - xT
                xIe = np.minimum(I_av, n1); n2 = n1 - xIe
                xR = np.minimum(R, n2); short = n2 - xR; Xe = np.zeros(N)
            gains = g_frac * xT
            ordinc = rmd + cfix + xIe + Do
            tx = tax_calc(ordinc, Dq + gains, ss, y, cfg.senior_ded, Div + gains, P.state_rate, cfg.niit_rate if P.use_niit else 0.0,
                          marg=False)
            tot_tax = tx["total"]
            if P.use_taiwan:
                tot_tax = tot_tax + tw_calc(tx, Div, gains, xIe, xR)[0]
            done = it > 0 and float(np.abs(tot_tax - tau).max()) < 0.5
            tau = tot_tax
            if done:
                break
        # ---- settle residuals exactly (tax from final decisions)
        Div = yld * (T - xT)
        Dq = q * Div; Do = Div - Dq
        gains = g_frac * xT
        tx = tax_calc(rmd + cfix + xIe + Do, Dq + gains, ss, y, cfg.senior_ded, Div + gains, P.state_rate,
                      cfg.niit_rate if P.use_niit else 0.0)
        tw_t, tw_o = (tw_calc(tx, Div, gains, xIe, xR) if P.use_taiwan else (np.zeros(N), np.zeros(N)))
        cash_in = ss + Div + rmd + xIe + xT + xR
        leftover = cash_in - (S - short) - tx["total"] - tw_t - irm
        d = np.maximum(-leftover, 0.0)
        dT = np.clip(np.minimum(T - xT - Div / (1 + rn[:, j]), d), 0, None); d -= dT
        dR = np.minimum(R - xR, d); d -= dR
        dI = np.minimum(I_av - xIe, d); d -= dI
        xT = xT + dT; xR = xR + dR; xIe = xIe + dI; short = short + d
        S_met = S - short
        leftover = np.maximum(leftover, 0.0)
        conv_extra = np.minimum(leftover, Xe) if strat == "bracket_fill" else np.zeros(N)
        reinv = leftover - conv_extra
        # ---- balances
        W = xT + rmd + xIe + xR
        T_base = T - xT
        frac_sold = xT / np.maximum(T, 1.0)
        Bn = B * (1 - frac_sold) + reinv
        I_a = I - rmd - cfix - xIe
        R_a = R - xR + cfix + conv_extra
        gr = 1 + rn[:, j]
        Tn = T_base * gr - Div + reinv
        In = I_a * gr
        Rn = R_a * gr
        start = T + I + R
        growth = rn[:, j] * (start - W + conv_extra)
        fi = (short > 1.0) & (fail_idx < 0)
        fail_idx[fi] = j
        for k, v in (("spend_target", S), ("spend_met", S_met), ("ss", np.full(N, ss)), ("div", Div), ("rmd", rmd),
                     ("w_taxable", xT), ("w_trad", rmd + xIe), ("w_roth", xR), ("conv", cfix + conv_extra), ("agi", tx["agi"]),
                     ("ti_ord", tx["ti_ord"]), ("tax_ord", tx["ord_tax"]), ("tax_ltcg", tx["ltcg_tax"]), ("niit", tx["niit"]),
                     ("state", tx["state"]), ("irmaa", irm), ("marg", tx["marg"]), ("tier", tier), ("T", Tn), ("I", In),
                     ("R", Rn), ("gain", gains), ("growth", growth), ("w_total", W), ("tw_tax", tw_t), ("tw_overseas", tw_o)):
            A[k][:, j] = v
        magi_hist.append(tx["agi"])
        T, B, I, R = Tn, np.minimum(Bn, Tn), In, Rn
        start_total[:, j + 1] = T + I + R
    return Result(P, years, years - byp, (years - bys) if bys else np.full(Y, -1), defl, A, start_total, rr,
                  fail_idx >= 0, fail_idx)


def _solve_fill(lo, I, Do, qual_est, ss, y: _Yr, rate, cfg, P):
    """Total traditional ordinary income X in [lo, I] that fills ordinary taxable income to the bracket ceiling (Newton)."""
    ceil = y.br.ceiling(rate, y.idx)
    if not np.isfinite(ceil):
        return np.maximum(I, lo)
    hi = np.maximum(I, lo)

    def f(X):
        return _core(X + Do, qual_est, ss, y, cfg.senior_ded)[4] - ceil

    X = lo.copy()
    for _ in range(5):
        f0 = f(X)
        slope = np.maximum((f(X + 1000.0) - f0) / 1000.0, 0.9)
        X = np.clip(X - f0 / slope, lo, hi)
    return X


# --------------------------------------------------------------------------- outputs
def _real(res: Result, a: np.ndarray) -> np.ndarray:
    return a / res.defl


def total_tax(res: Result) -> np.ndarray:
    """(N, Y) nominal federal + NIIT + state + IRMAA + Taiwan basic tax (0 when off)."""
    a = res.arr
    return a["tax_ord"] + a["tax_ltcg"] + a["niit"] + a["state"] + a["irmaa"] + a["tw_tax"]


def legacy(res: Result, after_tax: bool = True, real: bool = True) -> np.ndarray:
    """Final balance per path; traditional is haircut by the heirs' tax rate (taxable assets get a stepped-up basis)."""
    a = res.arr
    v = a["T"][:, -1] + a["R"][:, -1] + a["I"][:, -1] * (1 - (res.P.heir_tax if after_tax else 0.0))
    return v / res.defl[-1] if real else v


def lifetime_tax(res: Result, real: bool = True) -> np.ndarray:
    t = total_tax(res)
    return (t / res.defl).sum(axis=1) if real else t.sum(axis=1)


def summary(res: Result) -> dict:
    lg, lt = legacy(res), lifetime_tax(res)
    return dict(success=float(1 - res.failed.mean()), legacy_median=float(np.median(lg)), legacy_p10=float(np.percentile(lg, 10)),
                legacy_p90=float(np.percentile(lg, 90)), tax_median=float(np.median(lt)),
                spend_start=float(res.arr["spend_target"][0, 0] / res.defl[0]),
                years=len(res.years), irmaa_share=float((res.arr["irmaa"] > 0).any(axis=1).mean()))


def percentile_paths(res: Result, qs=(5, 25, 50, 75, 95), real=True) -> pd.DataFrame:
    """Total portfolio at year start (index = year, plus a final end-of-horizon row) per percentile."""
    tot = res.start_total / np.concatenate([res.defl, [res.defl[-1] * (1 + res.P.inflation)]]) if real else res.start_total
    idx = list(res.years) + [res.years[-1] + 1]
    return pd.DataFrame(np.percentile(tot, qs, axis=0).T, index=idx, columns=[f"p{q}" for q in qs])


def depletion_curve(res: Result) -> pd.Series:
    """P(portfolio depleted / spending unmet) by end of each year."""
    return pd.Series([(res.fail_idx.__ge__(0) & (res.fail_idx <= j)).mean() for j in range(len(res.years))], index=res.years)


def tw_deduction_series(res: Result, cfg: Config) -> np.ndarray:
    """Nominal NT$ basic-income deduction per year (indexed like the simulation does)."""
    P = res.P
    f = np.array([max((1 + P.inflation) ** (int(y) - cfg.tax_year), 1.0) if P.tw_index else 1.0 for y in res.years])
    return P.tw_deduction_ntd * f


def taiwan_table(res: Result, cfg: Config) -> pd.DataFrame:
    """Per-year medians: overseas income counted vs the deduction (NT$, that year's nominal NT$) and the headroom in
    today's US$ (deduction - overseas income; negative = over the deduction)."""
    P, a = res.P, res.arr
    ded = tw_deduction_series(res, cfg)
    ov_ntd = np.median(a["tw_overseas"], axis=0) * P.tw_fx
    room = (ded / P.tw_fx - np.median(a["tw_overseas"], axis=0)) / res.defl
    return pd.DataFrame({"Year": res.years, "Overseas income (NT$)": ov_ntd, "Deduction (NT$)": ded,
                         "Room under deduction (US$)": room, "Taiwan tax": np.median(a["tw_tax"], axis=0) / res.defl})


def median_table(res: Result, real: bool = True) -> pd.DataFrame:
    """Per-year medians across paths (each column is its own median, so columns need not add up exactly)."""
    a, d = res.arr, (res.defl if real else np.ones_like(res.defl))
    med = lambda k: np.median(a[k], axis=0) / d
    tt = np.median(total_tax(res), axis=0) / d
    df = pd.DataFrame({
        "Year": res.years, "Age": res.age_p, "Spouse age": res.age_s,
        "Spending": med("spend_met"), "Social Security": med("ss"), "Dividends": med("div"),
        "Taxable sales": med("w_taxable"), "Traditional draw": med("w_trad"), "of which RMD": med("rmd"),
        "Roth draw": med("w_roth"), "Roth conversion": med("conv"), "Taxable income": med("ti_ord"),
        "Federal tax": (np.median(a["tax_ord"] + a["tax_ltcg"] + a["niit"], axis=0)) / d, "State tax": med("state"),
        "IRMAA": med("irmaa"), "Total tax": tt, "Marginal rate": np.median(a["marg"], axis=0),
        "IRMAA tier": np.median(a["tier"], axis=0),
        "Taxable end": med("T"), "Traditional end": med("I"), "Roth end": med("R")})
    if res.P.use_taiwan:
        df.insert(df.columns.get_loc("IRMAA") + 1, "Taiwan tax", med("tw_tax"))
        df.insert(df.columns.get_loc("Taiwan tax") + 1, "TW overseas income (NT$)", np.median(a["tw_overseas"], axis=0) * res.P.tw_fx)
    df["Total end"] = df[["Taxable end", "Traditional end", "Roth end"]].sum(axis=1)
    if res.age_s[0] < 0:
        df = df.drop(columns="Spouse age")
    return df


def solve_max_spend(P: Params, cfg: Config, target: float = 0.90, hist=None, n_paths: int | None = 500, rel_tol: float = 0.02,
                    max_iter: int = 14, start: float | None = None):
    """Largest starting real spending with success >= target (bracketing + regula falsi; success is monotone in spending).
    Returns (spend, curve) where curve = list of (spend, success) evaluated points. ``n_paths`` limits cost; ``start`` is a
    warm-start guess (e.g. the previous answer) which makes the bracket tight when only a slider moved a little."""
    Ps = replace(P, n_paths=min(n_paths, P.n_paths) if n_paths else P.n_paths)
    pts = []

    def succ(s):
        r = simulate(replace(Ps, spend0=s), cfg, hist)
        v = float(1 - r.failed.mean()); pts.append((s, v)); return v

    s = float(start) if start else P.spend0
    grow = 1.12 if start else 1.5
    if succ(s) >= target:
        lo, hi = s, s * grow
        while succ(hi) >= target and hi < s * 12:
            lo, hi = hi, hi * grow
            grow = grow ** 1.5                      # accelerate when far from the answer
    else:
        hi, lo = s, s / grow
        while succ(lo) < target and lo > s / 20:
            hi, lo = lo, lo / grow
            grow = grow ** 1.5
    flo, fhi = [v for x, v in pts if x == lo][-1], [v for x, v in pts if x == hi][-1]
    for _ in range(max_iter):                       # regula falsi (Illinois) on success(spend) - target, bisection fallback
        if (hi - lo) / lo < rel_tol:
            break
        w = (flo - target) / (flo - fhi) if flo != fhi else 0.5
        mid = lo + (hi - lo) * float(np.clip(w, 0.15, 0.85))
        v = succ(mid)
        if v >= target:
            lo, flo = mid, v
        else:
            hi, fhi = mid, v
    return lo, sorted(pts)


def sweep_conversions(P: Params, cfg: Config, amounts, hist=None, n_paths: int = 1000) -> pd.DataFrame:
    """Common random numbers across ``amounts`` (today's $ per year gross, held until P.conv_until_year)."""
    rows = []
    for c in amounts:
        r = simulate(replace(P, conv_amount=float(c), n_paths=min(n_paths, P.n_paths)), cfg, hist)
        lg, lt = legacy(r), lifetime_tax(r)
        rows.append(dict(conversion=float(c), success=1 - r.failed.mean(), tax_median=np.median(lt),
                         tw_median=float(np.median((r.arr["tw_tax"] / r.defl).sum(axis=1))), tax_p10=np.percentile(lt, 10),
                         tax_p25=np.percentile(lt, 25), tax_p75=np.percentile(lt, 75), tax_p90=np.percentile(lt, 90),
                         legacy_median=np.median(lg), legacy_p10=np.percentile(lg, 10), legacy_p25=np.percentile(lg, 25),
                         legacy_p75=np.percentile(lg, 75), legacy_p90=np.percentile(lg, 90)))
    return pd.DataFrame(rows)


def sequence_risk(res: Result, years: int = 5, buckets: int = 5) -> pd.DataFrame:
    """Success rate / median legacy by quantile bucket of the cumulative REAL return over the first ``years`` years."""
    cum = np.prod(1 + res.ret_real[:, :years], axis=1) - 1
    edges = np.percentile(cum, np.linspace(0, 100, buckets + 1))
    b = np.clip(np.searchsorted(edges, cum, side="right") - 1, 0, buckets - 1)
    lg = legacy(res)
    rows = []
    for k in range(buckets):
        m = b == k
        rows.append(dict(bucket=k, lo=edges[k], hi=edges[k + 1], mid=float(np.median(cum[m])), success=float(1 - res.failed[m].mean()),
                         legacy_median=float(np.median(lg[m])), n=int(m.sum())))
    return pd.DataFrame(rows)


def balance_check(res: Result) -> float:
    """Max abs violation of end = start + growth + SS - spending met - taxes over all non-depleted path-years."""
    a = res.arr
    end = res.start_total[:, 1:]
    start = res.start_total[:, :-1]
    resid = end - (start + a["growth"] + a["ss"] - a["spend_met"] - total_tax(res))
    ok = (a["spend_met"] >= a["spend_target"] - 1e-6)
    return float(np.abs(resid[ok]).max()) if ok.any() else 0.0


def bundle_inputs(b, cfg: Config) -> dict:
    """Starting balances / basis ratio / yield from the analysis Bundle (account names mapped by keyword)."""
    last = b.acct.iloc[-1]
    bal = {"taxable": 0.0, "trad": 0.0, "roth": 0.0}
    for name, v in last.items():
        n = str(name).lower()
        k = "roth" if "roth" in n else "trad" if ("rollover" in n or "ira" in n or "401" in n or "trad" in n) else "taxable"
        bal[k] += float(v)
    notes = []
    try:
        lots = b.lots
        ratio = float(lots.cost.sum() / lots.value.sum()) if lots.value.sum() > 0 else 0.85
        bal["basis_ratio"] = float(np.clip(ratio, 0.2, 1.0))
        notes.append(f"basis ratio {bal['basis_ratio']:.0%} from tax lots (lots table does not split taxable vs IRA; edit if wrong)")
    except Exception:
        bal["basis_ratio"] = 0.85
    try:
        inc = float(b.an["total_income"].dropna().iloc[-1])
        bal["yield"] = float(np.clip(inc / max(sum(bal[k] for k in ("taxable", "trad", "roth")), 1.0), 0, 0.06))
    except Exception:
        bal["yield"] = 0.03
    bal["notes"] = notes
    return bal
