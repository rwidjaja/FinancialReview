#!/usr/bin/env python3
"""
Schwab OAuth (re-)authentication for a headless server (works over SSH).

1. Prints the Schwab authorization URL.
2. Open it on ANY device (phone / iPad / laptop) and log in.
3. Schwab redirects to https://127.0.0.1:8182/?code=... — that page failing to
   load is expected. Copy the FULL URL from the address bar and paste it here.

Codes expire quickly (30 seconds to a few minutes): paste promptly.

Usage:
    python3 setup_schwab_auth.py

The token is valid for 7 days from login. The running dashboard picks up the
new token automatically (within about a minute / on its next request).
"""

import json
import os
import sys

import schwab_auth_flow as flow  # installs warning filters before schwab import

_DIR = os.path.dirname(os.path.abspath(__file__))
_CRED_PATH = os.path.join(_DIR, "schwab_credentials.json")


def main():
    if not os.path.exists(_CRED_PATH):
        print(f"ERROR: Credentials file not found: {_CRED_PATH}")
        sys.exit(1)
    with open(_CRED_PATH) as f:
        creds = json.load(f)
    token_path = os.path.join(_DIR, creds.get("token_path", ".schwab_token.json"))

    print("=" * 60)
    print("  Schwab Dashboard - Authentication")
    print("=" * 60)

    try:
        import schwab.auth  # noqa: F401
    except ImportError:
        print("ERROR: schwab-py not installed.")
        print("Run: pip3 install 'schwab-py>=1.6.0,<2.0' --break-system-packages")
        sys.exit(1)

    info = flow.token_info(token_path)
    if os.path.exists(token_path):
        print(f"Token file already exists: {token_path}")
        if info:
            print(f"  Expires in {info['seconds_left'] / 86400:.1f} days")
        if input("Re-authenticate? (y/N): ").strip().lower() != "y":
            print("Keeping existing token.")
            return

    try:
        ctx = flow.new_auth_context(creds)
        print("\n1. Open this URL on any device and log in to Schwab:\n")
        print(f"   {ctx.authorization_url}\n")
        print(f"2. You will be redirected to {creds['redirect_uri']}/?code=...")
        print("   (the page failing to load is expected).")
        print("3. Copy the FULL URL from the address bar and paste it below, promptly.\n")
        received = input("Pasted URL: ").strip()
        flow.exchange_received_url(creds, ctx, received, token_path)
    except (KeyboardInterrupt, EOFError):
        print("\nAborted.")
        sys.exit(0)
    except flow.AuthFlowError as e:
        print(f"\nAuthentication failed: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"\nAuthentication failed: {type(e).__name__}: {e}")
        sys.exit(1)

    print("\nAuthentication successful. Token saved to:", token_path)
    try:
        import schwab.auth as auth
        client = auth.client_from_token_file(token_path, creds["app_key"], creds["app_secret"])
        accts = client.get_account_numbers().json()
        print(f"Linked accounts ({len(accts)}):")
        for a in accts:
            print(f"  ...{str(a.get('accountNumber', '?'))[-4:]}")
    except Exception as e:
        print(f"(Could not list accounts: {type(e).__name__})")
    print("\nThe running dashboard will pick up the new token automatically")
    print("on its next status check or request. No restart needed.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nAborted (no input).")
        sys.exit(1)
