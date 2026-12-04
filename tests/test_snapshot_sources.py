from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from finance_quant.application.research_requests import lookup_snapshot_meta
from finance_quant.checksums import sha256_bytes, sha256_text
from finance_quant.data.providers.tushare import DEFAULT_HTTP_URL
from finance_quant.data.snapshot_sources import (
    is_synthetic_snapshot,
    snapshot_benchmark_name,
    snapshot_source_label,
    warehouse_source_metadata,
)
from finance_quant.research.experiments import VALUATION_SOURCE_LIMITATION
from finance_quant.storage import ResultStore
from support.fakes import make_app, make_service


@pytest.mark.parametrize(
    ("manifest", "label", "synthetic"),
    [
        ({"source": "synthetic-mixed-research"}, "合成行情（四股混选）", True),
        ({"source": "synthetic_gbm"}, "合成行情（几何布朗运动）", True),
        ({"source": "synthetic-market-and-company-financials"}, "合成行情（财务联调样例）", True),
        ({"source": "synthetic_template_search_v1"}, "合成行情", True),
        ({"source": "synthetic_monthly_weights"}, "合成行情", True),
        ({"source": "official_tushare_shared"}, "官方共享行情", False),
        ({"source": "tushare_baostock"}, "联合数据", False),
        ({"source": "third_party_tushare_compatible"}, "Tushare 兼容数据", False),
        ({"source": "third_party_tushare_compatible", "is_synthetic": True}, "合成行情", True),
        ({"source": "synthetic-unregistered", "is_synthetic": "true"}, "来源未标注", False),
        ({"source": None, "is_synthetic": 1}, "来源未标注", False),
        ({}, "来源未标注", False),
    ],
)
def test_label_uses_only_explicit_market_source(manifest, label, synthetic):
    assert snapshot_source_label(manifest) == label
    assert is_synthetic_snapshot(manifest) is synthetic


def test_legacy_options_stay_selectable_without_assigning_vendor(workspace):
    data, runs, request = workspace
    relative, _, _ = lookup_snapshot_meta(data, request["data"]["snapshot_id"])
    manifest_path = data / relative / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest.pop("source", None)
    manifest.pop("is_synthetic", None)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    digest = sha256_bytes(manifest_path.read_bytes())
    service = make_service(runs, data)
    with TestClient(make_app(runs, service=service), base_url="http://127.0.0.1") as client:
        reply = client.get("/api/v1/research/options")
        assert reply.status_code == 200
        (option,) = reply.json()["snapshots"]
        assert option["label"].startswith("来源未标注 · ")
        assert option["source"] == "unknown" and option["id"] == request["data"]["snapshot_id"]
        reply = client.post("/api/v1/research/tasks", json=request, headers={"Idempotency-Key": "legacy-market"})
        assert reply.status_code == 202, reply.text
    assert sha256_bytes(manifest_path.read_bytes()) == digest


def test_benchmark_source_maps_same_code_without_mixing_origins():
    assert snapshot_benchmark_name({"is_synthetic": True}, "000300.SH") == "合成基准（000300.SH）"
    assert snapshot_benchmark_name({"source": "official_tushare_shared"}, "000300.SH") == "沪深300价格指数（000300.SH）"
    assert snapshot_benchmark_name({}, "000300.SH") == "基准（000300.SH，来源未标注）"


@pytest.mark.parametrize(
    ("provenance", "source", "label", "synthetic"),
    [
        ({"provider_id": sha256_text(DEFAULT_HTTP_URL)}, "official_tushare_market_warehouse", "Tushare 行情", False),
        ({"is_synthetic": True}, "synthetic_market_warehouse", "合成行情", True),
        ({"source": "official_tushare_market_warehouse"}, "unknown", "来源未标注", False),
        ({"provider_id": "unverified"}, "unknown", "来源未标注", False),
        ({}, "unknown", "来源未标注", False),
    ],
)
def test_warehouse_requires_provenance_before_naming_the_provider(provenance, source, label, synthetic):
    manifest = {"schema_version": "historical-market-warehouse-v1", **provenance}
    assert warehouse_source_metadata(manifest) == {"source": source, "source_label": label, "is_synthetic": synthetic}


def test_legacy_split_readback_projects_supplier_limitations_without_editing_the_archive(workspace):
    data, runs, _ = workspace
    store = ResultStore(runs)
    identifier = "split-legacy-source"
    original = {
        "metadata": {
            "id": identifier,
            "validation_kind": "retrospective_split",
            "data_version": "market-" + "a" * 20,
            "is_synthetic": False,
        },
        "limitations": ["保留这条限制。", VALUATION_SOURCE_LIMITATION],
    }
    artifact = store.publish("experiments", identifier, original)
    digest = sha256_bytes(artifact.read_bytes())
    with TestClient(make_app(runs, service=make_service(runs, data)), base_url="http://127.0.0.1") as client:
        for suffix in ("", "/download"):
            response = client.get(f"/api/v1/experiments/{identifier}{suffix}")
            assert response.status_code == 200
            result = response.json()
            assert result["metadata"]["source_label"] == "来源未标注"
            assert result["limitations"] == ["保留这条限制。", "估值披露时点未独立核验。"]
    assert sha256_bytes(artifact.read_bytes()) == digest
