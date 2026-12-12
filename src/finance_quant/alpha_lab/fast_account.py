"""Fast daily TopkDropout reward under the calibrated legacy accounting profile."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from finance_quant.application.real_workflow import adjusted_quotes
from finance_quant.research.execution_policy import ExecutionCosts
from finance_quant.research.performance import RISK_FREE_RATE, DailyNav, daily_nav


@dataclass(frozen=True)
class Episode:
    performance: DailyNav
    turnover: float
    total_cost: float
    equity: np.ndarray
    average_invested: float | None = None

    @property
    def net(self):
        return self.performance.metrics["total_return"]

    @property
    def annual(self):
        return self.performance.metrics["annualized_return"]

    @property
    def sharpe(self):
        return self.performance.metrics["sharpe_ratio"]

    @property
    def log_payoff(self):
        return self.performance.log_payoff


@dataclass
class ReplayTrace:
    """Optional reconciliation detail. Normal reward batches allocate no ledgers."""

    trades: list[tuple[str, str, str, float, float, float]] = field(default_factory=list)
    positions: dict[tuple[str, str], float] = field(default_factory=dict)


class MarketTape:
    """Read-only day-by-stock execution arrays using Qlib's quote precision."""

    def __init__(
        self, market, benchmark, sessions, instruments, portfolio, *, board_aware=False, risk_free_rate=RISK_FREE_RATE
    ):
        assert portfolio["cost_mode"] == "legacy" and portfolio["rebalance_frequency"] == "daily"
        assert portfolio["n_drop"] == 1
        assert portfolio["initial_cash"] == 100000  # Configured lot/order bounds are far above this account.
        quotes = adjusted_quotes(market, benchmark)
        quotes = quotes[quotes.instrument.isin(instruments)].set_index(["date", "instrument"]).sort_index()
        if board_aware:
            quotes = quotes.reindex(pd.MultiIndex.from_product([sessions, instruments], names=quotes.index.names))
        index = quotes.index
        assert index.is_unique and len(index) == len(sessions) * len(instruments)
        assert tuple(index.unique("date")) == tuple(sessions)
        assert tuple(index.unique("instrument")) == instruments
        shape = (len(sessions), len(instruments))
        arrays = {
            name: quotes[name].to_numpy(dtype=np.float32).reshape(shape)
            for name in ("open", "close", "factor", "up_limit", "down_limit", "volume")
        }
        self.open = arrays["open"].astype(np.float64)
        self.close = arrays["close"].astype(np.float64)
        self.factor = arrays["factor"].astype(np.float64)
        # Fills use Qlib's float32 exchange factor. Position exports use the
        # original quote factor. Both reports present shares, not adjusted units.
        self.position_factor = quotes["factor"].to_numpy(dtype=float).reshape(shape)
        self.can_buy = (arrays["volume"] > 0) & (arrays["open"] < arrays["up_limit"] - 0.0001)
        self.can_sell = (arrays["volume"] > 0) & (arrays["open"] > arrays["down_limit"] + 0.0001)
        if board_aware:
            available = quotes["execution_available"].eq(True).to_numpy().reshape(shape) & (arrays["volume"] > 0)
            limited = quotes["has_daily_price_limit"].eq(True).to_numpy().reshape(shape)
            self.can_buy = available & (~limited | (self.open < arrays["up_limit"].astype(float) - 1e-7))
            self.can_sell = available & (~limited | (self.open > arrays["down_limit"].astype(float) + 1e-7))
            assert ((self.open > 0) & (self.close > 0) & (self.factor > 0))[available].all()
        else:
            assert (self.open > 0).all() and (self.close > 0).all() and (self.factor > 0).all()
        self.star = frozenset(
            i for i, instrument in enumerate(instruments) if board_aware and instrument.startswith("SH688")
        )
        self.dates = sessions.strftime("%Y-%m-%d").tolist()
        self.instruments = instruments
        self.topk = portfolio["topk"]
        self.initial_cash = portfolio["initial_cash"]
        self.risk = portfolio["risk_degree"]
        self.costs = ExecutionCosts.from_config(portfolio)
        self.risk_free_rate = risk_free_rate

    def replay(
        self,
        predictions,
        first_signal,
        last_execution,
        *,
        exact_ties=True,
        track_exposure=False,
        trace: ReplayTrace | None = None,
    ):
        """Each signal uses the prior close and executes at the following open."""
        assert last_execution - first_signal == len(predictions)
        stocks = predictions.shape[1]
        valid = np.isfinite(predictions)
        if valid.sum(axis=1).min() < 2:
            return None
        # Pandas descending sort reverses both the input and output of its argsort.
        # Rank transforms are monotone; ties use Qlib's equally scored order.
        sortable = np.where(valid, predictions, -np.inf)
        order = stocks - 1 - np.argsort(sortable[:, ::-1], axis=1, kind="quicksort")[:, ::-1]
        ranks = order.tolist()
        rerank: np.ndarray = np.zeros(len(order), dtype=bool)
        if exact_ties:
            sorted_scores = np.take_along_axis(sortable, order, axis=1)
            rerank = ((sorted_scores[:, :-1] == sorted_scores[:, 1:]) & np.isfinite(sorted_scores[:, 1:])).any(axis=1)
        valid_counts = valid.sum(axis=1).tolist()
        cash = self.initial_cash
        holdings: dict[int, float] = {}
        nav = [cash]
        turnover = 0.0
        fees = 0.0
        invested = 0.0
        for local, day in enumerate(range(first_signal + 1, last_execution + 1)):
            pre_trade_holdings = len(holdings)
            target_new = self.topk + 1 - pre_trade_holdings
            scores = sortable[local]
            if rerank[local]:
                available = np.array(
                    [stock for stock in np.flatnonzero(valid[local]) if stock not in holdings], dtype=np.intp
                )
                reverse = available[::-1]
                today = reverse[np.argsort(scores[reverse], kind="quicksort")[::-1]].tolist()[:target_new]
            else:
                cutoff = min(valid_counts[local], target_new + pre_trade_holdings)
                today = [stock for stock in ranks[local][:cutoff] if stock not in holdings][:target_new]
            combination = sorted(set(holdings).union(today))
            # The same descending quicksort on the combined label-sorted index as the native strategy.
            sell = []
            if combination:
                worst = combination[int(np.argmin(scores[combination]))]
                if exact_ties:
                    worst = next(stock for stock in reversed(combination) if scores[stock] == scores[worst])
                if worst in holdings:
                    sell.append(worst)
            buy = today[: len(sell) + self.topk - pre_trade_holdings]
            traded_value = 0.0
            for stock in sell:
                if self.can_sell[day, stock]:
                    amount = holdings.pop(stock)
                    value = amount * self.open[day, stock]
                    cost = self.costs.breakdown(value, True, self.dates[day])["total"]
                    if trace is not None:
                        trace.trades.append(
                            (
                                self.dates[day],
                                self.instruments[stock],
                                "sell",
                                amount * self.factor[day, stock],
                                value,
                                cost,
                            )
                        )
                    cash += value - cost
                    fees += cost
                    traded_value += value
            budget = cash * self.risk / len(buy) if buy else 0.0
            for stock in buy:
                if not self.can_buy[day, stock]:
                    continue
                price, factor = self.open[day, stock], self.factor[day, stock]
                amount = self._buy_amount(stock, budget / price, factor)
                value = amount * price
                cost = self.costs.breakdown(value, False, self.dates[day])["total"]
                if value + cost > cash:
                    max_value = self.costs.max_buy_value(cash, self.dates[day])
                    amount = self._buy_amount(stock, max_value / price, factor)
                    value = amount * price
                    cost = self.costs.breakdown(value, False, self.dates[day])["total"]
                if amount > 0 and value + cost <= cash + 1e-7:
                    if trace is not None:
                        trace.trades.append(
                            (self.dates[day], self.instruments[stock], "buy", amount * factor, value, cost)
                        )
                    holdings[stock] = amount
                    cash -= value + cost
                    fees += cost
                    traded_value += value
            if trace is not None:
                for stock, amount in holdings.items():
                    trace.positions[self.dates[day], self.instruments[stock]] = (
                        amount * self.position_factor[day, stock]
                    )
            turnover += traded_value / nav[-1]
            nav.append(cash + sum(amount * self.close[day, stock] for stock, amount in holdings.items()))
            if track_exposure and nav[-1] > 0:
                invested += (nav[-1] - cash) / nav[-1]
        equity = np.asarray(nav, dtype=np.float64) / self.initial_cash
        performance = daily_nav(equity, self.risk_free_rate)
        if performance is None or equity[-1] <= 0:
            return None
        days = len(performance.returns)
        return Episode(
            performance,
            turnover / days,
            fees,
            equity,
            invested / days if track_exposure else None,
        )

    def _buy_amount(self, stock, amount, factor):
        if stock in self.star:
            shares = min(100_000, math.floor(amount * factor + 1e-4))
            return shares / factor if shares >= 200 else 0.0
        return ((amount * factor + 0.1) // 100) * 100 / factor
