"""Build an isolated synthetic A-share warehouse and two comparison requests."""

import argparse
import json
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from finance_quant.checksums import file_sha256
from finance_quant.data.financials import FinancialStore, financial_root, merge_observations
from finance_quant.data.market_universe import SCHEMA, market_option
from finance_quant.data.providers import normalize_financial_statement
from finance_quant.data.symbols import to_qlib

SEED = 20261206
CODES = tuple(f"{600800 + i}.SH" for i in range(20))
VALIDATION_START = "2025-01-01"
START = "2023-01-02"
END = "2025-12-31"
DATA_START = "2022-09-01"
LISTED = "2010-01-01"
SEEN_ON = "2026-03-31"
DATA_SOURCE = "synthetic_gbm"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def stock_market(rng, sessions, instrument, name, initial_price, shares):
    drift, volatility = rng.uniform(-0.05, 0.20), rng.uniform(0.13, 0.27)
    increments = (drift - volatility**2 / 2) / 252 + volatility / np.sqrt(252) * rng.normal(size=len(sessions))
    close = initial_price * np.exp(np.cumsum(increments))
    previous = np.r_[initial_price, close[:-1]]
    opening = previous * np.exp(0.35 * increments + rng.normal(0, 0.003, len(sessions)))
    intraday_range = rng.lognormal(np.log(0.004), 0.45, len(sessions))
    high = np.maximum(opening, close) * (1 + intraday_range)
    low = np.minimum(opening, close) / (1 + intraday_range)
    volume = rng.lognormal(np.log(shares * 0.001), 0.45, len(sessions)).round()
    return pd.DataFrame(
        {
            "date": sessions,
            "instrument": instrument,
            "name": name,
            "industry": "合成制造业",
            "open": opening,
            "high": high,
            "low": low,
            "close": close,
            "pre_close": previous,
            "change": close / previous - 1,
            "volume": volume,
            "amount": volume * (opening + close) / 2,
            "adj_factor": 1.0,
            "total_mv": close * shares,
            "up_limit": previous * 1.1,
            "down_limit": previous * 0.9,
            "is_suspended": False,
            "history_sessions_before": np.arange(len(sessions)),
            "reviewed_unbounded_session": False,
            "validation_level": "single_source_passed",
        }
    )


def stock_financials(rng, code, initial_cap, calendar):
    reports = {"income": [], "balance": [], "cashflow": []}
    sales = initial_cap * rng.lognormal(np.log(0.15), 0.40)
    assets = initial_cap * rng.lognormal(np.log(0.70), 0.35)
    gross_margin = rng.uniform(0.18, 0.55)
    net_margin = gross_margin * rng.uniform(0.25, 0.55)
    debt_fraction = rng.uniform(0.25, 0.55)
    for period in pd.period_range("2021Q1", "2025Q4", freq="Q"):
        end = pd.Timestamp(period.end_time.date())
        delay = int(rng.integers(25, 45)) + (30 if period.quarter == 4 else 0)
        announcement = calendar[calendar.searchsorted(pd.Timestamp(end.date() + timedelta(days=delay)))]
        common = {
            "ts_code": code,
            "end_date": end.strftime("%Y%m%d"),
            "ann_date": announcement.strftime("%Y%m%d"),
            "f_ann_date": announcement.strftime("%Y%m%d"),
            "comp_type": "1",
        }
        if period.quarter == 1:
            year_sales = year_cost = year_profit = year_cashflow = 0.0
        sales *= rng.lognormal(0.014, 0.045)
        assets *= rng.lognormal(0.010, 0.025)
        year_sales += sales
        year_cost += sales * (1 - gross_margin)
        year_profit += sales * max(0.0, net_margin + rng.normal(0, 0.012))
        year_cashflow += sales * rng.lognormal(np.log(net_margin), 0.25)
        reports["income"].append(
            dict(common, revenue=year_sales, total_revenue=year_sales, oper_cost=year_cost, n_income_attr_p=year_profit)
        )
        liabilities = assets * debt_fraction
        reports["balance"].append(
            dict(common, total_assets=assets, total_liab=liabilities, total_hldr_eqy_exc_min_int=assets - liabilities)
        )
        reports["cashflow"].append(dict(common, n_cashflow_act=year_cashflow))
    rows = [normalize_financial_statement(pd.DataFrame(raw), statement, 1, code) for statement, raw in reports.items()]
    return merge_observations(None, pd.concat(rows, ignore_index=True), seen_on=SEEN_ON)


