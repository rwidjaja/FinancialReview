"""Interactive building blocks (ipywidgets) that degrade to static output when executed headless.

Core pattern -- controls -> callback -> re-render::

    from fr_analysis import ui, style

    dr   = ui.DateRange(eq.index.min(), eq.index.max(), default="1Y")      # presets + start/end pickers
    accs = ui.Multi(list(acct.columns), "Accounts")                         # multi-select with All / None
    thr  = ui.slider("Withdrawal %", 2, 8, 4, step=0.25, fmt=".2f")         # any ipywidgets widget works too

    def render(range, accounts, thr):                  # kwargs named after the controls dict keys
        lo, hi = range                                 # DateRange.value -> (Timestamp, Timestamp)
        fig = ...                                      # build figures exactly as in static code
        style.show(fig, "my_chart")                    # display inside render; do not return
        ui.table(df, "name")                           # searchable/sortable/CSV table (also static-safe)

    ui.panel({"range": dr, "accounts": accs, "thr": thr}, render)

Tabs (many controls): ``ui.tabbed_panel({"Tab A": {"x": slider, ...}, "Tab B": {...}}, render)`` -- same contract, controls grouped in
an ipywidgets Tab; returns a handle with ``.controls``, ``.refresh()`` and ``.set(name=value, ...)``. ``ui.checkbox(label, value)`` and
``Choice.value = ...`` (a public setter that fires the re-render) cover the remaining control types.

Interactive: shows a control bar above an ``Output`` that is cleared and re-rendered on every change.
Static (``FR_STATIC=1`` in the environment, or ipywidgets missing): calls ``render`` once with the controls'
default values and displays the results as ordinary cell output, so a notebook executed with nbclient still
contains the charts (and ``export_figures`` can turn them into PNGs). Controls need ``.widget``/``.value``/
``.observe(fn)`` -- the classes here provide that and plain ipywidgets are wrapped automatically.
"""
from __future__ import annotations

import base64
import os
import warnings

import pandas as pd
from IPython.display import HTML, display

try:
    import ipywidgets as W
except Exception:                      # pragma: no cover - ipywidgets missing => static only
    W = None


def is_static() -> bool:
    """True when we should render the default state only (headless run / no ipywidgets)."""
    return W is None or os.environ.get("FR_STATIC", "") not in ("", "0")


# --------------------------------------------------------------------------- controls

class _Control:
    """Minimal protocol used by ``panel``: ``.widget`` (displayable), ``.value``, ``.observe(fn)``."""
    widget = None
    value = None

    def observe(self, fn):
        self._cbs.append(fn)

    def _fire(self):
        for f in self._cbs:
            f()


class DateRange(_Control):
    """Preset buttons (1M/3M/6M/YTD/1Y/All) plus start/end date pickers. ``.value`` = (Timestamp, Timestamp)."""
    PRESETS = ["1M", "3M", "6M", "YTD", "1Y", "All"]

    def __init__(self, lo, hi, default: str = "All"):
        self._cbs, self.lo, self.hi, self._busy = [], pd.Timestamp(lo).normalize(), pd.Timestamp(hi).normalize(), False
        self._start, self._end = self.lo, self.hi
        if W is not None:
            self._btn = W.ToggleButtons(options=self.PRESETS, value=None, style={"button_width": "46px"},
                                        layout=W.Layout(width="auto"))
            self._d0 = W.DatePicker(value=self.lo.date(), description="From", layout=W.Layout(width="190px"),
                                    style={"description_width": "40px"})
            self._d1 = W.DatePicker(value=self.hi.date(), description="To", layout=W.Layout(width="190px"),
                                    style={"description_width": "25px"})
            self.widget = W.HBox([self._btn, self._d0, self._d1], layout=W.Layout(align_items="center", flex_flow="row wrap"))
            self._btn.observe(lambda c: self._preset(c["new"]) if c["new"] else None, names="value")
            self._d0.observe(self._picked, names="value")
            self._d1.observe(self._picked, names="value")
        self._preset(default, fire=False)

    def _bounds(self, p: str):
        hi = self.hi
        lo = {"1M": hi - pd.DateOffset(months=1), "3M": hi - pd.DateOffset(months=3), "6M": hi - pd.DateOffset(months=6),
              "1Y": hi - pd.DateOffset(years=1), "YTD": pd.Timestamp(hi.year, 1, 1), "All": self.lo}.get(p, self.lo)
        return max(lo, self.lo), hi

    def _preset(self, p, fire=True):
        self._start, self._end = self._bounds(p)
        if W is not None:
            self._busy = True
            self._d0.value, self._d1.value = self._start.date(), self._end.date()
            self._btn.value = p
            self._busy = False
        if fire:
            self._fire()

    def _picked(self, _):
        if self._busy or self._d0.value is None or self._d1.value is None:
            return
        self._busy = True
        self._btn.value = None
        self._busy = False
        self._start, self._end = pd.Timestamp(self._d0.value), pd.Timestamp(self._d1.value)
        self._fire()

    @property
    def value(self):
        return self._start, self._end + pd.Timedelta(hours=23, minutes=59)


