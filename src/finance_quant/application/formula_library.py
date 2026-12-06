"""Saved formula revisions and fixed-pool formula tasks."""

from __future__ import annotations

import json
from math import isfinite

import pandas as pd

from finance_quant.application.alpha_search_queue import sealed_alpha_candidate
from finance_quant.application.formula_search import sealed_candidate, search_snapshot, verified_sample
from finance_quant.application.manual_formula import (
    EVALUATION_ID,
    REPLAY_KEY,
    _execute,
    _validate_inputs,
    replay_formula,
)
from finance_quant.application.research_requests import (
    MAX_CODES,
    _fields,
    lookup_snapshot_meta,
    pin_displayed_financials,
    pin_financials,
    require_financial_coverage,
)
from finance_quant.application.task_context import (
    TaskContext,
    attach_outputs,
    financial_binding,
    register_snapshot_dataset,
)
from finance_quant.configuration import BacktestConfig, DataConfig, ResearchConfig
from finance_quant.data.market import load_frozen_snapshot
from finance_quant.data.pe_observations import aware_timestamp, pe_date_column, pe_observation_reason, timestamp
from finance_quant.data.validation_config import CrosscheckConfig
from finance_quant.persistence.formula_library import active_revision, publish_revision
from finance_quant.persistence.tasks import lock_submissions
from finance_quant.research.factor_expression import OPERATION_VERSION, VALUATION_INPUTS
from finance_quant.research.fundamentals import expression_financial_inputs, financial_provenance, fundamentals_for
from finance_quant.research.manual_formula import MANUAL_FORMULA, ExpressionVersion, read_formula_version
from finance_quant.research.market_factors import calculate_factor_values
from finance_quant.research.registry import FactorConfig, FactorSpec
from finance_quant.task_contracts import FORMULA_PREVIEW_MODE, TaskConflict

PREVIEW = FORMULA_PREVIEW_MODE
RUN = "formula_research"
REPLAY = "formula_replay"
FORMULA_MODES = {PREVIEW, RUN, REPLAY}
ALPHA_SELECTION = ("alpha_task_id", "horizon_id", "fold", "formula_id")


def validate_draft(expression, *, sealed: ExpressionVersion | None = None) -> dict:
    if len(json.dumps(expression, ensure_ascii=False, allow_nan=False).encode("utf-8")) > 4096:
        raise ValueError("表达式不能超过 4 KiB")
    submitted = ExpressionVersion.from_input(
        {"operator": "expression", "expression": expression}, strict_valuation=sealed is None
    )
    if sealed is not None and submitted.expression != sealed.expression:
        raise ValueError("候选表达式与封存的公式版本不一致")
    version = sealed or submitted
    return {
        "formula_id": version.id,
        "formula_version": version.as_dict(),
        "lookback": version.expression.lookback,
        "fields": sorted(version.expression.required_fields),
        **(
            {"financial_fields": sorted(version.expression.financial_fields)}
            if version.expression.financial_fields
            else {}
        ),
    }


def _formula_name(name) -> str:
    if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise ValueError("公式名称须为 1 至 80 个字符，不含换行")
    return name.strip()


def revision_document(document, *, sealed: ExpressionVersion | None = None) -> dict:
    _fields(document, ("name", "expression"), ("revision", "source"), "公式")
    name = _formula_name(document["name"])
    source = document.get("source", "manual")
    if source not in ("manual", "model"):
        raise ValueError("公式来源无效")
    return {
        "name": name,
        "expression": document["expression"],
        "source": source,
        "removed": False,
        **validate_draft(document["expression"], sealed=sealed),
    }


def save_search_candidate(connection, service, document, key):
    _fields(document, ("name", "search_task_id", "formula_id", "preview_task_id"), label="候选保存")
    name = _formula_name(document["name"])

    def prepare():
        expression, version, source = sealed_candidate(
            connection, service, document["search_task_id"], document["formula_id"]
        )
        preview = service.store.get(document["preview_task_id"], connection=connection)
        output = (preview["result"] or {}).get("formula_preview")
        if (
            preview["status"] != "succeeded"
            or not output
            or output.get("source") != source
            or output["formula_id"] != version.id
            or output["data_version"] != source["sample"]["data_version"]
        ):
            raise TaskConflict("请先成功试算同一次搜索中的这个候选")
        verified_sample(service.data_root, source["sample"], check_quotes=True)
        return {
            **revision_document({"name": name, "expression": expression}, sealed=version),
            "source": "template",
            "template_source": {**source, "preview_task_id": preview["id"]},
        }

    with connection.begin():
        return publish_revision(connection, entry_id=None, expected=None, document=document, key=key, prepare=prepare)


