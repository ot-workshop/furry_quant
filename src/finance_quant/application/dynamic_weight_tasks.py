"""Submit, execute and publish the configurable dynamic-weight comparison."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pandas as pd

from finance_quant.application.mixed_research import (
    BOUND_FACTORS,
    _active_binding,
    _bind_factors,
    has_saved_formulas,
    read_bound_factors,
)
from finance_quant.application.monthly_weights import _month_metrics, execute_weight_variants
from finance_quant.application.research_readiness import validate_warmup
from finance_quant.application.research_requests import (
    MAX_CODES,
    builtin_factor,
    lookup_snapshot_meta,
    pin_displayed_financials,
    require_financial_coverage,
)
from finance_quant.application.task_context import financial_binding, prepare_bound_snapshot
from finance_quant.checksums import canonical_json_sha256
from finance_quant.configuration import BacktestConfig, DataConfig
from finance_quant.data.execution_universe import validate_execution_universe
from finance_quant.data.symbols import to_qlib
from finance_quant.persistence.maintenance import MaintenanceBusy, write_gate
from finance_quant.persistence.tasks import PgTaskStore, lock_submissions
from finance_quant.provenance import source_provenance
from finance_quant.research.dynamic_weights import (
    AVAILABILITY_POLICY,
    RULE_VERSION,
    WeightRules,
    month_schedule,
    train_schedule,
)
from finance_quant.research.execution_policy import rebalance_dates
from finance_quant.research.factor_library import describe_spec, uses_financials
from finance_quant.research.fundamentals import financial_provenance, fundamentals_for
from finance_quant.research.monthly_weights import build_test_signals, top_codes
from finance_quant.research.registry import FactorConfig
from finance_quant.task_contracts import DYNAMIC_WEIGHT_MODE, TaskConflict

LABELS = {"equal": "等权", "static": "静态权重", "dynamic": "动态权重"}


def _inputs(document, bound_factors=None):
    data = document.get("data")
    if not isinstance(data, dict) or set(data) != {"mode", "snapshot_id", "codes"} or data["mode"] != "snapshot":
        raise ValueError("动态权重对照使用冻结的自选股票快照")
    if not isinstance(data["snapshot_id"], str) or not isinstance(data["codes"], list):
        raise ValueError("请选择行情快照与股票")
    name = document.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(char) < 32 for char in name):
        raise ValueError("研究名称须为 1 至 80 个字符，不含换行")
    if set(document) - {
        "name",
        "data",
        "weight_mode",
        "backtest",
        "factors",
        "rules",
        "holding_sessions",
        "holdout_start",
        "financial_version",
    }:
        raise ValueError("动态权重对照请求包含未知参数")
    backtest = document.get("backtest")
    if (
        not isinstance(backtest, dict)
        or not {"start", "end"} <= backtest.keys()
        or backtest.keys() - BacktestConfig.__dataclass_fields__.keys()
    ):
        raise ValueError("回测参数不完整或包含未知字段")
    factor_values = document.get("factors")
    if not isinstance(factor_values, list):
        raise ValueError("请选择因子并分配静态权重")
    factors = bound_factors or FactorConfig(tuple(builtin_factor(item) for item in factor_values))
    rules = WeightRules.parse(document.get("rules", {}), factors.weights)
    horizon = document.get("holding_sessions", 1)
    if type(horizon) is not int or not 1 <= horizon <= 252:
        raise ValueError("标签持有期须为 1 至 252 个交易日")
    holdout = document.get("holdout_start")
    if holdout is not None:
        holdout = _date(holdout)
    return data, BacktestConfig(**backtest), factors, rules, horizon, holdout


def _date(value):
    if not isinstance(value, str):
        raise ValueError("留出起点须为 YYYY-MM-DD 日期")
    try:
        date = pd.Timestamp(value)
    except ValueError:
        raise ValueError("留出起点须为 YYYY-MM-DD 日期") from None
    if pd.isna(date) or value != date.strftime("%Y-%m-%d"):
        raise ValueError("留出起点须为 YYYY-MM-DD 日期")
    return value


def submit_dynamic_weights(service, document, key):
    replay = service.store.find_research_replay(document, key)
    if replay is not None:
        return replay
    if not has_saved_formulas(document):
        return service.store.create(document, _prepare(service, document), key)
    if not isinstance(service.store, PgTaskStore):
        raise RuntimeError("已保存公式的动态权重研究需要 PostgreSQL")
    try:
        with write_gate(service.store.engine) as connection:
            with connection.begin():
                replay = service.store.find_research_replay(document, key, connection=connection)
                if replay is not None:
                    return replay
                factors, references = _bind_factors(connection, document["factors"])
            execution = _prepare(service, document, bound_factors=factors)
            with connection.begin():
                lock_submissions(connection)
                replay = service.store.find_research_replay(document, key, connection=connection)
                if replay is not None:
                    return replay
                for identifier, revision in references.items():
                    _active_binding(connection, identifier, revision)
                selected = factors.as_list()
                for spec in selected:
                    if "saved_formula" in spec:
                        del spec["formula_version"]
                request = {**document, "factors": selected}
                return service.store.create(request, execution, key, connection=connection, submission=document)
    except MaintenanceBusy as error:
        raise TaskConflict(str(error)) from None


def _prepare(service, document, *, bound_factors=None):
    data, backtest, factors, rules, horizon, holdout = _inputs(document, bound_factors)
    relative, manifest, digest = lookup_snapshot_meta(service.data_root, data["snapshot_id"])
    if manifest.get("is_synthetic") is not True or manifest.get("universe_type") != "fixed_user_selection":
        raise ValueError("当前动态权重对照使用已冻结的合成固定股票池")
    pool = DataConfig(
        service.data_root / relative, manifest["start"], manifest["end"], data["codes"], manifest["benchmark"]
    )
    if not set(pool.codes) <= set(manifest["codes"]) or not 2 <= len(pool.codes) <= MAX_CODES:
        raise ValueError(f"须选该快照内 2 至 {MAX_CODES} 只股票")
    validate_execution_universe(pool.codes)
    if backtest.benchmark not in (None, pool.benchmark):
        raise ValueError("三组使用同一个快照基准")
    if backtest.topk > len(pool.codes) or backtest.initial_cash > 1e12:
        raise ValueError("持股数不能超过股票池，资金不超过一万亿元")
    if (
        not pd.Timestamp(pool.start).strftime("%Y-%m-%d")
        <= backtest.start
        < backtest.end
        <= pd.Timestamp(pool.end).strftime("%Y-%m-%d")
    ):
        raise ValueError("回测起止日期须在快照范围内，且至少包含两个交易日")
    if holdout is not None and not backtest.start < holdout <= backtest.end:
        raise ValueError("留出起点须晚于回测开始且位于回测区间")
    binding = None
    if uses_financials(factors):
        if "financial_version" not in document:
            raise ValueError("请确认表单显示的财务版本后提交")
        binding = pin_displayed_financials(factors, service.data_root, document["financial_version"])
    require_financial_coverage(binding, pool.codes, factors)
    execution = {
        "mode": DYNAMIC_WEIGHT_MODE,
        "snapshot_dir": relative.as_posix(),
        "data_version": manifest["id"],
        "files": manifest["files"],
        "manifest_sha256": digest,
        "codes": sorted(pool.codes),
        "backtest": asdict(backtest),
        **(
            {BOUND_FACTORS: json.dumps(factors.as_list(), ensure_ascii=False, allow_nan=False)}
            if bound_factors is not None
            else {"factors": factors.as_list()}
        ),
        "rules": asdict(rules),
        "holding_sessions": horizon,
        "holdout_start": holdout,
        **({"financials": binding.as_dict()} if binding else {}),
    }
    return execution


def _days(calendar, market, start, end):
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
    if (
        sessions.has_duplicates
        or sessions.hasnans
        or sessions.tz is not None
        or not sessions.is_monotonic_increasing
        or not sessions.equals(sessions.normalize())
        or not market.date.isin(sessions).all()
        or market.duplicated(["instrument", "date"]).any()
    ):
        raise ValueError("动态权重需要有序、无重复的快照交易日历")
    if "is_suspended" not in market or not pd.api.types.is_bool_dtype(market.is_suspended):
        raise ValueError("动态权重需要明确的逐股停牌状态")
    active = sessions[(sessions >= start) & (sessions <= end)]
    if len(active) < 2:
        raise ValueError("动态权重对照至少需要两个回测交易日")
    return sessions, active


def _public_months(trained, switches, account, rebalances, signal_rows, topk):
    rows_by_execution = {}
    for row in signal_rows:
        rows_by_execution.setdefault(row["execution_date"], []).append(row)
    by_month = {switch["month"]: switch for switch in switches}
    output = []
    for training, totals in zip(trained, account, strict=True):
        start, end = training["first_execution"], training["last_execution"]
        decision_dates = [day for day in rebalances if start <= day <= end]
        first_rebalance = next(iter(decision_dates), None)
        output.append(
            {
                **{
                    key: training[key]
                    for key in (
                        "month",
                        "first_execution",
                        "last_execution",
                        "signal_date",
                        "cutoff_at",
                        "training_evidence_cutoff_at",
                        "static_weights",
                        "previous_weights",
                        "target_weights",
                        "smoothed_weights",
                        "weights",
                        "fallback_reason",
                        "valid_signal_days",
                        "effective_sample_size",
                        "statistics",
                        "row_exclusions",
                    )
                },
                "training_start": training["window_dates"][0],
                "training_end": training["window_dates"][-1],
                "common_stock_range": [
                    min(counts, default=0),
                    max(counts, default=0),
                ]
                if (counts := [day["common_stocks"] for day in training["daily"] if day["rank_ic"] is not None])
                else [0, 0],
                "rebalance_dates": decision_dates,
                "first_rebalance": first_rebalance,
                "first_rebalance_topk": top_codes(rows_by_execution.get(first_rebalance, []), topk),
                "topk_change": by_month[training["month"]],
                "account": {
                    key: totals[key]
                    for key in (
                        "opening_account_yuan",
                        "opening_cash_yuan",
                        "closing_account_yuan",
                        "closing_cash_yuan",
                        "net_return",
                        "cost_yuan",
                        "average_daily_turnover",
                    )
                },
                "training_sha256": canonical_json_sha256(training["observations"]),
            }
        )
    return output


def _variant(run, rows, bound, totals, holdout, end):
    ledger = {key: run[key] for key in ("equity", "positions", "trades", "orders", "qlib_report")}
    reserved = _month_metrics(run, holdout, end)
    return {
        "binding": bound,
        "signals": rows,
        "months": totals,
        "holdout": reserved,
        "metrics": run["summary"]["metrics"],
        "account_sha256": canonical_json_sha256(ledger),
        **ledger,
    }


def run_dynamic_weight_task(context, request, execution):
    context.stage("prepare", "核对冻结行情、财务版本、股票与训练区间", 0)
    # Reuse the same verified projection and dataset registration used by fixed-pool research.
    selection = {**request, "data": {**request["data"], "codes": execution["codes"]}}
    frozen, data, registered = prepare_bound_snapshot(context, selection, execution)
    market, benchmark, calendar, manifest = frozen.inputs
    backtest = BacktestConfig(**execution["backtest"])
    factors = (
        read_bound_factors(execution)
        if BOUND_FACTORS in execution
        else FactorConfig(tuple(builtin_factor(item) for item in execution["factors"]))
    )
    rules = WeightRules(**execution["rules"])
    validate_warmup(data.start, data.end, backtest.start, factors, calendar)
    sessions, active = _days(calendar, market, backtest.start, backtest.end)
    if not pd.DatetimeIndex(benchmark.date).equals(sessions) or set(benchmark.instrument) != {to_qlib(data.benchmark)}:
        raise ValueError("冻结基准须逐日覆盖相同交易日历")
    instruments = sorted(to_qlib(code) for code in data.codes)
    holdout = execution["holdout_start"] or active[max(1, 3 * len(active) // 4)].strftime("%Y-%m-%d")
    months = month_schedule(sessions, backtest.start, backtest.end, holdout, rules.window_sessions)
    scheduled = rebalance_dates(sessions, backtest.start, backtest.end, backtest.rebalance_frequency)
    binding = financial_binding(execution, context.data_root)
    provenance = {
        **source_provenance(),
        **financial_provenance(binding, factors),
        "name": request["name"].strip(),
        "rule_version": RULE_VERSION,
        "availability_policy": AVAILABILITY_POLICY,
        "snapshot": frozen.binding(),
        "source": manifest["source"],
        "backtest": asdict(backtest),
        "factors": factors.as_list(),
        "rules": asdict(rules),
        "holding_sessions": execution["holding_sessions"],
        "holdout_start": holdout,
    }
    identifier = f"dynamic-weights-{canonical_json_sha256(provenance)}"
    dataset_id = registered["id"] if registered else None
    store = context.result_store_factory(dataset_id)
    outcome = {
        "data_version": manifest["id"],
        "backtest_run_id": identifier,
        **({"dataset_id": dataset_id} if dataset_id else {}),
    }
    if store.exists("backtests", identifier):
        return {**outcome, "backtest_reused": True}

    context.stage("factors", "按月训练衰减 Rank ICIR，并封存三组逐日信号", 1)
    fixed = {"equal": dict.fromkeys(factors.weights, 1.0 / len(factors.specs)), "static": factors.weights}
    history, exclusions, trained = train_schedule(
        market,
        sessions,
        factors,
        fundamentals_for(binding, factors, market),
        months,
        execution["holding_sessions"],
        rules,
    )
    signals, switches, coverage = build_test_signals(
        history,
        exclusions,
        trained,
        instruments,
        backtest.topk,
        fixed=fixed,
        rebalances=set(scheduled),
    )
    signal_sha = {name: canonical_json_sha256(rows) for name, rows in signals.items()}
    plan = {
        "schema_version": 2,
        **provenance,
        "decision_rebalances": scheduled,
        "signal_sha256": signal_sha,
        "weight_switch_topk": switches,
        "coverage": coverage,
        "months": trained,
    }

    context.stage("backtest", "使用同一日历、费率与撮合规则运行三个独立账户", 2)
    variants, primary = {}, None
    config = SimpleNamespace(backtest=backtest, data=data)
    inputs = (market, benchmark, sessions, instruments, months, None, None)
    with TemporaryDirectory(prefix="dynamic-weights-", dir=Path(context.runs_root)) as tmp:
        for kind, bound, _, rows, run, totals in execute_weight_variants(
            identifier, plan, config, inputs, signals, Path(tmp), fixed=fixed
        ):
            variants[kind] = _variant(run, rows, bound, totals, holdout, backtest.end)
            if kind == "dynamic":
                primary = run
    if primary is None or set(variants) != set(LABELS):
        raise ValueError("三组运行未完整完成，未发布对照")
    dynamic = variants["dynamic"]
    context.stage("publish", "发布三组净值、权重证据和实际成交账本", 3)
    # The dynamic account is the standard backtest entry, with the other two accounts in the same artifact.
    primary["summary"].update(id=identifier, name=request["name"].strip(), is_synthetic=True)
    primary["metadata"].update(
        data_version=manifest["id"],
        source=manifest["source"],
        provenance=provenance,
        limitations=["冻结合成行情与基准仅用于计算验证"],
        dynamic_weights={
            "rule_version": RULE_VERSION,
            "snapshot_sha256": frozen.manifest_sha256,
            "financial_version": binding.version if binding else None,
            "market_source": manifest["source"],
            "is_synthetic": True,
            "holdout_start": holdout,
            "weight_frequency": "monthly",
            "task_id": context.identifier,
            "rebalance_frequency": backtest.rebalance_frequency,
            "configuration": {
                "factors": factors.as_list(),
                "factor_labels": {spec.key: describe_spec(spec)["label"] for spec in factors.specs},
                "rules": asdict(rules),
                "holding_sessions": execution["holding_sessions"],
            },
            "variants": [
                {
                    "key": kind,
                    "label": LABELS[kind],
                    "metrics": variant["metrics"],
                    "equity": [{"date": row["date"], "equity": row["equity"]} for row in variant["equity"]],
                    "holdout": {key: variant["holdout"][key] for key in ("net_return", "max_drawdown", "cost_yuan")},
                    "account_sha256": variant["account_sha256"],
                }
                for kind, variant in variants.items()
            ],
            "months": _public_months(
                trained, switches, dynamic["months"], scheduled, dynamic["signals"], backtest.topk
            ),
        },
    )
    primary["dynamic_weight_plan"] = plan
    primary["dynamic_weight_variants"] = variants
    store.publish("backtests", identifier, primary)
    return {**outcome, "backtest_reused": False}


def weight_decision(result, day):
    """Read one scheduled comparison decision from the sealed dynamic account."""
    variant = result.get("dynamic_weight_variants", {}).get("dynamic")
    if variant is None or day not in result["dynamic_weight_plan"]["decision_rebalances"]:
        return None
    rows = [row for row in variant["signals"] if row["execution_date"] == day]
    targets = top_codes(rows, result["metadata"]["config"]["topk"])
    selected = {row["instrument"]: row for row in rows}
    orders = [row for row in variant["orders"] if row["date"] == day]
    held = {row["instrument"] for row in variant["positions"] if row["date"] == day}
    return {
        "date": day,
        "signal_date": rows[0]["date"],
        "targets": [
            {
                "instrument": instrument,
                "name": selected[instrument]["name"],
                "composite": selected[instrument]["composite"],
                "contributions": selected[instrument]["contributions"],
                "held": instrument in held,
                "filled": any(
                    row["instrument"] == instrument and row["side"] == "buy" and row["amount"] > 0 for row in orders
                ),
                "ordered": any(row["instrument"] == instrument and row["side"] == "buy" for row in orders),
            }
            for instrument in targets
        ],
        "orders": orders,
    }
