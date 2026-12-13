import json
from dataclasses import replace

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from test_managed_data import Provider

from finance_quant.application.evaluation_workflow import evaluate_configured
from finance_quant.configuration import BacktestConfig, DataConfig, ResearchConfig
from finance_quant.research.evaluation import evaluate_factors, forward_open_labels
from finance_quant.research.registry import EvaluationConfig, FactorConfig, FactorSpec
from finance_quant.storage import ResultStore
from support.fakes import make_app
from support.fixed_pool import download_dataset


def example():
    sessions = pd.bdate_range("2025-01-02", periods=12)
    quotes, history = [], []
    for index, instrument in enumerate(["SH600000", "SZ000001", "SH600519", "SH600036", "SZ000858"]):
        for day, date in enumerate(sessions):
            # T+1 entry=20, T+2 exit=22,24,...30: known returns .1 through .5.
            opening = 10 if day == 0 else 20 if day == 1 else (22 + 2 * index) * (1 + 0.01 * (day - 2))
            quotes.append({"instrument": instrument, "date": date, "open": opening, "adj_factor": 1.0})
            history.append(
                {
                    "instrument": instrument,
                    "date": date.strftime("%Y-%m-%d"),
                    "available_at": (date.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=18)).isoformat(),
                    "raw": {"momentum": index + 1.0},
                    "scores": {"momentum": (index + 1) * 20.0},
                    "composite": (index + 1) * 20.0,
                }
            )
    return pd.DataFrame(quotes), {"metadata": {"weights": {"momentum": 1}}, "history": history}, sessions


def evaluate(quotes=None, factors=None, sessions=None, config=None, end=None):
    base_quotes, base_factors, base_sessions = example()
    return evaluate_factors(
        quotes if quotes is not None else base_quotes,
        factors if factors is not None else base_factors,
        sessions if sessions is not None else base_sessions,
        start="2025-01-03",
        end=end or "2025-01-10",
        config=config or EvaluationConfig(horizons=(1, 3)),
    )


def test_known_next_open_labels_native_qlib_ic_and_directional_groups():
    result = evaluate()
    first = result["factors"]["momentum"]["horizons"]["1"]["daily"][0]
    assert first["date"] == "2025-01-02" and first["entry_date"] == "2025-01-03" and first["exit_date"] == "2025-01-06"
    assert first["ic"] == pytest.approx(1) and first["rank_ic"] == pytest.approx(1)
    assert first["group_counts"] == {"1": 2, "2": 1, "3": 2}
    assert first["group_returns"] == pytest.approx({"1": 0.15, "2": 0.3, "3": 0.45})
    assert first["high_minus_low"] == pytest.approx(0.3)
    labels = result["labels"]["1"]["observations"]
    known = sorted(row["forward_return"] for row in labels if row["date"] == "2025-01-02")
    assert known == pytest.approx([0.1, 0.2, 0.3, 0.4, 0.5])
    assert result["methodology"]["ic_engine"] == "qlib.contrib.eva.alpha.calc_ic"
    json.dumps(result, allow_nan=False)


def test_low_volatility_direction_matches_trading_scores():
    quotes, factors, sessions = example()
    factors["metadata"]["weights"] = {"volatility": 1}
    for row in factors["history"]:
        row["raw"] = {"volatility": 6 - row["raw"]["momentum"]}
    result = evaluate(quotes, factors, sessions)
    assert result["factors"]["volatility"]["horizons"]["1"]["daily"][0]["rank_ic"] == pytest.approx(1)


