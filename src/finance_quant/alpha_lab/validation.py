"""Backfill native Qlib evidence for candidates under their frozen validation plan."""

from filelock import FileLock

from finance_quant.alpha_lab.artifacts import folder, read, write
from finance_quant.alpha_lab.config import Plan
from finance_quant.alpha_lab.data import load_data, snapshot_result_store
from finance_quant.alpha_lab.evidence import validation_receipt
from finance_quant.alpha_lab.inputs import bound_candidates, check_model_binding, load_model
from finance_quant.alpha_lab.resources import register_archive
from finance_quant.alpha_lab.scoring import interval, native_validation_account


def validation_candidates(path, model, identifiers):
    pairs = bound_candidates(path, model, identifiers)
    if len(pairs) > 1 and any(not row["selected_goal"] for row, _ in pairs):
        raise ValueError("批量补跑只支持已入池的公式")
    return pairs


def _check_basis(model, execution):
    if model["plan"] != execution["plan"] or model["snapshot"] != execution["snapshot"]:
        raise ValueError("模型归档的验证口径已变更，请重新提交补跑")


def _link_validation(model_path, execution, formula_id, receipt):
    with FileLock(str(model_path) + ".validation-link.lock", timeout=5):
        latest = read(model_path)
        _check_basis(latest, execution)
        check_model_binding(model_path.parent, latest, execution)
        latest.setdefault("original_validation_runs", dict(latest.get("validation_runs") or {}))
        latest.setdefault("original_validation_failures", dict(latest.get("validation_failures") or {}))
        history = latest.setdefault("validation_history", {}).setdefault(receipt["task_id"], {})
        if formula_id in history:
            if history[formula_id] != receipt:
                raise ValueError("同一补跑任务的报告记录发生变化")
            return  # A delayed retry may not replace a newer successful link.
        history[formula_id] = receipt
        latest["validation_runs"] = {**(latest.get("validation_runs") or {}), formula_id: receipt["run_id"]}
        latest["validation_execution"] = {**(latest.get("validation_execution") or {}), formula_id: receipt}
        latest["validation_failures"] = dict(latest.get("validation_failures") or {})
        latest["validation_failures"].pop(formula_id, None)
        write(model_path, latest)


def execute_candidate_validation(context, execution):
    model_id = execution["model_id"]
    path, model = load_model(context.runs_root, model_id)
    model_path = path / "model.json"
    check_model_binding(path, model, execution)
    _check_basis(model, execution)
    pairs = validation_candidates(path, model, execution["candidate_ids"])
    plan = Plan.model_validate(execution["plan"])
    work = folder(context.runs_root, context.identifier)
    work.mkdir(parents=True, exist_ok=True)
    context.stage("prepare", "读取归档的验证区间、股票池和扣费规则", 0)
    frozen, sessions, _, _, config = load_data(context.data_root, work, plan, execution["snapshot"])
    left, right = interval(sessions, plan.periods.validation)
    result_store = snapshot_result_store(context, frozen, plan)
    runs, failures = {}, {}
    for index, (_, version) in enumerate(pairs, 1):
        context.stage("backtest", f"单因子 Qlib 回测 {index} / {len(pairs)}", 3 * (index - 1) // len(pairs))
        source = {
            "kind": "candidate_validation",
            "model_id": model_id,
            "formula_id": version.id,
            "task_id": context.identifier,
        }
        try:
            account, run_id = native_validation_account(
                plan,
                frozen,
                sessions,
                config,
                result_store,
                version,
                left,
                right,
                formula_source=source,
            )
            if account is None or not run_id:
                raise ValueError("验证期缺少满足原规则的单因子信号")
            if account.get("metadata", {}).get("engine") != "qlib" or not all(
                isinstance(account.get(key), list) for key in ("trades", "orders", "equity", "positions")
            ):
                raise ValueError("Qlib 回测未生成完整的账户记录")
            equity = account["equity"]
            if len(equity) != right - left + 1 or [equity[1]["date"], equity[-1]["date"]] != [
                sessions[left + 1].strftime("%Y-%m-%d"),
                sessions[right].strftime("%Y-%m-%d"),
            ]:
                raise ValueError("Qlib 账户日期与归档验证区间不一致")
            receipt = validation_receipt(account, run_id, source, plan.reward.risk_free_rate)
            register_archive(
                result_store,
                "backfill",
                context.identifier,
                model_id,
                "单因子 Qlib 补跑",
                [("backfill", version.id, run_id)],
                formula_id=version.id,
                model_binding=execution.get("model_binding"),
            )
        except (ValueError, FileNotFoundError) as error:
            failures[version.id] = str(error)[:240]
            continue
        _link_validation(model_path, execution, version.id, receipt)
        runs[version.id] = run_id
    context.stage("publish", f"已关联 {len(runs)} / {len(pairs)} 条单因子 Qlib 回测", 3)
    return {
        "dataset_id": getattr(result_store, "dataset_id", None),
        "alpha_lab_model": model_id,
        "validation_runs": runs,
        "validation_failures": failures,
    }
