"""Section: interactive retirement spending & drawdown planner.

Used by build_notebook.py for ``04_planner.ipynb``: ``sec_planner.section(nb, n=1)`` (``n`` = section number).

Logic lives in ``fr_analysis/planner.py`` (pure numpy, unit-tested); the cells below only wire widgets and draw charts.
Needs (synced next to the notebook): ``fr_analysis/planner.py`` and, optionally in ``data/``, ``personal.json``,
``tax_brackets.json``, ``rules.json`` (missing files fall back to built-in 2026 tables + editable widgets).
"""

INTRO_MD = r"""
## @N@. Retirement spending & drawdown planner

What-if planner for the household's spending plan: pick a spending level, a withdrawal strategy, Roth conversions and
market assumptions and see the odds of not running out, how much you could safely spend, taxes and IRMAA by year, and the
after-tax legacy. **Interactive in JupyterLab** (sliders re-run the Monte Carlo on release); headless/exported runs show the defaults.

**How it works** (engine: `fr_analysis/planner.py`, annual steps, 2,000+ seeded paths)

| Piece | Modelling choice |
|---|---|
| Household | Ages from birth years (no names/DOBs are displayed). Horizon = year the *younger* spouse reaches the horizon age (slider; can switch to the older spouse). Both alive for the whole horizon, no survivor events. |
| Accounts | **Taxable** (basis ratio from tax lots; sales realise LTCG, dividends taxed as qualified/ordinary), **Traditional** (rollover IRA + external 401k; RMDs on the primary's age: 73 if born 1951-59, 75 if 1960+), **Roth** (Roth IRA + external Roth 401k). One portfolio return applies to all accounts. |
| Income | Social Security per spouse, claim age 62-70 (primary: amounts interpolated between the 62/65/67/70 figures in `personal.json`, in today's dollars, COLA = inflation; spouse: a *spousal benefit* assumption of 50% of the primary's age-67 benefit, reduced if claimed before 67 (25/36 of 1% per month for the first 36 months, 5/12 of 1% beyond), no delayed credits after 67, and not payable before the primary claims; the age-67 amount is editable), optional trust-fund haircut. Taxable-account dividends are spent first. |
| Taxes | Federal ordinary brackets, standard + age-65 add-on + senior deduction (with its 6% phase-out, until its expiry year), SS taxed via provisional income, LTCG/qualified 0/15/20% stacked on ordinary income, 3.8% NIIT, optional flat state rate, brackets indexed to inflation. **IRMAA**: surcharge for each person 65+ using MAGI from two years earlier. Tax is solved together with the withdrawals (withdrawals are grossed up). *Not modelled:* ACA subsidies, AMT, state specifics, Medicare base premiums (assumed inside spending). |
| Taiwan basic tax (optional, off by default) | **Estimate** of Taiwan's 所得基本稅額 (Income Basic Tax Act) per household and calendar year. Overseas income counted = chosen items (default: taxable dividends/interest, realised gains, traditional IRA withdrawals/RMDs, Roth conversions; *not* Social Security or Roth withdrawals). If it is below NT$1,000,000 none of it is included, at or above that all of it is. Basic tax = 20% x (included overseas income + Taiwan regular income (assumed 0) - NT$7.5M deduction, indexed to inflation); the US federal tax (ordinary + LTCG + NIIT) is credited, capped at the basic tax. Converted at the fx slider, paid on top of spending and solved with the withdrawals. Taiwan's treatment of US retirement accounts and Social Security is uncertain: confirm with a tax adviser. |
| Strategies | (a) taxable -> traditional -> Roth, (b) proportional to balances, (c) **bracket-fill**: draw traditional up to the top of a target bracket (surplus beyond spending is converted to Roth), then taxable, then Roth. A fixed annual Roth conversion can run on top until a chosen year. |
| Spending | Baseline x go-go / slow-go / no-go multipliers by (older spouse's) age, inflation-indexed; optional Guyton-Klinger guardrails (+-10% when withdrawal rate leaves a +-20% band, no inflation raise after a down year). Taxes and IRMAA are paid *on top of* spending. |
| Returns | **Parametric**: real return and volatility sliders (normal or fat-tailed Student-t). **Bootstrap**: 21-day blocks resampled from your own balance history - a *short (since 2025-05), semis-concentrated sample that also contains deposits/withdrawals*, so treat it as a stress test; by default it is re-centred to the mean-return slider and keeps only the sample's volatility/shape. |
| Outputs | Success = never short of the spending target. Max safe spend = largest starting spending whose success >= the target (bracketing + regula falsi on 500 paths). Legacy = real after-tax value (traditional taxed at the heirs' rate, taxable gets a step-up). Dollars are real (start-year) unless stated. |
"""

