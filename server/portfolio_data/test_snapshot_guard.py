"""Tests for the snapshot write guards and zero-price handling. Run from server/:

    python -m pytest portfolio_data/test_snapshot_guard.py
Uses a temp DB only -- never dashboard.db.
"""
import os
import tempfile
import threading
import unittest

import db_manager as dbm


def _row(price, shares=100.0):
    return {"market_value": price * shares, "shares": shares, "price": price}


def _good_day():
    return {"SMH": _row(300.0), "QQQM": _row(200.0), "SWVXX": _row(1.0, 50000.0),
            "CASH": _row(1.0, 5000.0)}


class _TempDB(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = (dbm._DB_PATH, dbm._local)
        dbm._DB_PATH = os.path.join(self._tmp.name, "t.db")
        dbm._local = threading.local()
        dbm._init_schema()

    def tearDown(self):
        c = getattr(dbm._local, "db", None)
        if c is not None:
            c.close()
        dbm._DB_PATH, dbm._local = self._orig
        self._tmp.cleanup()

    def _count(self, table):
        return dbm._conn().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class ZeroPriceDetection(unittest.TestCase):
    def test_cash_like_and_rights_allowed(self):
        d = {"CASH": _row(1.0), "SWVXX": _row(1.0), "ASGI.RT": _row(0.0), "SMH": _row(300.0)}
        self.assertEqual(dbm.zero_priced_symbols(d), [])

    def test_zero_and_missing_prices_flagged(self):
        d = {"SMH": _row(0.0), "QQQM": {"shares": 5.0, "price": None, "market_value": 0}}
        self.assertEqual(dbm.zero_priced_symbols(d), ["QQQM", "SMH"])

    def test_zero_shares_not_flagged(self):
        self.assertEqual(dbm.zero_priced_symbols({"SMH": _row(0.0, 0.0)}), [])

    def test_positions_helper_counts_stale(self):
        accts = [{"positions": [
            {"symbol": "SMH", "shares": 1, "current_price": 300.0, "price_stale": True},
            {"symbol": "SWVXX", "shares": 5, "current_price": 1.0, "is_money_market": True},
            {"symbol": "QQQM", "shares": 1, "current_price": 0.0},
            {"symbol": "VTI", "shares": 1, "current_price": 350.0}]}]
        self.assertEqual(dbm.zero_priced_positions(accts), ["QQQM", "SMH"])


class StaleRightsExemption(unittest.TestCase):
    def test_stale_rights_position_not_flagged(self):
        accts = [{"positions": [
            {"symbol": "ASGI.RT", "shares": 13346, "current_price": 0.0, "price_stale": True}]}]
        self.assertEqual(dbm.zero_priced_positions(accts), [])

    def test_stale_regular_position_still_flagged(self):
        accts = [{"positions": [
            {"symbol": "SMH", "shares": 1, "current_price": 300.0, "price_stale": True},
            {"symbol": "ASGI.RT", "shares": 1, "current_price": 0.0, "price_stale": True}]}]
        self.assertEqual(dbm.zero_priced_positions(accts), ["SMH"])


class EodSaveGuard(_TempDB):
    def test_good_day_written(self):
        self.assertTrue(dbm.eod_save("2026-11-10", _good_day()))
        self.assertEqual(self._count("eod_values"), 4)

    def test_zero_priced_batch_rejected(self):
        dbm.eod_save("2026-11-10", _good_day())
        bad = dict(_good_day(), SMH=_row(0.0), QQQM=_row(0.0))
        self.assertFalse(dbm.eod_save("2026-11-11", bad))
        self.assertEqual(self._count("eod_values"), 4)   # nothing written

    def test_implausible_total_drop_rejected(self):
        # 11/11 scenario: prices collapsed on the same symbols (plain drop, no zeros)
        dbm.eod_save("2026-11-10", _good_day())
        crash = {"SMH": _row(3.0), "QQQM": _row(2.0), "SWVXX": _row(1.0, 5000.0),
                 "CASH": _row(1.0, 500.0)}
        self.assertFalse(dbm.eod_save("2026-11-11", crash))
        self.assertEqual(self._count("eod_values"), 4)

    def test_split_rebase_partial_batch_for_existing_day_written(self):
        dbm.eod_save("2026-11-10", _good_day())
        dbm.eod_save("2026-11-11", _good_day())
        # only SMH re-saved (rebased price, tripled shares, same market value)
        self.assertTrue(dbm.eod_save("2026-11-11", {"SMH": {
            "market_value": 30000.0, "shares": 300.0, "price": 100.0}}))
        r = dbm._conn().execute(
            "SELECT shares, price FROM eod_values WHERE symbol='SMH' AND trade_date='2026-11-11'").fetchone()
        self.assertEqual((r["shares"], r["price"]), (300.0, 100.0))
        self.assertEqual(self._count("eod_values"), 8)

    def test_partial_batch_new_day_with_sane_prices_accepted(self):
        dbm.eod_save("2026-11-10", _good_day())
        self.assertTrue(dbm.eod_save("2026-11-11", {"SMH": _row(295.0)}))

    def test_partial_batch_with_collapsed_price_refused(self):
        dbm.eod_save("2026-11-10", _good_day())
        self.assertFalse(dbm.eod_save("2026-11-11", {"SMH": _row(20.0)}))

    def test_normal_move_accepted_and_force_overrides(self):
        dbm.eod_save("2026-11-10", _good_day())
        self.assertTrue(dbm.eod_save("2026-11-11", dict(_good_day(), SMH=_row(270.0))))
        self.assertTrue(dbm.eod_save("2026-11-12", {"SWVXX": _row(1.0, 50000.0)}, force=True))

    def test_threshold_constant(self):
        self.assertEqual(dbm.SNAPSHOT_MAX_DROP_PCT, 0.50)

    def test_last_good_prices_ignore_zeros(self):
        dbm.eod_save("2026-11-10", _good_day())
        dbm.eod_save("2026-11-11", dict(_good_day(), SMH=_row(0.0)), force=True)
        self.assertEqual(dbm.eod_last_good_prices()["SMH"], 300.0)


class BalanceSnapshotGuard(_TempDB):
    def test_big_drop_refused_normal_accepted(self):
        self.assertTrue(dbm.balance_snapshot_record("2026-11-10", "close", 5_110_757.0))
        self.assertFalse(dbm.balance_snapshot_record("2026-11-11", "close", 257_619.0))
        self.assertEqual(self._count("balance_snapshots"), 1)
        self.assertTrue(dbm.balance_snapshot_record("2026-11-11", "close", 5_250_000.0))
        self.assertEqual(self._count("balance_snapshots"), 2)

    def test_hl_update_of_same_day_not_blocked(self):
        dbm.balance_snapshot_record("2026-11-10", "close", 5_000_000.0)
        self.assertTrue(dbm.balance_snapshot_record("2026-11-11", "close", 5_100_000.0))
        self.assertTrue(dbm.balance_snapshot_record(
            "2026-11-11", "close", 5_100_000.0, session_high=5_200_000.0, session_low=5_000_000.0))

    def test_baseline_is_previous_close_not_open(self):
        dbm.balance_snapshot_record("2026-11-09", "open", 10_000_000.0)
        dbm.balance_snapshot_record("2026-11-09", "close", 5_000_000.0)
        # 3.0M is -70% vs open (refused) but -40% vs close (accepted)
        self.assertTrue(dbm.balance_snapshot_record("2026-11-10", "close", 3_000_000.0))

    def test_baseline_falls_back_to_open_when_no_close(self):
        dbm.balance_snapshot_record("2026-11-09", "open", 5_000_000.0)
        self.assertFalse(dbm.balance_snapshot_record("2026-11-10", "close", 1_000_000.0))

    def test_first_ever_snapshot_accepted(self):
        self.assertTrue(dbm.balance_snapshot_record("2026-11-10", "open", 100.0))

    def test_non_trading_day_still_refused(self):
        self.assertFalse(dbm.balance_snapshot_record("2026-11-14", "close", 5_000_000.0))


if __name__ == "__main__":
    unittest.main()
