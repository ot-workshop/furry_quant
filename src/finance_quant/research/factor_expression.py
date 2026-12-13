"""Causal daily expression grammar and evaluator for immutable custom factors."""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass
from operator import add, mul, sub, truediv
from typing import Any

import numpy as np
import pandas as pd

from finance_quant.research.expression_windows import rolling_values

LEGACY_OPERATION_VERSION = "daily-expression-v2"
OPERATION_VERSION = "daily-expression-v3"
# Derived and unadjusted fields use the same daily bars as the built-in factors.
PRICE_FIELDS: dict[str, tuple[str, ...]] = {
    field: (field,) for field in ("open", "high", "low", "close", "volume", "amount")
}
PRICE_FIELDS["adjusted_close"] = ("close", "adj_factor")
PRICE_DETAILS = {
    "open": ("开盘价", "人民币元／股"),
    "high": ("最高价", "人民币元／股"),
    "low": ("最低价", "人民币元／股"),
    "close": ("收盘价", "人民币元／股"),
    "volume": ("成交量", "股"),
    "amount": ("成交额", "人民币元"),
    "adjusted_close": ("按首个有效复权因子归一的收盘价", "人民币元／股"),
}
VALUATION_INPUTS = {"total_mv": ("总市值", "人民币元"), "pb": ("市净率", "比值")}
FINANCIAL_INPUTS = {
    "ttm_net_profit": ("TTM 归母净利润", "人民币元"),
    "roe_ttm": ("TTM 净资产收益率", "小数"),
    "roa_ttm": ("TTM 总资产收益率", "小数"),
}
EXTENDED_FIELDS = VALUATION_INPUTS.keys() | FINANCIAL_INPUTS.keys()
FIELDS = {**PRICE_FIELDS, **{field: (field,) for field in (*VALUATION_INPUTS, *FINANCIAL_INPUTS)}}
BINARY = {"add": add, "sub": sub, "mul": mul, "div": truediv}
BINARY_SYNTAX = {ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul", ast.Div: "div"}
UNARY_SYNTAX = {ast.UAdd: "pos", ast.USub: "neg"}
LEGACY_WINDOWS = {"lag": 0, "rolling_mean": 1, "rolling_std": 2}
WINDOW_MINIMUM = {**LEGACY_WINDOWS, "rolling_min": 1, "rolling_max": 1, "rolling_sum": 1}
MATH_OPERATORS = {"abs": np.abs, "log": np.log, "sqrt": np.sqrt}
EXTENDED_OPERATORS = MATH_OPERATORS.keys() | (WINDOW_MINIMUM.keys() - LEGACY_WINDOWS.keys())
TEMPLATES = (
    ("momentum-20", "20 日动量", "adjusted_close / lag(adjusted_close, 20) - 1", "复权收益越高越优"),
    ("reversal-21", "短期反转", "1 - lag(adjusted_close, 1) / lag(adjusted_close, 21)", "较早区间收益取负，值越高越优"),
    (
        "momentum-126",
        "21／126 日中期动量",
        "lag(adjusted_close, 21) / lag(adjusted_close, 126) - 1",
        "跳过最近 21 日，复权收益越高越优",
    ),
    (
        "low-volatility-10",
        "10 日低波动",
        "-15.874507866387544 * rolling_std(adjusted_close / lag(adjusted_close, 1) - 1, 10)",
        "年化波动率取负，值越高越优",
    ),
)
MAX_WINDOW = 252
MAX_DEPTH = 24


def expression_syntax():
    """Expose the current grammar to the formula editor."""
    return {
        "operation_version": OPERATION_VERSION,
        "fields": list(FIELDS),
        "field_details": {
            **{
                field: {"label": label, "unit": unit, "source": "price"}
                for field, (label, unit) in PRICE_DETAILS.items()
            },
            **{
                field: {"label": label, "unit": unit, "source": "valuation"}
                for field, (label, unit) in VALUATION_INPUTS.items()
            },
            **{
                field: {"label": label, "unit": unit, "source": "financial"}
                for field, (label, unit) in FINANCIAL_INPUTS.items()
            },
        },
        "functions": [
            {"name": name, "min_window": minimum, "max_window": MAX_WINDOW} for name, minimum in WINDOW_MINIMUM.items()
        ]
        + [
            {"name": name, "domain": domain}
            for name, domain in (("abs", None), ("log", "参数须大于 0"), ("sqrt", "参数须大于或等于 0"))
        ],
        "templates": [
            {
                "id": identifier,
                "label": label,
                "expression": text,
                "direction": direction,
                "lookback": parse_expression(text).lookback,
            }
            for identifier, label, text, direction in TEMPLATES
        ],
        "examples": [
            "adjusted_close / lag(adjusted_close, 1) - 1",
            "rolling_mean(volume, 20)",
            "rolling_std(adjusted_close, 20)",
        ],
        "financial_example": {
            "expression": "ttm_net_profit / total_mv",
            "fields": ["ttm_net_profit", "total_mv"],
        },
    }


@dataclass(frozen=True)
class Expression:
    operator: str
    args: tuple[Expression, ...] = ()
    value: str | float | int | None = None

    def as_list(self) -> list:
        return [self.operator, *(arg.as_list() for arg in self.args), *([self.value] if self.value is not None else [])]

    @property
    def logical_fields(self) -> frozenset[str]:
        if self.operator == "field":
            return frozenset({str(self.value)})
        return frozenset(field for arg in self.args for field in arg.logical_fields)

    @property
    def required_fields(self) -> frozenset[str]:
        if self.operator == "field":
            return frozenset(FIELDS[str(self.value)])
        return frozenset(field for arg in self.args for field in arg.required_fields)

    @property
    def financial_fields(self) -> frozenset[str]:
        return self.required_fields.intersection(FINANCIAL_INPUTS)

    @property
    def market_fields(self) -> frozenset[str]:
        return self.required_fields.difference(FINANCIAL_INPUTS)

    @property
    def operation_version(self) -> str:
        extended = self.operator in EXTENDED_OPERATORS or (self.operator == "field" and self.value in EXTENDED_FIELDS)
        if extended or any(arg.operation_version == OPERATION_VERSION for arg in self.args):
            return OPERATION_VERSION
        return LEGACY_OPERATION_VERSION

    @property
    def lookback(self) -> int:
        prior = max((arg.lookback for arg in self.args), default=0)
        if self.operator in WINDOW_MINIMUM:
            assert isinstance(self.value, int)
            prior += self.value if self.operator == "lag" else self.value - 1
        return prior


def _literal(node: ast.expr) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and type(node.operand.value) is int
    ):
        return -node.operand.value if isinstance(node.op, ast.USub) else node.operand.value
    return None


