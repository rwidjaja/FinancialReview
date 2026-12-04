import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fr_analysis import (align_to_sessions, drawdown, drawdown_episodes, glitch_mask, parse_tx_date, perf_stats,
                         spearman_ic)


def test_glitch_mask_flags_outlier_only():
    s = pd.Series([4.9e6, 4.95e6, 5.0e6, 257_619.0, 5.02e6, 5.05e6, 5.1e6, 5.08e6],
                  index=pd.date_range("2026-11-05", periods=8))
    m = glitch_mask(s)
    assert m.sum() == 1 and bool(m.iloc[3])


def test_glitch_mask_clean_series_and_short_series():
    s = pd.Series(np.linspace(100, 110, 20))
    assert not glitch_mask(s).any()
    assert not glitch_mask(pd.Series([100.0, 101.0])).any()


@pytest.mark.parametrize("raw,expected,repaired", [
    ("2/26/26", "2026-02-26", False),
    ("12/1/25", "2025-12-01", False),
    ("1/5/2026", "2026-01-05", False),
    ("2026/3/9", "2026-03-09", False),
    ("2026-03-09", "2026-03-09", False),
    ("2011/2/26", "2026-11-02", True),      # mangled: 20 + month(11) / day(2) / yy(26)
    ("2012/15/25", "2025-12-15", True),
    ("2001/3/26", "2026-01-03", True),
])
def test_parse_tx_date(raw, expected, repaired):
    ts, rep = parse_tx_date(raw)
    assert ts == pd.Timestamp(expected) and rep is repaired


def test_perf_stats_synthetic():
    r = pd.Series([0.01, -0.02, 0.03, 0.0, -0.01] * 50)
    st = perf_stats(r)
    eqc = (1 + r).cumprod()
    assert st["Total return"] == pytest.approx(eqc.iloc[-1] - 1)
    assert st["Ann. volatility"] == pytest.approx(r.std() * np.sqrt(252))
    assert st["Max drawdown"] == pytest.approx((eqc / eqc.cummax() - 1).min())
    assert st["Hit rate (up days)"] == pytest.approx(0.4)
    assert st["Best day"] == 0.03 and st["Worst day"] == -0.02
    assert st["CVaR 95% (1d)"] <= st["VaR 95% (1d)"]


def test_perf_stats_constant_growth():
    st = perf_stats(pd.Series([0.001] * 252))
    assert st["CAGR"] == pytest.approx(1.001 ** 252 - 1)
    assert st["Max drawdown"] == 0 and np.isnan(st["Calmar"])


def test_drawdown_episodes():
    eq = pd.Series([100, 110, 99, 105, 111, 100, 95], index=pd.date_range("2026-01-01", periods=7))
    ep = drawdown_episodes(drawdown(eq), top=None)
    assert len(ep) == 2
    deepest = ep.iloc[0]
    assert deepest.depth == pytest.approx(95 / 111 - 1) and pd.isna(deepest.recovered)
    assert ep.iloc[1].depth == pytest.approx(99 / 110 - 1) and ep.iloc[1].recovered == pd.Timestamp("2026-01-05")


def test_align_to_sessions_weekend_maps_to_friday():
    sessions = pd.DatetimeIndex(["2026-01-02", "2026-01-05"])   # Fri, Mon
    out = align_to_sessions(pd.DatetimeIndex(["2026-01-03", "2026-01-04", "2026-01-05", "2025-12-31"]), sessions)
    assert list(out[:3]) == [pd.Timestamp("2026-01-02")] * 2 + [pd.Timestamp("2026-01-05")] and pd.isna(out[3])


def test_spearman_ic_perfect_monotone():
    m = pd.DataFrame({"a": [1, 2, 3, 4, 5], "b": [5, 4, 3, 2, 1]})
    f = pd.DataFrame({"fwd": [10, 20, 30, 40, 50]})
    ic = spearman_ic(m, f)
    assert ic.loc["a", "fwd"] == pytest.approx(1) and ic.loc["b", "fwd"] == pytest.approx(-1)


# --------------------------------------------------------------------------- eod re-dating
from fr_analysis import redate_eod, nyse_sessions   # noqa: E402


def _eod(rows):
    return pd.DataFrame(rows, columns=["symbol", "trade_date", "updated_at", "price"]).assign(
        trade_date=lambda d: pd.to_datetime(d.trade_date))


