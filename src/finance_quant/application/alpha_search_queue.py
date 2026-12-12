"""Prepare a configurable Alpha-GPT task with immutable data and budget bindings."""

from __future__ import annotations

from functools import partial

import pandas as pd

from finance_quant.application.alpha_models import (
    frozen_proposals,
    model_receipt,
    replay_training_scores,
    selected_seed_overrides,
    train_models,
    verify_model,
)
from finance_quant.application.alpha_search import (
    BUDGET_LIMITS,
    DEFAULT_TRAINING,
    MODES,
    TRAINING_LIMITS,
    _evidence_digest,
    freeze_alpha_search,
    run_alpha_search,
)
from finance_quant.application.alpha_search_model import DEVICES, transformer_binding, transformer_proposer
from finance_quant.application.research_requests import (
    _fields,
    financial_summary,
    lookup_snapshot_meta,
    project_snapshot,
    snapshot_registry,
)
from finance_quant.application.task_context import TaskContext, register_snapshot_dataset
from finance_quant.configuration import BacktestConfig, DataConfig, ResearchConfig
from finance_quant.data.execution_universe import validate_execution_universe
from finance_quant.data.financials import FinancialBinding, financial_root
from finance_quant.data.market import freeze_market_snapshot, load_frozen_snapshot
from finance_quant.data.snapshot_sources import is_synthetic_snapshot, snapshot_source_metadata
from finance_quant.data.validation_config import CrosscheckConfig
from finance_quant.research.alpha_horizons import horizon_options
from finance_quant.research.factor_expression import FIELDS, FINANCIAL_INPUTS
from finance_quant.research.rolling_maturity import MIN_STOCKS, aware, signal_day
from finance_quant.task_contracts import ALPHA_MODEL_TRAINING, ALPHA_SEARCH_MODE, TaskConflict

BUDGET_FIELDS = {
    "candidate_count": "candidates_per_fold",
    "fold_seconds": "seconds_per_fold",
    "total_seconds": "total_seconds",
}
REQUEST_FIELDS = ("mode", "snapshot_id", "codes", "fields", "seeds", "folds", "horizon_ids", *BUDGET_FIELDS)
MAX_STOCKS = 50


def _days(calendar, manifest):
    covered = calendar.date.between(pd.Timestamp(manifest["start"]), pd.Timestamp(manifest["end"]))
    return calendar.loc[calendar.is_open & covered, "date"].dt.strftime("%Y-%m-%d").tolist()