SETUP_CODE = r"""
from dataclasses import replace
from types import SimpleNamespace
import time
from IPython.display import HTML
from fr_analysis import planner as pl

W = ui.W
cfg = pl.load_config([b.paths.db.parent, Path.cwd().parent / "server"])
inp = pl.bundle_inputs(b, cfg)
hist = b.ret.dropna().values.astype(float)
_conv_year = b.conversions_by_year               # ACTUAL conversions (Schwab journals), int year -> $


from fr_analysis import data as _fdata


def _lookback_txt(start_year):
    # actual (or unknown) conversions in the two IRMAA lookback years, in words
    return "; ".join(f"{y}: no transaction data, assumed $0" if v is None else f"{y}: ${v:,.0f} actual"
                     for y, v in _fdata.conversion_years(_conv_year, b.schwab_tx_first, [int(start_year) - 2, int(start_year) - 1]))


def _prior_conv(start_year):
    return (float(_conv_year.get(int(start_year) - 2, 0.0)), float(_conv_year.get(int(start_year) - 1, 0.0)))

# ---- spending baselines (annual $, split core / discretionary)
BASE_NORM, BASE_TTM, BASE_PJ = "Bank data (normalized)", "Trailing 12 months actual (covered months)", "personal.json estimate"
BASES, base_notes = {}, []
try:
    from fr_analysis import cashflow
    _cf = cashflow.prepare(b) if b.tx is not None else None
    _bs = cashflow.baseline_spending(b)
    if _cf is not None and _bs["total"] > 0:
        BASES[BASE_NORM] = (float(_bs["core"]), float(_bs["discretionary"]))
        base_notes += list(_bs.get("notes", []))
        _tt = cashflow.trailing_spending(_cf)
        if _tt["total"] > 0:
            BASES[BASE_TTM] = (_tt["core"], _tt["discretionary"])
            base_notes += list(_tt["notes"])
except Exception as _e:                      # missing cashflow module or transactions, or any failure inside it
    if b.spend is not None and len(b.spend):
        _s = b.spend
        _g = _s[_s.date > _s.date.max() - pd.DateOffset(years=1)].groupby("tier").expense.sum()
        BASES["Bank data (raw trailing 12 months)"] = (float(_g.get("core", 0.0)), float(_g.get("discretionary", 0.0)))
        base_notes.append(f"cashflow baselines unavailable ({type(_e).__name__}): using raw trailing-12-month spending, "
                          "NOT normalized (may include one-offs / omit costs paid outside the tracked accounts)")
_first = next(iter(BASES.values()), None)
_core_share = _first[0] / sum(_first) if _first and sum(_first) > 0 else 0.6
BASES[BASE_PJ] = (cfg.est_spending * _core_share, cfg.est_spending * (1 - _core_share))
if len(BASES) == 1:
    base_notes.append("no transaction data found: only the personal.json estimate is available (use the % adjustment)")

# Owner decision (2026-12-04): default to the personal.json estimate. Recorded bank/card spending (~$64-78K/yr) understates
# real spending: travel is largely paid outside the tracked accounts. The bank baselines stay selectable for comparison.
_def_base = BASE_PJ
if len(BASES) > 1:
    base_notes.append("default baseline = personal.json estimate (owner's figure); recorded bank/card spending understates travel "
                      "paid outside the tracked accounts, so it is shown for comparison only (switch it in the Spending tab)")
P0 = pl.default_params(cfg, inp, spend0=sum(BASES[_def_base]), yield_taxable=inp["yield"])
P0 = replace(P0, prior_conv=_prior_conv(P0.start_year))
_cfg_notes = list(cfg.notes) + list(inp.get("notes", [])) + base_notes
display(ui.md("**Planner inputs** (ages shown, never names/DOBs): primary age %d, %s; filing **%s**; start %d; balances taxable $%s / traditional $%s / Roth $%s; "
                 "baseline spending options: %s." % (
                     P0.start_year - cfg.birth_p, ("spouse age %d" % (P0.start_year - cfg.birth_s)) if cfg.birth_s else "no spouse",
                     cfg.filing.upper(), P0.start_year, f"{P0.bal_taxable:,.0f}", f"{P0.bal_trad:,.0f}", f"{P0.bal_roth:,.0f}",
                     "; ".join(f"{k} ${sum(v):,.0f}" for k, v in BASES.items()))
                 ))
_ss_p = pl.ss_curve(cfg, P0.ss_claim_p)
_what = {BASE_NORM: "active recurring costs + trimmed monthly levels; one-offs damped, suspected gap months skipped, travel months (Nov 2025 - Mar 2026) counted at actual spend",
         BASE_TTM: "actually spent in the covered months of the last 12, annualised (includes one-offs)",
         BASE_PJ: "`estimated_spending` in personal.json"}
_ks = list(BASES)
_glance = ["**Planner defaults at a glance**", "",
           "| Spending baseline | " + " | ".join(f"{k}{' (default)' if k == _def_base else ''}" for k in _ks) + " |",
           "|---|" + "---:|" * len(_ks),
           "| **Annual, today's $** | " + " | ".join(f"**${sum(BASES[k]):,.0f}**" for k in _ks) + " |",
           "| core / discretionary | " + " | ".join(f"${BASES[k][0]:,.0f} / ${BASES[k][1]:,.0f}" for k in _ks) + " |",
           "| what it is | " + " | ".join(_what.get(k, "") for k in _ks) + " |"]
if cfg.birth_s:
    _glance += ["", f"**Social Security:** primary ${_ss_p:,.0f}/yr at claim age {P0.ss_claim_p} (from personal.json, today's $). The spouse's benefit is an "
                f"*assumption*: spousal benefit = 50% of the primary's age-67 benefit (${P0.ss_s67:,.0f}/yr today's $) at her 67; reduced if claimed earlier "
                f"(65% of that at 62), no increase after 67, and it starts no earlier than the primary's claim (editable in the Household & SS tab)."]
_glance += ["", f"**Roth conversion default (guidance):** ${P0.conv_amount:,.0f}/yr through {P0.conv_until_year} (gap years: retirement {P0.start_year} "
            f"\u2192 Social Security {pl.ss_start_label(pl.ss_start_primary(cfg, P0.ss_claim_p))}). This is guidance for future years (`planner.DEFAULT_ANNUAL_CONVERSION`); "
            "the best amount is on the sweep in section @N@c."]
_first = b.schwab_tx_first
_since = (f"Transaction data starts {_first:%b %d, %Y}; earlier years are unknown (not $0)." if _first is not None
          else "No `schwab_transactions` data found.")
if len(_conv_year):
    _cv = []
    for _y, _v in _conv_year.items():
        _d = b.conversions[b.conversions.date.dt.year == _y]
        _cv.append(f"{_y} ${_v:,.0f} ({len(_d)} journal{'s' if len(_d) != 1 else ''}, {', '.join(sorted(set(_d.symbol) - {''})) or 'cash'})")
    _glance += ["", "**Converted to date (actual, from Schwab rollover IRA \u2192 Roth IRA journals, each counted once):** " + "; ".join(_cv) + ". " + _since]
else:
    _glance += ["", "**Converted to date:** no rollover IRA \u2192 Roth IRA journals found. " + _since]
if not P0.use_irmaa:
    _glance.append("**IRMAA: off by default.** personal.json `collect_medicare = false` (Medicare Part B/D not elected while living abroad), so no IRMAA surcharge; tick *Include IRMAA surcharges* if that changes.")
_glance.append(("(If enabled) " if not P0.use_irmaa else "") + "IRMAA two-year lookback uses the actual conversions where known, added to the assumed MAGI (" + _lookback_txt(P0.start_year)
               + "; unknown years are assumed $0).")
display(ui.md("\n".join(_glance)))
if _cfg_notes:
    import html as _html
    display(ui.html("<details><summary><b>%d data / assumption notes</b> (click to expand)</summary><ul>%s</ul></details>"
                 % (len(_cfg_notes), "".join(f"<li>{_html.escape(str(n))}</li>" for n in _cfg_notes))))
"""

