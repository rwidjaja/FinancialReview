"""Unit tests for push_notify / db_manager push_* helpers. Never touches the real DB.

    cd server && python -m unittest test_push_notify -v

DASHBOARD_DB_PATH / PUSH_VAPID_PATH are pointed at a temp dir BEFORE db_manager
is imported, and pywebpush.webpush is mocked so nothing leaves the machine.
"""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from unittest import mock

_TMP = tempfile.TemporaryDirectory()
os.environ["DASHBOARD_DB_PATH"] = os.path.join(_TMP.name, "push_test.db")
os.environ["PUSH_VAPID_PATH"] = os.path.join(_TMP.name, "vapid_keys.json")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import db_manager as dbm  # noqa: E402
import push_notify as pn  # noqa: E402
from pywebpush import WebPushException  # noqa: E402

assert dbm._DB_PATH.startswith(_TMP.name), "test must not open the real dashboard.db"

DAY = datetime(2026, 12, 7, 11, 0)        # a Monday, outside quiet hours
NIGHT = datetime(2026, 12, 7, 23, 30)     # inside default quiet hours


def _sub(n=1):
    return (f"https://fcm.googleapis.com/fcm/send/test-{n}", f"p256dh-{n}", f"auth-{n}")


class _Resp:
    def __init__(self, code):
        self.status_code = code
        self.text = ""
        self.headers = {}


def _ok(*a, **k):
    return _Resp(201)


class PushTestBase(unittest.TestCase):
    def setUp(self):
        c = dbm._conn()
        for t in ("push_subscriptions", "push_sent", "push_state"):
            c.execute(f"DELETE FROM {t}")
        c.commit()


class SubscriptionStorage(PushTestBase):
    def test_upsert_update_delete(self):
        ep, p, a = _sub(1)
        dbm.push_sub_upsert(ep, p, a, "UA-1")
        dbm.push_sub_upsert(ep, "p-new", "a-new", "UA-2")   # same endpoint → update
        subs = dbm.push_subs_get_all()
        self.assertEqual(len(subs), 1)
        self.assertEqual((subs[0]["p256dh"], subs[0]["auth"], subs[0]["user_agent"]),
                         ("p-new", "a-new", "UA-2"))
        dbm.push_sub_upsert(*_sub(2))
        self.assertEqual(len(dbm.push_subs_get_all()), 2)
        self.assertTrue(dbm.push_sub_delete(ep))
        self.assertFalse(dbm.push_sub_delete(ep))
        self.assertEqual([s["endpoint"] for s in dbm.push_subs_get_all()], [_sub(2)[0]])


class QuietHours(unittest.TestCase):
    def test_wraps_midnight(self):
        p = dict(pn.DEFAULT_PREFS)        # 22:00–07:00
        at = lambda h, m=0: datetime(2026, 12, 7, h, m)
        self.assertTrue(pn.in_quiet_hours(at(22), p))
        self.assertTrue(pn.in_quiet_hours(at(23, 59), p))
        self.assertTrue(pn.in_quiet_hours(at(0), p))
        self.assertTrue(pn.in_quiet_hours(at(6, 59), p))
        self.assertFalse(pn.in_quiet_hours(at(7), p))
        self.assertFalse(pn.in_quiet_hours(at(12), p))
        self.assertFalse(pn.in_quiet_hours(at(21, 59), p))

    def test_same_day_window_and_disabled(self):
        p = {**pn.DEFAULT_PREFS, "quiet_start": "12:00", "quiet_end": "13:30"}
        self.assertTrue(pn.in_quiet_hours(datetime(2026, 1, 1, 12, 45), p))
        self.assertFalse(pn.in_quiet_hours(datetime(2026, 1, 1, 13, 30), p))
        p["quiet_enabled"] = False
        self.assertFalse(pn.in_quiet_hours(datetime(2026, 1, 1, 12, 45), p))


