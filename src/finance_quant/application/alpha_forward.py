"""Confirm a saved Alpha-GPT candidate through the existing forward-registration seal."""

from datetime import date

from finance_quant.checksums import canonical_json_sha256
from finance_quant.data.market import load_frozen_snapshot
from finance_quant.persistence.formula_library import formula_history
from finance_quant.persistence.forward_registration import register_and_confirm
from finance_quant.research.manual_formula import ExpressionVersion, read_formula_version
from finance_quant.web.forward_writes import _calendar_for_registration, _registration_request, _source_calendar


def confirm_candidate(connection, service, session_id, payload, key):
    from finance_quant.application.alpha_sessions import get_session  # noqa: PLC0415

    fields = {"round_id", "horizon_id", "fold", "saved_formula_id", "revision", "name", "signal_date", "dataset_id"}
    if not isinstance(payload, dict) or set(payload) != fields:
        raise ValueError("请确认轮次、周期、留出折、已保存公式及前瞻日历")
    if type(payload["fold"]) is not int or type(payload["revision"]) is not int:
        raise ValueError("留出折或公式版本无效")
    request = {"alpha_session_id": session_id, **payload}

    def freeze():
        from finance_quant.application.forward_registration import _freeze_registration  # noqa: PLC0415

        session = get_session(connection, service.store, session_id)
        record = next((row for row in session["rounds"] if row["round_id"] == payload["round_id"]), None)
        if record is None:
            raise ValueError("轮次不属于当前会话")
        task = record["holdout_task"] or record["task"]
        report = (task["result"] or {}).get("alpha_search")
        if task["status"] != "succeeded" or not report or report.get("holdout_state") != "evaluated":
            raise ValueError("请在留出评价完成后确认前瞻")
        horizon = next((row for row in report["horizons"] if row["horizon_id"] == payload["horizon_id"]), None)
        if horizon is None:
            raise ValueError("该轮次未运行所选周期")
        fold = next((row for row in horizon["folds"] if row["fold"] == payload["fold"]), None)
        if not fold or fold["status"] != "completed":
            raise ValueError("该周期和留出折没有合格候选")
        result = next(row for row in fold["attempts"] if row["formula_id"] == fold["winner"])
        saved = next(
            (
                row
                for row in formula_history(connection, payload["saved_formula_id"])
                if row["revision"] == payload["revision"]
            ),
            None,
        )
        version = read_formula_version(result["formula_version"])
        if (
            not isinstance(version, ExpressionVersion)
            or not saved
            or saved["removed"]
            or (saved["formula_id"] != version.id or saved["formula_version"] != version.as_dict())
        ):
            raise ValueError("已保存公式与所选周期胜出候选不一致")
        search = record["plan"]["search"]
        if report["plan"] != search:
            raise ValueError("已封存的研究计划与任务不一致")
        frozen = load_frozen_snapshot(service.data_root, search["snapshot"])
        codes = frozen.inputs[3]["codes"]
        name_date_source = {name: payload[name] for name in ("name", "signal_date", "dataset_id")}
        checked, signal_date = _registration_request(
            {
                **name_date_source,
                "pool_codes": codes,
                "top_k": search["portfolio"]["topk"],
                "factor_window": 2,
                "factor_direction": "high",
            }
        )
        if signal_date <= max(date.fromisoformat(item[:10]) for item in search["observation_cutoffs"]):
            raise ValueError("前瞻信号日必须晚于研究观察截止日")
        checked.update(factor="expression", factor_window=version.expression.lookback)
        raw, digest = _source_calendar(connection, service.runs_root.parent, checked["dataset_id"])
        calendar = _calendar_for_registration(raw, digest, signal_date, checked["factor_window"])
        candidate = {
            "session_id": session_id,
            "round_id": record["round_id"],
            "task_id": task["id"],
            "fold": fold["fold"],
            "formula_id": version.id,
            "formula_version": version.as_dict(),
            "saved_formula_id": saved["id"],
            "revision": saved["revision"],
            "selection_sha256": report["selection_sha256"],
            "research_plan_sha256": canonical_json_sha256(search),
            "research_snapshot": search["snapshot"],
            "financials": search["financials"],
            "portfolio": search["portfolio"],
        }
        return _freeze_registration(
            checked, signal_date, calendar, candidate=candidate, horizon_id=horizon["horizon_id"]
        )

    return register_and_confirm(service.store.engine, key=key, request=request, freeze=freeze, connection=connection)
