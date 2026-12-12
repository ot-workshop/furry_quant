"""Rolling reductions for daily formulas on a stock-by-session array.

The scalar definitions are the historical daily-expression contract. Batch
reductions retain rounding residuals so that nearly equal scores do not acquire
a new ordering through cancellation. Difficult windows use the scalar contract.
"""

import math
from collections.abc import Callable
from fractions import Fraction
from statistics import mean, stdev

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def _sample_std(window: np.ndarray) -> float:
    try:
        return stdev(window)
    except OverflowError:
        return math.inf


def _window_sum(window: np.ndarray) -> float:
    try:
        return math.fsum(window)
    except OverflowError:
        total = sum(Fraction(float(value)) for value in window)
        try:
            return float(total)
        except OverflowError:
            return -math.inf if total < 0 else math.inf


WINDOW_REDUCERS: dict[str, Callable[[np.ndarray], float]] = {
    "rolling_mean": mean,
    "rolling_std": _sample_std,
    "rolling_sum": _window_sum,
}


def _add(a, b):
    """Knuth TwoSum: recover the low-order bits lost by a + b."""
    total = a + b
    step = total - a
    return total, (a - (total - step)) + (b - step)


def _split(x):
    # Dekker split for a binary64 significand (53 bits).
    scaled = (2**27 + 1) * x
    high = scaled - (scaled - x)
    return high, x - high


def _square(x):
    high, low = _split(x)
    value = x * x
    return value, ((high * high - value) + 2 * high * low) + low * low


def _divide(value, residual, n):
    quotient = value / n
    high, low = _split(quotient)
    # Both products by an integer window length (<= 252) are exact.
    correction = (((value - high * n) - low * n) + residual) / n
    return _add(quotient, correction)


def _total(windows):
    total, residual = windows[..., 0], 0.0
    for term in np.moveaxis(windows, -1, 0)[1:]:
        total, error = _add(total, term)
        residual = residual + error
    return _add(total, residual)


def _deviation(windows):
    # Shift each window independently. An outlier must stop contributing as
    # soon as it leaves the window. No state is carried across time or stocks.
    n = windows.shape[-1]
    base = windows[..., 0]
    total = squares = total_low = squares_low = 0.0
    for term in np.moveaxis(windows, -1, 0)[1:]:
        diff, tail = _add(term, -base)
        total, error = _add(total, diff)
        total_low = total_low + error + tail
        square, low = _square(diff)
        squares, error = _add(squares, square)
        squares_low = squares_low + error + low + 2 * diff * tail

    # Sample variance = (sum(d**2) - sum(d)**2/n) / (n-1).
    total, total_low = _add(total, total_low)
    square, low = _square(total)
    offset, offset_low = _divide(square, low + 2 * total * total_low, n)
    centered, tail = _add(squares, -offset)
    variance, residual = _divide(centered, tail + squares_low - offset_low, n - 1)
    root = np.sqrt(variance)
    square, low = _square(root)
    correction = ((variance - square) + (residual - low)) / np.where(root > 0, 2 * root, 1.0)
    return _add(root, correction)


def _reduce(windows, operator):
    if operator == "rolling_min":
        return windows.min(axis=-1)
    if operator == "rolling_max":
        return windows.max(axis=-1)

    n = windows.shape[-1]
    if n == 1:
        return windows[..., 0]
    low = high = windows[..., 0]
    for term in np.moveaxis(windows, -1, 0)[1:]:
        low, high = np.minimum(low, term), np.maximum(high, term)
    if operator == "rolling_std":
        value, tail = _deviation(windows)
        # Products in the variance can underflow even when the final root is normal.
        uncertain = (value < 1e-130) & (high != low)
        check_midpoints = True
    else:
        value, tail = _total(windows)
        if operator == "rolling_mean":
            value, tail = _divide(value, tail, n)
        peak = np.maximum(abs(low), abs(high))
        uncertain = (abs(value) < peak * 1e-8) | ((peak > 0) & (peak < 1e-280))
        # For same-sign inputs within 16 binary exponents all TwoSum
        # residuals lie on the same dyadic grid. With <=252 terms, even
        # the sum of their magnitudes fits in 53 bits. Exact halfway cases
        # here can use binary64 round-to-even without a Python loop.
        check_midpoints = (low < peak / 65536) & (-high < peak / 65536)

    # Close to the half-ulp rounding boundary use the exact scalar reducer.
    # Compare the residual with the spacing on its own side of the result.
    step = np.nextafter(value, np.copysign(np.inf, tail)) - value
    uncertain |= ~np.isfinite(value) | (check_midpoints & (tail != 0) & (abs(tail) >= 0.499999 * abs(step)))
    for index in zip(*np.nonzero(uncertain & np.isfinite(low) & np.isfinite(high)), strict=True):
        value[index] = WINDOW_REDUCERS[operator](windows[index])
    return value


def rolling_values(values: np.ndarray, operator: str, window: int) -> np.ndarray:
    """Keep the input shape, with missing values during warmup and incomplete windows."""
    if operator not in WINDOW_REDUCERS and operator not in ("rolling_min", "rolling_max"):
        raise ValueError(f"Unsupported daily window operator: {operator}")
    output = np.full(values.shape, np.nan)
    if values.shape[-1] >= window:
        with np.errstate(over="ignore", invalid="ignore", divide="ignore", under="ignore"):
            views = sliding_window_view(values, window, axis=-1)
            destination = output[..., window - 1 :]
            # Tile independent stocks, never the time axis. This keeps the
            # temporary residual arrays small even on multi-year universes.
            if values.ndim == 1:
                destination[:] = _reduce(views, operator)
            else:
                rows = max(1, 8192 // values.shape[-1])
                for first in range(0, len(values), rows):
                    block = slice(first, first + rows)
                    destination[block] = _reduce(views[block], operator)
    return output
