import asyncio

import pytest

from finance_quant.application.formula_drafts import FormulaDraftInference
from support.formula_inference import ModelReply, inference_server

PHRASES = [
    ("两日复权收益率越高越优先。", ("未来行情", "未知行情字段", "日频表达式语法"), "请明确回看几个交易日。"),
    (
        "Prefer stocks with a higher two-day adjusted return.",
        ("future prices", "unsupported field", "unsupported syntax"),
        "How many trading sessions?",
    ),
    (
        "直近2営業日の調整済みリターンが高い銘柄を優先する。",
        ("将来の相場", "未対応の項目", "日次の構文"),
        "何取引日を参照しますか。",
    ),
]


@pytest.mark.parametrize(("phrase", "hints", "question"), PHRASES)
def test_clarifications_follow_the_input_language(phrase, hints, question):
    for expression, hint in zip(("lag(close, -1)", "unknown_price", "rank(close)"), hints, strict=True):
        with inference_server({phrase: ModelReply.draft(expression)}) as (model, received):
            result = asyncio.run(model.generate(phrase))
        assert result["kind"] == "clarification"
        assert set(result) == {"kind", "question"} and hint in result["question"]
        prompt = received[0]["body"]["messages"][0]["content"]
        assert "user's input language" in prompt
    with inference_server({phrase: ModelReply.clarify(question)}) as (model, received):
        assert asyncio.run(model.generate(phrase)) == {"kind": "clarification", "question": question}
    assert len(received) == 1


@pytest.mark.parametrize(
    ("phrase", "hint"),
    [
        ("请给多只股票按两日收益率排名。", "逐股计算"),
        ("Rank all stocks by their two-day adjusted return.", "each stock separately"),
        ("直近2日間の収益率で複数の銘柄を順位付けしてください。", "銘柄ごとの日次スコア"),
    ],
)
def test_explicit_cross_sectional_ranking_is_clarified_instead_of_generating_a_draft(phrase, hint):
    model = FormulaDraftInference("http://127.0.0.1:1", "unused")
    result = asyncio.run(model.generate(phrase))
    assert result["kind"] == "clarification" and hint in result["question"]


@pytest.mark.parametrize(
    "phrase",
    [
        "Do not rank stocks by returns. For each stock calculate adjusted close divided by its value two sessions ago minus one. Higher is better.",
        "请给每只股票算两日收益率，不做跨股票排名。值越高越优先。",
        "複数の銘柄を順位付けしないでください。各銘柄の2日リターンを計算し、高い値を優先します。",
    ],
)
def test_explicitly_negated_ranking_keeps_a_valid_per_stock_draft(phrase):
    expression = "adjusted_close / lag(adjusted_close, 2) - 1"
    with inference_server({phrase: ModelReply.draft(expression)}) as (model, received):
        result = asyncio.run(model.generate(phrase))
    assert result["kind"] == "draft" and result["expression"] == expression and len(received) == 1


@pytest.mark.parametrize(
    ("phrase", "wrong", "hint"),
    [
        (PHRASES[0][0], "How many days?", "每只股票"),
        (PHRASES[1][0], "请确认窗口是多少天？", "lookback in trading sessions"),
        (PHRASES[2][0], "How many days?", "参照する取引日数"),
    ],
)
def test_wrong_language_model_clarification_uses_local_question(phrase, wrong, hint):
    with inference_server({phrase: ModelReply.clarify(wrong)}) as (model, received):
        result = asyncio.run(model.generate(phrase))
    assert result["kind"] == "clarification" and hint in result["question"] and len(received) == 1
