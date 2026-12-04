"""One consistent Plotly look for every chart in the notebook.

Usage::

    from fr_analysis import style
    fig = style.new_fig(rows=2, shared_x=True, titles=["Equity", "Drawdown"])   # or go.Figure()
    fig.add_scatter(x=..., y=..., name="Total", line_color=style.INK)
    style.usd_axis(fig, row=1); style.pct_axis(fig, row=2)
    style.finalize(fig, title="Equity curve", height=style.H_TWO_ROW)
    style.show(fig, "equity_curve")

Renderer: ``plotly_mimetype+notebook_connected`` (see ``RENDERER_RATIONALE``).
"""
from __future__ import annotations

import math

import plotly.graph_objects as go
import plotly.io as pio
from plotly.subplots import make_subplots

# --------------------------------------------------------------------------- renderer

RENDERER = "plotly_mimetype+notebook_connected"
RENDERER_RATIONALE = (
    "plotly_mimetype stores the figure as application/vnd.plotly.v1+json. JupyterLab 4 renders it with the "
    "labextension that ships inside the pip package (plotly>=6), so no CDN/internet and no 'trusted notebook' "
    "requirement, and it keeps working when the notebook was executed headless (nbclient) and opened later. "
    "notebook_connected adds a text/html fallback that loads plotly.js from the CDN, for Notebook 7 / classic / "
    "nbconvert HTML where the mimetype extension is absent. Frontends pick the richest mimetype they understand.")
pio.renderers.default = RENDERER

# --------------------------------------------------------------------------- palette

INK = "#1f2937"        # near-black for totals / text
MUTED = "#6b7280"
GRID = "#e5e7eb"
POS = "#15803d"        # gains
NEG = "#dc2626"        # losses
ACCENT = "#2563eb"

# 12 categorical colours (Tableau-like, readable on white, distinguishable in greyscale-ish order)
CATEGORICAL = ["#4e79a7", "#f28e2b", "#59a14f", "#e15759", "#76b7b2", "#edc948",
               "#b07aa1", "#ff9da7", "#9c755f", "#86bc86", "#bab0ac", "#8cd17d"]

# Spending groups: fixed so "Housing" is the same colour in every chart, in every run.
GROUP_COLORS = {
    "Housing": "#4e79a7", "Utilities": "#76b7b2", "Groceries": "#59a14f", "Insurance": "#8cd17d",
    "Healthcare": "#e15759", "Transportation": "#9c755f", "Dining": "#f28e2b", "Shopping": "#b07aa1",
    "Travel": "#edc948", "Entertainment": "#ff9da7", "Fees": "#bab0ac", "Other": "#a0a0a0",
}
TIER_COLORS = {"core": "#4e79a7", "discretionary": "#f28e2b"}
SIDE_COLORS = {"buy": NEG, "sell": POS}

_REGISTRY: dict[str, dict[str, str]] = {"account": {}, "symbol": {}}


def register(kind: str, names) -> None:
    """Pin colours for ``names`` (accounts, symbols). Called by ``data.load``; assignment follows the order
    given (loader passes sorted names / weight order) and is skipped for names already pinned."""
    reg = _REGISTRY.setdefault(kind, {})
    for n in names:
        if n not in reg:
            reg[n] = CATEGORICAL[len(reg) % len(CATEGORICAL)]


def color(kind: str, name: str) -> str:
    """Stable colour for an ``account`` / ``symbol`` / ``group`` / ``tier`` / ``side`` name."""
    if kind == "group":
        return GROUP_COLORS.get(name, GROUP_COLORS["Other"])
    if kind == "tier":
        return TIER_COLORS.get(name, MUTED)
    if kind == "side":
        return SIDE_COLORS.get(name, MUTED)
    if name == "Other":
        return "#bdbdbd"
    register(kind, [name])
    return _REGISTRY[kind][name]


# --------------------------------------------------------------------------- template

