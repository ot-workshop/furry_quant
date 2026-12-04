"""Alpha-GPT horizon definitions and their point-in-time label boundaries."""

import pandas as pd
import pytest

from finance_quant.research.alpha_horizons import (
    HORIZON_IDS,
    horizon_exit_dates,
    horizon_labels,
    horizon_overlap,
    validate_horizons,
)
from finance_quant.research.evaluation import forward_open_labels
from finance_quant.research.rolling_maturity import aware, gated_labels


def exchange_days():
    closures = pd.bdate_range("2024-02-09", "2024-02-16").union(pd.bdate_range("2024-04-04", "2024-04-05"))
    return pd.bdate_range("2024-01-29", "2024-04-15").difference(closures)


def exit_for_entry(days, entry, horizon):
    signal = days.get_loc(pd.Timestamp(entry)) - 1
    return horizon_exit_dates(days, horizon)[signal]


def test_trading_week_month_and_sample_tail():
    days = exchange_days()
    expected = ["2024-02-08", "2024-02-20", "2024-02-22", "2024-02-19", "2024-03-07"]
    assert [exit_for_entry(days, "2024-02-07", name).strftime("%Y-%m-%d") for name in HORIZON_IDS] == expected
    assert exit_for_entry(days, "2024-01-31", "m1_calendar") == pd.Timestamp("2024-02-29")
    assert exit_for_entry(days, "2024-03-05", "m1_calendar") == pd.Timestamp("2024-04-08")
    assert exit_for_entry(days, "2024-04-12", "d1") == pd.Timestamp("2024-04-15")
    assert all(pd.isna(exit_for_entry(days, "2024-04-12", name)) for name in HORIZON_IDS[1:])


def quotes(days):
    result = pd.MultiIndex.from_product(
        [days, ["SH600000", "SH600519", "SZ000001"]], names=["date", "instrument"]
    ).to_frame(index=False)
    result["open"] = 8.0 + result.index / 100.0
    result["adj_factor"] = 1.0 + result.index / 1000.0
    result["is_suspended"] = False
    return result


def test_d1_labels_keep_existing_rows_and_exclusions():
    sessions = exchange_days()
    market = quotes(sessions)
    market.loc[market.date.eq("2024-02-19") & market.instrument.eq("SH600519"), "is_suspended"] = True
    end = "2024-03-01"
    pd.testing.assert_frame_equal(
        horizon_labels(market, sessions, "d1", end), forward_open_labels(market, sessions, 1, end)
    )


def test_no_price_substitution_and_calendar_endpoint_maturity():
    sessions = exchange_days()
    market = quotes(sessions)
    missing = market.date.eq("2024-04-08") & market.instrument.eq("SH600519")
    halted = market.date.eq("2024-04-08") & market.instrument.eq("SZ000001")
    market.loc[halted, "is_suspended"] = True
    market = market.loc[~missing]
    labels = horizon_labels(market, sessions, "m1_calendar", "2024-04-15")
    rows = labels.loc[labels.date.eq("2024-03-04")].set_index("instrument")
    assert rows.entry_date.tolist() == ["2024-03-05"] * 3
    assert rows.exit_date.tolist() == ["2024-04-08"] * 3
    assert rows.loc["SH600519", "exclusion"] == "missing_entry_or_exit"
    assert rows.loc["SZ000001", "exclusion"] == "non_trading_entry_or_exit"
    evidence = {
        (day, symbol): aware(f"{day}T15:00:00+08:00") for day in ("2024-03-05", "2024-04-08") for symbol in rows.index
    }
    maturity_cutoff = aware("2024-04-08T15:00:00+08:00")
    report = gated_labels(labels, ["2024-03-04"], evidence, maturity_cutoff)
    clean = report[0]
    assert clean["label_exclusion"] is None
    assert clean["label_available_at"] == "2024-04-08T15:00:00+08:00"
    entry, exit_ = market.loc[
        market.instrument.eq("SH600000") & market.date.isin(["2024-03-05", "2024-04-08"])
    ].itertuples(index=False)
    assert clean["forward_return"] == pytest.approx(exit_.open * exit_.adj_factor / (entry.open * entry.adj_factor) - 1)
    evidence["2024-04-08", "SH600000"] = aware("2024-04-08T15:10:00+08:00")
    late = gated_labels(labels, ["2024-03-04"], evidence, maturity_cutoff)
    assert late[0]["label_exclusion"] == "not_available_at_cutoff"
    crossed = gated_labels(labels, ["2024-03-04"], evidence, maturity_cutoff, next_start="2024-04-08")
    assert all(row["label_exclusion"] == "purged_cross_boundary" for row in crossed)
    embargoed = gated_labels(
        labels, ["2024-03-04"], evidence, maturity_cutoff, next_start="2024-04-09", previous_day="2024-04-08"
    )
    assert all(row["label_exclusion"] == "embargo_previous_session" for row in embargoed)
    assert horizon_overlap({"m1_calendar": report, "w1_calendar": late}) == {
        "by_horizon": {"m1_calendar": 1, "w1_calendar": 0},
        "common_stock_days": 0,
        "common_signal_days": 0,
    }


def test_allowed_configurations_preserve_order():
    assert validate_horizons(["d3"]) == ("d3",)
    assert validate_horizons(list(reversed(HORIZON_IDS))) == tuple(reversed(HORIZON_IDS))
    for invalid in ([], ["d1", "d3"], ["d1"] * 5, ["d2"], [["d1"]], "d1"):
        with pytest.raises(ValueError, match="持有周期"):
            validate_horizons(invalid)