def save_alpha_candidate(connection, service, document, key):
    _fields(document, ("name", "preview_task_id", *ALPHA_SELECTION), label="搜索候选保存")
    name = _formula_name(document["name"])
    selection = {field: document[field] for field in ALPHA_SELECTION}

    def prepare():
        candidate, plan, source = sealed_alpha_candidate(connection, service, selection)
        preview = service.store.get(document["preview_task_id"], connection=connection)
        output = (preview["result"] or {}).get("formula_preview")
        version = read_formula_version(candidate["formula_version"])
        if not isinstance(version, ExpressionVersion) or version.id != selection["formula_id"]:
            raise ValueError("候选表达式版本与封存公式编号不一致")
        if (
            preview["status"] != "succeeded"
            or not output
            or output.get("alpha_source") != source
            or output.get("formula_id") != version.id
        ):
            raise TaskConflict("请先成功试算这次搜索的候选")
        revision = revision_document(
            {
                "name": name,
                "expression": candidate["expression"],
                "source": "model" if plan["mode"] == "transformer" else "manual",
            },
            sealed=version,
        )
        return {**revision, "alpha_source": {**source, "preview_task_id": preview["id"]}}

    with connection.begin():
        return publish_revision(connection, entry_id=None, expected=None, document=document, key=key, prepare=prepare)


def revision_number(value) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("公式版本序号无效")
    return value


def _snapshot(data_root, identifier) -> tuple[dict, dict]:
    if not isinstance(identifier, str) or not identifier or len(identifier) > 100:
        raise ValueError("请选择受管固定股票池")
    relative, manifest, digest = lookup_snapshot_meta(data_root, identifier)
    if manifest.get("universe_type", "fixed_user_selection") != "fixed_user_selection":
        raise ValueError("公式试算和研究使用受管固定股票池")
    if not 2 <= len(manifest["codes"]) <= MAX_CODES:
        raise ValueError(f"请选择包含 2 至 {MAX_CODES} 只股票的固定快照")
    return (
        {"mode": "snapshot", "snapshot_id": identifier, "codes": sorted(manifest["codes"])},
        {
            "snapshot_dir": relative.as_posix(),
            "data_version": identifier,
            "manifest_sha256": digest,
            "files": manifest["files"],
        },
    )


def _replay_source(store, identifier) -> dict:
    if not isinstance(identifier, str) or not EVALUATION_ID.fullmatch(identifier):
        raise ValueError("评估编号无效")
    metadata = store.get("evaluations", identifier, hydrate=False)["metadata"]
    source = metadata.get("provenance", {}).get(REPLAY_KEY, {}).get("formula_source")
    if not source:
        raise ValueError("该评估没有已保存公式的重放记录")
    return source


