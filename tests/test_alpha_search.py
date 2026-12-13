"""Grammar, mutation and reward parity for the training engine."""

import numpy as np
import pandas as pd
import pytest

from finance_quant.alpha_lab.data import version_for
from finance_quant.alpha_lab.mutations import mutate_seeds
from finance_quant.research.alpha_batch_rewards import BatchRewards
from finance_quant.research.alpha_formula_grammar import MAX_TOKENS, FormulaGrammar
from finance_quant.research.manual_formula import ExpressionVersion
from finance_quant.research.rolling_maturity import causal_scores, diagnostics, with_scores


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


def test_mutation_preserves_parent_and_excludes_duplicates():
    seeds = ["rolling_mean(close, 5)", "rolling_mean(close, 10)"]
    result = mutate_seeds(seeds, ["close"])
    ids = [version_for(x["expression"], ["close"]).id for x in result]
    assert len(set(ids)) == len(ids)
    assert not set(ids).intersection(version_for(seed, ["close"]).id for seed in seeds)
    assert result[0]["expression"] == ["rolling_mean", ["field", "close"], 20]
    assert {x["operator"] for x in result} == {
        "replace_window",
        "replace_operator",
        "negate",
        "combine",
        "smooth_parent",
    }
    with pytest.raises(ValueError, match="词表"):
        mutate_seeds(seeds, ["low"])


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
    version = version_for(formula, set(fields))
    scores = causal_scores(market, sessions, codes, sessions[-1], version)
    expected = diagnostics(with_scores(labels, {version.id: scores}), version.id, min_std=0)["summary"]["rank_ic"][
        "mean"
    ]
    seeds = (version_for(seed, set(fields)).expression,) if seed else ()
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
    price = version_for("close", {"close"}).expression
    inverse = version_for("-close", {"close"}).expression
    constant = version_for("close - close", {"close"}).expression

    assert batch.reward(price) == pytest.approx(expected)
    assert batch.reward(inverse) == pytest.approx(-expected)
    assert reversed_batch.reward(price) == pytest.approx(-expected)
    assert batch.reward(constant) is None
