"""Alpha-GPT admission, candidate budget and partial horizon outcomes."""

from contextlib import nullcontext
from time import monotonic
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from finance_quant.application import alpha_search as search
from finance_quant.application.alpha_models import selected_seed_overrides
from finance_quant.application.alpha_search_model import transformer_binding, transformer_proposer
from finance_quant.configuration import BacktestConfig
from finance_quant.research.alpha_batch_rewards import BatchRewards
from finance_quant.research.alpha_formula_grammar import MAX_TOKENS, FormulaGrammar
from finance_quant.research.manual_formula import ExpressionVersion


def test_transformer_tokens_select_fields_and_combine_operators():
    grammar = FormulaGrammar(["close", "ttm_net_profit", "total_mv"])
    vocab = grammar.vocabulary
    tokens = [
        vocab.index(("div", 2, None)),
        vocab.index(("rolling_mean", 1, 5)),
        vocab.index(("field", 0, "ttm_net_profit")),
        vocab.index(("field", 0, "total_mv")),
    ]
    text = grammar.decode(tokens)
    assert text == "(rolling_mean(ttm_net_profit, 5) / total_mv)"
    version = ExpressionVersion.from_input({"operator": "expression", "expression": text})
    assert version.expression.logical_fields == {"ttm_net_profit", "total_mv"}


def test_transformer_masks_incomplete_or_invalid_token_streams():
    grammar = FormulaGrammar(["close"])
    field = grammar.vocabulary.index(("field", 0, "close"))
    neg = grammar.vocabulary.index(("neg", 1, None))
    divide = grammar.vocabulary.index(("div", 2, None))
    assert grammar.allowed(MAX_TOKENS - 1, 1) == [field]
    for tokens in ([field, neg], [divide, field], [neg, field, field], [neg, len(grammar.vocabulary)], [neg, True]):
        with pytest.raises(ValueError):
            grammar.decode(tokens)


def test_imported_training_candidates_are_deduped_and_bound_to_the_source_scope():
    receipt = {
        "segments": {
            "d1:1": {"cutoff": "2023-03-03T18:00:00+08:00", "candidates": ["close", "-close"]},
            "d1:2": {"cutoff": "2023-07-07T18:00:00+08:00", "candidates": ["rolling_mean(close, 5)"]},
        }
    }
    plan = {
        "horizon_ids": ["d1"],
        "folds": [{"validation": ["2023-03-06"]}, {"validation": ["2023-07-10"]}],
        "field_names": ["close"],
        "seeds": [["field", "close"]],
        "budget": {"candidates_per_fold": 4},
    }
    selected = {"d1:1": [0, 1], "d1:2": [0]}
    assert selected_seed_overrides(receipt, selected, plan) == {
        "d1:1": ["close", "-close"],
        "d1:2": ["rolling_mean(close, 5)", ["field", "close"]],
    }
    with pytest.raises(ValueError, match="持有周期"):
        selected_seed_overrides(receipt, {"d5:1": [0]}, plan)
    with pytest.raises(ValueError, match="编号"):
        selected_seed_overrides(receipt, {"d1:1": [True]}, plan)
    early = {**plan, "folds": [{}, {"validation": ["2023-07-07"]}]}
    with pytest.raises(ValueError, match="早于"):
        selected_seed_overrides(receipt, {"d1:2": [0]}, early)