@pytest.mark.parametrize("names", [("momentum", "value", "volatility"), ("volatility", "value", "momentum")])
def test_multiple_factor_directions_keep_their_own_values_when_reordered(names):
    quotes, factors, sessions = example()
    factors["metadata"]["weights"] = dict.fromkeys(names, 1 / len(names))
    for row in factors["history"]:
        opposite = 6 - row["raw"]["momentum"]
        row["raw"].update(value=opposite, volatility=opposite)
    result = evaluate(quotes, factors, sessions)
    for name, expected in {"momentum": 1, "value": -1, "volatility": 1}.items():
        daily = result["factors"][name]["horizons"]["1"]["daily"][0]
        assert daily["date"] == "2025-01-02"
        assert daily["ic"] == pytest.approx(expected)
        assert daily["rank_ic"] == pytest.approx(expected)


def test_labels_do_not_buy_at_signal_close_and_ignore_future_closes():
    quotes, factors, sessions = example()
    quotes["close"] = 1_000_000.0
    result = evaluate(quotes, factors, sessions)
    quotes["close"] = 0.01
    assert evaluate(quotes, factors, sessions) == result


def test_known_ic_summary_excludes_undefined_tail_instead_of_treating_it_as_zero():
    quotes, factors, sessions = example()
    quotes = quotes.loc[quotes.instrument.isin(["SH600000", "SZ000001", "SH600519"])].copy()
    factors["history"] = [row for row in factors["history"] if row["instrument"] in set(quotes.instrument)]
    for index, instrument in enumerate(["SH600000", "SZ000001", "SH600519"]):
        quotes.loc[(quotes.instrument == instrument) & (quotes.date == sessions[3]), "open"] = (22 + index * 2) * (
            1.3 - index * 0.1
        )
    result = evaluate(quotes, factors, sessions, EvaluationConfig(horizons=(1,)), end="2025-01-07")
    summary = result["factors"]["momentum"]["horizons"]["1"]["summary"]
    assert summary["rank_ic"]["valid_dates"] == 2
    assert summary["rank_ic"]["mean"] == pytest.approx(0, abs=1e-12)
    assert summary["rank_ic"]["std"] == pytest.approx(2**0.5)
    assert summary["rank_ic"]["ir"] == pytest.approx(0, abs=1e-12)
    assert summary["rank_ic"]["positive_fraction"] == 0.5


def test_prices_after_evaluation_end_cannot_change_the_report():
    quotes, factors, sessions = example()
    baseline = evaluate(quotes, factors, sessions)
    quotes.loc[quotes.date > "2025-01-10", "open"] *= 3
    assert evaluate(quotes, factors, sessions) == baseline


def test_missing_sessions_are_not_shortened_or_filled_and_splits_preserve_labels():
    quotes, _, sessions = example()
    base = forward_open_labels(quotes, sessions, 1, "2025-01-17")
    missing = quotes.loc[~((quotes.instrument == "SH600000") & (quotes.date == "2025-01-03"))]
    labels = forward_open_labels(missing, sessions, 1, "2025-01-17")
    row = labels.loc[(labels.instrument == "SH600000") & (labels.date == "2025-01-02")].iloc[0]
    assert pd.isna(row.forward_return) and row.exclusion == "missing_entry_or_exit"
    assert row.entry_date == "2025-01-03" and row.exit_date == "2025-01-06"
    split = quotes.copy()
    mask = (split.instrument == "SH600000") & (split.date >= "2025-01-06")
    split.loc[mask, "open"] /= 2
    split.loc[mask, "adj_factor"] *= 2
    pd.testing.assert_frame_equal(forward_open_labels(split, sessions, 1, "2025-01-17"), base)


def test_tail_labels_stay_excluded_and_never_cross_evaluation_end():
    result = evaluate()
    for horizon, report in result["labels"].items():
        assert all(row["exit_date"] <= "2025-01-10" for row in report["observations"])
        assert report["excluded_observations"] == int(horizon) * 5
        assert any(day["exclusions"].get("outside_evaluation_end") for day in report["coverage"])
    assert result["labels"]["1"]["valid_observations"] == 25
    assert result["labels"]["3"]["valid_observations"] == 15
    # No compounding of overlapping h-session labels is offered as a NAV.
    assert "equity" not in result and "nav" not in result