PANEL_CODE = r"""
# ------------------------------------------------------------------ controls
def _sl(label, lo, hi, v, step, fmt=""):
    return ui.slider(label, lo, hi, v, step=step, fmt=("" if isinstance(step, int) and isinstance(v, int) else fmt))

_chk = ui.checkbox

STRAT = {v: k for k, v in pl.STRATEGIES.items()}
MODELS = {"Parametric (normal)": ("parametric", False), "Parametric (Student-t, fat tails)": ("parametric", True),
          "Bootstrap from my balance history": ("bootstrap", False)}
BRK = {"10%": 0.10, "12%": 0.12, "22%": 0.22, "24%": 0.24, "32%": 0.32, "35%": 0.35}
_brk0 = min(BRK, key=lambda k: abs(BRK[k] - P0.target_bracket))
_bal_hi = float(max(6e6, 1.6 * P0.bal_taxable))
two = bool(cfg.birth_s)

TABS = {
 "Household & SS": {
    "horizon_age": _sl("Horizon age", 80, 100, int(P0.horizon_age), 1),
    "horizon_basis": ui.Choice(["younger spouse", "older spouse"] if two else ["primary"], "Horizon refers to", "younger spouse"),
    "start_year": _sl("First plan year", 2026, 2040, int(P0.start_year), 1),
    "claim_p": _sl("SS claim age (primary)", 62, 70, int(P0.ss_claim_p), 1),
    **({"claim_s": _sl("SS claim age (spouse)", 62, 70, int(P0.ss_claim_s), 1),
        "ss_s67": _sl("Spouse benefit at 67 ($/yr)", 0.0, 90000.0, float(P0.ss_s67), 1.0, ",.0f")} if two else {}),
    "ss_cut": _sl("SS haircut from year below (%)", 0, 40, 0, 1),
    "ss_cut_year": _sl("Haircut starts", 2030, 2045, int(P0.ss_cut_year), 1),
    "bal_taxable": _sl("Taxable balance ($)", 0.0, _bal_hi, float(round(P0.bal_taxable, -3)), 50000.0, ",.0f"),
    "bal_trad": _sl("Traditional balance ($)", 0.0, _bal_hi, float(round(P0.bal_trad, -3)), 50000.0, ",.0f"),
    "bal_roth": _sl("Roth balance ($)", 0.0, _bal_hi, float(round(P0.bal_roth, -3)), 50000.0, ",.0f"),
    "basis": _sl("Taxable basis (% of value)", 20, 100, int(round(100 * P0.basis_ratio)), 1),
 },
 "Spending": {
    "base": ui.Choice(list(BASES), "Baseline source", _def_base),
    "spend_scale": _sl("Baseline x (%)", 40, 160, 100, 1),
    "disc_scale": _sl("Discretionary x (%)", 0, 150, 100, 5),
    "go_end": _sl("Go-go until age", 60, 85, int(P0.go_end_age), 1),
    "slow_end": _sl("Slow-go until age", 70, 95, int(P0.slow_end_age), 1),
    "m_go": _sl("Go-go spending (%)", 60, 130, 100, 1),
    "m_slow": _sl("Slow-go spending (%)", 40, 120, 90, 1),
    "m_nogo": _sl("No-go spending (%)", 30, 110, 80, 1),
    "guard": _chk("Guyton-Klinger guardrails", False),
    "infl": _sl("Inflation (%)", 0.0, 6.0, 2.5, 0.1, ".1f"),
 },
 "Strategy & conversions": {
    "strategy": ui.Choice(list(STRAT), "Withdrawal strategy", pl.STRATEGIES[P0.strategy]),
    "bracket": ui.Choice(list(BRK), "Bracket-fill target", _brk0),
    "conv": _sl("Roth conversion guidance ($/yr today, future years)", 0.0, 600000.0, float(round(P0.conv_amount, -3)), 5000.0, ",.0f"),
    "conv_until": _sl("Convert through year", 2026, 2060, int(P0.conv_until_year), 1),
    "heir": _sl("Heirs' tax on traditional (%)", 0, 40, int(round(100 * P0.heir_tax)), 1),
    "state": _sl("State tax rate (%)", 0.0, 10.0, 0.0, 0.25, ".2f"),
    "yld": _sl("Taxable cash yield (%)", 0.0, 6.0, float(round(100 * P0.yield_taxable, 2)), 0.1, ".1f"),
    "qual": _sl("Qualified share of yield (%)", 0, 100, int(100 * P0.qual_frac), 5),
    "niit": _chk("Include 3.8% NIIT", True),
    "irmaa": _chk("Include IRMAA surcharges (Medicare Part B/D)", bool(P0.use_irmaa and cfg.irmaa_ok)),
    "index": _chk("Index brackets to inflation", True),
    "magi0": _sl("Pre-plan MAGI excl. conversions, IRMAA lookback ($)", 0.0, 800000.0, float(round(P0.pre_magi, -3)), 10000.0, ",.0f"),
 },
 "Taiwan": {
    "tw_on": _chk("Include Taiwan basic income tax (overseas income)", False),
    "tw_fx": _sl("NT$ per US$", 25.0, 40.0, float(P0.tw_fx), 0.5, ".1f"),
    "tw_ded": _sl("Deduction (NT$ million)", 3.0, 15.0, float(P0.tw_deduction_ntd) / 1e6, 0.5, ".1f"),
    "tw_index": _chk("Index the deduction to inflation", bool(P0.tw_index)),
    "tw_ftc": _chk("Credit US federal tax (foreign tax credit)", bool(P0.tw_ftc)),
    "tw_div": _chk("Count dividends & interest (taxable account)", bool(P0.tw_inc_div)),
    "tw_gain": _chk("Count realised capital gains", bool(P0.tw_inc_gains)),
    "tw_trad": _chk("Count traditional IRA withdrawals / RMDs", bool(P0.tw_inc_trad)),
    "tw_conv": _chk("Count Roth conversions", bool(P0.tw_inc_conv)),
    "tw_ss": _chk("Count Social Security benefits", bool(P0.tw_inc_ss)),
    "tw_roth": _chk("Count Roth withdrawals", bool(P0.tw_inc_roth)),
 },
 "Market assumptions": {
    "model": ui.Choice(list(MODELS), "Return model", "Parametric (normal)"),
    "mu": _sl("Mean real return (%)", 0.0, 10.0, 5.0, 0.1, ".1f"),
    "sigma": _sl("Volatility (%)", 4.0, 35.0, 12.0, 0.5, ".1f"),
    "t_df": _sl("Student-t degrees of freedom", 3, 12, 5, 1),
    "block": _sl("Bootstrap block (trading days)", 5, 63, 21, 1),
    "recenter": _chk("Bootstrap: re-centre on mean slider", True),
    "n_paths": _sl("Monte Carlo paths", 500, 5000, 2000, 500),
    "seed": _sl("Random seed", 1, 9999, 12345 % 10000, 1),
    "target": _sl("Target success rate (%)", 60, 99, 90, 1),
    "solve": _chk("Solve max safe spending", True),
    "fan_log": _chk("Log scale on the fan chart", False),
 },
}
CONTROLS = {k: c for t in TABS.values() for k, c in t.items()}


def build_params(v):
    core, disc = BASES[v["base"]]
    spend0 = (core + disc * v["disc_scale"] / 100) * v["spend_scale"] / 100
    model, t = MODELS[v["model"]]
    return replace(P0, start_year=int(v["start_year"]), prior_conv=_prior_conv(v["start_year"]), horizon_age=int(v["horizon_age"]),
                   horizon_basis="older" if v["horizon_basis"].startswith("older") else "younger",
                   bal_taxable=float(v["bal_taxable"]), bal_trad=float(v["bal_trad"]), bal_roth=float(v["bal_roth"]),
                   basis_ratio=v["basis"] / 100, ss_claim_p=int(v["claim_p"]), ss_claim_s=int(v.get("claim_s", 67)),
                   ss_s67=float(v.get("ss_s67", 0.0)), ss_cut_pct=v["ss_cut"] / 100, ss_cut_year=int(v["ss_cut_year"]),
                   spend0=float(spend0), go_end_age=int(v["go_end"]), slow_end_age=int(max(v["slow_end"], v["go_end"])),
                   mult_go=v["m_go"] / 100, mult_slow=v["m_slow"] / 100, mult_nogo=v["m_nogo"] / 100,
                   guardrails=bool(v["guard"]), inflation=v["infl"] / 100, index_brackets=bool(v["index"]),
                   state_rate=v["state"] / 100, use_niit=bool(v["niit"]), use_irmaa=bool(v["irmaa"]), pre_magi=float(v["magi0"]),
                   yield_taxable=v["yld"] / 100, qual_frac=v["qual"] / 100, heir_tax=v["heir"] / 100,
                   strategy=STRAT[v["strategy"]], target_bracket=BRK[v["bracket"]], conv_amount=float(v["conv"]),
                   conv_until_year=int(v["conv_until"]), model=model, mu=v["mu"] / 100, sigma=v["sigma"] / 100, student_t=t,
                   t_df=float(v["t_df"]), boot_block=int(v["block"]), boot_recenter=bool(v["recenter"]),
                   n_paths=int(v["n_paths"]), seed=int(v["seed"]),
                   use_taiwan=bool(v["tw_on"]), tw_fx=float(v["tw_fx"]), tw_deduction_ntd=float(v["tw_ded"]) * 1e6,
                   tw_index=bool(v["tw_index"]), tw_ftc=bool(v["tw_ftc"]), tw_inc_div=bool(v["tw_div"]), tw_inc_gains=bool(v["tw_gain"]),
                   tw_inc_trad=bool(v["tw_trad"]), tw_inc_conv=bool(v["tw_conv"]), tw_inc_ss=bool(v["tw_ss"]), tw_inc_roth=bool(v["tw_roth"]))


# ------------------------------------------------------------------ drawing helpers
C_SRC = {"Social Security": style.CATEGORICAL[0], "Dividends": style.CATEGORICAL[4], "Taxable sales": style.CATEGORICAL[1],
         "Traditional draw": style.CATEGORICAL[3], "Roth draw": style.CATEGORICAL[2]}


def _xticks(fig, res, rows=None, step=5):
    ys = [y for y in res.years if (y % step == 0)]
    ap, as_ = dict(zip(res.years, res.age_p)), dict(zip(res.years, res.age_s))
    txt = [f"{y}<br>{ap[y]}" + (f"/{as_[y]}" if as_[y] >= 0 else "") for y in ys]
    kw = dict(tickmode="array", tickvals=ys, ticktext=txt)
    fig.update_xaxes(**kw, **({"row": rows, "col": 1} if rows else {}))


def _events(fig, res, P, row=1):
    ev = [(pl.ss_start_primary(cfg, P.ss_claim_p)[0], "SS (P)")]
    if two:
        ev.append((pl.ss_start_spouse(cfg, P.ss_claim_s, P.ss_claim_p)[0], "SS (S)"))
    ev.append((pl.rmd_start_age(cfg.birth_p) + cfg.birth_p, "RMDs"))
    for k, (yr_, lab) in enumerate(ev):
        if res.years[0] <= yr_ <= res.years[-1]:
            kw = dict(row=row, col=1) if row else {}
            fig.add_vline(x=yr_, line=dict(dash="dot", color=style.MUTED, width=1), annotation_text=lab,
                          annotation_position="top right", annotation_font_size=10, **kw)


def kpi_html(items):
    cards = "".join(f"<div style='flex:1 1 190px;border:1px solid #e5e7eb;border-radius:8px;padding:10px 14px;background:#fff'>"
                    f"<div style='color:#6b7280;font-size:12px'>{t}</div><div style='font-size:26px;font-weight:600;color:{c}'>{v}</div>"
                    f"<div style='color:#6b7280;font-size:12px'>{s}</div></div>" for t, v, s, c in items)
    return ui.html(f"<div style='display:flex;flex-wrap:wrap;gap:10px;margin:6px 0 10px 0'>{cards}</div>")


def fig_fan(res, P, logy):
    pp = pl.percentile_paths(res)
    x = list(pp.index)
    fig = style.new_fig(2, 1, shared_x=True, titles=["Total portfolio, today's dollars (start of year)", "Probability spending can no longer be met"],
                        row_heights=[0.72, 0.28], vspace=0.13)
    def band(lo, hi, a, name):
        fig.add_scatter(x=x, y=pp[hi], mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip", row=1, col=1)
        fig.add_scatter(x=x, y=pp[lo], mode="lines", line=dict(width=0), fill="tonexty", fillcolor=style.rgba(style.ACCENT, a),
                        name=name, hoverinfo="skip", row=1, col=1)
    band("p5", "p95", 0.12, "5-95th pct")
    band("p25", "p75", 0.25, "25-75th pct")
    fig.add_scatter(x=x, y=pp.p50, mode="lines", name="Median", line=dict(width=2.6, color=style.ACCENT),
                    hovertemplate="%{y:$,.0f}", row=1, col=1)
    fig.add_scatter(x=x, y=pp.p5, mode="lines", name="5th pct", line=dict(width=1.2, color=style.NEG, dash="dot"),
                    hovertemplate="%{y:$,.0f}", row=1, col=1)
    dep = pl.depletion_curve(res)
    fig.add_scatter(x=list(dep.index), y=dep.values, mode="lines", name="P(shortfall by year)", fill="tozeroy",
                    line=dict(width=1.6, color=style.NEG), fillcolor=style.rgba(style.NEG, 0.25), hovertemplate="%{y:.1%}", row=2, col=1)
    style.usd_axis(fig, row=1, col=1); style.pct_axis(fig, row=2, col=1)
    if logy:
        fig.update_yaxes(type="log", row=1, col=1)
    else:
        fig.update_yaxes(range=[0, 1.25 * float(pp.p75.max())], row=1, col=1)
        if pp.p95.max() > 1.25 * pp.p75.max():
            fig.add_annotation(xref="x domain", yref="y domain", x=0.99, y=0.99, xanchor="right", yanchor="top", showarrow=False,
                               text="axis capped; 95th pct reaches %s" % style.usd(pp.p95.max()), font=dict(size=11, color=style.MUTED), row=1, col=1)
    fig.update_yaxes(range=[0, max(0.05, float(dep.max()) * 1.2)], row=2, col=1)
    _xticks(fig, res, rows=2)
    _events(fig, res, P)
    fig.update_xaxes(title_text="Year (primary / spouse age)", row=2, col=1)
    style.finalize(fig, "Portfolio fan chart and shortfall risk", height=style.H_TWO_ROW)
    return fig


def fig_balances(res, P):
    a = res.arr; d = res.defl
    y = res.years
    fig = style.new_fig()
    for lab, k, name in (("Roth", "R", "roth_ira"), ("Traditional", "I", "rollover_ira"), ("Taxable", "T", "taxable")):
        c = style.color("account", name)
        fig.add_scatter(x=y, y=np.median(a[k], axis=0) / d, name=lab, mode="lines", stackgroup="b", line=dict(width=0.6, color=c),
                        fillcolor=style.rgba(c, 0.6), hovertemplate="%{y:$,.0f}")
    style.usd_axis(fig); _xticks(fig, res)
    fig.update_xaxes(title_text="Year (primary / spouse age)")
    _events(fig, res, P, row=None)
    style.finalize(fig, "Median balances by account (end of year, today's dollars)", height=style.H_SINGLE)
    return fig


def fig_income(res, P):
    a = res.arr; d = res.defl; y = res.years
    m = lambda k: np.median(a[k], axis=0) / d
    fig = style.new_fig()
    for lab, k in (("Social Security", "ss"), ("Dividends", "div"), ("Taxable sales", "w_taxable"), ("Traditional draw", "w_trad"),
                   ("Roth draw", "w_roth")):
        fig.add_bar(x=y, y=m(k), name=lab, marker_color=C_SRC[lab], hovertemplate="%{y:$,.0f}")
    need = (np.median(a["spend_target"] + (a["tax_ord"] + a["tax_ltcg"] + a["niit"] + a["state"] + a["irmaa"] + a["tw_tax"]), axis=0)) / d
    fig.add_scatter(x=y, y=need, name="Spending + taxes", mode="lines", line=dict(color=style.INK, width=2.2), hovertemplate="%{y:$,.0f}")
    fig.add_scatter(x=y, y=np.median(a["spend_target"], axis=0) / d, name="Spending", mode="lines",
                    line=dict(color=style.INK, width=1.4, dash="dot"), hovertemplate="%{y:$,.0f}")
    fig.update_layout(barmode="stack", bargap=0.1)
    style.usd_axis(fig); _xticks(fig, res)
    fig.update_xaxes(title_text="Year (primary / spouse age)")
    _events(fig, res, P, row=None)
    style.finalize(fig, "Median income sources vs spending + taxes (today's dollars; any surplus is reinvested)", height=style.H_SINGLE + 40)
    return fig


def fig_tax(res, P):
    a = res.arr; d = res.defl; y = res.years
    m = lambda k: np.median(a[k], axis=0) / d
    fig = style.new_fig(2, 1, shared_x=True, titles=["Median tax by year (today's dollars)", "Marginal ordinary bracket and IRMAA exposure"],
                        row_heights=[0.6, 0.4], vspace=0.14)
    for lab, v, c in (("Federal ordinary", m("tax_ord"), style.CATEGORICAL[0]), ("LTCG / qualified", m("tax_ltcg"), style.CATEGORICAL[2]),
                      ("NIIT + state", m("niit") + m("state"), style.CATEGORICAL[5]), ("IRMAA surcharge", m("irmaa"), style.CATEGORICAL[3])) + \
            ((("Taiwan basic tax", m("tw_tax"), style.CATEGORICAL[1]),) if P.use_taiwan else ()):
        fig.add_bar(x=y, y=v, name=lab, marker_color=c, hovertemplate="%{y:$,.0f}", row=1, col=1)
    fig.update_layout(barmode="stack", bargap=0.1)
    marg = np.median(a["marg"], axis=0)
    fig.add_scatter(x=y, y=marg, name="Marginal rate (median)", mode="lines", line=dict(color=style.INK, width=2, shape="hv"),
                    hovertemplate="%{y:.0%}", row=2, col=1)
    q = np.percentile(a["marg"], [10, 90], axis=0)
    fig.add_scatter(x=y, y=q[1], mode="lines", line=dict(width=0, shape="hv"), showlegend=False, hoverinfo="skip", row=2, col=1)
    fig.add_scatter(x=y, y=q[0], mode="lines", line=dict(width=0, shape="hv"), fill="tonexty", fillcolor=style.rgba(style.INK, 0.12),
                    name="10-90th pct", hoverinfo="skip", row=2, col=1)
    share = (a["tier"] > 0).mean(axis=0)
    hit = np.where(share >= 0.5)[0]
    if len(hit):
        tier = np.median(a["tier"], axis=0)
        fig.add_scatter(x=y[hit], y=marg[hit], mode="markers+text", name="IRMAA tier (median, >=50% of paths)", text=[(f"T{int(tier[i])}" if (k == 0 or tier[i] != tier[hit[k - 1]] or hit[k] - hit[k - 1] > 1) else "") for k, i in enumerate(hit)],
                        textposition="top center", marker=dict(size=9, color=style.NEG, symbol="diamond"), hoverinfo="skip", row=2, col=1)
    fig.add_hline(y=P.target_bracket, line=dict(dash="dash", color=style.MUTED, width=1), row=2, col=1,
                  annotation_text=f"target {P.target_bracket:.0%}", annotation_position="bottom right")
    style.usd_axis(fig, row=1, col=1); style.pct_axis(fig, row=2, col=1)
    fig.update_yaxes(range=[0, 0.42], row=2, col=1)
    _xticks(fig, res, rows=2)
    fig.update_xaxes(title_text="Year (primary / spouse age)", row=2, col=1)
    style.finalize(fig, "Taxes, marginal bracket and IRMAA", height=style.H_TWO_ROW)
    return fig


def _tw_txt(P):
    if not P.use_taiwan:
        return "Taiwan basic tax: off"
    inc = [n for n, f in (("dividends & interest", P.tw_inc_div), ("realised gains", P.tw_inc_gains), ("traditional withdrawals/RMDs", P.tw_inc_trad),
                          ("Roth conversions", P.tw_inc_conv), ("Social Security", P.tw_inc_ss), ("Roth withdrawals", P.tw_inc_roth)) if f]
    return (f"Taiwan basic tax: on; fx {P.tw_fx:g}; deduction NT${P.tw_deduction_ntd / 1e6:.1f}M" + (" (inflation-indexed)" if P.tw_index else "") +
            f"; counted: {', '.join(inc) or 'nothing'}; FTC {'on' if P.tw_ftc else 'off'} (estimate: confirm with a Taiwan tax adviser)")


def fig_tw(res, P):
    t = pl.taiwan_table(res, cfg)
    fig = style.new_fig()
    fig.add_bar(x=t.Year, y=t["Overseas income (NT$)"], name="Overseas income counted (median, NT$)", marker_color=style.CATEGORICAL[1],
                hovertemplate="NT$%{y:,.0f}")
    fig.add_scatter(x=t.Year, y=t["Deduction (NT$)"], name="Deduction (NT$)", mode="lines", line=dict(color=style.INK, width=2, shape="hv"),
                    hovertemplate="NT$%{y:,.0f}")
    fig.update_yaxes(tickprefix="NT$", tickformat="~s")
    _xticks(fig, res)
    fig.update_xaxes(title_text="Year (primary / spouse age)")
    style.finalize(fig, f"Overseas income vs NT${P.tw_deduction_ntd / 1e6:.1f}M deduction by year (median; that year's nominal NT$)", height=style.H_SINGLE)
    return fig


def fig_curve(pts, P, s_max, target):
    xs, ys = zip(*pts)
    fig = style.new_fig()
    fig.add_scatter(x=xs, y=ys, mode="lines+markers", name="Success probability", line=dict(color=style.ACCENT, width=2),
                    hovertemplate="spend %{x:$,.0f}: %{y:.1%}")
    fig.add_hline(y=target, line=dict(dash="dash", color=style.MUTED), annotation_text=f"target {target:.0%}", annotation_position="bottom left")
    fig.add_vline(x=P.spend0, line=dict(color=style.INK, width=1.4), annotation_text="current", annotation_position="top right")
    fig.add_vline(x=s_max, line=dict(color=style.POS, width=1.4), annotation_text="max safe", annotation_position="top right")
    style.usd_axis(fig, "x"); style.pct_axis(fig)
    fig.update_yaxes(range=[max(0.0, min(ys) - 0.08), 1.02])
    fig.update_xaxes(title_text="Starting annual spending (today's dollars)")
    style.finalize(fig, "Success vs starting spending (solver evaluations, 500 paths)", height=340, legend=False)
    return fig


def assumptions_md(P, res):
    a = res.arr
    lines = [f"- **Plan:** {res.years[0]}-{res.years[-1]} ({len(res.years)} years), primary age {res.age_p[0]}" +
             (f", spouse {res.age_s[0]}" if two else "") + f", filing {P.filing.upper()}; {P.n_paths:,} paths, seed {P.seed}.",
             f"- **Start balances:** taxable ${P.bal_taxable:,.0f} (basis {P.basis_ratio:.0%}), traditional ${P.bal_trad:,.0f}, Roth ${P.bal_roth:,.0f}.",
             f"- **Spending:** ${P.spend0:,.0f}/yr now; phases x{P.mult_go:.2f} / x{P.mult_slow:.2f} / x{P.mult_nogo:.2f} (ages <{P.go_end_age}, <{P.slow_end_age}, then); "
             f"inflation {P.inflation:.1%}" + ("; guardrails on" if P.guardrails else "") + ".",
             f"- **Social Security (today's $/yr):** primary ${pl.ss_curve(cfg, P.ss_claim_p):,.0f} from age {P.ss_claim_p}" +
             (f"; spouse: spousal benefit = 50% of primary's age-67 benefit (${P.ss_s67:,.0f} today's $) at her 67 -> "
              f"${pl.spousal_curve(P.ss_claim_s, P.ss_s67):,.0f} when claimed at {P.ss_claim_s}; reduced if claimed earlier, no increase after 67, "
              f"starts no earlier than the primary's claim ({pl.ss_start_label(pl.ss_start_spouse(cfg, P.ss_claim_s, P.ss_claim_p))}; "
              f"primary starts {pl.ss_start_label(pl.ss_start_primary(cfg, P.ss_claim_p))}, first year pro-rated by months paid)" if two else "") +
             (f"; {P.ss_cut_pct:.0%} haircut from {P.ss_cut_year}" if P.ss_cut_pct else "") + ".",
             f"- **Returns:** {P.model}" + (f", mean real {P.mu:.1%}, vol {P.sigma:.1%}" + (f", Student-t df={P.t_df:g}" if P.student_t else "")
                                          if P.model == "parametric" else f", {P.boot_block}-day blocks from {len(hist)} daily balance returns "
                                          f"(sample vol {hist.std() * np.sqrt(252):.0%}/yr)" + (", re-centred" if P.boot_recenter else ", raw")) + ".",
             f"- **Taxes:** {cfg.tax_year} federal tables ({cfg.sources.get('tax_brackets', 'built-in')}), brackets {'indexed' if P.index_brackets else 'frozen'}, "
             f"state {P.state_rate:.1%}, NIIT {'on' if P.use_niit else 'off'}, IRMAA {'on' if P.use_irmaa and cfg.irmaa_ok else 'off'}; "
             f"strategy: {pl.STRATEGIES[P.strategy]}" + (f" (target {P.target_bracket:.0%})" if P.strategy == 'bracket_fill' else "") +
             f"; planned conversion (guidance) ${P.conv_amount:,.0f}/yr through {P.conv_until_year}" +
             (f"; IRMAA lookback conversions ({_lookback_txt(P.start_year)})" if len(_conv_year) or b.schwab_tx_first is not None else "") + "."]
    lines.append("- **" + _tw_txt(P).replace(": ", ":** ", 1) + ".")
    return ui.md("**Assumptions in this run**\n\n" + "\n".join(lines))


# ------------------------------------------------------------------ the linked render
PL = SimpleNamespace(last=None, errors=[], renders=0, saved=[], controls=CONTROLS, tabs=TABS)


def render(**v):
    t0 = time.perf_counter()
    P = build_params(v)
    res = pl.simulate(P, cfg, hist)
    sm = pl.summary(res)
    s_max, pts = (None, None)
    t1 = time.perf_counter()
    if v["solve"]:
        _g = PL.last["s_max"] if PL.last and PL.last.get("s_max") else None
        _g = _g if (_g and 0.4 < _g / P.spend0 < 2.5) else None          # warm start only when still plausible
        s_max, pts = pl.solve_max_spend(P, cfg, target=v["target"] / 100, hist=hist, n_paths=500, start=_g)
    t2 = time.perf_counter()
    PL.last = dict(P=P, res=res, sm=sm, s_max=s_max, target=v["target"] / 100, ms=(t2 - t0) * 1000, sim_ms=(t1 - t0) * 1000, v=dict(v))
    PL.renders += 1
    sc = sm["success"]
    col = style.POS if sc >= 0.9 else "#b45309" if sc >= 0.75 else style.NEG
    delta = f"{(s_max / P.spend0 - 1):+.0%} vs current ${P.spend0:,.0f}" if s_max else "solver off"
    dep_age = res.age_p[res.fail_idx[res.failed]] if res.failed.any() else None
    display(kpi_html([
        ("Success probability", f"{sc:.1%}", f"{res.N:,} paths, {len(res.years)} yrs" + (f"; median shortfall at age {int(np.median(dep_age))}" if dep_age is not None else ""), col),
        (f"Max safe spending @ {v['target']}%", style.usd(s_max) if s_max else "n/a", delta, style.INK),
        ("Median after-tax legacy", style.usd(sm["legacy_median"]), f"10-90th pct {style.usd(sm['legacy_p10'])} - {style.usd(sm['legacy_p90'])} (today's $)", style.INK),
        ("Lifetime taxes (median)", style.usd(sm["tax_median"]), (f"{sm['irmaa_share']:.0%} of paths pay some IRMAA" if P.use_irmaa and cfg.irmaa_ok else "IRMAA off (Medicare Part B/D not elected)")
         + (f"; incl. Taiwan {style.usd(float(np.median((res.arr['tw_tax'] / res.defl).sum(axis=1))))}" if P.use_taiwan else ""), style.INK)]))
    style.show(fig_fan(res, P, v["fan_log"]), "planner_fan")
    style.show(fig_balances(res, P), "planner_balances")
    style.show(fig_income(res, P), "planner_income")
    style.show(fig_tax(res, P), "planner_tax")
    if pts:
        style.show(fig_curve(pts, P, s_max, v["target"] / 100), "planner_spend_curve")
    if P.use_taiwan:
        style.show(fig_tw(res, P), "planner_taiwan")
        tw = pl.taiwan_table(res, cfg)
        display(ui.md("**Room under the Taiwan deduction** (median across paths): overseas income counted vs the deduction in that year's nominal NT$; "
                      "room = deduction minus overseas income, in today's US$ (negative = over the deduction, tax is due). "
                      "Use it to size Roth conversions."))
        ui.table(tw, "planner_taiwan_room", formats={"Year": "{:d}", "Overseas income (NT$)": "{:,.0f}", "Deduction (NT$)": "{:,.0f}",
                                                     "Room under deduction (US$)": style.money(0), "Taiwan tax": style.money(0)}, max_rows=12)
    tab = pl.median_table(res, real=True)
    fm = {c: style.money(0) for c in tab.columns if c not in ("Year", "Age", "Spouse age", "Marginal rate", "IRMAA tier")}
    fm["Marginal rate"] = "{:.0%}"; fm["IRMAA tier"] = "{:.0f}"
    if "TW overseas income (NT$)" in fm:
        fm["TW overseas income (NT$)"] = "{:,.0f}"
    display(ui.md("**Year-by-year (median across paths, today's dollars)** - each column is its own median, so rows need not add exactly. "
                     "Use the search/sort box and CSV link."))
    ui.table(tab, "planner_year_table", formats=fm, max_rows=15)
    display(assumptions_md(P, res))
    print(f"computed in {1000 * (t1 - t0):.0f} ms (simulation) + {1000 * (t2 - t1):.0f} ms (solver); balance identity max error ${pl.balance_check(res):.2e}")


# ------------------------------------------------------------------ the panel (ui.tabbed_panel)
PL.set = lambda **kw: [setattr(CONTROLS[k], "value", x) for k, x in kw.items()]     # test / scripting hook
_handle = ui.tabbed_panel(TABS, render, on_error=lambda e: PL.errors.append(repr(e)))
PL.refresh = _handle.refresh
"""

