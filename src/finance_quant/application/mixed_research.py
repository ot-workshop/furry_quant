"""Bind saved expressions to ordinary fixed-pool research submissions."""

from __future__ import annotations

import json

from finance_quant.application.formula_library import revision_number
from finance_quant.application.research_requests import _fields, builtin_factor, lookup_snapshot_meta, validate_request
from finance_quant.data.execution_universe import is_fixed_snapshot
from finance_quant.data.market import load_frozen_snapshot
from finance_quant.persistence.formula_library import ENTRY_ID, active_revision
from finance_quant.persistence.maintenance import MaintenanceBusy, write_gate
from finance_quant.persistence.tasks import PgTaskStore, lock_submissions
from finance_quant.research.manual_formula import MANUAL_FORMULA, ExpressionVersion, read_formula_version
from finance_quant.research.registry import FactorConfig, FactorSpec
from finance_quant.task_contracts import TaskConflict

BOUND_FACTORS = "bound_factors"


def has_saved_formulas(document) -> bool:
    factors = document.get("factors") if isinstance(document, dict) else None
    return isinstance(factors, list) and any(isinstance(item, dict) and "saved_formula" in item for item in factors)


def _active_binding(connection, entry_id, revision) -> dict:
    try:
        return active_revision(connection, entry_id, revision)
    except FileNotFoundError:
        raise ValueError("未找到所选的已保存公式，请刷新公式列表") from None


def _bind_factors(connection, items):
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
        row = _active_binding(connection, entry_id, revision)
        version = read_formula_version(row["formula_version"])
        if "formula_id" in reference and reference["formula_id"] != row["formula_id"]:
            raise TaskConflict("公式内容与选中的固定版本不一致，请刷新公式列表")
        if not isinstance(version, ExpressionVersion) or version.id != row["formula_id"]:
            raise ValueError("所选公式的固定表达式版本无法校验")
        source = {
            "id": entry_id,
            "revision": revision,
            "name": row["name"],
            "source": row["source"],
            "formula_id": version.id,
            "expression": row["expression"],
            "lookback": version.expression.lookback,
            **({"template_source": row["template_source"]} if "template_source" in row else {}),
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


def _submit(connection, service, document, key):
    store = service.store
    with connection.begin():
        replay = store.find_research_replay(document, key, connection=connection)
        if replay is not None:
            return replay
        factors, references = _bind_factors(connection, document["factors"])

    data = document.get("data")
    if not isinstance(data, dict) or data.get("mode") != "snapshot" or "filters" in data:
        raise ValueError("已保存公式仅支持固定股票池快照，并且不能启用动态筛选")
    identifier = data.get("snapshot_id")
    if not isinstance(identifier, str):
        raise ValueError("请选择受管固定股票池快照")
    path, manifest, digest = lookup_snapshot_meta(service.data_root, identifier)
    if not is_fixed_snapshot(manifest):
        raise ValueError("已保存公式仅支持受管固定股票池快照")
    frozen = load_frozen_snapshot(
        service.data_root,
        {
            "snapshot_dir": path.as_posix(),
            "data_version": identifier,
            "manifest_sha256": digest,
            "files": manifest["files"],
        },
    )
    request, execution = validate_request(
        document,
        service.data_root,
        service.runs_root,
        frozen_snapshot=frozen,
        bound_factors=factors,
        defer_scoring=True,
    )
    execution.update(frozen.binding())
    # JSONB may normalize numbers; keep the exact validated expression document.
    execution[BOUND_FACTORS] = json.dumps(factors.as_list(), ensure_ascii=False, allow_nan=False)
    request["factors"] = public_factors(factors)

    with connection.begin():
        lock_submissions(connection)
        replay = store.find_research_replay(document, key, connection=connection)
        if replay is not None:
            return replay
        for entry_id, revision in references.items():
            _active_binding(connection, entry_id, revision)
        return store.create(request, execution, key, connection=connection, submission=document)


def submit_mixed_research(service, document, key):
    if not isinstance(service.store, PgTaskStore):
        raise RuntimeError("公式研究需要可用的 PostgreSQL 公式库")
    try:
        with write_gate(service.store.engine) as connection:
            return _submit(connection, service, document, key)
    except MaintenanceBusy as error:
        raise TaskConflict(str(error)) from None


def read_bound_factors(execution) -> FactorConfig:
    return FactorConfig(tuple(FactorSpec(**item) for item in json.loads(execution[BOUND_FACTORS])))


def public_factors(config):
    return [{k: v for k, v in item.items() if k != "formula_version"} for item in config.as_list()]


BOUND_CANDIDATES = "bound_candidates"


def submit_formula_experiment(service, document, key, prepare):
    """Use the same immutable revisions and replay protocol as single-account research."""
    data = document.get("data")
    if not isinstance(data, dict) or data.get("mode") != "snapshot" or "filters" in data:
        raise ValueError("已保存公式仅支持未筛选的固定股票池快照")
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
                    bound[identifier], _ = _bind_factors(connection, item["factors"])
            execution, total = prepare(document, bound)
            execution[BOUND_CANDIDATES] = json.dumps(
                {key: value.as_list() for key, value in bound.items()}, ensure_ascii=False, allow_nan=False
            )
            public = [
                {**item, "factors": public_factors(bound[item["id"]])} if item["id"] in bound else item
                for item in items
            ]
            request = {**document, "plan": {**document["plan"], "candidates": public}}
            with connection.begin():
                lock_submissions(connection)
                replay = store.find_experiment_replay(document, key, connection=connection)
                if replay is not None:
                    return replay
                for config in bound.values():
                    for spec in config.specs:
                        if ref := spec.saved_formula:
                            _active_binding(connection, ref["id"], ref["revision"])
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
