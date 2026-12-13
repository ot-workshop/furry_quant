"""Run the three-year example through HTTP, the worker, and native Qlib."""

import json

from fastapi.testclient import TestClient
from test_return_comparison import execute

from finance_quant.storage import ResultStore
from scripts.generate_multiyear_comparison import generate
from support.fakes import make_app, make_service


def test_three_year_warehouse_comparisons_use_synthetic_financials(tmp_path):
    root = tmp_path / "example"
    summary = generate(root)
    data, runs = root / "data", root / "runs"
    service = make_service(runs, data)
    client = TestClient(make_app(runs, data, service=service), base_url="http://127.0.0.1")

    _, result = execute(client, service, json.loads((root / "return-comparison.json").read_bytes()), "multiyear")
    assert result["metadata"]["is_synthetic"]
    assert result["metadata"]["provenance"]["financials"]["version"] == summary["financial_version"]
    assert len(result["rows"]) == 4 and result["selection"] is None
    assert len(result["sample_days"]) == summary["analysis_sessions"] == 783
    assert all(day["common"] == summary["stocks"] == 20 for day in result["sample_days"])
    assert all(row["trading_days"] == 783 and row["metrics"]["trade_count"] > 0 for row in result["rows"])
    mixed = next(row for row in result["rows"] if row["sample"] == "common" and row["candidate_id"] == "fundamentals")
    store = ResultStore(runs)
    history = store.get("factors", mixed["factor_run_id"])["history"]
    assert any(row["raw"]["value"] > 0 and 0 < row["raw"]["gross_margin_ttm"] < 1 for row in history)

    _, split = execute(client, service, json.loads((root / "split.json").read_bytes()), "multiyear-split")
    assert split["metadata"]["is_synthetic"]
    assert split["metadata"]["validation_kind"] == "retrospective_split"
    train = [row for row in split["rows"] if row["period"] == "train"]
    assert {row["candidate_id"] for row in train} == {"momentum", "fundamentals"}
    assert all(row["trading_days"] == 522 for row in train)
    assert len(split["rows"]) == 3
    (tested,) = [row for row in split["rows"] if row["period"] == "validation"]
    assert tested["candidate_id"] == split["metadata"]["selected_candidate"] == split["selection"]["candidate_id"]
    assert tested["trading_days"] == 261
    assert store.get("backtests", tested["backtest_run_id"])["trades"]
