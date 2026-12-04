"""Generate the four FinancialReview notebooks (unexecuted, no outputs).

    python build_notebook.py              # writes 01..04 next to this script
    python build_notebook.py OUT_DIR      # ... or into OUT_DIR

    01_portfolio_review.ipynb   inventory / data quality, equity & drawdown, holdings, health, signals, trading, tax lots, paper portfolios
    02_benchmark.ipynb          benchmark-relative returns, cash-flow-adjusted (time-weighted) returns, attribution   (sections/sec_benchmark.py)
    03_spending.ipynb           spending & cash flow from transactions.csv                                           (section_spending below)
    04_planner.ipynb            retirement spending & drawdown planner                                               (sections/sec_planner.py)

Every notebook starts with the same setup cell (``section_setup``), so each one is self-contained and runs alone.

EXTENDING: ADD A SECTION
------------------------
A section is a function ``section(nb, n)`` that appends cells (``n`` = its number in that notebook; use ``f"## {n}. ..."``):

    def section_mine(nb, n=1):
        nb.md(f"## {n}. Something\\n...")
        nb.code(r'''
        from fr_analysis import benchmark          # logic lives in fr_analysis/<module>.py and takes the Bundle
        tbl, fig = benchmark.capture_ratios(b)     # returns (table, plotly figure); ``b`` is the Bundle
        display(tbl); style.show(fig, "benchmark_capture")
        ''')

Add it to the right entry of ``NOTEBOOKS`` below (the list order is the section order; numbers are assigned automatically).
Rules for section cells: the Bundle is ``b`` (plus shortcuts ``eq, opn, ret, acct, mv, px, sh, an, monthly`` defined by the
setup cell); use ``from fr_analysis import style`` for colours/axes/``style.show``; give every figure a ``name`` in
``style.show(fig, name)`` (it becomes the PNG file name when exporting). Guard optional data with ``if b.tx is not None:``.
Keep helper functions that deserve unit tests in ``fr_analysis/`` (tests in tests/).
"""
import sys
import textwrap
from pathlib import Path

import nbformat as nbf

sys.path.insert(0, str(Path(__file__).resolve().parent))      # so `sections` imports from anywhere
from sections import sec_benchmark, sec_planner               # noqa: E402


class NB:
    def __init__(self):
        self.cells = []

    def md(self, s):
        self.cells.append(nbf.v4.new_markdown_cell(textwrap.dedent(s).strip()))

    def code(self, s):
        self.cells.append(nbf.v4.new_code_cell(textwrap.dedent(s).strip()))


FILES = {"01": "01_portfolio_review.ipynb", "02": "02_benchmark.ipynb", "03": "03_spending.ipynb", "04": "04_planner.ipynb"}
LINKS = {k: f"[`{v}`]({v})" for k, v in FILES.items()}

COMMON_FOOT = """
    **Data and sync.** Everything is read from SQLite snapshots and `transactions.csv` (no Schwab, yfinance or app server needed to *run*),
    looked up in `data/` next to the notebooks or in `../server/`; override with `FR_DB`, `FR_SIM_DB`, `FR_TX`. On the Jupyter host the data is
    refreshed by `notebooks/sync_to_jupyter.sh` on the Mac that runs the app (it snapshots the databases safely and copies
    the config JSON files, benchmark prices and all four notebooks; your previous copies are kept in `.backups/`).
    Requirements: `pip install -r requirements.txt`. Interactive panels are ipywidgets; `FR_STATIC=1` (headless runs) renders their defaults as plain figures.

    > Warning: outputs contain real balances. Clear them before committing (`jupyter nbconvert --clear-output --inplace`).
"""


def _others(me):
    return ", ".join(f"{LINKS[k]} ({d})" for k, d in OTHER_DESC.items() if k != me)


OTHER_DESC = {"01": "portfolio review", "02": "benchmark and flow-adjusted returns", "03": "spending and cash flow", "04": "retirement planner"}


# ----------------------------------------------------------------------------- intros + shared setup
def section_intro(nb, key):
    text = {
        "01": f"""
    # FinancialReview 1/4: portfolio review

    **What it answers.** How has the portfolio behaved (equity curve, drawdowns, volatility), what is in it and what drives the P&L and risk,
    are the app's health metrics and signals informative, how much do you trade, which tax lots turn long-term soon, and how the paper portfolios do.
    The balance-based returns here include deposits and withdrawals; for flow-adjusted returns and benchmark comparisons use {LINKS["02"]}.

    **Data freshness.** Balances and holdings come from `balance_snapshots` / `eod_values` in `dashboard.db` as of the last sync; the "Data as of" line below the
    setup cell gives the exact last dates. `eod_values` rows are re-dated to the session whose close they hold (the app writes some of them at the open).

    **Other notebooks:** {_others("01")}.

    | Section | What | Source tables |
    |---|---|---|
    | 1 | Data inventory | all |
    | 2 | Equity curve, returns, drawdown, volatility, overnight vs intraday | `balance_snapshots` |
    | 3 | Holdings: weights, concentration, P&L attribution, correlation, risk contribution | `eod_values` |
    | 4 | Health metrics over time and do they lead returns | `analytics_history` |
    | 5 | Signal history and signal event study (are alerts predictive?) | `signals_history` |
    | 6 | Trading activity and turnover | `realized_trade_txns` |
    | 7 | Tax lots: what goes long-term soon | `lots` |
    | 8 | Paper-trading portfolios | `sim_portfolios.db` |
    """,
        "02": f"""
    # FinancialReview 2/4: benchmark and cash-flow-adjusted returns

    **What it answers.** What was the portfolio's return once deposits and withdrawals are removed (time-weighted), how does it compare with SPY, QQQ, SMH, VTI, AGG
    and a 60/40 mix (beta, alpha, capture, tracking error), which holdings make it a leveraged market bet, what the same money would have made in an index, and
    how each month splits into market P&L, income and flows.

    **Data freshness.** Needs `data/benchmarks.csv` (adjusted closes + T-bill yield) written by `fetch_benchmarks.py` during sync; the section shows the date range loaded.
    Portfolio data is as of the last sync.

    **Other notebooks:** {_others("02")}.
    """,
        "03": f"""
    # FinancialReview 3/4: spending and cash flow

    **What it answers.** What does the household actually spend (normalised for one-offs and genuinely missing months), where does it go, what recurs, what started or ended,
    what is seasonal or anomalous, what the next 12 months look like, and whether the portfolio's income covers the baseline.

    **Data freshness.** Built from `transactions.csv` (bank and credit-card export, repaired dates counted in the data notes); the last month is often partial and is flagged.
    The portfolio value used for the withdrawal rate is the last balance snapshot.

    **Other notebooks:** {_others("03")}. The baseline computed here feeds the planner.
    """,
        "04": f"""
    # FinancialReview 4/4: retirement spending and drawdown planner

    **What it answers.** Given a spending level, withdrawal strategy, Roth conversions and market assumptions: the odds of not running out, how much can safely be spent,
    taxes and IRMAA by year, and the after-tax legacy.

    **Data freshness.** Balances and the cash-flow baseline are as of the last sync; household, Social Security, tax tables and rules come from the JSON files the sync
    copies into `data/` (`personal.json`, `tax_brackets.json`, `rules.json`), falling back to built-in 2026 tables.

    **Other notebooks:** {_others("04")}.
    """,
    }[key]
    nb.md(text + COMMON_FOOT)


