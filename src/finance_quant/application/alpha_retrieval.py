"""Retrieve citations and seed ideas from the reviewed research catalog."""

from __future__ import annotations

import re
from pathlib import Path

from finance_quant.application.research_requests import _fields
from finance_quant.checksums import canonical_json_sha256, sha256_text
from finance_quant.research.factor_expression import LEGACY_FIELDS, expression_syntax
from finance_quant.research.manual_formula import ExpressionVersion
from finance_quant.task_contracts import TaskConflict

DOC_ROOT = Path(__file__).resolve().parents[3] / "docs"
PUBLIC_SOURCE = "https://github.com/ot-workshop/furry_quant/blob/master/"
APPROVED_DOCS = {
    "factor-library": ("日频因子库", "factor-library.md", "## 指标口径", None),
    "lookahead-audit": ("可用时点和未来函数", "lookahead-audit.md", "## 基本原则", None),
    "alpha-gpt-paper": (
        "Alpha-GPT 论文（EMNLP 2025）",
        "alpha-gpt-reference.md",
        "## 摘要摘录",
        "https://aclanthology.org/2025.emnlp-demos.14/",
    ),
}
TOKENS = re.compile(r"[a-z_0-9][a-z_0-9-]*|[\u3040-\u30ff\u3400-\u9fff]")


def _citation(document_id, title, location, source, version, text):
    return {
        "document_id": document_id,
        "title": title,
        "location": location,
        "source": source,
        "version": version,
        "content_sha256": sha256_text(text),
        "text": text,
    }


def reference_catalog():
    citations = []
    for identifier, (title, filename, section, source) in APPROVED_DOCS.items():
        try:
            document = (DOC_ROOT / filename).read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        body = document.partition(section)[2].split("\n## ", 1)[0].strip()
        version = sha256_text(document)
        paragraphs = [part.strip() for part in body.split("\n\n") if part.strip()]
        citations.extend(
            _citation(
                identifier,
                title,
                f"{section[3:]} · 段落 {index}",
                source or PUBLIC_SOURCE + f"docs/{filename}",
                version,
                text,
            )
            for index, text in enumerate(paragraphs, 1)
            if len(text) <= 2200
        )
    syntax = expression_syntax(strict_valuation=False)
    version = canonical_json_sha256(syntax)
    source = PUBLIC_SOURCE + "src/finance_quant/research/factor_expression.py"
    citations.extend(
        _citation(
            "expression-catalog",
            "可执行字段目录",
            field,
            source,
            version,
            f"{field} · {detail['label']} · {detail['unit']}",
        )
        for field, detail in syntax["field_details"].items()
    )
    citations.extend(
        _citation(
            "reviewed-examples",
            "已审核公式示例",
            item["id"],
            source,
            version,
            f"{item['label']} · {item['expression']} · {item['direction']}",
        )
        for item in syntax["templates"]
    )
    return citations


def search_references(query):
    terms = set(TOKENS.findall(query.casefold()))
    if len(query) > 1000:
        raise ValueError("资料检索最多 1000 个字符")
    ranked = [
        {**row, "score": len(terms.intersection(TOKENS.findall((row["title"] + " " + row["text"]).casefold())))}
        for row in reference_catalog()
    ]
    ranked.sort(key=lambda row: (-row["score"], row["document_id"], row["location"]))
    if terms:
        ranked = [row for row in ranked if row["score"]]
    else:
        ranked = list({row["document_id"]: row for row in reversed(ranked)}.values())
    return {"query": query, "items": ranked[:12]}


def verify_references(selection):
    _fields(selection, ("query", "items"), label="资料引用")
    query, items = selection["query"], selection["items"]
    if not isinstance(query, str) or not isinstance(items, list) or len(items) > 12:
        raise ValueError("请选择检索结果中的资料")
    key_fields = ("document_id", "version", "location", "content_sha256")
    current = {tuple(row[field] for field in key_fields): row for row in search_references(query)["items"]}
    result = []
    for item in items:
        _fields(item, key_fields, label="资料引用")
        if any(not isinstance(item[field], str) or len(item[field]) > 200 for field in key_fields):
            raise ValueError("资料引用格式无效")
        row = current.pop(tuple(item[field] for field in key_fields), None)
        if row is None:
            raise TaskConflict("所选引用版本已变化或不在本次检索中，请重新检索")
        result.append(row)
    return {"query": query, "items": result}


