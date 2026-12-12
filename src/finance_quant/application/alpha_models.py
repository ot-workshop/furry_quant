"""Versioned checkpoints for the independent Transformer training queue."""

from functools import partial
from time import monotonic

import pandas as pd

from finance_quant.application.alpha_search import _coverage, _portfolio_score, _stage_rows, _train_batch, _version
from finance_quant.application.alpha_search_model import transformer_binding, transformer_proposer
from finance_quant.application.rolling_validation import _decision_limits, _window_plan
from finance_quant.checksums import canonical_json_sha256
from finance_quant.research.alpha_batch_rewards import BatchRewards
from finance_quant.research.fundamentals import load_fundamentals
from finance_quant.task_contracts import ALPHA_MODEL_TRAINING


def training_job(task_store, identifier):
    task = task_store.get(identifier, private=True)
    if task.pop("execution").get("mode") != ALPHA_MODEL_TRAINING:
        raise FileNotFoundError(identifier)
    return task


def model_receipt(task_store, identifier):
    task = training_job(task_store, identifier)
    receipt = (task["result"] or {}).get("alpha_model")
    if task["status"] not in {"succeeded", "interrupted"} or not receipt or not receipt["segments"]:
        raise ValueError("所选训练任务尚无已保存的模型")
    return receipt


def verify_model(receipt, plan, runtime):
    if runtime is None or any(
        runtime[key] != receipt["runtime"][key]
        for key in ("engine", "worker_sha256", "protocol_sha256", "grammar_sha256")
    ):
        raise ValueError("已保存模型的词表或运行版本不兼容")
    if not set(receipt["fields"]).issubset(plan["field_names"]):
        raise ValueError("请选中已保存模型使用的全部计算字段")
    if plan["mode"] == "transformer" and set(receipt["fields"]) != set(plan["field_names"]):
        raise ValueError("续训使用父模型的同一组字段")
    matching = 0
    for horizon in plan["horizon_ids"]:
        for number, fold in enumerate(plan["folds"], 1):
            segment = receipt["segments"].get(f"{horizon}:{number}")
            if segment is None and plan["mode"] == "transformer":
                continue
            if segment is None or segment["cutoff"][:10] >= fold["validation"][0]:
                raise ValueError("所选模型没有对应折次，或使用了该折验证期之后的数据")
            matching += 1
    if not matching:
        raise ValueError("所选模型没有可续训的对应折次")


def _checkpoints(store, receipt):
    document = store.read_experiment_record(receipt["id"], "checkpoint")
    if canonical_json_sha256(document) != receipt["checkpoint_sha256"]:
        raise ValueError("模型检查点摘要校验失败")
    return document


def selected_seed_overrides(receipt, selections, plan):
    windows = {
        f"{horizon}:{number}": fold for horizon in plan["horizon_ids"] for number, fold in enumerate(plan["folds"], 1)
    }
    if not isinstance(selections, dict) or not selections or not selections.keys() <= windows.keys():
        raise ValueError("训练候选须匹配研究的持有周期和折次")
    allowed = set(plan["field_names"])
    overrides = {}
    for key, indices in selections.items():
        origin = receipt["segments"].get(key)
        if origin is None or origin["cutoff"][:10] >= windows[key]["validation"][0]:
            raise ValueError("训练候选使用的数据须早于对应折的验证起点")
        candidates = origin["candidates"]
        if (
            not isinstance(indices, list)
            or not indices
            or len(indices) > len(candidates)
            or any(type(index) is not int or not 0 <= index < len(candidates) for index in indices)
            or len(set(indices)) != len(indices)
        ):
            raise ValueError("训练候选编号无效")
        by_id = {}
        for expression in [*(candidates[index] for index in indices), *plan["seeds"]]:
            by_id.setdefault(_version(expression, allowed).id, expression)
        if len(by_id) > plan["budget"]["candidates_per_fold"]:
            raise ValueError("本折种子数量超过候选名额")
        overrides[key] = list(by_id.values())
    return overrides


def _training_scope(plan, config, frozen):
    market, _, calendar, _ = frozen.inputs
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
    windows = _window_plan(plan["folds"], sessions, config.backtest)
    instruments = tuple(sorted(market.instrument.unique()))
    financials = load_fundamentals(config.financials, config.data.codes) if config.financials else None
    return market, sessions, windows, instruments, financials


def replay_training_scores(plan, config, frozen, evidence, segments):
    """Recalculate scores for saved candidates from before scores were persisted."""
    market, sessions, windows, instruments, financials = _training_scope(plan, config, frozen)
    days = sessions.strftime("%Y-%m-%d").tolist()
    allowed = set(plan["field_names"])
    scores = {}
    for key, segment in segments.items():
        horizon, number = key.split(":")
        fold = windows[int(number) - 1]
        limit = _decision_limits(fold, days)["train"]
        if limit["cutoff"] != segment["cutoff"]:
            raise ValueError("训练候选的冻结日期已变化")
        labels = _stage_rows(market, sessions, instruments, evidence, horizon, fold["train"]["days"], **limit)
        rewards = BatchRewards(
            market,
            sessions,
            instruments,
            max(row["date"] for row in labels),
            plan["field_names"],
            labels,
            financials,
            plan["min_valid_days"],
        )
        scores[key] = [rewards.reward(_version(expression, allowed).expression) for expression in segment["candidates"]]
    return scores


