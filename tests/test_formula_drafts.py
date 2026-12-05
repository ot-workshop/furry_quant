from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from finance_quant.application.formula_drafts import FormulaDraftInference
from finance_quant.research.factor_expression import (
    FIELDS,
    LEGACY_OPERATION_VERSION,
    MATH_OPERATORS,
    MAX_WINDOW,
    OPERATION_VERSION,
    WINDOW_MINIMUM,
    evaluate_expression,
    parse_expression,
)
from support.fakes import make_app, make_service
from support.formula_inference import MEAN_FORMULA, MEAN_IDEA, RETURN_FORMULA, RETURN_IDEA, ModelReply, inference_server

DRAFT_URL = "/api/v1/formulas/draft"


def client_for(tmp_path, inference=None):
    service = make_service(tmp_path / "runs", tmp_path / "data")
    app = make_app(service.runs_root, service=service, formula_inference=inference)
    return TestClient(app, base_url="http://127.0.0.1"), service


def test_syntax_reference_uses_current_grammar_without_inference_or_database(tmp_path):
    client, service = client_for(tmp_path)
    response = client.get("/api/v1/formulas/syntax")
    assert response.status_code == 200
    syntax = response.json()
    assert syntax["operation_version"] == OPERATION_VERSION
    assert set(syntax["fields"]) == set(FIELDS)
    windows = [item for item in syntax["functions"] if "min_window" in item]
    assert {item["name"]: item["min_window"] for item in windows} == WINDOW_MINIMUM
    assert all(item["max_window"] == MAX_WINDOW for item in windows)
    assert {item["name"] for item in syntax["functions"] if "min_window" not in item} == set(MATH_OPERATORS)
    assert {item["lookback"] for item in syntax["templates"]} == {10, 20, 21, 126}
    for example in syntax["examples"] + [item["expression"] for item in syntax["templates"]]:
        result = client.post("/api/v1/formulas/validate", json={"expression": example})
        assert result.status_code == 200, result.text
        assert result.json()["formula_version"]["operation_version"] == LEGACY_OPERATION_VERSION
    assert service.store.list()["total"] == 0


@pytest.mark.parametrize(
    ("idea", "reply", "manual", "required", "expected"),
    [
        (RETURN_IDEA, ModelReply.draft(RETURN_FORMULA), RETURN_FORMULA, ["adj_factor", "close"], 0.5),
        (MEAN_IDEA, ModelReply.draft("rolling_mean(close, 3)", "lower"), MEAN_FORMULA, ["close"], -37 / 3),
    ],
)
def test_chinese_examples_match_manual_values(tmp_path, idea, reply, manual, required, expected):
    with inference_server({idea: reply}) as (model, received):
        client, service = client_for(tmp_path, model)
        assert client.get(DRAFT_URL + "/status").json() == {"available": True}
        response = client.post(DRAFT_URL, json={"description": idea})
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["kind"] == "draft" and draft["expression"] == manual
    assert draft["fields"] == required and draft["lookback"] == 2
    assert draft["windows"] == (
        [{"operator": "lag", "sessions": 2}] if idea == RETURN_IDEA else [{"operator": "rolling_mean", "sessions": 3}]
    )
    validated = client.post("/api/v1/formulas/validate", json={"expression": manual}).json()
    assert draft["formula_id"] == validated["formula_id"]
    assert draft["formula_version"] == validated["formula_version"]
    frame = pd.DataFrame({"instrument": ["SH600000"] * 3, "close": [10, 12, 15], "adj_factor": [1, 1, 1]})
    value, reason = evaluate_expression(frame, parse_expression(draft["expression"]))
    manual_value, _ = evaluate_expression(frame, parse_expression(manual))
    assert value.iloc[-1] == manual_value.iloc[-1]
    assert value.iloc[-1] == pytest.approx(expected)
    assert reason.iloc[:2].to_list() == ["warmup", "warmup"]
    assert service.store.list()["total"] == 0
    [request] = received
    assert request["path"] == "/draft" and request["auth"] == "Bearer fixture"
    assert set(request["body"]) == {"model", "messages", "response_format"}
    [policy, user] = request["body"]["messages"]
    assert policy["role"] == "system" and "adjusted_close" in policy["content"]
    assert user == {"role": "user", "content": idea}
    for secret in ("Bearer fixture", model.endpoint, "test-model"):
        assert secret not in response.text


