"""Submit the registered synthetic search and read its sealed candidate results."""

from __future__ import annotations

import json
import re
from pathlib import Path
from stat import S_ISREG
from time import monotonic

from finance_quant.application.formula_search_sample import (
    CODES,
    DAYS,
    SAMPLE_DIRECTORY,
    SAMPLE_ID,
    SAMPLE_SOURCE,
    TRIALS,
    sample_plan,
    snapshot_leaf,
)
from finance_quant.application.research_requests import _fields
from finance_quant.application.rolling_validation import ROLLING_ID, plan_rolling, read_rolling_trials, run_rolling
from finance_quant.checksums import canonical_json_sha256, sha256_bytes
from finance_quant.configuration import unique_json_fields
from finance_quant.data.managed import atomic_json
from finance_quant.persistence.tasks import TASK_ID_PATTERN, lock_submissions
from finance_quant.research.formula_templates import MAX_CANDIDATES, SEARCH_RULES, TEMPLATES
from finance_quant.research.manual_formula import ExpressionVersion, read_formula_version
from finance_quant.storage import ResultStore
from finance_quant.task_contracts import (
    FORMULA_SEARCH_MODE,
    FORMULA_SEARCH_SECONDS,
    FORMULA_SEARCH_VERSION,
    TaskConflict,
)

BUDGET = {
    "version": FORMULA_SEARCH_VERSION,
    "rules_version": SEARCH_RULES["catalog_version"],
    "candidate_count": MAX_CANDIDATES,
    "fold_count": 2,
    "trial_limit": TRIALS,
    "wall_seconds": FORMULA_SEARCH_SECONDS,
}
SAMPLE_ONLY = "此入口当前仅支持已冻结的合成样例"
INVALID_SAMPLE = "合成样例缺失或已变更，请刷新样例后重试"
SNAPSHOT_FILES = {"market.parquet", "benchmark.parquet", "calendar.parquet"}
DIGEST = re.compile(r"[0-9a-f]{64}")


def _sample_bytes(path: Path, limit: int) -> bytes:
    info = path.lstat()
    if not S_ISREG(info.st_mode) or path.resolve(strict=True) != path or not 0 < info.st_size <= limit:
        raise ValueError(INVALID_SAMPLE)
    with path.open("rb") as stream:
        payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ValueError(INVALID_SAMPLE)
    return payload


def _sample(root: Path) -> dict:
    """Read bounded registration metadata without opening quote files."""
    root = root.resolve() / SAMPLE_DIRECTORY
    try:
        registration = json.loads(_sample_bytes(root / "registration.json", 4096), object_pairs_hook=unique_json_fields)
        leaf = root / snapshot_leaf()
        manifest_bytes = _sample_bytes(leaf / "manifest.json", 4096)
        plan_bytes = _sample_bytes(root / "plan.json", 4096)
        evidence_bytes = _sample_bytes(root / "availability.json", 65536)
        digests = {
            "manifest_sha256": sha256_bytes(manifest_bytes),
            "plan_sha256": sha256_bytes(plan_bytes),
            "evidence_sha256": sha256_bytes(evidence_bytes),
        }
        manifest = json.loads(manifest_bytes, object_pairs_hook=unique_json_fields)
        plan = json.loads(plan_bytes, object_pairs_hook=unique_json_fields)
        evidence = json.loads(evidence_bytes, object_pairs_hook=unique_json_fields)
        dates = DAYS.strftime("%Y%m%d")
        files = manifest["files"]
        if (
            registration != {"sample_id": SAMPLE_ID, **digests}
            or plan != sample_plan(snapshot_leaf())
            or manifest["id"] != SAMPLE_ID
            or manifest["source"] != SAMPLE_SOURCE
            or manifest["is_synthetic"] is not True
            or manifest["universe_type"] != "fixed_user_selection"
            or manifest["codes"] != list(CODES)
            or manifest["start"] != dates[0]
            or manifest["end"] != dates[-1]
            or manifest["benchmark"] != "000300.SH"
            or files.keys() != SNAPSHOT_FILES
            or any(not isinstance(digest, str) or not DIGEST.fullmatch(digest) for digest in files.values())
            or evidence["certification"] != "synthetic"
            or evidence["data_version"] != SAMPLE_ID
            or evidence["market_sha256"] != files["market.parquet"]
            or (leaf / "rejected.json").exists()
        ):
            raise ValueError(INVALID_SAMPLE)
        for file in files:
            path = leaf / file
            info = path.lstat()
            if not S_ISREG(info.st_mode) or not 0 < info.st_size <= 1024 * 1024 or path.resolve(strict=True) != path:
                raise ValueError(INVALID_SAMPLE)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise ValueError(INVALID_SAMPLE) from error
    return {
        "sample_id": SAMPLE_ID,
        "is_synthetic": True,
        "start": DAYS[0].strftime("%Y-%m-%d"),
        "end": DAYS[-1].strftime("%Y-%m-%d"),
        "codes": list(CODES),
        "sessions": len(DAYS),
        "benchmark": manifest["benchmark"],
        "data_version": SAMPLE_ID,
        "snapshot_sha256": digests["manifest_sha256"],
        "files": files,
        "plan_sha256": digests["plan_sha256"],
        "evidence_sha256": digests["evidence_sha256"],
    }


