"""Explicit boundary of the currently implemented 100-share execution model."""

from __future__ import annotations


def validate_execution_universe(codes) -> None:
    unsupported = [
        code
        for code in codes
        if not (
            len(code) == 9
            and (
                (code.endswith(".SH") and code.startswith("60"))
                or (code.endswith(".SZ") and code.startswith(("00", "30")))
            )
        )
    ]
    if unsupported:
        raise ValueError(
            "当前回测支持沪深主板及创业板A股；科创板、北交所、B股、ETF和指数尚未适配数据或交易规则："
            + "、".join(sorted(unsupported))
        )


def is_fixed_snapshot(manifest: dict) -> bool:
    """Legacy exports predate universe_type and are fixed selections."""
    return manifest.get("universe_type", "fixed_user_selection") == "fixed_user_selection"


def validate_snapshot_pool(codes, manifest: dict, *, minimum=2, fixed=False) -> None:
    """The verified leaf, not a global count, bounds a fixed-pool selection."""
    if fixed and not is_fixed_snapshot(manifest):
        raise ValueError("请选择受管固定股票池快照")
    if len(codes) < minimum or len(set(codes)) != len(codes):
        raise ValueError(f"请选择至少 {minimum} 只不同股票")
    if not set(codes).issubset(manifest["codes"]):
        raise ValueError("所选股票不在该快照中；请先在数据管理中下载包含这些股票的行情")
    validate_execution_universe(codes)
