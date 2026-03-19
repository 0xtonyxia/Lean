#!/usr/bin/env python3.11
"""
Generate an interactive HTML backtest report from Lean's JSON output.

Usage:
    python3.11 generate_report.py [results_json] [output_html]

Defaults:
    results_json : Launcher/TQQQPortfolioStrategy.json
    output_html  : Launcher/TQQQPortfolioStrategy-report.html
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER  = REPO_ROOT / "Launcher"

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

# ---------------------------------------------------------------------------
# Parse chart series helpers
# ---------------------------------------------------------------------------
def ts_to_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")

def extract_xy(series_data: dict, key: str):
    """Return (dates, values) from a [timestamp, value] series."""
    pts = series_data.get(key, {}).get("values", [])
    dates  = [ts_to_iso(p[0]) for p in pts]
    values = [p[1] for p in pts]
    return dates, values

def extract_ohlc(series_data: dict, key: str):
    """Return (dates, close) from a [timestamp, o, h, l, c] equity series."""
    pts = series_data.get(key, {}).get("values", [])
    dates  = [ts_to_iso(p[0]) for p in pts]
    closes = [p[4] if len(p) >= 5 else p[1] for p in pts]
    return dates, closes

# ---------------------------------------------------------------------------
# Equity & benchmark
# ---------------------------------------------------------------------------
eq_series  = charts["Strategy Equity"]["series"]
eq_dates, eq_vals = extract_ohlc(eq_series, "Equity")

bm_series  = charts["Benchmark"]["series"]
bm_dates, bm_vals = extract_xy(bm_series, "Benchmark")

# Normalise benchmark to same starting value
if bm_vals and eq_vals:
    bm_scale = eq_vals[0] / bm_vals[0]
    bm_vals  = [v * bm_scale for v in bm_vals]

# ---------------------------------------------------------------------------
# Drawdown
# ---------------------------------------------------------------------------
dd_series = charts["Drawdown"]["series"]
dd_dates, dd_vals = extract_xy(dd_series, "Equity Drawdown")
dd_vals = [v * 100 for v in dd_vals]   # → percent

# ---------------------------------------------------------------------------
# Annual returns
# ---------------------------------------------------------------------------
def annual_returns(dates, values):
    """Compute calendar-year returns from equity curve."""
    by_year = {}
    for d, v in zip(dates, values):
        yr = d[:4]
        by_year.setdefault(yr, []).append(v)
    years, rets = [], []
    prev = None
    for yr in sorted(by_year):
        start = by_year[yr][0]
        end   = by_year[yr][-1]
        if prev is not None:
            rets.append(round((end / prev - 1) * 100, 2))
        else:
            rets.append(round((end / start - 1) * 100, 2))
        years.append(yr)
        prev = end
    return years, rets

ann_years, ann_rets = annual_returns(eq_dates, eq_vals)
ann_colors = ["#16a34a" if r >= 0 else "#dc2626" for r in ann_rets]

# ---------------------------------------------------------------------------
# Portfolio margin (weights over time)
# ---------------------------------------------------------------------------
margin_series = charts.get("Portfolio Margin", {}).get("series", {})
tickers_in_margin = list(margin_series.keys())
margin_dates = None
margin_traces = {}
for ticker in tickers_in_margin:
    dates_t, vals_t = extract_xy(margin_series, ticker)
    if margin_dates is None and dates_t:
        margin_dates = dates_t
    margin_traces[ticker] = vals_t

# ---------------------------------------------------------------------------
# Orders (fills only)
# ---------------------------------------------------------------------------
fills = [o for o in orders_list if o.get("status") == "filled"]
fill_dates  = [ts_to_iso(o["time"]) for o in fills]
fill_syms   = [o.get("symbolValue", o.get("symbol", "")) for o in fills]
fill_qty    = [o.get("fillQuantity", 0) for o in fills]
fill_px     = [o.get("fillPrice", 0) for o in fills]
fill_dir    = [o.get("direction", "") for o in fills]
fill_colors = ["#16a34a" if d == "buy" else "#dc2626" for d in fill_dir]
fill_text   = [f"{d.upper()} {sym}<br>{abs(q):.0f} @ ${p:.2f}"
               for d, sym, q, p in zip(fill_dir, fill_syms, fill_qty, fill_px)]

# ---------------------------------------------------------------------------
# Statistics table rows
# ---------------------------------------------------------------------------
STAT_ROWS = [
    ("Net Profit",               statistics.get("Net Profit", "")),
    ("CAGR",                     statistics.get("Compounding Annual Return", "")),
    ("Sharpe Ratio",             statistics.get("Sharpe Ratio", "")),
    ("Sortino Ratio",            statistics.get("Sortino Ratio", "")),
    ("Max Drawdown",             statistics.get("Drawdown", "")),
    ("Drawdown Recovery (days)", statistics.get("Drawdown Recovery", "")),
    ("Win Rate",                 statistics.get("Win Rate", "")),
    ("Loss Rate",                statistics.get("Loss Rate", "")),
    ("Avg Win",                  statistics.get("Average Win", "")),
    ("Avg Loss",                 statistics.get("Average Loss", "")),
    ("Profit-Loss Ratio",        statistics.get("Profit-Loss Ratio", "")),
    ("Alpha",                    statistics.get("Alpha", "")),
    ("Beta",                     statistics.get("Beta", "")),
    ("Annual Std Dev",           statistics.get("Annual Standard Deviation", "")),
    ("Information Ratio",        statistics.get("Information Ratio", "")),
    ("Tracking Error",           statistics.get("Tracking Error", "")),
    ("Total Orders",             statistics.get("Total Orders", "")),
    ("Total Fees",               statistics.get("Total Fees", "")),
    ("Portfolio Turnover",       statistics.get("Portfolio Turnover", "")),
    ("Start Equity",             f"${float(statistics.get('Start Equity','0')):,.2f}"),
    ("End Equity",               f"${float(statistics.get('End Equity','0')):,.2f}"),
]

stat_rows_html = "\n".join(
    f'<tr><td class="stat-label">{label}</td><td class="stat-value">{val}</td></tr>'
    for label, val in STAT_ROWS
)

# ---------------------------------------------------------------------------
# Embed data as JSON for Plotly
# ---------------------------------------------------------------------------
def j(obj):
    return json.dumps(obj)

ticker_colors = {
    "TQQQ": "#6366f1",
    "BTAL": "#f97316",
    "GLD":  "#eab308",
    "XLP":  "#22c55e",
    "CURE": "#ec4899",
}
def tc(t):
    return ticker_colors.get(t.replace(" ", ""), "#94a3b8")

margin_traces_js = ""
for t, vals in margin_traces.items():
    color = tc(t)
    margin_traces_js += f"""
        {{
            x: {j(margin_dates)},
            y: {j(vals)},
            name: {j(t)},
            type: 'scatter',
            mode: 'lines',
            stackgroup: 'one',
            line: {{width: 0}},
            fillcolor: {j(color)},
        }},"""

# ---------------------------------------------------------------------------
# HTML template
# ---------------------------------------------------------------------------
html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>TQQQ Portfolio Strategy — Backtest Report</title>
<script src="https://cdn.plot.ly/plotly-2.32.0.min.js"></script>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
         background: #0f172a; color: #e2e8f0; }}

  /* Header */
  .header {{ background: #1e293b; border-bottom: 1px solid #334155;
             padding: 24px 32px; display: flex; align-items: center; gap: 32px; flex-wrap: wrap; }}
  .header h1 {{ font-size: 1.4rem; font-weight: 700; color: #f1f5f9; }}
  .header .sub {{ color: #94a3b8; font-size: 0.85rem; margin-top: 4px; }}

  /* KPI chips */
  .kpis {{ display: flex; gap: 16px; flex-wrap: wrap; margin-left: auto; }}
  .kpi {{ background: #0f172a; border: 1px solid #334155; border-radius: 10px;
          padding: 10px 18px; text-align: center; min-width: 110px; }}
  .kpi-val {{ font-size: 1.25rem; font-weight: 700; }}
  .kpi-label {{ font-size: 0.72rem; color: #94a3b8; margin-top: 2px; }}
  .green {{ color: #4ade80; }}
  .red   {{ color: #f87171; }}
  .blue  {{ color: #60a5fa; }}
  .amber {{ color: #fbbf24; }}

  /* Tabs */
  .tab-bar {{ background: #1e293b; border-bottom: 1px solid #334155;
              display: flex; gap: 0; padding: 0 32px; }}
  .tab {{ padding: 14px 20px; cursor: pointer; font-size: 0.875rem; color: #94a3b8;
          border-bottom: 2px solid transparent; transition: all .15s; }}
  .tab:hover {{ color: #e2e8f0; }}
  .tab.active {{ color: #60a5fa; border-bottom-color: #60a5fa; }}

  /* Content */
  .content {{ padding: 28px 32px; max-width: 1400px; margin: 0 auto; }}
  .panel {{ display: none; }}
  .panel.active {{ display: block; }}

  /* Charts */
  .chart-card {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px;
                 padding: 20px; margin-bottom: 20px; }}
  .chart-title {{ font-size: 0.9rem; font-weight: 600; color: #cbd5e1; margin-bottom: 12px; }}

  /* Stats table */
  .stats-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 16px; }}
  .stats-table {{ background: #1e293b; border: 1px solid #334155; border-radius: 12px;
                  overflow: hidden; }}
  .stats-table table {{ width: 100%; border-collapse: collapse; }}
  .stats-table td {{ padding: 10px 16px; font-size: 0.875rem; border-bottom: 1px solid #1e293b; }}
  .stats-table tr:last-child td {{ border-bottom: none; }}
  .stats-table tr:nth-child(even) {{ background: #0f172a44; }}
  .stat-label {{ color: #94a3b8; width: 60%; }}
  .stat-value {{ color: #e2e8f0; font-weight: 600; text-align: right; }}

  /* Allocation legend */
  .alloc-legend {{ display: flex; gap: 16px; flex-wrap: wrap; margin-bottom: 12px; }}
  .alloc-chip {{ display: flex; align-items: center; gap: 6px; font-size: 0.8rem; }}
  .alloc-dot {{ width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }}
</style>
</head>
<body>

<!-- Header -->
<div class="header">
  <div>
    <h1>TQQQ Portfolio Strategy</h1>
    <div class="sub">
      35% TQQQ &nbsp;·&nbsp; 30% BTAL &nbsp;·&nbsp; 15% GLD &nbsp;·&nbsp; 15% XLP &nbsp;·&nbsp; 5% CURE
      &nbsp;&nbsp;|&nbsp;&nbsp;
      Annual Rebalance &nbsp;·&nbsp;
      {eq_dates[0] if eq_dates else ''} → {eq_dates[-1] if eq_dates else ''}
    </div>
  </div>
  <div class="kpis">
    <div class="kpi"><div class="kpi-val green">{statistics.get("Net Profit","")}</div><div class="kpi-label">Net Profit</div></div>
    <div class="kpi"><div class="kpi-val green">{statistics.get("Compounding Annual Return","")}</div><div class="kpi-label">CAGR</div></div>
    <div class="kpi"><div class="kpi-val blue">{statistics.get("Sharpe Ratio","")}</div><div class="kpi-label">Sharpe</div></div>
    <div class="kpi"><div class="kpi-val amber">{statistics.get("Drawdown","")}</div><div class="kpi-label">Max Drawdown</div></div>
    <div class="kpi"><div class="kpi-val blue">{rt_stats.get("Equity","")}</div><div class="kpi-label">End Equity</div></div>
  </div>
</div>

<!-- Tabs -->
<div class="tab-bar">
  <div class="tab active" onclick="showTab(0, this)">Equity Curve</div>
  <div class="tab" onclick="showTab(1, this)">Drawdown</div>
  <div class="tab" onclick="showTab(2, this)">Annual Returns</div>
  <div class="tab" onclick="showTab(3, this)">Allocation</div>
  <div class="tab" onclick="showTab(4, this)">Orders</div>
  <div class="tab" onclick="showTab(5, this)">Statistics</div>
</div>

<div class="content">

  <!-- Panel 0: Equity Curve -->
  <div class="panel active" id="panel-0">
    <div class="chart-card">
      <div class="chart-title">Strategy Equity vs SPY Benchmark (normalised to $100,000 start)</div>
      <div id="chart-equity" style="height:460px;"></div>
    </div>
  </div>

  <!-- Panel 1: Drawdown -->
  <div class="panel" id="panel-1">
    <div class="chart-card">
      <div class="chart-title">Equity Drawdown (%)</div>
      <div id="chart-drawdown" style="height:400px;"></div>
    </div>
  </div>

  <!-- Panel 2: Annual Returns -->
  <div class="panel" id="panel-2">
    <div class="chart-card">
      <div class="chart-title">Annual Returns (%)</div>
      <div id="chart-annual" style="height:400px;"></div>
    </div>
  </div>

  <!-- Panel 3: Allocation -->
  <div class="panel" id="panel-3">
    <div class="chart-card">
      <div class="chart-title">Portfolio Allocation Over Time (% of portfolio)</div>
      <div id="chart-alloc" style="height:420px;"></div>
    </div>
  </div>

  <!-- Panel 4: Orders -->
  <div class="panel" id="panel-4">
    <div class="chart-card">
      <div class="chart-title">Equity Curve with Trade Events</div>
      <div id="chart-orders" style="height:420px;"></div>
    </div>
  </div>

  <!-- Panel 5: Statistics -->
  <div class="panel" id="panel-5">
    <div class="stats-grid">
      <div class="stats-table">
        <table>
          {stat_rows_html}
        </table>
      </div>
    </div>
  </div>

</div><!-- /content -->

<script>
const LAYOUT_BASE = {{
  paper_bgcolor: 'transparent',
  plot_bgcolor:  '#0f172a',
  font:  {{ color: '#94a3b8', size: 12 }},
  xaxis: {{ gridcolor: '#1e3a5f', zeroline: false, linecolor: '#334155' }},
  yaxis: {{ gridcolor: '#1e3a5f', zeroline: false, linecolor: '#334155' }},
  legend: {{ bgcolor: 'transparent', bordercolor: 'transparent' }},
  margin: {{ t: 20, r: 20, b: 50, l: 70 }},
  hovermode: 'x unified',
  hoverlabel: {{ bgcolor: '#1e293b', bordercolor: '#334155', font: {{ color: '#e2e8f0' }} }},
}};

const CONFIG = {{ responsive: true, displayModeBar: true, displaylogo: false }};

// --- Equity Curve ---
Plotly.newPlot('chart-equity', [
  {{
    x: {j(eq_dates)},
    y: {j(eq_vals)},
    name: 'Strategy',
    type: 'scatter',
    mode: 'lines',
    line: {{ color: '#60a5fa', width: 2 }},
    fill: 'tonexty',
    fillcolor: 'rgba(96,165,250,0.06)',
  }},
  {{
    x: {j(bm_dates)},
    y: {j(bm_vals)},
    name: 'SPY (normalised)',
    type: 'scatter',
    mode: 'lines',
    line: {{ color: '#f97316', width: 1.5, dash: 'dot' }},
  }},
], {{...LAYOUT_BASE,
  yaxis: {{ ...LAYOUT_BASE.yaxis, title: 'Portfolio Value ($)', tickformat: '$,.0f' }},
}}, CONFIG);

// --- Drawdown ---
Plotly.newPlot('chart-drawdown', [
  {{
    x: {j(dd_dates)},
    y: {j(dd_vals)},
    name: 'Drawdown',
    type: 'scatter',
    mode: 'lines',
    line: {{ color: '#f87171', width: 1.5 }},
    fill: 'tozeroy',
    fillcolor: 'rgba(248,113,113,0.15)',
  }},
], {{...LAYOUT_BASE,
  yaxis: {{ ...LAYOUT_BASE.yaxis, title: 'Drawdown (%)', autorange: 'reversed',
            tickformat: '.1f', ticksuffix: '%' }},
}}, CONFIG);

// --- Annual Returns ---
Plotly.newPlot('chart-annual', [
  {{
    x: {j(ann_years)},
    y: {j(ann_rets)},
    name: 'Annual Return',
    type: 'bar',
    marker: {{ color: {j(ann_colors)} }},
    text: {j([f"{r:+.1f}%" for r in ann_rets])},
    textposition: 'outside',
    textfont: {{ size: 11 }},
  }},
], {{...LAYOUT_BASE,
  yaxis: {{ ...LAYOUT_BASE.yaxis, title: 'Return (%)', ticksuffix: '%' }},
  showlegend: false,
}}, CONFIG);

// --- Allocation ---
Plotly.newPlot('chart-alloc', [
  {margin_traces_js}
], {{...LAYOUT_BASE,
  yaxis: {{ ...LAYOUT_BASE.yaxis, title: 'Weight (%)', ticksuffix: '%', range: [0, 105] }},
  showlegend: true,
}}, CONFIG);

// --- Orders on equity ---
Plotly.newPlot('chart-orders', [
  {{
    x: {j(eq_dates)},
    y: {j(eq_vals)},
    name: 'Equity',
    type: 'scatter',
    mode: 'lines',
    line: {{ color: '#60a5fa', width: 2 }},
  }},
  {{
    x: {j(fill_dates)},
    y: (function() {{
      // Snap fill marker to equity curve value on that date
      const eqMap = {{}};
      {j(eq_dates)}.forEach((d,i) => eqMap[d] = {j(eq_vals)}[i]);
      return {j(fill_dates)}.map(d => eqMap[d] ?? null);
    }})(),
    name: 'Trades',
    type: 'scatter',
    mode: 'markers',
    marker: {{
      color: {j(fill_colors)},
      size: 8,
      symbol: 'circle',
      line: {{ width: 1, color: '#0f172a' }},
    }},
    text: {j(fill_text)},
    hoverinfo: 'text+x',
  }},
], {{...LAYOUT_BASE,
  yaxis: {{ ...LAYOUT_BASE.yaxis, title: 'Portfolio Value ($)', tickformat: '$,.0f' }},
}}, CONFIG);

// --- Tab switching ---
const panels = document.querySelectorAll('.panel');
function showTab(idx, el) {{
  panels.forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  panels[idx].classList.add('active');
  el.classList.add('active');
  // Relayout so Plotly fills the container after display:block
  ['chart-equity','chart-drawdown','chart-annual','chart-alloc','chart-orders']
    .forEach(id => {{ try {{ Plotly.Plots.resize(id); }} catch(e) {{}} }});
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
