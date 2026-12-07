"""Tests for the headless Schwab re-auth flow. Never touches real token/credentials.

    cd server && python3 -m unittest test_schwab_reauth -v
"""
import json
import os
import stat
import sys
import tempfile
import time
import types
import unittest
import warnings
from datetime import datetime
from unittest import mock

_TMP = tempfile.TemporaryDirectory()
os.environ["DASHBOARD_DB_PATH"] = os.path.join(_TMP.name, "reauth_test.db")
os.environ["PUSH_VAPID_PATH"] = os.path.join(_TMP.name, "vapid_keys.json")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

REDIRECT = "https://127.0.0.1:8182"
RAW_TOKEN = {"access_token": "a", "refresh_token": "r", "expires_in": 1800}


class FakeResp:
    def raise_for_status(self):
        pass


class FakeClient:
    def get_account_numbers(self):
        return FakeResp()


class FakeCtx:
    authorization_url = "https://api.schwabapi.com/v1/oauth/authorize?x=1"
    callback_url = REDIRECT
    state = "s"


class FakeAuth(types.ModuleType):
    def __init__(self):
        super().__init__("schwab.auth")
        self.fail = False
        self.loaded = 0

    def get_auth_context(self, api_key, callback_url, state=None):
        return FakeCtx()

    def client_from_received_url(self, api_key, app_secret, ctx, url, write, **kw):
        if self.fail:
            raise ValueError("invalid_grant code=SECRET")
        # Mirrors schwab-py 1.6.0: the write func receives the metadata-wrapped dict.
        write({"creation_timestamp": int(time.time()), "token": dict(RAW_TOKEN)})
        return FakeClient()

    def client_from_token_file(self, token_path, api_key, app_secret):
        self.loaded += 1
        return FakeClient()


FAKE = FakeAuth()
_pkg = types.ModuleType("schwab")
_pkg.auth = FAKE
sys.modules["schwab"] = _pkg
sys.modules["schwab.auth"] = FAKE

import schwab_auth_flow as saf  # noqa: E402
import schwab_client as sc  # noqa: E402
import push_notify as pn  # noqa: E402
import db_manager as dbm  # noqa: E402

CREDS = {"app_key": "k", "app_secret": "s", "redirect_uri": REDIRECT}
GOOD_URL = REDIRECT + "/?code=abc%40&session=x"


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.tok = os.path.join(self.d.name, "tok.json")
        FAKE.fail = False
        FAKE.loaded = 0
        sc._client = None
        sc._auth_ctx = None
        sc._auth_ctx_at = 0.0
        sc._needs_auth_since = 0.0
        sc._auth_state.update(needs_auth=False, reason=None, in_progress=False,
                              error=None, auth_url=None)
        for p in (mock.patch.object(sc, "_token_path", lambda: self.tok),
                  mock.patch.object(sc, "_load_creds", lambda: dict(CREDS))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.d.cleanup)