class Multi(_Control):
    """Multi-select with All / None buttons. ``.value`` = list of selected options (in option order)."""

    def __init__(self, options, label: str = "", default=None, rows: int = 8):
        self._cbs, self.options = [], list(options)
        self._default = self.options if default is None else [o for o in self.options if o in set(default)]
        self._val = list(self._default)
        if W is not None:
            self._sel = W.SelectMultiple(options=self.options, value=tuple(self._default), rows=min(rows, max(3, len(self.options))),
                                         layout=W.Layout(width="220px"))
            all_b, none_b = W.Button(description="All", layout=W.Layout(width="60px")), W.Button(description="None", layout=W.Layout(width="60px"))
            all_b.on_click(lambda _: setattr(self._sel, "value", tuple(self.options)))
            none_b.on_click(lambda _: setattr(self._sel, "value", ()))
            self._sel.observe(self._changed, names="value")
            self.widget = W.VBox([whtml(f"<b>{label}</b>"), self._sel, W.HBox([all_b, none_b])])

    def _changed(self, _):
        self._val = [o for o in self.options if o in set(self._sel.value)]
        self._fire()

    @property
    def value(self):
        return list(self._val)


class Choice(_Control):
    """Single-select dropdown. ``.value`` = selected option; assigning ``.value = option`` selects it (and re-renders panels)."""

    def __init__(self, options, label: str = "", default=None):
        self._cbs, self.options = [], list(options)
        self._val = default if default in self.options else self.options[0]
        if W is not None:
            self._dd = W.Dropdown(options=self.options, value=self._val, description=label, style={"description_width": "initial"},
                                  layout=W.Layout(width="auto", min_width="240px"))
            self._dd.observe(self._changed, names="value")
            self.widget = self._dd

    def _changed(self, c):
        self._val = c["new"]
        self._fire()

    @property
    def value(self):
        return self._val

    @value.setter
    def value(self, v):
        if v not in self.options:
            raise ValueError(f"{v!r} is not one of the options {self.options}")
        if W is not None:
            self._dd.value = v               # fires _changed (and so the panel refresh) when the value actually changes
        elif v != self._val:
            self._val = v
            self._fire()


def slider(label: str, lo, hi, value, step=1, fmt: str = "", continuous: bool = False):
    """Float/int slider with a wide label. Release-to-update by default (cheap re-render).
    A ``value`` outside ``[lo, hi]`` is clamped to the range with a ``UserWarning`` (ipywidgets would clamp silently)."""
    if not lo <= value <= hi:
        clamped = min(max(value, lo), hi)
        warnings.warn(f"slider {label!r}: default {value} is outside [{lo}, {hi}]; using {clamped}", UserWarning, stacklevel=2)
        value = clamped
    if W is None:
        return _Static(value)
    cls = W.IntSlider if isinstance(step, int) and isinstance(value, int) else W.FloatSlider
    kw = {"readout_format": fmt} if fmt else {}
    return cls(value=value, min=lo, max=hi, step=step, description=label, continuous_update=continuous,
               style={"description_width": "150px"}, layout=W.Layout(width="480px"), **kw)


def checkbox(label: str, value: bool = False):
    """Checkbox with a wide label; a plain value holder (``.value``) when ipywidgets is missing."""
    if W is None:
        return _Static(bool(value))
    return W.Checkbox(value=bool(value), description=label, indent=False, layout=W.Layout(width="480px"))


class _Static:
    def __init__(self, value):
        self.value = value


# --------------------------------------------------------------------------- MathJax-safe text output
# JupyterLab runs MathJax over Markdown/HTML outputs and ipywidgets HTML/Label values, so any text holding two `$`
# ("$11M-$89M") is typeset as math. Route every data-bearing Markdown/HTML emitter through these helpers.
import html as _html_mod
import re as _re

