"""Pin the research universe and build the causal numeric context."""

from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from finance_quant.alpha_lab.config import PRICE, Training
from finance_quant.application.research_requests import financial_summary, lookup_snapshot_meta
from finance_quant.application.task_context import project_bound_snapshot, register_snapshot_dataset
from finance_quant.configuration import DataConfig, ResearchConfig
from finance_quant.data.execution_universe import validate_snapshot_pool
from finance_quant.data.financials import FinancialBinding, financial_root
from finance_quant.data.market import snapshot_market_columns
from finance_quant.data.validation_config import CrosscheckConfig
from finance_quant.research.allocation import execution_market as execution_market
from finance_quant.research.factor_expression import FIELDS, FINANCIAL_INPUTS
from finance_quant.research.fundamentals import load_fundamentals
from finance_quant.research.manual_formula import ExpressionVersion


def suggested_periods(calendar, manifest):
    """Reserve context history, then divide only actual sessions in the snapshot."""
    dates = pd.DatetimeIndex(calendar.loc[calendar["is_open"], "date"]).sort_values().unique()
    first, last = (pd.Timestamp(str(manifest[key])) for key in ("start", "end"))
    days = dates[(dates >= first) & (dates <= last)]
    start = max(1, Training().lookback + 2 - int(dates.searchsorted(first)))
    if len(days) - start < 4:
        return None
    split = min(len(days) - 2, start + (len(days) - start) * 4 // 5)
    return {"train": [days[start].date(), days[split - 1].date()], "validation": [days[split].date(), days[-1].date()]}


def available_formula_fields(market_columns, financial):
    return [
        name
        for name, columns in FIELDS.items()
        if (bool(financial) if name in FINANCIAL_INPUTS else set(columns).issubset(market_columns))
    ]


def _config(frozen, runs_root, portfolio, financial):
    manifest = frozen.inputs[3]
    data = DataConfig(
        frozen.root,
        manifest["start"],
        manifest["end"],
        manifest["codes"],
        manifest["benchmark"],
        CrosscheckConfig(manifest.get("cross_validation", {}).get("mode", "off")),
    )
    return ResearchConfig(data, portfolio, runs_root, financials=financial)


def pin(data_root, plan):
    data = plan.data
    relative, manifest, digest = lookup_snapshot_meta(data_root, data.snapshot_id)
    codes = sorted(data.codes or manifest["codes"])
    validate_snapshot_pool(codes, manifest, fixed=True, minimum=max(2, plan.backtest.topk))
    if set(data.fields) - FIELDS.keys():
        raise ValueError("词表包含未知字段")
    version = data.financial_version
    if FINANCIAL_INPUTS.keys() & set(data.fields):
        summary = financial_summary(data_root, version=version)
        if not summary:
            raise ValueError("基本面字段需要可用的冻结财务版本")
        version = summary["version"]
    columns = snapshot_market_columns(Path(data_root).resolve() / relative)
    missing = set(data.fields) - set(available_formula_fields(columns, version))
    if missing:
        raise ValueError("所选快照缺少公式字段 " + "、".join(sorted(missing)))
    periods = plan.periods
    beginning, ending = (pd.Timestamp(str(manifest[k])).date() for k in ("start", "end"))
    if periods.train[0] <= beginning or periods.validation[1] > ending:
        raise ValueError("请保留训练预热行情，两段日期都须位于快照覆盖范围")
    plan = plan.model_copy(update={"data": data.model_copy(update={"codes": codes, "financial_version": version})})
    return plan, {
        "snapshot_dir": relative.as_posix(),
        "manifest_sha256": digest,
        "data_version": data.snapshot_id,
        "files": manifest["files"],
    }


def load_data(data_root, root, plan, snapshot):
    frozen = project_bound_snapshot(data_root, snapshot, tuple(sorted(plan.data.codes)))
    market, benchmark, calendar, manifest = frozen.inputs
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open & calendar.date.isin(benchmark.date), "date"])
    if not sessions.equals(pd.DatetimeIndex(benchmark.date)):
        raise ValueError("冻结基准须逐日覆盖同一交易日历")
    instruments = tuple(sorted(market.instrument.unique()))
    binding = (
        FinancialBinding(financial_root(data_root), plan.data.financial_version)
        if plan.data.financial_version
        else None
    )
    portfolio = plan.backtest.configured(sessions[0].date(), sessions[-1].date())
    return frozen, sessions, instruments, binding, _config(frozen, Path(root), portfolio, binding)