def search_options(data_root: Path) -> dict:
    try:
        sample = _sample(data_root)
    except ValueError as error:
        return {"available": False, "reason": str(error), "samples": [], "budget": BUDGET}
    return {"available": True, "reason": None, "samples": [sample], "budget": BUDGET}


def submit_search(connection, service, document, key):
    _fields(document, ("sample_id",), label=SAMPLE_ONLY)
    request = {"name": "自动生成候选", "formula_action": FORMULA_SEARCH_MODE, "parameters": document}
    store = service.store
    with connection.begin():
        lock_submissions(connection)
        replay = store.find_research_replay(request, key, connection=connection)
        if replay is not None:
            return replay
        if document["sample_id"] != SAMPLE_ID:
            raise ValueError(SAMPLE_ONLY)
        if store.formula_search_in_flight(connection):
            raise TaskConflict("已有自动生成候选任务在排队或运行，请等待该任务完成")
        execution = {"mode": FORMULA_SEARCH_MODE, "sample": _sample(service.data_root), "budget": BUDGET}
        return store.create(request, execution, key, connection=connection)


def verified_sample(data_root: Path, sample: dict, *, check_quotes=False) -> Path:
    if _sample(data_root) != sample:
        raise ValueError(INVALID_SAMPLE)
    root = data_root.resolve() / SAMPLE_DIRECTORY
    if check_quotes:
        for file, expected in sample["files"].items():
            try:
                actual = sha256_bytes(_sample_bytes(root / snapshot_leaf() / file, 1024 * 1024))
            except OSError as error:
                raise ValueError(INVALID_SAMPLE) from error
            if actual != expected:
                raise ValueError(INVALID_SAMPLE)
    return root


def search_snapshot(sample: dict) -> dict:
    return {
        "snapshot_dir": snapshot_leaf().as_posix(),
        "data_version": sample["data_version"],
        "manifest_sha256": sample["snapshot_sha256"],
        "files": sample["files"],
    }


def search_store(runs_root: Path, identifier: str) -> ResultStore:
    if not TASK_ID_PATTERN.fullmatch(identifier):
        raise ValueError("搜索任务编号无效")
    return ResultStore(runs_root / "formula-search" / identifier)


def _summary(rolling_id, store, sample, budget, *, result=None) -> dict:
    trials = read_rolling_trials(rolling_id, store=store, writer_stopped=result is None)
    plan = store.read_experiment_record(rolling_id, "plan")
    selection = plan["folds"]
    folds = [
        {"fold": index, **window, "validation_result": result["folds"][index - 1] if result else None}
        for index, window in enumerate(selection, 1)
    ]
    rows = trials["candidates"]
    candidates = [
        {
            "formula_id": item["formula_id"],
            "template": item["template"],
            "window": item["window"],
            "expression": TEMPLATES[item["template"]].format(window=item["window"]),
            "folds": [row for row in rows if row["formula_id"] == item["formula_id"]],
            "can_preview": result is not None
            and any(
                row["formula_id"] == item["formula_id"]
                and row["status"] in {"selected", "not_selected"}
                and row["mean_rank_ic"] is not None
                and folds[row["fold"] - 1]["validation_result"]["winner"] is not None
                for row in rows
            ),
        }
        for item in trials["enumeration"]
        if item["status"] == "accepted"
    ]
    return {
        "sample": sample,
        "budget": budget,
        "outcome": (
            "complete"
            if any(fold["validation_result"]["winner"] is not None for fold in folds)
            else "no_comparable_candidates"
        )
        if result is not None
        else "incomplete",
        "rolling_id": rolling_id,
        "trials_sha256": canonical_json_sha256(
            {"budget": trials["budget"], "candidates": rows, "enumeration": trials["enumeration"]}
        ),
        "selection_sha256": result["selection_sha256"] if result else None,
        "result_sha256": result["result_sha256"] if result else None,
        "completed_trials": sum(row["checkpoint_sha256"] is not None for row in rows),
        "unexecuted_trials": sum(row["status"] == "not_executed" for row in rows),
        "interrupted_trials": sum(row["status"] == "interrupted" and row["checkpoint_sha256"] is None for row in rows),
        "candidates": candidates,
        "folds": folds,
        "enumeration": trials["enumeration"],
    }


