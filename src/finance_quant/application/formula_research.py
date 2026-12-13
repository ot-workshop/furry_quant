"""Read a formula's immutable version, the evaluations that used it and the corresponding accounts."""

from __future__ import annotations

from finance_quant.persistence.formula_library import formula_history
from finance_quant.persistence.results import formula_evaluations, visible_account_summaries
from finance_quant.persistence.tasks import formula_task_links
from finance_quant.research.factor_expression import expression_syntax, parse_expression
from finance_quant.research.manual_formula import MANUAL_FORMULA, ExpressionVersion, read_formula_version


def _meaning(expression):
    syntax = expression_syntax()
    fields = syntax["field_details"]
    details = [{"field": key, **fields[key]} for key in sorted(expression.logical_fields)]
    for template in syntax["templates"]:
        if parse_expression(template["expression"]) == expression:
            return details, f"{template['label']}。{template['direction']}。"
    if expression == parse_expression(syntax["financial_example"]["expression"]):
        return details, "盈利收益率。以过去十二个月归母净利润除以总市值，衡量每元市值对应的盈利。亏损时该值为负。"

    if expression == parse_expression("1 / pb"):
        return (
            details,
            "账面市值比。对于正市净率，数值越大表示每元市值对应的账面净资产越多。需留意净资产为负或接近零的公司。",
        )
    if expression.operator == "sub" and expression.args[1].operator == "number" and expression.args[1].value == 1:
        ratio = expression.args[0]
        if ratio.operator == "div":
            field, prior = ratio.args
            if field.operator == "field" and prior.operator == "lag" and prior.args[0] == field:
                label = fields[field.value]["label"]
                return details, f"衡量{label}相对 {prior.value} 个交易日前的变化率。基期为正时，变化率越高，得分越高。"

    def describe(node):
        op = node.operator
        if op == "field":
            return fields[node.value]["label"]
        if op == "number":
            return str(node.value)
        left = describe(node.args[0])
        if op == "lag":
            return f"{node.value} 个交易日前的（{left}）"
        if op.startswith("rolling_"):
            label = {
                "rolling_mean": "均值",
                "rolling_sum": "总和",
                "rolling_min": "最小值",
                "rolling_max": "最大值",
                "rolling_std": "标准差",
            }[op]
            return f"（{left}）近 {node.value} 个交易日的{label}"
        if len(node.args) == 1:
            label = {"neg": "取负", "pos": "保持原值", "abs": "取绝对值", "sqrt": "开平方", "log": "取自然对数"}[op]
            return f"对（{left}）{label}"
        verb = {"add": "加上", "sub": "减去", "div": "除以", "mul": "乘以"}[op]
        return f"（{left}）{verb}（{describe(node.args[1])}）"

    return details, f"{describe(expression)}。按公式值从高到低评分，经济假设还需结合研究样本检验。"


def _scope(meta):
    kind = meta.get("universe_kind")
    if kind == "index" or meta["data_version"].startswith("csi300-"):
        return "沪深300历史成分"
    if kind == "market":
        return "全市场仓库"
    if kind == "custom":
        return "自选股票"
    return "固定快照"


def _evaluation(run_id, dataset_id, meta, reference):
    configs = meta.get("factor_config") or []
    matched = []
    for spec in configs:
        source = spec.get("saved_formula") or (meta.get("formula_source") if len(configs) == 1 else None)
        if not source or any(source.get(k) != v for k, v in reference.items()):
            continue
        version = read_formula_version(spec["formula_version"])
        if not isinstance(version, ExpressionVersion) or version.id != reference["formula_id"]:
            raise ValueError("评估记录的表达式与公式版本不一致")
        matched.append(spec.get("id") or spec["name"])
    if len(matched) != 1 or meta["id"] != run_id:
        raise ValueError("无法确认评估使用的因子实例")
    provenance = meta.get("provenance") or {}
    return {
        "id": run_id,
        "factor_key": matched[0],
        "factor_run_id": meta["factor_run_id"],
        "single": len(configs) == 1 and configs[0]["name"] == MANUAL_FORMULA,
        "start": meta["start"],
        "end": meta["end"],
        "horizons": meta["evaluation"]["horizons"],
        "scope": _scope(meta),
        "sample_size": meta["sample_size"],
        "filtered": bool(meta.get("universe_filters") or provenance.get("universe_filters")),
        "data_version": meta["data_version"],
        "financial_version": provenance.get("financial_version"),
        "industry_version": provenance.get("industry_version") or (meta.get("industry_data") or {}).get("id"),
        "neutralized": (meta.get("neutralization") or {}).get("mode") == "industry",
        "dataset_id": dataset_id,
        "uses": [],
    }