def _syntax(node: ast.expr, locations: dict[str, str], path: str, depth: int) -> list:
    location = f"line {node.lineno}, column {node.col_offset + 1}"
    locations[path] = location
    if depth > MAX_DEPTH:
        raise ValueError(f"{location}: expression exceeds {MAX_DEPTH} levels")
    if isinstance(node, ast.Name):
        return ["field", node.id]
    if isinstance(node, ast.Constant):
        return ["number", node.value]
    if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY_SYNTAX:
        return [UNARY_SYNTAX[type(node.op)], _syntax(node.operand, locations, f"{path}[1]", depth + 1)]
    if isinstance(node, ast.BinOp) and type(node.op) in BINARY_SYNTAX:
        return [
            BINARY_SYNTAX[type(node.op)],
            _syntax(node.left, locations, f"{path}[1]", depth + 1),
            _syntax(node.right, locations, f"{path}[2]", depth + 1),
        ]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        operator = node.func.id
        if operator in MATH_OPERATORS:
            if len(node.args) != 1 or node.keywords:
                raise ValueError(f"{location}: {operator} requires one expression")
            return [operator, _syntax(node.args[0], locations, f"{path}[1]", depth + 1)]
        if operator not in WINDOW_MINIMUM:
            raise ValueError(f"{location}: unsupported operator {operator!r}")
        if len(node.args) != 2 or node.keywords:
            raise ValueError(f"{location}: {operator} requires an expression and one integer window")
        window = node.args[1]
        locations[f"{path}[2]"] = f"line {window.lineno}, column {window.col_offset + 1}"
        return [operator, _syntax(node.args[0], locations, f"{path}[1]", depth + 1), _literal(window)]
    raise ValueError(f"{location}: unsupported expression syntax ({type(node).__name__})")