class Prefs(PushTestBase):
    def test_defaults_and_validation(self):
        self.assertEqual(pn.get_prefs(), pn.DEFAULT_PREFS)
        self.assertFalse(pn.get_prefs()["daily_summary"])
        out = pn.set_prefs({"signals": False, "quiet_start": "21:15", "bogus": 1})
        self.assertFalse(out["signals"])
        self.assertEqual(out["quiet_start"], "21:15")
        self.assertNotIn("bogus", pn.get_prefs())
        for bad in ({"signals": "yes"}, {"quiet_end": "25:00"}, {"quiet_end": "7:5"},
                    {"signal_min_severity": "info"}):
            with self.assertRaises(ValueError):
                pn.set_prefs(bad)


class Payloads(unittest.TestCase):
    def test_size_capped(self):
        p = pn.build_payload("T" * 5000, "B" * 50000, "/?tab=risk", "x" * 1000)
        self.assertLessEqual(len(p.encode()), pn.MAX_PAYLOAD_BYTES)
        obj = json.loads(p)
        self.assertLessEqual(len(obj["title"]), 60)
        self.assertLessEqual(len(obj["body"]), 140)

    def test_multibyte_still_capped(self):
        p = pn.build_payload("💰" * 500, "💰" * 500)
        self.assertLessEqual(len(p.encode()), pn.MAX_PAYLOAD_BYTES)

    def test_signal_payload_is_minimal(self):
        sig = {"kind": "concentration_top1", "symbol": "SMH", "severity": "crit",
               "headline": "SMH at 43.6% of portfolio ($1,234,567)",
               "details": {"value": 1234567}, "tab": "portfolio"}
        obj = json.loads(pn.signal_payload(sig))
        self.assertEqual(obj["title"], "Concentration alert: SMH")
        self.assertEqual(obj["url"], "/?tab=portfolio")
        blob = json.dumps(obj)
        self.assertNotIn("$", blob)
        self.assertNotIn("1234567", blob)
        self.assertNotIn("43.6", blob)

    def test_tab_mapping_and_url_safety(self):
        self.assertEqual(json.loads(pn.signal_payload(
            {"kind": "spending_pace_drift", "severity": "crit", "tab": "cash_flow"}))["url"],
            "/?tab=cashflow")
        self.assertEqual(json.loads(pn.signal_payload(
            {"kind": "x", "severity": "crit", "tab": "nope"}))["url"], "/")
        self.assertEqual(json.loads(pn.build_payload("t", "b", "https://evil.example/"))["url"], "/")
        self.assertEqual(json.loads(pn.build_payload("t", "b", "//evil.example/"))["url"], "/")

    def test_price_alert_payload(self):
        obj = json.loads(pn.price_alert_payload(
            {"id": "a1", "symbol": "vti", "direction": "below", "mode": "price",
             "threshold": 250.0, "triggered_price": 249.1}))
        self.assertEqual(obj["title"], "Price alert: VTI")
        self.assertEqual(obj["url"], "/?research=VTI")
        self.assertNotIn("249", json.dumps(obj))


class Vapid(unittest.TestCase):
    def test_generated_once_and_private(self):
        pn._vapid_cache = None
        k1 = pn.load_vapid()
        path = os.environ["PUSH_VAPID_PATH"]
        self.assertTrue(os.path.exists(path))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        pn._vapid_cache = None
        k2 = pn.load_vapid()
        self.assertEqual(k1["public_key"], k2["public_key"])
        # applicationServerKey: 65-byte uncompressed P-256 point, base64url
        import base64
        raw = base64.urlsafe_b64decode(k1["public_key"] + "==")
        self.assertEqual((len(raw), raw[0]), (65, 4))


