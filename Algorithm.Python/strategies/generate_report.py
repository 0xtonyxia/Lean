#!/usr/bin/env python3.11
"""
Generate a professional interactive HTML backtest report from Lean JSON output.

Modeled after testfol.io — light theme, multi-tab layout with:
  Summary | Metrics | Returns | Drawdown | Risk vs Return

Usage:
    python3.11 generate_report.py [results_json] [output_html]
"""

import json
import math
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER  = REPO_ROOT / "Launcher"
DATA_DIR  = REPO_ROOT / "Data" / "equity" / "usa" / "daily"

results_json = Path(sys.argv[1]) if len(sys.argv) > 1 else LAUNCHER / "TQQQPortfolioStrategy.json"
orders_json  = results_json.with_name(results_json.stem + "-order-events.json")
output_html  = Path(sys.argv[2]) if len(sys.argv) > 2 else results_json.with_suffix(".html")

# ---------------------------------------------------------------------------
# Load data
# ---------------------------------------------------------------------------
with open(results_json) as f:
    result = json.load(f)

orders_list = []
if orders_json.exists():
    with open(orders_json) as f:
        orders_list = json.load(f)

charts     = result["charts"]
statistics = result["statistics"]
rt_stats   = result.get("runtimeStatistics", {})
rolling    = result.get("rollingWindow", {})

# ---------------------------------------------------------------------------
# Comparison portfolio engine
# ---------------------------------------------------------------------------
def read_lean_daily(ticker: str) -> dict[str, float]:
    """Read a Lean daily zip → {date_str: close_price}."""
    zp = DATA_DIR / f"{ticker.lower()}.zip"
    if not zp.exists():
        return {}
    with zipfile.ZipFile(zp) as zf:
        content = zf.read(zf.namelist()[0]).decode()
    prices = {}
    for line in content.strip().splitlines():
        parts = line.split(",")
        if len(parts) < 5:
            continue
        dt_str = parts[0][:8]  # yyyyMMdd
        d = f"{dt_str[:4]}-{dt_str[4:6]}-{dt_str[6:8]}"
        prices[d] = float(parts[4]) / 10_000  # close
    return prices


def simulate_buy_and_hold(prices: dict[str, float], dates: list[str],
                          initial: float = 100_000) -> list[float]:
    """Simulate 100% buy-and-hold for a single asset over given dates."""
    equity = []
    shares = 0.0
    for i, d in enumerate(dates):
        px = prices.get(d)
        if px is None:
            equity.append(equity[-1] if equity else initial)
            continue
        if shares == 0 and px > 0:
            shares = initial / px
        equity.append(shares * px if shares > 0 else initial)
    return equity


def simulate_rebalance_portfolio(
    weights: dict[str, float],
    all_prices: dict[str, dict[str, float]],
    dates: list[str],
    initial: float = 100_000,
) -> list[float]:
    """Simulate a multi-asset portfolio with annual rebalancing on Jan 1st."""
    tickers = list(weights.keys())
    equity = []
    shares = {}  # ticker -> shares
    last_rebal_year = None

    for d in dates:
        # Get prices; skip if any ticker has no price
        pxs = {}
        missing = False
        for t in tickers:
            px = all_prices.get(t, {}).get(d)
            if px is None or px <= 0:
                missing = True
                break
            pxs[t] = px

        if missing:
            equity.append(equity[-1] if equity else initial)
            continue

        year = int(d[:4])
        need_rebal = (not shares) or (last_rebal_year is not None and year > last_rebal_year)

        if need_rebal:
            # Calculate current total value
            total = sum(shares.get(t, 0) * pxs[t] for t in tickers) if shares else initial
            if total <= 0:
                total = initial
            # Rebalance
            for t in tickers:
                shares[t] = (total * weights[t]) / pxs[t]
            last_rebal_year = year

        total_val = sum(shares.get(t, 0) * pxs[t] for t in tickers)
        equity.append(total_val)

    return equity


def _get_qqq_rv20(qqq_dates_sorted: list, qqq_by_date: dict, as_of: str) -> float:
    """Realized vol (annualized %) of QQQ over last 20 trading days."""
    prior = [qqq_by_date[d] for d in qqq_dates_sorted if d <= as_of]
    if len(prior) < 21:
        return 0
    rets = [prior[i] / prior[i - 1] - 1 for i in range(-20, 0)]
    mean_r = sum(rets) / len(rets)
    var = sum((r - mean_r) ** 2 for r in rets) / len(rets)
    return (var ** 0.5) * (252 ** 0.5) * 100


def _get_weights(shares: dict, pxs: dict, tickers: list) -> dict:
    """Current portfolio weight per ticker (%)."""
    total = sum(shares.get(t, 0) * pxs.get(t, 0) for t in tickers)
    if total <= 0:
        return {t: 0 for t in tickers}
    return {t: shares.get(t, 0) * pxs.get(t, 0) / total * 100 for t in tickers}


def simulate_timing1(
    all_prices: dict[str, dict[str, float]],
    dates: list[str],
    initial: float = 100_000,
    rv_window: int = 20,
    rv_threshold: float = 22.0,
    check_months: int = 1,
) -> tuple[list[float], list[dict]]:
    """Timing1 (parameterized): RV > threshold → swap TQQQ to QQQ; else QQQ to TQQQ.

    Args:
        rv_window: number of trading days for realized vol (20 or 60)
        rv_threshold: annualized vol % threshold (e.g. 22, 25, 20)
        check_months: how often to check (1 = monthly, 3 = quarterly)

    Fixed legs untouched between annual rebalances. Only the TQQQ/QQQ
    position is swapped (same dollar value, different ticker).
    Returns (equity_curve, rebalance_log).
    """
    base_weights = {"TQQQ": 0.35, "BTAL": 0.30, "GLD": 0.15, "XLP": 0.15, "CURE": 0.05}
    all_tickers = list(base_weights.keys()) + ["QQQ"]

    qqq_prices = all_prices.get("QQQ", {})
    qqq_sorted = sorted(d for d in qqq_prices if d <= dates[-1])
    qqq_map = {d: qqq_prices[d] for d in qqq_sorted}

    def get_rv(as_of: str) -> float:
        prior = [qqq_map[d] for d in qqq_sorted if d <= as_of]
        if len(prior) < rv_window + 1:
            return 0
        rets = [prior[i] / prior[i - 1] - 1 for i in range(-rv_window, 0)]
        m = sum(rets) / len(rets)
        var = sum((r - m) ** 2 for r in rets) / len(rets)
        return (var ** 0.5) * (252 ** 0.5) * 100

    equity, log = [], []
    shares = {}
    last_rebal_year = None
    last_check_month = None
    months_since_check = 0

    for d in dates:
        pxs = {}
        missing = False
        for t in all_tickers:
            px = all_prices.get(t, {}).get(d)
            if px is None or px <= 0:
                missing = True
                break
            pxs[t] = px
        if missing:
            equity.append(equity[-1] if equity else initial)
            continue

        year, month = int(d[:4]), d[:7]
        first = not shares
        need_annual = first or (last_rebal_year is not None and year > last_rebal_year)

        new_month = (last_check_month is not None and month != last_check_month)
        need_check = False
        if first or need_annual:
            need_check = False  # handled by annual
        elif new_month:
            months_since_check += 1
            if months_since_check >= check_months:
                need_check = True
                months_since_check = 0
            last_check_month = month

        if need_annual:
            total = sum(shares.get(t, 0) * pxs[t] for t in all_tickers) if shares else initial
            before = _get_weights(shares, pxs, all_tickers) if shares else {}
            shares = {}
            for t, w in base_weights.items():
                shares[t] = (total * w) / pxs[t]
            shares["QQQ"] = 0
            last_rebal_year = year
            last_check_month = month
            months_since_check = 0
            after = _get_weights(shares, pxs, all_tickers)
            log.append({"date": d, "type": "annual", "before": before, "after": after,
                        "rv20": get_rv(d)})

        elif need_check:
            rv = get_rv(d)
            before = _get_weights(shares, pxs, all_tickers)
            if rv > rv_threshold:
                tqqq_val = shares.get("TQQQ", 0) * pxs["TQQQ"]
                if tqqq_val > 0:
                    shares["QQQ"] = shares.get("QQQ", 0) + tqqq_val / pxs["QQQ"]
                    shares["TQQQ"] = 0
                    after = _get_weights(shares, pxs, all_tickers)
                    log.append({"date": d, "type": "check", "action": "TQQQ->QQQ",
                                "rv20": rv, "before": before, "after": after})
            else:
                qqq_val = shares.get("QQQ", 0) * pxs["QQQ"]
                if qqq_val > 0:
                    shares["TQQQ"] = shares.get("TQQQ", 0) + qqq_val / pxs["TQQQ"]
                    shares["QQQ"] = 0
                    after = _get_weights(shares, pxs, all_tickers)
                    log.append({"date": d, "type": "check", "action": "QQQ->TQQQ",
                                "rv20": rv, "before": before, "after": after})

        equity.append(sum(shares.get(t, 0) * pxs[t] for t in all_tickers))

    return equity, log


def simulate_timing2(
    all_prices: dict[str, dict[str, float]],
    dates: list[str],
    initial: float = 100_000,
    rv_threshold: float = 22.0,
) -> tuple[list[float], list[dict]]:
    """Timing2 (parameterized): RV20 > threshold → 75% QQQ + 25% TQQQ; else all TQQQ.

    Fixed legs untouched between annual rebalances.
    Returns (equity_curve, rebalance_log).
    """
    base_weights = {"TQQQ": 0.35, "BTAL": 0.30, "GLD": 0.15, "XLP": 0.15, "CURE": 0.05}
    all_tickers = list(base_weights.keys()) + ["QQQ"]

    qqq_prices = all_prices.get("QQQ", {})
    qqq_sorted = sorted(d for d in qqq_prices if d <= dates[-1])
    qqq_map = {d: qqq_prices[d] for d in qqq_sorted}

    equity, log = [], []
    shares = {}
    last_rebal_year = None
    last_check_month = None

    for d in dates:
        pxs = {}
        missing = False
        for t in all_tickers:
            px = all_prices.get(t, {}).get(d)
            if px is None or px <= 0:
                missing = True
                break
            pxs[t] = px
        if missing:
            equity.append(equity[-1] if equity else initial)
            continue

        year, month = int(d[:4]), d[:7]
        first = not shares
        need_annual = first or (last_rebal_year is not None and year > last_rebal_year)
        need_monthly = first or (last_check_month is not None and month != last_check_month)

        if need_annual:
            total = sum(shares.get(t, 0) * pxs[t] for t in all_tickers) if shares else initial
            before = _get_weights(shares, pxs, all_tickers) if shares else {}
            shares = {}
            for t, w in base_weights.items():
                shares[t] = (total * w) / pxs[t]
            shares["QQQ"] = 0
            last_rebal_year = year
            after = _get_weights(shares, pxs, all_tickers)
            log.append({"date": d, "type": "annual", "before": before, "after": after,
                        "rv20": _get_qqq_rv20(qqq_sorted, qqq_map, d)})
            last_check_month = month

        elif need_monthly:
            rv20 = _get_qqq_rv20(qqq_sorted, qqq_map, d)
            before = _get_weights(shares, pxs, all_tickers)
            tqqq_val = shares.get("TQQQ", 0) * pxs["TQQQ"]
            qqq_val = shares.get("QQQ", 0) * pxs["QQQ"]
            attack_total = tqqq_val + qqq_val

            if rv20 > rv_threshold:
                # Target: 25% TQQQ + 75% QQQ of the attack leg
                target_tqqq = attack_total * 0.25
                target_qqq = attack_total * 0.75
                if abs(tqqq_val - target_tqqq) > attack_total * 0.01:  # >1% drift
                    shares["TQQQ"] = target_tqqq / pxs["TQQQ"] if pxs["TQQQ"] > 0 else 0
                    shares["QQQ"] = target_qqq / pxs["QQQ"] if pxs["QQQ"] > 0 else 0
                    after = _get_weights(shares, pxs, all_tickers)
                    log.append({"date": d, "type": "monthly", "action": "→25%TQQQ+75%QQQ",
                                "rv20": rv20, "before": before, "after": after})
            else:
                # All to TQQQ
                if qqq_val > attack_total * 0.01:  # holding meaningful QQQ
                    shares["TQQQ"] = attack_total / pxs["TQQQ"] if pxs["TQQQ"] > 0 else 0
                    shares["QQQ"] = 0
                    after = _get_weights(shares, pxs, all_tickers)
                    log.append({"date": d, "type": "monthly", "action": "→100%TQQQ",
                                "rv20": rv20, "before": before, "after": after})
            last_check_month = month

        equity.append(sum(shares.get(t, 0) * pxs[t] for t in all_tickers))

    return equity, log