def test_ties_are_not_split_by_ticker_and_undefined_statistics_remain_null():
    quotes, factors, sessions = example()
    for row in factors["history"]:
        row["raw"]["momentum"] = 1
        row["composite"] = 50
    result = evaluate(quotes, factors, sessions)
    values = result["factors"]["momentum"]["horizons"]["1"]
    assert values["summary"]["ic"]["mean"] is None
    assert values["summary"]["rank_ic"]["ir"] is None
    assert values["daily"][0]["ic_exclusion"] == "constant_score"
    assert all(row["group_returns"] == {"1": None, "2": None, "3": None} for row in values["daily"])
    assert all(pair["mean_rank_correlation"] is None for pair in result["correlations"]["pairs"])
    json.dumps(result, allow_nan=False)


def test_partial_ties_share_groups_and_constant_returns_have_no_ic():
    quotes, factors, sessions = example()
    for row in factors["history"]:
        row["raw"]["momentum"] = 1 if row["instrument"] in {"SH600000", "SZ000001", "SH600519"} else 2
    result = evaluate(quotes, factors, sessions)
    first = result["factors"]["momentum"]["horizons"]["1"]["daily"][0]
    assert first["group_counts"] == {"1": 3, "2": 0, "3": 2}
    quotes["open"] = quotes.date.map({day: 10 + step for step, day in enumerate(sessions)})
    constant_returns = evaluate(quotes, factors, sessions)["factors"]["momentum"]["horizons"]["1"]["daily"][0]
    assert constant_returns["ic_exclusion"] == "constant_return" and constant_returns["ic"] is None
    assert constant_returns["high_minus_low"] == pytest.approx(0)


def test_minimum_cross_section_and_missing_signal_days_are_reported():
    quotes, factors, sessions = example()
    factors["history"] = [
        row
        for row in factors["history"]
        if row["instrument"] in {"SH600000", "SZ000001"} and row["date"] != "2025-01-06"
    ]
    result = evaluate(quotes, factors, sessions)
    assert result["factors"]["momentum"]["horizons"]["1"]["daily"][0]["ic_exclusion"] == "insufficient_cross_section"
    missing = [row for row in result["signal_coverage"] if row["signal_date"] == "2025-01-06"][0]
    assert missing["scored_instruments"] == 0 and missing["universe"] == 5


@pytest.mark.parametrize("availability", ["2025-02-01T18:00:00+08:00", "2025-01-02T18:00:00", None])
def test_late_or_unknown_availability_is_rejected(availability):
    quotes, factors, sessions = example()
    factors["history"][0]["available_at"] = availability
    with pytest.raises(ValueError, match="not available"):
        evaluate(quotes, factors, sessions)


def test_input_boundaries():
    quotes, factors, sessions = example()
    for bad_calendar in [sessions[::-1], sessions.append(sessions[-1:]), sessions.tz_localize("UTC")]:
        with pytest.raises(ValueError, match="calendar"):
            evaluate(quotes, factors, bad_calendar)
    with pytest.raises(ValueError, match="unique"):
        evaluate(pd.concat([quotes, quotes.iloc[:1]]), factors, sessions)
    factors["history"][0]["raw"]["momentum"] = float("inf")
    with pytest.raises(ValueError, match="finite"):
        evaluate(quotes, factors, sessions)


@pytest.fixture
def research_config(tmp_path):
    config = ResearchConfig(
        DataConfig(tmp_path / "data", "20241202", "20250228", ("600000.SH", "000001.SZ", "600519.SH")),
        BacktestConfig("2025-01-02", "2025-02-28", topk=1),
        tmp_path / "runs",
    )
    download_dataset(config.data, provider=Provider())
    return config


