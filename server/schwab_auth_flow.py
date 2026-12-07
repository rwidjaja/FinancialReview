"""
Headless Schwab OAuth helpers shared by the server and setup_schwab_auth.py.

Pure module: no db / server imports. The user logs in on any device, then
pastes the URL the browser was redirected to (the page itself fails to load,
which is expected) and we exchange its `code` for a token.

Token file format (matches schwab-py's own writer):
    {"creation_timestamp": <int epoch>, "token": {...}}
creation_timestamp is the ORIGINAL login time; Schwab refresh tokens hard-expire
7 days after it.
"""

import json
import os
import tempfile
import time
import warnings
from typing import Any, Dict, Optional
from urllib.parse import urlparse, parse_qs

# Narrow suppression of known import-time noise (must be installed BEFORE
# `import schwab`): schwab-py 1.x's V2DeprecationWarning (a FutureWarning) and
# authlib's "httpx module is deprecated" notice. Scoped by module/message, not a
# blanket ignore, so unrelated warnings still show.
warnings.filterwarnings("ignore", category=FutureWarning, module=r"schwab(\.|$)")
warnings.filterwarnings("ignore", message=r".*schwab.*2\.0.*", category=FutureWarning)
# authlib.deprecate runs warnings.simplefilter("always", AuthlibDeprecationWarning)
# at import, which would land ahead of our filter. Import it first so our
# (narrow, message-specific) filter is inserted in front of it.
try:
    import authlib.deprecate as _authlib_deprecate
    warnings.filterwarnings("ignore", category=_authlib_deprecate.AuthlibDeprecationWarning,
                            message=r"The httpx module is deprecated.*")
except ImportError:
    warnings.filterwarnings("ignore", message=r"The httpx module is deprecated.*")

REFRESH_TOKEN_LIFETIME_S = 7 * 86400


_OLD_LINK_MSG = ("This URL is from an older login link — use the newest link "
                 "(or tap New link) and log in again.")


class AuthFlowError(Exception):
    """Failure with a message safe to show to the user (never contains the code)."""


def new_auth_context(creds: dict):
    import schwab.auth as auth
    return auth.get_auth_context(creds["app_key"], creds["redirect_uri"])


def write_token_atomic(token_path: str, doc: dict) -> None:
    """Atomically write a token file (tmp file + os.replace, mode 600).

    schwab-py's client_from_received_url already hands its token_write_func the
    metadata-wrapped dict {"creation_timestamp", "token"}; that is written as-is.
    A bare raw token is wrapped defensively so the file is never double-wrapped.
    """
    if not (isinstance(doc, dict) and "creation_timestamp" in doc and "token" in doc):
        doc = {"creation_timestamp": int(time.time()), "token": doc}
    d = os.path.dirname(os.path.abspath(token_path))
    fd, tmp = tempfile.mkstemp(prefix=".schwab_token.", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(doc, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, token_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def validate_received_url(received_url: Any, redirect_uri: str) -> str:
    if not isinstance(received_url, str) or not received_url.strip():
        raise AuthFlowError("Paste the full URL from the address bar after logging in.")
    url = received_url.strip()
    if len(url) > 4096:
        raise AuthFlowError("That doesn't look like the redirect URL (too long).")
    if not url.startswith(redirect_uri):
        raise AuthFlowError(
            f"The URL must start with {redirect_uri} — paste the full address of the "
            "page Schwab redirected you to.")
    qs = parse_qs(urlparse(url).query)
    if not qs.get("code"):
        raise AuthFlowError(
            "The URL has no code= parameter. Paste the complete URL, including everything after the '?'.")
    return url


def exchange_received_url(creds: dict, ctx, received_url: str, token_path: str) -> None:
    """Exchange the pasted redirect URL for a token and save it atomically.

    Raises AuthFlowError with a human message on any failure. The existing token
    file is untouched unless Schwab accepts the code.
    """
    url = validate_received_url(received_url, creds["redirect_uri"])
    qs_state = parse_qs(urlparse(url).query).get("state")
    ctx_state = getattr(ctx, "state", None)
    if qs_state and ctx_state and qs_state[0] != ctx_state:
        raise AuthFlowError(_OLD_LINK_MSG)
    import schwab.auth as auth

    def _write(token, *args, **kwargs):
        write_token_atomic(token_path, token)

    try:
        client = auth.client_from_received_url(
            creds["app_key"], creds["app_secret"], ctx, url, _write)
    except Exception as e:
        if type(e).__name__ == "MismatchingStateException":
            raise AuthFlowError(_OLD_LINK_MSG) from None
        # Deliberately do not echo the exception: it may embed the URL/code.
        raise AuthFlowError(
            "Schwab rejected the login code. Codes expire within about 30 seconds to a few "
            f"minutes — paste the URL promptly, or start again. ({type(e).__name__})") from None
    try:
        resp = client.get_account_numbers()
        resp.raise_for_status()
    except Exception as e:
        raise AuthFlowError(
            f"Login succeeded but Schwab account check failed ({type(e).__name__}). Try again.") from None


def token_info(token_path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(token_path) as f:
            created = float(json.load(f)["creation_timestamp"])
    except Exception:
        return None
    expires = created + REFRESH_TOKEN_LIFETIME_S
    return {"created_at": created, "expires_at": expires,
            "seconds_left": expires - time.time()}
