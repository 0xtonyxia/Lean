"""
Strategy: 35% TQQQ + 30% BTAL + 15% GLD + 15% XLP + 5% CURE
Rebalancing: Annual (first trading day of each calendar year)
Backtest window: 2011-09-14 → 2026-03-18
  (BTAL is the latest-listing ETF, IPO 2011-09-13)
"""

from AlgorithmImports import *


class TQQQPortfolioStrategy(QCAlgorithm):

    # Target weights (must sum to 1.0)
    WEIGHTS = {
        "TQQQ": 0.35,
        "BTAL": 0.30,
        "GLD":  0.15,
        "XLP":  0.15,
        "CURE": 0.05,
    }

    def initialize(self):
        self.set_start_date(2011, 9, 14)
        self.set_end_date(2026, 4, 6)
        self.set_cash(100_000)

        # Add securities at daily resolution
        for ticker in self.WEIGHTS:
            equity = self.add_equity(ticker, Resolution.DAILY)
            equity.set_data_normalization_mode(DataNormalizationMode.RAW)

        # Benchmark: use SPY at daily resolution (hourly data may be stale/missing)
        spy = self.add_equity("SPY", Resolution.DAILY)
        spy.set_data_normalization_mode(DataNormalizationMode.RAW)
        self.set_benchmark("SPY")

        # Rebalance on the first trading day of every year, 30 min after open
        self.schedule.on(
            self.date_rules.year_start(list(self.WEIGHTS.keys())[0]),
            self.time_rules.after_market_open(list(self.WEIGHTS.keys())[0], 30),
            self.rebalance,
        )

        # Track state
        self._last_rebalance = None
        self._initial_invested = False

    def rebalance(self):
        """Set holdings to target weights."""
        for ticker in self.WEIGHTS:
            if not self.securities[ticker].has_data:
                return

        for ticker, weight in self.WEIGHTS.items():
            self.set_holdings(ticker, weight)

        self._last_rebalance = self.time
        self._initial_invested = True
        self.log(f"Rebalanced on {self.time.date()}  "
                 f"Portfolio value: ${self.portfolio.total_portfolio_value:,.2f}")

    def on_data(self, data: Slice):
        # First-day entry: invest as soon as all securities have data
        if not self._initial_invested:
            self.rebalance()

    def on_end_of_algorithm(self):
        self.log("=== Final Portfolio ===")
        for ticker, weight in self.WEIGHTS.items():
            holding = self.portfolio[ticker]
            self.log(
                f"  {ticker}: {holding.quantity:.0f} shares @ "
                f"${holding.price:.2f}  "
                f"Value: ${holding.holdings_value:,.2f}"
            )
        self.log(f"  Total value: ${self.portfolio.total_portfolio_value:,.2f}")
        self.log(f"  Last rebalance: {self._last_rebalance}")
