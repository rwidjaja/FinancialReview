"""Unit tests for the drawdown_breach detector (closes-only peak, glitch-proof).

    cd server && python -m pytest signals/tests/test_drawdown_breach.py
Uses a stub for db_manager -- never the real DB.
"""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from signals.drawdown_breach import detect, _recent_peak


def _stub_dbm(closes, extra=()):
    rows = [{"label": "close", "total_value": v} for v in closes]
    rows += [{"label": l, "total_value": v} for l, v in extra]
    m = types.ModuleType("db_manager")
    m.balance_snapshots_get = lambda days=30: rows
    return m


def _run(current, closes, extra=()):
    payload = {"timestamp": "2026-12-04T00:00:00", "summary": {"total_value": current}}
    with mock.patch.dict(sys.modules, {"db_manager": _stub_dbm(closes, extra)}):
        return detect(payload)


GOOD = [5.0e6, 5.2e6, 6.2e6, 6.0e6, 5.8e6, 5.5e6]


class DrawdownBreach(unittest.TestCase):
    def test_peak_is_highest_close(self):
        out = _run(5.0e6, GOOD)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["details"]["peak_value"], 6.2e6)
        self.assertEqual(out[0]["severity"], "crit")

    def test_glitched_zero_close_ignored(self):
        out = _run(5.0e6, GOOD + [257619.0])
        self.assertEqual(out[0]["details"]["peak_value"], 6.2e6)

    def test_spike_close_ignored(self):
        out = _run(5.0e6, GOOD + [9.9e6])
        self.assertEqual(out[0]["details"]["peak_value"], 6.2e6)

    def test_non_close_rows_never_used_for_peak(self):
        out = _run(5.0e6, GOOD, extra=[("open", 7.3e6)])
        self.assertEqual(out[0]["details"]["peak_value"], 6.2e6)

    def test_no_history_emits_nothing(self):
        self.assertEqual(_run(5.0e6, [5.5e6, 5.6e6]), [])

    def test_broken_live_total_not_reported_as_crash(self):
        self.assertEqual(_run(257619.0, GOOD), [])

    def test_small_drawdown_quiet(self):
        self.assertEqual(_run(6.1e6, GOOD), [])

    def test_recent_peak_helper(self):
        self.assertIsNone(_recent_peak([1.0, 2.0]))


if __name__ == "__main__":
    unittest.main()