def compute_stats(equity: list[float], dates: list[str]) -> dict:
    """Compute all portfolio statistics from an equity curve.

    Metrics follow testfol.io definitions:
      Ending Value          – last equity value
      Cumulative Return     – (end/start - 1), ignoring cashflows
      CAGR                  – compound annual growth rate
      MWRR                  – money-weighted RoR (= CAGR when no external cashflows)
      Max Drawdown          – max peak-to-trough decline (%)
      Avg Drawdown          – average drawdown depth when below ATH (%)
      Longest Drawdown      – longest consecutive time below ATH (years)
      Volatility            – annualized std of daily returns
      Sharpe                – mean(daily_r) / std(daily_r) * sqrt(252)
      Sortino               – mean(daily_r) / downside_dev * sqrt(252)
                              downside_dev = sqrt( mean( min(r,0)^2 ) )  (target=0)
      Calmar                – CAGR / max_drawdown
      Ulcer Index           – sqrt( mean( dd_pct^2 ) )
      UPI                   – CAGR / Ulcer Index
    """
    if len(equity) < 2:
        return {k: 0 for k in [
            "end_val", "cumul_ret", "cagr", "mwrr", "max_dd", "avg_dd",
            "longest_dd_yrs", "volatility", "sharpe", "sortino", "calmar",
            "ulcer", "upi", "beta", "dd_series",
        ]}

    start_val = equity[0]
    end_val = equity[-1]
    cumul_ret = (end_val / start_val - 1) * 100

    d0 = datetime.strptime(dates[0], "%Y-%m-%d")
    d1 = datetime.strptime(dates[-1], "%Y-%m-%d")
    years = (d1 - d0).days / 365.25
    cagr_val = ((end_val / start_val) ** (1 / years) - 1) * 100 if years > 0 else 0
    mwrr = cagr_val  # no external cashflows

    # ── Daily returns (skip non-trading days where return = 0) ──
    daily_rets = []
    for i in range(1, len(equity)):
        if equity[i - 1] > 0:
            r = equity[i] / equity[i - 1] - 1
            if r == 0 and equity[i] == equity[i - 1]:
                continue  # weekend/holiday carry-forward
            daily_rets.append(r)

    n = len(daily_rets) if daily_rets else 1
    mean_r = sum(daily_rets) / n if daily_rets else 0

    # Volatility = annualized std of daily returns
    std_r = (sum((r - mean_r) ** 2 for r in daily_rets) / n) ** 0.5
    vol = std_r * (252 ** 0.5) * 100

    # Sharpe = mean / std * sqrt(252)   (risk-free = 0)
    sharpe = (mean_r / std_r) * (252 ** 0.5) if std_r > 0 else 0

    # Sortino: downside deviation = sqrt( mean( min(r, 0)^2 ) )
    #   uses ALL returns in denominator, squares only negative ones
    downside_sq = sum(min(r, 0) ** 2 for r in daily_rets)
    downside_dev = (downside_sq / n) ** 0.5
    sortino = (mean_r / downside_dev) * (252 ** 0.5) if downside_dev > 0 else 0

    # ── Drawdown series + Max DD / Longest DD spans ─────────
    peak = equity[0]
    peak_idx = 0
    max_dd = 0.0
    max_dd_peak_idx = 0   # index of peak before max DD trough
    max_dd_trough_idx = 0 # index of trough
    max_dd_recov_idx = None  # index where equity recovers above peak (or end)
    dd_series_out = []
    longest_dd_days = 0
    longest_dd_start_idx = 0
    longest_dd_end_idx = 0
    current_dd_start_idx = 0
    current_dd_days = 0
    dd_depths = []

    for i, v in enumerate(equity):
        if v >= peak:
            peak = v
            peak_idx = i
            current_dd_days = 0
            current_dd_start_idx = i
        dd_pct = (v - peak) / peak * 100 if peak > 0 else 0
        dd_series_out.append(dd_pct)
        if dd_pct < 0:
            current_dd_days += 1
            dd_depths.append(abs(dd_pct))
            if current_dd_days > longest_dd_days:
                longest_dd_days = current_dd_days
                longest_dd_start_idx = current_dd_start_idx
                longest_dd_end_idx = i
        if abs(dd_pct) > max_dd:
            max_dd = abs(dd_pct)
            max_dd_peak_idx = peak_idx
            max_dd_trough_idx = i

    # Find recovery point for max DD (first time equity >= peak after trough)
    _peak_at_max_dd = equity[max_dd_peak_idx]
    max_dd_recov_idx = len(equity) - 1  # default: end
    for i in range(max_dd_trough_idx + 1, len(equity)):
        if equity[i] >= _peak_at_max_dd:
            max_dd_recov_idx = i
            break

    longest_dd_yrs = round(longest_dd_days / 252, 2)

    # Avg drawdown: average depth when below ATH
    avg_dd = sum(dd_depths) / len(dd_depths) if dd_depths else 0

    # Calmar = CAGR / max DD
    calmar = abs(cagr_val / max_dd) if max_dd > 0 else 0

    # Ulcer Index = sqrt( mean( dd%^2 ) ) over ALL periods (including 0%)
    dd_sq_all = sum(d ** 2 for d in dd_series_out)
    ulcer = (dd_sq_all / len(dd_series_out)) ** 0.5 if dd_series_out else 0

    # UPI = CAGR / Ulcer Index
    upi = cagr_val / ulcer if ulcer > 0 else 0

    return {
        "end_val": end_val,
        "cumul_ret": cumul_ret,
        "cagr": cagr_val,
        "mwrr": mwrr,
        "max_dd": max_dd,
        "avg_dd": avg_dd,
        "longest_dd_yrs": longest_dd_yrs,
        "volatility": vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "ulcer": ulcer,
        "upi": upi,
        "beta": 0.0,
        "dd_series": dd_series_out,
        # Span indices for annotation
        "max_dd_peak_idx": max_dd_peak_idx,
        "max_dd_trough_idx": max_dd_trough_idx,
        "max_dd_recov_idx": max_dd_recov_idx,
        "longest_dd_start_idx": longest_dd_start_idx,
        "longest_dd_end_idx": longest_dd_end_idx,
        "longest_dd_start": dates[longest_dd_start_idx] if longest_dd_start_idx < len(dates) else "",
        "longest_dd_end": dates[longest_dd_end_idx] if longest_dd_end_idx < len(dates) else "",
        "max_dd_start": dates[max_dd_peak_idx] if max_dd_peak_idx < len(dates) else "",
        "max_dd_end": dates[max_dd_trough_idx] if max_dd_trough_idx < len(dates) else "",
    }


def compute_beta(equity: list[float], bench_equity: list[float]) -> float:
    """Compute beta of equity curve vs benchmark equity curve.

    Skips days where both returns are exactly 0 (weekends/holidays
    carried forward in the equity curve) to avoid diluting covariance.
    """
    if len(equity) < 3 or len(bench_equity) < 3:
        return 0.0
    n = min(len(equity), len(bench_equity))
    r_a, r_b = [], []
    for i in range(1, n):
        if equity[i - 1] > 0 and bench_equity[i - 1] > 0:
            ra = equity[i] / equity[i - 1] - 1
            rb = bench_equity[i] / bench_equity[i - 1] - 1
            if ra == 0 and rb == 0:
                continue  # skip non-trading days
            r_a.append(ra)
            r_b.append(rb)
    if len(r_b) < 2:
        return 0.0
    mean_b = sum(r_b) / len(r_b)
    mean_a = sum(r_a) / len(r_a)
    cov = sum((a - mean_a) * (b - mean_b) for a, b in zip(r_a, r_b)) / len(r_a)
    var_b = sum((b - mean_b) ** 2 for b in r_b) / len(r_b)
    return cov / var_b if var_b > 0 else 0.0


def compute_diversification_ratio(
    weights: dict[str, float],
    all_prices: dict[str, dict[str, float]],
    dates: list[str],
) -> float:
    """Diversification Ratio = weighted avg of asset volatilities / portfolio volatility.

    > 1 means diversification benefit; = 1 for single asset.
    """
    tickers = list(weights.keys())
    # Collect daily returns per asset (aligned to common dates)
    asset_rets = {t: [] for t in tickers}
    port_rets = []
    prev_px = {}
    for d in dates:
        pxs = {}
        ok = True
        for t in tickers:
            px = all_prices.get(t, {}).get(d)
            if px is None or px <= 0:
                ok = False
                break
            pxs[t] = px
        if not ok:
            continue
        if prev_px:
            for t in tickers:
                asset_rets[t].append(pxs[t] / prev_px[t] - 1)
            # Weighted portfolio return for this day
            pr = sum(weights[t] * (pxs[t] / prev_px[t] - 1) for t in tickers)
            port_rets.append(pr)
        prev_px = pxs

    if len(port_rets) < 10:
        return 1.0

    n = len(port_rets)
    # Individual asset annualized volatilities
    asset_vols = {}
    for t in tickers:
        rets = asset_rets[t]
        m = sum(rets) / len(rets)
        v = (sum((r - m) ** 2 for r in rets) / len(rets)) ** 0.5 * (252 ** 0.5)
        asset_vols[t] = v

    # Weighted average of individual vols
    wavg_vol = sum(weights[t] * asset_vols[t] for t in tickers)

    # Portfolio vol
    pm = sum(port_rets) / n
    port_vol = (sum((r - pm) ** 2 for r in port_rets) / n) ** 0.5 * (252 ** 0.5)

    return wavg_vol / port_vol if port_vol > 0 else 1.0