def test_reproducible_diagnostics_reports_readonly_api_and_configuration_isolation(research_config, monkeypatch):
    def no_execution(*args, **kwargs):
        raise AssertionError("Evaluation must not run the trading engine")

    monkeypatch.setattr("finance_quant.integrations.qlib_runner.run_qlib", no_execution)
    first = evaluate_configured(research_config)
    assert not first["reused"]
    second = evaluate_configured(research_config)
    assert second["reused"] and second["run_id"] == first["run_id"]
    store = ResultStore(research_config.runs_dir)
    document = store.get("evaluations", first["run_id"])
    markdown = store.path("evaluations", first["run_id"]).with_name("report.md").read_text(encoding="utf-8")
    assert document["metadata"]["factor_run_id"] == first["factor_run_id"]
    assert "T+1" in markdown and "不年化" in markdown and "股票池" in markdown
    fees = replace(research_config, backtest=replace(research_config.backtest, initial_cash=200000))
    assert evaluate_configured(fees)["run_id"] == first["run_id"]
    changed = evaluate_configured(replace(research_config, evaluation=EvaluationConfig(horizons=(2,))))
    assert changed["run_id"] != first["run_id"] and changed["factor_run_id"] == first["factor_run_id"]
    selected = evaluate_configured(replace(research_config, factors=FactorConfig((FactorSpec("momentum", 1, 5),))))
    assert selected["run_id"] != first["run_id"] and selected["factor_run_id"] != first["factor_run_id"]
    client = TestClient(make_app(research_config.runs_dir))
    listing = client.get("/api/v1/evaluations").json()
    assert listing["total"] == 3
    assert client.get(f"/api/v1/evaluations/{first['run_id']}").json() == document
    assert client.get(f"/api/v1/evaluations/{first['run_id']}/report").text == markdown
    assert client.get(f"/api/v1/evaluations/{first['run_id']}/download").json() == document
    assert client.get("/api/v1/evaluations/unknown").status_code == 404
    assert client.post("/api/v1/evaluations").status_code == 405
    assert client.get("/api/v1/evaluations/..%5C..%5C.env").status_code == 404
    with pytest.raises(FileExistsError):
        store.publish_report(first["run_id"], "changed")


@pytest.mark.parametrize("size,expected", [(2, 3), (20, 3), (99, 3), (100, 5), (299, 5), (300, 10), (5000, 10)])
def test_auto_group_sizes_and_overrides(size, expected):
    assert EvaluationConfig.automatic().resolve_groups(size).groups == expected
    assert EvaluationConfig(auto_max_groups=20).resolve_groups(5000).groups == 20
    assert EvaluationConfig(auto_max_groups=7).resolve_groups(5000).groups == 7
    manual = EvaluationConfig(groups=25, min_cross_section=25)
    assert EvaluationConfig(**manual.as_dict()).resolve_groups(size) == manual


def large_cross_section(first=100, total=300):
    sessions = pd.bdate_range("2025-01-02", periods=4)
    history, market = [], []
    for i in range(total):
        code = f"SH{600000 + i}"
        for j, day in enumerate(sessions):
            market.append({"date": day, "instrument": code, "open": 100 if j < 2 else 101 + i, "adj_factor": 1})
            if j == 0 and i >= first:
                continue
            history.append(
                {
                    "date": str(day.date()),
                    "instrument": code,
                    "available_at": f"{day.date()}T16:00:00+08:00",
                    "raw": {"momentum": i},
                    "composite": float(i),
                }
            )
    return pd.DataFrame(market), {"history": history, "metadata": {"weights": {"momentum": 1}}}, sessions


def test_auto_groups_use_first_signal_not_later_expansion_or_valid_labels():
    quotes, factors, sessions = large_cross_section()
    # One missing exit would reduce the first usable pair count below 100.
    quotes = quotes.loc[~((quotes.date == sessions[2]) & (quotes.instrument == "SH600000"))]
    result = evaluate(quotes, factors, sessions, replace(EvaluationConfig.automatic(), horizons=(1, 2)), "2025-01-07")
    assert result["methodology"]["grouping"] == {"auto_max_groups": 10, "signal_date": "2025-01-02", "basis": 100}
    assert result["evaluation"]["groups"] == 5
    for factor in result["factors"].values():
        for horizon in factor["horizons"].values():
            assert len(horizon["groups"]) == 5
            assert all(len(row["group_counts"]) == 5 for row in horizon["daily"])
    assert result["factors"]["momentum"]["horizons"]["1"]["daily"][0]["observations"] == 99