class TestFlow(Base):
    def test_token_write_format_atomic_mode(self):
        before = int(time.time())
        saf.exchange_received_url(CREDS, FakeCtx(), GOOD_URL, self.tok)
        data = json.load(open(self.tok))
        self.assertEqual(set(data), {"creation_timestamp", "token"})
        self.assertGreaterEqual(data["creation_timestamp"], before)
        self.assertIsInstance(data["creation_timestamp"], int)
        self.assertEqual(stat.S_IMODE(os.stat(self.tok).st_mode), 0o600)
        self.assertEqual(os.listdir(self.d.name), ["tok.json"])  # no tmp left

    def test_no_double_wrap_and_token_info_reads_it(self):
        saf.exchange_received_url(CREDS, FakeCtx(), GOOD_URL, self.tok)
        data = json.load(open(self.tok))
        self.assertEqual(set(data), {"creation_timestamp", "token"})
        self.assertIsInstance(data["creation_timestamp"], int)
        self.assertEqual(data["token"], RAW_TOKEN)
        info = saf.token_info(self.tok)
        self.assertEqual(info["created_at"], data["creation_timestamp"])

    def test_old_link_state_mismatch(self):
        url = REDIRECT + "/?code=abc&state=OTHER"
        ctx = FakeCtx()
        ctx.state = "mine"
        with self.assertRaises(saf.AuthFlowError) as cm:
            saf.exchange_received_url(CREDS, ctx, url, self.tok)
        self.assertIn("older login link", str(cm.exception))
        self.assertFalse(os.path.exists(self.tok))

    def test_mismatching_state_exception_mapped(self):
        class MismatchingStateException(Exception):
            pass
        with mock.patch.object(FAKE, "client_from_received_url",
                               side_effect=MismatchingStateException("x")):
            with self.assertRaises(saf.AuthFlowError) as cm:
                saf.exchange_received_url(CREDS, FakeCtx(), GOOD_URL, self.tok)
        self.assertIn("older login link", str(cm.exception))

    def test_failed_write_keeps_old_token(self):
        open(self.tok, "w").write('{"old": 1}')
        with mock.patch("os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                saf.write_token_atomic(self.tok, {"a": 1})
        self.assertEqual(open(self.tok).read(), '{"old": 1}')
        self.assertEqual(os.listdir(self.d.name), ["tok.json"])

    def test_url_validation(self):
        for bad in ("", "   ", None, 5, "https://evil.example/?code=1",
                    REDIRECT + "/?state=1"):
            with self.assertRaises(saf.AuthFlowError):
                saf.exchange_received_url(CREDS, FakeCtx(), bad, self.tok)
        self.assertFalse(os.path.exists(self.tok))

    def test_schwab_failure_human_message_no_secret(self):
        FAKE.fail = True
        with self.assertRaises(saf.AuthFlowError) as cm:
            saf.exchange_received_url(CREDS, FakeCtx(), GOOD_URL, self.tok)
        self.assertIn("promptly", str(cm.exception))
        self.assertNotIn("SECRET", str(cm.exception))
        self.assertFalse(os.path.exists(self.tok))

    def test_token_info(self):
        self.assertIsNone(saf.token_info(self.tok))
        json.dump({"creation_timestamp": int(time.time()) - 86400, "token": {}}, open(self.tok, "w"))
        i = saf.token_info(self.tok)
        self.assertEqual(i["expires_at"], i["created_at"] + 7 * 86400)
        self.assertAlmostEqual(i["seconds_left"], 6 * 86400, delta=5)
        open(self.tok, "w").write("garbage")
        self.assertIsNone(saf.token_info(self.tok))


class TestClient(Base):
    def test_status_keys(self):
        self.assertEqual(set(sc.auth_status()), {
            "needs_auth", "reason", "in_progress", "error", "auth_url",
            "token_created_at", "token_expires_at"})

    def test_start_and_complete_success(self):
        sc._print_auth_instructions("dead")
        st = sc.start_reauth()
        self.assertTrue(st["in_progress"])
        self.assertEqual(st["auth_url"], FakeCtx.authorization_url)
        sc._account_hashes_cache = ["x"]
        ok, st = sc.complete_reauth(GOOD_URL)
        self.assertTrue(ok)
        self.assertFalse(st["needs_auth"])
        self.assertFalse(st["in_progress"])
        self.assertIsNone(st["auth_url"])
        self.assertIsNone(st["error"])
        self.assertIsNone(sc._account_hashes_cache)
        self.assertIsNotNone(sc._client)
        self.assertIsNotNone(st["token_expires_at"])

    def test_failure_keeps_url_sets_error(self):
        sc.start_reauth()
        FAKE.fail = True
        ok, st = sc.complete_reauth(GOOD_URL)
        self.assertFalse(ok)
        self.assertTrue(st["in_progress"])
        self.assertEqual(st["auth_url"], FakeCtx.authorization_url)
        self.assertTrue(st["error"])
        self.assertNotIn("SECRET", st["error"])

    def test_no_ctx(self):
        ok, st = sc.complete_reauth(GOOD_URL)
        self.assertFalse(ok)
        self.assertIn("Start the reconnect first", st["error"])

    def test_stale_ctx(self):
        sc.start_reauth()
        sc._auth_ctx_at = time.time() - 16 * 60
        ok, st = sc.complete_reauth(GOOD_URL)
        self.assertFalse(ok)
        self.assertIsNone(st["auth_url"])
        self.assertFalse(os.path.exists(self.tok))

    def test_status_expires_abandoned_attempt(self):
        sc.start_reauth()
        sc._auth_ctx_at = time.time() - 16 * 60
        st = sc.auth_status()
        self.assertFalse(st["in_progress"])
        self.assertIsNone(st["auth_url"])
        self.assertIsNone(sc._auth_ctx)

    def test_hot_reload_clears_pending_attempt(self):
        json.dump({"creation_timestamp": 1, "token": {}}, open(self.tok, "w"))
        sc._print_auth_instructions("dead")
        sc.start_reauth()
        sc._auth_state["error"] = "old"
        sc._needs_auth_since = time.time() - 5
        os.utime(self.tok, None)
        self.assertIsNotNone(sc.get_client())
        st = sc.auth_status()
        self.assertFalse(st["needs_auth"])
        self.assertFalse(st["in_progress"])
        self.assertIsNone(st["auth_url"])
        self.assertIsNone(st["error"])
        self.assertIsNone(sc._auth_ctx)

    def test_status_hot_reloads_and_no_spurious_push(self):
        sc._print_auth_instructions("dead")
        sc._needs_auth_since = time.time() - 5
        json.dump({"creation_timestamp": int(time.time()), "token": {}}, open(self.tok, "w"))
        self.assertFalse(sc.auth_status()["needs_auth"])

    def test_duplicate_complete_is_idempotent(self):
        sc.start_reauth()
        ok, _ = sc.complete_reauth(GOOD_URL)
        self.assertTrue(ok)
        ok, st = sc.complete_reauth(GOOD_URL)
        self.assertTrue(ok)
        self.assertIsNone(st["error"])
        self.assertFalse(st["needs_auth"])

    def test_hot_reload_on_mtime(self):
        json.dump({"creation_timestamp": 1, "token": {}}, open(self.tok, "w"))
        os.utime(self.tok, (time.time() - 100, time.time() - 100))
        sc._print_auth_instructions("dead")
        self.assertIsNone(sc.get_client())          # file older than needs_auth
        self.assertEqual(FAKE.loaded, 0)
        os.utime(self.tok, None)                    # renewed out-of-band
        sc._needs_auth_since = time.time() - 5
        self.assertIsNotNone(sc.get_client())
        self.assertFalse(sc.auth_status()["needs_auth"])


class TestWarnings(unittest.TestCase):
    def test_import_warnings_suppressed(self):
        # Fake authlib reproduces the real authlib.deprecate behaviour:
        # simplefilter("always", AuthlibDeprecationWarning) at import time.
        root = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, root, True)
        def w(path, text):
            os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
            with open(os.path.join(root, path), "w") as f:
                f.write(text)
        w("authlib/__init__.py", "")
        w("authlib/deprecate.py",
          "import warnings\nclass AuthlibDeprecationWarning(DeprecationWarning): pass\n"
          "warnings.simplefilter('always', AuthlibDeprecationWarning)\n")
        w("authlib/integrations/__init__.py", "")
        w("authlib/integrations/httpx_client.py",
          "import warnings\nfrom authlib.deprecate import AuthlibDeprecationWarning\n"
          "warnings.warn('The httpx module is deprecated; please use httpx2 instead', "
          "AuthlibDeprecationWarning)\n"
          "warnings.warn('other authlib notice', AuthlibDeprecationWarning)\n")
        w("schwab/__init__.py",
          "import warnings\nwarnings.warn('schwab-py 2.0 coming', FutureWarning)\n")
        code = ("import warnings\nwarnings.simplefilter('default')\n"
                "import schwab_auth_flow\nimport schwab\n"
                "import authlib.integrations.httpx_client\n"
                "warnings.warn('unrelated', FutureWarning)\n")
        import subprocess
        here = os.path.dirname(os.path.abspath(__file__))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           cwd=here, env={**os.environ, "PYTHONPATH": root + os.pathsep + here})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("2.0", r.stderr)
        self.assertNotIn("module is deprecated", r.stderr)
        self.assertIn("other authlib notice", r.stderr)  # narrow, not blanket
        self.assertIn("unrelated", r.stderr)


