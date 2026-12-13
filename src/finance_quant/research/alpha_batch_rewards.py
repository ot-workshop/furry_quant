"""Accelerated Rank IC for the Transformer grammar on a prepared stock-date grid."""

from functools import lru_cache

import numpy as np

from finance_quant.research.evaluation import rank_ic_summary
from finance_quant.research.expression_windows import rolling_values
from finance_quant.research.factor_expression import WINDOW_MINIMUM, Expression, evaluate_expression, pointwise
from finance_quant.research.manual_formula import ExpressionVersion
from finance_quant.research.market_factors import _prepare_frame
from finance_quant.research.rolling_maturity import MIN_STOCKS, _causal_quotes, formula_config


class BatchRewards:
    def __init__(self, market, sessions, instruments, through, fields, labels, financials, min_days, *, seeds=()):
        scope = ExpressionVersion.from_input({"operator": "expression", "expression": " + ".join(fields)})
        quotes, days = _causal_quotes(market, sessions, instruments, through)
        frame, _, _ = _prepare_frame(quotes, formula_config(scope), None, days, financials)
        shape = (len(instruments), len(days))
        self.suspended = (
            frame["is_suspended"].eq(True).fillna(False).to_numpy(dtype=bool).reshape(shape)
            if "is_suspended" in frame
            else np.zeros(shape, dtype=bool)
        )
        # Use the same valuation filters, financial availability and adjustment
        # base as published formulas. Materialize each field once per frozen grid.
        columns = {
            name: evaluate_expression(frame, Expression("field", value=name))[0].to_numpy(dtype=float).reshape(shape)
            for name in fields
        }
        stocks = {ticker: number for number, ticker in enumerate(sorted(instruments))}
        dates = {day.strftime("%Y-%m-%d"): number for number, day in enumerate(days)}
        returns = np.full(shape, np.nan)
        for row in labels:
            if row["label_exclusion"] is None:
                returns[stocks[row["instrument"]], dates[row["date"]]] = row["forward_return"]
        self.sample = np.isfinite(returns).sum(axis=0) >= MIN_STOCKS
        self.returns = returns[:, self.sample].T.copy()
        self.min_days = min_days
        seed_values = {
            expression: evaluate_expression(frame, expression)[0].to_numpy(dtype=float).reshape(shape)
            for expression in dict.fromkeys(seeds)
        }
        # Bound the array cache by bytes when training on a larger stock pool.
        maximum = max(1, min(512, 64 * 1024**2 // returns.nbytes))

        @lru_cache(maxsize=maximum)
        def evaluate_range(node, start, stop):
            if node in seed_values:
                return seed_values[node][:, start:stop]
            op = node.operator
            if op == "field":
                values = columns[node.value][:, start:stop]
            elif op == "number":
                values = node.value
            elif op in WINDOW_MINIMUM:
                window = node.value
                history = window if op == "lag" else window - 1
                warmup = max(0, start - history)
                left = evaluate_range(node.args[0], warmup, stop)
                if op == "lag":
                    values = np.full_like(left, np.nan)
                    if window < left.shape[1]:
                        values[:, window:] = left[:, : left.shape[1] - window]
                else:
                    values = rolling_values(left, op, window)
                values = values[:, start - warmup :]
            else:
                with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                    values = pointwise(op, *(evaluate_range(arg, start, stop) for arg in node.args))
            return np.where(np.isfinite(values) & ~self.suspended[:, start:stop], values, np.nan)

        self.evaluate_range = evaluate_range
        self.evaluate = lambda node: evaluate_range(node, 0, shape[1])

    def reward(self, expression):
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            predictions = self.evaluate(expression)[:, self.sample].T
        summary = rank_ic_summary(predictions, self.returns, MIN_STOCKS)
        return summary.mean if summary.days >= self.min_days else None