# MathJax 3 (JupyterLab 4) skips `mathjax_ignore`; `tex2jax_ignore` is the MathJax 2 name (classic Notebook / nbconvert).
# Verified in the real JupyterLab 4 on ubuntu-server: `tex2jax_ignore` alone is NOT honoured there.
_MATH_OFF = "<div class='mathjax_ignore tex2jax_ignore'>{}</div>"
_MD_MATH_OFF = '<div class="mathjax_ignore tex2jax_ignore">\n\n{}\n\n</div>'   # blank lines: Markdown inside is still parsed
_CODE_SPAN = _re.compile(r"(```.*?```|`[^`\n]*`)", _re.S)   # code is never typeset, and `\$` would show a backslash there


def escape_md(text: str) -> str:
    """Markdown: ``$`` -> ``\\$`` outside code spans/fences. Idempotent (an already escaped ``\\$`` is left alone)."""
    parts = _CODE_SPAN.split(str(text))
    return "".join(p if i % 2 else _re.sub(r"(?<!\\)\$", r"\\$", p) for i, p in enumerate(parts))


def escape_html(text: str) -> str:
    """HTML: ``$`` -> ``&#36;`` (entity, so the markup keeps no literal dollar). Idempotent. Does not escape ``<``/``&``."""
    return str(text).replace("$", "&#36;")


def protect_html(text: str) -> str:
    """``escape_html`` plus a ``mathjax_ignore`` wrapper: the entity decodes back to ``$`` in the DOM, where MathJax scans,
    so the wrapper class is what actually stops typesetting; the entity keeps the stored output free of ``$`` pairs."""
    return _MATH_OFF.format(escape_html(text))


def md(text: str):
    """``IPython.display.Markdown`` that never triggers MathJax."""
    from IPython.display import Markdown
    # `\$` alone is not enough in JupyterLab: marked turns it back into `$` before MathJax scans the DOM.
    return Markdown(_MD_MATH_OFF.format(escape_md(text)))


def html(text: str):
    """``IPython.display.HTML`` that never triggers MathJax."""
    return HTML(protect_html(text))


def whtml(text: str = "", **kw):
    """``ipywidgets.HTML`` with a MathJax-safe value. Assign later values through ``protect_html``."""
    return W.HTML(value=protect_html(text) if text else "", **kw)


def _protect_repr_html(cls) -> None:
    """Wrap ``cls._repr_html_`` (DataFrame / Styler tables, shown in notebooks as HTML) so '$' cells are never typeset."""
    orig = cls._repr_html_
    if getattr(orig, "_fr_protected", False):
        return

    def _repr_html_(self, *a, **k):
        out = orig(self, *a, **k)
        return protect_html(out) if isinstance(out, str) else out
    _repr_html_._fr_protected = True
    cls._repr_html_ = _repr_html_


def protect_tables() -> None:
    from pandas import DataFrame
    from pandas.io.formats.style import Styler
    _protect_repr_html(DataFrame)
    _protect_repr_html(Styler)


protect_tables()


# --------------------------------------------------------------------------- panel

def _widget(c):
    return c.widget if isinstance(c, _Control) else c


def _wire(controls, refresh) -> None:
    for c in controls:
        if isinstance(c, _Control):
            c.observe(refresh)
        elif hasattr(c, "observe"):
            c.observe(refresh, names="value")


def _safe_render(render, values, on_error=None) -> None:
    try:
        render(**values())
    except Exception as e:                       # show the error in the panel, keep the controls alive
        import traceback
        if on_error:
            on_error(e)
        print("".join(traceback.format_exception_only(type(e), e)))
        traceback.print_exc()


def panel(controls: dict, render, layout: str = "row") -> None:
    """Wire ``controls`` (name -> control/ipywidget) to ``render(**values)``.

    ``render`` displays its own output (style.show / display / print). Interactive: control bar + Output that is
    re-rendered on change. Static: one render with the defaults, as plain cell output."""
    values = lambda: {k: c.value for k, c in controls.items()}
    if is_static():
        render(**values())
        return
    out = W.Output(layout=W.Layout(width="100%"))

    def refresh(*_):
        with out:
            from IPython.display import clear_output
            clear_output(wait=True)
            _safe_render(render, values)

    _wire(controls.values(), refresh)
    boxes = [_widget(c) for c in controls.values()]
    bar = W.HBox(boxes, layout=W.Layout(flex_flow="row wrap", align_items="flex-start", gap="12px 24px")) if layout == "row" \
        else W.VBox(boxes)
    display(W.VBox([bar, out]))
    refresh()


