"""Bind saved expressions to snapshot and warehouse research submissions."""

from __future__ import annotations

import json

from finance_quant.application.formula_library import revision_number
from finance_quant.application.research_requests import (
    _backtest_dict,
    _fields,
    builtin_factor,
    lookup_snapshot_meta,
    pool_capabilities,
    validate_request,
)
from finance_quant.configuration import BacktestConfig
from finance_quant.data.execution_universe import is_fixed_snapshot
from finance_quant.data.market import load_frozen_snapshot
from finance_quant.persistence.formula_library import ENTRY_ID, active_revision
from finance_quant.persistence.maintenance import MaintenanceBusy, write_gate
from finance_quant.persistence.tasks import PgTaskStore, lock_submissions
from finance_quant.research.factor_expression import require_variable_expression
from finance_quant.research.manual_formula import MANUAL_FORMULA, ExpressionVersion, read_formula_version
from finance_quant.research.registry import EvaluationConfig, FactorConfig, FactorSpec
from finance_quant.task_contracts import TaskConflict

BOUND_FACTORS = "bound_factors"


def has_saved_formulas(document) -> bool:
    factors = document.get("factors") if isinstance(document, dict) else None
    return isinstance(factors, list) and any(isinstance(item, dict) and "saved_formula" in item for item in factors)


def active_binding(connection, entry_id, revision) -> dict:
    try:
        return active_revision(connection, entry_id, revision)
    except FileNotFoundError:
        raise ValueError("未找到所选的已保存公式，请刷新公式列表") from None


def bind_research_factors(connection, items):
    if len(items) > 20:
        raise ValueError("一次研究最多选择 20 个因子实例")
    specs, references = [], {}
    for item in items:
        if not isinstance(item, dict) or "saved_formula" not in item:
            specs.append(builtin_factor(item))
            continue
        _fields(item, ("saved_formula", "weight"), label="已保存公式因子")
        reference = _fields(item["saved_formula"], ("id", "revision"), ("formula_id",), label="已保存公式引用")
        entry_id, revision = reference["id"], revision_number(reference["revision"])
        if not isinstance(entry_id, str) or ENTRY_ID.fullmatch(entry_id) is None:
            raise ValueError("已保存公式标识无效")
        if entry_id in references:
            raise ValueError("同一条已保存公式只能选择一次")
        references[entry_id] = revision
        row = active_binding(connection, entry_id, revision)
        version = read_formula_version(row["formula_version"])
        if "formula_id" in reference and reference["formula_id"] != row["formula_id"]:
            raise TaskConflict("公式内容与选中的固定版本不一致，请刷新公式列表")
        if not isinstance(version, ExpressionVersion) or version.id != row["formula_id"]:
            raise ValueError("所选公式的固定表达式版本无法校验")
        require_variable_expression(version.expression)
        if any(spec.saved_formula and spec.saved_formula["formula_id"] == version.id for spec in specs):
            raise ValueError("同一表达式不能重复加入同一方案")
        source = {
            "id": entry_id,
            "revision": revision,
            "name": row["name"],
            "source": row["source"],
            "formula_id": version.id,
            "expression": row["expression"],
            "lookback": version.expression.lookback,
            **{key: row[key] for key in ("template_source", "training_source") if key in row},
        }
        specs.append(
            FactorSpec(
                MANUAL_FORMULA,
                item["weight"],
                id="saved_formula_" + entry_id.removeprefix("saved-formula-"),
                formula_version=version,
                saved_formula=source,
            )
        )
    return FactorConfig(tuple(specs)), references


def _require_formula_pool(data, *, fixed=True):
    mode = data.get("mode") if isinstance(data, dict) else None
    if reason := pool_capabilities(mode, fixed=fixed)["saved_formulas"]:
        raise ValueError(reason)