SETUP_CODE = r'''
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))          # so `fr_analysis` imports when the kernel starts elsewhere

# Re-running this cell in a long-lived kernel picks up a freshly synced fr_analysis package (otherwise the kernel keeps
# the old modules and newer notebook code fails with e.g. "module 'fr_analysis.ui' has no attribute 'md'").
import importlib
if "fr_analysis" in sys.modules:
    for _name in sorted((n for n in sys.modules if n.startswith("fr_analysis.")),
                        key=lambda n: (n not in ("fr_analysis.style", "fr_analysis.ui", "fr_analysis.data"), n)):
        importlib.reload(sys.modules[_name])
    importlib.reload(sys.modules["fr_analysis"])

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from IPython.display import display, Markdown

from fr_analysis import style, ui, load, Paths, perf_stats, align_to_sessions, drawdown, drawdown_episodes, \
    monthly_return_grid, spearman_ic, CASHLIKE, SHOCK_THRESHOLD   # importing `style` also sets the Plotly template + renderer

pd.set_option("display.width", 160)
pd.set_option("display.max_columns", 30)

b = load(Paths.resolve())
eq, opn, ret, acct = b.eq, b.opn, b.ret, b.acct
mv, px, sh, an = b.mv, b.px, b.sh, b.an
monthly = eq.resample("ME").last().pct_change().dropna()

_fresh = [f"balance snapshots through **{eq.index[-1]:%Y-%m-%d}**", f"eod prices through **{b.asof:%Y-%m-%d}** (close of that session)"]
if b.tx is not None:
    _fresh.append(f"transactions through **{b.tx.date.max():%Y-%m-%d}**")
display(ui.md("**Data as of:** " + "; ".join(_fresh) + ".\n\n" + "\n".join(f"- `{os.path.relpath(p, Path.cwd())}`" for p in (b.paths.db, b.paths.sim_db, b.paths.tx))))   # relative: no home-dir / username
_notes = "\n".join(f"- {n}" for n in b.notes)
if SHOW_NOTES:
    display(ui.md("### Data quality notes\n" + _notes))
else:   # pure HTML: a Markdown list inside <details> garbles; ui.html also keeps the $ amounts out of MathJax
    import html as _html
    display(ui.html(f"<details><summary><b>{len(b.notes)} data quality notes</b> (click to expand)</summary>"
                    f"<ul>{''.join('<li>' + _html.escape(str(n)) + '</li>' for n in b.notes)}</ul></details>"))
'''


def section_setup(nb, show_notes=True):
    nb.code(SETUP_CODE.replace("SHOW_NOTES", str(bool(show_notes))))


# ----------------------------------------------------------------------------- 1
def section_inventory(nb):
    nb.md("## 1. Data inventory")
    nb.code(r'''
    b.inventory
    ''')