def test_redate_eod_morning_rows_move_to_previous_session_and_duplicates_collapse():
    sess = pd.DatetimeIndex(["2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"])
    e = _eod([("SMH", "2026-11-30", "2026-11-30T22:29:16+00:00", 449.22),   # after close: 11-30 close
              ("SMH", "2026-12-01", "2026-12-01T14:31:54+00:00", 449.22),   # open run: 11-30 close again (duplicate)
              ("SMH", "2026-12-02", "2026-12-02T14:31:33+00:00", 467.13),   # open run: holds 12-01 close
              ("SMH", "2026-12-03", "2026-12-03T11:52:54+00:00", 455.42)])  # open run: holds 12-02 close
    out, st = redate_eod(e, sess)
    got = dict(zip(out.session.dt.strftime("%Y-%m-%d"), out.price))
    assert got == {"2026-11-30": 449.22, "2026-12-01": 467.13, "2026-12-02": 455.42}
    assert st["duplicates"] == 1 and st["moved"] == 3 and st["same_day"] == 1 and st["dropped_nonsession"] == 0
    kept = out[out.session == "2026-11-30"].iloc[0]
    assert str(kept.updated_at).startswith("2026-12-01")                    # latest write wins


def test_redate_eod_weekend_rows_and_cutoff_in_new_york_time():
    sess = pd.DatetimeIndex(["2026-11-19", "2026-11-20", "2026-11-23"])
    e = _eod([("A", "2026-11-21", "2026-11-21T12:13:29+00:00", 10.0),       # Saturday morning: Friday close
              ("A", "2026-11-22", "2026-11-22T23:00:00+00:00", 10.0),       # Sunday after "close": non-session, dropped
              ("B", "2026-11-23", "2026-11-23T20:30:00+00:00", 5.0),        # 15:30 ET: still before 16:00 -> previous session
              ("B", "2026-11-23", "2026-11-23T21:30:00+00:00", 6.0)])       # 16:30 ET: after the close -> same day
    out, st = redate_eod(e, sess)
    assert st["dropped_nonsession"] == 1
    assert out[out.symbol == "A"].session.tolist() == [pd.Timestamp("2026-11-20")]
    assert sorted(out[out.symbol == "B"].session.tolist()) == [pd.Timestamp("2026-11-20"), pd.Timestamp("2026-11-23")]


def test_redate_eod_valid_price_beats_later_masked_row():
    sess = pd.DatetimeIndex(["2026-11-19", "2026-11-20"])
    e = _eod([("A", "2026-11-19", "2026-11-19T22:00:00+00:00", 10.0), ("A", "2026-11-20", "2026-11-20T14:30:00+00:00", np.nan)])
    out, _ = redate_eod(e, sess)
    assert len(out) == 1 and out.price.iloc[0] == 10.0


def test_nyse_sessions_skip_thanksgiving():
    s, _ = nyse_sessions("2026-11-24", "2026-11-30")
    assert pd.Timestamp("2026-11-26") not in s and pd.Timestamp("2026-11-27") in s


def test_load_cash_and_total_income_fixes(tmp_path):
    import sqlite3
    from fr_analysis import load, Paths
    db = tmp_path / "dashboard.db"
    con = sqlite3.connect(db)
    con.executescript("""
    create table balance_snapshots(date text, label text, total_value real, accounts text);
    create table eod_values(symbol text, trade_date text, market_value real, shares real, price real, updated_at text);
    create table analytics_history(as_of text, snapshot_json text);
    create table signals_history(as_of text, kind text, symbol text, severity text);
    create table realized_trade_txns(trade_date text, symbol text, shares real, net_amount real);
    create table lots(symbol text, account text, acquired_date text, quantity real, cost_per_share real);
    """)
    days = pd.bdate_range("2026-11-02", periods=12)
    for i, d in enumerate(days):
        con.execute("insert into balance_snapshots values (?,?,?,?)", (f"{d:%Y-%m-%d}", "close", 1000.0 + i, '{"a": 1}'))
        for sym, mv, sh, px in [("XYZ", 100.0 + i, 1.0, 100.0 + i), ("CASH", 72.0 * 500, 500.0, 72.0), ("SWVXX", 300.0, 300.0, 1.0)]:
            con.execute("insert into eod_values values (?,?,?,?,?,?)", (sym, f"{d:%Y-%m-%d}", mv, sh, px, f"{d:%Y-%m-%d}T22:30:00+00:00"))
        con.execute("insert into analytics_history values (?,?)", (f"{d:%Y-%m-%d}", '{"total_income": %s}' % (0.0 if i == 3 else 5.0)))
    con.execute("insert into lots values ('XYZ','a','2026-01-01',1,50)")
    con.commit(); con.close()
    b = load(Paths(db, tmp_path / "nosim.db", tmp_path / "none.csv"))
    assert (b.px["CASH"] == 1.0).all() and (b.px["SWVXX"] == 1.0).all()
    assert (b.mv["CASH"] == 500.0).all() and (b.sh["CASH"] == 500.0).all()      # dollar value from shares, not shares x bogus price
    assert (b.sh["SWVXX"] == b.mv["SWVXX"]).all()
    assert b.an["total_income"].isna().sum() == 1 and b.an["total_income"].iloc[3] != 0
    assert any("re-dated" in n for n in b.notes)