def _formula_snapshot(data_root, data):
    """Only fixed snapshots need eager file binding. Warehouse requests pin their manifest in validate_request."""
    _require_formula_pool(data)
    if data["mode"] != "snapshot":
        return None
    identifier = data.get("snapshot_id")
    if not isinstance(identifier, str):
        raise ValueError("请选择受管固定股票池快照")
    path, manifest, digest = lookup_snapshot_meta(data_root, identifier)
    _require_formula_pool(data, fixed=is_fixed_snapshot(manifest))
    return load_frozen_snapshot(
        data_root,
        {
            "snapshot_dir": path.as_posix(),
            "data_version": identifier,
            "manifest_sha256": digest,
            "files": manifest["files"],
        },
    )


def prepare_account(service, document, factors=None, *, pinned=None):
    """Normalize in one place for direct submissions and saved strategies."""
    frozen = _formula_snapshot(service.data_root, document.get("data")) if factors else None
    request, execution = validate_request(
        document,
        service.data_root,
        service.runs_root,
        frozen_snapshot=frozen,
        bound_factors=factors,
        defer_scoring=True,
        **(pinned or {}),
    )
    if frozen is not None:
        execution.update(frozen.binding())
    if factors:
        # JSONB may normalize numbers. Keep the exact validated expression document.
        execution[BOUND_FACTORS] = json.dumps(factors.as_list(), ensure_ascii=False, allow_nan=False)
        request["factors"] = public_factors(factors)
    return request, execution


def _submit(connection, service, document, key):
    store = service.store
    with connection.begin():
        replay = store.find_research_replay(document, key, connection=connection)
        if replay is not None:
            return replay
        factors, references = bind_research_factors(connection, document["factors"])

    request, execution = prepare_account(service, document, factors)

    with connection.begin():
        lock_submissions(connection)
        replay = store.find_research_replay(document, key, connection=connection)
        if replay is not None:
            return replay
        for entry_id, revision in references.items():
            active_binding(connection, entry_id, revision)
        return store.create(request, execution, key, connection=connection, submission=document)


def research_sources(store, run_id):
    """Rebuild editable requests from the exact originating tasks, never infer a sibling account."""
    direct, comparisons = store.account_origins(run_id)
    sources = []
    for row in direct:
        request, execution = row["request"], row["execution"]
        if request.get("formula_action") == "formula_research":
            saved = json.loads(execution["formula_source"])
            version = read_formula_version(json.loads(execution["formula_version"]))
            if not isinstance(version, ExpressionVersion) or saved["formula_id"] != version.id:
                raise ValueError("原公式版本无法校验")
            request = {
                "name": saved["name"],
                "data": execution["data"],
                "backtest": _backtest_dict(BacktestConfig(**execution["backtest"])),
                "evaluation": execution.get("evaluation", EvaluationConfig().as_dict()),
                "factors": [
                    {
                        "name": MANUAL_FORMULA,
                        "weight": 1,
                        "saved_formula": {**saved, "lookback": version.expression.lookback},
                    }
                ],
                **({"financials": execution["financials"]} if execution.get("financials") else {}),
            }
        if "formula_action" in request or not all(k in request for k in ("data", "factors", "backtest", "evaluation")):
            continue
        sources.append({"task_id": row["id"], "request": request, "label": request["name"]})
    for row in comparisons:
        request = row["request"]
        plan = request["plan"]
        for account in row["accounts"]:
            if account.get("backtest_run_id") != run_id:
                continue
            candidate = next((c for c in plan["candidates"] if c["id"] == account["candidate_id"]), None)
            span = plan["periods"].get(account.get("period", "analysis"))
            if not candidate or not span:
                continue
            data = {
                k: request[k]
                for k in ("data", "evaluation", "financial_version", "financials", "neutralization")
                if k in request
            }
            data.update(
                name=candidate["name"],
                backtest={**request["backtest"], **span},
                factors=candidate["factors"],
                **{k: candidate[k] for k in ("allocation", "neutralization") if candidate.get(k)},
            )
            pins = row["execution"].get("reference_versions", {})
            if pins.get("financial"):
                data["financial_version"] = pins["financial"]
            if pins.get("filter_industry") and data["data"].get("filters", {}).get("industries"):
                data["data"] = {
                    **data["data"],
                    "filters": {**data["data"]["filters"], "industry_version": pins["filter_industry"]},
                }
            if pins.get("industry") and data.get("neutralization", {}).get("mode") == "industry":
                data["neutralization"] = {**data["neutralization"], "industry_version": pins["industry"]}
            sources.append(
                {
                    "task_id": row["id"],
                    "request": data,
                    "label": candidate["name"] + " · " + span["start"] + " 至 " + span["end"],
                    "common": account.get("sample") == "common",
                }
            )
    return sources