def test_mutation_edits_the_same_structured_parent_and_skips_duplicate():
    plan = {"mode": "mutation", "field_names": ["close"], "seeds": []}
    parent = ["rolling_mean", ["field", "close"], 5]
    parent_id = search._version(parent, {"close"}).id
    old = ["rolling_mean", ["field", "close"], 10]
    attempts = [
        {"slot": 1, "status": "evaluated", "reward": 0.5, "expression": parent, "formula_id": parent_id},
        {"status": "rejected", "formula_id": search._version(old, {"close"}).id},
    ]
    proposal = search._builtin_proposal(plan, [parent, old, "close"], 4, attempts)
    assert proposal == {
        "expression": ["rolling_mean", ["field", "close"], 20],
        "parent_id": parent_id,
        "operator": "replace_window",
    }


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_transformer_checkpoint_restores_sampling_and_optimizer(device):
    model = transformer_binding(device)
    if model is None:
        pytest.skip(f"pinned {device} PyTorch interpreter is unavailable")
    plan = {"model": model, "horizon_ids": ["d1"], "field_names": ["close", "volume"]}
    deadline = monotonic() + 45
    rewards = [0.125 * index for index in range(8)]
    with transformer_proposer(plan, "d1", 1, deadline) as proposer:
        proposer.propose_batch(8, deadline=deadline)
        proposer.observe_batch(rewards, deadline=deadline)
        checkpoint = proposer.checkpoint(deadline=deadline)
        first_state = proposer.state(deadline=deadline)
        next_batch = proposer.propose_batch(8, deadline=deadline)
        proposer.observe_batch(rewards, deadline=deadline)
        next_state = proposer.state(deadline=deadline)
    with transformer_proposer(plan, "d1", 1, deadline) as loaded:
        assert loaded.restore(checkpoint, deadline=deadline) == first_state
        assert loaded.propose_batch(8, deadline=deadline) == next_batch
        assert loaded.observe_batch(rewards, deadline=deadline)["updates"] == 2
        assert loaded.state(deadline=deadline) == next_state


def test_transformer_can_use_an_existing_formula_as_one_token():
    seed = ["rolling_sum", ["field", "close"], 5]
    grammar = FormulaGrammar(["close", "total_mv"], [seed])
    division = grammar.vocabulary.index(("div", 2, None))
    market_cap = grammar.vocabulary.index(("field", 0, "total_mv"))
    tokens = [division, grammar.seed_offset, market_cap]
    assert grammar.used_seeds(tokens) == {0}
    assert grammar.decode(tokens) == ["div", seed, ["field", "total_mv"]]
    with pytest.raises(ValueError):
        grammar.decode([grammar.seed_offset])


def test_cpu_transformer_applies_feedback_before_the_next_proposal():
    if transformer_binding() is None:
        pytest.skip("pinned CPU PyTorch interpreter is unavailable")
    plan = {"horizon_ids": ["d1"], "field_names": ["close", "ttm_net_profit", "total_mv"]}
    deadline = monotonic() + 30
    with transformer_proposer(plan, "d1", 1, deadline) as proposer:
        first = proposer.propose(1, [], deadline=deadline)["model_evidence"]
        update = proposer.observe(0.25, deadline=deadline)
        second = proposer.propose(2, [], deadline=deadline)["model_evidence"]
        penalty = proposer.observe(None, deadline=deadline)
        # The negative penalty must not alter the estimate of the normal reward baseline.
        third = proposer.propose(3, [], deadline=deadline)["model_evidence"]
        no_signal = proposer.observe(0.05, deadline=deadline)
    assert first["updates_before"] == 0
    assert first["initial_weights_sha256"] == first["weights_sha256"]
    assert update["baseline"] == 0 and update["advantage"] == 0.25
    assert second["updates_before"] == update["updates"] == 1
    assert second["weights_sha256"] == update["weights_sha256"] != first["weights_sha256"]
    assert penalty["advantage"] == -1 and penalty["reward"] is None
    assert third["updates_before"] == penalty["updates"] == 2
    assert third["weights_sha256"] == penalty["weights_sha256"]
    assert no_signal["baseline"] == 0.05 and no_signal["advantage"] == 0
    assert no_signal["updates"] == 2 and no_signal["weights_sha256"] == third["weights_sha256"]


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_batched_transformer_updates_on_selected_device(device):
    model = transformer_binding(device)
    if model is None:
        pytest.skip(f"{device} Transformer runtime is unavailable")
    plan = {
        "horizon_ids": ["d1"],
        "field_names": ["close", "ttm_net_profit", "total_mv"],
        "model": model,
        "training": {"batch_size": 16, "updates_per_fold": 1},
        "seeds": ["rolling_sum(close, 5)", "ttm_net_profit / total_mv"],
    }
    deadline = monotonic() + 40
    with transformer_proposer(plan, "d1", 1, deadline) as proposer:
        initial = proposer.runtime["initial_weights_sha256"]
        assert proposer.condition_on_seeds([0.75, -0.25], deadline=deadline) == [1.5, -0.5]
        samples = proposer.propose_batch(16, deadline=deadline)
        assert len(samples) == 16
        assert any(proposer.grammar.used_seeds(tokens) for tokens in samples)
        for tokens in samples:
            search._version(proposer.grammar.decode(tokens), set(plan["field_names"]))
        updated = proposer.observe_batch([index / 16 for index in range(16)], deadline=deadline)
        state = proposer.state(deadline=deadline)
    assert state["updates"] == updated["updates"] == 1
    assert state["weights_sha256"] != initial
    assert updated["parameter_device"].split(":")[0] == updated["gradient_device"].split(":")[0] == device
    assert (updated["peak_cuda_bytes"] > 0) == (device == "cuda")