SEQ_CODE = r"""
def render_seq():
    last = PL.last
    res = last["res"]
    sr = pl.sequence_risk(res, years=5, buckets=5)
    fig = style.new_fig(1, 2, titles=["Success probability", "Median after-tax legacy (today's $)"], hspace=0.12)
    lab = [f"Q{int(k) + 1}<br>{m:+.0%}" for k, m in zip(sr.bucket, sr["mid"])]
    cols = [style.NEG if s < 0.8 else "#d97706" if s < 0.95 else style.POS for s in sr.success]
    fig.add_bar(x=lab, y=sr.success, marker_color=cols, name="Success", text=[f"{s:.0%}" for s in sr.success], textposition="outside",
                hovertemplate="%{y:.1%}", row=1, col=1)
    fig.add_hline(y=last["sm"]["success"], line=dict(dash="dash", color=style.MUTED), row=1, col=1)
    fig.add_bar(x=lab, y=sr.legacy_median, marker_color=style.ACCENT, name="Median legacy", text=[style.usd(v) for v in sr.legacy_median],
                textposition="outside", hovertemplate="%{y:$,.0f}", row=1, col=2)
    style.pct_axis(fig, row=1, col=1); style.usd_axis(fig, row=1, col=2)
    fig.update_yaxes(range=[0, 1.12], row=1, col=1)
    fig.update_xaxes(title_text="Cumulative real return, first 5 years (quintile / median)")
    style.finalize(fig, f"Sequence-of-returns risk: outcomes by first-5-year return quintile (dashed = all paths, {last['sm']['success']:.0%})", height=style.H_SINGLE, legend=False)
    style.show(fig, "planner_sequence_risk")
    spread = sr.success.iloc[-1] - sr.success.iloc[0]
    head = f"Same average returns, different order: the worst quintile of first-5-year returns (median {sr['mid'].iloc[0]:+.0%} real) "
    if spread < 0.01:
        tail = f"and the best quintile both succeed about {sr.success.iloc[-1]:.0%} of the time, so sequence risk does not bind at this spending level."
    else:
        tail = (f"succeeds {sr.success.iloc[0]:.0%} of the time vs {sr.success.iloc[-1]:.0%} for the best. Early losses while withdrawing "
                "are what hurt; this is what guardrails, a cash buffer or delaying conversions mitigate.")
    display(ui.md(head + tail))


render_seq()
"""