def _validate(node: Any, locations: dict[str, str], path: str, depth: int) -> Expression:
    here = locations.get(path, path)
    if depth > MAX_DEPTH:
        raise ValueError(f"{here}: expression exceeds {MAX_DEPTH} levels")
    if not isinstance(node, list) or not node or not isinstance(node[0], str):
        raise ValueError(f"{here}: expected an expression array starting with an operator")
    operator, *args = node
    if operator == "field":
        if len(args) != 1 or not isinstance(args[0], str) or args[0] not in FIELDS:
            raise ValueError(f"{here}: unknown field {args[0]!r}" if len(args) == 1 else f"{here}: expected one field")
        return Expression(operator, value=args[0])
    if operator == "number":
        try:
            value = float(args[0]) if len(args) == 1 and type(args[0]) in (int, float) else math.nan
        except OverflowError:
            value = math.inf
        if not math.isfinite(value):
            raise ValueError(f"{here}: expected one finite real number")
        return Expression(operator, value=value)
    if operator in WINDOW_MINIMUM:
        position = locations.get(f"{path}[2]", f"{path}[2]")
        if len(args) != 2 or type(args[1]) is not int:
            raise ValueError(f"{position}: {operator} requires an integer window")
        if operator == "lag" and args[1] < 0:
            raise ValueError(f"{position}: negative lag would reference future data")
        if not WINDOW_MINIMUM[operator] <= args[1] <= MAX_WINDOW:
            raise ValueError(f"{position}: {operator} window must be {WINDOW_MINIMUM[operator]}–{MAX_WINDOW}")
        return Expression(operator, (_validate(args[0], locations, f"{path}[1]", depth + 1),), args[1])
    unary = operator in UNARY_SYNTAX.values() or operator in MATH_OPERATORS
    arity = 2 if operator in BINARY else int(unary)
    if not arity:
        raise ValueError(f"{here}: unsupported operator {operator!r}")
    if len(args) != arity:
        raise ValueError(f"{here}: {operator} requires {arity} operand(s)")
    return Expression(
        operator, tuple(_validate(arg, locations, f"{path}[{i}]", depth + 1) for i, arg in enumerate(args, 1))
    )


def parse_expression(document: Any, *, operation_version: str = OPERATION_VERSION) -> Expression:
    """Translate text to the same validated structure accepted from JSON callers."""
    locations: dict[str, str] = {}
    if isinstance(document, str):
        if not document.isascii():
            raise ValueError("expression: use ASCII field names and operators")
        try:
            parsed = ast.parse(document.strip(), mode="eval")
        except SyntaxError as error:
            raise ValueError(f"line {error.lineno}, column {error.offset}: {error.msg}") from None
        document = _syntax(parsed.body, locations, "expression", 1)
    if operation_version not in (LEGACY_OPERATION_VERSION, OPERATION_VERSION):
        raise ValueError("Unsupported expression operation version")
    expression = _validate(document, locations, "expression", 1)
    if operation_version == LEGACY_OPERATION_VERSION and expression.operation_version != operation_version:
        raise ValueError("Expression uses syntax outside its recorded operation version")
    return expression


def pointwise(operator, left, right=None):
    """Shared scalar/array arithmetic. Callers retain their own missing-value diagnostics."""
    if operator in BINARY:
        return BINARY[operator](left, right)
    if operator == "neg":
        return -left
    if operator == "pos":
        return left
    if operator in MATH_OPERATORS:
        return MATH_OPERATORS[operator](left)
    raise ValueError(f"Unsupported daily operator: {operator}")