class VapidSigning(unittest.TestCase):
    def test_signer_produces_valid_vapid_header(self):
        # Real pywebpush code path up to the HTTP POST (requests session mocked),
        # with a real P-256 browser key so encryption + JWT signing both run.
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization
        import base64
        import pywebpush
        ua_key = ec.generate_private_key(ec.SECP256R1())
        p256dh = base64.urlsafe_b64encode(ua_key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).rstrip(b"=").decode()
        auth = base64.urlsafe_b64encode(os.urandom(16)).rstrip(b"=").decode()
        sess = mock.Mock()
        sess.post.return_value = _Resp(201)
        pn._vapid_cache = None
        v = pn.load_vapid()
        resp = pywebpush.webpush(
            {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": p256dh, "auth": auth}},
            data=pn.build_payload("t", "b"), vapid_private_key=pn.vapid_signer(),
            vapid_claims={"sub": v["subject"]}, timeout=5, requests_session=sess)
        self.assertEqual(resp.status_code, 201)
        hdrs = sess.post.call_args.kwargs["headers"]
        self.assertTrue(hdrs["authorization"].startswith("vapid t="))
        self.assertIn(v["public_key"], hdrs["authorization"])


class Sending(PushTestBase):
    def test_410_and_404_removed_others_kept(self):
        for n in (1, 2, 3, 4):
            dbm.push_sub_upsert(*_sub(n))

        def fake(subscription_info, **kw):
            ep = subscription_info["endpoint"]
            code = {"-1": 201, "-2": 410, "-3": 404, "-4": 500}[ep[-2:]]
            if code >= 400:
                raise WebPushException("fail", response=_Resp(code))
            return _Resp(code)

        with mock.patch("pywebpush.webpush", side_effect=fake):
            res = pn.send_to_all(pn.build_payload("t", "b"))
        self.assertEqual((res["sent"], res["failed"], res["removed"]), (1, 3, 2))
        left = {s["endpoint"][-2:]: s for s in dbm.push_subs_get_all()}
        self.assertEqual(set(left), {"-1", "-4"})
        self.assertIsNotNone(left["-1"]["last_success_at"])
        self.assertIn("500", left["-4"]["last_error"])

    def test_timeout_and_fresh_claims_passed(self):
        dbm.push_sub_upsert(*_sub(1))
        dbm.push_sub_upsert(*_sub(2))
        calls = []
        with mock.patch("pywebpush.webpush", side_effect=lambda **kw: calls.append(kw) or _Resp(201)):
            pn.send_to_all(pn.build_payload("t", "b"))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(c["timeout"] for c in calls))
        self.assertIsNot(calls[0]["vapid_claims"], calls[1]["vapid_claims"])

    def test_network_error_does_not_raise(self):
        dbm.push_sub_upsert(*_sub(1))
        with mock.patch("pywebpush.webpush", side_effect=TimeoutError("slow")):
            res = pn.send_to_all(pn.build_payload("t", "b"))
        self.assertEqual((res["sent"], res["failed"], res["removed"]), (0, 1, 0))
        self.assertEqual(len(dbm.push_subs_get_all()), 1)


CRIT = {"kind": "concentration_top1", "symbol": "SMH", "severity": "crit", "tab": "portfolio"}
WARN = {"kind": "vol_budget_breach", "symbol": None, "severity": "warn", "tab": "returns"}


class SignalDedupe(PushTestBase):
    def setUp(self):
        super().setUp()
        dbm.push_sub_upsert(*_sub(1))

    def test_once_per_day(self):
        with mock.patch("pywebpush.webpush", side_effect=_ok) as wp:
            self.assertEqual(pn.process_signals([CRIT, WARN], now=DAY), 1)
            self.assertEqual(pn.process_signals([CRIT, WARN], now=DAY.replace(hour=15)), 0)
            self.assertEqual(wp.call_count, 1)                     # warn below default floor
            self.assertEqual(pn.process_signals([CRIT], now=DAY.replace(day=8)), 1)
            self.assertEqual(wp.call_count, 2)

    def test_warn_floor_pref(self):
        pn.set_prefs({"signal_min_severity": "warn"})
        with mock.patch("pywebpush.webpush", side_effect=_ok) as wp:
            self.assertEqual(pn.process_signals([CRIT, WARN], now=DAY), 2)
            self.assertEqual(wp.call_count, 2)

    def test_quiet_hours_suppress_without_claiming(self):
        with mock.patch("pywebpush.webpush", side_effect=_ok) as wp:
            self.assertEqual(pn.process_signals([CRIT], now=NIGHT), 0)
            self.assertEqual(wp.call_count, 0)
        # Not claimed → a later refresh outside quiet hours may still notify.
        with mock.patch("pywebpush.webpush", side_effect=_ok):
            self.assertEqual(pn.process_signals([CRIT], now=NIGHT.replace(day=8, hour=9)), 1)

    def test_disabled_pref(self):
        pn.set_prefs({"signals": False})
        with mock.patch("pywebpush.webpush", side_effect=_ok) as wp:
            self.assertEqual(pn.process_signals([CRIT], now=DAY), 0)
            self.assertEqual(wp.call_count, 0)

    def test_failed_delivery_releases_claim(self):
        with mock.patch("pywebpush.webpush", side_effect=TimeoutError()):
            self.assertEqual(pn.process_signals([CRIT], now=DAY), 0)
        with mock.patch("pywebpush.webpush", side_effect=_ok):
            self.assertEqual(pn.process_signals([CRIT], now=DAY), 1)

    def test_many_findings_batched(self):
        sigs = [{"kind": "outsized_mover", "symbol": f"S{i}", "severity": "crit"} for i in range(6)]
        payloads = []
        with mock.patch("pywebpush.webpush",
                        side_effect=lambda **kw: payloads.append(kw["data"]) or _Resp(201)):
            self.assertEqual(pn.process_signals(sigs, now=DAY), 1)
        self.assertIn("6 new portfolio signals", payloads[0])

    def test_no_subscriptions_no_claim(self):
        dbm.push_sub_delete(_sub(1)[0])
        self.assertEqual(pn.process_signals([CRIT], now=DAY), 0)
        self.assertTrue(dbm.push_sent_claim("signal:concentration_top1:SMH", DAY.date().isoformat()))