SWEEP_CODE = r"""
def render_sweep(max_conv=400000.0, steps=9, paths=1000):
    last = PL.last
    P = last["P"]
    amts = np.linspace(0, max_conv, int(steps))
    t0 = time.perf_counter()
    sw = pl.sweep_conversions(P, cfg, amts, hist=hist, n_paths=int(paths))
    dt = time.perf_counter() - t0
    fig = style.new_fig(2, 1, shared_x=True, titles=["Lifetime taxes (median, 25-75th pct band) and success", "After-tax legacy (median, 25-75th pct band)"],
                        row_heights=[0.5, 0.5], vspace=0.16, specs=[[{"secondary_y": True}], [{}]])
    x = sw.conversion
    fig.add_scatter(x=x, y=sw.tax_p75, mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip", row=1, col=1)
    fig.add_scatter(x=x, y=sw.tax_p25, mode="lines", line=dict(width=0), fill="tonexty", fillcolor=style.rgba(style.CATEGORICAL[3], 0.18),
                    name="Taxes 25-75th", hoverinfo="skip", row=1, col=1)
    fig.add_scatter(x=x, y=sw.tax_median, mode="lines+markers", name="Lifetime taxes (median)", line=dict(color=style.CATEGORICAL[3], width=2.4),
                    hovertemplate="%{y:$,.0f}", row=1, col=1)
    if P.use_taiwan:
        fig.add_scatter(x=x, y=sw.tw_median, mode="lines+markers", name="of which Taiwan basic tax (median)",
                        line=dict(color=style.CATEGORICAL[1], width=1.8, dash="dash"), hovertemplate="%{y:$,.0f}", row=1, col=1)
    fig.add_scatter(x=x, y=sw.success, mode="lines+markers", name="Success (right axis)", line=dict(color=style.INK, width=1.6, dash="dot"),
                    hovertemplate="%{y:.1%}", secondary_y=True, row=1, col=1)
    fig.add_scatter(x=x, y=sw.legacy_p75, mode="lines", line=dict(width=0), showlegend=False, hoverinfo="skip", row=2, col=1)
    fig.add_scatter(x=x, y=sw.legacy_p25, mode="lines", line=dict(width=0), fill="tonexty", fillcolor=style.rgba(style.ACCENT, 0.15),
                    name="Legacy 25-75th", hoverinfo="skip", row=2, col=1)
    fig.add_scatter(x=x, y=sw.legacy_median, mode="lines+markers", name="After-tax legacy (median)", line=dict(color=style.ACCENT, width=2.4),
                    hovertemplate="%{y:$,.0f}", row=2, col=1)
    ib = int(sw.legacy_median.idxmax())
    fig.add_scatter(x=[x[ib]], y=[sw.legacy_median[ib]], mode="markers+text", showlegend=False, marker=dict(size=12, color=style.POS, symbol="star"),
                    text=[f"best median: ${x[ib] / 1000:,.0f}K/yr"], textposition="top left" if ib > len(x) / 2 else "top right", hoverinfo="skip", row=2, col=1)
    for r in (1, 2):
        fig.add_vline(x=P.conv_amount, line=dict(dash="dash", color=style.MUTED, width=1), row=r, col=1,
                      annotation_text="current" if r == 1 else "", annotation_position="top")
    style.usd_axis(fig, row=1, col=1); style.usd_axis(fig, row=2, col=1)
    fig.update_yaxes(tickformat=".0%", range=[max(0, sw.success.min() - 0.05), 1.0], secondary_y=True, row=1, col=1, showgrid=False)
    fig.update_xaxes(tickprefix="$", tickformat="~s", title_text=f"Annual Roth conversion (today's $, through {P.conv_until_year}); other settings as in the planner above", row=2, col=1)
    style.finalize(fig, "Roth conversion sweep", height=style.H_TWO_ROW + 40)
    style.show(fig, "planner_conversion_sweep")
    print(f"{len(amts)} scenarios x {int(paths)} paths in {dt:.1f}s (common random numbers). Strategy: {pl.STRATEGIES[P.strategy]}.")
    if P.use_taiwan:
        display(ui.md("**Taiwan basic tax by conversion amount** (median lifetime, today's $): " +
                      "; ".join(f"${c / 1000:,.0f}K/yr -> {style.usd(t)}" for c, t in zip(sw.conversion, sw.tw_median))))
    return sw


if ui.is_static():
    render_sweep()
else:
    _mx = W.FloatSlider(value=400000.0, min=100000.0, max=1000000.0, step=50000.0, description="Max conversion ($/yr)", readout_format=",.0f",
                        continuous_update=False, style={"description_width": "150px"}, layout=W.Layout(width="480px"))
    _btn = W.Button(description="Run sweep with current planner settings", button_style="primary", layout=W.Layout(width="300px"))
    _out = W.Output()
    PL.sweep_btn, PL.sweep_max = _btn, _mx

    def _run(_=None):
        with _out:
            from IPython.display import clear_output
            clear_output(wait=True)
            try:
                PL.sweep = render_sweep(max_conv=_mx.value)
            except Exception as e:
                import traceback
                PL.errors.append(repr(e)); traceback.print_exc()

    _btn.on_click(_run)
    display(W.VBox([W.HBox([_mx, _btn]), _out]))
    _run()
"""