@pytest.mark.parametrize(
    ("formula", "seed"),
    [
        ("close", None),
        ("lag(close, 2)", None),
        ("rolling_std(close / total_mv, 3)", None),
        ("lag(rolling_std(close / total_mv, 3), 2)", None),
        ("close - close", None),
        ("lag(rolling_sum(close / total_mv, 3) - 1, 2)", "rolling_sum(close / total_mv, 3) - 1"),
    ],
)
def test_batch_reward_matches_reference_ranking(formula, seed):
    sessions = pd.bdate_range("2024-01-02", periods=14)
    codes = [f"SH60080{index}" for index in range(6)]
    market = pd.MultiIndex.from_product([codes, sessions], names=["instrument", "date"]).to_frame(index=False)
    rng = np.random.default_rng(17)
    market["close"] = rng.uniform(8, 20, len(market))
    market["total_mv"] = rng.uniform(1e9, 3e9, len(market))
    market["adj_factor"] = 1.0
    market["is_suspended"] = market.index.isin([8, 24])
    market["name"], market["industry"] = "测试", "合成"
    labels = [
        {
            "date": day,
            "instrument": code,
            "entry_date": day,
            "exit_date": day,
            "forward_return": float(ret),
            "label_exclusion": None if index % 11 else "not_available_at_cutoff",
        }
        for index, (day, code, ret) in enumerate(
            zip(market.date.dt.strftime("%Y-%m-%d"), market.instrument, rng.normal(size=len(market)), strict=True)
        )
    ]
    fields = ["close", "total_mv"]
    version = search._version(formula, set(fields))
    scores = search.causal_scores(market, sessions, codes, sessions[-1], version)
    expected = search._summary(search.with_scores(labels, {version.id: scores}), version.id)["rank_ic"]["mean"]
    seeds = (search._version(seed, set(fields)).expression,) if seed else ()
    batch = BatchRewards(market, sessions, codes, sessions[-1], fields, labels, None, min_days=2, seeds=seeds)
    panel = batch.evaluate(version.expression)
    np.testing.assert_array_equal(batch.evaluate_range(version.expression, 3, 10), panel[:, 3:10])
    np.testing.assert_array_equal(batch.evaluate_range(version.expression, 8, 14), panel[:, 8:14])
    actual = batch.reward(version.expression)
    if expected is None:
        assert actual is None
    else:
        assert actual == pytest.approx(expected, abs=1e-12)


