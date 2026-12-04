"""Tests for transactions.csv date parsing. Run: python -m pytest server/test_spending_dates.py"""
import csv
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from spending_analytics import _parse_date  # noqa: E402

CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "transactions.csv")


@pytest.mark.parametrize("s,expected", [
    ("2026-11-30", date(2026, 11, 30)),
    ("2026/11/30", date(2026, 11, 30)),
    ("2026/1/5", date(2026, 1, 5)),
    ("11/16/26", date(2026, 11, 16)),
    ("1/2/25", date(2025, 1, 2)),
    ("01/02/25", date(2025, 1, 2)),
    ("11/16/2026", date(2026, 11, 16)),
    (" 11/16/26 ", date(2026, 11, 16)),
    # mangled 20MM/D/YY
    ("2011/2/26", date(2026, 11, 2)),
    ("2010/12/26", date(2026, 10, 12)),
    ("2008/12/26", date(2026, 8, 12)),
    ("2012/12/25", date(2025, 12, 12)),
    ("2001/1/25", date(2025, 1, 1)),
    # boundaries of the rule: 2000 and 2013+ are real Y/m/d
    ("2013/01/05", date(2013, 1, 5)),
    ("2000/01/05", date(2000, 1, 5)),
])
def test_valid(s, expected):
    assert _parse_date(s) == expected


@pytest.mark.parametrize("s", [
    "", "   ", None, "abc", "13/01/26", "2/30/26", "2026/13/01", "2026-02-30",
    "2011/31/26",      # mangled Nov 31
    "11/16", "1/2/3/4", "11-16-26", "2011/2/2026", "11/16/226",
])
def test_invalid_returns_none(s):
    assert _parse_date(s) is None


def test_real_csv_dates():
    if not os.path.exists(CSV):
        pytest.skip("transactions.csv missing")
    with open(CSV, newline="", encoding="utf-8-sig") as f:
        dates = [_parse_date(r.get("Date") or "") for r in csv.DictReader(f)]
    assert dates
    assert all(d is not None for d in dates), f"{dates.count(None)} unparsed"
    assert max(dates) <= date.today()
    assert min(dates) >= date(2020, 1, 1)


TODAY = date(2026, 12, 4)


@pytest.mark.parametrize("s,expected", [
    ("2026/12/11", date(2026, 12, 11)),   # today + 7 allowed
    ("12/11/26", date(2026, 12, 11)),
    ("2000/01/05", date(2000, 1, 5)),
    ("1/1/00", date(2000, 1, 1)),         # lower bound inclusive
])
def test_bounds_accepted(s, expected):
    assert _parse_date(s, today=TODAY) == expected


@pytest.mark.parametrize("s", [
    "2026/12/12",     # today + 8
    "2012/12/31",     # mangled -> 2031-12-12
    "2012/3/99",      # mangled -> 2099-12-03
    "12/31/99",       # 2099
    "1999/12/31",     # before 2000-01-01
    "1999-12-31",
])
def test_bounds_rejected(s):
    assert _parse_date(s, today=TODAY) is None