class PanelHandle:
    """Returned by ``tabbed_panel``: ``controls`` (flat name -> control), ``refresh()`` (re-render now), ``set(**values)``."""

    def __init__(self, controls: dict, render, refresh=None):
        self.controls, self._render, self._refresh = controls, render, refresh

    def values(self) -> dict:
        return {k: c.value for k, c in self.controls.items()}

    def refresh(self, *_):
        if self._refresh:
            self._refresh()
        else:
            self._render(**self.values())

    def set(self, **kw) -> None:
        """Assign control values by name (each assignment re-renders when interactive)."""
        for k, v in kw.items():
            self.controls[k].value = v


def tabbed_panel(tabs: dict, render, on_error=None, busy_text: str = "computing...") -> PanelHandle:
    """Like ``panel`` but the controls are grouped in tabs: ``tabs = {"Tab title": {"name": control, ...}, ...}``.

    Control names must be unique across tabs and become the keyword arguments of ``render``. Interactive: an ipywidgets
    ``Tab`` of control stacks, a small "computing..." badge and an Output that is cleared and re-rendered on every change
    (exceptions are printed in the panel and passed to ``on_error(exc)``). Static: one render with the default values.
    Returns a ``PanelHandle``."""
    flat = {}
    for title, group in tabs.items():
        for k, c in group.items():
            if k in flat:
                raise ValueError(f"control name {k!r} appears in more than one tab (tab {title!r})")
            flat[k] = c
    handle = PanelHandle(flat, render)
    if is_static():
        render(**handle.values())
        return handle
    out = W.Output(layout=W.Layout(width="100%"))
    badge = W.HTML()

    def refresh(*_):
        badge.value = protect_html(f"<i style='color:#b45309'>{busy_text}</i>")
        with out:
            from IPython.display import clear_output
            clear_output(wait=True)
            _safe_render(render, handle.values, on_error)
        badge.value = ""

    handle._refresh = refresh
    _wire(flat.values(), refresh)
    tab = W.Tab(children=[W.VBox([_widget(c) for c in group.values()], layout=W.Layout(gap="2px")) for group in tabs.values()])
    for i, title in enumerate(tabs):
        tab.set_title(i, title)
    display(W.VBox([tab, badge, out]))
    refresh()
    return handle


# --------------------------------------------------------------------------- table

def table(df: pd.DataFrame, name: str = "table", formats: dict | None = None, max_rows: int = 15,
          index: bool = False, search: bool = True) -> None:
    """Searchable / sortable table with a CSV download link. Static mode: the first ``max_rows`` rows."""
    formats = formats or {}
    base = df if index else df.reset_index(drop=True)

    def styled(d):
        return d.style.format(formats, na_rep="") if formats else d.style

    if is_static():
        display(styled(base.head(max_rows)))
        return
    txt = W.Text(placeholder="search any column", description="Filter", layout=W.Layout(width="260px"),
                 style={"description_width": "40px"}, continuous_update=True)
    sort = W.Dropdown(options=["(none)"] + [str(c) for c in base.columns], value="(none)", description="Sort",
                      layout=W.Layout(width="220px"), style={"description_width": "35px"})
    desc = W.ToggleButtons(options=[("↓", True), ("↑", False)], value=True, style={"button_width": "32px"})
    rows = W.Dropdown(options=[("15 rows", 15), ("50 rows", 50), ("200 rows", 200), ("all", 10**9)],
                      value=max_rows if max_rows in (15, 50, 200) else 15, layout=W.Layout(width="110px"))
    info, dl, out = W.HTML(), W.HTML(), W.Output()

    def refresh(*_):
        d = base
        if txt.value:
            hay = d.astype(str).agg(" ".join, axis=1).str.lower()
            d = d[hay.str.contains(txt.value.lower(), regex=False)]
        if sort.value != "(none)":
            d = d.sort_values(sort.value, ascending=not desc.value, kind="stable")
        b64 = base64.b64encode(d.to_csv(index=index).encode()).decode()
        dl.value = f'<a download="{name}.csv" href="data:text/csv;base64,{b64}">⬇ Download CSV ({len(d)} rows)</a>'
        info.value = protect_html(f"<span style='color:#6b7280'>{min(len(d), rows.value)} of {len(d)} matching / {len(base)} rows</span>")
        with out:
            from IPython.display import clear_output
            clear_output(wait=True)
            display(styled(d.head(rows.value)))

    for w in (txt, sort, desc, rows):
        w.observe(refresh, names="value")
    bar = W.HBox([txt if search else W.HTML(""), sort, desc, rows, dl, info],
                 layout=W.Layout(flex_flow="row wrap", align_items="center", gap="8px 14px"))
    display(W.VBox([bar, out]))
    refresh()
