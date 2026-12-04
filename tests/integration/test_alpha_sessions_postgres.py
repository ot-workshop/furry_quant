"""Alpha-GPT sessions reserve, advance and stop their real PostgreSQL queue tasks."""

import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_postgres_runtime import engine as engine

from finance_quant.application.alpha_sessions import (
    advance_sessions,
    cancel_session,
    create_session,
    get_session,
    request_holdout,
    submit_round,
)
from finance_quant.persistence.alpha_sessions import cancelled_task
from finance_quant.persistence.tasks import PgTaskStore
from finance_quant.task_contracts import TaskConflict

pytestmark = pytest.mark.skipif(
    os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="requires isolated PostgreSQL"
)

SEARCH = {
    "horizon_ids": ["d1"],
    "folds": [
        {"test": ["2024-07-01", "2024-08-01"]},
        {"test": ["2025-07-01", "2025-08-01"]},
    ],
    "budget": {"candidates_per_fold": 2, "seconds_per_fold": 20, "total_seconds": 40},
    "seeds": ["close / lag(close, 5) - 1"],
    "field_names": ["close"],
    "mode": "mutation",
}


def prepare(_, search):
    return {"name": "test alpha search"}, {"mode": "alpha_search", "plan": search}


def make_session(engine, *, autonomous=True, rounds=2, key="session-test", model_calls=0):
    with engine.connect() as connection:
        return create_session(
            connection,
            {
                "intent": "固定池",
                "autonomous": autonomous,
                "budget": {
                    "max_rounds": rounds,
                    "max_proposals": 4 * rounds,
                    "max_model_calls": model_calls,
                    "max_search_seconds": 40 * rounds,
                },
            },
            key,
        )["session_id"]


def submit(engine, store, session_id, body, key):
    with engine.connect() as connection:
        return submit_round(connection, SimpleNamespace(store=store), session_id, body, key, prepare=prepare)


def read(engine, store, session_id):
    with engine.connect() as connection:
        return get_session(connection, store, session_id)


def result(plan, *, sealed):
    winner = "formula-example"
    return {
        "alpha_search": {
            "plan": plan,
            "holdout_state": "sealed" if sealed else "evaluated",
            "selection_sha256": "0" * 64,
            "usage": {"proposals": 1, "model_calls": 0, "search_seconds": 2},
            "horizons": [
                {
                    "horizon_id": "d1",
                    "status": "selected" if sealed else "completed",
                    "folds": [
                        {
                            "fold": 1,
                            "winner": winner,
                            "attempts": [{"formula_id": winner, "expression": plan["seeds"][0]}],
                        }
                    ],
                }
            ],
        }
    }


@pytest.mark.parametrize("mode", ["mutation", "transformer"])
def test_auto_advance_is_atomic_and_keeps_parent_seal(engine, tmp_path, mode):
    store = PgTaskStore(tmp_path, engine=engine)
    identifier = make_session(engine, model_calls=8 if mode == "transformer" else 0)
    plan = {**SEARCH, "mode": mode}
    body = {"search": plan, "retrieval": [{"document": "study-v1"}]}
    with ThreadPoolExecutor(2) as workers:
        futures = [workers.submit(submit, engine, store, identifier, body, "round-first") for _ in range(2)]
        first, replay = [future.result() for future in futures]
    assert first["task_id"] == replay["task_id"]
    assert first["plan"]["selection_only"]
    with pytest.raises(TaskConflict):
        submit(engine, store, identifier, {**body, "feedback": "changed"}, "round-first")
    assert store.claim() == first["task_id"]
    sealed = result(plan, sealed=True)
    store.finish(first["task_id"], "succeeded", result=sealed)
    # A different worker or a restarted supervisor can settle the committed result.
    restored = PgTaskStore(tmp_path, engine=engine)
    with ThreadPoolExecutor(2) as workers:
        futures = [workers.submit(advance_sessions, restored) for _ in range(2)]
        for future in futures:
            future.result()
    session = read(engine, restored, identifier)
    assert len(session["rounds"]) == 2
    parent, child = session["rounds"]
    assert parent["task"]["result"] == sealed and parent["status"] == "selected"
    assert child["parent_round_id"] == parent["round_id"]
    assert child["plan"]["automatic"]
    assert child["plan"]["changes"]["seed_overrides"]["before"] is None
    inherited = child["plan"]["search"]["seed_overrides"]
    assert set(inherited) == {"d1:1"}
    if mode == "transformer":
        assert inherited["d1:1"] == plan["seeds"]
    assert child["plan"]["retrieval"] == body["retrieval"]
    assert not child["plan"]["selection_only"]
    assert set(session["remaining"].values()) == {0}
    assert restored.claim() == child["task_id"]
    restored.finish(child["task_id"], "succeeded", result=result(child["plan"]["search"], sealed=False))
    advance_sessions(restored)
    assert read(engine, restored, identifier)["rounds"][1]["status"] == "completed"
    with pytest.raises(TaskConflict):
        submit(engine, restored, identifier, {"search": SEARCH, "parent_round_id": child["round_id"]}, "round-third")


@pytest.mark.parametrize("claimed", [False, True])
def test_cancel_preserves_terminal_state_and_suppresses_late_holdout(engine, tmp_path, claimed):
    store = PgTaskStore(tmp_path, engine=engine)
    identifier = make_session(engine)
    first = submit(engine, store, identifier, {"search": SEARCH}, "round-first")
    if claimed:
        assert store.claim() == first["task_id"]
    with engine.connect() as connection:
        cancelled = cancel_session(connection, store, identifier)
    assert cancelled["cancelled_at"]
    if claimed:
        with engine.connect() as connection:
            assert cancelled_task(connection, first["task_id"])
        assert store.get(first["task_id"], private=True)["execution"]["stop_requested"] is True
        store.finish(first["task_id"], "succeeded", result=result(SEARCH, sealed=False))
    advance_sessions(store)
    session = read(engine, store, identifier)
    assert len(session["rounds"]) == 1
    assert session["rounds"][0]["status"] == "cancelled"
    assert session["rounds"][0]["task"]["result"] is None


