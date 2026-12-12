"""Backfill native Qlib evidence for candidates under their frozen validation plan."""

from math import fsum

from filelock import FileLock

from finance_quant.alpha_lab.artifacts import TRAIN_SELECTION, candidate_rows, folder, read, write
from finance_quant.alpha_lab.config import Plan
from finance_quant.alpha_lab.data import load_data, version_for
from finance_quant.alpha_lab.training import interval, native_validation_account


def validation_candidates(path, model, identifiers):
    train_selection = model.get("selection_policy") == TRAIN_SELECTION
    if train_selection and not set(identifiers) <= set(model["selected_ids"]):
        raise ValueError("验证段只回测冻结名单内的公式")
    candidates = candidate_rows(path, identifiers, train_selection=train_selection)
    if len(candidates) > 1 and any(not candidate["selected_goal"] for candidate in candidates):
        raise ValueError("批量补跑只支持已入池的公式")
    pairs = []
    for candidate in candidates:
        version = version_for(candidate["expression"], model["plan"]["data"]["fields"])
        if version.id != candidate["formula_id"]:
            raise ValueError("候选公式与归档标识不一致")
        pairs.append((candidate, version))
    return pairs


def _check_basis(model, execution):
    if model["plan"] != execution["plan"] or model["snapshot"] != execution["snapshot"]:
        raise ValueError("模型归档的验证口径已变更，请重新提交补跑")


def _link_validation(model_path, execution, formula_id, run_id, average_invested):
    with FileLock(str(model_path) + ".validation-link.lock", timeout=5):
        latest = read(model_path)
        _check_basis(latest, execution)
        latest["validation_runs"] = {**(latest.get("validation_runs") or {}), formula_id: run_id}
        latest["validation_execution"] = {
            **(latest.get("validation_execution") or {}),
            formula_id: {"run_id": run_id, "average_invested": average_invested},
        }
        write(model_path, latest)


def execute_candidate_validation(context, execution):
    model_id = execution["model_id"]
    path = folder(context.runs_root, model_id)
    model_path = path / "model.json"
    model = read(model_path)
    _check_basis(model, execution)
    pairs = validation_candidates(path, model, execution["candidate_ids"])
    plan = Plan.model_validate(execution["plan"])
    work = folder(context.runs_root, context.identifier)
    work.mkdir(parents=True, exist_ok=True)
    context.stage("prepare", "读取归档的验证区间、股票池和扣费规则", 0)
    frozen, sessions, _, _, config = load_data(context.data_root, work, plan, execution["snapshot"])
    left, right = interval(sessions, plan.periods.validation)
    result_store = context.result_store_factory()
    runs, failures = {}, {}
    for index, (_, version) in enumerate(pairs, 1):
        context.stage("backtest", f"单因子 Qlib 回测 {index} / {len(pairs)}", 3 * (index - 1) // len(pairs))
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
                formula_source={
                    "kind": "candidate_validation",
                    "model_id": model_id,
                    "formula_id": version.id,
                    "task_id": context.identifier,
                },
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
            invested = fsum(row["weight"] for row in account["positions"]) / (len(equity) - 1)
        except (ValueError, FileNotFoundError) as error:
            failures[version.id] = str(error)[:240]
            continue
        _link_validation(model_path, execution, version.id, run_id, invested)
        runs[version.id] = run_id
    context.stage("publish", f"已关联 {len(runs)} / {len(pairs)} 条单因子 Qlib 回测", 3)
    return {"alpha_lab_model": model_id, "validation_runs": runs, "validation_failures": failures}