# ----------------------------------------------------------------------------- 2
def section_equity(nb):
    nb.md("""
    ## 2. Equity curve and return statistics

    `balance_snapshots` holds an `open` and a `close` row per trading day, with a per-account split.

    **Caveat:** these are account balances, so deposits, withdrawals and Roth conversions show up as "returns".
    Large one-day moves are flagged below so you can check them against cash flows.
    """)
    nb.md('''
    **Interactive:** pick a date range and which accounts to include. The equity curve, drawdown, volatility and
    return statistics below all follow the controls (drawdown is measured from the peak *inside* the selected window).
    Headless/exported runs show the default (all history, all accounts).
    ''')
    nb.code(r'''
    dr2 = ui.DateRange(eq.index.min(), eq.index.max(), default="All")
    acc2 = ui.Multi(list(acct.columns), "Accounts")

    def render_equity(window, accounts):
        lo, hi = window
        accounts = accounts or list(acct.columns)
        a = acct.loc[lo:hi, accounts]
        tot = eq.loc[lo:hi] if len(accounts) == len(acct.columns) else a.sum(axis=1)
        if len(tot) < 5:
            print("Too few points in the selected range."); return
        fig = style.new_fig()
        for name in accounts:
            c = style.color("account", name)
            fig.add_scatter(x=a.index, y=a[name], name=name.replace("_", " ").title(), stackgroup="acct",
                            mode="lines", line=dict(width=0.6, color=c), fillcolor=style.rgba(c, 0.55),
                            hovertemplate="%{y:$,.0f}")
        fig.add_scatter(x=tot.index, y=tot, name="Total", mode="lines", line=dict(width=2.2, color=style.INK),
                        hovertemplate="%{y:$,.0f}")
        pk = tot.idxmax()
        fig.add_annotation(x=pk, y=tot.max(), text=f"Peak {style.usd(tot.max())}<br>{pk:%b %d, %Y}", showarrow=True,
                           arrowhead=0, ax=0, ay=-38, arrowcolor=style.MUTED, bgcolor="white")
        style.usd_axis(fig)
        style.finalize(fig, "Portfolio value (close), stacked by account", height=style.H_SINGLE)
        fig.update_yaxes(range=[0, tot.max() * 1.12])
        style.show(fig, "equity_by_account")
        print(f"{tot.index[0].date()} → {tot.index[-1].date()} | {len(tot)} closes | start ${tot.iloc[0]:,.0f}  "
              f"now ${tot.iloc[-1]:,.0f}  peak ${tot.max():,.0f} ({pk.date()})")

        r = tot.pct_change().dropna()
        dd = drawdown(tot)
        vol21 = r.rolling(21).std() * np.sqrt(252)
        ep = drawdown_episodes(dd, top=5)
        fig = style.new_fig(2, 1, shared_x=True, titles=["Drawdown from running peak (deepest episodes marked)",
                                                         "Rolling 21-day annualised volatility"],
                            row_heights=[0.6, 0.4], vspace=0.14)
        fig.add_scatter(x=dd.index, y=dd, name="Drawdown", mode="lines", line=dict(width=1, color=style.NEG),
                        fill="tozeroy", fillcolor=style.rgba(style.NEG, 0.3), hovertemplate="%{y:.1%}", row=1, col=1)
        _eps = ep.head(3)
        _pos = style.stagger_textpositions(_eps.trough)      # close-in-time troughs get left/right labels instead of overprinting
        for (_, e), _tp in zip(_eps.iterrows(), _pos):
            end = "ongoing" if pd.isna(e.recovered) else f"recovered {e.recovered:%b %d}"
            fig.add_scatter(x=[e.trough], y=[e.depth], mode="markers+text", showlegend=False, hoverinfo="skip",
                            marker=dict(size=8, color=style.INK), textposition=_tp,
                            text=[f"{e.depth:.1%}<br>{e.start:%b %d} → {end}"], textfont=dict(size=11), row=1, col=1)
        fig.add_scatter(x=vol21.index, y=vol21, name="21d vol", mode="lines", line=dict(width=1.8, color=style.ACCENT),
                        hovertemplate="%{y:.1%}", row=2, col=1)
        fig.add_hline(y=r.std() * np.sqrt(252), line=dict(dash="dash", color=style.MUTED, width=1), row=2, col=1,
                      annotation_text="full period", annotation_position="top left")
        style.pct_axis(fig, row=1, col=1); style.pct_axis(fig, row=2, col=1)
        fig.update_yaxes(range=[min(dd.min(), -0.01) * 1.3, 0.01], row=1, col=1)
        style.finalize(fig, "Drawdown and volatility", height=style.H_TWO_ROW, legend=False)
        style.show(fig, "drawdown_vol")
        st = perf_stats(r)
        ratio = ["Sharpe (rf=0)", "Sortino (rf=0)", "Calmar", "Skew", "Excess kurtosis"]
        display(st.to_frame("selected window").style.format(lambda v: f"{v:.2f}", subset=pd.IndexSlice[ratio, :])
                .format(lambda v: f"{v:+.2%}", subset=pd.IndexSlice[[i for i in st.index if i not in ratio], :]))
        display(ep.assign(recovered=ep.recovered.dt.strftime("%Y-%m-%d").fillna("not yet")).style.format({"depth": "{:.1%}"}))

    ui.panel({"window": dr2, "accounts": acc2}, render_equity)
    ''')
    nb.code(r'''
    # The snapshot series can have gaps (missed days); a "daily" return then spans several sessions.
    gap_days = eq.index.to_series().diff().dt.days.reindex(ret.index)

    z = (ret - ret.mean()) / ret.std()
    flagged = pd.DataFrame({"return": ret, "z": z, "Δ$": eq.diff().reindex(ret.index), "calendar_gap": gap_days})
    print("Possible cash-flow days or data gaps (|z| > 3 or gap > 4 calendar days):")
    flagged[(flagged.z.abs() > 3) | (flagged.calendar_gap > 4)].style.format(
        {"return": "{:+.2%}", "z": "{:+.1f}", "Δ$": "{:+,.0f}"})
    ''')
    nb.code(r'''
    stats = pd.DataFrame({"All history": perf_stats(ret),
                          "Last 6 months": perf_stats(ret[ret.index >= ret.index[-1] - pd.DateOffset(months=6)]),
                          "Last 3 months": perf_stats(ret[ret.index >= ret.index[-1] - pd.DateOffset(months=3)])})
    ratio_rows = ["Sharpe (rf=0)", "Sortino (rf=0)", "Calmar", "Skew", "Excess kurtosis"]
    stats.style.format(lambda v: f"{v:.2f}", subset=pd.IndexSlice[ratio_rows, :]) \
         .format(lambda v: f"{v:+.2%}", subset=pd.IndexSlice[[i for i in stats.index if i not in ratio_rows], :])
    ''')
    nb.md("""
    ### Monthly returns and overnight vs intraday split

    The open snapshot lets the daily move be split into **overnight** (prior close → open) and **intraday** (open → close).
    A persistent gap shows where the portfolio's return actually comes from. For leveraged, semis-heavy or
    covered-call holdings this split is often lopsided.
    """)
    nb.code(r'''
    grid = monthly_return_grid(eq)
    txt = grid.map(lambda v: "" if pd.isna(v) else f"{v:+.1%}")
    fig = go.Figure(go.Heatmap(z=grid.values, x=grid.columns, y=[str(y) for y in grid.index], text=txt.values,
                               texttemplate="%{text}", textfont=dict(size=13), colorscale="RdYlGn", zmid=0,
                               zmin=-0.12, zmax=0.12, xgap=3, ygap=3, hoverongaps=False,
                               hovertemplate="%{y} %{x}: %{z:+.2%}<extra></extra>",
                               colorbar=dict(tickformat=".0%", title=None)))
    fig.update_yaxes(autorange="reversed", type="category", showgrid=False, zeroline=False)
    fig.update_xaxes(side="top", showline=False, ticks="")
    style.finalize(fig, "Monthly returns (month-end to month-end)", height=max(300, 150 + 70 * len(grid)), legend=False)
    fig.update_layout(hovermode="closest", margin=dict(t=110, b=30))
    style.show(fig, "monthly_returns_heatmap")
    ''')
    nb.code(r'''
    both = pd.DataFrame({"open": opn, "close": eq}).dropna()
    overnight = (both["open"] / both["close"].shift(1) - 1).dropna()
    intraday = (both["close"] / both["open"] - 1).loc[overnight.index]
    cum = lambda r: (1 + r).cumprod() - 1
    fig = style.new_fig()
    fig.add_scatter(x=overnight.index, y=cum(overnight), name="Overnight only (close → open)",
                    line=dict(color=style.ACCENT, width=2), hovertemplate="%{y:+.1%}")
    fig.add_scatter(x=intraday.index, y=cum(intraday), name="Intraday only (open → close)",
                    line=dict(color="#f28e2b", width=2), hovertemplate="%{y:+.1%}")
    fig.add_scatter(x=overnight.index, y=cum(ret.loc[overnight.index]), name="Total",
                    line=dict(color=style.INK, width=1.5, dash="dot"), hovertemplate="%{y:+.1%}")
    style.pct_axis(fig); style.range_selector(fig)
    style.finalize(fig, "Cumulative return by session part", height=style.H_SINGLE)
    style.show(fig, "overnight_vs_intraday")
    pd.DataFrame({"mean": [overnight.mean(), intraday.mean()], "std": [overnight.std(), intraday.std()],
                  "hit rate": [(overnight > 0).mean(), (intraday > 0).mean()]},
                 index=["overnight", "intraday"]).style.format("{:.3%}")
    ''')



