"""Compatibility worker for previously queued monthly samples."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from finance_quant.application.monthly_weights import (
    execute_weight_variants,
    prepare_monthly_weights,
    seal_monthly_plan,
)
from finance_quant.application.monthly_weights_sample import (
    PLAN_FILE,
    RULE_VERSION,
    registered_sample,
)
from finance_quant.application.task_context import register_snapshot_dataset
from finance_quant.storage import ResultStore

LABEL = "月度动态权重（合成试验）"


def _summary(plan, months):
    fields = (
        "month",
        "first_execution",
        "cutoff_at",
        "training_evidence_cutoff_at",
        "weights",
        "fallback_reason",
        "valid_signal_days",
    )
    return [
        {
            **{field: training[field] for field in fields},
            "cost_yuan": accounting["cost_yuan"],
            "average_daily_turnover": accounting["average_daily_turnover"],
        }
        for training, accounting in zip(plan["months"], months, strict=True)
    ]


def run_monthly_weight_task(context, request: dict, execution: dict) -> dict:
    context.stage("prepare", "核对合成股票池、历史版本和时点证据", 0)
    try:
        sample, pins = registered_sample(context.data_root, request["sample_id"])
        base = json.loads((sample / PLAN_FILE).read_bytes())
    except (OSError, KeyError):
        raise ValueError("月度动态权重样例原件暂不可读") from None
    if pins != execution["registration"]:
        raise ValueError("排队期间月度权重样例登记发生变化")
    base["research"]["backtest"] = execution["backtest"]
    plan_store = ResultStore(context.runs_root)
    context.stage("factors", "按截止时点计算并封存每月权重和逐日信号", 1)
    identifier, plan, config, inputs, signals = prepare_monthly_weights(
        base,
        data_root=sample / "data",
        store=plan_store,
        manifest_sha256=pins["manifest_sha256"],
        evidence_sha256=pins["evidence_sha256"],
    )
    seal_monthly_plan(plan_store, identifier, plan)
    ready = register_snapshot_dataset(config.data.root, request, context.repository, context.storage_root)
    dataset_id = ready["id"] if ready else None
    result_store = context.result_store_factory(dataset_id)
    backtest_id = "monthly-qlib-" + identifier.removeprefix("monthly-weights-")
    outcome = {
        "data_version": plan["snapshot"]["data_version"],
        "backtest_run_id": backtest_id,
        "monthly_plan_id": identifier,
        **({"dataset_id": dataset_id} if dataset_id else {}),
    }
    if result_store.exists("backtests", backtest_id):
        return {**outcome, "backtest_reused": True}
    context.stage("backtest", "Qlib 使用每月生效权重运行一个连续账户", 2)
    with TemporaryDirectory(prefix="fq-monthly-task-") as scratch:
        _, binding, _, rows, result, months = next(
            execute_weight_variants(identifier, plan, config, inputs, {"dynamic": signals["dynamic"]}, Path(scratch))
        )
    context.stage("publish", "发布月度权重、逐日信号和回测账本", 3)
    result["summary"].update(id=backtest_id, name=LABEL, is_synthetic=True)
    result["metadata"].update(
        data_version=outcome["data_version"],
        source="synthetic_monthly_weights",
        provenance={**plan["runtime"], "frozen_snapshot": plan["snapshot"], **binding},
        monthly_weights={
            "plan_id": identifier,
            "rule_version": RULE_VERSION,
            "snapshot_sha256": plan["snapshot"]["manifest_sha256"],
            "availability_sha256": plan["evidence"]["sha256"],
            "signal_sha256": binding["signal_sha256"],
            "months": _summary(plan, months),
            "weight_switch_topk": plan["weight_switch_topk"],
        },
        limitations=["冻结合成行情仅用于核对权重、交易及账户记录"],
    )
    result["monthly_weight_plan"] = plan
    result["monthly_weight_signals"] = rows
    result["monthly_weight_accounts"] = months
    result_store.publish("backtests", backtest_id, result)
    return {**outcome, "backtest_reused": False}
