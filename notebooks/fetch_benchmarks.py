"""Download benchmark series for the portfolio notebook (run on the Mac, where Yahoo is reachable).

    python fetch_benchmarks.py OUT_DIR [--start YYYY-MM-DD]

Writes ``OUT_DIR/benchmarks.csv``: DatetimeIndex ``date``; columns SPY, QQQ, SMH, VTI, AGG (split+dividend adjusted
closes = total-return proxies) and ``IRX`` (^IRX, 13-week T-bill discount yield in percent, used as the risk-free
rate). The 60/40 blend is NOT stored: ``fr_analysis.benchmark`` computes it from SPY and AGG.
Tickers that fail are skipped (a warning goes to stderr); exit status is non-zero only if nothing was fetched.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

TICKERS = {"SPY": "SPY", "QQQ": "QQQ", "SMH": "SMH", "VTI": "VTI", "AGG": "AGG", "IRX": "^IRX"}
DEFAULT_START = "2025-01-01"


def fetch(start: str = DEFAULT_START) -> pd.DataFrame:
    import yfinance as yf
    cols = {}
    for name, sym in TICKERS.items():
        try:
            h = yf.Ticker(sym).history(start=start, auto_adjust=True)["Close"]
            if h is None or len(h.dropna()) < 5:
                raise ValueError("no data returned")
            h.index = pd.DatetimeIndex(h.index).tz_localize(None).normalize()
            cols[name] = h[~h.index.duplicated(keep="last")].astype(float)
        except Exception as e:                      # keep going: partial output is still useful
            print(f"WARNING: {sym} failed: {type(e).__name__}: {e}", file=sys.stderr)
    if not cols:
        return pd.DataFrame()
    df = pd.DataFrame(cols).sort_index()
    df.index.name = "date"
    return df


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out_dir")
    ap.add_argument("--start", default=DEFAULT_START)
    a = ap.parse_args(argv)
    df = fetch(a.start)
    if df.empty:
        print("ERROR: no benchmark data fetched", file=sys.stderr)
        return 1
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "benchmarks.csv", float_format="%.6f")
    print(f"wrote {out / 'benchmarks.csv'}: {df.shape[0]} rows, columns {list(df.columns)}, "
          f"{df.index.min().date()} -> {df.index.max().date()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