# ----------------------------------------------------------------------------- 3
def section_holdings(nb):
    nb.md("""
    ## 3. Holdings: weights, concentration, attribution, risk

    `eod_values` stores per-symbol end-of-day shares, price and market value (summed across accounts).
    """)
    nb.md('''
    **Interactive:** choose a date range and the symbols to show. Unselected symbols are grouped into "Other" in the
    weight chart; the cumulative P&L chart (yesterday's shares × today's price change, so buys/sells are stripped out)
    covers the selected symbols over the window. The default selection is every holding above 1% of the portfolio.
    ''')
    nb.code(r'''
    w = b.weights
    latest = b.latest_weights
    top_syms = latest[latest > 0.01].index.tolist()
    all_syms = latest[latest > 0].index.tolist()
    pnl = (sh.shift(1) * px.diff()).fillna(0)       # per-symbol daily P&L
    hhi = (w ** 2).sum(axis=1)

    dr3 = ui.DateRange(w.index.min(), w.index.max(), default="All")
    sym3 = ui.Multi(all_syms, "Symbols", default=top_syms, rows=10)

    def render_holdings(window, symbols):
        lo, hi = window
        symbols = symbols or top_syms
        ww = w.loc[lo:hi]
        wp = ww[symbols].assign(Other=ww.drop(columns=symbols).sum(axis=1))
        fig = style.new_fig(2, 1, shared_x=True, titles=["Weight by symbol", "Effective number of holdings (1 / HHI)"],
                            row_heights=[0.68, 0.32], vspace=0.12)
        for s_ in wp.columns:
            c = style.color("symbol", s_)
            fig.add_scatter(x=wp.index, y=wp[s_], name=s_, stackgroup="w", mode="lines", line=dict(width=0.5, color=c),
                            fillcolor=style.rgba(c, 0.8), hovertemplate="%{y:.1%}", row=1, col=1)
        h = hhi.loc[lo:hi]
        fig.add_scatter(x=h.index, y=1 / h, name="Effective N", showlegend=False, mode="lines",
                        line=dict(width=2, color="#f28e2b"), hovertemplate="%{y:.1f}", row=2, col=1)
        style.pct_axis(fig, row=1, col=1); fig.update_yaxes(range=[0, 1], row=1, col=1)
        style.finalize(fig, "Portfolio composition over time", height=style.H_TWO_ROW + 40)
        style.show(fig, "weights_and_concentration")

        cp = pnl.loc[lo:hi, symbols].cumsum()
        order = cp.iloc[-1].abs().sort_values(ascending=False).index[:12]       # keep the chart readable
        fig = style.new_fig()
        for s_ in order:
            fig.add_scatter(x=cp.index, y=cp[s_], name=s_, mode="lines", line=dict(width=2, color=style.color("symbol", s_)),
                            hovertemplate="%{y:$,.0f}")
        style.usd_axis(fig)
        style.finalize(fig, "Cumulative P&L, selected symbols (largest 12 by |P&L|)", height=style.H_SINGLE)
        style.show(fig, "pnl_cumulative_top")

    ui.panel({"window": dr3, "symbols": sym3}, render_holdings)
    latest[latest > 0].to_frame("weight").T.style.format("{:.1%}")
    ''')
    nb.code(r'''
    # P&L attribution: yesterday's shares × today's price change (strips out buys/sells).
    window = {"Full history": pnl, "Last 30 sessions": pnl.tail(30), "Last 5 sessions": pnl.tail(5)}
    attr = pd.DataFrame({k: v.sum() for k, v in window.items()})
    attr = attr[(attr.abs() > 1).any(axis=1)].sort_values("Full history")

    fig = style.new_fig(1, 3, titles=list(attr.columns), hspace=0.03)
    fig.update_layout(hovermode="closest")
    for j, col in enumerate(attr.columns, start=1):
        fig.add_bar(x=attr[col], y=attr.index, orientation="h", showlegend=False, name=col,
                    marker_color=[style.POS if v > 0 else style.NEG for v in attr[col]],
                    hovertemplate="%{y}: %{x:$,.0f}<extra></extra>", row=1, col=j)
        style.usd_axis(fig, "x", row=1, col=j)
    fig.update_yaxes(showticklabels=False, showgrid=False, row=1, col=2)
    fig.update_yaxes(showticklabels=False, showgrid=False, row=1, col=3)
    fig.update_yaxes(showgrid=False, row=1, col=1)
    style.finalize(fig, "P&L contribution by symbol", height=max(style.H_SINGLE, 120 + 24 * len(attr)), legend=False)
    style.show(fig, "pnl_attribution")
    ''')
    nb.code(r'''
    # Correlation and risk contribution over the last ~60 sessions (cash-like symbols excluded)
    risky = [s for s in latest[latest > 0.005].index if s not in CASHLIKE]
    r_sym = px[risky].pct_change().replace([np.inf, -np.inf], np.nan).tail(60).dropna(how="all", axis=1).dropna()
    risky = r_sym.columns.tolist()

    corr = r_sym.corr()
    fig = go.Figure(go.Heatmap(z=corr.values, x=risky, y=risky, zmin=-1, zmax=1, colorscale="RdBu_r", zmid=0,
                               text=corr.round(2).values, texttemplate="%{text}", textfont=dict(size=10),
                               xgap=1, ygap=1, hovertemplate="%{y} / %{x}: %{z:.2f}<extra></extra>",
                               colorbar=dict(title=None, len=0.85)))
    fig.update_yaxes(autorange="reversed", showgrid=False, zeroline=False)
    fig.update_xaxes(tickangle=-45, showline=False, side="bottom")
    n = len(risky)
    style.finalize(fig, f"Return correlation, last {len(r_sym)} sessions", height=int(min(900, max(style.H_SQUARE, 180 + 34 * n))), legend=False)
    fig.update_layout(hovermode="closest")
    style.show(fig, "correlation_heatmap")

    wv = latest.reindex(risky).fillna(0)
    cov = r_sym.cov() * 252
    port_var = float(wv @ cov @ wv)
    rc = wv * (cov @ wv) / port_var                      # share of portfolio variance
    comp = pd.DataFrame({"weight": wv, "risk share": rc}).sort_values("risk share")
    fig = style.new_fig()
    fig.add_bar(y=comp.index, x=comp["weight"], orientation="h", name="Weight", marker_color="#bab0ac",
                hovertemplate="%{x:.1%}", text=comp["weight"].map("{:.1%}".format), textposition="outside")
    fig.add_bar(y=comp.index, x=comp["risk share"], orientation="h", name="Share of risk", marker_color=style.ACCENT,
                hovertemplate="%{x:.1%}", text=comp["risk share"].map("{:.1%}".format), textposition="outside")
    fig.update_layout(barmode="group", hovermode="y unified", bargap=0.3, bargroupgap=0.05)
    style.pct_axis(fig, "x"); fig.update_yaxes(showgrid=False)
    fig.update_xaxes(range=[min(0, comp.min().min()) * 1.2, comp.max().max() * 1.18])
    style.finalize(fig, f"Weight vs share of portfolio variance (portfolio vol ≈ {np.sqrt(port_var):.1%})",
                   height=int(max(style.H_SINGLE, 140 + 44 * len(comp))))
    style.show(fig, "weight_vs_risk")

    dw = np.sqrt(np.diag(cov))
    print(f"Diversification ratio (weighted avg vol / portfolio vol): {(wv @ dw) / np.sqrt(port_var):.2f}  (1.0 = no diversification)")
    ''')



# ----------------------------------------------------------------------------- 4
def section_health(nb):
    nb.md("""
    ## 4. Health metrics over time

    `analytics_history` keeps one JSON snapshot per day (fragility, vol budget, concentration, regime, tax pressure).
    Below: how the metrics trended, and whether any of them lined up with the **next 5 and 20 sessions** of portfolio return.
    """)
    nb.code(r'''
    num_cols = b.an_num_cols
    show = [c for c in ["fragility_score", "vol_budget_used", "top_holding_pct", "bracket_pressure",
                        "total_pnl_pct", "total_income"] if c in an]
    pretty = lambda c: c.replace("_", " ").capitalize()
    fig = style.new_fig(2, 3, shared_x=True, titles=[pretty(c) for c in show], vspace=0.16, hspace=0.07)
    for i, c in enumerate(show):
        r, k = divmod(i, 3)
        fig.add_scatter(x=an.index, y=an[c], name=pretty(c), showlegend=False, mode="lines",
                        line=dict(width=1.8, color=style.CATEGORICAL[i]), row=r + 1, col=k + 1)
    fig.update_layout(hovermode="x")
    style.finalize(fig, "Health metrics", height=style.H_TWO_ROW, legend=False)
    style.show(fig, "health_metrics")

    # regime timeline: one row per categorical field, one bar per run of identical values
    cats = [c for c in ["market_regime", "vol_regime", "fragility_level", "top_holding"] if c in an]
    fig = style.new_fig()
    seen = {}
    for row_i, c in enumerate(cats):
        runs = an[c].ne(an[c].shift()).cumsum()
        spans = an.reset_index().groupby(runs.values).agg(val=(c, "first"), start=("as_of", "min"), end=("as_of", "max"))
        spans["end"] = spans["end"] + pd.Timedelta(days=1)
        print(f"{c}: " + " → ".join(f"{r.val} ({r.start:%b %d}–{(r.end - pd.Timedelta(days=1)):%b %d})" for r in spans.itertuples()))
        for r in spans.itertuples():
            col = seen.setdefault(str(r.val), style.CATEGORICAL[len(seen) % len(style.CATEGORICAL)])
            fig.add_bar(y=[pretty(c)], x=[(r.end - r.start).total_seconds() * 1000], base=[r.start], orientation="h",
                        marker=dict(color=col, line=dict(color="white", width=2)), text=[str(r.val) if (r.end - r.start).days >= 5 else ""], textposition="inside",
                        insidetextanchor="middle", textfont=dict(color="white", size=12), showlegend=False,
                        hovertemplate=f"{r.val}<br>{r.start:%b %d} – {(r.end - pd.Timedelta(days=1)):%b %d}<extra></extra>")
    fig.update_layout(barmode="overlay", hovermode="closest", bargap=0.35)
    fig.update_xaxes(type="date"); fig.update_yaxes(autorange="reversed", showgrid=False, zeroline=False)
    style.finalize(fig, "Regime timeline", height=130 + 70 * len(cats), legend=False)
    style.show(fig, "regime_timeline")
    ''')
    nb.code(r'''
    fwd = pd.DataFrame({f"fwd_{h}d": eq.shift(-h) / eq - 1 for h in (1, 5, 20)})
    an_s = an[num_cols].copy()
    an_s.index = align_to_sessions(an_s.index, eq.index)
    an_s = an_s[~an_s.index.duplicated(keep="last")].join(fwd, how="inner")

    ic = spearman_ic(an_s[num_cols], an_s[fwd.columns]).sort_values("fwd_20d")
    print(f"Spearman rank correlation, metric today vs forward portfolio return (n≈{len(an_s)}; |ρ|<~0.15 is noise at this size)")
    fig = go.Figure(go.Heatmap(z=ic.values, x=["next 1d", "next 5d", "next 20d"], y=[c.replace("_", " ") for c in ic.index],
                               zmin=-0.5, zmax=0.5, zmid=0, colorscale="RdBu_r", text=ic.round(2).values, texttemplate="%{text:+.2f}",
                               xgap=2, ygap=2, hovertemplate="%{y} vs %{x}: %{z:+.2f}<extra></extra>",
                               colorbar=dict(title=None)))
    fig.update_yaxes(autorange="reversed", showgrid=False, zeroline=False)
    fig.update_xaxes(side="top", showline=False, ticks="")
    style.finalize(fig, "Do health metrics lead returns? (Spearman ρ)", height=int(max(style.H_SINGLE, 150 + 30 * len(ic))), legend=False)
    fig.update_layout(hovermode="closest", margin=dict(t=110))
    style.show(fig, "health_metric_ic")
    ''')



