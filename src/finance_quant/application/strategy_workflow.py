"""Strategy versions pin research inputs without running a second account engine."""

from pathlib import Path

from finance_quant.application.mixed_research import (
    BOUND_FACTORS,
    bind_experiment_document,
    bind_research_factors,
    has_saved_formulas,
    prepare_account,
    read_bound_factors,
)
from finance_quant.application.research_requests import _fields, research_name
from finance_quant.application.task_context import financial_binding
from finance_quant.checksums import file_sha256
from finance_quant.persistence.strategies import (
    append_strategy,
    latest_strategies,
    saved_strategy_receipt,
    strategy_details,
    strategy_record,
    strategy_ref,
)
from finance_quant.persistence.tasks import PgTaskStore
from finance_quant.task_contracts import TaskConflict, submission_fingerprint


def _store(service):
    if not isinstance(service.store, PgTaskStore):
        raise RuntimeError("策略库需要 PostgreSQL 任务存储")
    return service.store


def strategy_catalog(service):
    with _store(service).engine.connect() as connection:
        return {"items": latest_strategies(connection)}


def read_strategy(service, identifier, revision):
    with _store(service).engine.connect() as connection:
        return strategy_details(connection, strategy_ref(identifier, revision))


def _reference(value):
    _fields(value, ("id", "revision"), label="策略版本")
    return strategy_ref(value["id"], value["revision"])


def _manifest(execution):
    if "manifest_sha256" not in execution:
        execution["manifest_sha256"] = file_sha256(Path(execution["snapshot_dir"]) / "manifest.json")
    return execution["manifest_sha256"]


def save_strategy(service, document, key):
    store = _store(service)
    fingerprint = submission_fingerprint("strategy", document, key)
    if not isinstance(document, dict):
        raise ValueError("请提供研究配置")
    copy = "copy" in document
    if copy:
        _fields(document, ("copy", "name"), label="复制策略")
    else:
        _fields(document, ("request",), ("base",), label="保存策略")
    base = _reference(document["base"]) if "base" in document else None
    references = {}
    with store.engine.connect() as connection:
        if replay := saved_strategy_receipt(connection, key, fingerprint):
            return replay
        if copy:
            origin = _reference(document["copy"])
            stored = strategy_record(connection, origin)
            version = {
                "origin": origin,
                "request": {**stored["request"], "name": research_name(document["name"])},
                "manifest_sha256": stored["manifest_sha256"],
                "bindings": stored["bindings"],
            }
        else:
            original = document["request"]
            factors = None
            if has_saved_formulas(original):
                factors, references = bind_research_factors(connection, original["factors"])
    if not copy:
        request, execution = prepare_account(service, original, factors)
        version = {
            "origin": base,
            "request": request,
            "manifest_sha256": _manifest(execution),
            "bindings": {BOUND_FACTORS: execution[BOUND_FACTORS]} if factors else {},
        }
    with store.engine.begin() as connection:
        return append_strategy(connection, version, key, fingerprint, base=base, active_references=references)


def _comparison(request):
    allocation = request.get("allocation")
    if not allocation:
        raise ValueError("请先配置动态权重并保存策略版本，再与固定权重对照")
    account = request["backtest"]
    common = {"factors": request["factors"], "neutralization": request.get("neutralization", {"mode": "off"})}
    return {
        **{k: request[k] for k in ("name", "data", "evaluation", "neutralization") if k in request},
        "backtest": {k: v for k, v in account.items() if k not in {"start", "end"}},
        "plan": {
            "periods": {"analysis": {"start": account["start"], "end": account["end"]}},
            "comparison": {"baseline_id": "fixed", "sample_mode": "independent"},
            "candidates": [
                {**common, "id": "fixed", "name": "固定权重"},
                {**common, "id": "dynamic", "name": "动态权重", "allocation": allocation},
            ],
        },
    }


def submit_strategy_run(service, identifier, revision, document, key):
    """Only dates and the requested control may vary. Never take bindings from a browser."""
    ref = strategy_ref(identifier, revision)
    _fields(document, ("start", "end", "mode"), label="策略回测")
    if document["mode"] not in ("single", "comparison"):
        raise ValueError("策略运行方式无效")
    comparison = document["mode"] == "comparison"
    store = _store(service)
    submission = {"strategy": ref, **document}
    replay = store.find_experiment_replay if comparison else store.find_research_replay
    if previous := replay(submission, key):
        return previous
    with store.engine.connect() as connection:
        stored = strategy_record(connection, ref)
    original = stored["request"]
    bound = read_bound_factors(original, stored["bindings"])
    account = {**original["backtest"], "start": document["start"], "end": document["end"]}
    inputs = {k: v for k, v in original.items() if k != "financials"}
    request, execution = prepare_account(
        service,
        {**inputs, "backtest": account},
        bound,
        pinned={"references_frozen": True, "financials": financial_binding(original, service.data_root)},
    )
    digest = stored["manifest_sha256"]
    if _manifest(execution) != digest:
        raise TaskConflict("策略绑定的行情清单已变化，请检查数据版本")
    source = {**ref, "manifest_sha256": digest}
    if not comparison:
        execution["strategy_source"] = source
        return store.create(request, execution, key, submission=submission)
    control = _comparison(request)
    bindings = {candidate["id"]: bound for candidate in control["plan"]["candidates"]} if bound else None
    references = {
        "source": "submission",
        "financial": original.get("financials", {}).get("version"),
        "industry": original.get("neutralization", {}).get("industry_version"),
        "filter_industry": original["data"].get("filters", {}).get("industry_version"),
    }
    pending, total = service.prepare_experiment(control, bindings, references=references)
    pending["strategy_source"] = source
    public = bind_experiment_document(control, pending, bindings)
    return store.create_experiment(public, pending, key, total=total, submission=submission)