@pytest.mark.parametrize(
    ("reply", "status", "message"),
    [
        (ModelReply.clarify("请说明回看几个交易日。"), 200, "回看几个交易日"),
        (ModelReply.draft("unknown_price"), 200, "未知行情字段"),
        (ModelReply.draft("lag(close, -1)"), 200, "未来行情"),
        (ModelReply.draft("cs_rank(close)"), 200, "不符合日频表达式"),
        (ModelReply("not JSON"), 502, "格式无效"),
        (ModelReply('{"kind":"clarification","kind":"draft"}'), 502, "格式无效"),
        (ModelReply.draft("close", finish_reason="length"), 502, "格式无效"),
        (ModelReply("x" * 17000), 502, "格式无效"),
        (ModelReply(refusal="hidden provider diagnostic"), 422, "模型拒绝"),
    ],
)
def test_ambiguous_unsupported_and_failed_model_results(tmp_path, reply, status, message):
    with inference_server({"测试": reply}) as (model, _):
        client, service = client_for(tmp_path, model)
        response = client.post(DRAFT_URL, json={"description": "测试"})
    assert response.status_code == status and message in str(response.json())
    assert "expression" not in response.json() and "hidden provider diagnostic" not in response.text
    assert service.store.list()["total"] == 0


def test_waits_for_model_after_connect_deadline_and_keeps_request_admission(tmp_path, monkeypatch):
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    release, arrived = Event(), Event()
    with (
        inference_server({"等待": ModelReply.draft("close", gate=release, arrived=arrived)}, connect_timeout=0.5) as (
            model,
            received,
        ),
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        client, service = client_for(tmp_path, model)
        for body in (
            {},
            {"description": 1},
            {"description": " "},
            {"description": "x" * 1001},
            {"description": "等待", "snapshot": "extra"},
        ):
            assert client.post(DRAFT_URL, json=body).status_code == 422
        refused = client.post(DRAFT_URL, json={"description": "等待"}, headers={"Origin": "https://other.invalid"})
        assert refused.status_code == 403 and received == []
        pending = pool.submit(client.post, DRAFT_URL, json={"description": "等待"})
        try:
            assert arrived.wait(timeout=10)
            with pytest.raises(TimeoutError):
                pending.result(timeout=0.75)
            assert len(received) == 1
        finally:
            release.set()
        response = pending.result(timeout=5)
        assert response.status_code == 200 and response.json()["expression"] == "close"
        assert service.store.list()["total"] == 0


def test_roe_raw_supported_and_thinking_budget_excludes_reasoning_from_the_draft(tmp_path):
    idea = "使用 ROE 作为因子"
    reasoning = "private model text" * 1500
    with inference_server({idea: ModelReply.draft("roe_ttm", "raw", reasoning=reasoning)}) as (model, calls):
        client, service = client_for(tmp_path, replace(model, thinking=True))
        assert client.get(DRAFT_URL + "/status").json() == {"available": True, "thinking_requested": True}
        response = client.post(DRAFT_URL, json={"description": idea})
    assert response.status_code == 200 and "private model text" not in response.text
    assert response.json()["expression"] == "roe_ttm"
    assert response.json()["direction"] == "raw"
    assert response.json()["fundamental_fields"] == [
        {"field": "roe_ttm", "label": "TTM 净资产收益率", "unit": "小数", "source": "financial"},
    ]
    assert calls[0]["body"]["thinking"] == {"type": "enabled"}
    assert calls[0]["body"]["reasoning_effort"] == "high"
    assert service.store.list()["total"] == 0


def test_thinking_is_explicit_by_default_for_the_official_trial_model():
    official = {
        "FORMULA_DRAFT_URL": "https://api.deepseek.com/chat/completions",
        "FORMULA_DRAFT_MODEL": "deepseek-flash",
    }
    relay = official | {"FORMULA_DRAFT_URL": "http://127.0.0.1:3000/draft"}
    assert FormulaDraftInference.from_environment(official).thinking
    assert not FormulaDraftInference.from_environment(official | {"FORMULA_DRAFT_THINKING": "disabled"}).thinking
    assert not FormulaDraftInference.from_environment(relay).thinking
    assert FormulaDraftInference.from_environment(relay | {"FORMULA_DRAFT_THINKING": "enabled"}).thinking


def test_thinking_keeps_a_separate_limit_for_final_content(tmp_path):
    with inference_server({"测试": ModelReply("x" * 16385, reasoning="valid reasoning")}) as (model, _):
        client, _ = client_for(tmp_path, replace(model, thinking=True))
        response = client.post(DRAFT_URL, json={"description": "测试"})
    assert response.status_code == 502 and "valid reasoning" not in response.text


def test_disabled_drafts_keep_manual_validation(tmp_path):
    client, _ = client_for(tmp_path)
    assert client.get(DRAFT_URL + "/status").json() == {"available": False}
    assert client.post(DRAFT_URL, json={"description": RETURN_IDEA}).status_code == 503
    assert client.post("/api/v1/formulas/validate", json={"expression": RETURN_FORMULA}).status_code == 200


@pytest.mark.parametrize(
    "url",
    (
        "",
        "http://remote.invalid/api",
        "https://bad.invalid:xyz",
        "https://a:b@host.invalid",
        "https://host.invalid/draft?key=hidden",
    ),
)
def test_invalid_or_missing_endpoint_is_unavailable(url):
    assert FormulaDraftInference.from_environment({"FORMULA_DRAFT_URL": url, "FORMULA_DRAFT_MODEL": "model"}) is None