# ----------------------------------------------------------------------------- 5
def section_signals(nb):
    nb.md("""
    ## 5. Signal history and event study

    The app records every detector hit (`signals_history`). The questions here:
    - Which alerts are effectively **always on**? Those are candidates for retuning thresholds.
    - When a signal **newly fires** (onset after at least one quiet day), what does the portfolio do next?
    """)
    nb.code(r'''
    daily = b.sig_daily
    days = daily.as_of.nunique()
    summary = daily.groupby("kind").agg(days_active=("as_of", "nunique"), symbols=("symbol", "nunique"),
                                        crit_days=("sev", lambda s: (s == 2).sum()))
    summary["% of days on"] = summary.days_active / days
    summary = summary.sort_values("% of days on", ascending=False)
    display(summary.style.format({"% of days on": "{:.0%}"}))

    heat = daily.groupby([pd.Grouper(key="as_of", freq="W"), "kind"]).size().unstack(fill_value=0).T
    heat = heat.loc[summary.index]
    fig = go.Figure(go.Heatmap(z=heat.values, x=heat.columns, y=heat.index, colorscale="Reds", xgap=1, ygap=1,
                               hovertemplate="%{y}<br>week of %{x|%b %d}: %{z} hits<extra></extra>",
                               colorbar=dict(title="hits")))
    fig.update_yaxes(autorange="reversed", showgrid=False, zeroline=False)
    fig.update_xaxes(tickformat="%b %d", showline=False)
    style.finalize(fig, "Signal hits per week", height=int(max(style.H_SINGLE, 140 + 30 * len(heat))), legend=False)
    fig.update_layout(hovermode="closest")
    style.show(fig, "signal_hits_weekly")
    ''')
    nb.code(r'''
    # Onsets: a (kind, symbol) appearing on a signal day when it was absent on the previous signal day.
    sig_days = pd.DatetimeIndex(sorted(daily.as_of.unique()))
    prev_day = dict(zip(sig_days[1:], sig_days[:-1]))
    present = set(zip(daily.as_of, daily.kind, daily.symbol))
    onsets = daily[[(prev_day.get(d), k, s) not in present and d in prev_day
                    for d, k, s in zip(daily.as_of, daily.kind, daily.symbol)]].copy()
    onsets["session"] = align_to_sessions(pd.DatetimeIndex(onsets.as_of), eq.index)
    fwd_sig = pd.DataFrame({f"fwd_{h}d": eq.shift(-h) / eq - 1 for h in (1, 5, 20)})
    ev = onsets.drop_duplicates(["session", "kind"]).join(fwd_sig, on="session").dropna(subset=["fwd_5d"])

    base = fwd_sig.mean()
    study = ev.groupby("kind").agg(events=("session", "size"),
                                   fwd_1d=("fwd_1d", "mean"), fwd_5d=("fwd_5d", "mean"), fwd_20d=("fwd_20d", "mean"),
                                   hit_5d=("fwd_5d", lambda x: (x > 0).mean()))
    study.loc["(baseline, any day)"] = [len(fwd_sig.dropna()), *base.values, (fwd_sig.fwd_5d > 0).mean()]

    pl = study.sort_values("fwd_5d")
    fig = style.new_fig()
    for col, name, c in [("fwd_5d", "Next 5 sessions", style.ACCENT), ("fwd_20d", "Next 20 sessions", "#f28e2b")]:
        fig.add_bar(y=[f"{k} (n={int(n)})" for k, n in zip(pl.index, pl.events)], x=pl[col], orientation="h", name=name,
                    marker_color=c, hovertemplate="%{x:+.2%}")
    fig.update_layout(barmode="group", hovermode="y unified")
    style.pct_axis(fig, "x", digits=1); fig.update_yaxes(showgrid=False)
    style.finalize(fig, "Mean forward portfolio return after a signal onset", height=int(max(style.H_SINGLE, 160 + 52 * len(pl))))
    style.show(fig, "signal_event_study")
    print("Mean forward portfolio return after a signal onset vs any day. Small event counts → treat as anecdotal.")
    study.style.format({"events": "{:.0f}", "fwd_1d": "{:+.2%}", "fwd_5d": "{:+.2%}", "fwd_20d": "{:+.2%}", "hit_5d": "{:.0%}"})
    ''')