_FONT = "Inter, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
_template = go.layout.Template(layout=dict(
    font=dict(family=_FONT, size=13, color=INK),
    paper_bgcolor="white", plot_bgcolor="white",
    colorway=CATEGORICAL,
    title=dict(font=dict(size=18), x=0.0, xanchor="left", y=0.97, yanchor="top"),
    margin=dict(l=70, r=40, t=100, b=60),
    xaxis=dict(showgrid=False, showline=True, linecolor=GRID, ticks="outside", tickcolor=GRID,
               zeroline=False, automargin=True, title=dict(standoff=10)),
    yaxis=dict(showgrid=True, gridcolor=GRID, gridwidth=1, zeroline=True, zerolinecolor="#cbd5e1",
               zerolinewidth=1, automargin=True, title=dict(standoff=10)),
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0,
                bgcolor="rgba(0,0,0,0)", font=dict(size=12), itemsizing="constant", tracegroupgap=2),
    hoverlabel=dict(font=dict(family=_FONT, size=12), bgcolor="white", bordercolor=GRID),
    hovermode="x unified",
    bargap=0.25,
    annotationdefaults=dict(font=dict(size=12, color=INK)),
    coloraxis=dict(colorbar=dict(thickness=14, outlinewidth=0)),
))
pio.templates["fr"] = _template
pio.templates.default = "fr"

# --------------------------------------------------------------------------- sizes

W = 1100               # nominal width used for legend wrapping estimates; figures themselves autosize
H_SINGLE = 460
H_TWO_ROW = 640
H_THREE_ROW = 820
H_TALL = 560           # stacked bars with many series, wide heatmaps
H_SQUARE = 600

# --------------------------------------------------------------------------- helpers


def new_fig(rows: int = 1, cols: int = 1, shared_x: bool = False, titles=None, specs=None,
            row_heights=None, col_widths=None, vspace: float = 0.12, hspace: float = 0.08) -> go.Figure:
    """Figure (optionally with subplots). Subplot titles are moved to the left edge of their panel."""
    if rows == 1 and cols == 1 and specs is None:
        return go.Figure()
    fig = make_subplots(rows=rows, cols=cols, shared_xaxes=shared_x, subplot_titles=titles, specs=specs,
                        row_heights=row_heights, column_widths=col_widths,
                        vertical_spacing=vspace, horizontal_spacing=hspace)
    left = {round(sum(ax["domain"]) / 2, 6): ax["domain"][0] for k, ax in fig.layout.to_plotly_json().items()
            if k.startswith("xaxis") and ax.get("domain")}
    for a in fig.layout.annotations:
        a.update(xanchor="left", font=dict(size=14, color=INK))
        a.x = left.get(round(a.x, 6), a.x)
    return fig


def usd_axis(fig, axis: str = "y", **kw) -> go.Figure:
    """Dollar tick labels ($1.5M, $250k). ``kw`` selects subplot (row=, col=)."""
    # "$~s" puts the sign before the currency symbol ("−$5k"); tickprefix="$" gave "$−5k"
    getattr(fig, f"update_{axis}axes")(tickformat="$~s", **kw)
    return fig


def money(decimals: int = 0, signed: bool = False):
    """Callable for ``Styler.format`` / ``ui.table(formats=)``: ``-$2,932.79`` (sign before the ``$``, never ``$-2,932.79``).
    ``signed=True`` also shows ``+`` on non-negatives. Blank for NaN."""
    def fmt(x):
        if x is None or x != x:
            return ""
        sign = "-" if x < 0 else ("+" if signed else "")
        return f"{sign}${abs(x):,.{decimals}f}"
    return fmt


def stagger_textpositions(times, min_gap_days: float = 45, cycle=("middle left", "middle right", "bottom center")) -> list:
    """Plotly ``textposition`` per marker so labels of troughs that are close in time do not overprint.
    Markers are walked in chronological order; a run in which each is within ``min_gap_days`` of the previous one cycles
    through ``cycle``; an isolated marker gets the default ``bottom center``. Returned in the input order."""
    import pandas as pd
    ts = [pd.Timestamp(t) for t in times]
    order = sorted(range(len(ts)), key=lambda i: ts[i])
    out = ["bottom center"] * len(ts)
    run = []
    for k, i in enumerate(order + [None]):
        if i is not None and run and (ts[i] - ts[run[-1]]).days < min_gap_days:
            run.append(i)
            continue
        if len(run) > 1:
            for j, r in enumerate(run):
                out[r] = cycle[j % len(cycle)]
        run = [i] if i is not None else []
    return out


def pct_axis(fig, axis: str = "y", digits: int = 0, **kw) -> go.Figure:
    getattr(fig, f"update_{axis}axes")(tickformat=f".{digits}%", **kw)
    return fig


