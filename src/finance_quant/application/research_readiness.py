"""Calendar-only readiness checks; no provider calls or research computation."""

import pandas as pd


def validate_warmup(data_start, data_end, backtest_start, factors, calendar=None):
    required = max(spec.lookback for spec in factors.specs) + 1
    start, end, execution = map(pd.Timestamp, (data_start, data_end, backtest_start))
    if calendar is None:
        # A calendar day is an upper bound, never an invented trading session.
        upper = max(0, (execution - start).days)
        if upper < required:
            raise ValueError(
                f"历史预热不足：当前因子至少需要{required}个回测前历史交易日；"
                f"数据起点至回测起点最多只有{upper}个自然日，无法满足。"
                "请提前数据开始日期或延后回测起点"
            )
        return
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open & calendar.date.between(start, end), "date"])
    if execution not in sessions:
        raise ValueError("回测开始日期必须是实际交易日")
    available = int((sessions < execution).sum())
    if available < required:
        earliest = sessions[required].strftime("%Y-%m-%d") if len(sessions) > required else None
        suggestion = f"按已缓存交易日历，最早回测从{earliest}开始。" if earliest else "当前数据区间不足以完成预热。"
        raise ValueError(
            f"历史预热不足：当前因子至少需要{required}个回测前历史交易日，实际只有{available}个。"
            + suggestion
            + "如需保留原回测起点，请提前数据开始日期"
        )


def validate_score_coverage(backtest, sessions, metadata):
    """Check the exact prior-close sections consumed by this account, including cached runs."""
    sessions = pd.DatetimeIndex(sessions)
    left, right = sessions.get_loc(backtest.start), sessions.get_loc(backtest.end)
    coverage = metadata["coverage_by_date"]
    for date in sessions[left - 1 : right].strftime("%Y-%m-%d"):
        required = max(2, backtest.topk)
        if coverage.get(date, {}).get("eligible", 0) < required:
            if metadata.get("industry_coverage_by_date", {}).get(date, {}).get("no_residual_variation"):
                raise ValueError(f"{date}行业中性化后无行业内有效区分，请扩大股票池，或关闭中性化")
            detail = metadata["availability_by_date"].get(date)
            if not detail:
                raise ValueError(f"{date}有效评分不足：缺少当日评分记录")
            definitions = metadata["factor_definitions"]
            missing = "、".join(
                f"{definitions[key]['label']}[{key}] {count['valid']}/{detail['universe']}只"
                for key, count in detail["factors"].items()
                if count["missing"]
            )
            raise ValueError(
                f"{date}有效评分不足：共同有效{detail['eligible']}/{detail['universe']}只，至少需要{required}只"
                f"（目标持股{backtest.topk}只）；不足指标：{missing or '共同交集不足'}。"
                "请检查指标公式、历史预热及停牌，或调整股票池、窗口、回测起点和持股数"
            )
