import pytest

from finance_quant.application.alpha_retrieval import autonomous_context, review_round_context, search_references
from finance_quant.checksums import sha256_text
from finance_quant.task_contracts import TaskConflict


def test_approved_paper_and_field_references_are_versioned():
    query = "Alpha-GPT adjusted_close"
    items = search_references(query)["items"]
    paper = next(row for row in items if row["document_id"] == "alpha-gpt-paper")
    field = next(row for row in items if row["document_id"] == "expression-catalog")
    assert paper["source"] == "https://aclanthology.org/2025.emnlp-demos.14/"
    assert paper["location"] == "摘要摘录 · 段落 1"
    assert paper["content_sha256"] == sha256_text(paper["text"])
    assert field["location"] == "adjusted_close"
    selected = [
        {key: item[key] for key in ("document_id", "location", "version", "content_sha256")} for item in (paper, field)
    ]
    verified, hypothesis = review_round_context(
        {"query": query, "items": selected}, {"intent": "动量", "autonomous": False}, ["adjusted_close"]
    )
    assert verified["items"] == [paper, field] and hypothesis is None
    selected[0]["version"] = "0" * 64
    with pytest.raises(TaskConflict, match="版本已变化"):
        review_round_context(
            {"query": query, "items": selected}, {"intent": "动量", "autonomous": False}, ["adjusted_close"]
        )


def test_autonomous_context_records_search_and_parent_validation_basis():
    fields = ["adjusted_close", "ttm_net_profit", "total_mv"]
    intent = "比较动量和盈利"
    retrieval, first = review_round_context({}, {"intent": intent, "autonomous": True}, fields)
    assert retrieval["method"] == "automatic"
    assert retrieval["query"] == f"Alpha-GPT {intent}"
    assert any(row["document_id"] == "alpha-gpt-paper" for row in retrieval["items"])
    assert first["text"] and first["parent_selection_sha256"] is None

    continued, hypothesis = autonomous_context(intent, fields, retrieval, parent_selection_sha256="a" * 64)
    assert continued == retrieval
    assert hypothesis["text"] != first["text"]
    assert hypothesis["parent_selection_sha256"] == "a" * 64
