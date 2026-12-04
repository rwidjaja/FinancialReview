"""Benchmark & return-attribution section. ``section(nb, n=1)`` appends the cells (``n`` = section number, used for the
headings); logic lives in fr_analysis/benchmark.py. Used by build_notebook.py for ``02_benchmark.ipynb``
(needs ``notebooks/sections/`` importable, i.e. run build_notebook from the notebooks dir)."""


def section(nb, n=1):
    _md = nb.md
    md = lambda t: _md(t.replace("@N@", str(n)))
    md("""
    ## @N@. Benchmark and return attribution

    `01_portfolio_review.ipynb` measures the portfolio on its own. This notebook asks **against what** and **where the return came from**.
    It needs `data/benchmarks.csv` (adjusted closes for SPY, QQQ, SMH, VTI, AGG and the 13-week T-bill yield `IRX` for
    the risk-free rate), written by `fetch_benchmarks.py` on the Mac during sync (Yahoo rate-limits this host).
    The 60/40 comparison is SPY/AGG rebalanced daily. Without the file only the cash-flow part (@N@.1) and the monthly
    waterfall (@N@.5) render.

    **The balance is not a return series.** `balance_snapshots` includes deposits, withdrawals and distributions, so a
    $500k deposit looks like a +10% day and inflates every beta, alpha and Sharpe computed on it. Section @N@.1 first
    *estimates the external flows* as the part of each day's balance change that market moves cannot explain:

    `flow ≈ Δbalance − yesterday's balance × expected return`

    where the expected return comes from yesterday's holdings × price changes (available since `eod_values` starts) combined
    with benchmark returns in one trimmed regression (and benchmark returns alone before that). A day counts as a flow
    only if the residual is a statistical outlier (|z| > 4 on the median absolute deviation) and at least $25k. Returns are
    then **time-weighted**: `(balance − flow) / yesterday − 1`, i.e. the flow is assumed to land at the close.

    **Limits, so you know how much to trust the table:** flows smaller than the noise floor (roughly 1% of the balance) are
    invisible; dividends and interest are not price returns, so a big distribution can be mistaken for a deposit; stale
    `eod_values` rows (`fr_analysis.data` already re-dates each row to the session whose close it holds) and unadjusted splits create noise and the
    occasional phantom flow; internal moves between your accounts and Roth conversions net to zero in the total and are
    correctly ignored. Treat each detected flow as a lead to check against Schwab, not as a ledger.
    """)
    nb.code(r'''
    from fr_analysis import benchmark as bm

    bm_raw = bm.load_benchmarks(b)                      # data/benchmarks.csv, else a short live attempt, else None
    st = bm.build_study(b, bm_raw)                      # flow inference, TWR returns, benchmark series
    if not st.available:
        display(ui.md("> **No benchmark data.** " + bm.HOWTO))
    else:
        display(ui.md(f"Benchmarks loaded: {', '.join(st.names)} ({bm_raw.index.min():%Y-%m-%d} → {bm_raw.index.max():%Y-%m-%d}). "
                         f"Holdings-to-date alignment: *{st.info['method']}*, correlation of holdings-implied vs balance return "
                         f"{st.info['corr']:.2f} over {st.info['n']} days."))
    ''')
    md("""
    ### @N@.1 Cash-flow-adjusted returns

    Naive (balance-based) versus flow-adjusted cumulative return, with the estimated flows underneath (blue = estimated with
    holdings data, grey = estimated from benchmark returns only, less precise). The table lists every flagged day.
    """)
    nb.code(r'''
    def render_flows(window):
        lo, hi = window
        fig = bm.fig_flow_adjusted(st, lo, hi)
        style.show(fig, "bench_flow_adjusted")
        s = bm.summary_stats(st, lo, hi)
        pct = ["Naive return (balance based)", "Flow-adjusted return (TWR)", "Naive ann. vol", "TWR ann. vol"]
        display(s.to_frame("window").style.format(lambda v: f"{v:+.2%}", subset=pd.IndexSlice[pct, :])
                .format(lambda v: f"{v:,.0f}", subset=pd.IndexSlice[["Detected flow days"], :])
                .format(style.money(0, True), subset=pd.IndexSlice[["Net inferred flows $"], :]))
        ft = bm.flow_table(st)
        ft = ft[(ft.date >= f"{lo:%Y-%m-%d}") & (ft.date <= f"{hi:%Y-%m-%d}")]
        ui.table(ft, "detected_flows", formats={"est. flow $": "{:+,.0f}", "balance change $": "{:+,.0f}", "naive return": "{:+.2%}",
                                                "flow-adjusted return": "{:+.2%}", "z": "{:+.1f}"})

    ui.panel({"window": ui.DateRange(eq.index.min(), eq.index.max(), default="All")}, render_flows)
    ''')
    md("""
    ### @N@.2 Portfolio versus benchmarks

    Pick the window and which benchmarks to compare; the statistics table has one column per benchmark and *detail benchmark*
    drives the rolling and scatter charts. All figures use the **flow-adjusted** returns and excess over the T-bill rate for
    beta/alpha/Sharpe. Alpha is the annualised intercept of daily excess returns; information ratio = annualised active
    return / tracking error; capture = mean portfolio return ÷ mean benchmark return on benchmark up (down) days.
    With ~1 year of daily data a beta carries roughly ±0.15 of noise and an alpha several percentage points: read them as direction, not decimals.
    """)
    nb.code(r'''
    _bn = st.names or ["SPY"]
    _pick = [n for n in ("SPY", "QQQ", "SMH") if n in _bn] or _bn[:1]
    _fmt = {"Days": "{:,.0f}", "Beta": "{:.2f}", "Information ratio": "{:.2f}", "Portfolio Sharpe": "{:.2f}", "Benchmark Sharpe": "{:.2f}",
            "Portfolio Sortino": "{:.2f}", "Benchmark Sortino": "{:.2f}", "R²": "{:.2f}", "Correlation": "{:.2f}",
            "Up capture": "{:.2f}", "Down capture": "{:.2f}"}

    def render_rel(window, benchmarks, detail):
        if not st.available:
            print("No benchmark data (see the note above)."); return
        lo, hi = window
        benchmarks = benchmarks or _pick
        rbs, cols = {}, {}
        for n in benchmarks:
            rp, rb = st.window_returns(lo, hi, n)
            rbs[n] = rb
            cols[n] = bm.relative_stats(rp, rb, st.rf)
        if len(rp) < 20:
            print("Too few days in the selected range (need ~20)."); return
        style.show(bm.fig_relative(rp, rbs), "bench_relative")
        tbl = pd.DataFrame(cols)
        sty = tbl.style
        for row in tbl.index:
            sty = sty.format(_fmt.get(row, "{:+.1%}"), subset=pd.IndexSlice[[row], :])
        display(sty)
        d = detail if detail in st.names else benchmarks[0]
        rp, rb = st.window_returns(lo, hi, d)
        style.show(bm.fig_rolling(rp, rb, d), "bench_rolling_beta")
        style.show(bm.fig_scatter(rp, rb, d, st.rf), "bench_scatter")

    ui.panel({"window": ui.DateRange(eq.index.min(), eq.index.max(), default="All"),
              "benchmarks": ui.Multi(_bn, "Benchmarks", default=_pick, rows=6),
              "detail": ui.Choice(_bn, "Detail benchmark", default="SPY")}, render_rel)
    ''')
    md("""
    ### @N@.3 Holding betas and contribution to portfolio beta

    Each holding's beta against the chosen benchmark (daily returns from `eod_values` prices, mapped to the real market
    session) and its contribution `weight × beta`. This shows *which* positions make the portfolio a leveraged bet on the
    market. The sum is compared with the portfolio's own regression beta; they differ because of cash/rounding, because
    `eod_values` weights do not exactly tie to the balance, and because the regression uses the flow-adjusted balance.
    """)
    nb.code(r'''
    def render_hb(benchmark):
        if not st.available:
            print("No benchmark data (see the note above)."); return
        hb = bm.holding_betas(px, b.latest_weights, st.bench_px, benchmark, st.true_dates)
        rp, rb = st.window_returns(st.eq.index[0], st.eq.index[-1], benchmark)
        pb = bm.relative_stats(rp, rb, st.rf)["Beta"]
        style.show(bm.fig_holding_beta(hb, benchmark, pb), "bench_holding_beta")
        ui.table(hb, "holding_betas", formats={"weight": "{:.1%}", "beta": "{:.2f}", "contribution": "{:.2f}", "r2": "{:.2f}"}, index=True)

    ui.panel({"benchmark": ui.Choice(_bn, "Benchmark", default="SPY")}, render_hb)
    ''')
    md("""
    ### @N@.4 Counterfactual: the same money in a benchmark

    Start with the balance at the beginning of the window and apply **the same estimated flows** on the same days, but
    earning the benchmark's return instead. The ending-value gap is what your stock selection and sizing added (or cost)
    in dollars (SMH is off by default because its scale dwarfs the others). It inherits the flow-estimate errors, so a missed deposit shifts every line by about the same amount and
    the *differences between lines* remain meaningful.
    """)
    nb.code(r'''
    def render_cf(window, compare):
        if not st.available:
            print("No benchmark data (see the note above)."); return
        lo, hi = window
        names = [n for n in compare if n in st.names] or _pick[:1]
        cf = bm.counterfactual(st.eq, st.flows["flow"], st.bench_ret[names], lo, hi)
        if cf.empty:
            print("Too few days in the selected range."); return
        style.show(bm.fig_counterfactual(cf), "bench_counterfactual")
        t = bm.counterfactual_table(cf)
        display(t.style.format({"Ending value": style.money(0), "vs actual $": style.money(0, True), "vs actual %": "{:+.1%}"}))

    ui.panel({"window": ui.DateRange(eq.index.min(), eq.index.max(), default="All"),
              "compare": ui.Multi(_bn, "Put the money in", default=[n for n in ("SPY", "QQQ", "60/40") if n in _bn], rows=6)}, render_cf)
    ''')
    md("""
    ### @N@.5 Monthly attribution

    For each month: start balance → **market (price) P&L** (yesterday's holdings × price changes, from `eod_values`; before
    that, all non-flow change) → **income & unexplained** (dividends and interest, flows too small to detect, and
    estimation noise: price-based P&L cannot see distributions, so they land here) → **net flows** (the flagged days)
    → end balance. Pick a month for the waterfall.
    """)
    nb.code(r'''
    mattr = bm.monthly_attribution(st.eq, st.flows["flow"], st.implied)
    style.show(bm.fig_monthly_stack(mattr), "bench_monthly_sources")

    def render_wf(month):
        style.show(bm.fig_waterfall(mattr.loc[month], month), "bench_waterfall")

    ui.panel({"month": ui.Choice(list(mattr.index[::-1]), "Month", default=mattr.index[-2] if len(mattr) > 1 else mattr.index[-1])}, render_wf)
    ''')