def _default_folds(days):
    years = sorted({day[:4] for day in days})
    yearly = [[day for day in days if day.startswith(year)] for year in years]
    full = [year for year in yearly if len(year) >= 225]
    if len(full) >= 2:
        return [
            {
                "train": [year[0], year[119]],
                "validation": [year[122], year[161]],
                "test": [year[164], year[223]],
                "observation_end": year[-1],
            }
            for year in full[-2:]
        ]
    half = len(days) // 2
    if half < 24:
        return []
    train = min(120, half // 2)
    validation = min(40, half // 5)
    test = min(60, half - train - validation - 7)
    return [
        {
            "train": [days[start], days[start + train - 1]],
            "validation": [days[start + train + 2], days[start + train + validation + 1]],
            "test": [days[start + train + validation + 4], days[start + train + validation + test + 3]],
            "observation_end": days[start + half - 1],
        }
        for start in (0, half)
    ]


def available_formula_fields(market_columns, financial):
    return [
        name
        for name, columns in FIELDS.items()
        if (bool(financial) if name in FINANCIAL_INPUTS else set(columns).issubset(market_columns))
    ]


def alpha_search_options(service):
    financial = financial_summary(service.data_root)
    devices = {device: transformer_binding(device) is not None for device in DEVICES}
    snapshots = []
    for identifier, (market, _, calendar, manifest) in snapshot_registry(service.data_root).items():
        if manifest.get("universe_type", "fixed_user_selection") != "fixed_user_selection":
            continue
        days = _days(calendar, manifest)
        defaults = _default_folds(days)
        if len(manifest["codes"]) < MIN_STOCKS or not defaults:
            continue
        source = snapshot_source_metadata(manifest)
        snapshots.append(
            {
                "id": identifier,
                "label": f"{source['source_label']} · {identifier} · {len(manifest['codes'])} 只",
                **source,
                "is_subset": "projection" in manifest,
                "version": identifier,
                "start": days[0],
                "end": days[-1],
                "sessions": len(days),
                "codes": sorted(manifest["codes"]),
                "fields": available_formula_fields(market.columns, financial),
                "financial_version": financial["version"] if financial else None,
                "defaults": defaults,
            }
        )
    snapshots.sort(key=lambda row: (row["is_subset"], row["is_synthetic"], row["id"]))
    return {
        "modes": [
            {
                "id": mode,
                "available": mode != "transformer" or any(devices.values()),
                "reason": "此实例尚未配置 CPU 或 CUDA Transformer 运行环境"
                if mode == "transformer" and not any(devices.values())
                else None,
            }
            for mode in MODES
        ],
        "snapshots": snapshots,
        "horizons": horizon_options(),
        "transformer": {
            "devices": devices,
            "defaults": DEFAULT_TRAINING,
            "limits": {key: list(value) for key, value in TRAINING_LIMITS.items()},
        },
        "limits": {
            "min_codes": MIN_STOCKS,
            "max_codes": MAX_STOCKS,
            **{key: BUDGET_LIMITS[name][1] for key, name in BUDGET_FIELDS.items()},
        },
    }


def _request(search):
    _fields(
        search,
        REQUEST_FIELDS,
        ("financial_version", "device", "training", "model_version", "model_seeds"),
        label="自动因子搜索",
    )
    return {"name": "自动因子搜索", "formula_action": ALPHA_SEARCH_MODE, "parameters": search}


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


def _quote_availability(frozen):
    market, _, calendar, manifest = frozen.inputs
    # Fixed historical archives do not certify vendor release times or revisions.
    # Use the daily research close for retrospective labels and keep the plan unverified.
    clock = "15:00" if is_synthetic_snapshot(manifest) else "18:00"
    times = {day: aware(f"{day}T{clock}:00+08:00") for day in _days(calendar, manifest)}
    return {
        (day.strftime("%Y-%m-%d"), instrument): times[day.strftime("%Y-%m-%d")]
        for day, instrument in market[["date", "instrument"]].itertuples(index=False, name=None)
        if day.strftime("%Y-%m-%d") in times
    }


def prepare_alpha_search(service, search):
    """Validate and pin a search without inserting a task or consuming its key."""
    request = _request(search)
    snapshot_id, codes, names = search["snapshot_id"], search["codes"], search["fields"]
    if not isinstance(snapshot_id, str) or not snapshot_id or len(snapshot_id) > 100:
        raise ValueError("请从列表选择行情数据集")
    if (
        not isinstance(codes, list)
        or not MIN_STOCKS <= len(codes) <= MAX_STOCKS
        or any(not isinstance(code, str) for code in codes)
        or len(set(codes)) != len(codes)
    ):
        raise ValueError(f"请选择 {MIN_STOCKS} 至 {MAX_STOCKS} 只不同股票")
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(name, str) or name not in FIELDS for name in names)
    ):
        raise ValueError("请选择可计算字段")
    if search["mode"] not in MODES:
        raise ValueError("请选择搜索方式")
    if search["mode"] == "transformer":
        device = search.get("device", "cpu")
        if device not in DEVICES:
            raise ValueError("Transformer 设备须为 CPU 或 GPU")
        model = transformer_binding(device)
        if model is None:
            raise ValueError(f"当前环境无法在 {'GPU（CUDA）' if device == 'cuda' else 'CPU'} 上运行 Transformer")
        training = search.get("training", DEFAULT_TRAINING)
        if training is None:
            raise ValueError("请提供 Transformer 批次训练设置")
    else:
        if "device" in search or "training" in search:
            raise ValueError("批次训练与设备选择仅适用于 Transformer")
        model, training = None, None
    raw_folds = search["folds"]
    if not isinstance(raw_folds, list) or len(raw_folds) != 2:
        raise ValueError("请输入两折研究区间")
    cutoffs, folds = [], []
    for fold in raw_folds:
        _fields(fold, ("train", "validation", "test", "observation_end"), label="研究区间")
        dates = {}
        for section in ("train", "validation", "test"):
            values = fold[section]
            if not isinstance(values, list) or len(values) != 2:
                raise ValueError("每个区间都须填写开始和结束日期")
            dates[section] = [signal_day(value) for value in values]
        folds.append(dates)
        cutoffs.append(signal_day(fold["observation_end"]))
    relative, manifest, digest = lookup_snapshot_meta(service.data_root, snapshot_id)
    if manifest.get("universe_type", "fixed_user_selection") != "fixed_user_selection":
        raise ValueError("AlphaGPT 搜索需要已发布的固定股票池")
    if not set(codes).issubset(manifest["codes"]):
        raise ValueError("股票不在所选快照中")
    validate_execution_universe(codes)
    parent = load_frozen_snapshot(
        service.data_root,
        {
            "snapshot_dir": relative.as_posix(),
            "manifest_sha256": digest,
            "data_version": snapshot_id,
            "files": manifest["files"],
        },
    )
    days = _days(parent.inputs[2], parent.inputs[3])
    if not days or any(start < days[0] or end > days[-1] for fold in folds for start, end in fold.values()):
        raise ValueError("训练、验证和留出区间须在冻结行情的覆盖范围内")
    if any(cutoff < fold["test"][1] or cutoff > days[-1] for cutoff, fold in zip(cutoffs, folds, strict=True)):
        raise ValueError("观察截止须覆盖留出信号并位于行情范围内")
    chosen = project_snapshot(parent.root, tuple(sorted(codes)), service.data_root, frozen_parent=parent)
    frozen = parent if chosen == parent.root else freeze_market_snapshot(service.data_root, chosen)
    financial = None
    if set(FINANCIAL_INPUTS).intersection(names):
        version = search.get("financial_version")
        if version is not None and not isinstance(version, str):
            raise ValueError("财务版本无效")
        summary = financial_summary(service.data_root, version=version)
        if summary is None:
            raise ValueError("所选财务版本不可用，请刷新数据集后重试")
        financial = FinancialBinding(financial_root(service.data_root), summary["version"])
    portfolio = BacktestConfig(days[0], days[-1], topk=max(1, min(5, len(codes) // 2)), rebalance_frequency="daily")
    config = _config(frozen, service.runs_root, portfolio, financial)
    plan = freeze_alpha_search(
        config,
        frozen,
        _quote_availability(frozen),
        horizon_ids=search["horizon_ids"],
        mode=search["mode"],
        folds=folds,
        observation_cutoffs=[f"{day}T18:00:00+08:00" for day in cutoffs],
        budget={name: search[field] for field, name in BUDGET_FIELDS.items()},
        field_names=names,
        seeds=search["seeds"],
        certification="synthetic" if is_synthetic_snapshot(manifest) else "unverified",
        model=model,
        training=training,
        model_version=search.get("model_version"),
    )
    if "model_seeds" in search:
        imported = search["model_seeds"]
        _fields(imported, ("model_id", "segments"), label="训练候选")
        if plan["mode"] != "mutation" or not isinstance(imported["model_id"], str):
            raise ValueError("请选择因子研究使用的训练候选")
        origin = model_receipt(service.store, imported["model_id"])
        plan["seed_overrides"] = selected_seed_overrides(origin, imported["segments"], plan)
    if plan.get("model_version"):
        seed_slots = max(len(plan["seeds"]), *(len(rows) for rows in plan.get("seed_overrides", {}).values()), 0)
        if plan["budget"]["candidates_per_fold"] - seed_slots < 2:
            raise ValueError("请为已训练模型和公式变异各留至少一个验证名额")
        receipt = model_receipt(service.store, plan["model_version"])
        runtime = transformer_binding(receipt["runtime"]["device"]) or transformer_binding("cpu")
        verify_model(receipt, plan, runtime)
    return request, {"mode": ALPHA_SEARCH_MODE, "plan": plan, "source_snapshot": parent.binding()}


def submit_alpha_search(connection, service, search, key):
    request = _request(search)
    with connection.begin():
        replay = service.store.find_research_replay(request, key, connection=connection)
    if replay is not None:
        return replay
    request, execution = prepare_alpha_search(service, search)
    with connection.begin():
        return service.store.create(request, execution, key, connection=connection)


def submit_alpha_training(connection, service, document, key):
    _fields(document, ("search",), ("parent_id",), label="Transformer 训练")
    search = document["search"]
    _request(search)
    if search["mode"] != "transformer" or search["seeds"] or {"model_version", "model_seeds"} & search.keys():
        raise ValueError("独立训练使用 Transformer 的基础词表")
    request = {"name": "Transformer 模型训练", "formula_action": ALPHA_MODEL_TRAINING, "parameters": search}
    parent_id = document.get("parent_id")
    if parent_id is not None:
        if not isinstance(parent_id, str):
            raise ValueError("父模型版本无效")
        request["parent_id"] = parent_id
    with connection.begin():
        replay = service.store.find_research_replay(request, key, connection=connection)
    if replay is not None:
        return replay
    _, execution = prepare_alpha_search(service, search)
    plan = execution["plan"]
    if parent_id is not None:
        verify_model(model_receipt(service.store, parent_id), plan, plan["model"])
    with connection.begin():
        return service.store.create(
            request, {**execution, "mode": ALPHA_MODEL_TRAINING, "parent_id": parent_id}, key, connection=connection
        )


def read_alpha_search(service, identifier):
    task = service.store.get(identifier, private=True)
    execution = task.pop("execution")
    if execution.get("mode") != ALPHA_SEARCH_MODE:
        raise FileNotFoundError(identifier)
    return {
        "task": task,
        "plan": task["request"]["parameters"],
        "bindings": execution["plan"],
        "stop_requested": execution.get("stop_requested", False),
        "result": (task["result"] or {}).get("alpha_search"),
    }


def sealed_alpha_candidate(connection, service, selection):
    task = service.store.get(selection["alpha_task_id"], private=True, connection=connection)
    execution = task["execution"]
    report = (task["result"] or {}).get("alpha_search")
    if execution.get("mode") != ALPHA_SEARCH_MODE or task["status"] != "succeeded" or not report:
        raise TaskConflict("请等待本轮搜索结果封存")
    if type(selection["fold"]) is not int:
        raise ValueError("候选折次无效")
    matched = next(
        (
            attempt
            for horizon in report["horizons"]
            if horizon["horizon_id"] == selection["horizon_id"]
            for fold in horizon["folds"]
            if fold["fold"] == selection["fold"]
            for attempt in fold.get("attempts", [])
            if attempt.get("can_preview") and attempt["formula_id"] == selection["formula_id"]
        ),
        None,
    )
    if matched is None:
        raise ValueError("候选不在所选周期和折次的有效结果中")
    plan = execution["plan"]
    return (
        matched,
        plan,
        {
            **selection,
            "selection_sha256": report["selection_sha256"],
            "snapshot": plan["snapshot"],
            "financials": plan["financials"],
            **({"model_version": plan["model_version"]} if plan.get("model_version") else {}),
        },
    )


def _bound_inputs(data_root, runs_root, plan):
    frozen = load_frozen_snapshot(data_root, plan["snapshot"])
    financial = (
        FinancialBinding.from_dict(financial_root(data_root), plan["financials"]) if plan["financials"] else None
    )
    return _config(frozen, runs_root, BacktestConfig(**plan["portfolio"]), financial), frozen


def alpha_model_candidate_scores(service, identifier):
    task = service.store.get(identifier, private=True)
    execution = task["execution"]
    if execution["mode"] != ALPHA_MODEL_TRAINING:
        raise FileNotFoundError(identifier)
    receipt = (task["result"] or {}).get("alpha_model") or {}
    segments = receipt.get("segments", {})
    scored, legacy = {}, {}
    for key, segment in segments.items():
        if "candidate_rank_ic" in segment:
            scored[key] = {
                "values": segment["candidate_rank_ic"],
                "source": "recorded",
                **(
                    {"net_returns": segment["candidate_rewards"]}
                    if segment.get("reward_metric") == "net_return"
                    else {}
                ),
            }
        elif segment.get("candidates"):
            legacy[key] = segment
    if legacy:
        plan = execution["plan"]
        config, frozen = _bound_inputs(service.data_root, service.runs_root, plan)
        evidence = _quote_availability(frozen)
        if _evidence_digest(evidence) != plan["availability_sha256"]:
            raise ValueError("训练行情的可用时点与原计划不一致")
        for key, values in replay_training_scores(plan, config, frozen, evidence, legacy).items():
            scored[key] = {"values": values, "source": "replayed"}
    return {"segments": scored}


def _execution_inputs(context, plan):
    context.stage("prepare", "核对冻结行情、财务和计算计划", 0)
    config, frozen = _bound_inputs(context.data_root, context.runs_root, plan)
    if plan["mode"] == "transformer" and transformer_binding(plan["model"].get("device", "cpu")) != plan["model"]:
        raise ValueError("Transformer 设备或运行版本已变更，请重新提交")
    return config, frozen


def execute_alpha_training(context: TaskContext, execution: dict) -> dict:
    plan = execution["plan"]
    config, frozen = _execution_inputs(context, plan)
    receipt = train_models(
        context, plan, config, frozen, _quote_availability(frozen), parent_id=execution.get("parent_id")
    )
    return {"alpha_model": receipt}


def execute_alpha_search(context: TaskContext, execution: dict, *, cancelled=None) -> dict:
    plan = execution["plan"]
    config, frozen = _execution_inputs(context, plan)
    dataset = register_snapshot_dataset(
        frozen.root,
        {"data": execution.get("source_snapshot", plan["snapshot"])},
        context.repository,
        context.storage_root,
    )
    store = context.result_store_factory(dataset["id"] if dataset else None)
    cancelled = cancelled or (lambda: False)
    factory = partial(transformer_proposer, cancelled=cancelled) if plan["mode"] == "transformer" else None
    saved = None
    if plan.get("model_version") and not execution.get("holdout_only"):
        receipt = model_receipt(context.store, plan["model_version"])
        saved = frozen_proposals(store, receipt, plan, cancelled)

    def progress(done, total, message):
        stage = "backtest" if message.startswith("留出回测 ") else "evaluation" if done == total else "factors"
        context.stage(stage, message, min(3, done * 4 // total))

    result = run_alpha_search(
        plan,
        config=config,
        frozen=frozen,
        evidence=_quote_availability(frozen),
        store=store,
        proposer_factory=factory,
        progress=progress,
        cancelled=cancelled,
        attempt_id=execution.get("attempt_id", context.identifier),
        selection_only=execution.get("selection_only", False),
        holdout_only=execution.get("holdout_only", False),
        expected_selection_sha256=execution.get("expected_selection_sha256"),
        saved_proposals=saved,
    )
    return {"alpha_search": {**result, "dataset_id": dataset["id"] if dataset else None}}
