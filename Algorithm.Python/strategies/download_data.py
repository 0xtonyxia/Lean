#!/usr/bin/env python3.11
"""
Download historical daily OHLCV data via yfinance and convert to Lean format.

Lean daily equity data format:
  - Location : <repo>/Data/equity/usa/daily/<ticker_lower>.zip
  - Inside    : <ticker_lower>.csv  (no header)
  - Columns   : yyyyMMdd HH:mm, Open*10000, High*10000, Low*10000, Close*10000, Volume
  - Prices    : stored as integers (real price × 10000)

Usage:
    python3.11 download_data.py
"""

import os
import time
import zipfile
from pathlib import Path

import pandas as pd
import yfinance as yf

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

TICKERS = ["TQQQ", "BTAL", "GLD", "XLP", "CURE", "SPY"]  # SPY = Lean benchmark

REPO_ROOT = Path(__file__).resolve().parents[2]          # Lean repo root
DATA_DIR  = REPO_ROOT / "Data" / "equity" / "usa" / "daily"

RETRY_ATTEMPTS = 5
RETRY_DELAY    = 3   # seconds between retries


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def to_lean_csv(df: pd.DataFrame) -> str:
    """Convert a yfinance auto-adjusted OHLCV DataFrame to Lean CSV string."""
    rows = []
    for dt, row in df.iterrows():
        date_str = dt.strftime("%Y%m%d 00:00")
        open_  = int(round(float(row["Open"])  * 10000))
        high   = int(round(float(row["High"])  * 10000))
        low    = int(round(float(row["Low"])   * 10000))
        close  = int(round(float(row["Close"]) * 10000))
        volume = int(row["Volume"])
        rows.append(f"{date_str},{open_},{high},{low},{close},{volume}")
    return "\n".join(rows)


def download_ticker(ticker: str) -> pd.DataFrame:
    """Download all available daily data for a ticker with retries.

    Tries yf.download() first (faster); falls back to Ticker.history()
    which uses a different HTTP path and is more resilient to SSL errors.
    """
    last_exc = None
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        # Primary: yf.download
        try:
            df = yf.download(ticker, period="max", auto_adjust=True,
                             progress=False, multi_level_index=False)
            if df is not None and len(df) > 0:
                df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
                df.index = pd.to_datetime(df.index).tz_localize(None)
                df.sort_index(inplace=True)
                return df
        except Exception as exc:
            last_exc = exc

        # Fallback: Ticker.history (different HTTP path, survives curl SSL issues)
        try:
            t = yf.Ticker(ticker)
            df = t.history(period="max", auto_adjust=True)
            if df is not None and len(df) > 0:
                df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
                df.index = pd.to_datetime(df.index).tz_localize(None)
                df.sort_index(inplace=True)
                return df
        except Exception as exc:
            last_exc = exc
            print(f"  [{ticker}] attempt {attempt} failed: {exc}")

        if attempt < RETRY_ATTEMPTS:
            time.sleep(RETRY_DELAY)
    raise RuntimeError(f"Failed to download {ticker} after {RETRY_ATTEMPTS} attempts: {last_exc}")


def save_to_lean(ticker: str, df: pd.DataFrame) -> Path:
    """Write DataFrame as a Lean-format zip file into Data/equity/usa/daily/."""
    ticker_lower = ticker.lower()
    zip_path     = DATA_DIR / f"{ticker_lower}.zip"
    csv_name     = f"{ticker_lower}.csv"
    csv_content  = to_lean_csv(df)

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(csv_name, csv_content)

    return zip_path


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    print(f"Target data directory: {DATA_DIR}\n")

    results = {}
    for ticker in TICKERS:
        print(f"Downloading {ticker}...")
        try:
            df = download_ticker(ticker)
            zip_path = save_to_lean(ticker, df)
            results[ticker] = {
                "status": "ok",
                "rows":   len(df),
                "start":  df.index[0].date(),
                "end":    df.index[-1].date(),
                "file":   zip_path,
            }
            print(f"  OK  {len(df)} trading days  "
                  f"{df.index[0].date()} → {df.index[-1].date()}  "
                  f"→ {zip_path.name}")
        except Exception as exc:
            results[ticker] = {"status": "error", "error": str(exc)}
            print(f"  ERROR: {exc}")
        time.sleep(1)   # polite rate-limiting between tickers

    print("\n=== Summary ===")
    for ticker, info in results.items():
        if info["status"] == "ok":
            print(f"  {ticker:5s}  {info['rows']} rows  {info['start']} → {info['end']}")
        else:
            print(f"  {ticker:5s}  FAILED: {info['error']}")


if __name__ == "__main__":
    main()