def comparison_requests(warehouse_id, sessions):
    candidates = [
        {"id": "momentum", "name": "20日动量", "factors": [{"name": "momentum", "window": 20, "weight": 1.0}]},
        {
            "id": "fundamentals",
            "name": "动量、盈利收益率与毛利率",
            "factors": [
                {"name": "momentum", "window": 20, "weight": 0.4},
                {"name": "value", "weight": 0.3, "missing_policy": "exclude"},
                {"name": "gross_margin_ttm", "weight": 0.3, "missing_policy": "exclude"},
            ],
        },
    ]
    shared = {
        "data": {"mode": "market_warehouse", "warehouse_id": warehouse_id, "codes": list(CODES)},
        "backtest": {"topk": 5, "n_drop": 2, "rebalance_frequency": "monthly", "cost_mode": "itemized"},
        "evaluation": {"horizons": [1, 5], "groups": 4, "min_cross_section": 5},
        "neutralization": {"mode": "off"},
    }
    train = sessions[(sessions >= START) & (sessions < VALIDATION_START)]
    validation = sessions[(sessions >= VALIDATION_START) & (sessions <= END)]
    periods = {
        key: {"start": days[0].strftime("%Y-%m-%d"), "end": days[-1].strftime("%Y-%m-%d")}
        for key, days in (("train", train), ("validation", validation))
    }
    return {
        "split": dict(shared, name="合成A股三年度分段比较", plan={"periods": periods, "candidates": candidates}),
        "return-comparison": dict(
            shared,
            name="合成A股三年度收益来源对照",
            plan={
                "periods": {"analysis": {"start": START, "end": END}},
                "comparison": {"baseline_id": "momentum", "sample_mode": "common"},
                "candidates": candidates,
            },
        ),
    }


def generate(output, seed=SEED):
    """Publish market and financial versions under a fresh directory."""
    output.mkdir(parents=True, exist_ok=False)
    data = output / "data"
    version = f"synthetic-gbm-{seed}"
    root = data / "shared-market" / "versions" / version / "market-view"
    reference = root / "reference"
    reference.mkdir(parents=True)
    sessions = pd.bdate_range(DATA_START, END)
    reporting_calendar = pd.bdate_range("2021-01-01", SEEN_ON)
    financials = FinancialStore(financial_root(data))
    financials.save_calendar(pd.DataFrame({"date": reporting_calendar, "is_open": True}))
    rng = np.random.default_rng(seed)
    assets, normalized_prices, names = {}, [], []
    for index, code in enumerate(CODES, 1):
        instrument, name = to_qlib(code), f"合成公司{index:02}"
        price = rng.lognormal(np.log(18), 0.35)
        shares = rng.lognormal(np.log(6e8), 0.50)
        frame = stock_market(rng, sessions, instrument, name, price, shares)
        file = root / "assets" / code / "market.parquet"
        file.parent.mkdir(parents=True)
        frame.to_parquet(file, index=False)
        assets[code] = {
            "code": code,
            "start": sessions[0].strftime("%Y%m%d"),
            "end": sessions[-1].strftime("%Y%m%d"),
            "file": file.relative_to(root).as_posix(),
            "rows": len(frame),
            "sha256": file_sha256(file),
            "validation_level": "single_source_passed",
        }
        normalized_prices.append(frame["close"] / frame["close"].iloc[0])
        names.append(
            dict(
                instrument=instrument,
                name=name,
                start_date=pd.Timestamp(LISTED),
                end_date=pd.NaT,
                ann_date=pd.Timestamp(LISTED),
            )
        )
        observations = stock_financials(rng, code, price * shares, reporting_calendar)
        financials.save_stock(code, observations, fetched_at=f"{SEEN_ON}T00:00:00+00:00")
    statements = financials.publish()
    benchmark = 1000 * pd.concat(normalized_prices, axis=1).mean(axis=1)
    frames = {
        "calendar": pd.DataFrame({"date": sessions, "is_open": True}),
        "instruments": pd.DataFrame({"ts_code": CODES, "list_date": LISTED.replace("-", ""), "delist_date": None}),
        "name_history": pd.DataFrame(names),
        "benchmark": pd.DataFrame(
            {
                "date": sessions,
                "instrument": "SH000300",
                "open": benchmark,
                "close": benchmark,
                "high": benchmark,
                "low": benchmark,
                "volume": 1e8,
            }
        ),
    }
    for name, frame in frames.items():
        frame.to_parquet(reference / f"{name}.parquet", index=False)
    provenance = {
        "source": DATA_SOURCE,
        "is_synthetic": True,
        "seed": seed,
        "calendar": "synthetic_weekdays",
        "benchmark_construction": "arithmetic_mean_of_normalized_synthetic_closes",
    }
    write_json(root.parent / "version.json", provenance)
    write_json(
        root / "manifest.json",
        {
            **provenance,
            "schema_version": SCHEMA,
            "scope": "all_market",
            "restricted": True,
            "shared_version": version,
            "membership_policy": "synthetic_fixed_universe",
            "warmup_sessions": int((sessions < START).sum()),
            "data_start": DATA_START,
            "start": START,
            "end": END,
            "assets": assets,
            "reference_files": {file.name: file_sha256(file) for file in sorted(reference.glob("*.parquet"))},
        },
    )
    warehouse = market_option(root)
    for name, request in comparison_requests(warehouse["id"], sessions).items():
        write_json(output / f"{name}.json", request)
    return {
        **provenance,
        "warehouse_id": warehouse["id"],
        "financial_version": statements["id"],
        "stocks": len(CODES),
        "analysis_sessions": int((sessions >= START).sum()),
        "warmup_sessions": int((sessions < START).sum()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new directory for data and API request JSONs")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    print(json.dumps(generate(args.output, args.seed), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
