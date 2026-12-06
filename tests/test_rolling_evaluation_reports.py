import pytest
from fastapi.testclient import TestClient

from finance_quant.storage import ResultStore
from support.fakes import make_app


def rolling_report(*, horizon="d1", identifier="rolling-eval-test", mean=0.125):
    summary = {"mean": mean, "ir": 0.4, "valid_dates": 2}
    return {
        "metadata": {
            "id": identifier,
            "name": "本地滚动测试诊断",
            "created_at": "2026-01-05T00:00:00Z",
            "rolling_id": "rolling-test",
            "formula_id": "formula-test",
            "fold": 2,
            "factor_run_id": "factor-test",
            "report_cutoff": "2026-01-02T18:00:00+08:00",
            "is_synthetic": True,
            **({"horizon_id": horizon} if horizon is not None else {}),
        },
        "rank_ic": {
            "daily": [],
            "summary": {
                "ic": summary,
                "rank_ic": summary,
                "label_observations": 40,
                "mean_high_minus_low": 0.0125,
            },
            "groups": [{"group": 1, "mean_return": -0.01, "dates": 2, "observations": 12}],
        },
        "rows": [],
    }


@pytest.mark.parametrize(("horizon", "label"), [("d1", "1 个交易日"), (None, "未记录")])
def test_rolling_report_download_uses_saved_diagnostics(tmp_path, horizon, label):
    data = rolling_report(horizon=horizon)
    store = ResultStore(tmp_path)
    store.publish("evaluations", "rolling-eval-test", data)
    client = TestClient(make_app(tmp_path))
    url = "/api/v1/evaluations/rolling-eval-test"
    report = client.get(url + "/report")
    assert report.status_code == 200
    assert report.headers["content-disposition"] == 'attachment; filename="rolling-eval-test.md"'
    assert "# 滚动留出评估报告" in report.text
    assert f"预测期：{label}" in report.text
    assert "| Rank IC | 0.1250 | 0.4000 | 2 |" in report.text
    assert "| 第 1 组 | -1.00% | 2 | 12 |" in report.text
    assert "有效股票日：40" in report.text
    assert client.get(url + "/download").json() == client.get(url).json()
    assert store.get("evaluations", "rolling-eval-test") == data


def test_malformed_rolling_markdown_keeps_raw_json_accessible(tmp_path):
    data = rolling_report()
    del data["rank_ic"]["summary"]
    ResultStore(tmp_path).publish("evaluations", "rolling-eval-test", data)
    client = TestClient(make_app(tmp_path))
    url = "/api/v1/evaluations/rolling-eval-test"
    report = client.get(url + "/report")
    assert report.status_code == 409
    assert "查看原始 JSON" in report.json()["detail"]
    assert client.get(url + "/download").json()["rank_ic"] == data["rank_ic"]


def test_each_rolling_download_uses_the_requested_saved_run(tmp_path):
    store = ResultStore(tmp_path)
    client = TestClient(make_app(tmp_path))
    records = {
        "rolling-eval-one": rolling_report(identifier="rolling-eval-one", mean=0.32),
        "rolling-eval-two": rolling_report(identifier="rolling-eval-two", mean=-0.19, horizon="d5"),
    }
    for run_id, record in records.items():
        store.publish("evaluations", run_id, record)
    for run_id, record in records.items():
        path = f"/api/v1/evaluations/{run_id}"
        expected = record["rank_ic"]["summary"]["rank_ic"]["mean"]
        report = client.get(path + "/report")
        raw = client.get(path + "/download")
        assert report.status_code == raw.status_code == 200
        assert report.headers["content-disposition"] == f'attachment; filename="{run_id}.md"'
        assert f"| Rank IC | {expected:.4f} |" in report.text
        assert raw.json()["metadata"]["id"] == run_id
        assert raw.json()["rank_ic"]["summary"]["rank_ic"]["mean"] == expected