def test_batch_reward_follows_independent_ranks_and_label_direction():
    sessions = pd.bdate_range("2025-06-03", periods=3)
    codes = [f"SH60080{i}" for i in range(5)]
    label_ranks = [2, 5, 1, 3, 4]
    market = pd.DataFrame(
        [
            {"instrument": code, "date": day, "close": float(10 + rank), "is_suspended": False, "adj_factor": 1.0}
            for day in sessions
            for rank, code in enumerate(codes, start=1)
        ]
    )
    labels = [
        {"instrument": code, "date": day.strftime("%Y-%m-%d"), "forward_return": rank / 100, "label_exclusion": None}
        for day in sessions
        for code, rank in zip(codes, label_ranks, strict=True)
    ]
    squared_differences = sum((i - rank) ** 2 for i, rank in enumerate(label_ranks, start=1))
    expected = 1 - 6 * squared_differences / (len(codes) * (len(codes) ** 2 - 1))
    assert expected != 0
    batch = BatchRewards(market, sessions, codes, sessions[-1], ["close"], labels, None, min_days=2)
    reversed_labels = [{**row, "forward_return": -row["forward_return"]} for row in labels]
    reversed_batch = BatchRewards(market, sessions, codes, sessions[-1], ["close"], reversed_labels, None, min_days=2)
    price = search._version("close", {"close"}).expression
    inverse = search._version("-close", {"close"}).expression
    constant = search._version("close - close", {"close"}).expression

    assert batch.reward(price) == pytest.approx(expected)
    assert batch.reward(inverse) == pytest.approx(-expected)
    assert reversed_batch.reward(price) == pytest.approx(-expected)
    assert batch.reward(constant) is None


def test_seed_admission_distinguishes_logical_and_physical_fields(monkeypatch):
    sessions = pd.bdate_range("2024-01-02", periods=21)
    market = pd.DataFrame(columns=["close", "adj_factor"])
    calendar = pd.DataFrame({"date": sessions, "is_open": True})
    manifest = {"is_synthetic": True, "universe_type": "fixed_user_selection"}
    monkeypatch.setattr(
        search, "load_configured_snapshot", lambda *_args, **_kwargs: (market, None, calendar, manifest)
    )
    config = SimpleNamespace(financials=None, backtest=BacktestConfig("2024-01-02", "2024-02-02"))
    frozen = SimpleNamespace(binding=lambda: {})
    dates = sessions.strftime("%Y-%m-%d").tolist()
    folds = [
        {
            "train": dates[start : start + 2],
            "validation": dates[start + 3 : start + 5],
            "test": dates[start + 6 : start + 8],
        }
        for start in (0, 10)
    ]
    options = {
        "horizon_ids": ["d1"],
        "mode": "template",
        "folds": folds,
        "observation_cutoffs": [f"{dates[index]}T18:00:00+08:00" for index in (9, 20)],
        "budget": {"candidates_per_fold": 2, "seconds_per_fold": 20, "total_seconds": 40},
        "field_names": ["adjusted_close"],
    }
    good = search.freeze_alpha_search(config, frozen, {}, seeds=["lag(adjusted_close, 1)"], **options)
    assert good["field_names"] == ["adjusted_close"]
    with pytest.raises(ValueError, match="冻结计划"):
        search.freeze_alpha_search(config, frozen, {}, seeds=[["field", "close"]], **options)


@pytest.mark.parametrize("state", ["failed", "not_run", "cancelled", "no_qualified_candidate"])
def test_horizon_keeps_completed_fold_and_incomplete_reason(state):
    incomplete = {"fold": 2, "status": state, "reason": f"reason_{state}"}
    completed = {"fold": 1, "status": "completed", "holdout": {"backtest_id": "actual-run"}}
    summary = search._horizon_result("d1", [completed, incomplete])
    assert summary["status"] == "partially_completed"
    assert summary["reason"] == incomplete["reason"]
    assert summary["folds"] == [completed, incomplete]


def test_net_return_validation_uses_portfolio_score_instead_of_positive_rank_ic(monkeypatch):
    low, high = (search._version(formula, {"close"}) for formula in ("close", "-close"))
    attempts = [
        {"status": "evaluated", "formula_id": version.id, "formula_version": version.as_dict()}
        for version in (low, high)
    ]
    ranks = {low.id: 0.4, high.id: -0.4}
    returns = {low.id: -0.01, high.id: 0.02}
    monkeypatch.setattr(search, "with_scores", lambda _labels, scores: scores)
    monkeypatch.setattr(
        search, "_summary", lambda _rows, identifier: {"rank_ic": {"mean": ranks[identifier], "valid_dates": 3}}
    )
    choice = search._select_on_net_validation(
        [], ranks, attempts, 2, lambda version: returns[version.id], monotonic() + 10, lambda: False
    )
    assert choice["winner"] == high.id
    assert choice["validation_metric"] == "net_return"
    assert [attempt["validation_net_return"] for attempt in attempts] == [-0.01, 0.02]
    assert [attempt["selection_status"] for attempt in attempts] == ["not_selected", "selected"]


