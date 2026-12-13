"""Causal factor calculation followed by common-universe percentile scoring."""

from __future__ import annotations

import numpy as np
import pandas as pd

from finance_quant.data.snapshot_sources import factor_source_name
from finance_quant.data.temporal_audit import factor_temporal_audit, validate_valuation_times
from finance_quant.research.factor_expression import evaluate_expression
from finance_quant.research.factor_library import FACTOR_LIBRARY, describe_spec, requires_financials, uses_financials
from finance_quant.research.factor_sections import exclusion_rows, rank_section, section_eligibility
from finance_quant.research.fundamentals import attach_fundamentals, fundamental_events
from finance_quant.research.gross_margin import classify_frame
from finance_quant.research.manual_formula import ExpressionVersion
from finance_quant.research.neutralization import (
    NeutralizationConfig,
)
from finance_quant.research.neutralization import (
    industry_context as load_industry_context,
)
from finance_quant.research.registry import FACTOR_DIRECTIONS, FactorConfig

MARKET_WEIGHTS = FactorConfig().weights


def _direction_text(config, descriptors):
    higher = [descriptors[s.key]["label"] for s in config.specs if FACTOR_DIRECTIONS[s.name] == "higher"]
    lower = [descriptors[s.key]["label"] for s in config.specs if FACTOR_DIRECTIONS[s.name] == "lower"]
    parts = ([f"{'和'.join(higher)}越高得分越高"] if higher else []) + (
        [f"{'和'.join(lower)}越低得分越高"] if lower else []
    )
    return "；".join(parts) + "。分数不是上涨概率。"


def _prepare_frame(market, config, dynamic_context, exchange_calendar, financials):
    expression_fields = {
        field
        for spec in config.specs
        if isinstance(spec.formula_version, ExpressionVersion)
        for field in spec.formula_version.expression.required_fields
    }
    keep = {
        "instrument",
        "date",
        "name",
        "industry",
        "close",
        "adj_factor",
        "pe_ttm",
        "pb",
        "total_mv",
        "amount",
        "is_suspended",
        "valuation_asof",
        "valuation_carried",
        "selection_member",
        "eligible_history",
        "pe_ttm_asof",
        "pb_asof",
        "total_mv_asof",
        "valuation_available_at",
        "pe_ttm_available_at",
        "pb_available_at",
        "total_mv_available_at",
    } | expression_fields
    frame = (
        market[[column for column in market.columns if column in keep]]
        .sort_values(["instrument", "date"])
        .reset_index(drop=True)
        .copy()
    )
    if frame.empty or frame.duplicated(["instrument", "date"]).any():
        raise ValueError("Market factor data must be nonempty and unique")
    if not pd.api.types.is_datetime64_any_dtype(frame.date):
        raise ValueError("Factor dates must be exchange-local dates")
    calendar = pd.DatetimeIndex(sorted(frame.date.unique()))
    actual_calendar = pd.DatetimeIndex(exchange_calendar) if exchange_calendar is not None else calendar
    if any(
        not pd.DatetimeIndex(section.date).equals(
            actual_calendar[(actual_calendar >= section.date.min()) & (actual_calendar <= section.date.max())]
            if dynamic_context is not None
            else calendar
        )
        for _, section in frame.groupby("instrument")
    ):
        raise ValueError("因子输入股票池存在交易日缺口，拒绝缩短滚动窗口")
    fundamental = uses_financials(config)
    if fundamental:
        if financials is None and requires_financials(config):
            raise ValueError("所选基本面因子需要财务数据：请先在“数据管理 → 财务数据”下载后重新提交")
        frame = attach_fundamentals(frame, financials.events if financials else fundamental_events(pd.DataFrame()))
    if (
        any(spec.name == "value" and spec.missing_policy != "exclude" for spec in config.specs)
        and "total_mv" not in frame
    ):
        frame["total_mv"] = np.nan
    required = expression_fields | {
        field for spec in config.specs for field in FACTOR_LIBRARY[spec.name].required_fields
    }
    if missing := required - set(frame):
        raise ValueError("所选因子缺少数据字段：" + "、".join(sorted(missing)))
    validate_valuation_times(frame, required)
    first_factor = frame.groupby("instrument").adj_factor.transform("first")
    frame["adjusted_close"] = frame.close * frame.adj_factor / first_factor
    frame["daily_return"] = frame.groupby("instrument").adjusted_close.pct_change(fill_method=None)
    return frame, actual_calendar, fundamental