# Build comparison portfolios
# Use strategy date range
_comp_prices = {
    t: read_lean_daily(t) for t in ["SPY", "QQQ", "TQQQ", "BTAL", "BIL", "GLD", "XLP", "CURE"]
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def ts_to_iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")

def extract_xy(series_data, key):
    pts = series_data.get(key, {}).get("values", [])
    return [ts_to_iso(p[0]) for p in pts], [p[1] for p in pts]

def extract_ohlc(series_data, key):
    pts = series_data.get(key, {}).get("values", [])
    return [ts_to_iso(p[0]) for p in pts], [p[4] if len(p) >= 5 else p[1] for p in pts]

def j(obj):
    """JSON-serialize, rounding floats to 2 decimals to reduce output size."""
    if isinstance(obj, list) and obj and isinstance(obj[0], float):
        return "[" + ",".join(f"{v:.2f}" for v in obj) + "]"
    return json.dumps(obj)

def pct(s):
    """Parse '23.017%' -> 23.017"""
    if isinstance(s, str) and s.endswith("%"):
        try: return float(s.rstrip("%"))
        except: pass
    try: return float(s)
    except: return 0.0

def fmt_pct(v, decimals=2):
    return f"{v:+.{decimals}f}%" if v != 0 else f"0.{'0'*decimals}%"

def fmt_dollar(v):
    return f"${v:,.0f}"

def fmt_num(v, decimals=2):
    return f"{v:.{decimals}f}"

# ---------------------------------------------------------------------------
# Parse equity & benchmark
# ---------------------------------------------------------------------------
eq_series = charts["Strategy Equity"]["series"]
_eq_dates_raw, _eq_vals_raw = extract_ohlc(eq_series, "Equity")

# Deduplicate: keep last value per date
_seen = {}
for d, v in zip(_eq_dates_raw, _eq_vals_raw):
    _seen[d] = v

# Filter to trading days only (dates where SPY has a price) to avoid
# weekend/holiday artifacts that break beta/volatility calculations
_spy_prices_for_filter = _comp_prices.get("SPY", {})
eq_dates, eq_vals = [], []
for d in _seen:
    if d in _spy_prices_for_filter:
        eq_dates.append(d)
        eq_vals.append(_seen[d])
# If no SPY filter available, fall back to all dates
if not eq_dates:
    eq_dates = list(_seen.keys())
    eq_vals  = list(_seen.values())

bm_series = charts["Benchmark"]["series"]
_bm_raw = {}
for p in bm_series.get("Benchmark", {}).get("values", []):
    d = ts_to_iso(p[0])
    _bm_raw[d] = p[1]
bm_dates = list(_bm_raw.keys())
bm_vals  = list(_bm_raw.values())

# Normalize benchmark to same starting value
if bm_vals and eq_vals:
    bm_scale = eq_vals[0] / bm_vals[0]
    bm_vals_norm = [v * bm_scale for v in bm_vals]
else:
    bm_vals_norm = bm_vals

# ---------------------------------------------------------------------------
# Comparison portfolios (computed from daily price data)
# ---------------------------------------------------------------------------
_initial = float(statistics.get("Start Equity", 100000))

def compute_annual_returns(dates, values):
    by_year = {}
    for d, v in zip(dates, values):
        yr = int(d[:4])
        by_year.setdefault(yr, []).append(v)
    years, rets = [], []
    prev_end = None
    for yr in sorted(by_year):
        end = by_year[yr][-1]
        start = prev_end if prev_end else by_year[yr][0]
        ret = (end / start - 1) * 100 if start else 0
        years.append(yr)
        rets.append(round(ret, 2))
        prev_end = end
    return years, rets

comp_spy_eq   = simulate_buy_and_hold(_comp_prices.get("SPY", {}), eq_dates, _initial)
comp_qqq_eq   = simulate_buy_and_hold(_comp_prices.get("QQQ", {}), eq_dates, _initial)
comp_bt50_eq  = simulate_rebalance_portfolio(
    {"BTAL": 0.50, "TQQQ": 0.50}, _comp_prices, eq_dates, _initial,
)
comp_t1_eq, t1_log     = simulate_timing1(_comp_prices, eq_dates, _initial, rv_window=20, rv_threshold=22, check_months=1)
comp_t1_25_eq, t1_25_log = simulate_timing1(_comp_prices, eq_dates, _initial, rv_window=20, rv_threshold=25, check_months=1)
comp_t1_20_eq, t1_20_log = simulate_timing1(_comp_prices, eq_dates, _initial, rv_window=20, rv_threshold=20, check_months=1)
comp_t1_rv60_eq, t1_rv60_log = simulate_timing1(_comp_prices, eq_dates, _initial, rv_window=60, rv_threshold=22, check_months=3)
comp_t2_eq, t2_log       = simulate_timing2(_comp_prices, eq_dates, _initial, rv_threshold=22)
comp_t2_25_eq, t2_25_log = simulate_timing2(_comp_prices, eq_dates, _initial, rv_threshold=25)
comp_t2_20_eq, t2_20_log = simulate_timing2(_comp_prices, eq_dates, _initial, rv_threshold=20)

# Simulate strategy from raw price data (same method as comparison portfolios)
# to avoid Lean equity curve timing artifacts that break beta/vol calculations
_strat_weights = {"TQQQ": 0.35, "BTAL": 0.30, "GLD": 0.15, "XLP": 0.15, "CURE": 0.05}
_all_strat_prices = {t: read_lean_daily(t) for t in _strat_weights}
comp_strat_eq = simulate_rebalance_portfolio(_strat_weights, _all_strat_prices, eq_dates, _initial)

comp_strat_stats = compute_stats(comp_strat_eq, eq_dates)  # from simulated equity
comp_spy_stats   = compute_stats(comp_spy_eq, eq_dates)
comp_qqq_stats   = compute_stats(comp_qqq_eq, eq_dates)
comp_bt50_stats  = compute_stats(comp_bt50_eq, eq_dates)
comp_t1_stats     = compute_stats(comp_t1_eq, eq_dates)
comp_t1_25_stats  = compute_stats(comp_t1_25_eq, eq_dates)
comp_t1_20_stats  = compute_stats(comp_t1_20_eq, eq_dates)
comp_t1_rv60_stats = compute_stats(comp_t1_rv60_eq, eq_dates)
comp_t2_stats     = compute_stats(comp_t2_eq, eq_dates)
comp_t2_25_stats  = compute_stats(comp_t2_25_eq, eq_dates)
comp_t2_20_stats  = compute_stats(comp_t2_20_eq, eq_dates)

# Compute beta vs SPY for all portfolios
comp_strat_stats["beta"]  = compute_beta(comp_strat_eq, comp_spy_eq)
comp_spy_stats["beta"]    = 1.00
comp_qqq_stats["beta"]    = compute_beta(comp_qqq_eq, comp_spy_eq)
comp_bt50_stats["beta"]   = compute_beta(comp_bt50_eq, comp_spy_eq)
comp_t1_stats["beta"]     = compute_beta(comp_t1_eq, comp_spy_eq)
comp_t1_25_stats["beta"]  = compute_beta(comp_t1_25_eq, comp_spy_eq)
comp_t1_20_stats["beta"]  = compute_beta(comp_t1_20_eq, comp_spy_eq)
comp_t1_rv60_stats["beta"] = compute_beta(comp_t1_rv60_eq, comp_spy_eq)
comp_t2_stats["beta"]     = compute_beta(comp_t2_eq, comp_spy_eq)
comp_t2_25_stats["beta"]  = compute_beta(comp_t2_25_eq, comp_spy_eq)
comp_t2_20_stats["beta"]  = compute_beta(comp_t2_20_eq, comp_spy_eq)

# Excess annualized return vs SPY
_spy_cagr = comp_spy_stats.get("cagr", 0)

# Diversification ratios
dr_strat   = compute_diversification_ratio(_strat_weights, _all_strat_prices, eq_dates)
dr_bt50    = compute_diversification_ratio({"BTAL": 0.50, "TQQQ": 0.50}, _comp_prices, eq_dates)
dr_t1 = dr_t1_25 = dr_t1_20 = dr_t1_rv60 = dr_t2 = 0.0  # timing: variable weights

# Drawdown series for all portfolios (negative values, 0% at top)
dd_strat   = comp_strat_stats.get("dd_series", [])
dd_t1      = comp_t1_stats.get("dd_series", [])
dd_t1_25   = comp_t1_25_stats.get("dd_series", [])
dd_t1_20   = comp_t1_20_stats.get("dd_series", [])
dd_t1_rv60 = comp_t1_rv60_stats.get("dd_series", [])
dd_t2      = comp_t2_stats.get("dd_series", [])
dd_t2_25   = comp_t2_25_stats.get("dd_series", [])
dd_t2_20   = comp_t2_20_stats.get("dd_series", [])
# Also replace equity values for charts with simulated (avoids Lean timing artifacts)
eq_vals = comp_strat_eq
dd_spy   = comp_spy_stats.get("dd_series", [])
dd_qqq   = comp_qqq_stats.get("dd_series", [])
dd_bt50  = comp_bt50_stats.get("dd_series", [])

# Precompute Y-axis floor for drawdown charts (avoids JS Math.min stack overflow)
_dd_min = min(
    min(dd_strat) if dd_strat else 0,
    min(dd_spy) if dd_spy else 0,
    min(dd_qqq) if dd_qqq else 0,
    min(dd_bt50) if dd_bt50 else 0,
    min(dd_t1) if dd_t1 else 0,
    min(dd_t1_25) if dd_t1_25 else 0,
    min(dd_t1_20) if dd_t1_20 else 0,
    min(dd_t1_rv60) if dd_t1_rv60 else 0,
    min(dd_t2) if dd_t2 else 0,
    min(dd_t2_25) if dd_t2_25 else 0,
    min(dd_t2_20) if dd_t2_20 else 0,
) * 1.05
_dd_range_json = j([round(_dd_min, 2), 2])

# Also compute annual returns for comparison portfolios
_, comp_spy_ann  = compute_annual_returns(eq_dates, comp_spy_eq) if comp_spy_eq else ([], [])
_, comp_qqq_ann  = compute_annual_returns(eq_dates, comp_qqq_eq) if comp_qqq_eq else ([], [])
_, comp_bt50_ann   = compute_annual_returns(eq_dates, comp_bt50_eq) if comp_bt50_eq else ([], [])
_, comp_t1_ann     = compute_annual_returns(eq_dates, comp_t1_eq) if comp_t1_eq else ([], [])
_, comp_t1_25_ann  = compute_annual_returns(eq_dates, comp_t1_25_eq) if comp_t1_25_eq else ([], [])
_, comp_t1_20_ann  = compute_annual_returns(eq_dates, comp_t1_20_eq) if comp_t1_20_eq else ([], [])
_, comp_t1_rv60_ann = compute_annual_returns(eq_dates, comp_t1_rv60_eq) if comp_t1_rv60_eq else ([], [])
_, comp_t2_ann     = compute_annual_returns(eq_dates, comp_t2_eq) if comp_t2_eq else ([], [])
_, comp_t2_25_ann  = compute_annual_returns(eq_dates, comp_t2_25_eq) if comp_t2_25_eq else ([], [])
_, comp_t2_20_ann  = compute_annual_returns(eq_dates, comp_t2_20_eq) if comp_t2_20_eq else ([], [])

# Daily returns (deduplicated)
_ret_seen = {}
for p in eq_series.get("Return", {}).get("values", []):
    d = ts_to_iso(p[0])
    _ret_seen[d] = p[1] * 100
ret_dates = list(_ret_seen.keys())
ret_vals  = list(_ret_seen.values())

# Drawdown
dd_series = charts["Drawdown"]["series"]
dd_dates, dd_vals = extract_xy(dd_series, "Equity Drawdown")
dd_vals = [v * 100 for v in dd_vals]

# Portfolio Margin (allocation)
margin_series = charts.get("Portfolio Margin", {}).get("series", {})

# ---------------------------------------------------------------------------
# Annual returns computation
# ---------------------------------------------------------------------------
ann_years, ann_strat = compute_annual_returns(eq_dates, eq_vals)

# Benchmark annual returns
ann_bm = []
if bm_dates and bm_vals:
    _, ann_bm = compute_annual_returns(bm_dates, bm_vals)

# Annual returns table data: year, strat_ret, strat_balance, bm_ret, bm_balance
ann_table = []
strat_bal = float(statistics.get("Start Equity", 100000))
bm_bal = strat_bal
for i, yr in enumerate(ann_years):
    sr = ann_strat[i]
    new_strat = strat_bal * (1 + sr / 100)
    br = ann_bm[i] if i < len(ann_bm) else 0
    new_bm = bm_bal * (1 + br / 100)
    ann_table.append({
        "year": yr, "strat_ret": sr, "strat_bal": new_strat,
        "bm_ret": br, "bm_bal": new_bm,
    })
    strat_bal = new_strat
    bm_bal = new_bm

# ---------------------------------------------------------------------------
# Return distribution stats
# ---------------------------------------------------------------------------
nonzero_rets = [r for r in ret_vals if r != 0]
nonzero_rets.sort()

def percentile(data, p):
    if not data: return 0
    k = (len(data) - 1) * p / 100
    f = math.floor(k)
    c = math.ceil(k)
    if f == c: return data[f]
    return data[f] * (c - k) + data[c] * (k - f)

if nonzero_rets:
    dist_stats = {
        "5th Percentile": percentile(nonzero_rets, 5),
        "25th Percentile": percentile(nonzero_rets, 25),
        "50th Percentile (Median)": percentile(nonzero_rets, 50),
        "75th Percentile": percentile(nonzero_rets, 75),
        "95th Percentile": percentile(nonzero_rets, 95),
        "Mean": sum(nonzero_rets) / len(nonzero_rets),
        "Std Deviation": (sum((r - sum(nonzero_rets)/len(nonzero_rets))**2 for r in nonzero_rets) / len(nonzero_rets)) ** 0.5,
        "Kurtosis": 0,
        "Best Day": max(nonzero_rets),
        "Worst Day": min(nonzero_rets),
        "# Positive Days": sum(1 for r in nonzero_rets if r > 0),
        "# Negative Days": sum(1 for r in nonzero_rets if r < 0),
    }
else:
    dist_stats = {}

# ---------------------------------------------------------------------------
# Top-level stats for summary row
# ---------------------------------------------------------------------------
start_eq = float(statistics.get("Start Equity", 100000))
end_eq   = float(statistics.get("End Equity", 0))
cagr     = pct(statistics.get("Compounding Annual Return", "0"))
max_dd   = pct(statistics.get("Drawdown", "0"))
sharpe   = float(statistics.get("Sharpe Ratio", 0))
sortino  = float(statistics.get("Sortino Ratio", 0))
volatility = pct(statistics.get("Annual Standard Deviation", "0"))
calmar   = abs(cagr / max_dd) if max_dd != 0 else 0
beta     = float(statistics.get("Beta", 0))
alpha    = float(statistics.get("Alpha", 0))

date_start = eq_dates[0] if eq_dates else ""
date_end   = eq_dates[-1] if eq_dates else ""

# Years
if date_start and date_end:
    d0 = datetime.strptime(date_start, "%Y-%m-%d")
    d1 = datetime.strptime(date_end, "%Y-%m-%d")
    years_span = round((d1 - d0).days / 365.25, 2)
else:
    years_span = 0

# ---------------------------------------------------------------------------
# Color helpers
# ---------------------------------------------------------------------------
TICKER_COLORS = {
    "TQQQ": "#6366f1", "BTAL": "#f97316", "GLD": "#eab308",
    "XLP": "#22c55e", "CURE": "#ec4899", "SPY": "#64748b",
}

def ret_color(v, light=False):
    """Return CSS background color for a return value (heatmap style)."""
    if v > 30: return "#15803d" if not light else "#bbf7d0"
    if v > 20: return "#16a34a" if not light else "#bbf7d0"
    if v > 10: return "#22c55e" if not light else "#dcfce7"
    if v > 0:  return "#86efac" if not light else "#f0fdf4"
    if v > -10: return "#fca5a5" if not light else "#fef2f2"
    if v > -20: return "#ef4444" if not light else "#fee2e2"
    return "#dc2626" if not light else "#fecaca"

def ret_text_color(v):
    if abs(v) > 15: return "#fff"
    if v > 0: return "#14532d"
    if v < 0: return "#7f1d1d"
    return "#334155"

# ---------------------------------------------------------------------------
# Metrics table data
# ---------------------------------------------------------------------------
METRICS_ROWS = [
    ("section", "Returns"),
    ("metric", "Cumulative Return", f"{pct(statistics.get('Net Profit','0')):.2f}%"),
    ("metric", "CAGR", f"{cagr:.2f}%"),
    ("metric", "Best Year", f"{max(ann_strat):.2f}%" if ann_strat else "N/A"),
    ("metric", "Worst Year", f"{min(ann_strat):.2f}%" if ann_strat else "N/A"),
    ("metric", "Best Day", f"{dist_stats.get('Best Day',0):.2f}%"),
    ("metric", "Worst Day", f"{dist_stats.get('Worst Day',0):.2f}%"),
    ("metric", "Average Win", statistics.get("Average Win", "")),
    ("metric", "Average Loss", statistics.get("Average Loss", "")),
    ("metric", "Win Rate", statistics.get("Win Rate", "")),
    ("metric", "Loss Rate", statistics.get("Loss Rate", "")),
    ("metric", "Profit-Loss Ratio", statistics.get("Profit-Loss Ratio", "")),
    ("section", "Risk"),
    ("metric", "Annual Volatility", f"{volatility:.2f}%"),
    ("metric", "Max Drawdown", f"{max_dd:.2f}%"),
    ("metric", "Drawdown Recovery (days)", statistics.get("Drawdown Recovery", "")),
    ("metric", "Sharpe Ratio", f"{sharpe:.2f}"),
    ("metric", "Sortino Ratio", f"{sortino:.2f}"),
    ("metric", "Calmar Ratio", f"{calmar:.2f}"),
    ("metric", "Excess Return vs SPY", f"{cagr - _spy_cagr:+.2f}%"),
    ("metric", "Beta", f"{beta:.2f}"),
    ("metric", "Information Ratio", statistics.get("Information Ratio", "")),
    ("metric", "Tracking Error", statistics.get("Tracking Error", "")),
    ("metric", "Treynor Ratio", statistics.get("Treynor Ratio", "")),
    ("metric", "Probabilistic Sharpe", statistics.get("Probabilistic Sharpe Ratio", "")),
    ("section", "Portfolio"),
    ("metric", "Total Orders", statistics.get("Total Orders", "")),
    ("metric", "Total Fees", statistics.get("Total Fees", "")),
    ("metric", "Portfolio Turnover", statistics.get("Portfolio Turnover", "")),
    ("metric", "Start Equity", fmt_dollar(start_eq)),
    ("metric", "End Equity", fmt_dollar(end_eq)),
    ("metric", "Net Profit", fmt_dollar(end_eq - start_eq)),
]

def build_metrics_html():
    rows = []
    for item in METRICS_ROWS:
        if item[0] == "section":
            rows.append(f'<tr class="section-row"><td colspan="2">{item[1]}</td></tr>')
        else:
            rows.append(f'<tr><td>{item[1]}</td><td class="val">{item[2]}</td></tr>')
    return "\n".join(rows)

# ---------------------------------------------------------------------------
# Annual returns table HTML
# ---------------------------------------------------------------------------
def build_annual_table_html():
    rows = []
    for r in reversed(ann_table):
        bg_s = ret_color(r["strat_ret"], light=True)
        tc_s = ret_text_color(r["strat_ret"])
        bg_b = ret_color(r["bm_ret"], light=True)
        tc_b = ret_text_color(r["bm_ret"])
        rows.append(f'''<tr>
            <td class="yr">{r["year"]}</td>
            <td style="background:{bg_s};color:{tc_s}" class="val">{r["strat_ret"]:+.2f}%</td>
            <td class="val">{fmt_dollar(r["strat_bal"])}</td>
            <td style="background:{bg_b};color:{tc_b}" class="val">{r["bm_ret"]:+.2f}%</td>
            <td class="val">{fmt_dollar(r["bm_bal"])}</td>
        </tr>''')
    return "\n".join(rows)

# ---------------------------------------------------------------------------
# Distribution stats table
# ---------------------------------------------------------------------------
def build_dist_table():
    rows = []
    for label, val in dist_stats.items():
        if label.startswith("#"):
            rows.append(f'<tr><td>{label}</td><td class="val">{int(val)}</td></tr>')
        else:
            rows.append(f'<tr><td>{label}</td><td class="val">{val:.4f}%</td></tr>')
    return "\n".join(rows)

# ---------------------------------------------------------------------------
# Rebalance log HTML
# ---------------------------------------------------------------------------
def _fmt_weights(w: dict) -> str:
    if not w:
        return "-"
    parts = []
    for t in ["TQQQ", "QQQ", "BTAL", "GLD", "XLP", "CURE"]:
        v = w.get(t, 0)
        if v > 0.5:
            parts.append(f"{t}:{v:.1f}%")
    return " ".join(parts)

def _build_log_html(label: str, log: list[dict], color: str) -> str:
    if not log:
        return ""
    rows = []
    for entry in log:
        typ = entry.get("type", "")
        action = entry.get("action", "rebalance")
        rv20 = entry.get("rv20", 0)
        before = _fmt_weights(entry.get("before", {}))
        after = _fmt_weights(entry.get("after", {}))
        badge_cls = "badge-green" if typ == "annual" else "badge-purple"
        rows.append(
            f'<tr><td>{entry["date"]}</td>'
            f'<td><span class="badge {badge_cls}">{typ}</span></td>'
            f'<td>{action}</td>'
            f'<td class="val">{rv20:.1f}%</td>'
            f'<td style="font-size:.7rem">{before}</td>'
            f'<td style="font-size:.7rem">{after}</td></tr>'
        )
    return f"""
    <div class="section-title" style="color:{color}">{label}</div>
    <div class="tbl-wrap" style="max-height:400px">
    <table class="tbl">
    <thead><tr><th>Date</th><th>Type</th><th>Action</th><th class="val">RV20</th><th>Before</th><th>After</th></tr></thead>
    <tbody>{"".join(rows)}</tbody>
    </table></div>"""

log_html  = _build_log_html("Timing1-RV20-22%", t1_log, "#d946ef")
log_html += _build_log_html("Timing1-RV20-25%", t1_25_log, "#a855f7")
log_html += _build_log_html("Timing1-RV20-20%", t1_20_log, "#ec4899")
log_html += _build_log_html("Timing1-RV60-22%", t1_rv60_log, "#14b8a6")
log_html += _build_log_html("Timing2-RV20-22%", t2_log, "#b45309")
log_html += _build_log_html("Timing2-RV20-25%", t2_25_log, "#92400e")
log_html += _build_log_html("Timing2-RV20-20%", t2_20_log, "#78350f")

# ---------------------------------------------------------------------------
# Portfolio registry for table/chart generation
# ---------------------------------------------------------------------------
_portfolios = [
    {"name": "35tqqq+30btal+15gld+15xlp+5cure", "color": "#7c3aed", "stats": comp_strat_stats, "eq": comp_strat_eq, "dd": dd_strat, "ann": ann_strat, "dr": dr_strat, "bg": "#f5f3ff"},
    {"name": "Timing1-RV20-22%", "color": "#d946ef", "stats": comp_t1_stats, "eq": comp_t1_eq, "dd": dd_t1, "ann": comp_t1_ann, "dr": 0, "bg": "#fdf4ff"},
    {"name": "Timing1-RV20-25%", "color": "#a855f7", "stats": comp_t1_25_stats, "eq": comp_t1_25_eq, "dd": dd_t1_25, "ann": comp_t1_25_ann, "dr": 0, "bg": "#faf5ff"},
    {"name": "Timing1-RV20-20%", "color": "#ec4899", "stats": comp_t1_20_stats, "eq": comp_t1_20_eq, "dd": dd_t1_20, "ann": comp_t1_20_ann, "dr": 0, "bg": "#fdf2f8"},
    {"name": "Timing1-RV60-22%", "color": "#14b8a6", "stats": comp_t1_rv60_stats, "eq": comp_t1_rv60_eq, "dd": dd_t1_rv60, "ann": comp_t1_rv60_ann, "dr": 0, "bg": "#f0fdfa"},
    {"name": "Timing2-RV20-22%", "color": "#b45309", "stats": comp_t2_stats, "eq": comp_t2_eq, "dd": dd_t2, "ann": comp_t2_ann, "dr": 0, "bg": "#fef3c7"},
    {"name": "Timing2-RV20-25%", "color": "#92400e", "stats": comp_t2_25_stats, "eq": comp_t2_25_eq, "dd": dd_t2_25, "ann": comp_t2_25_ann, "dr": 0, "bg": "#fefce8"},
    {"name": "Timing2-RV20-20%", "color": "#78350f", "stats": comp_t2_20_stats, "eq": comp_t2_20_eq, "dd": dd_t2_20, "ann": comp_t2_20_ann, "dr": 0, "bg": "#fffbeb"},
    {"name": "100% SPY", "color": "#f59e0b", "stats": comp_spy_stats, "eq": comp_spy_eq, "dd": dd_spy, "ann": comp_spy_ann, "dr": 1.0, "bg": ""},
    {"name": "100% QQQ", "color": "#06b6d4", "stats": comp_qqq_stats, "eq": comp_qqq_eq, "dd": dd_qqq, "ann": comp_qqq_ann, "dr": 1.0, "bg": ""},
    {"name": "50%BTAL+50%TQQQ", "color": "#22c55e", "stats": comp_bt50_stats, "eq": comp_bt50_eq, "dd": dd_bt50, "ann": comp_bt50_ann, "dr": dr_bt50, "bg": ""},
]

def _build_stats_table_rows():
    rows = []
    for p in _portfolios:
        s = p["stats"]
        bg = f' style="background:{p["bg"]}"' if p["bg"] else ""
        rows.append(f'''<tr{bg}>
  <td style="font-weight:600;color:{p["color"]}">{p["name"]}</td>
  <td class="val">{fmt_dollar(s.get('end_val',0))}</td>
  <td class="val">{s.get('cumul_ret',0):.2f}%</td>
  <td class="val">{s.get('cagr',0):.2f}%</td>
  <td class="val" title="{s.get('max_dd_start','')} to {s.get('max_dd_end','')}" style="cursor:help">-{s.get('max_dd',0):.2f}%</td>
  <td class="val">-{s.get('avg_dd',0):.2f}%</td>
  <td class="val" title="{s.get('longest_dd_start','')} to {s.get('longest_dd_end','')}" style="cursor:help">{s.get('longest_dd_yrs',0):.2f} yrs</td>
  <td class="val">{s.get('volatility',0):.2f}%</td>
  <td class="val">{s.get('sharpe',0):.2f}</td>
  <td class="val">{s.get('sortino',0):.2f}</td>
  <td class="val">{s.get('calmar',0):.2f}</td>
  <td class="val">{s.get('ulcer',0):.2f}</td>
  <td class="val">{s.get('upi',0):.2f}</td>
  <td class="val">{s.get('beta',0):.2f}</td>
</tr>''')
    return "\n".join(rows)

stats_table_rows = _build_stats_table_rows()

# ---------------------------------------------------------------------------
# Allocation traces for Plotly
# ---------------------------------------------------------------------------
margin_traces_js = ""
if margin_series:
    margin_dates_data = None
    for t in margin_series:
        pts = margin_series[t].get("values", [])
        dates_t = [ts_to_iso(p[0]) for p in pts]
        vals_t  = [p[1] for p in pts]
        if margin_dates_data is None and dates_t:
            margin_dates_data = dates_t
        color = TICKER_COLORS.get(t.replace(" ", ""), "#94a3b8")
        margin_traces_js += f"""{{
            x: {j(dates_t)}, y: {j(vals_t)}, name: {j(t)},
            type:'scatter', mode:'lines', stackgroup:'one',
            line:{{width:0}}, fillcolor:{j(color)},
        }},"""

# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------
html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Backtest Report — {results_json.stem}</title>
<script src="https://cdn.plot.ly/plotly-2.32.0.min.js"></script>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
/* ── Reset & Base ──────────────────────────────────────── */
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:'Inter',system-ui,-apple-system,sans-serif;background:#f8fafc;color:#1e293b;font-size:14px;line-height:1.5;-webkit-font-smoothing:antialiased}}

/* ── Header ────────────────────────────────────────────── */
.hdr{{background:#fff;border-bottom:1px solid #e2e8f0;padding:20px 32px}}
.hdr h1{{font-size:1.5rem;font-weight:700;color:#0f172a}}
.hdr h1 span{{color:#64748b;font-weight:400;font-size:.95rem;margin-left:8px}}
.hdr .sub{{color:#64748b;font-size:.8rem;margin-top:4px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}}
.badge{{display:inline-block;padding:2px 10px;border-radius:12px;font-size:.75rem;font-weight:600}}
.badge-green{{background:#dcfce7;color:#15803d}}
.badge-purple{{background:#f3e8ff;color:#7c3aed}}

/* ── Stats Row ─────────────────────────────────────────── */
.stats-row{{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:1px;background:#e2e8f0;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;margin:20px 32px 0}}
.stat-cell{{background:#fff;padding:12px 16px;text-align:center}}
.stat-cell .label{{font-size:.7rem;color:#64748b;text-transform:uppercase;letter-spacing:.03em;margin-bottom:2px}}
.stat-cell .val{{font-size:1.05rem;font-weight:700;color:#0f172a;font-variant-numeric:tabular-nums}}
.stat-cell .val.green{{color:#16a34a}}.stat-cell .val.red{{color:#dc2626}}.stat-cell .val.blue{{color:#2563eb}}

/* ── Tabs ──────────────────────────────────────────────── */
.tab-bar{{background:#fff;border-bottom:1px solid #e2e8f0;display:flex;gap:0;padding:0 32px;position:sticky;top:0;z-index:10}}
.tab{{padding:14px 20px;cursor:pointer;font-size:.8rem;font-weight:500;color:#64748b;border-bottom:2px solid transparent;transition:all .15s;user-select:none;white-space:nowrap}}
.tab:hover{{color:#0f172a}}.tab.active{{color:#7c3aed;border-bottom-color:#7c3aed;font-weight:600}}

/* ── Content ───────────────────────────────────────────── */
.content{{padding:24px 32px;max-width:1400px;margin:0 auto}}
.panel{{display:none}}.panel.active{{display:block}}
.section-title{{font-size:1.1rem;font-weight:700;color:#0f172a;margin:24px 0 12px;display:flex;align-items:center;gap:8px}}
.section-title:first-child{{margin-top:0}}

/* ── Chart Card ────────────────────────────────────────── */
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:20px;margin-bottom:20px}}
.card-title{{font-size:.85rem;font-weight:600;color:#334155;margin-bottom:12px}}

/* ── Tables ────────────────────────────────────────────── */
.tbl{{width:100%;border-collapse:collapse;font-size:.8rem;font-variant-numeric:tabular-nums}}
.tbl th{{background:#f8fafc;color:#64748b;font-weight:600;text-transform:uppercase;letter-spacing:.03em;font-size:.7rem;padding:10px 14px;text-align:left;border-bottom:2px solid #e2e8f0;position:sticky;top:0}}
.tbl td{{padding:8px 14px;border-bottom:1px solid #f1f5f9}}
.tbl td.val,.tbl th.val{{text-align:right}}
.tbl td.yr{{font-weight:600}}
.tbl tr:hover{{background:#f8fafc}}
.tbl .section-row{{background:#f1f5f9}}
.tbl .section-row td{{font-weight:700;font-size:.8rem;color:#475569;padding:12px 14px;border-bottom:2px solid #e2e8f0}}

/* ── Two Column Grid ───────────────────────────────────── */
.grid-2{{display:grid;grid-template-columns:1fr 1fr;gap:20px}}
@media(max-width:900px){{.grid-2{{grid-template-columns:1fr}}}}

/* ── Scrollable table wrapper ──────────────────────────── */
.tbl-wrap{{max-height:600px;overflow-y:auto;overflow-x:auto;border:1px solid #e2e8f0;border-radius:8px}}

/* ── Sorted hover tooltip ──────────────────────────────── */
.sorted-hover{{position:absolute;pointer-events:none;display:none;background:rgba(255,255,255,0.97);
  border:1px solid #e2e8f0;padding:8px 12px;font-size:.75rem;border-radius:6px;
  box-shadow:0 2px 8px rgba(0,0,0,.12);z-index:50;min-width:200px;max-width:320px}}

/* ── Info icon tooltip ─────────────────────────────────── */
.info-icon{{cursor:help;color:#94a3b8;font-size:.85em;position:relative;display:inline-block;margin-left:3px}}
.info-icon:hover{{color:#6366f1}}
.info-icon:hover::after{{content:attr(title);position:absolute;bottom:120%;left:50%;transform:translateX(-50%);
  background:#1e293b;color:#f1f5f9;padding:4px 10px;border-radius:6px;font-size:.75rem;white-space:nowrap;
  z-index:20;pointer-events:none;box-shadow:0 2px 8px rgba(0,0,0,.15)}}
</style>
</head>
<body>

<!-- ═══ Header ═══ -->
<div class="hdr">
  <div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap">
    <h1>Results <span id="hdr-span">({years_span} years: {date_start} - {date_end})</span></h1>
    <div style="display:flex;align-items:center;gap:8px;margin-left:auto">
      <select id="quickRange" onchange="applyQuickRange()" style="padding:4px 8px;border:1px solid #cbd5e1;border-radius:6px;font-size:.8rem;color:#334155">
        <option value="">Quick Range</option>
        <option value="1m">Last 1 Month</option>
        <option value="3m">Last 3 Months</option>
        <option value="6m">Last 6 Months</option>
        <option value="ytd">Year to Date</option>
        <option value="1y">Last 1 Year</option>
        <option value="3y">Last 3 Years</option>
        <option value="5y">Last 5 Years</option>
        <option value="10y">Last 10 Years</option>
        <option value="all" selected>All Time</option>
      </select>
      <input type="date" id="dateFrom" value="{date_start}" style="padding:4px 8px;border:1px solid #cbd5e1;border-radius:6px;font-size:.8rem">
      <span style="color:#94a3b8">-</span>
      <input type="date" id="dateTo" value="{date_end}" style="padding:4px 8px;border:1px solid #cbd5e1;border-radius:6px;font-size:.8rem">
      <button onclick="applyDateRange()" style="padding:4px 12px;background:#7c3aed;color:#fff;border:none;border-radius:6px;font-size:.8rem;cursor:pointer">Apply</button>
    </div>
  </div>
  <div class="sub">
    <span class="badge badge-purple">35% TQQQ + 30% BTAL + 15% GLD + 15% XLP + 5% CURE</span>
    <span class="badge badge-green">Annual Rebalance</span>
  </div>
</div>

<!-- ═══ Comparison Statistics Table ═══ -->
<div style="padding:20px 32px 0">
<div class="section-title" style="margin-top:0">Statistics
  <span style="font-size:.75rem;font-weight:400;color:#64748b;margin-left:12px">Initial Investment: {fmt_dollar(start_eq)}</span>
</div>
<div class="tbl-wrap" style="max-height:none">
<table class="tbl" id="statsTable">
<thead><tr>
  <th>Name</th>
  <th class="val">Ending Value</th>
  <th class="val">Cumul. Return</th>
  <th class="val">CAGR</th>
  <th class="val">Max DD</th>
  <th class="val">Avg DD</th>
  <th class="val">Longest DD</th>
  <th class="val">Volatility</th>
  <th class="val">Sharpe</th>
  <th class="val">Sortino</th>
  <th class="val">Calmar</th>
  <th class="val">Ulcer Idx</th>
  <th class="val">UPI</th>
  <th class="val">Beta</th>
</tr></thead>
<tbody>
{stats_table_rows}
</tbody>
</tbody>
</table>
</div>
</div>

<!-- ═══ Tabs ═══ -->
<div class="tab-bar">
  <div class="tab active" onclick="showTab(0,this)">SUMMARY</div>
  <div class="tab" onclick="showTab(1,this)">METRICS</div>
  <div class="tab" onclick="showTab(2,this)">RETURNS</div>
  <div class="tab" onclick="showTab(3,this)">DRAWDOWN</div>
  <div class="tab" onclick="showTab(4,this)">ALLOCATION</div>
  <div class="tab" onclick="showTab(5,this)">REBALANCE LOG</div>
</div>

<div class="content">

<!-- ═══════════════════════════════════════════════════════
     SUMMARY
     ═══════════════════════════════════════════════════════ -->
<div class="panel active" id="p0">
  <div class="section-title">Performance
    <label style="font-size:.75rem;font-weight:400;color:#64748b;margin-left:auto;cursor:pointer;display:flex;align-items:center;gap:4px">
      <input type="checkbox" id="logToggle" onchange="toggleLog()"> Logarithmic scale
    </label>
  </div>
  <div class="card"><div id="ch-equity" style="height:420px"></div></div>

  <div class="section-title">Drawdown</div>
  <div class="card"><div id="ch-dd-summary" style="height:280px"></div></div>

  <div class="section-title">Annual Returns Bar Chart</div>
  <div class="card"><div id="ch-ann-bar" style="height:300px"></div></div>
</div>

<!-- ═══════════════════════════════════════════════════════
     METRICS
     ═══════════════════════════════════════════════════════ -->
<div class="panel" id="p1">
  <div class="section-title">Risk and Return Metrics</div>
  <div class="tbl-wrap"><table class="tbl">
    <thead><tr><th>Metric</th><th class="val">Strategy</th></tr></thead>
    <tbody>{build_metrics_html()}</tbody>
  </table></div>
</div>

<!-- ═══════════════════════════════════════════════════════
     RETURNS
     ═══════════════════════════════════════════════════════ -->
<div class="panel" id="p2">
  <div class="section-title">Annual Returns Histogram</div>
  <div class="card"><div id="ch-hist" style="height:300px"></div></div>

  <div class="grid-2">
    <div>
      <div class="section-title">Summary Statistics (Daily)</div>
      <div class="tbl-wrap"><table class="tbl">
        <thead><tr><th>Statistic</th><th class="val">Value</th></tr></thead>
        <tbody>{build_dist_table()}</tbody>
      </table></div>
    </div>
    <div>
      <div class="section-title">Annual Returns Table</div>
      <div class="tbl-wrap"><table class="tbl">
        <thead><tr>
          <th>Year</th><th class="val">Strategy</th><th class="val">Balance</th>
          <th class="val">SPY</th><th class="val">Balance</th>
        </tr></thead>
        <tbody>{build_annual_table_html()}</tbody>
      </table></div>
    </div>
  </div>
</div>

<!-- ═══════════════════════════════════════════════════════
     DRAWDOWN
     ═══════════════════════════════════════════════════════ -->
<div class="panel" id="p3">
  <div class="section-title">Equity Drawdown</div>
  <div class="card"><div id="ch-dd-full" style="height:400px"></div></div>

  <div class="section-title">Underwater Plot (Rolling Returns %)</div>
  <div class="card"><div id="ch-rolling" style="height:300px"></div></div>
</div>

<!-- ═══════════════════════════════════════════════════════
     ALLOCATION
     ═══════════════════════════════════════════════════════ -->
<div class="panel" id="p4">
  <div class="section-title">Portfolio Allocation Over Time</div>
  <div class="card"><div id="ch-alloc" style="height:420px"></div></div>
</div>

<!-- ═══════════════════════════════════════════════════════
     REBALANCE LOG
     ═══════════════════════════════════════════════════════ -->
<div class="panel" id="p5">
  {log_html}
</div>

</div><!-- /content -->

<!-- ═══════════════════════════════════════════════════════
     JAVASCRIPT
     ═══════════════════════════════════════════════════════ -->
<script>
const L = {{
  paper_bgcolor:'transparent', plot_bgcolor:'#fff',
  font:{{family:'Inter,system-ui,sans-serif',color:'#475569',size:12}},
  xaxis:{{gridcolor:'#f1f5f9',zeroline:false,linecolor:'#e2e8f0',showspikes:true,spikemode:'across',spikethickness:1,spikecolor:'#cbd5e1'}},
  yaxis:{{gridcolor:'#f1f5f9',zeroline:false,linecolor:'#e2e8f0',title:{{standoff:20}}}},
  legend:{{bgcolor:'transparent',bordercolor:'transparent',orientation:'h',y:1.14,x:0.5,xanchor:'center'}},
  margin:{{t:50,r:20,b:50,l:90}},
  hovermode:'closest',
}};
// Layout for charts with custom sorted hover (no native tooltips)
const L_custom = {{...L, hovermode:'x', spikedistance:-1}};
// Layout for charts with native hover (bar charts etc.)
const L_native = {{...L, hovermode:'x unified', hoverlabel:{{bgcolor:'#fff',bordercolor:'#e2e8f0',font:{{color:'#1e293b'}}}}}};
const C = {{responsive:true,displayModeBar:false}};

/* ── Custom sorted hover tooltip ── */
function setupSortedHover(chartId) {{
  const chartDiv = document.getElementById(chartId);
  if (!chartDiv) return;
  let hoverDiv = chartDiv.parentElement.querySelector('.sorted-hover');
  if (!hoverDiv) {{
    hoverDiv = document.createElement('div');
    hoverDiv.className = 'sorted-hover';
    chartDiv.parentElement.style.position = 'relative';
    chartDiv.parentElement.appendChild(hoverDiv);
  }}
  chartDiv.on('plotly_hover', (ev) => {{
    const pts = ev.points;
    if (!pts || !pts.length) return;
    const sorted = [...pts].filter(p => p.y != null && p.data.visible !== 'legendonly')
      .sort((a, b) => {{
        // For drawdown charts (negative values), sort by value ascending (least negative first)
        // For equity charts (positive values), sort descending
        if (a.y < 0 && b.y < 0) return a.y - b.y;  // -5% before -20%
        return b.y - a.y;
      }});
    const isDD = sorted.length > 0 && sorted[0].y <= 0;
    let html = `<div style="font-weight:600;margin-bottom:4px">${{pts[0].x}}</div>`;
    for (const p of sorted) {{
      const c = p.fullData.line?.color || p.fullData.marker?.color || '#888';
      const val = isDD ? p.y.toFixed(2) + '%' : '$' + Math.round(p.y).toLocaleString();
      html += `<div style="display:flex;gap:6px;align-items:center">`
        + `<span style="color:${{c}};font-size:10px">&#9632;</span>`
        + `<span style="flex:1;color:#475569">${{p.data.name}}</span>`
        + `<span style="font-weight:600;font-variant-numeric:tabular-nums">${{val}}</span></div>`;
    }}
    hoverDiv.innerHTML = html;
    hoverDiv.style.display = 'block';
    const rect = chartDiv.getBoundingClientRect();
    const ex = ev.event?.clientX ?? 0;
    const ey = ev.event?.clientY ?? 0;
    let left = ex - rect.left + 15;
    if (left + 260 > rect.width) left = ex - rect.left - 270;
    hoverDiv.style.left = left + 'px';
    hoverDiv.style.top = Math.max(0, ey - rect.top - 20) + 'px';
  }});
  chartDiv.on('plotly_unhover', () => {{ hoverDiv.style.display = 'none'; }});
}}

/* ── Shared data arrays (defined once, referenced everywhere) ── */
const D = {j(eq_dates)};
const V_strat = {j(eq_vals)};
const V_spy   = {j(comp_spy_eq)};
const V_qqq   = {j(comp_qqq_eq)};
const V_bt50  = {j(comp_bt50_eq)};
const DD_strat = {j(dd_strat)};
const DD_spy   = {j(dd_spy)};
const DD_qqq   = {j(dd_qqq)};
const DD_bt50  = {j(dd_bt50)};
const V_t1={j(comp_t1_eq)}, V_t1_25={j(comp_t1_25_eq)}, V_t1_20={j(comp_t1_20_eq)}, V_t1_rv60={j(comp_t1_rv60_eq)};
const V_t2={j(comp_t2_eq)}, V_t2_25={j(comp_t2_25_eq)}, V_t2_20={j(comp_t2_20_eq)};
const DD_t1={j(dd_t1)}, DD_t1_25={j(dd_t1_25)}, DD_t1_20={j(dd_t1_20)}, DD_t1_rv60={j(dd_t1_rv60)};
const DD_t2={j(dd_t2)}, DD_t2_25={j(dd_t2_25)}, DD_t2_20={j(dd_t2_20)};

/* ── DD annotation helpers ── */
function computeDDSpans(dates, vals, i0, i1) {{
  let peak=vals[i0], peakIdx=i0;
  let maxDD=0, maxPeakIdx=i0, maxTroughIdx=i0;
  let longestDays=0, longestStart=i0, longestEnd=i0;
  let curStart=i0, curDays=0;
  for(let i=i0;i<=i1;i++) {{
    if(vals[i]>=peak) {{ peak=vals[i]; peakIdx=i; curDays=0; curStart=i; }}
    const dd=(peak-vals[i])/peak;
    if(dd>0) {{ curDays++; if(curDays>longestDays){{longestDays=curDays;longestStart=curStart;longestEnd=i;}} }}
    if(dd>maxDD) {{ maxDD=dd; maxPeakIdx=peakIdx; maxTroughIdx=i; }}
  }}
  let maxRecov=i1;
  const pv=vals[maxPeakIdx];
  for(let i=maxTroughIdx+1;i<=i1;i++) if(vals[i]>=pv){{maxRecov=i;break;}}
  return {{
    maxDD:(maxDD*100).toFixed(2),
    maxPeakDate:dates[maxPeakIdx],maxTroughDate:dates[maxTroughIdx],maxRecovDate:dates[maxRecov],
    maxPeakVal:vals[maxPeakIdx],maxTroughVal:vals[maxTroughIdx],
    longestStartDate:dates[longestStart],longestEndDate:dates[longestEnd],
    longestYrs:(longestDays/252).toFixed(2),
  }};
}}

let _ddUpdating=false;
function updateDDAnnotations() {{
  if(_ddUpdating) return;
  _ddUpdating=true;
  // Use the CURRENT chart data (which may be rebased)
  const eqDiv=document.getElementById('ch-equity');
  if(!eqDiv||!eqDiv.data||!eqDiv.data[0]) {{ _ddUpdating=false; return; }}
  const dates=eqDiv.data[0].x;
  const vals=eqDiv.data[0].y;
  const s=computeDDSpans(dates,vals,0,vals.length-1);
  Plotly.relayout('ch-equity',{{
    shapes:[
      {{type:'rect',xref:'x',yref:'paper',x0:s.maxPeakDate,x1:s.maxRecovDate,y0:0,y1:1,
        fillcolor:'rgba(239,68,68,0.08)',line:{{width:0}},layer:'below'}},
      {{type:'rect',xref:'x',yref:'paper',x0:s.longestStartDate,x1:s.longestEndDate,y0:0,y1:1,
        fillcolor:'rgba(59,130,246,0.06)',line:{{width:0}},layer:'below'}},
      {{type:'line',xref:'x',yref:'y',x0:s.maxPeakDate,y0:s.maxPeakVal,x1:s.maxTroughDate,y1:s.maxTroughVal,
        line:{{color:'#ef4444',width:2}}}},
    ],
    annotations:[
      {{x:s.maxTroughDate,y:s.maxTroughVal,xref:'x',yref:'y',
        text:'Max DD: -'+s.maxDD+'%',showarrow:true,arrowhead:2,arrowcolor:'#ef4444',
        font:{{size:11,color:'#dc2626'}},bgcolor:'#fff',bordercolor:'#fca5a5',borderpad:3,ax:40,ay:-30}},
      {{x:s.longestEndDate,y:0.02,xref:'x',yref:'paper',
        text:'Longest DD: '+s.longestYrs+' yrs',showarrow:false,
        font:{{size:10,color:'#2563eb'}},bgcolor:'#eff6ff',bordercolor:'#93c5fd',borderpad:3}},
    ]
  }}).then(()=>{{ _ddUpdating=false; }}).catch(()=>{{ _ddUpdating=false; }});
}}

function toggleLog(){{
  const isLog=document.getElementById('logToggle').checked;
  Plotly.relayout('ch-equity',{{'yaxis.type':isLog?'log':'linear'}});
}}

/* ── Lazy chart rendering (only render when tab first shown) ── */
const rendered = new Set();
const ddRange = {_dd_range_json};

function renderChart(id) {{
  if(rendered.has(id)) return;
  rendered.add(id);

  if(id==='ch-equity') {{
    Plotly.newPlot('ch-equity',[
      {{x:D,y:V_strat,name:'Strategy',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#7c3aed',width:2.5}}}},
      {{x:D,y:V_spy,name:'100% SPY',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#f59e0b',width:1.5}}}},
      {{x:D,y:V_qqq,name:'100% QQQ',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#06b6d4',width:1.5}}}},
      {{x:D,y:V_bt50,name:'50%BTAL+50%TQQQ',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#22c55e',width:1.5}}}},
      {{x:D,y:V_t1,name:'T1-RV20-22%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#d946ef',width:1.5}}}},
      {{x:D,y:V_t1_25,name:'T1-RV20-25%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#a855f7',width:1}}}},
      {{x:D,y:V_t1_20,name:'T1-RV20-20%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#ec4899',width:1}}}},
      {{x:D,y:V_t1_rv60,name:'T1-RV60-22%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#14b8a6',width:1.5}}}},
      {{x:D,y:V_t2,name:'T2-22%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#b45309',width:1.5}}}},
      {{x:D,y:V_t2_25,name:'T2-25%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#92400e',width:1}}}},
      {{x:D,y:V_t2_20,name:'T2-20%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#78350f',width:1}}}},
    ],{{...L,yaxis:{{...L.yaxis,title:'Portfolio Value ($)',tickformat:'$,.0f'}}}},C);
    setupSortedHover('ch-equity');
    updateDDAnnotations();
  }}
  else if(id==='ch-dd-summary') {{
    Plotly.newPlot('ch-dd-summary',[
      {{x:D,y:DD_strat,name:'Strategy',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#7c3aed',width:1.5}},fill:'tozeroy',fillcolor:'rgba(124,58,237,0.08)'}},
      {{x:D,y:DD_spy,name:'100% SPY',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#f59e0b',width:1}}}},
      {{x:D,y:DD_qqq,name:'100% QQQ',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#06b6d4',width:1}}}},
      {{x:D,y:DD_bt50,name:'50%BTAL+50%TQQQ',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#22c55e',width:1}}}},
      {{x:D,y:DD_t1,name:'T1-22%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#d946ef',width:1}}}},
      {{x:D,y:DD_t1_25,name:'T1-25%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#a855f7',width:1}}}},
      {{x:D,y:DD_t1_20,name:'T1-20%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#ec4899',width:1}}}},
      {{x:D,y:DD_t1_rv60,name:'T1-RV60',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#14b8a6',width:1}}}},
      {{x:D,y:DD_t2,name:'T2-22%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#b45309',width:1}}}},
      {{x:D,y:DD_t2_25,name:'T2-25%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#92400e',width:1}}}},
      {{x:D,y:DD_t2_20,name:'T2-20%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#78350f',width:1}}}},
    ],{{...L,yaxis:{{...L.yaxis,title:'Drawdown',tickformat:'.1f',ticksuffix:'%',range:ddRange}},margin:{{t:10,r:20,b:40,l:90}}}},C);
    setupSortedHover('ch-dd-summary');
  }}
  else if(id==='ch-ann-bar') {{
    Plotly.newPlot('ch-ann-bar',[
      {{x:{j(ann_years)},y:{j(comp_spy_ann)},name:'100% SPY',type:'bar',marker:{{color:'#f59e0b'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>'}},
      {{x:{j(ann_years)},y:{j(comp_qqq_ann)},name:'100% QQQ',type:'bar',marker:{{color:'#06b6d4'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>'}},
      {{x:{j(ann_years)},y:{j(ann_strat)},name:'Strategy',type:'bar',marker:{{color:'#7c3aed'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>'}},
      {{x:{j(ann_years)},y:{j(comp_t1_25_ann)},name:'T1-RV20-25%',type:'bar',marker:{{color:'#a855f7'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>'}},
      {{x:{j(ann_years)},y:{j(comp_t2_25_ann)},name:'T2-RV20-25%',type:'bar',marker:{{color:'#92400e'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>'}},
      {{x:{j(ann_years)},y:{j(comp_t1_ann)},name:'T1-RV20-22%',type:'bar',marker:{{color:'#d946ef'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>',visible:'legendonly'}},
      {{x:{j(ann_years)},y:{j(comp_t1_20_ann)},name:'T1-RV20-20%',type:'bar',marker:{{color:'#ec4899'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>',visible:'legendonly'}},
      {{x:{j(ann_years)},y:{j(comp_t1_rv60_ann)},name:'T1-RV60-22%',type:'bar',marker:{{color:'#14b8a6'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>',visible:'legendonly'}},
      {{x:{j(ann_years)},y:{j(comp_t2_ann)},name:'T2-RV20-22%',type:'bar',marker:{{color:'#b45309'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>',visible:'legendonly'}},
      {{x:{j(ann_years)},y:{j(comp_t2_20_ann)},name:'T2-RV20-20%',type:'bar',marker:{{color:'#78350f'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>',visible:'legendonly'}},
      {{x:{j(ann_years)},y:{j(comp_bt50_ann)},name:'50%BTAL+50%TQQQ',type:'bar',marker:{{color:'#22c55e'}},hovertemplate:'%{{y:.1f}}%<extra>%{{fullData.name}}</extra>',visible:'legendonly'}},
    ],{{...L,barmode:'group',yaxis:{{...L.yaxis,title:'Return (%)',ticksuffix:'%'}},margin:{{t:50,r:20,b:50,l:90}}}},C);
  }}
  else if(id==='ch-hist') {{
    Plotly.newPlot('ch-hist',[
      {{x:{j(ann_strat)},type:'histogram',name:'Strategy',marker:{{color:'#7c3aed'}},xbins:{{size:5}},opacity:0.8}},
      {{x:{j(ann_bm)},type:'histogram',name:'S&P 500',marker:{{color:'#f59e0b'}},xbins:{{size:5}},opacity:0.6}},
    ],{{...L,barmode:'overlay',xaxis:{{...L.xaxis,title:'Annual Return (%)'}},yaxis:{{...L.yaxis,title:'Frequency'}}}},C);
  }}
  else if(id==='ch-dd-full') {{
    Plotly.newPlot('ch-dd-full',[
      {{x:D,y:DD_strat,name:'Strategy',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#7c3aed',width:1.5}},fill:'tozeroy',fillcolor:'rgba(124,58,237,0.08)'}},
      {{x:D,y:DD_spy,name:'100% SPY',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#f59e0b',width:1}}}},
      {{x:D,y:DD_qqq,name:'100% QQQ',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#06b6d4',width:1}}}},
      {{x:D,y:DD_bt50,name:'50%BTAL+50%TQQQ',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#22c55e',width:1}}}},
      {{x:D,y:DD_t1,name:'T1-22%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#d946ef',width:1}}}},
      {{x:D,y:DD_t1_25,name:'T1-25%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#a855f7',width:1}}}},
      {{x:D,y:DD_t1_20,name:'T1-20%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#ec4899',width:1}}}},
      {{x:D,y:DD_t1_rv60,name:'T1-RV60',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#14b8a6',width:1}}}},
      {{x:D,y:DD_t2,name:'T2-22%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#b45309',width:1}}}},
      {{x:D,y:DD_t2_25,name:'T2-25%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#92400e',width:1}}}},
      {{x:D,y:DD_t2_20,name:'T2-20%',type:'scatter',mode:'lines',hoverinfo:'none',line:{{color:'#78350f',width:1}}}},
    ],{{...L,yaxis:{{...L.yaxis,title:'Drawdown',tickformat:'.1f',ticksuffix:'%',range:ddRange}}}},C);
    setupSortedHover('ch-dd-full');
  }}
  else if(id==='ch-rolling') {{
    const ma=[];
    for(let i=0;i<retVals.length;i++){{
      const s=Math.max(0,i-29);
      const sl=retVals.slice(s,i+1);
      ma.push(sl.reduce((a,b)=>a+b,0)/sl.length);
    }}
    Plotly.newPlot('ch-rolling',[
      {{x:retDates,y:ma,name:'30-day Avg Return',type:'scatter',mode:'lines',hoverinfo:'none',
        line:{{color:'#7c3aed',width:1.5}},fill:'tozeroy',fillcolor:'rgba(124,58,237,0.05)'}},
    ],{{...L,yaxis:{{...L.yaxis,title:'Avg Daily Return (%)',ticksuffix:'%'}},showlegend:false}},C);
  }}
  else if(id==='ch-alloc') {{
    Plotly.newPlot('ch-alloc',[{margin_traces_js}],
      {{...L,yaxis:{{...L.yaxis,title:'Weight (%)',ticksuffix:'%',range:[0,105]}}}},C);
  }}
}}

/* ── Chart IDs per tab panel ── */
const tabCharts = {{
  0: ['ch-equity','ch-dd-summary','ch-ann-bar'],
  1: [],
  2: ['ch-hist'],
  3: ['ch-dd-full','ch-rolling'],
  4: ['ch-alloc'],
}};

const retDates={j(ret_dates)};
const retVals={j(ret_vals)};

/* ── Tab switching with lazy render ── */
const panels=document.querySelectorAll('.panel');
function showTab(idx,el){{
  panels.forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t=>t.classList.remove('active'));
  panels[idx].classList.add('active');
  el.classList.add('active');
  // Lazy render charts for this tab
  (tabCharts[idx]||[]).forEach(id=>{{
    renderChart(id);
    try{{Plotly.Plots.resize(id)}}catch(e){{}}
  }});
}}

// Render initial tab (Summary) on load
requestAnimationFrame(()=>{{ (tabCharts[0]||[]).forEach(renderChart); }});

/* ═══════════════════════════════════════════════════════════════
   TIME RANGE SELECTOR — client-side metric recalculation
   ═══════════════════════════════════════════════════════════════ */

const ALL_D = D;  // full date array reference
const PORTFOLIOS = [
  {{name:'35tqqq+30btal+15gld+15xlp+5cure',color:'#7c3aed',eq:V_strat,dd:DD_strat,bg:'#f5f3ff',dr:{f'{dr_strat:.2f}'} }},
  {{name:'Timing1-RV20-22%',color:'#d946ef',eq:V_t1,dd:DD_t1,bg:'#fdf4ff',dr:0}},
  {{name:'Timing1-RV20-25%',color:'#a855f7',eq:V_t1_25,dd:DD_t1_25,bg:'#faf5ff',dr:0}},
  {{name:'Timing1-RV20-20%',color:'#ec4899',eq:V_t1_20,dd:DD_t1_20,bg:'#fdf2f8',dr:0}},
  {{name:'Timing1-RV60-22%',color:'#14b8a6',eq:V_t1_rv60,dd:DD_t1_rv60,bg:'#f0fdfa',dr:0}},
  {{name:'Timing2-RV20-22%',color:'#b45309',eq:V_t2,dd:DD_t2,bg:'#fef3c7',dr:0}},
  {{name:'Timing2-RV20-25%',color:'#92400e',eq:V_t2_25,dd:DD_t2_25,bg:'#fefce8',dr:0}},
  {{name:'Timing2-RV20-20%',color:'#78350f',eq:V_t2_20,dd:DD_t2_20,bg:'#fffbeb',dr:0}},
  {{name:'100% SPY',color:'#f59e0b',eq:V_spy,dd:DD_spy,bg:'',dr:1}},
  {{name:'100% QQQ',color:'#06b6d4',eq:V_qqq,dd:DD_qqq,bg:'',dr:1}},
  {{name:'50%BTAL+50%TQQQ',color:'#22c55e',eq:V_bt50,dd:DD_bt50,bg:'',dr:{f'{dr_bt50:.2f}'} }},
];
const SPY_IDX = PORTFOLIOS.findIndex(p=>p.name==='100% SPY');

function csRange(d0, d1) {{
  // Find index range in ALL_D for [d0, d1]
  let i0=0, i1=ALL_D.length-1;
  if(d0) for(let i=0;i<ALL_D.length;i++) if(ALL_D[i]>=d0){{i0=i;break;}}
  if(d1) for(let i=ALL_D.length-1;i>=0;i--) if(ALL_D[i]<=d1){{i1=i;break;}}
  return [i0,i1];
}}

function csStats(eq, i0, i1) {{
  const n=i1-i0;
  if(n<2) return {{}};
  const sv=eq[i0], ev=eq[i1];
  const cumRet=(ev/sv-1)*100;
  // Parse dates for years
  const d0=new Date(ALL_D[i0]), d1=new Date(ALL_D[i1]);
  const yrs=(d1-d0)/(365.25*86400000);
  const cagr=yrs>0?((ev/sv)**(1/yrs)-1)*100:0;

  // Daily returns (skip zero-return carry-forward days)
  const rets=[];
  for(let i=i0+1;i<=i1;i++){{
    if(eq[i-1]>0){{
      const r=eq[i]/eq[i-1]-1;
      if(r===0&&eq[i]===eq[i-1]) continue;
      rets.push(r);
    }}
  }}
  const nr=rets.length||1;
  const meanR=rets.reduce((a,b)=>a+b,0)/nr;
  const stdR=Math.sqrt(rets.reduce((a,r)=>a+(r-meanR)**2,0)/nr);
  const vol=stdR*Math.sqrt(252)*100;
  const sharpe=stdR>0?(meanR/stdR)*Math.sqrt(252):0;
  const dsSq=rets.reduce((a,r)=>a+Math.min(r,0)**2,0);
  const dsDev=Math.sqrt(dsSq/nr);
  const sortino=dsDev>0?(meanR/dsDev)*Math.sqrt(252):0;

  // Drawdown with date tracking
  let peak=eq[i0], peakIdx=i0, maxDD=0, maxDDpeakIdx=i0, maxDDtroughIdx=i0;
  let ddDays=0, longestDD=0, longestStart=i0, longestEnd=i0, curStart=i0;
  let ddSum=0, ddCount=0;
  for(let i=i0;i<=i1;i++){{
    if(eq[i]>=peak){{peak=eq[i];peakIdx=i;ddDays=0;curStart=i;}}
    const dd=(eq[i]-peak)/peak*100;
    if(dd<0){{
      ddDays++;ddSum+=Math.abs(dd);ddCount++;
      if(ddDays>longestDD){{longestDD=ddDays;longestStart=curStart;longestEnd=i;}}
    }}
    if(Math.abs(dd)>maxDD){{maxDD=Math.abs(dd);maxDDpeakIdx=peakIdx;maxDDtroughIdx=i;}}
  }}
  const avgDD=ddCount>0?ddSum/ddCount:0;
  const longestYrs=(longestDD/252);
  const calmar=maxDD>0?Math.abs(cagr)/maxDD:0;

  // Ulcer
  let ddSqAll=0;
  peak=eq[i0];
  for(let i=i0;i<=i1;i++){{
    if(eq[i]>=peak)peak=eq[i];
    const dd=(eq[i]-peak)/peak*100;
    ddSqAll+=dd*dd;
  }}
  const ulcer=Math.sqrt(ddSqAll/(i1-i0+1));
  const upi=ulcer>0?cagr/ulcer:0;

  return {{endVal:ev,cumRet,cagr,maxDD,avgDD,longestYrs,vol,sharpe,sortino,calmar,ulcer,upi,
    maxDDstart:ALL_D[maxDDpeakIdx]||'',maxDDend:ALL_D[maxDDtroughIdx]||'',
    longestStart:ALL_D[longestStart]||'',longestEnd:ALL_D[longestEnd]||''}};
}}

function csBeta(eq, bench, i0, i1) {{
  const ra=[], rb=[];
  for(let i=i0+1;i<=i1;i++){{
    if(eq[i-1]>0&&bench[i-1]>0){{
      const a=eq[i]/eq[i-1]-1, b=bench[i]/bench[i-1]-1;
      if(a===0&&b===0) continue;
      ra.push(a); rb.push(b);
    }}
  }}
  if(rb.length<2) return 0;
  const n=rb.length;
  const mb=rb.reduce((a,b)=>a+b,0)/n;
  const ma=ra.reduce((a,b)=>a+b,0)/n;
  const cov=ra.reduce((s,a,i)=>s+(a-ma)*(rb[i]-mb),0)/n;
  const varB=rb.reduce((s,b)=>s+(b-mb)**2,0)/n;
  return varB>0?cov/varB:0;
}}

function fmtD(v){{return '$'+v.toLocaleString('en-US',{{maximumFractionDigits:0}})}}
function fmtP(v,d=2){{return v.toFixed(d)+'%'}}

function rebaseEquity(eq, i0, i1, initial) {{
  // Rebase equity curve so eq[i0] = initial, preserving daily returns
  const scale = initial / (eq[i0] || 1);
  const out = [];
  for (let i = i0; i <= i1; i++) out.push(eq[i] * scale);
  return out;
}}

function rebaseDD(eq, i0, i1) {{
  // Compute drawdown series (%) from equity slice, 0% at top
  let peak = eq[i0];
  const out = [];
  for (let i = i0; i <= i1; i++) {{
    if (eq[i] >= peak) peak = eq[i];
    out.push(peak > 0 ? (eq[i] - peak) / peak * 100 : 0);
  }}
  return out;
}}

function recalcAll(d0, d1) {{
  const [i0, i1] = csRange(d0, d1);
  const dates = ALL_D.slice(i0, i1 + 1);
  const spyEq = PORTFOLIOS[SPY_IDX].eq;
  const initial = 100000;

  // Update header span
  const yrs = (new Date(ALL_D[i1]) - new Date(ALL_D[i0])) / (365.25 * 86400000);
  document.getElementById('hdr-span').textContent =
    '(' + yrs.toFixed(2) + ' years: ' + ALL_D[i0] + ' - ' + ALL_D[i1] + ')';

  // ── Rebase all equity curves to $100K at new start ──
  const rebased = PORTFOLIOS.map(p => rebaseEquity(p.eq, i0, i1, initial));
  const rebasedDD = PORTFOLIOS.map(p => rebaseDD(p.eq, i0, i1));

  // ── Update stats table (use REBASED equity for endVal display) ──
  const tbody = document.querySelector('#statsTable tbody');
  if (!tbody) return;

  let html = '';
  PORTFOLIOS.forEach((p, idx) => {{
    const s = csStats(p.eq, i0, i1);
    // Override endVal with rebased final value
    s.endVal = rebased[idx][rebased[idx].length - 1];
    const beta = idx === SPY_IDX ? 1 : csBeta(p.eq, spyEq, i0, i1);
    const bg = p.bg ? `style="background:${{p.bg}}"` : '';
    html += `<tr ${{bg}}>
      <td style="font-weight:600;color:${{p.color}}">${{p.name}}</td>
      <td class="val">${{fmtD(s.endVal || 0)}}</td>
      <td class="val">${{fmtP(s.cumRet || 0)}}</td>
      <td class="val">${{fmtP(s.cagr || 0)}}</td>
      <td class="val" title="${{s.maxDDstart||''}} to ${{s.maxDDend||''}}" style="cursor:help">-${{fmtP(s.maxDD || 0)}}</td>
      <td class="val">-${{fmtP(s.avgDD || 0)}}</td>
      <td class="val" title="${{s.longestStart||''}} to ${{s.longestEnd||''}}" style="cursor:help">${{(s.longestYrs || 0).toFixed(2)}} yrs</td>
      <td class="val">${{fmtP(s.vol || 0)}}</td>
      <td class="val">${{(s.sharpe || 0).toFixed(2)}}</td>
      <td class="val">${{(s.sortino || 0).toFixed(2)}}</td>
      <td class="val">${{(s.calmar || 0).toFixed(2)}}</td>
      <td class="val">${{(s.ulcer || 0).toFixed(2)}}</td>
      <td class="val">${{(s.upi || 0).toFixed(2)}}</td>
      <td class="val">${{beta.toFixed(2)}}</td>
    </tr>`;
  }});
  tbody.innerHTML = html;

  // ── Rebuild Performance chart with rebased data ──
  if (rendered.has('ch-equity')) {{
    const eqDiv = document.getElementById('ch-equity');
    const traces = eqDiv.data;
    for (let t = 0; t < Math.min(traces.length, PORTFOLIOS.length); t++) {{
      traces[t].x = dates;
      traces[t].y = rebased[t];
    }}
    const isLog = document.getElementById('logToggle').checked;
    const nl = JSON.parse(JSON.stringify(eqDiv.layout));
    nl.yaxis.autorange = true;
    nl.yaxis.type = isLog ? 'log' : 'linear';
    nl.xaxis.autorange = true;
    delete nl.shapes; delete nl.annotations;
    Plotly.react('ch-equity', traces, nl);
    _ddUpdating = false;
    updateDDAnnotations();
  }}

  // ── Rebuild Drawdown charts with rebased DD ──
  function updateDDChart(chartId) {{
    if (!rendered.has(chartId)) return;
    const div = document.getElementById(chartId);
    const traces = div.data;
    for (let t = 0; t < Math.min(traces.length, PORTFOLIOS.length); t++) {{
      traces[t].x = dates;
      traces[t].y = rebasedDD[t];
    }}
    let minDD = 0;
    rebasedDD.forEach(dd => {{ for(let i=0;i<dd.length;i++) if(dd[i]<minDD) minDD=dd[i]; }});
    const nl = JSON.parse(JSON.stringify(div.layout));
    nl.yaxis.range = [minDD * 1.05, 2];
    nl.xaxis.autorange = true;
    Plotly.react(chartId, traces, nl);
  }}
  updateDDChart('ch-dd-summary');
  updateDDChart('ch-dd-full');
}}

function applyDateRange() {{
  const d0=document.getElementById('dateFrom').value;
  const d1=document.getElementById('dateTo').value;
  document.getElementById('quickRange').value='';
  recalcAll(d0,d1);
}}

function applyQuickRange() {{
  const v=document.getElementById('quickRange').value;
  if(!v) return;
  const endDate=ALL_D[ALL_D.length-1];
  const end=new Date(endDate);
  let start;
  if(v==='all'){{
    document.getElementById('dateFrom').value=ALL_D[0];
    document.getElementById('dateTo').value=endDate;
    recalcAll(null,null);
    return;
  }}
  else if(v==='ytd') start=new Date(end.getFullYear(),0,1);
  else if(v==='1m'){{start=new Date(end);start.setMonth(start.getMonth()-1);}}
  else if(v==='3m'){{start=new Date(end);start.setMonth(start.getMonth()-3);}}
  else if(v==='6m'){{start=new Date(end);start.setMonth(start.getMonth()-6);}}
  else if(v==='1y'){{start=new Date(end);start.setFullYear(start.getFullYear()-1);}}
  else if(v==='3y'){{start=new Date(end);start.setFullYear(start.getFullYear()-3);}}
  else if(v==='5y'){{start=new Date(end);start.setFullYear(start.getFullYear()-5);}}
  else if(v==='10y'){{start=new Date(end);start.setFullYear(start.getFullYear()-10);}}
  const d0=start.toISOString().slice(0,10);
  document.getElementById('dateFrom').value=d0;
  document.getElementById('dateTo').value=endDate;
  recalcAll(d0,endDate);
}}
</script>
</body>
</html>
"""

# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------
output_html.write_text(html, encoding="utf-8")
print(f"Report written to: {output_html}")
print(f"Open in browser:   open '{output_html}'")