def execute_search(context, execution, started: float) -> dict:
    context.stage("prepare", "核对合成样例及两折计划", 0)
    sample, budget = execution["sample"], execution["budget"]
    root = verified_sample(context.data_root, sample)
    if budget != BUDGET:
        raise ValueError("搜索预算版本已变更，请重新提交")
    store = search_store(context.runs_root, context.identifier)
    rolling_id = plan_rolling(
        root / "plan.json",
        store=store,
        data_root=root,
        templates=True,
        sample_pin={
            "plan_sha256": sample["plan_sha256"],
            "sessions": sample["sessions"],
            "snapshot": search_snapshot(sample),
            "evidence_sha256": sample["evidence_sha256"],
        },
    )["rolling_id"]
    atomic_json(store.root / "search.json", {"rolling_id": rolling_id})
    context.stage("factors", "按训练段共同有效样本比较两折候选", 1)
    result = run_rolling(
        rolling_id,
        store=store,
        data_root=root,
        on_validation=lambda: context.stage("backtest", "验证各折训练段冻结的公式", 2),
    )
    context.stage("publish", "核对封存账本并发布结果", 3)
    summary = _summary(rolling_id, store, sample, budget, result=result)
    summary["elapsed_seconds"] = round(monotonic() - started, 3)
    return {"formula_search": summary}


def search_failure_result(runs_root, task, elapsed) -> dict:
    """Recover bounded progress even if the worker was stopped between trial records."""
    execution = task["execution"]
    sample, budget = execution["sample"], execution["budget"]
    store = search_store(runs_root, task["id"])
    try:
        rolling_id = json.loads(_sample_bytes(store.root / "search.json", 4096))["rolling_id"]
        if not ROLLING_ID.fullmatch(rolling_id):
            raise ValueError("Invalid search record")
        summary = _summary(rolling_id, store, sample, budget)
    except (OSError, ValueError, KeyError, TypeError):
        summary = {
            "sample": sample,
            "budget": budget,
            "outcome": "incomplete",
            "rolling_id": None,
            "trials_sha256": None,
            "selection_sha256": None,
            "result_sha256": None,
            "completed_trials": 0,
            "unexecuted_trials": budget["trial_limit"],
            "interrupted_trials": 0,
            "candidates": [],
            "folds": [],
            "enumeration": [],
        }
    return {"formula_search": {**summary, "elapsed_seconds": elapsed}}


def sealed_candidate(connection, service, search_task_id, formula_id):
    """Resolve a candidate from a successful queue result and recheck its durable seal."""
    search = service.store.get(search_task_id, connection=connection)
    result = (search["result"] or {}).get("formula_search")
    if search["status"] != "succeeded" or not result or result["outcome"] != "complete":
        raise TaskConflict("搜索尚无可试算的封存候选")
    candidate = next((item for item in result["candidates"] if item["formula_id"] == formula_id), None)
    if candidate is None or not candidate["can_preview"]:
        raise ValueError("该候选未完成可比较评估")
    rolling_id = result["rolling_id"]
    store = search_store(service.runs_root, search_task_id)
    try:
        sealed = store.get("experiments", rolling_id)
        expected = _summary(rolling_id, store, result["sample"], result["budget"], result=sealed)
        if any(result[field] != value for field, value in expected.items()):
            raise ValueError("Search summary differs from its artifacts")
        plan = store.read_experiment_record(rolling_id, "plan")
        if (
            plan["snapshot"] != search_snapshot(result["sample"])
            or plan["evidence"]["sha256"] != result["sample"]["evidence_sha256"]
        ):
            raise ValueError("Search inputs differ from the sealed plan")
        version = read_formula_version(plan["formulas"][formula_id])
        if not isinstance(version, ExpressionVersion) or version.id != formula_id:
            raise ValueError("Candidate version differs from the sealed plan")
        expression = candidate["expression"]
        if ExpressionVersion.from_input({"operator": "expression", "expression": expression}) != version:
            raise ValueError("Candidate expression differs from the sealed version")
    except (ValueError, OSError, KeyError, TypeError) as error:
        raise ValueError("搜索候选的原始账本或摘要已失效") from error
    return (
        expression,
        version,
        {
            "search_task_id": search_task_id,
            "rolling_id": rolling_id,
            "formula_id": formula_id,
            "sample": result["sample"],
            "budget": result["budget"],
            "trials_sha256": result["trials_sha256"],
            "selection_sha256": result["selection_sha256"],
            "result_sha256": result["result_sha256"],
        },
    )