def test_policy_reward_standardizes_valid_scores_on_the_same_scale():
    expected = [-1.0, -1 / 3, 1 / 3]
    assert search._policy_rewards([None, -0.04, 0.08]) == pytest.approx(expected)
    assert search._policy_rewards([None, -0.003, 0.002]) == pytest.approx(expected)
    assert search._policy_rewards([None, 0.0, 0.0]) == [-1.0, 0.0, 0.0]


@pytest.fixture
def search_fold(monkeypatch):
    plan = {
        "mode": "template",
        "field_names": ["close"],
        "seeds": ["close"],
        "budget": {"candidates_per_fold": 2},
        "min_valid_days": 2,
    }
    dates = ["2024-01-03", "2024-01-04"]
    fold = {name: {"days": dates} for name in ("train", "validation")}
    stages = {name: {"cutoff": None, "next_start": None, "previous_day": None} for name in fold}
    monkeypatch.setattr(search, "_decision_limits", lambda *_args: stages)
    monkeypatch.setattr(search, "_stage_rows", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(search, "_coverage", lambda _rows: {"valid_signal_days": 2})
    monkeypatch.setattr(search, "with_scores", lambda _labels, scores: list(scores))
    monkeypatch.setattr(search, "row_summary", lambda _rows: {})
    monkeypatch.setattr(
        search, "diagnostics", lambda *_args, **_kwargs: {"daily": [{"date": day, "rank_ic": 0.5} for day in dates]}
    )
    monkeypatch.setattr(search, "_summary", lambda *_args, **_kwargs: {"rank_ic": {"mean": 0.5, "valid_dates": 2}})

    def execute(options=None, *, proposer=None):
        return search._search_fold(
            plan if options is None else {**plan, **options},
            "d1",
            1,
            fold,
            None,
            pd.DatetimeIndex(dates),
            (),
            {},
            None,
            10,
            proposer,
            lambda: False,
        )

    return execute


@pytest.mark.parametrize("mode", ["template", "mutation", "transformer"])
def test_each_search_mode_rejects_proposals_outside_logical_scope(search_fold, monkeypatch, mode):
    proposal = {"expression": "rolling_mean(close, 2)"}
    monkeypatch.setattr(search, "_builtin_proposal", lambda *_args: proposal)
    monkeypatch.setattr(search, "monotonic", lambda: 0)

    def unexpected(*_args, **_kwargs):
        pytest.fail("An unselected logical field reached scoring")

    monkeypatch.setattr(search, "causal_scores", unexpected)
    proposer = SimpleNamespace(propose=lambda *_args, **_kwargs: proposal, observe=lambda *_args, **_kwargs: None)
    result = search_fold(
        {"mode": mode, "field_names": ["adjusted_close"], "seeds": []}, proposer=lambda *_args: nullcontext(proposer)
    )
    assert result["status"] == "no_qualified_candidate"
    assert [row["reason"] for row in result["attempts"]] == ["invalid_candidate", "invalid_candidate"]


def test_validation_failure_does_not_change_the_training_reward_sent_to_transformer(search_fold, monkeypatch):
    events = []
    monkeypatch.setattr(search, "monotonic", lambda: 0)

    def score(*_args, **_kwargs):
        if events:
            events.append("validation")
            raise ValueError("example validation error")
        events.append("training")
        return {("2024-01-03", "SH600000"): 0.5}

    def observe(reward, **_kwargs):
        events.append(reward)
        return {"reward": reward, "updates": 1}

    monkeypatch.setattr(search, "causal_scores", score)
    proposer = SimpleNamespace(
        propose=lambda *_args, **_kwargs: {"expression": "-close", "model_evidence": {"tokens": [1, 21]}},
        observe=observe,
    )
    result = search_fold(
        {"mode": "transformer", "seeds": [], "budget": {"candidates_per_fold": 1}},
        proposer=lambda *_args: nullcontext(proposer),
    )
    assert events == ["training", 0.5, "validation"]
    assert result["attempts"][0]["model_evidence"]["feedback"]["reward"] == 0.5
    assert result["attempts"][0]["reason"] == "invalid_candidate"
    assert result["winner"] is None


def test_timed_out_duplicate_does_not_remove_previously_committed_scores(search_fold, monkeypatch):
    monkeypatch.setattr(search, "_builtin_proposal", lambda *_args: {"expression": "close"})
    values = iter([0, 0, 0, 0, 0, 10])
    monkeypatch.setattr(search, "monotonic", values.__next__)
    monkeypatch.setattr(search, "causal_scores", lambda *_args, **_kwargs: {("2024-01-03", "SH600000"): 0.5})
    result = search_fold()
    first, duplicate = result["attempts"]
    assert result["status"] == "selected" and result["reason"] == "budget_exhausted"
    assert first["status"] == "evaluated" and result["winner"] == first["formula_id"]
    assert duplicate["reason"] == "duplicate_formula" and duplicate["formula_id"] == first["formula_id"]
    assert list(result["validation"]) == [first["formula_id"]]


@pytest.fixture
def validation_samples():
    days = pd.bdate_range("2024-01-02", periods=4).strftime("%Y-%m-%d").tolist()
    labels = [
        {
            "date": day,
            "entry_date": day,
            "exit_date": day,
            "instrument": f"SH60000{stock}",
            "forward_return": stock / 100,
            "label_exclusion": None,
        }
        for day in days
        for stock in range(4)
    ]

    def select(candidates):
        scores = {
            identifier: {
                (day, f"SH60000{stock}"): value
                for day in dates
                for stock, value in enumerate(values)
                if value is not None
            }
            for identifier, (dates, values) in candidates.items()
        }
        attempts = [{"formula_id": identifier, "status": "evaluated"} for identifier in scores]
        result = search._select_on_validation(labels, scores, attempts, min_days=2)
        return result, {attempt["formula_id"]: attempt for attempt in attempts}

    return days, select


def test_invalid_candidates_do_not_shrink_the_common_validation_sample(validation_samples):
    days, select = validation_samples
    result, attempts = select(
        {
            "constant": (days, [1, 1, 1, 1]),
            "sparse": (days[:1], [1, 2, 3, 4]),
            "negative": (days, [4, 3, 2, 1]),
            "good": (days, [1, 2, 3, 4]),
            "second": (days[1:], [1, 3, 2, 4]),
        }
    )
    assert result["winner"] == "good"
    assert result["validation_coverage"]["common_rank_ic_days"] == days[1:]
    assert set(result["validation"]) == {"good", "second"}
    assert result["validation"]["good"]["rank_ic"]["valid_dates"] == 3
    assert attempts["good"]["validation_individual"]["rank_ic"]["valid_dates"] == 4
    assert attempts["good"]["can_preview"] and attempts["second"]["can_preview"]
    assert attempts["constant"]["reason"] == attempts["sparse"]["reason"] == "insufficient_validation_coverage"
    assert attempts["negative"]["reason"] == "nonpositive_validation_rank_ic"
    assert all(not attempts[key]["can_preview"] for key in ("constant", "negative", "sparse"))


@pytest.mark.parametrize("scores", [[4, 3, 2, 1], [2, 4, 1, 3]])
def test_zero_or_negative_validation_cannot_win_even_if_it_is_the_only_candidate(validation_samples, scores):
    days, select = validation_samples
    result, attempts = select({"bad": (days, scores)})
    assert result["status"] == "no_qualified_candidate"
    assert result["winner"] is None and result["reason"] == "no_qualified_validation_candidates"
    assert attempts["bad"]["reason"] == "nonpositive_validation_rank_ic"
    assert not attempts["bad"]["can_preview"]


def test_positive_individual_validation_can_turn_negative_on_common_stock_days(validation_samples):
    days, select = validation_samples
    result, attempts = select({"mixed": (days, [3, 1, 2, 4]), "good": (days, [1, 2, 3, None])})
    assert attempts["mixed"]["validation_individual"]["rank_ic"]["mean"] > 0
    assert result["validation"]["mixed"]["rank_ic"]["mean"] < 0
    assert result["winner"] == "good" and not attempts["mixed"]["can_preview"]


def test_disjoint_validation_dates_do_not_produce_a_winner(validation_samples):
    days, select = validation_samples
    result, attempts = select({"first": (days[:2], [1, 2, 3, 4]), "second": (days[2:], [1, 2, 3, 4])})
    assert result["winner"] is None and result["reason"] == "insufficient_common_validation"
    assert all(attempt["reason"] == "insufficient_common_validation" for attempt in attempts.values())


def test_holdout_coverage_recounts_durable_rows_when_summary_is_separate(monkeypatch):
    version = search._version("close", {"close"})
    evaluated = {
        "rank_ic": {"summary": {"rank_ic": {"valid_dates": 2}}},
        "rows": [
            {
                "date": "2024-01-02",
                "entry_date": "2024-01-03",
                "exit_date": "2024-01-04",
                "label_available_at": "2024-01-04T15:00:00+08:00",
                "label_exclusion": None,
                "exclusion": None,
            },
            {
                "date": "2024-01-02",
                "entry_date": "2024-01-03",
                "exit_date": "2024-01-04",
                "label_available_at": "2024-01-04T15:00:00+08:00",
                "label_exclusion": None,
                "exclusion": "missing_candidate_score",
            },
        ],
    }
    store = SimpleNamespace(get=lambda *_args: evaluated)
    monkeypatch.setattr(search, "_test_fold", lambda *_args, **_kwargs: {"evaluation_id": "real-evaluation"})
    result = search._held_out(
        {
            "observation_cutoffs": ["2024-02-01T18:00:00+08:00"],
            "certification": "synthetic",
            "availability_sha256": "0" * 64,
            "portfolio": {},
            "min_valid_days": 2,
        },
        {"test": {"start_index": 0, "end_index": 1}},
        {
            "winner": version.id,
            "reason": None,
            "fold": 1,
            "attempts": [{"formula_id": version.id, "formula_version": version.as_dict()}],
        },
        "d1",
        None,
        None,
        pd.bdate_range("2024-01-02", periods=4),
        (),
        {},
        None,
        store,
        "search-example",
    )
    assert result["status"] == "completed"
    assert result["holdout"]["coverage"]["retained"] == 2
    assert result["holdout"]["coverage"]["scored_stock_days"] == 1


@pytest.mark.parametrize("saved_sha", [None, "different-selection"])
def test_explicit_holdout_cannot_generate_or_change_selection(tmp_path, monkeypatch, saved_sha):
    market = pd.DataFrame({"instrument": ["SH600000"]})
    calendar = pd.DataFrame({"date": pd.bdate_range("2024-01-02", periods=4), "is_open": True})
    frozen = SimpleNamespace(inputs=(market, None, calendar, {}))
    config = SimpleNamespace(financials=None, backtest=None)
    plan = {
        "horizon_ids": ["d1"],
        "mode": "template",
        "folds": [],
        "observation_cutoffs": [],
        "budget": {},
        "field_names": ["close"],
        "seeds": [],
        "min_valid_days": 2,
        "certification": "synthetic",
        "model": None,
    }
    monkeypatch.setattr(search, "freeze_alpha_search", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr(search, "_window_plan", lambda *_args: [])
    monkeypatch.setattr(
        search, "_search_fold", lambda *_args: pytest.fail("Holdout attempted to rerun candidate search")
    )

    def read_record(_run_id, name):
        if name == "trials" or saved_sha is None:
            raise FileNotFoundError(name)
        return {"horizons": [{"horizon_id": "d1", "folds": []}], "usage": {}}

    store = SimpleNamespace(
        root=tmp_path, publish_experiment_record=lambda *_args: None, read_experiment_record=read_record
    )
    with pytest.raises(ValueError, match="封存选优"):
        search.run_alpha_search(
            plan,
            config=config,
            frozen=frozen,
            evidence={},
            store=store,
            attempt_id="confirmed-attempt",
            holdout_only=True,
            expected_selection_sha256="0" * 64,
        )
