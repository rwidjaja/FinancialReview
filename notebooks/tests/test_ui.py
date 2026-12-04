import os
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FR_STATIC"] = "1"
from fr_analysis import ui, style


def test_date_range_presets():
    dr = ui.DateRange("2025-01-01", "2026-06-30", default="3M")
    lo, hi = dr.value
    assert lo == pd.Timestamp("2026-03-30") and hi.normalize() == pd.Timestamp("2026-06-30")
    assert ui.DateRange("2025-01-01", "2026-06-30", default="YTD").value[0] == pd.Timestamp("2026-01-01")
    assert ui.DateRange("2026-05-01", "2026-06-30", default="1Y").value[0] == pd.Timestamp("2026-05-01")   # clamped


def test_panel_static_renders_defaults_once():
    calls = []
    ui.panel({"m": ui.Multi(["a", "b", "c"], "x", default=["a", "c"]), "d": ui.Choice(["p", "q"], "d")},
             lambda m, d: calls.append((m, d)))
    assert calls == [(["a", "c"], "p")]


def test_choice_value_setter_and_validation():
    c = ui.Choice(["p", "q", "r"], "d")
    fired = []
    c.observe(lambda: fired.append(c.value))
    c.value = "q"
    assert c.value == "q" and fired == ["q"]
    c.value = "q"                                   # no change: no extra render
    assert fired == ["q"]
    import pytest
    with pytest.raises(ValueError):
        c.value = "nope"


def test_checkbox_and_slider_static_values():
    assert ui.checkbox("x", True).value is True and ui.checkbox("y", 0).value is False
    assert ui.slider("s", 0, 10, 5).value == 5


def test_slider_warns_and_clamps_out_of_range_default():
    import pytest
    with pytest.warns(UserWarning, match="outside"):
        s = ui.slider("Horizon", 80, 100, 120, step=1)
    assert s.value == 100
    with pytest.warns(UserWarning):
        assert ui.slider("Low", 10, 20, 3).value == 10


def test_tabbed_panel_static_renders_defaults_once_and_set_by_name():
    calls = []
    tabs = {"A": {"a": ui.checkbox("a", True), "c": ui.Choice(["p", "q"], "c")}, "B": {"n": ui.slider("n", 0, 9, 4)}}
    h = ui.tabbed_panel(tabs, lambda a, c, n: calls.append((a, c, n)))
    assert calls == [(True, "p", 4)] and list(h.controls) == ["a", "c", "n"]
    h.set(c="q")
    assert h.controls["c"].value == "q"
    h.refresh()
    assert calls[-1] == (True, "q", 4)


def test_tabbed_panel_rejects_duplicate_control_names():
    import pytest
    with pytest.raises(ValueError):
        ui.tabbed_panel({"A": {"x": ui.checkbox("x", 1)}, "B": {"x": ui.checkbox("x", 1)}}, lambda **k: None)


# --------------------------------------------------------------------------- MathJax-safe text / money formatting
def test_escape_md_escapes_dollars_but_not_code_and_is_idempotent():
    s = "range $11.22M-$89.75M and `cost $5 and $6` ok"
    e = ui.escape_md(s)
    assert e == r"range \$11.22M-\$89.75M and `cost $5 and $6` ok"
    assert ui.escape_md(e) == e                       # no double escaping
    assert ui.escape_md("```\n$a $b\n```\n$c") == "```\n$a $b\n```\n\\$c"


def test_escape_html_and_protect_html():
    e = ui.escape_html("<b>$1</b> to $2")
    assert "$" not in e and e == "<b>&#36;1</b> to &#36;2"
    assert ui.escape_html(e) == e                     # idempotent
    p = ui.protect_html("a $1 b $2")
    assert "$" not in p and "tex2jax_ignore" in p


def test_md_and_html_wrappers():
    assert r"\$1 and \$2" in ui.md("$1 and $2").data
    assert "$" not in ui.html("<i>$1 and $2</i>").data
    assert "$" not in ui.whtml("$1 and $2").value


def test_styler_and_dataframe_html_are_protected():
    df = pd.DataFrame({"a": [1.0, -2.0]})
    out = df.style.format(style.money(2))._repr_html_()
    assert "$" not in out and "-&#36;2.00" in out and "tex2jax_ignore" in out
    assert "$" not in pd.DataFrame({"a": ["$1", "$2"]})._repr_html_()


def test_money_negative_sign_before_dollar():
    from fr_analysis import style
    assert style.money(2)(-2932.79) == "-$2,932.79"
    assert style.money(0)(1234.5) == "$1,234" or style.money(0)(1234.5) == "$1,235"
    assert style.money(0, True)(-5) == "-$5" and style.money(0, True)(5) == "+$5"
    assert style.money(2)(float("nan")) == ""
    assert style.usd(-2932.79, signed=True) == "-$2,933" and style.usd(-5e6) == "-$5.00M"


def test_stagger_textpositions():
    from fr_analysis import style
    t = ["2026-06-04", "2026-06-08", "2025-01-10"]
    pos = style.stagger_textpositions(t, min_gap_days=45)
    assert pos[2] == "bottom center"                  # isolated
    assert {pos[0], pos[1]} == {"middle left", "middle right"} and pos[0] == "middle left"
    assert style.stagger_textpositions([]) == []


def test_mathjax3_ignore_class_used():
    """JupyterLab 4 ships MathJax 3, which only skips `mathjax_ignore` (verified in the browser)."""
    from fr_analysis import ui
    assert "mathjax_ignore" in ui.protect_html("$1 to $2")
    m = ui.md("**x** $1 to $2")
    assert 'class="mathjax_ignore' in m.data and "\n\n**x**" in m.data