def snapshot_result_store(context, frozen, plan):
    """Bind all new native results to the verified projection, including subset runs."""
    if getattr(context, "repository", None) is None:
        return context.result_store_factory()
    record = register_snapshot_dataset(
        frozen.root, {"data": plan.data.model_dump(mode="json")}, context.repository, context.storage_root
    )
    if record["id"] != "snapshot-" + frozen.manifest_sha256:
        raise ValueError("登记数据集与冻结行情版本不一致")
    return context.result_store_factory(record["id"])


def version_for(expression, fields):
    version = ExpressionVersion.from_input({"operator": "expression", "expression": expression})
    if version.expression.logical_fields - set(fields):
        raise ValueError("公式引用了词表之外的字段")
    return version


def context_panel(evaluator, fields, ends, lookback, tokens):
    raw = np.stack([evaluator.evaluate(version_for(field, fields).expression).T for field in fields], axis=-1)
    prev = np.concatenate((np.full_like(raw[:1], np.nan), raw[:-1]), axis=0)
    ref = fields.index("close") if "close" in fields else None
    move = None
    transformed = []
    with np.errstate(divide="ignore", invalid="ignore"):
        for i, field in enumerate(fields):
            values = raw[..., i]
            if field in ("open", "high", "low", "close", "adjusted_close"):
                base = prev[..., ref] if ref is not None and field != "adjusted_close" else prev[..., i]
                feature = np.clip((values / base - 1) * 10, -4, 4)
                if field in ("adjusted_close", "close"):
                    move = feature
            elif field in ("amount", "volume"):
                feature = np.clip(np.log(values / prev[..., i]), -4, 4)
            else:
                count = np.isfinite(values).sum(axis=1, keepdims=True)
                feature = 2 * (rankdata(values, axis=1, nan_policy="omit") - 1) / np.maximum(count - 1, 1) - 1
            transformed.append(feature)
    features = np.stack(transformed, axis=-1)
    valid = np.isfinite(features)
    values = np.where(valid, features, 0).astype("<f4")
    step = lookback // tokens
    price = [i for i, name in enumerate(fields) if name in PRICE]
    financial = [i for i, name in enumerate(fields) if name not in PRICE]
    result = []
    for end in ends:
        panel = []
        for stop in range(end + 1 - lookback + step, end + 2, step):
            block, mask = values[stop - step : stop], valid[stop - step : stop]
            if len(block) != step:
                raise ValueError("缺少上下文预热行情")
            count = np.maximum(1, mask.sum(axis=(0, 1)))
            order = np.arange(block.shape[1])
            if move is not None:
                recent = move[stop - step : stop].astype("<f4")
                eligible = np.flatnonzero(np.isfinite(recent).sum(axis=0) >= max(1, step - 1))
                if len(eligible) >= 3:
                    order = eligible[np.argsort(np.nansum(recent[:, eligible], axis=0), kind="stable")]
            low, _, high = np.array_split(order, 3)
            stats = [
                block.sum(axis=(0, 1)) / count,
                np.sqrt(np.square(block).sum(axis=(0, 1)) / count),
                mask.mean(axis=(0, 1)),
            ]
            for group in (low, high):
                stats.append(block[:, group].sum(axis=(0, 1)) / np.maximum(1, mask[:, group].sum(axis=(0, 1))))
            matrix = np.stack(stats)
            panel.append(np.concatenate((matrix[:, price].ravel(), matrix[:, financial].ravel())))
        result.append(panel)
    return np.asarray(result, dtype="<f4")


def fundamentals(plan, binding):
    return load_fundamentals(binding, plan.data.codes) if binding is not None else None
