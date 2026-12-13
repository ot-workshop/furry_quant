import copy
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from test_dynamic_experiments import pool

from finance_quant.application import experiment_tasks, market_requests, warehouse_comparison
from finance_quant.checksums import sha256_bytes
from finance_quant.persistence.warehouse_projection import publish_market_projection
from support.fakes import make_app, make_service, run_claimed

URL = "/api/v1/research/experiments"


def assert_no_heavy_input(monkeypatch):
    read_parquet = pd.read_parquet

    def references_only(path, *args, **kwargs):
        assert "assets" not in Path(path).parts, "an asset body was read before the reference validation"
        return read_parquet(path, *args, **kwargs)

    def unexpected(*args, **kwargs):
        pytest.fail("reference rejection crossed the preparation or publication boundary")

    monkeypatch.setattr(pd, "read_parquet", references_only)
    monkeypatch.setattr(experiment_tasks, "prepare_warehouse", unexpected)
    monkeypatch.setattr(experiment_tasks, "run_experiment", unexpected)


@pytest.mark.parametrize("legacy", [False, True], ids=["pending", "legacy-complete-payload"])
def test_worker_rejection_leaves_queued_payload_and_replays_same_key(tmp_path, monkeypatch, legacy):
    data, root, document = pool(tmp_path, "market_warehouse")
    runs = tmp_path / "runs"
    service = make_service(runs, data)
    client = TestClient(make_app(runs, data, service=service), base_url="http://127.0.0.1")
    key = {"Idempotency-Key": "bad-calendar"}
    if legacy:
        _, pins = experiment_tasks.validate_experiment_request(document, data, runs)
        queued = service.store.create_experiment(document, pins, key["Idempotency-Key"], total=6)
    else:
        response = client.post(URL, json=document, headers=key)
        assert response.status_code == 202, response.text
        queued = response.json()
    identifier = queued["id"]
    original = service.store.get(identifier, private=True)["execution"]
    before = {path.relative_to(tmp_path) for root in (data, runs / "experiments") for path in root.rglob("*")}
    (root / "reference/calendar.parquet").write_bytes(b"corrupt calendar")
    assert_no_heavy_input(monkeypatch)
    assert service.store.claim() == identifier
    task = run_claimed(service, identifier)
    assert task["status"] == "failed" and task["result"] is None
    assert task["error_details"]["stage"] == "prepare"
    expected = "方案比较缺少准备状态，请重新提交" if legacy else "calendar.parquet 已变化"
    assert expected in task["error"]
    assert service.store.get(identifier, private=True)["execution"] == original
    after = {path.relative_to(tmp_path) for root in (data, runs / "experiments") for path in root.rglob("*")}
    assert after == before
    assert client.post(URL, json=document, headers=key).json()["id"] == identifier
    changed = {**document, "name": "另一请求"}
    assert client.post(URL, json=changed, headers=key).status_code == 409
    assert service.store.list()["total"] == 1


def test_pending_warehouse_uses_submitted_id_and_rejects_rewritten_manifest(tmp_path, monkeypatch):
    data, root, document = pool(tmp_path, "market_warehouse")
    service = make_service(tmp_path / "runs", data)
    queued = service.submit_experiment(document, "frozen-warehouse")
    newer = root.parent.with_name("newer")
    shutil.copytree(root.parent, newer)
    replacement = newer / root.name / "manifest.json"
    replacement.write_bytes(replacement.read_bytes() + b"\n")
    assert "market-" + sha256_bytes(replacement.read_bytes())[:20] != document["data"]["warehouse_id"]
    observed = []
    market_option = market_requests.market_option

    def current_only(path, **kwargs):
        observed.append(path)
        return market_option(path, **kwargs)

    monkeypatch.setattr(market_requests, "market_option", current_only)
    _, pins = experiment_tasks.validate_experiment_request(document, data, service.runs_root)
    assert observed == [root.resolve()] and Path(pins["warehouse_dir"]) == root.resolve()
    (root / "manifest.json").write_bytes(replacement.read_bytes())
    assert_no_heavy_input(monkeypatch)
    assert service.store.claim() == queued["id"]
    failed = run_claimed(service, queued["id"])
    assert failed["status"] == "failed" and "版本不存在或已变化" in failed["error"]
    assert service.submit_experiment(copy.deepcopy(document), "frozen-warehouse")["id"] == queued["id"]


def test_projection_freezes_only_selected_assets(tmp_path):
    data, root, document = pool(tmp_path, "market_warehouse")
    raw = (root / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    codes = sorted(manifest["assets"])
    selected = {**document["data"], "codes": codes[:2]}
    plan = experiment_tasks._plan(document)
    projection = warehouse_comparison.check_market_projection(data, selected, plan)

    ignored = root / manifest["assets"][codes[-1]]["file"]
    ignored.unlink()
    same = warehouse_comparison.check_market_projection(
        data, {**selected, "codes": list(reversed(selected["codes"]))}, plan
    )
    assert same.identifier == projection.identifier
    assert ignored.resolve() not in {path for path, _, _ in same.files}
    changed = warehouse_comparison.check_market_projection(data, {**selected, "codes": codes[1:3]}, plan)
    assert changed.identifier != projection.identifier

    selected_file = root / manifest["assets"][codes[0]]["file"]
    selected_file.unlink()
    with pytest.raises(ValueError, match="invalid file path"):
        warehouse_comparison.check_market_projection(data, selected, plan)


def test_projection_publish_is_atomic_and_detects_corrupt_reuse(tmp_path):
    data, root, document = pool(tmp_path, "market_warehouse")
    raw = (root / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    codes = sorted(manifest["assets"])[:2]
    selected = {**document["data"], "codes": codes}
    projection = warehouse_comparison.check_market_projection(data, selected, experiment_tasks._plan(document))
    source, relative, _ = next(item for item in projection.files if item[1].parts[0] == "assets")
    content = source.read_bytes()
    source.write_bytes(b"\0" * len(content))

    def freeze():
        return publish_market_projection(projection, tmp_path)

    with pytest.raises(ValueError, match="所选仓库文件校验失败"):
        freeze()
    directory = tmp_path / "datasets"
    assert not (directory / projection.identifier).exists()
    assert not list(directory.glob("*.staging"))
    source.write_bytes(content)
    abandoned = directory / ("." + projection.identifier + ".staging")
    abandoned.mkdir()
    (abandoned / "partial").write_text("interrupted")
    with ThreadPoolExecutor(max_workers=2) as pool_executor:
        first, second = pool_executor.map(lambda _: freeze(), range(2))
    assert first == second
    assert first["manifest"]["codes"] == codes
    assert first["manifest"]["file_count"] == len(projection.files) + 2
    assert not abandoned.exists()
    frozen = first["path"]
    assert (frozen / "manifest.json").read_bytes() == raw
    assert (frozen / "warehouse-projection.json").read_bytes() == projection.descriptor
    assert {path.relative_to(frozen) for path in frozen.rglob("*") if path.is_file()} == {
        Path("manifest.json"),
        Path("warehouse-projection.json"),
        *(item[1] for item in projection.files),
    }
    (frozen / relative).write_bytes(b"broken")
    with pytest.raises(ValueError, match="已冻结股票池文件校验失败"):
        freeze()