def train_models(context, plan, config, frozen, evidence, *, parent_id=None):
    store = context.result_store_factory()
    fields = plan["field_names"]
    previous = {}
    if parent_id:
        parent = model_receipt(context.store, parent_id)
        verify_model(parent, plan, plan["model"])
        fields = parent["fields"]
        previous = _checkpoints(store, parent)
    plan = {**plan, "field_names": fields}
    market, sessions, windows, instruments, financials = _training_scope(plan, config, frozen)
    days = sessions.strftime("%Y-%m-%d").tolist()
    deadline = monotonic() + plan["budget"]["total_seconds"]
    saved, segments, skipped = {}, {}, {}
    tasks = [(horizon, number, fold) for horizon in plan["horizon_ids"] for number, fold in enumerate(windows, 1)]
    for index, (horizon, number, fold) in enumerate(tasks):
        key = f"{horizon}:{number}"
        if monotonic() >= deadline:
            skipped[key] = "total_budget_exhausted"
            continue
        limit = _decision_limits(fold, days)["train"]
        labels = _stage_rows(market, sessions, instruments, evidence, horizon, fold["train"]["days"], **limit)
        if _coverage(labels)["valid_signal_days"] < plan["min_valid_days"]:
            skipped[key] = "insufficient_mature_labels"
            continue
        stage = partial(context.stage, "factors", completed=min(3, index * 4 // len(tasks)))
        stage(f"训练 {horizon} 第 {number} 折")

        def save(payload, key=key):
            saved[key] = payload

        proposals, receipt, stop = _train_batch(
            plan,
            horizon,
            number,
            labels,
            market,
            sessions,
            instruments,
            financials,
            min(deadline, monotonic() + plan["budget"]["seconds_per_fold"]),
            transformer_proposer,
            lambda: False,
            stage,
            checkpoint=previous.get(key),
            save_checkpoint=save,
            net_score=(
                partial(_portfolio_score, config, frozen, sessions, fold["train"], limit["cutoff"])
                if plan["training"].get("reward") == "net_return"
                else None
            ),
        )
        if key in saved:
            segments[key] = {
                **receipt,
                "train": plan["folds"][number - 1]["train"],
                "cutoff": limit["cutoff"],
                "candidates": [proposal["expression"] for proposal in proposals],
                "candidate_rank_ic": [proposal["model_evidence"]["training_rank_ic"] for proposal in proposals],
                "candidate_rewards": [proposal["model_evidence"]["training_reward"] for proposal in proposals],
            }
        if stop:
            skipped[key] = stop
    if saved:
        store.publish_experiment_record(context.identifier, "checkpoint", saved)
    return {
        "id": context.identifier,
        "parent_id": parent_id,
        "fields": fields,
        "runtime": plan["model"],
        "snapshot_id": plan["snapshot"]["data_version"],
        "reward_metric": plan["training"].get("reward", "rank_ic"),
        "segments": segments,
        "skipped": skipped,
        "checkpoint_sha256": canonical_json_sha256(saved) if saved else None,
    }


def frozen_proposals(store, receipt, plan, cancelled):
    runtime = transformer_binding(receipt["runtime"]["device"]) or transformer_binding("cpu")
    verify_model(receipt, plan, runtime)
    checkpoint = _checkpoints(store, receipt)
    model_plan = {**plan, "field_names": receipt["fields"], "model": runtime}
    allowed = set(plan["field_names"])

    def generate(horizon, fold, deadline):
        proposals = []
        seeds = plan.get("seed_overrides", {}).get(f"{horizon}:{fold}", plan["seeds"])
        seen = {_version(seed, allowed).id for seed in seeds}
        with transformer_proposer(model_plan, horizon, fold, deadline, cancelled=cancelled) as proposer:
            restored = proposer.restore(checkpoint[f"{horizon}:{fold}"], deadline=deadline)
            if restored["weights_sha256"] != receipt["segments"][f"{horizon}:{fold}"]["final_weights_sha256"]:
                raise ValueError("模型权重摘要校验失败")
            samples = proposer.propose_batch(max(32, 4 * plan["budget"]["candidates_per_fold"]), deadline=deadline)
            for tokens in samples:
                expression = proposer.grammar.decode(tokens)
                identifier = _version(expression, allowed).id
                if identifier not in seen:
                    seen.add(identifier)
                    proposals.append({"expression": expression, "parent_id": None, "operator": "saved_transformer"})
        return proposals

    return generate