def test_adjust_splits_backadjusts_reciprocal_jump_but_not_buys():
    from fr_analysis.data import adjust_splits
    idx = pd.bdate_range("2026-11-02", periods=5)
    px = pd.DataFrame({"S": [465.0, 450.0, 150.0, 140.0, 145.0], "B": [100.0, 100.0, 50.0, 51.0, 52.0]}, index=idx)
    sh = pd.DataFrame({"S": [3100.0, 3100.0, 9300.0, 9300.0, 9300.0], "B": [10.0, 10.0, 30.0, 30.0, 30.0]}, index=idx)   # B: bought 20 after a -50% move
    px2, sh2, notes = adjust_splits(px, sh)
    assert list(sh2["S"]) == [9300.0] * 5 and px2["S"].iloc[0] == pytest.approx(155.0)
    assert (px2["S"] * sh2["S"]).tolist() == pytest.approx((px["S"] * sh["S"]).tolist())
    assert list(sh2["B"]) == list(sh["B"]) and len(notes) == 1 and "3-for-1" in notes[0]


# ---------------------------------------------------------------- actual Roth conversions (schwab_transactions)
def _conv_db(rows):
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.execute("create table schwab_transactions (account_type text, tx_date text, tx_type text, symbol text, description text, "
                "shares real, price real, value real, tx_id text, raw_json text, fetched_at text)")
    con.executemany("insert into schwab_transactions values (?,?,?,?,?,?,?,?,?,?,?)", rows)
    return con


def _jrow(acct, date, sym, sh, val, frm="rollover_ira", to="roth_ira", typ="JOURNALED_SHARES"):
    import json
    return (acct, date, typ, sym, "Journaled Shares " + sym, sh, val / sh if sh else None, val, "",
            json.dumps({"from_account": frm, "to_account": to}), "")


def test_conversions_counted_once_from_duplicate_pair():
    from fr_analysis import data as D
    rows = []
    for sh, val in ((176.0, 66899.36), (130.0, 49298.38)):
        rows += [_jrow("rollover_ira", "2026-03-09", "SMH", sh, val), _jrow("roth_ira", "2026-03-09", "SMH", sh, val)]
    rows.append(("roth_ira", "2026-03-10", "DIVIDEND", "SMH", "div", 0, None, 50.0, "", "{}", ""))            # not a journal
    rows.append(_jrow("brokerage", "2026-04-01", "AAPL", 1.0, 100.0, frm="brokerage", to="roth_ira"))          # not from the rollover IRA
    notes = []
    c = D._load_conversions(_conv_db(rows), notes)
    assert len(c) == 2 and c["value"].sum() == pytest.approx(116_197.74) and set(c["symbol"]) == {"SMH"}
    by = D.conversions_by_year(c)
    assert by.loc[2026] == pytest.approx(116_197.74) and list(by.index) == [2026]


def test_conversions_identical_journals_same_day_stay_two_and_one_sided_rows_count():
    from fr_analysis import data as D
    rows = [_jrow("rollover_ira", "2026-03-09", "SMH", 10.0, 1000.0), _jrow("rollover_ira", "2026-03-09", "SMH", 10.0, 1000.0),
            _jrow("roth_ira", "2026-03-09", "SMH", 10.0, 1000.0), _jrow("roth_ira", "2026-03-09", "SMH", 10.0, 1000.0),
            _jrow("roth_ira", "2027-01-05", "VTI", 5.0, 500.0)]                       # only the Roth side was captured
    c = D._load_conversions(_conv_db(rows), [])
    assert len(c) == 3 and D.conversions_by_year(c).to_dict() == {2026: 2000.0, 2027: 500.0}


def test_conversions_robust_to_missing_or_empty_table():
    import sqlite3
    from fr_analysis import data as D
    notes = []
    c = D._load_conversions(sqlite3.connect(":memory:"), notes)
    assert c.empty and list(c.columns) == D.CONV_COLS and notes
    assert D._load_conversions(_conv_db([]), []).empty
    assert len(D.conversions_by_year(c)) == 0 and len(D.conversions_by_year(None)) == 0


def test_conversion_years_unknown_before_table_start():
    from fr_analysis import data as D
    by = pd.Series({2026: 116_197.74})
    out = D.conversion_years(by, pd.Timestamp("2026-03-09"), [2025, 2026, 2027])
    assert out == [(2025, None), (2026, pytest.approx(116_197.74)), (2027, 0.0)]       # 2025 unknown, not $0; 2027 known-empty
    assert D.conversion_years(pd.Series(dtype=float), None, [2025]) == [(2025, None)]
    import sqlite3
    con = sqlite3.connect(":memory:")
    assert D._load_schwab_first(con) is None                                              # table absent
    assert D._load_schwab_first(_conv_db([_jrow("rollover_ira", "2026-03-09", "SMH", 1.0, 1.0)])) == pd.Timestamp("2026-03-09")