class PriceAlertPush(PushTestBase):
    def test_once_per_trigger(self):
        dbm.push_sub_upsert(*_sub(1))
        a = {"id": "a1", "symbol": "SMH", "direction": "above", "mode": "price",
             "triggered_at": "2026-12-07T15:00:00+00:00"}
        with mock.patch("pywebpush.webpush", side_effect=_ok) as wp:
            self.assertTrue(pn.process_price_alert(a, now=DAY))
            self.assertFalse(pn.process_price_alert(a, now=DAY))
            self.assertEqual(wp.call_count, 1)
            pn.set_prefs({"price_alerts": False})
            self.assertFalse(pn.process_price_alert({**a, "triggered_at": "x"}, now=DAY))
            self.assertEqual(wp.call_count, 1)


class DailySummary(PushTestBase):
    def test_window_and_once(self):
        dbm.push_sub_upsert(*_sub(1))
        with mock.patch("pywebpush.webpush", side_effect=_ok) as wp, \
                mock.patch("market_calendar.is_trading_day", return_value=True):
            self.assertFalse(pn.maybe_send_daily_summary(DAY.replace(hour=16, minute=40)))  # off
            pn.set_prefs({"daily_summary": True, "daily_summary_time": "16:30"})
            self.assertFalse(pn.maybe_send_daily_summary(DAY.replace(hour=16, minute=29)))
            self.assertTrue(pn.maybe_send_daily_summary(DAY.replace(hour=16, minute=31)))
            self.assertFalse(pn.maybe_send_daily_summary(DAY.replace(hour=16, minute=32)))
            self.assertFalse(pn.maybe_send_daily_summary(DAY.replace(day=8, hour=19)))  # >2h late
            self.assertEqual(wp.call_count, 1)

    def test_suppressed_in_quiet_hours(self):
        dbm.push_sub_upsert(*_sub(1))
        pn.set_prefs({"daily_summary": True, "daily_summary_time": "22:30"})
        with mock.patch("pywebpush.webpush", side_effect=_ok) as wp, \
                mock.patch("market_calendar.is_trading_day", return_value=True):
            self.assertFalse(pn.maybe_send_daily_summary(DAY.replace(hour=22, minute=31)))
            self.assertEqual(wp.call_count, 0)


class NonBlocking(PushTestBase):
    def test_notify_returns_immediately_with_slow_push_service(self):
        dbm.push_sub_upsert(*_sub(1))
        done = threading.Event()

        def slow(**kw):
            time.sleep(1.0)
            done.set()
            return _Resp(201)

        with mock.patch("pywebpush.webpush", side_effect=slow), \
                mock.patch.object(pn, "_now", return_value=DAY):
            t0 = time.time()
            pn.notify_signals([{**CRIT, "symbol": "NB"}])
            self.assertLess(time.time() - t0, 0.1)
            self.assertTrue(done.wait(5))
            pn._jobs.join()


if __name__ == "__main__":
    unittest.main()
