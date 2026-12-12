"""Accelerated Rank IC for the Transformer grammar on a prepared stock-date grid."""

from functools import lru_cache

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.stats import rankdata

from finance_quant.research.factor_expression import BINARY, VALUATION_INPUTS, evaluate_expression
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
            frame["is_suspended"].eq(True).to_numpy().reshape(shape)
            if "is_suspended" in frame
            else np.zeros(shape, dtype=bool)
        )
        columns = {}
        for field in fields:
            if field == "adjusted_close":
                valid = frame.adj_factor.where(np.isfinite(frame.adj_factor) & frame.adj_factor.gt(0))
                base = valid.groupby(frame.instrument).transform("first")
                column = frame.close * valid / base
            else:
                column = frame[field]
                if field in VALUATION_INPUTS:
                    column = column.where(column.gt(0))
            columns[field] = column.to_numpy(dtype=float).reshape(shape)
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
            elif op in BINARY:
                values = BINARY[op](
                    evaluate_range(node.args[0], start, stop), evaluate_range(node.args[1], start, stop)
                )
            elif op == "neg":
                values = -evaluate_range(node.args[0], start, stop)
            elif op == "pos":
                values = evaluate_range(node.args[0], start, stop)
            else:
                window = node.value
                warmup = max(0, start - window)
                left = evaluate_range(node.args[0], warmup, stop)
                length = stop - warmup
                values = np.full((shape[0], length), np.nan)
                if op == "lag" and window < length:
                    values[:, window:] = left[:, :-window]
                elif op in ("rolling_mean", "rolling_std") and window <= length:
                    views = sliding_window_view(left, window, axis=1)
                    if op == "rolling_mean":
                        values[:, window - 1 :] = views.mean(axis=-1)
                    else:
                        # Center first to preserve constant windows and small variations at high price levels.
                        centered = views - views[..., :1]
                        values[:, window - 1 :] = centered.std(axis=-1, ddof=1)
                values = values[:, start - warmup :]
            return np.where(np.isfinite(values) & ~self.suspended[:, start:stop], values, np.nan)

        self.evaluate_range = evaluate_range
        self.evaluate = lambda node: evaluate_range(node, 0, shape[1])

    def reward(self, expression):
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            predictions = self.evaluate(expression)[:, self.sample].T
        valid = np.isfinite(predictions) & np.isfinite(self.returns)
        keep = valid.sum(axis=1) >= MIN_STOCKS
        if keep.sum() < self.min_days:
            return None
        n = valid[keep].sum(axis=1)
        x = rankdata(np.where(valid[keep], predictions[keep], np.nan), axis=1, nan_policy="omit")
        y = rankdata(np.where(valid[keep], self.returns[keep], np.nan), axis=1, nan_policy="omit")
        x -= (n[:, None] + 1) / 2
        y -= (n[:, None] + 1) / 2
        denom = np.sqrt(np.nansum(x * x, axis=1) * np.nansum(y * y, axis=1))
        defined = denom > 0
        if defined.sum() < self.min_days:
            return None
        value = (np.nansum(x * y, axis=1)[defined] / denom[defined]).mean()
        return float(np.clip(value, -1, 1))