COMPARE_CODE = r"""
def _snapshot(name):
    last = PL.last
    res, P, sm = last["res"], last["P"], last["sm"]
    pp = pl.percentile_paths(res, qs=(10, 50, 90))
    return dict(name=name, P=P, sm=sm, s_max=last["s_max"], p=pp,
                row={"Scenario": name, "Strategy": pl.STRATEGIES[P.strategy].split(" (")[0], "Spend $/yr": P.spend0,
                     "Conversion $/yr": P.conv_amount, "Mean real ret.": P.mu, "Vol": P.sigma, "Success": sm["success"],
                     "Max safe spend": last["s_max"] if last["s_max"] else np.nan, "Median legacy": sm["legacy_median"],
                     "Lifetime tax": sm["tax_median"]})


def render_compare():
    if not PL.saved:
        print("No saved scenarios yet. Change the planner settings above, type a name and press 'Save current scenario'.")
        return
    fig = style.new_fig()
    for k, s in enumerate(PL.saved):
        c = style.CATEGORICAL[k % len(style.CATEGORICAL)]
        x = list(s["p"].index)
        fig.add_scatter(x=x, y=s["p"].p50, name=s["name"], mode="lines", line=dict(color=c, width=2.4), hovertemplate="%{y:$,.0f}")
        fig.add_scatter(x=x, y=s["p"].p10, name=s["name"] + " (10th pct)", mode="lines", line=dict(color=c, width=1.2, dash="dot"),
                        showlegend=False, hovertemplate="p10 %{y:$,.0f}")
    pmax = max(float(s["p"].p50.max()) for s in PL.saved)
    fig.update_yaxes(range=[0, 1.1 * pmax])
    style.usd_axis(fig)
    fig.update_xaxes(title_text="Year")
    style.finalize(fig, "Saved scenarios: median (solid) and 10th percentile (dotted) portfolio, today's dollars", height=style.H_SINGLE)
    style.show(fig, "planner_compare")
    df = pd.DataFrame([s["row"] for s in PL.saved])
    fm = {"Spend $/yr": style.money(0), "Conversion $/yr": style.money(0), "Mean real ret.": "{:.1%}", "Vol": "{:.1%}", "Success": "{:.1%}",
          "Max safe spend": style.money(0), "Median legacy": style.money(0), "Lifetime tax": style.money(0)}
    display(df.style.format(fm, na_rep="-").hide(axis="index"))


if ui.is_static():
    # headless demo: the defaults plus a no-conversion variant
    PL.saved = [_snapshot("Planner defaults")]
    _P = PL.last["P"]
    _alt = replace(_P, conv_amount=0.0)
    _res = pl.simulate(_alt, cfg, hist)
    _sm = pl.summary(_res)
    _smax, _ = pl.solve_max_spend(_alt, cfg, target=PL.last["target"], hist=hist, n_paths=500)
    _keep = PL.last
    PL.last = dict(_keep, P=_alt, res=_res, sm=_sm, s_max=_smax)
    PL.saved.append(_snapshot("No Roth conversions"))
    PL.last = _keep
    render_compare()
else:
    _name = W.Text(value="Scenario 1", description="Name", layout=W.Layout(width="260px"), style={"description_width": "45px"})
    _save = W.Button(description="Save current scenario", button_style="success")
    _clear = W.Button(description="Clear all")
    _cout = W.Output()
    PL.cmp_name, PL.cmp_save, PL.cmp_clear = _name, _save, _clear

    def _do_save(_=None):
        PL.saved.append(_snapshot(_name.value or f"Scenario {len(PL.saved) + 1}"))
        _name.value = f"Scenario {len(PL.saved) + 1}"
        _redraw()

    def _do_clear(_=None):
        PL.saved.clear(); _redraw()

    def _redraw():
        with _cout:
            from IPython.display import clear_output
            clear_output(wait=True)
            try:
                render_compare()
            except Exception as e:
                import traceback
                PL.errors.append(repr(e)); traceback.print_exc()

    _save.on_click(_do_save); _clear.on_click(_do_clear)
    display(W.VBox([W.HBox([_name, _save, _clear]), _cout]))
    _redraw()
"""