def autonomous_context(intent, fields, retrieval, *, parent_selection_sha256=None):
    if retrieval["items"] and retrieval.get("method") != "automatic":
        retrieval = {**retrieval, "method": "selected"}
    else:
        query = retrieval["query"] or f"Alpha-GPT {intent}".strip()[:1000]
        result = search_references(query)
        by_document = {}
        for item in result["items"]:
            by_document.setdefault(item["document_id"], item)
        retrieval = {"query": query, "items": list(by_document.values())[:3], "method": "automatic"}

    proposal = propose_seeds({"intent": intent, "fields": fields, "autonomous": True})
    text = proposal["hypothesis"]
    if parent_selection_sha256 is not None:
        text = f"{text}：按本轮预算复验父轮各周期各折的验证结果。"
    return retrieval, {"text": text, "parent_selection_sha256": parent_selection_sha256}


def review_round_context(retrieval, configuration, fields):
    verified = verify_references(retrieval) if retrieval else {"query": "", "items": []}
    if configuration["autonomous"]:
        return autonomous_context(configuration["intent"], fields, verified)
    return verified, None


def propose_seeds(document):
    _fields(document, ("intent", "fields", "autonomous"), label="研究意图")
    intent, fields, autonomous = document["intent"], document["fields"], document["autonomous"]
    if (
        not isinstance(intent, str)
        or len(intent) > 1000
        or type(autonomous) is not bool
        or not isinstance(fields, list)
        or not fields
        or len(fields) > len(LEGACY_FIELDS)
        or any(not isinstance(field, str) or field not in LEGACY_FIELDS for field in fields)
    ):
        raise ValueError("请说明研究意图并选择实际可计算字段")
    terms = re.findall(r"[a-z_0-9]+|[\u3040-\u30ff\u3400-\u9fff]+", intent.casefold())
    joined = " ".join(terms)
    goal = next(
        (
            label
            for label, aliases in (
                ("低波动", ("波动", "risk", "volatility", "リスク")),
                ("反转", ("反转", "reversal", "revert", "反転")),
                ("财务收益", ("财务", "盈利", "value", "earnings", "財務")),
                ("动量", ("动量", "收益", "momentum", "return", "モメンタム")),
            )
            if any(alias in joined for alias in aliases)
        ),
        None,
    )
    if goal is None and not autonomous:
        return {
            "kind": "clarification",
            "question": "希望寻找动量、反转、低波动，还是财务收益信号？请补充希望采用的回看区间。",
        }
    definitions = {(item["id"], item["label"]): item["expression"] for item in expression_syntax()["templates"]}
    generated = [(label, expression, identifier) for (identifier, label), expression in definitions.items()]
    if "adjusted_close" not in fields:
        field = next((name for name in ("close", "open", "volume") if name in fields), fields[0])
        generated = [(label, expression.replace("adjusted_close", field), None) for label, expression, _ in generated]
    if {"ttm_net_profit", "total_mv"}.issubset(fields):
        generated.insert(0, ("财务收益", "ttm_net_profit / total_mv", None))
    generated.sort(key=lambda item: not (goal and goal in item[0]))
    seeds = []
    for label, expression, evidence_location in generated[:4]:
        parsed = ExpressionVersion.from_input({"operator": "expression", "expression": expression})
        if parsed.expression.logical_fields.issubset(fields):
            seeds.append(
                {
                    "name": label,
                    "expression": expression,
                    "formula_id": parsed.id,
                    "evidence_location": evidence_location,
                }
            )
    return {"kind": "suggestions", "hypothesis": goal or "比较所选字段的趋势、反转和波动", "seeds": seeds}