# ----------------------------------------------------------------------------- 6
def section_trading(nb):
    nb.md("""
    ## 6. Trading activity and turnover

    From `realized_trade_txns` (Schwab fills). `net_amount < 0` is a buy (cash out), `> 0` is a sell.
    Money-market sweeps (SWVXX) are excluded.
    """)
    nb.code(r'''
    tx_ = b.trades
    m = tx_.groupby([pd.Grouper(key="trade_date", freq="MS"), "side"])["gross"].sum().unstack(fill_value=0)
    m = m.reindex(columns=["buy", "sell"], fill_value=0)
    net = m["sell"] - m["buy"]
    fig = style.new_fig()
    fig.add_bar(x=m.index, y=m["sell"], name="Sells", marker_color=style.POS, hovertemplate="%{y:$,.0f}")
    fig.add_bar(x=m.index, y=-m["buy"], name="Buys", marker_color=style.NEG, hovertemplate="%{y:$,.0f}")
    fig.add_scatter(x=net.index, y=net, name="Net (sells − buys)", mode="lines+markers", line=dict(color=style.INK, width=1.5),
                    marker=dict(size=5), hovertemplate="%{y:$,.0f}")
    fig.update_layout(barmode="relative")
    fig.update_xaxes(tickformat="%b %y", dtick="M3" if len(m) > 18 else "M1", tickangle=0)
    style.usd_axis(fig)
    style.finalize(fig, "Monthly gross buys (down) and sells (up)", height=style.H_SINGLE)
    style.show(fig, "trading_monthly")

    recent = tx_[tx_.trade_date >= eq.index[0]]
    turnover = min(recent.loc[recent.side == "buy", "gross"].sum(), recent.loc[recent.side == "sell", "gross"].sum()) / eq.mean()
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    print(f"Since {eq.index[0].date()}: {len(recent)} fills, one-way turnover ≈ {turnover:.0%} of avg value "
          f"(≈ {turnover / yrs:.0%}/yr)")

    by_sym = tx_.groupby("symbol").agg(fills=("gross", "size"), gross=("gross", "sum"), net_cash=("net_amount", "sum"),
                                     first=("trade_date", "min"), last=("trade_date", "max"))
    by_sym.sort_values("gross", ascending=False).head(15).style.format(
        {"gross": style.money(0), "net_cash": style.money(0, True), "first": "{:%Y-%m-%d}", "last": "{:%Y-%m-%d}"})
    ''')



# ----------------------------------------------------------------------------- 7
def section_lots(nb):
    nb.md("## 7. Tax lots: what crosses into long-term soon")
    nb.code(r'''
    lots = b.lots
    asof = b.asof
    print(f"Priced at {asof.date()} closes from eod_values")
    display(lots.groupby(["symbol", "term"])[["cost", "value", "unrealized"]].sum().unstack("term").fillna(0)
            .style.format(style.money(0)))

    ut = lots.groupby(["symbol", "term"]).unrealized.sum().unstack(fill_value=0)
    ut = ut.reindex(columns=["short", "long"], fill_value=0)
    ut = ut.loc[ut.sum(axis=1).sort_values().index]
    fig = style.new_fig()
    fig.add_bar(y=ut.index, x=ut["short"], orientation="h", name="Short-term", marker_color="#f28e2b", hovertemplate="%{x:$,.0f}")
    fig.add_bar(y=ut.index, x=ut["long"], orientation="h", name="Long-term", marker_color=style.ACCENT, hovertemplate="%{x:$,.0f}")
    fig.update_layout(barmode="relative", hovermode="y unified")
    style.usd_axis(fig, "x"); fig.update_yaxes(showgrid=False)
    style.finalize(fig, "Unrealized gain / loss by symbol and holding period", height=int(max(style.H_SINGLE, 160 + 30 * len(ut))))
    style.show(fig, "lots_unrealized")

    soon = lots[(lots.days_to_LT > 0) & (lots.days_to_LT <= 120)].sort_values("days_to_LT")
    if len(soon):
        wk = soon.assign(week=soon.long_term_on.dt.to_period("W").dt.start_time).groupby(["week", "symbol"]).value.sum().unstack(fill_value=0)
        fig = style.new_fig()
        for s in wk.columns:
            fig.add_bar(x=wk.index, y=wk[s], name=s, marker_color=style.color("symbol", s), hovertemplate="%{y:$,.0f}")
        fig.update_layout(barmode="stack")
        fig.update_xaxes(tickformat="%b %d")
        style.usd_axis(fig)
        style.finalize(fig, "Market value of short-term lots turning long-term, by week (next 120 days)", height=style.H_SINGLE)
        style.show(fig, "lots_turning_long_term")
    print("Short-term lots turning long-term within 120 days (hold if you can, especially gains):")
    soon[["symbol", "account", "acquired_date", "quantity", "cost_per_share", "price", "unrealized", "long_term_on", "days_to_LT"]] \
        .style.format({"acquired_date": "{:%Y-%m-%d}", "long_term_on": "{:%Y-%m-%d}", "cost_per_share": "{:.2f}",
                       "price": "{:.2f}", "unrealized": style.money(0, True), "quantity": "{:,.0f}"})
    ''')
    nb.code(r'''
    # Tax-loss harvesting candidates: lots with unrealized losses
    losses = lots[lots.unrealized < 0].sort_values("unrealized")
    print(f"Lots under water: {len(losses)}, total {style.money(0)(losses.unrealized.sum())} "
          f"(short-term {style.money(0)(losses.loc[losses.term=='short','unrealized'].sum())})")
    losses[["symbol", "account", "acquired_date", "term", "quantity", "cost_per_share", "price", "unrealized"]].head(15) \
        .style.format({"acquired_date": "{:%Y-%m-%d}", "cost_per_share": "{:.2f}", "price": "{:.2f}",
                       "unrealized": style.money(0, True), "quantity": "{:,.0f}"})
    ''')



# ----------------------------------------------------------------------------- 8
def section_sim(nb):
    nb.md("## 8. Paper-trading portfolios (`sim_portfolios.db`)")
    nb.code(r'''
    if b.sim is not None:
        ports = b.sim.set_index("name").sort_values("return", ascending=False)
        display(ports[["is_active", "seed_capital", "total_value", "return", "positions", "trades", "dividends", "created"]]
                .style.format({"seed_capital": style.money(0), "total_value": style.money(0), "return": "{:+.1%}",
                               "dividends": style.money(0), "trades": "{:.0f}"}))
        pl = ports.sort_values("return")
        fig = style.new_fig()
        fig.update_layout(hovermode="closest")
        fig.add_bar(y=[n + ("  ●" if a else "") for n, a in zip(pl.index, pl.is_active)], x=pl["return"], orientation="h",
                    marker_color=[style.POS if v >= 0 else style.NEG for v in pl["return"]],
                    text=pl["return"].map("{:+.1%}".format), textposition="outside", cliponaxis=False,
                    customdata=np.c_[pl.total_value, pl.trades], showlegend=False,
                    hovertemplate="%{y}<br>return %{x:+.1%}<br>value %{customdata[0]:$,.0f}<br>%{customdata[1]:.0f} trades<extra></extra>")
        style.pct_axis(fig, "x"); fig.update_yaxes(showgrid=False)
        fig.update_xaxes(range=[min(0, pl["return"].min()) * 1.25 - 0.02, pl["return"].max() * 1.2 + 0.02])
        style.finalize(fig, "Paper portfolios: return on seed capital (● = active)", height=int(max(style.H_SINGLE, 140 + 34 * len(pl))), legend=False)
        style.show(fig, "sim_returns")
        print("Note: holdings market_value is as of each holding's last refresh in the app, not live.")
    else:
        print("sim_portfolios.db not found; skipped")
    ''')



