"""Verify candidate analysis sends only sealed evidence and keeps credentials server-side."""

import json
from collections import defaultdict

import httpx
from fastapi.testclient import TestClient

from finance_quant.alpha_lab.artifacts import create_archive, folder, read, write
from finance_quant.alpha_lab.config import Plan
from finance_quant.alpha_lab.data import version_for
from finance_quant.application.formula_drafts import FormulaDraftInference
from support.fakes import make_app, make_service
from support.formula_inference import ModelReply, inference_server

STATUS = "/api/v1/alpha-lab/analysis/status"
REPORT = {
    "explanation": "按过去五日均价给股票打分，高分偏向价格水平较高的股票。",
    "feasibility": "已有收盘价可计算，需要四个交易日预热。验证期样本仍需独立检验。",
    "risks": ["价格水平筛选可能把股票名义价格当作趋势。"],
    "checks": ["比较价格水平中性化前后的验证期 Rank IC。"],
}


def fixture_client(tmp_path, inference=None):
    service = make_service(tmp_path / "runs", tmp_path / "data")
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": "sealed-market", "fields": ["open", "close"], "codes": ["600001.SH"]},
            "periods": {
                "train": ["2020-01-03", "2024-12-31"],
                "validation": ["2025-01-07", "2026-01-05"],
            },
        }
    )
    path = folder(service.runs_root, "joint-model")
    expression = "rolling_mean(close, 5)"
    identifier = version_for(expression, plan.data.fields).id
    write(
        path / "model.json",
        {
            "plan": plan.model_dump(mode="json"),
            "selection_policy": "train-only-v1",
            "selected_ids": [identifier],
            "credential_fixture": "not-evidence",
        },
    )
    with create_archive(path / "candidates.sqlite3") as db:
        db.execute(
            "INSERT INTO candidates (formula_id, expression, sample_count, training_rank_ic, validation_rank_ic, "
            "validation_net, selected_goal, selection_net) VALUES (?, ?, ?, ?, ?, ?, ?,0.11)",
            (identifier, expression, 2, 0.02, 0.03, 0.123, "sharpe"),
        )
    app = make_app(service.runs_root, service=service, formula_inference=inference)
    route = f"/api/v1/alpha-lab/models/joint-model/candidates/{identifier}/analysis"
    return TestClient(app, base_url="http://127.0.0.1"), route


def test_explains_archived_formula_and_interprets_only_its_metrics(tmp_path):
    replies = defaultdict(lambda: ModelReply(json.dumps(REPORT, ensure_ascii=False)))
    with inference_server(replies) as (inference, calls):
        client, route = fixture_client(tmp_path, inference)
        assert client.get(STATUS).json() == {"available": True}
        report_response = client.get(route.removesuffix("/analysis") + "/feasibility")
        assert report_response.status_code == 200
        report = report_response.json()
        assert report["status"] == "pending" and report["score"] is None
        assert report["checked_maximum"] == 0
        assert client.post(route, json={"prompt": "replace the archived formula"}).status_code == 422
        assert not calls
        response = client.post(route, json={})
    assert response.status_code == 200
    assert response.json() == {"model": "test-model", **REPORT}
    (request,) = calls
    assert request["auth"] == "Bearer fixture"
    payload = request["body"]
    assert payload["response_format"] == {"type": "json_object"}
    assert "thinking" not in payload
    evidence = json.loads(payload["messages"][1]["content"])
    assert evidence["expression"] == "rolling_mean(close, 5)"
    assert evidence["warmup_sessions"] == 4
    assert evidence["train_rank_ic"] == 0.02
    assert evidence["validation"]["validation_rank_ic"] == 0.03
    assert evidence["validation"]["validation_net"] == 0.123
    assert evidence["validation_dates"] == ["2025-01-07", "2026-01-05"]
    assert evidence["universe_size"] == 1
    assert evidence["feasibility_report"] == report
    assert "不要另行打分" in payload["messages"][0]["content"]
    for internal in ("Bearer fixture", "sealed-market", "600001.SH", "not-evidence", "2026-10-30"):
        assert internal not in response.text
        assert internal not in payload["messages"][1]["content"]