def calculate_factor_values(
    market,
    config,
    *,
    dynamic_context=None,
    exchange_calendar=None,
    financials=None,
    industry_history=None,
    on_factor=None,
):
    """Calculate causal raw values; callers decide which cross-section to score or inspect."""
    frame, calendar, fundamental = _prepare_frame(market, config, dynamic_context, exchange_calendar, financials)
    if any(spec.name == "gross_margin_ttm" for spec in config.specs):
        frame = classify_frame(frame, industry_history, calendar)
    for number, spec in enumerate(config.specs, 1):
        if isinstance(version := spec.formula_version, ExpressionVersion):
            frame["factor_" + spec.key], frame["expression_reason_" + spec.key] = evaluate_expression(
                frame, version.expression
            )
        else:
            frame["factor_" + spec.key] = FACTOR_LIBRARY[spec.name].calculator(frame, spec)
        if on_factor is not None:
            on_factor(number, len(config.specs))
    return frame, calendar, fundamental


def market_factors(
    market: pd.DataFrame,
    data_version: str,
    config: FactorConfig | None = None,
    *,
    dynamic_context: dict | None = None,
    exchange_calendar=None,
    row_sink=None,
    neutralization=None,
    industry_history=None,
    financials=None,
    scoring_universe=None,
    allow_empty_scores: bool = False,
    allocation=None,
    visible=None,
    on_progress=None,
) -> dict:
    """Score a market frame.

    ``financials`` is the :class:`~finance_quant.research.fundamentals.FundamentalData`
    of the pinned financial version. Earnings yield and gross margin can keep
    genuinely missing values when their configured score policies allow it.
    Fixed-pool preflight can inspect exclusions even when no scores were emitted.
    """
    config = FactorConfig() if config is None else config
    if not isinstance(config, FactorConfig):
        raise ValueError("config must be a FactorConfig")
    neutralization = neutralization or NeutralizationConfig()
    industry_history = load_industry_context(neutralization, industry_history)
    if neutralization.mode == "industry":
        industry_history.validate_range(market.date.max())
    industry_days = {}
    frame, actual_calendar, fundamental = calculate_factor_values(
        market,
        config,
        dynamic_context=dynamic_context,
        exchange_calendar=exchange_calendar,
        financials=financials,
        industry_history=industry_history if neutralization.industry_version else None,
        on_factor=(lambda done, total: on_progress("factors", done, total)) if on_progress else None,
    )
    specs = {spec.key: spec for spec in config.specs}
    descriptors = {key: describe_spec(spec) for key, spec in specs.items()}
    history: list[dict]
    diagnostics: list[dict]
    history, diagnostics, coverage, availability = [], [], {}, {}
    universe = int(frame.instrument.nunique())
    history_count = 0
    as_of = None
    available_dates = []
    if allocation:
        visible = allocation.visible
    groups = frame.groupby("date", sort=True)
    count = (
        sum(day.strftime("%Y-%m-%d") <= allocation.metadata["end"] for day in groups.groups)
        if allocation and on_progress
        else groups.ngroups
    )
    for number, (date, section) in enumerate(groups, 1):
        day = date.strftime("%Y-%m-%d")
        if allocation and day > allocation.metadata["end"]:
            break
        if on_progress and number > 1:
            on_progress("sessions", number - 1, count)
        if row_sink is not None:
            history, diagnostics = [], []
        if dynamic_context is not None:
            if day not in dynamic_context["declared_universe"]:
                continue
            universe = dynamic_context["declared_universe"][day]
            section = section.loc[section.selection_member].copy()
        if scoring_universe is not None:
            members = scoring_universe.get(day, ())
            section = section.loc[section.instrument.isin(members)].copy()
            universe = len(members)
        if visible is not None:
            section = section.loc[section.instrument.map(lambda code, day=day: (day, code) in visible)]
        elif "is_suspended" in section and section.is_suspended.hasnans:
            section = section.loc[section.is_suspended.notna()]
        eligible, assigned, daily_availability, industry_coverage = section_eligibility(
            section,
            date,
            specs,
            universe,
            dynamic=dynamic_context is not None,
            industry_history=industry_history,
            actual_calendar=actual_calendar,
            neutralization=neutralization,
        )
        availability[day] = daily_availability
        if industry_coverage is not None:
            industry_days[day] = industry_coverage
        diagnostics.extend(
            exclusion_rows(
                section,
                eligible,
                specs,
                day=day,
                assigned=assigned,
                neutralization=neutralization,
                dynamic=dynamic_context is not None,
            )
        )
        if row_sink is not None:
            row_sink("diagnostics", diagnostics)
        section = section.loc[eligible]
        if len(section) < 2:
            if scoring_universe is not None:
                coverage[day] = {"eligible": 0, "universe": universe}
            for status in daily_availability["factors"].values():
                if "imputed" in status:
                    status["imputed"] = 0
                if "not_applicable_scored" in status:
                    status["not_applicable_scored"] = 0
            continue
        # Fixed and adaptive composites share the exact same vector arithmetic and tie handling.
        if allocation:
            allocation.advance(day)
        ranked = rank_section(
            section,
            date,
            specs,
            assigned=assigned,
            neutralization=neutralization,
            weights=allocation.weights if allocation else None,
        )
        if neutralization.mode == "industry":
            industry_days[day].update(ranked.industry)
        if ranked.excluded:
            coverage[day] = {"eligible": 0, "universe": universe}
            availability[day]["eligible"] = 0
            for status in daily_availability["factors"].values():
                if "imputed" in status:
                    status["imputed"] = 0
                if "not_applicable_scored" in status:
                    status["not_applicable_scored"] = 0
            if row_sink is None:
                diagnostics.extend(ranked.excluded)
            else:
                row_sink("diagnostics", ranked.excluded)
            continue
        if allocation:
            allocation.record(day, ranked.rows)
        history.extend(ranked.rows)
        coverage[day] = {"eligible": len(section), "universe": universe}
        history_count += len(section)
        as_of = day
        available_dates.append(day)
        if row_sink is not None:
            row_sink("history", history)
    if on_progress and count:
        on_progress("sessions", count, count)
    if dynamic_context is not None and "universe_filters" in dynamic_context:
        for day, declared in dynamic_context["declared_universe"].items():
            availability.setdefault(
                day,
                {
                    "universe": declared,
                    "eligible": 0,
                    "factors": {key: {"valid": 0, "missing": declared} for key in specs},
                },
            )
            coverage.setdefault(day, {"eligible": 0, "universe": declared})
    if not history_count and not allow_empty_scores:
        if scoring_universe is not None:
            raise ValueError("共同样本没有足够的有效评分，请扩大股票池或调整因子与缺失处理")
        if dynamic_context is not None and "universe_filters" in dynamic_context:
            raise ValueError(
                "当前区间筛选后没有足够的有效股票：评分至少需要两只。请检查ST历史覆盖、上市天数、市值、成交额、行业和因子预热条件"
            )
        last = availability[max(availability)]
        counts = "、".join(
            f"{descriptors[key]['label']}({item['valid']}/{universe})" for key, item in last["factors"].items()
        )
        if neutralization.mode == "industry":
            raise ValueError("行业中性化后无有效区分：请检查历史行业覆盖，或扩大股票池使行业内至少有两只有效股票")
        raise ValueError("有效评分不足：" + counts + "；请检查窗口预热、缺失字段与负收益样本")
    name = "真实行情：" + "、".join(descriptors[s.key]["label"] for s in config.specs)
    result: dict = {
        "metadata": {
            "id": "unpublished",
            "name": factor_source_name(name, dynamic_context) if dynamic_context is not None else name,
            "as_of": as_of,
            "available_dates": available_dates,
            "universe": f"用户固定A股池（{universe}只）",
            "sample_size": universe,
            "universe_members": frame.drop_duplicates("instrument")[["instrument", "name", "industry"]].to_dict(
                "records"
            ),
            "scheme": config.scheme,
            "factor_config": config.as_list(),
            "factor_definitions": descriptors,
            "data_version": data_version,
            "is_synthetic": False,
            "weights": config.weights,
            "coverage_by_date": coverage,
            "availability_by_date": availability,
            "score_unit": "percentile_0_100",
            "direction": _direction_text(config, descriptors),
            "signal_uses_close": True,
            "definitions": {key: desc["formula"] for key, desc in descriptors.items()},
            "availability_policy": "假设日线与每日估值在当日18:00可用，仅用于下一交易日开盘；供应商历史发布时间未审计",
            "notes": [
                "各因子使用当日及以前数据；盈利收益率和毛利率对真实缺失按配置处理，毛利率行业不适用项固定记50分；不重分权重",
                "缺失和预热不足的股票保留逐因子原因与覆盖率；PB/市值/PE历史修订及发布时间未独立认证",
                "行业仅作展示；当前没有动态权重",
            ],
        },
        "history": history if row_sink is None else [],
        "diagnostics": diagnostics if row_sink is None else [],
    }
    if allocation:
        allocation.advance(allocation.metadata["end"])
        result["metadata"]["allocation"] = {
            **allocation.metadata,
            "labels": {
                key: (
                    spec.saved_formula["name"]
                    if spec.saved_formula
                    else descriptors[key]["label"] + (f" · {spec.window}日" if spec.window else "")
                )
                + (f" ({key})" if spec.id and not spec.saved_formula else "")
                for key, spec in specs.items()
            },
        }
        result["metadata"]["notes"][-1] = "行业仅作展示"
        result["metadata"]["notes"].append("动态权重基于已兑现收益的滚动 Rank ICIR；初始权重与每期生效权重分别记录")
    if fundamental and financials is not None:
        result["metadata"]["financial_data"] = financials.metadata(frame.instrument.unique())
        result["metadata"]["notes"].append(
            "基本面因子由三张财务报表自算（TTM口径）；"
            + financials.metadata(frame.instrument.unique())["policy"]
            + "；仍非严格PIT认证；盈利收益率及毛利率的真实缺失按配置处理，其他财务因子缺失或过期时不参与排名",
        )
    elif fundamental:
        result["metadata"]["notes"].append(
            "未绑定财务版本：财务原始值为空，真实缺失按配置填补评分；毛利率仅在已固定历史行业确认金融时记不适用50分；填补值不进入单因子IC或相关性。"
        )
    result["metadata"]["neutralization"] = neutralization.as_dict()
    if industry_history:
        result["metadata"]["point_in_time_certified"] = False
        result["metadata"]["industry_data"] = {
            k: industry_history.manifest[k] for k in ["id", "source", "policy", "point_in_time_certified"]
        }
        result["metadata"]["industry_data"]["data_asof"] = industry_history.data_asof
        result["metadata"]["industry_data"]["level"] = neutralization.industry_level
        result["metadata"]["industry_data"]["level_label"] = {
            "L1": "一级",
            "L2": "二级",
            "L3": "三级",
        }[neutralization.industry_level]
        result["metadata"]["industry_coverage_by_date"] = industry_days
        result["metadata"]["notes"][2] = (
            f"历史行业按保存版本的{result['metadata']['industry_data']['level_label']}行业与信号日区间匹配；"
            "实际公告时点未认证。"
        )
    if neutralization.mode == "industry":
        result["metadata"]["notes"] += [
            "方向统一后按当日截面1%/99%缩尾，减去行业均值，再以截面残差标准差标准化并计算百分位；保留处理前评分；缺失/冲突行业不参与评分",
            "单股票行业残差为0；行业中性化不保证持仓行业权重中性，不设行业持仓上限",
        ]
    if dynamic_context is not None:
        result["metadata"].update(
            universe="沪深300历史动态成分（月度快照下一交易日口径）",
            sample_size=int(frame.instrument.nunique()),
            membership_policy=dynamic_context["membership_policy"],
            point_in_time_certified=False,
            lifecycle_exclusions=dynamic_context["lifecycle_exclusions"],
            membership_by_execution_date=dynamic_context["membership_by_execution_date"],
        )
        result["metadata"]["notes"] += [
            "调入前历史仅用于预热，排名仅用信号日已知、下一交易日生效的成分名单；精确公告时点未认证",
            "停牌和历史不足不参与排名，保留覆盖原因；调出持仓由回测持续尝试退出，不能按未持仓处理",
        ]
        if "universe_filters" in dynamic_context:
            for key in ("universe_kind", "universe_filters", "pool_coverage_by_date", "st_policy"):
                result["metadata"][key] = dynamic_context[key]
            result["metadata"]["universe"] = dynamic_context["universe_label"]
            result["metadata"].pop("membership_by_execution_date", None)
            result["metadata"].pop("lifecycle_exclusions", None)
            result["metadata"]["notes"][-2] = (
                "按信号日历史生命周期和配置筛选；财务和行业使用已绑定的历史版本，候选不足时保留现金。"
            )
    result["metadata"]["temporal_audit"] = factor_temporal_audit(result["metadata"])
    return result
