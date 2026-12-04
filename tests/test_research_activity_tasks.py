from datetime import datetime, timedelta, timezone
from itertools import count

from fastapi.testclient import TestClient

from support import fakes
from support.fakes import MemoryTaskStore, make_app, make_service


def test_research_activity_filters_before_selecting_recent_tasks(tmp_path, monkeypatch):
    origin = datetime(2026, 1, 1, tzinfo=timezone.utc)
    ticks = count()
    monkeypatch.setattr(fakes, "_now", lambda: (origin + timedelta(microseconds=next(ticks))).isoformat())
    store = MemoryTaskStore()
    regular = store.create({"name": "Older research"}, {}, "older-research")
    assert store.claim() == regular["id"]
    store.finish(regular["id"], "succeeded", result={"ok": True})

    for index in range(105):
        request = {"name": f"Trial {index}", "formula_action": "formula_preview"}
        if index % 2:
            request["parameters"] = {"search_task_id": "search"}
        trial = store.create(request, {}, f"trial-{index:03}")
        assert store.claim() == trial["id"]
        if index < 104:
            store.finish(trial["id"], "failed" if index % 3 == 0 else "succeeded")
    assert len(store.list()["items"]) == 100
    assert all(item["id"] != regular["id"] for item in store.list()["items"])

    service = make_service(tmp_path / "runs", tmp_path / "data", store=store)
    with TestClient(make_app(service.runs_root, service=service)) as client:
        response = client.get("/api/v1/research/tasks")
        assert response.json() == {"items": [store.get(regular["id"])], "total": 1}
        assert (
            client.get(f"/api/v1/research/tasks/{trial['id']}").json()["request"]["formula_action"] == "formula_preview"
        )