def test_more_than_ten_groups_and_high_tail_diagnostics_keep_real_counts_and_returns():
    sample = large_cross_section(total=100)

    def report(config):
        return evaluate(*sample, config, "2025-01-07")["factors"]["momentum"]["horizons"]["1"]

    manual = report(EvaluationConfig(groups=20, min_cross_section=20, horizons=(1,)))
    first = manual["daily"][0]
    assert list(first["group_counts"].values()) == [5] * 20
    assert first["group_returns"]["20"] == pytest.approx(0.98)
    assert first["high_minus_low"] == pytest.approx(0.95)
    assert manual["summary"]["group_monotonicity"] == pytest.approx(1)
    tail = report(EvaluationConfig(groups=6, min_cross_section=6, percentiles=(1, 5, 10, 20, 50), horizons=(1,)))
    assert list(tail["daily"][0]["group_counts"].values()) == [50, 30, 10, 5, 4, 1]
    assert tail["groups"][-1]["band"] == "0%–1%"
    assert tail["daily"][0]["group_returns"]["6"] == pytest.approx(1)
    assert tail["summary"]["rank_ic"] == manual["summary"]["rank_ic"]
    for row in sample[1]["history"]:
        if row["raw"]["momentum"] >= 97:
            row["raw"]["momentum"] = 99
    tied = report(EvaluationConfig(groups=3, percentiles=(1, 5), horizons=(1,)))
    assert tied["daily"][0]["group_counts"] == {"1": 95, "2": 5, "3": 0}
    assert tied["daily"][0]["high_minus_low"] is None
    assert tied["summary"]["group_monotonicity"] is None
    with pytest.raises(ValueError, match="超过股票池"):
        report(EvaluationConfig(groups=101, min_cross_section=101))


def test_more_groups_only_exclude_sparse_days_from_group_returns():
    quotes, factors, sessions = example()
    factors["history"] = [r for r in factors["history"] if r["date"] != "2025-01-02" or r["instrument"] != "SH600000"]
    by_count = [
        evaluate(quotes, factors, sessions, EvaluationConfig(groups=g, min_cross_section=4, horizons=(1,)))
        for g in [3, 5]
    ]
    coarse, fine = [r["factors"]["momentum"]["horizons"]["1"] for r in by_count]
    assert coarse["summary"]["rank_ic"] == fine["summary"]["rank_ic"]
    assert by_count[0]["correlations"] == by_count[1]["correlations"]
    assert coarse["daily"][0]["high_minus_low"] is not None
    assert fine["daily"][0]["rank_ic"] == pytest.approx(1)
    assert fine["daily"][0]["high_minus_low"] is None
    assert fine["daily"][0]["group_counts"] == dict.fromkeys("12345", 0)
    assert EvaluationConfig(groups=11).groups == 11


def test_large_pool_runs_with_default_and_larger_auto_limit():
    sample = large_cross_section(first=5000, total=5000)
    for limit, expected_size in ((10, 500), (20, 250)):
        result = evaluate(*sample, EvaluationConfig(horizons=(1,), auto_max_groups=limit), "2025-01-07")
        report = result["factors"]["composite"]["horizons"]["1"]
        assert result["methodology"]["grouping"]["basis"] == 5000
        assert len(report["groups"]) == limit
        assert list(report["daily"][0]["group_counts"].values()) == [expected_size] * limit
        assert report["daily"][0]["group_returns"]["1"] == pytest.approx((expected_size + 1) / 200)
        assert report["daily"][0]["group_returns"][str(limit)] == pytest.approx((10001 - expected_size) / 200)
