"""Fast daily TopkDropout reward under the calibrated legacy accounting profile."""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from finance_quant.application.real_workflow import adjusted_quotes
from finance_quant.research.performance import RISK_FREE_RATE, TRADING_DAYS

MIN_OUTCOME_DAYS = 5


@dataclass(frozen=True)
class Episode:
    net: float
    sharpe: float | None
    annual: float
    log_payoff: float | None
    turnover: float
    total_cost: float
    equity: np.ndarray
    average_invested: float | None = None


class MarketTape:
    """Read-only day-by-stock execution arrays using Qlib's quote precision."""

    def __init__(self, market, benchmark, sessions, instruments, portfolio, *, board_aware=False):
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
        self.topk = portfolio["topk"]
        self.initial_cash = portfolio["initial_cash"]
        self.risk = portfolio["risk_degree"]
        self.buy_fee = portfolio["open_cost"]
        self.sell_fee = portfolio["close_cost"]
        self.impact = portfolio["impact_cost"]
        self.min_fee = portfolio["min_cost"]

    def replay(self, predictions, first_signal, last_execution, *, exact_ties=False, track_exposure=False):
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
        rerank = np.zeros(len(order), dtype=bool)
        if exact_ties:
            sorted_scores = np.take_along_axis(sortable, order, axis=1)
            rerank = ((sorted_scores[:, :-1] == sorted_scores[:, 1:]) & np.isfinite(sorted_scores[:, 1:])).any(axis=1)
        valid_counts = valid.sum(axis=1).tolist()
        cash = self.initial_cash
        holdings = {}
        nav = [cash]
        turnover = 0.0
        fees = 0.0
        invested = 0.0
        buy_rate, sell_rate, impact, minimum = self.buy_fee, self.sell_fee, self.impact, self.min_fee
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
                    value = holdings.pop(stock) * self.open[day, stock]
                    cost = max(value * sell_rate, minimum) + impact * value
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
                cost = max(value * buy_rate, minimum) + impact * value
                if value + cost > cash:
                    max_value = max(0.0, min(cash / (1 + buy_rate + impact), (cash - minimum) / (1 + impact)))
                    amount = self._buy_amount(stock, max_value / price, factor)
                    value = amount * price
                    cost = max(value * buy_rate, minimum) + impact * value
                if amount > 0 and value + cost <= cash + 1e-7:
                    holdings[stock] = amount
                    cash -= value + cost
                    fees += cost
                    traded_value += value
            turnover += traded_value / nav[-1]
            nav.append(cash + sum(amount * self.close[day, stock] for stock, amount in holdings.items()))
            if track_exposure and nav[-1] > 0:
                invested += (nav[-1] - cash) / nav[-1]
        equity = np.asarray(nav, dtype=np.float64) / self.initial_cash
        daily = equity[1:] / equity[:-1] - 1
        if not np.isfinite(daily).all() or equity[-1] <= 0:
            return None
        vol = float(daily.std(ddof=1)) * math.sqrt(TRADING_DAYS)
        sharpe = (float(daily.mean()) * TRADING_DAYS - RISK_FREE_RATE) / vol if vol > 1e-12 else None
        net = float(equity[-1] - 1)
        annual = math.expm1(math.log1p(net) * TRADING_DAYS / len(daily))
        gain, loss = daily[daily > 0], -daily[daily < 0]
        payoff = math.log(float(gain.mean() / loss.mean())) if min(len(gain), len(loss)) >= MIN_OUTCOME_DAYS else None
        return Episode(
            net,
            sharpe,
            annual,
            payoff,
            turnover / len(daily),
            fees,
            equity,
            invested / len(daily) if track_exposure else None,
        )

    def _buy_amount(self, stock, amount, factor):
        if stock in self.star:
            shares = min(100_000, math.floor(amount * factor + 1e-4))
            return shares / factor if shares >= 200 else 0.0
        return ((amount * factor + 0.1) // 100) * 100 / factor