def require_variable_expression(expression: Expression) -> None:
    """Reject provably constant signals; cross-sectional validity still needs actual observations."""

    def fixed(node):
        op, args = node.operator, node.args
        if op == "field":
            return None
        if op == "number":
            return float(node.value)
        values = [fixed(arg) for arg in args]
        if op == "div" and values[1] == 0:
            raise ValueError("公式分母恒为零")
        if op == "add" and any(
            arg.operator == "neg" and arg.args[0] == args[1 - index] for index, arg in enumerate(args)
        ):
            return 0.0
        if op in ("sub", "div") and args[0] == args[1]:
            return 0.0 if op == "sub" else 1.0
        if (op in ("mul", "div") and values[0] == 0) or (op == "mul" and values[1] == 0):
            return 0.0
        if None in values:
            return None
        if op in WINDOW_MINIMUM:
            if op == "rolling_std":
                return 0.0
            return values[0] * node.value if op == "rolling_sum" else values[0]
        with np.errstate(all="ignore"):
            value = float(pointwise(op, *values))
        if not math.isfinite(value):
            raise ValueError("公式包含无效常数运算")
        return value

    if fixed(expression) is not None:
        raise ValueError("常数公式无法对股票排序，请使用会变化的字段或表达式")


def evaluate_expression(frame: pd.DataFrame, expression: Expression) -> tuple[pd.Series, pd.Series]:
    """Evaluate ordered, contiguous stock sessions and retain one reason per missing result."""
    instrument = frame["instrument"]
    offset = frame.groupby("instrument", sort=False).cumcount()
    suspended = frame.get("is_suspended", pd.Series(False, index=frame.index)).eq(True).fillna(False)
    blank = pd.Series(None, index=frame.index, dtype=object)

    def field(name: str) -> tuple[pd.Series, pd.Series]:
        values = frame[name].astype(float)
        reason = blank.mask(values.isna(), "missing_input").mask(np.isinf(values), "non_finite_input")
        if name in FINANCIAL_INPUTS:
            reason = reason.mask(values.isna(), "missing_financial_input")
        if name in VALUATION_INPUTS:
            reason = reason.mask(reason.isna() & values.le(0), "nonpositive_valuation")
        return values.where(reason.isna()), reason

    def calculate(node: Expression) -> tuple[pd.Series, pd.Series]:
        operator = node.operator
        if operator == "number":
            values, reason = pd.Series(node.value, index=frame.index, dtype=float), blank
        elif operator == "field":
            if node.value == "adjusted_close":
                close, close_reason = field("close")
                adjustment, adjustment_reason = field("adj_factor")
                adjustment_reason = adjustment_reason.mask(adjustment.le(0), "invalid_adjustment")
                adjustment = adjustment.where(adjustment_reason.isna())
                # Use the first valid factor only from the session where it was observed.
                seen = adjustment.notna().groupby(instrument, sort=False).cumsum()
                base = adjustment.where(seen.eq(1)).groupby(instrument, sort=False).ffill()
                values, reason = close * adjustment / base, close_reason.where(close_reason.notna(), adjustment_reason)
            else:
                values, reason = field(str(node.value))
        else:
            values, reason = calculate(node.args[0])
            if operator in BINARY:
                right, right_reason = calculate(node.args[1])
                reason = reason.where(reason.notna(), right_reason)
                if operator == "div":
                    reason = reason.mask(reason.isna() & right.eq(0), "division_by_zero")
                    right = right.where(right.ne(0))
                values = pointwise(operator, values, right)
            elif operator in ("neg", "pos"):
                values = pointwise(operator, values)
            elif operator in MATH_OPERATORS:
                if operator == "log":
                    reason = reason.mask(reason.isna() & values.le(0), "invalid_log_domain")
                if operator == "sqrt":
                    reason = reason.mask(reason.isna() & values.lt(0), "invalid_sqrt_domain")
                values = pointwise(operator, values.where(reason.isna()))
            elif operator in WINDOW_MINIMUM:
                window = node.value
                assert isinstance(window, int)
                groups = values.groupby(instrument, sort=False)
                if operator == "lag":
                    values = groups.shift(window)
                    reason = reason.groupby(instrument, sort=False).shift(window)
                else:
                    counts = groups.transform(lambda s: s.rolling(window, min_periods=window).count())
                    values = groups.transform(lambda s: rolling_values(s.to_numpy(dtype=float), operator, window))
                    reason = blank.mask(counts.ne(window), "window_missing")
        reason = (
            reason.mask(reason.isna() & ~np.isfinite(values), "non_finite_result")
            .mask(offset.lt(node.lookback), "warmup")
            .mask(suspended, "suspended")
        )
        return values.where(reason.isna()), reason

    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        return calculate(expression)