def section(nb, n=1):
    md = lambda t: nb.md(t.replace("@N@", str(n)))
    md(INTRO_MD)
    nb.code(SETUP_CODE.replace("@N@", str(n)))
    md("""
    ### @N@a. Planner
    Five tabs of controls (household & Social Security, spending, withdrawal strategy & conversions, Taiwan basic tax (optional), market assumptions) drive everything
    below in one pass: KPI strip, fan chart with a shortfall-risk panel, stacked balances, income sources vs spending, a tax/bracket/IRMAA
    timeline, the solver's success-vs-spending curve, and the year-by-year table.
    """)
    nb.code(PANEL_CODE)
    md("""
    ### @N@b. Sequence-of-returns risk
    Paths are split into quintiles by their cumulative real return in the first five years; the bars show success and legacy for each.
    (Uses the planner's current settings.)
    """)
    nb.code(SEQ_CODE)
    md("""
    ### @N@c. Roth conversion sweep
    Re-runs the plan for a range of annual conversion amounts (held until the "convert through year" setting) on **the same random paths**, so
    the differences are due to the conversions rather than luck. Conversions pay tax now (often from the taxable account) to shrink later RMDs,
    IRMAA exposure and the heirs' tax bill. Press the button after changing the planner (it uses ~1,000 paths per scenario).
    """)
    nb.code(SWEEP_CODE)
    md("""
    ### @N@d. Compare scenarios
    Set up a scenario in the planner, name it and **save**; change assumptions, save again. Saved scenarios are overlaid (median and 10th percentile)
    and compared in a KPI table. In a headless run a no-conversion variant is saved next to the defaults as a demonstration.
    """)
    nb.code(COMPARE_CODE)