def test_analysis_pins_the_requested_backfill_instead_of_latest_or_archived_metrics(tmp_path):
    replies = defaultdict(lambda: ModelReply(json.dumps(REPORT, ensure_ascii=False)))
    with inference_server(replies) as (inference, calls):
        client, route = fixture_client(tmp_path, inference)
        formula = route.split("/")[-2]
        path = folder(tmp_path / "runs", "joint-model") / "model.json"
        model = read(path)
        old = {
            "run_id": "earlier",
            "task_id": "task-a",
            "metrics": {"validation_net": -0.02, "turnover": 0.15},
            "average_invested": 0.61,
        }
        new = {
            "run_id": "later",
            "task_id": "task-b",
            "metrics": {"validation_net": 0.81, "turnover": 0.89},
            "average_invested": 0.99,
        }
        model.update(
            validation_runs={formula: "later"},
            original_validation_runs={},
            validation_execution={formula: new},
            validation_history={"task-a": {formula: old}, "task-b": {formula: new}},
        )
        write(path, model)
        assert client.post(route + "?run_id=unknown", json={}).status_code == 404
        assert client.post(route + "?run_id=earlier", json={}).status_code == 200
        assert client.post(route, json={}).status_code == 200
    assert len(calls) == 2
    for call, receipt in zip(calls, (old, new), strict=True):
        evidence = json.loads(call["body"]["messages"][1]["content"])
        assert (
            evidence["validation"]["run_id"] == evidence["feasibility_report"]["validation_run_id"] == receipt["run_id"]
        )
        assert evidence["validation"]["validation_net"] == receipt["metrics"]["validation_net"]
        assert evidence["validation"]["turnover"] == receipt["metrics"]["turnover"]
        assert evidence["validation"]["average_invested"] == receipt["average_invested"]


def test_unconfigured_and_malformed_analysis_do_not_return_fake_results(tmp_path):
    client, route = fixture_client(tmp_path)
    assert client.get(STATUS).json() == {"available": False}
    assert client.post(route, json={}).status_code == 503
    with inference_server(defaultdict(lambda: ModelReply(json.dumps({"explanation": "partial"})))) as (inference, _):
        client, route = fixture_client(tmp_path / "configured", inference)
        response = client.post(route, json={})
    assert response.status_code == 502
    assert "格式无效" in response.json()["detail"]
    assert "partial" not in response.text


def test_deepseek_analysis_disables_thinking_and_retries_a_truncated_reply(tmp_path, monkeypatch):
    payloads = []
    complete = {**REPORT, "risks": [f"风险 {i}" for i in range(6)]}
    with_metadata = {**complete, "type": "assessment", "checks_note": "附加字段"}

    def respond(request):
        assert request.url == httpx.URL("https://api.deepseek.com/chat/completions")
        payloads.append(json.loads(request.content))
        choice = (
            {"message": {"content": '{"explanation":'}, "finish_reason": "length"}
            if len(payloads) == 1
            else {"message": {"content": json.dumps(with_metadata)}, "finish_reason": "stop"}
        )
        return httpx.Response(200, json={"choices": [choice]})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs)
    )
    inference = FormulaDraftInference("https://api.deepseek.com/chat/completions", "deepseek-flash", "fixture")
    client, route = fixture_client(tmp_path, inference)

    response = client.post(route, json={})
    assert response.status_code == 200
    assert response.json() == {"model": "deepseek-flash", **complete}
    assert [payload["max_tokens"] for payload in payloads] == [2400, 3600]
    assert all(payload["thinking"] == {"type": "disabled"} for payload in payloads)
    assert payloads[0]["messages"] == payloads[1]["messages"]


def test_analysis_reports_authentication_failure_without_retry_or_provider_content(tmp_path):
    replies = defaultdict(lambda: ModelReply("secret provider detail", status=401))
    with inference_server(replies) as (inference, calls):
        client, route = fixture_client(tmp_path, inference)
        response = client.post(route, json={})
    assert len(calls) == 1
    assert response.status_code == 502
    assert "身份验证" in response.json()["detail"]
    assert "secret provider detail" not in response.text