class TestPush(Base):
    DAY = datetime(2026, 12, 7, 11, 0)
    NIGHT = datetime(2026, 12, 7, 23, 30)

    def setUp(self):
        super().setUp()
        self.sent = []
        for p in (mock.patch.object(pn, "available", lambda: True),
                  mock.patch.object(dbm, "push_subs_get_all", lambda: [("e", "p", "a")]),
                  mock.patch.object(pn, "send_to_all",
                                    lambda payload, **k: self.sent.append(payload) or {"sent": 1}),
                  mock.patch.object(pn, "get_prefs", lambda: dict(pn.DEFAULT_PREFS))):
            p.start()
            self.addCleanup(p.stop)
        dbm.push_sent_prune(keep_days=-1)

    def _token(self, age_days):
        with open(self.tok, "w") as f:
            json.dump({"creation_timestamp": int(time.time() - age_days * 86400), "token": {}}, f)

    def test_no_push_when_fresh(self):
        self._token(1)
        self.assertFalse(pn.check_schwab_login(self.DAY))
        self.assertEqual(self.sent, [])

    def test_expiring_once_per_token(self):
        self._token(6.5)
        self.assertTrue(pn.check_schwab_login(self.DAY))
        self.assertFalse(pn.check_schwab_login(self.DAY))
        self.assertFalse(pn.check_schwab_login(datetime(2026, 12, 8, 11, 0)))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("expires soon", self.sent[0])
        self.assertIn("schwab_reauth=1", self.sent[0])

    def test_expired_pushes(self):
        self._token(8)
        sc._print_auth_instructions("dead")
        self.assertTrue(pn.check_schwab_login(self.DAY))
        self.assertIn("expired", self.sent[0])

    def test_quiet_hours_not_marked_sent(self):
        self._token(6.5)
        self.assertFalse(pn.check_schwab_login(self.NIGHT))
        self.assertEqual(self.sent, [])
        self.assertTrue(pn.check_schwab_login(self.DAY))   # retried later

    def test_no_expired_push_after_external_renewal(self):
        self._token(8)
        sc._print_auth_instructions("dead")
        sc._needs_auth_since = time.time() - 5
        self._token(0)                    # CLI renewal, mtime now
        self.assertFalse(pn.check_schwab_login(self.DAY))
        self.assertEqual(self.sent, [])

    def test_never_raises(self):
        with mock.patch.object(sc, "auth_status", side_effect=RuntimeError("x")):
            self.assertFalse(pn.check_schwab_login(self.DAY))


if __name__ == "__main__":
    unittest.main()