# ----------------------------------------------------------------------------- 9
def section_spending(nb, n=1):
    nb.md(f"""
    ## {n}. Spending & cash flow (`transactions.csv`)

    A deep dive on the bank and credit-card export. Logic lives in `fr_analysis/cashflow.py`; set `FR_TX` to point elsewhere.
    Category groups mirror `CATEGORY_MAP` in `server/spending_analytics.py`; *core* = Housing, Utilities, Groceries, Insurance.

    Three data problems are handled explicitly (plus one declared fact: months you were travelling are real, not missing) instead of silently distorting every average:

    1. **One-off credits** (a car sale, a big refund) are separated from spending. Credits above `ONE_OFF_CREDIT_MIN` do not net against spending, unless they exactly reverse an earlier charge.
    2. **Coverage gaps**: months where spending collapses or housing disappears may be missing account exports. They are flagged on every chart (red shading) and excluded from baselines, seasonality and the forecast. **Known quiet periods** are different: Nov 2025 - Mar 2026 was travel (`cashflow.KNOWN_QUIET`), so those months have little recorded spending because there was little spending. They are labelled "travel" (blue shading), count as real months at their actual low spend, and stay in every average, run-rate and the baseline.
    3. **Regime changes**: recurring payments are detected with first/last seen, so an ended mortgage never inflates the run-rate and a new rent shows up as a start.

    **Date repair:** part of the export has mangled dates (`2011/2/26` means **Nov 2, 2026**). `fr_analysis.data` repairs them (count in the data-quality notes above).
    """)
    nb.code(r"""
    from fr_analysis import cashflow as cfm
    from IPython.display import HTML

    if b.tx is None:
        print(f"{b.paths.tx.name} not found; this notebook has nothing to show without transactions.csv")
        cf = None
    else:
        cf = cfm.prepare(b)
        base = cfm.baseline_spending(b)
        S = cf.spend
        display(ui.html(cfm.kpi_html(cfm.burn_kpis(cf, base))))
        display(ui.md("**How the baseline is built** (`cashflow.baseline_spending(b)`: "
                         f"core ${base['core']:,.0f} + discretionary ${base['discretionary']:,.0f} = **${base['total']:,.0f}/yr**)\n"
                         + "\n".join(f"- {n}" for n in base["notes"])))
    """)
    nb.md("""
    ### Data cleaning: what was reclassified, known quiet periods, and where data looks missing
    """)
    nb.code(r"""
    if cf is not None:
        print(f"Credits above ${cfm.ONE_OFF_CREDIT_MIN:,.0f} in expense categories (ONE_OFF_CREDIT_MIN). One-off credits are excluded from spending; "
              "a credit that reverses a same-merchant charge still nets:")
        display(cf.oneoffs.style.format({"date": "{:%Y-%m-%d}", "credit": style.money(2)}).hide(axis="index"))
        mo = cf.months
        quiet = mo[mo.quiet][["spend", "housing", "n_tx", "n_accounts", "quiet_label"]].rename(columns={"quiet_label": "label"})
        if len(quiet):
            print("Known quiet periods (declared in cashflow.KNOWN_QUIET). These are real months at their actual low spend and are "
                  "INCLUDED in averages, run-rates and the baseline:")
            display(quiet.style.format({"spend": style.money(0), "housing": style.money(0)}))
        flagged = mo[mo.gap | mo.partial][["spend", "housing", "n_tx", "n_accounts", "reason"]]
        print(f"Suspected coverage gaps elsewhere (spending < {cfm.GAP_SPEND_FRAC:.0%} of the median month, or no housing payment). "
              "Possibly a missing export; they are excluded and not treated as cheap months:")
        display(flagged.style.format({"spend": style.money(0), "housing": style.money(0)}))
        acc = cf.cov.accounts.copy()
        acc["note"] = np.where(acc.stopped_early, "no activity in the latest month(s): ended, or export missing", "")
        display(acc.style.format({"first": "{:%b %Y}", "last": "{:%b %Y}", "median_count": "{:.0f}"}))
        style.show(cfm.fig_coverage(cf), "coverage_heatmap")
    """)
    nb.md("""
    ### Explore: filter, then drill group > category > merchant > transactions

    Date range, groups, categories and accounts drive the monthly bars and the drill-down. The three **Drill** dropdowns narrow the chain
    (pick a group to see its categories; pick a category or merchant to see merchants / the monthly history); the table below lists the matching transactions
    (searchable, sortable, CSV download). Red shading = suspected missing data, blue = known quiet period (travel). One-off credits are not subtracted.
    """)
    nb.code(r"""
    if cf is not None:
        groups = S.groupby("group").expense_adj.sum().sort_values(ascending=False).index.tolist()
        cats = sorted(S.cat_label.unique())
        accts = sorted(S.Account.unique())
        top_m = S.groupby("merchant").expense_adj.sum().sort_values(ascending=False).head(60).index.tolist()
        ALL = "(all)"
        dr9 = ui.DateRange(S.date.min(), S.date.max(), default="All")
        ctl = {"window": dr9, "groups_sel": ui.Multi(groups, "Groups", rows=len(groups)),
               "cats_sel": ui.Multi(cats, "Categories", rows=10), "accts_sel": ui.Multi(accts, "Accounts", rows=len(accts)),
               "g": ui.Choice([ALL] + groups, "Drill: group"), "c": ui.Choice([ALL] + cats, "Drill: category"),
               "m": ui.Choice([ALL] + top_m, "Drill: merchant")}

        def render_explore(window, groups_sel, cats_sel, accts_sel, g, c, m):
            lo, hi = window
            d = S[(S.date >= lo) & (S.date <= hi) & S.group.isin(groups_sel or groups) & S.cat_label.isin(cats_sel or cats)
                  & S.Account.isin(accts_sel or accts)]
            if d.empty:
                print("No spending in this selection."); return
            # covered calendar months in the window (known quiet months count even when the selection has no spend in them)
            cm_win = [mm for mm in cf.cov.covered_months if pd.Timestamp(lo).to_period("M").to_timestamp() <= mm <= pd.Timestamp(hi)]
            n_cov = len(cm_win)
            avg = d.loc[d.month.isin(cm_win)].expense_adj.sum() / n_cov if n_cov else np.nan
            print(f"Selection: ${d.expense_adj.sum():,.0f} over {d.month.nunique()} months, {len(d)} charges"
                  + (f"; average ${avg:,.0f}/month over its {n_cov} covered months" if n_cov else ""))
            style.show(cfm.fig_monthly(cf, d), "spending_by_group")
            fig, dd_, _ = cfm.drill_figure(d, None if g == ALL else g, None if c == ALL else c, None if m == ALL else m)
            style.show(fig, "spending_drilldown")
            ui.table(dd_.sort_values("date", ascending=False)[["date", "Account", "Description", "Category", "group", "expense", "oneoff_credit"]],
                     "spending_transactions", formats={"date": "{:%Y-%m-%d}", "expense": style.money(2)})

        ui.panel(ctl, render_explore)
    """)
    nb.md("""
    ### Cash flow: where the money went (Sankey)

    Income sources flow into *Cash in*, then out to spending groups, taxes paid from these accounts, and net saved (or a draw if outflows exceed inflows).
    Choose the period; **Covered months only** skips suspected gap months (known quiet months such as travel are kept) so inflows and outflows are comparable. Only the accounts in the export are visible,
    so "net saved" is a lower bound on what reaches the portfolio.
    """)
    nb.code(r"""
    if cf is not None:
        periods = cfm.period_months(cf)
        def render_sankey(period):
            style.show(cfm.fig_sankey(cf, periods[period], period), "cashflow_sankey")
        ui.panel({"period": ui.Choice(list(periods), "Period", default="Covered months only")}, render_sankey)
    """)
    nb.md("""
    ### Recurring payments: what started, what ended

    A merchant is recurring when >= 60% of its charges are within +-35% of one amount at a regular cadence. *Ended* = silent for more than 2 cadences;
    *late* = overdue but not yet ended. Annualised cost = typical amount x payments per year.
    """)
    nb.code(r"""
    if cf is not None:
        rec = cf.rec.copy()
        show = rec[["merchant", "category", "status", "late", "regime", "cadence", "n", "typical", "annual_cost", "first_seen", "last_seen", "next_expected", "missed"]]
        display(show.style.format({"typical": style.money(2), "annual_cost": style.money(0), "first_seen": "{:%Y-%m-%d}", "last_seen": "{:%Y-%m-%d}",
                                   "next_expected": "{:%Y-%m-%d}"}, na_rep="").hide(axis="index"))
        end_, new_ = rec[rec.regime == "stopped"], rec[rec.regime == "started"]
        print(f"Active recurring: {int((rec.status == 'active').sum())} payments = ${rec.loc[rec.status == 'active', 'annual_cost'].sum():,.0f}/yr. "
              f"Ended: {len(end_)} (${end_.annual_cost.sum():,.0f}/yr of former run-rate). Started after the data began: {len(new_)}.")
        style.show(cfm.fig_recurring(cf), "recurring_timeline")
    """)
    nb.md("""
    ### Trends, seasonality and anomalies
    """)
    nb.code(r"""
    if cf is not None:
        style.show(cfm.fig_trends(cf), "category_trends")
        yy = cfm.fig_yoy(cf)
        if yy is not None:
            style.show(yy, "spending_yoy")
        style.show(cfm.fig_seasonality(cf), "seasonality")
        mon, big = cfm.anomalies(cf)
        style.show(cfm.fig_anomalies(cf), "anomalies")
        print("Group-months far above the group's robust baseline (non-recurring spending, covered months):")
        display(mon.head(12).style.format({"month": "{:%b %Y}", "amount": style.money(0), "typical": style.money(0), "excess": style.money(0), "z": "{:.1f}"}).hide(axis="index"))
        print("Unusually large single charges:")
        display(big.head(15).style.format({"date": "{:%Y-%m-%d}", "expense_adj": style.money(0), "typical": style.money(0)}).hide(axis="index"))
    """)
    nb.md("""
    ### 12-month forecast

    Scheduled = active recurring payments at their next expected dates (late ones included). The rest is the covered-month run-rate: core at its recent level,
    discretionary at its trimmed level times a seasonal index (shrunk toward 1: there are only 1-2 observations per calendar month).
    The band is the historical 10th-90th percentile spread of non-recurring monthly spending, not a statistical interval.
    """)
    nb.code(r"""
    if cf is not None:
        fc = cfm.forecast(cf)
        style.show(cfm.fig_forecast(cf, fc, base), "forecast_12m")
        display(fc.round(0).style.format(style.money(0)))
    """)
    nb.md("""
    ### Can the portfolio fund it? Burn rate, coverage and the wealth effect
    """)
    nb.code(r"""
    if cf is not None:
        k = cfm.burn_kpis(cf, base)
        print(f"Baseline ${k['annual']:,.0f}/yr (${k['monthly_runrate']:,.0f}/mo, {k['pct_core']:.0%} core) vs portfolio ${cf.port_value:,.0f}: "
              f"withdrawal rate {k['withdrawal_rate']:.2%}. Taxes are not included (spending only).")
        if pd.notna(k["portfolio_income"]):
            print(f"App's projected portfolio income ${k['portfolio_income']:,.0f}/yr covers {k['income_coverage']:.0%} of the baseline.")
        style.show(cfm.fig_income_coverage(cf, base), "income_coverage")

        # Does spending move with the market? Covered months only
        cm = cf.months.index[cf.months.covered]
        me = lambda x: x.groupby("month").expense_adj.sum().reindex(cm, fill_value=0)
        joined = pd.DataFrame({"portfolio_return": monthly.rename(lambda d: d.to_period("M").to_timestamp()),
                               "discretionary": me(S[(S.tier == "discretionary") & (S.stream == "")])}).dropna()
        if len(joined) >= 4:
            rho = joined.rank().corr().loc["portfolio_return", "discretionary"]
            slope, icpt = np.polyfit(joined.portfolio_return, joined.discretionary, 1)
            xs = np.array([joined.portfolio_return.min(), joined.portfolio_return.max()])
            fig = style.new_fig()
            fig.update_layout(hovermode="closest")
            fig.add_scatter(x=joined.portfolio_return, y=joined.discretionary, mode="markers+text", showlegend=False,
                            text=[d.strftime("%b %y") for d in joined.index], textposition="top center", textfont=dict(size=11),
                            marker=dict(size=11, color="#f28e2b", line=dict(color="white", width=1)),
                            hovertemplate="%{text}<br>portfolio %{x:+.1%}<br>discretionary %{y:$,.0f}<extra></extra>")
            fig.add_scatter(x=xs, y=icpt + slope * xs, mode="lines", showlegend=False, hoverinfo="skip",
                            line=dict(color=style.MUTED, dash="dash", width=1.5))
            style.pct_axis(fig, "x"); style.usd_axis(fig)
            style.finalize(fig, f"Wealth effect? Spearman rho = {rho:+.2f} (n={len(joined)} covered months)", height=style.H_SINGLE + 40,
                           xtitle="Portfolio return that month", ytitle="Non-recurring discretionary spend")
            style.show(fig, "wealth_effect")
    """)