def test_manual_child_can_change_constraints_and_marks_reused_holdout(engine, tmp_path):
    store = PgTaskStore(tmp_path, engine=engine)
    identifier = make_session(engine, autonomous=False)
    root = submit(engine, store, identifier, {"search": SEARCH}, "round-first")
    assert store.claim() == root["task_id"]
    store.finish(root["task_id"], "succeeded", result=result(SEARCH, sealed=False))
    advance_sessions(store)
    updated = {**SEARCH, "seeds": ["volume / rolling_mean(volume, 5)"]}
    child = submit(
        engine,
        store,
        identifier,
        {"search": updated, "parent_round_id": root["round_id"], "feedback": {"candidate_id": "formula-example"}},
        "round-feedback",
    )
    assert child["plan"]["historical_replay"]
    assert child["plan"]["changes"]["seeds"] == {"before": SEARCH["seeds"], "after": updated["seeds"]}
    assert read(engine, store, identifier)["rounds"][0]["plan"]["search"] == SEARCH


def test_auto_rejects_inherited_candidate_outside_logical_fields(engine, tmp_path):
    store = PgTaskStore(tmp_path, engine=engine)
    identifier = make_session(engine)
    plan = {**SEARCH, "field_names": ["adjusted_close"], "seeds": ["adjusted_close / lag(adjusted_close, 5) - 1"]}
    root = submit(engine, store, identifier, {"search": plan}, "round-first")
    assert store.claim() == root["task_id"]
    parent_evidence = result(plan, sealed=True)
    chosen = parent_evidence["alpha_search"]["horizons"][0]["folds"][0]["attempts"][0]
    chosen["expression"] = "close / lag(close, 5) - 1"
    store.finish(root["task_id"], "succeeded", result=parent_evidence)
    advance_sessions(store)
    parent, child = read(engine, store, identifier)["rounds"]
    assert parent["task"]["result"] == parent_evidence
    assert child["plan"]["search"]["field_names"] == ["adjusted_close"]
    assert child["plan"]["search"]["seeds"] == plan["seeds"]
    assert "seed_overrides" not in child["plan"]["search"]
    assert child["plan"]["feedback"]["excluded_candidates"] == [
        {"horizon_id": "d1", "fold": 1, "formula_id": "formula-example", "reason": "inherited_expression_outside_scope"}
    ]


def test_manual_feedback_seals_both_rounds_and_evaluates_the_frozen_child(engine, tmp_path):
    store = PgTaskStore(tmp_path, engine=engine)
    identifier = make_session(engine, autonomous=False, rounds=3)
    body = {"search": SEARCH, "holdout_policy": "seal"}
    root = submit(engine, store, identifier, body, "manual-parent")
    with engine.connect() as connection, pytest.raises(TaskConflict):
        request_holdout(connection, store, identifier, root["round_id"], {}, "holdout-child")
    assert store.claim() == root["task_id"]
    parent_result = result(SEARCH, sealed=True)
    store.finish(root["task_id"], "succeeded", result=parent_result)
    advance_sessions(store)
    assert store.claim() is None
    parent = read(engine, store, identifier)["rounds"][0]
    assert parent["status"] == "awaiting_feedback" and parent["holdout_task"] is None

    child_plan = {**SEARCH, "seeds": ["rolling_mean(close, 3)"]}
    child = submit(
        engine, store, identifier, {**body, "search": child_plan, "parent_round_id": root["round_id"]}, "manual-child"
    )
    assert not child["plan"]["historical_replay"]
    assert store.claim() == child["task_id"]
    child_result = result(child_plan, sealed=True)
    store.finish(child["task_id"], "succeeded", result=child_result)
    advance_sessions(store)
    assert store.claim() is None
    remaining = read(engine, store, identifier)["remaining"]

    with engine.connect() as connection:
        queued = request_holdout(connection, store, identifier, child["round_id"], {}, "holdout-child")
        replay = request_holdout(connection, store, identifier, child["round_id"], {}, "holdout-child")
        assert queued["holdout_task"]["id"] == replay["holdout_task"]["id"]
        with pytest.raises(TaskConflict):
            request_holdout(connection, store, identifier, root["round_id"], {}, "holdout-child")

    holdout = queued["holdout_task"]["id"]
    binding = store.get(holdout, private=True)["execution"]
    assert binding["attempt_id"] == child["task_id"] and binding["plan"] == child_plan
    assert binding["holdout_only"] and not binding["selection_only"]
    assert binding["expected_selection_sha256"] == child_result["alpha_search"]["selection_sha256"]
    assert store.claim() == holdout
    evaluated = result(child_plan, sealed=False)
    store.finish(holdout, "succeeded", result=evaluated)
    advance_sessions(store)
    current = read(engine, store, identifier)
    assert current["remaining"] == remaining
    assert current["rounds"][0]["task"]["result"] == parent_result
    assert current["rounds"][1]["task"]["result"] == child_result
    assert current["rounds"][1]["holdout_task"]["result"] == evaluated
    assert current["rounds"][1]["status"] == "completed"
    assert store.claim() is None

    later = submit(engine, store, identifier, {**body, "parent_round_id": child["round_id"]}, "manual-revisit")
    assert later["plan"]["historical_replay"]