def submit_mixed_research(service, document, key):
    if not isinstance(service.store, PgTaskStore):
        raise RuntimeError("公式研究需要可用的 PostgreSQL 公式库")
    try:
        with write_gate(service.store.engine) as connection:
            return _submit(connection, service, document, key)
    except MaintenanceBusy as error:
        raise TaskConflict(str(error)) from None


def read_bound_factors(request, execution) -> FactorConfig | None:
    if BOUND_FACTORS not in execution:
        if has_saved_formulas(request):
            raise ValueError("排队任务缺少冻结公式，请重新提交")
        return None
    factors = FactorConfig(tuple(FactorSpec(**item) for item in json.loads(execution[BOUND_FACTORS])))
    if request.get("factors") != public_factors(factors):
        raise ValueError("排队任务与冻结公式不一致")
    return factors


def public_factors(config):
    return [{k: v for k, v in item.items() if k != "formula_version"} for item in config.as_list()]


BOUND_CANDIDATES = "bound_candidates"


def bind_experiment_document(document, execution, bound):
    """Pin complete expressions privately and expose only the matched public revisions."""
    if not bound:
        return document
    execution[BOUND_CANDIDATES] = json.dumps(
        {key: value.as_list() for key, value in bound.items()}, ensure_ascii=False, allow_nan=False
    )
    public = [
        {**item, "factors": public_factors(bound[item["id"]])} if item["id"] in bound else item
        for item in document["plan"]["candidates"]
    ]
    return {**document, "plan": {**document["plan"], "candidates": public}}


def submit_formula_experiment(service, document, key, prepare):
    """Use the same immutable revisions and replay protocol as single-account research."""
    data = document.get("data")
    _require_formula_pool(data)
    store = service.store
    if not isinstance(store, PgTaskStore):
        raise ValueError("公式比较需要可用的 PostgreSQL 公式库")
    items = document["plan"]["candidates"]
    if not 2 <= len(items) <= 8:
        raise ValueError("候选方案须为2至8个")
    try:
        with write_gate(store.engine) as connection:
            bound = {}
            with connection.begin():
                for item in items:
                    if not has_saved_formulas(item):
                        continue
                    identifier = item.get("id")
                    if not isinstance(identifier, str) or identifier in bound:
                        raise ValueError("候选方案编号无效或重复")
                    bound[identifier], _ = bind_research_factors(connection, item["factors"])
            execution, total = prepare(document, bound)
            request = bind_experiment_document(document, execution, bound)
            with connection.begin():
                lock_submissions(connection)
                replay = store.find_experiment_replay(document, key, connection=connection)
                if replay is not None:
                    return replay
                for config in bound.values():
                    for spec in config.specs:
                        if ref := spec.saved_formula:
                            active_binding(connection, ref["id"], ref["revision"])
                return store.create_experiment(
                    request, execution, key, total=total, connection=connection, submission=document
                )
    except MaintenanceBusy as error:
        raise TaskConflict(str(error)) from None


def bound_candidates_for_task(request, execution):
    if BOUND_CANDIDATES not in execution:
        return None
    saved = json.loads(execution[BOUND_CANDIDATES])
    result = {key: FactorConfig(tuple(FactorSpec(**item) for item in items)) for key, items in saved.items()}
    selected = {item["id"]: item["factors"] for item in request["plan"]["candidates"] if has_saved_formulas(item)}
    if not selected or selected != {key: public_factors(config) for key, config in result.items()}:
        raise ValueError("排队方案与冻结公式不一致")
    return result
