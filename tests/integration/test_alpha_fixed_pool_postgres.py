"""Run AlphaGPT on the ordinary fixed-pool market contract through the real worker."""

import os

import pytest
from test_postgres_runtime import engine as engine

from support.monthly_weights_fixture import published_fixed_pool
from support.research_postgres import research as research

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")


def test_alpha_uses_the_same_published_fixed_pool_as_new_research(tmp_path, research, monkeypatch):
    client, data, execute = research
    manifest_path, manifest = published_fixed_pool(tmp_path, data)
    original = manifest_path.read_bytes()

    normal = client.get("/api/v1/research/options").json()["snapshots"]
    options = client.get("/api/v1/alpha-lab/options").json()
    [snapshot] = options["snapshots"]
    assert options["defaults"]["periods"] == snapshot["periods"]
    train, validation = snapshot["periods"]["train"], snapshot["periods"]["validation"]
    assert snapshot["start"] < train[0] < train[1] < validation[0] < validation[1] <= snapshot["end"]
    response = client.post(
        "/api/v1/alpha-lab/mutations", json={"fields": ["close"], "seeds": ["rolling_mean(close, 5)"]}
    )
    assert response.status_code == 200 and any(x["operator"] == "replace_window" for x in response.json()["items"])
    assert (
        client.post("/api/v1/alpha-lab/mutations", json={"fields": ["close"], "seeds": ["volume"]}).status_code == 422
    )
    assert snapshot["id"] == normal[0]["id"] == "a-share-history"
    assert snapshot["is_synthetic"] is False
    assert snapshot["end"] == normal[0]["end"]
    assert sorted(snapshot["codes"]) == sorted(stock["code"] for stock in normal[0]["codes"])
    assert manifest_path.read_bytes() == original
    for path in ("/api/v1/formulas/alpha-search", "/api/v1/formulas/alpha-models"):
        assert client.post(path, json={}).status_code == 405