def section_next_ideas(nb):
    nb.md("""
    ## Next ideas

    Done since the first version: benchmark-relative returns and cash-flow-adjusted (time-weighted) returns ({bm}), the spending deep dive ({sp}) and the retirement planner ({pl}).

    - **Signal tuning**: for detectors on > 80% of days in section 5, sweep thresholds against the history to find levels that actually separate states.
    - **Flow-adjusted statistics here**: the equity statistics in section 2 are balance-based; feed the detected flows from {bm} into them so Sharpe/drawdown exclude deposits and withdrawals.
    - **Real flow ledger**: replace the inferred flows with Schwab transaction history (deposits, withdrawals, distributions) once it is synced.
    """.format(bm=LINKS["02"], sp=LINKS["03"], pl=LINKS["04"]))


# notebook key -> (setup shows full notes?, [section functions]); numbers are assigned by position for numbered sections
NOTEBOOKS = {
    "01": (True, [section_inventory, section_equity, section_holdings, section_health, section_signals, section_trading,
                  section_lots, section_sim, section_next_ideas]),
    "02": (False, [sec_benchmark.section]),
    "03": (False, [section_spending]),
    "04": (False, [sec_planner.section]),
}


def build_notebook(key: str) -> nbf.NotebookNode:
    show_notes, sections = NOTEBOOKS[key]
    nb = NB()
    section_intro(nb, key)
    section_setup(nb, show_notes)
    for section in sections:
        section(nb)                           # single-section notebooks default to n=1 (section numbers restart per notebook)
    for i, c in enumerate(nb.cells):
        c["id"] = f"{key}-{i:03d}"            # stable ids: rebuilding does not churn diffs
    notebook = nbf.v4.new_notebook(cells=nb.cells)
    notebook.metadata["kernelspec"] = {"name": "python3", "display_name": "Python 3", "language": "python"}
    nbf.validate(notebook)
    return notebook


def build() -> dict[str, nbf.NotebookNode]:
    return {FILES[k]: build_notebook(k) for k in NOTEBOOKS}


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    out.mkdir(parents=True, exist_ok=True)
    for name, notebook in build().items():
        nbf.write(notebook, out / name)
        print("wrote", out / name)