def submit_formula_task(connection, service, result_store, mode, document, key, *, entry_id=None):
    """Freeze the requested inputs and enqueue via the existing research queue."""
    candidate_preview = mode == PREVIEW and isinstance(document, dict) and "search_task_id" in document
    alpha_preview = mode == PREVIEW and isinstance(document, dict) and "alpha_task_id" in document
    if alpha_preview:
        _fields(document, ALPHA_SELECTION, label="搜索候选试算")
    elif candidate_preview:
        _fields(document, ("search_task_id", "formula_id"), label="候选试算")
    elif mode == PREVIEW:
        _fields(document, ("expression", "snapshot_id"), ("financial_version",), label="试算")
        draft = validate_draft(document["expression"])
    elif mode == RUN:
        _fields(document, ("revision", "snapshot_id", "backtest"), ("financial_version",), label="公式研究")
        expected = revision_number(document["revision"])
        _fields(document["backtest"], ("start", "end", "topk"), label="回测")
        default_backtest = BacktestConfig(**document["backtest"])
    else:
        _fields(document, ("evaluation_id",), label="重放")

    # Resolve response-loss retries against the same original request; do not
    # rebind them to a newer formula revision or a later dataset.
    name = {PREVIEW: "公式试算", RUN: "已保存公式研究", REPLAY: "公式研究重放"}[mode]
    receipt_request = {"name": name, "formula_action": mode, "formula_entry": entry_id, "parameters": document}
    store = service.store
    with connection.begin():
        retry = store.find_research_replay(receipt_request, key, connection=connection)
    if retry is not None:
        return retry
    if mode == REPLAY:
        _replay_source(result_store, document["evaluation_id"])
        execution = {"mode": mode, "evaluation_id": document["evaluation_id"]}
    elif not (candidate_preview or alpha_preview):
        data, pin = _snapshot(service.data_root, document["snapshot_id"])
        execution = {"mode": mode, **pin, "data": data}

    with connection.begin():
        lock_submissions(connection)
        retry = store.find_research_replay(receipt_request, key, connection=connection)
        if retry is not None:
            return retry
        if alpha_preview:
            match, plan, source = sealed_alpha_candidate(connection, service, document)
            execution = {
                "mode": mode,
                **plan["snapshot"],
                "alpha_source": source,
                "formula_version": json.dumps(match["formula_version"], allow_nan=False),
            }
            if plan["financials"]:
                execution["financials"] = plan["financials"]
        elif candidate_preview:
            _, version, source = sealed_candidate(
                connection, service, document["search_task_id"], document["formula_id"]
            )
            verified_sample(service.data_root, source["sample"])
            execution = {
                "mode": mode,
                **search_snapshot(source["sample"]),
                "formula_version": json.dumps(version.as_dict(), allow_nan=False),
                "search_source": source,
            }
        elif mode == RUN:
            row = active_revision(connection, entry_id, expected)
            if default_backtest.topk > len(data["codes"]):
                raise ValueError("持仓数不能超过股票池大小")
            source = {
                "id": row["id"],
                "revision": row["revision"],
                "name": row["name"],
                "source": row["source"],
                "expression": row["expression"],
                "formula_id": row["formula_id"],
            }
            for attribute in ("template_source", "alpha_source"):
                if attribute in row:
                    source[attribute] = row[attribute]
            execution.update(
                formula_source=json.dumps(source, ensure_ascii=False, allow_nan=False),
                formula_version=json.dumps(row["formula_version"], allow_nan=False),
                backtest=document["backtest"],
            )
        elif mode == PREVIEW:
            execution["formula_version"] = json.dumps(draft["formula_version"], allow_nan=False)
        if mode in {PREVIEW, RUN} and not (candidate_preview or alpha_preview):
            version, factors = _expression_factors(execution)
            if version.expression.financial_fields:
                binding = (
                    pin_displayed_financials(factors, service.data_root, document["financial_version"])
                    if "financial_version" in document
                    else pin_financials(factors, service.data_root)
                )
                assert binding is not None
                if mode == RUN:
                    require_financial_coverage(binding, data["codes"], factors)
                execution["financials"] = binding.as_dict()
        return store.create(receipt_request, execution, key, connection=connection)


def _expression_factors(execution: dict) -> tuple[ExpressionVersion, FactorConfig]:
    version = read_formula_version(json.loads(execution["formula_version"]))
    if not isinstance(version, ExpressionVersion):
        raise ValueError("公式表达式版本无效")
    return version, FactorConfig((FactorSpec(MANUAL_FORMULA, 1, formula_version=version),))


def _valuation_preview_inputs(row, fields):
    inputs = {}
    cutoff = row.date.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=18)
    for field in sorted(fields):
        value = float(row[field]) if pd.notna(row[field]) and isfinite(row[field]) else None
        asof = timestamp(row.get(pe_date_column(row) if field == "pe_ttm" else f"{field}_asof"))
        available = aware_timestamp(row.get(f"{field}_available_at"))
        inputs[field] = {
            "value": value,
            "asof": asof.isoformat() if asof is not None else None,
            "available_at": available.isoformat() if available is not None else None,
            "eligible": pe_observation_reason(value, asof, available, row.date.date(), cutoff) is None,
        }
    return inputs


