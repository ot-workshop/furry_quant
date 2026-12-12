"""Project immutable candidate rows and task-specific Qlib reports without changing selection."""

from math import fsum

from finance_quant.research.performance import RISK_FREE_RATE, daily_nav

REPORT_FIELDS = {
    "validation_net": "total_return",
    "sharpe": "sharpe_ratio",
    "volatility": "volatility",
    "drawdown": "max_drawdown",
}


def account_performance(account, risk_free_rate):
    equity = account["equity"]
    stats = daily_nav([point["equity"] for point in equity], risk_free_rate)
    if stats is None:
        raise ValueError("单因子账户净值序列无效")
    turnover = account["summary"]["metrics"]["avg_turnover"]
    invested = fsum(row["weight"] for row in account["positions"]) / (len(equity) - 1)
    return stats, turnover, invested


def validation_receipt(account, run_id, source, risk_free_rate):
    if account["metadata"].get("formula_source") != source or account["summary"]["id"] != run_id:
        raise ValueError("单因子账户来源与补跑任务不一致")
    stats, turnover, invested = account_performance(account, risk_free_rate)
    return {
        "run_id": run_id,
        "task_id": source["task_id"],
        "average_invested": invested,
        "metrics": {**{key: stats.metrics[name] for key, name in REPORT_FIELDS.items()}, "turnover": turnover},
    }


def candidate_evidence(model, row, read_backtest, *, run_id=None):
    """Use the exact selected run. Never substitute another candidate or change archive ranking."""
    formula = row["formula_id"]
    current = (model.get("validation_runs") or {}).get(formula)
    original = (model.get("original_validation_runs", model.get("validation_runs")) or {}).get(formula)
    target = current if run_id is None else run_id
    binding = (model.get("validation_execution") or {}).get(formula, {})
    if target != current:
        binding = next(
            (
                entries[formula]
                for entries in model.get("validation_history", {}).values()
                if entries.get(formula, {}).get("run_id") == target
            ),
            {},
        )
    if run_id is not None and (not run_id or target not in (current, original, binding.get("run_id"))):
        raise ValueError("指定的回测不属于该候选公式")
    result = {**row, "validation_run_id": target}
    if not target or target != binding.get("run_id"):
        return result
    # Before report receipts were stored only the last link and exposure survived.
    if "metrics" not in binding:
        account = read_backtest(target)
        if not account:
            return {
                **result,
                **dict.fromkeys((*REPORT_FIELDS, "turnover")),
                "average_invested": binding.get("average_invested"),
            }
        source = account.get("metadata", {}).get("formula_source") or {}
        if (
            source.get("kind") != "candidate_validation"
            or source.get("formula_id") != formula
            or source.get("model_id") != model.get("id")
            or not source.get("task_id")
        ):
            raise ValueError("历史补跑来源与候选公式不一致")
        rate = model["plan"].get("reward", {}).get("risk_free_rate", RISK_FREE_RATE)
        binding = validation_receipt(account, target, source, rate)
    failures = model.get("original_validation_failures", {}) or {}
    result["original_validation"] = {
        "run_id": original,
        "failure": failures.get(formula),
        **{k: row.get(k) for k in (*REPORT_FIELDS, "turnover", "average_invested", "validation_rank_ic")},
    }
    result.update(
        binding["metrics"], average_invested=binding["average_invested"], validation_task_id=binding["task_id"]
    )
    return result