def usd(x: float, signed: bool = False) -> str:
    """'$1.23M' / '$250K' / '$870' formatting for text and annotations."""
    sign = ("+" if x >= 0 else "-") if signed else ("-" if x < 0 else "")
    a = abs(x)
    s = f"{a/1e6:,.2f}M" if a >= 1e6 else f"{a/1e3:,.0f}K" if a >= 1e4 else f"{a:,.0f}"
    return f"{sign}${s}"


def range_selector(fig, row: int | None = None, col: int | None = None, slider: bool = False) -> go.Figure:
    """1M/3M/6M/YTD/1Y/All buttons on a time axis (top-left of the panel)."""
    sel = dict(buttons=[dict(count=1, label="1M", step="month", stepmode="backward"),
                        dict(count=3, label="3M", step="month", stepmode="backward"),
                        dict(count=6, label="6M", step="month", stepmode="backward"),
                        dict(label="YTD", step="year", stepmode="todate"),
                        dict(count=1, label="1Y", step="year", stepmode="backward"),
                        dict(step="all", label="All")],
               x=1.0, xanchor="right", y=1.02, yanchor="bottom", bgcolor="#f3f4f6", activecolor="#dbeafe",
               font=dict(size=12))
    kw = dict(rangeselector=sel, rangeslider=dict(visible=slider, thickness=0.06))
    fig.update_xaxes(**kw, **({"row": row, "col": col} if row else {}))
    return fig


def _legend_rows(fig, width: int) -> int:
    names = [t.name for t in fig.data if t.showlegend is not False and t.name]
    if not names:
        return 0
    per_row_px = max(width - 120, 400)
    used, rows = 0, 1
    for n in names:
        w = 12 * len(n) * 0.62 + 46
        if used + w > per_row_px:
            rows, used = rows + 1, 0
        used += w
    return rows


def finalize(fig, title: str | None = None, height: int = H_SINGLE, legend: bool | None = None,
             xtitle: str | None = None, ytitle: str | None = None) -> go.Figure:
    """Apply title, height and margins. The legend stays horizontal, directly above the plot area and below
    the title; the top margin grows with the number of legend rows so nothing collides. With subplot titles
    the legend is lifted above the first panel's title."""
    n_named = sum(1 for t in fig.data if t.name)
    show_leg = (n_named > 1) if legend is None else legend
    rows = _legend_rows(fig, W) if show_leg else 0
    sub_titles = bool(fig.layout.annotations)
    top = (58 if title else 20) + (24 * rows + 10 if show_leg else 0) + (26 if sub_titles else 0)
    bottom = 60
    plot_h = max(height - top - bottom, 100)
    legend_y = 1.0 + ((26 if sub_titles else 0) + 4) / plot_h
    stacked = (fig.layout.barmode in ("stack", "relative") and any(t.type == "bar" for t in fig.data)) or \
        any(getattr(t, "stackgroup", None) for t in fig.data)
    if stacked:   # legend lists the top of the stack first, like the picture (plotly default is bottom-first)
        fig.update_layout(legend_traceorder="reversed")
    fig.update_layout(title=dict(text=title) if title else None, height=height, autosize=True,
                      showlegend=show_leg, margin=dict(t=top, l=70, r=40, b=bottom),
                      legend=dict(orientation="h", x=0, xanchor="left", y=legend_y, yanchor="bottom", yref="paper"))
    if xtitle:
        fig.update_xaxes(title_text=xtitle)
    if ytitle:
        fig.update_yaxes(title_text=ytitle)
    return fig


def show(fig: go.Figure, name: str | None = None, **config) -> None:
    """Display with a consistent config. ``name`` is stored in ``layout.meta`` (used to name exported PNGs)."""
    if name:
        fig.update_layout(meta=name)
    cfg = dict(displaylogo=False, responsive=True,
               modeBarButtonsToRemove=["lasso2d", "select2d", "autoScale2d"],
               toImageButtonOptions=dict(format="png", width=1200, scale=2, filename=name or "chart"))
    cfg.update(config)
    fig.show(config=cfg)


def rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.lstrip("#")
    return f"rgba({int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)},{alpha})"


def categorical(names, kind: str = "symbol") -> dict[str, str]:
    """{name: stable colour} for a list of names of the given kind."""
    return {n: color(kind, n) for n in names}