def _account(row):
    metrics = row["metrics"] or {}
    return {
        "id": row["id"],
        "net": metrics.get("total_return"),
        "turnover": metrics.get("avg_turnover"),
        "drawdown": metrics.get("max_drawdown"),
        "filled": row["filled"],
    }


def formula_research(connection, entry_id: str, revision: int) -> dict:
    versions = formula_history(connection, entry_id)
    entry = next((item for item in versions if item["revision"] == revision), None)
    if not entry or entry["removed"]:
        raise FileNotFoundError("未找到可查阅的公式版本")
    version = read_formula_version(entry["formula_version"])
    if not isinstance(version, ExpressionVersion) or version.id != entry["formula_id"]:
        raise ValueError("公式版本校验失败")
    reference = {key: entry[key] for key in ("id", "revision", "formula_id")}
    fields, meaning = _meaning(version.expression)
    evaluations = {}
    unavailable = 0
    for identifier, dataset_id, meta in formula_evaluations(connection, reference):
        try:
            evaluations[identifier] = _evaluation(identifier, dataset_id, meta, reference)
        except (KeyError, TypeError, ValueError):
            unavailable += 1

    tasks, links = [], []
    for job in formula_task_links(connection, reference, list(evaluations)):
        result = job["result"] or {}
        experiment = result.get("experiment_run_id")
        tasks.append(
            {
                "id": job["id"],
                "name": job["name"],
                "status": job["status"],
                "created_at": job["created_at"].isoformat(),
                "experiment_id": experiment,
            }
        )
        if job["status"] != "succeeded":
            continue
        rows = (job["accounts"] or []) if experiment else [result]
        for row in rows:
            record = evaluations.get(row.get("evaluation_run_id"))
            if not record or record["factor_run_id"] != row.get("factor_run_id"):
                continue
            links.append((job, row, record))
    models = {
        origin["training_source"]["model_id"]
        for origin in (entry, *entry.get("discoveries", []))
        if origin.get("training_source") and origin["formula_id"] == version.id
    }
    accounts = visible_account_summaries(
        connection,
        {row["backtest_run_id"] for _, row, _ in links if row.get("backtest_run_id")},
        model_ids=models,
        formula_id=version.id,
    )
    for job, row, record in links:
        account = accounts.get(row.get("backtest_run_id"))
        record["uses"].append(
            {
                "task_id": job["id"],
                "name": job["name"],
                "candidate_id": row.get("candidate_id"),
                "period": row.get("period"),
                "sample": row.get("sample"),
                "account": _account(account)
                if account and account["factor_run_id"] == record["factor_run_id"]
                else None,
            }
        )
    validations = []
    for account in accounts.values():
        source = account["source"] or {}
        if (
            source.get("kind") == "candidate_validation"
            and source.get("model_id") in models
            and source.get("formula_id") == version.id
        ):
            validations.append({**_account(account), "model_id": source["model_id"], "task_id": source.get("task_id")})
    return {
        **reference,
        "fields": fields,
        "meaning": meaning,
        "evaluations": list(evaluations.values()),
        "unavailable": unavailable,
        "tasks": tasks,
        "validations": validations,
    }