def execute_formula_task(context: TaskContext, execution: dict) -> dict:
    mode = execution["mode"]
    if mode == REPLAY:
        identifier = execution["evaluation_id"]
        result = replay_formula(
            identifier,
            store=context.result_store_factory(None),
            data_root=context.data_root,
            output=context.runs_root / ".replays" / context.identifier,
        )
        if result["evaluation_id"] != identifier:
            raise ValueError("重放结果与原评估编号不一致")
        return _result_links(result)

    source = execution.get("search_source")
    data_root = verified_sample(context.data_root, source["sample"]) if source else context.data_root
    frozen = load_frozen_snapshot(data_root, execution)
    market, _, calendar, manifest = frozen.inputs
    version, factors = _expression_factors(execution)
    binding = financial_binding(execution, context.data_root)
    if mode == PREVIEW:
        context.stage("factors", "按交易日计算公式试算值", 1)
        frame, _, _ = calculate_factor_values(
            market,
            factors,
            exchange_calendar=calendar.loc[calendar.is_open, "date"],
            financials=fundamentals_for(binding, factors, market),
        )
        dates = sorted(frame.date.unique())[-5:]
        fields = version.expression.financial_fields
        valuation = (
            version.expression.market_fields.intersection(VALUATION_INPUTS)
            if version.operation_version == OPERATION_VERSION
            else frozenset()
        )
        value_field = version.expression.args[0] if version.expression.operator == "neg" else version.expression
        value_unit = None
        if value_field.operator == "field":
            if value_field.value in {"roe_ttm", "roa_ttm"}:
                value_unit = "ratio"
            elif value_field.value in {"ttm_net_profit", "total_mv"}:
                value_unit = "cny"
        rows = [
            {
                "date": row.date.strftime("%Y-%m-%d"),
                "instrument": row.instrument,
                "value": float(row.factor_manual_formula) if isfinite(row.factor_manual_formula) else None,
                "reason": row.expression_reason_manual_formula
                if isinstance(row.expression_reason_manual_formula, str)
                else None,
                **({"financial_inputs": expression_financial_inputs(row, fields)} if fields else {}),
                **({"valuation_inputs": _valuation_preview_inputs(row, valuation)} if valuation else {}),
            }
            for _, row in frame.loc[frame.date.isin(dates)].sort_values(["date", "instrument"]).iterrows()
        ]
        preview = {
            "formula_id": version.id,
            "data_version": manifest["id"],
            "rows": rows,
            **({"value_unit": value_unit} if value_unit else {}),
            **financial_provenance(binding, factors),
        }
        if source:
            if version.id != source["formula_id"] or manifest["id"] != source["sample"]["data_version"]:
                raise ValueError("试算公式或数据版本与原候选不一致")
            preview["source"] = source
        if alpha_source := execution.get("alpha_source"):
            if version.id != alpha_source["formula_id"] or frozen.binding() != alpha_source["snapshot"]:
                raise ValueError("试算与封存候选的公式或行情绑定不一致")
            preview["alpha_source"] = alpha_source
        return {"formula_preview": preview}

    data = DataConfig(
        frozen.root,
        manifest["start"],
        manifest["end"],
        manifest["codes"],
        manifest.get("benchmark", "000300.SH"),
        CrosscheckConfig(manifest.get("cross_validation", {}).get("mode", "off")),
    )
    config = ResearchConfig(
        data, BacktestConfig(**execution["backtest"]), context.runs_root, factors, financials=binding
    )
    _validate_inputs(config, frozen)
    dataset = register_snapshot_dataset(frozen.root, execution, context.repository, context.storage_root)
    store = context.result_store_factory(dataset["id"] if dataset else None)
    result = _result_links(
        _execute(
            config,
            frozen,
            version,
            result_store=store,
            formula_source=json.loads(execution["formula_source"]),
            stage=context.stage,
        )
    )
    if dataset:
        attach_outputs(store, dataset["id"], result)
    return result


def _result_links(result: dict) -> dict:
    return {
        "formula_id": result["formula_id"],
        "data_version": result["data_version"],
        "factor_run_id": result["factor_run_id"],
        "backtest_run_id": result["backtest_id"],
        "evaluation_run_id": result["evaluation_id"],
        **({"financial_version": result["financial_version"]} if "financial_version" in result else {}),
    }
