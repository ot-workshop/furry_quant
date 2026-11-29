"""Generate the offline three-stock capacity fixture and a plan request."""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import pandas as pd

from finance_quant.application.capacity_experiment import SYNTHETIC_SOURCE
from finance_quant.data.managed import atomic_json
from finance_quant.data.market import write_market_snapshot_files
from finance_quant.data.symbols import to_qlib
from finance_quant.research.capacity import SOURCE

CODES = ["600000.SH", "000001.SZ", "600519.SH"]
SCENARIOS = ("base", "future-amount", "missing-quote", "historical-amount")


def create_fixture(root: Path, scenario: str = "base") -> tuple[Path, Path]:
    if scenario not in SCENARIOS:
        raise ValueError("Unknown fixture scenario")
    root.mkdir(parents=True, exist_ok=False)
    data = root / "data"
    leaf = data / "research" / "subsets" / "synthetic-capacity"
    leaf.mkdir(parents=True)
    sessions = pd.bdate_range("2025-03-03", "2025-04-30").difference(pd.DatetimeIndex(["2025-04-04"]))
    start, end = sessions[24], sessions[30]
    observations = []
    for stock, code in enumerate(CODES):
        for step, day in enumerate(sessions):
            # Leave five leading sessions in the calendar without equity quotes.
            # The first 20-day window thus has a missing session without changing execution-day prices.
            if scenario == "missing-quote" and step < 5:
                continue
            price = (10 + stock * 3) * (1 + 0.002 * step + 0.025 * math.sin(step * 0.9 + stock * 2))
            factor = 2.0 if stock == 0 and step >= 23 else 1.0
            quote = price / factor
            amount = float((stock + 1) * 1_000_000 + step * 10_000)
            if (scenario == "future-amount" and day >= start) or (scenario == "historical-amount" and step == 16):
                amount *= 4
            observations.append(
                {
                    "instrument": to_qlib(code),
                    "date": day,
                    "name": f"合成股票 {stock + 1}",
                    "industry": ("合成金融", "合成制造", "合成消费")[stock],
                    "open": quote,
                    "close": quote,
                    "high": quote * 1.01,
                    "low": quote * 0.99,
                    "volume": 100_000.0 * factor,
                    "amount": amount,
                    "amount_source": SOURCE,
                    "amount_available_at": f"{day:%Y-%m-%d}T17:00:00+08:00",
                    "adj_factor": factor,
                    "up_limit": quote * 1.10,
                    "down_limit": quote * 0.90,
                }
            )
    quote_rows = pd.DataFrame(observations)
    close = [100.0 + 0.2 * index for index in range(len(sessions))]
    benchmark = pd.DataFrame(
        {
            "date": sessions,
            "instrument": "SH000300",
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "volume": 1_000_000.0,
        }
    )
    files = write_market_snapshot_files(leaf, quote_rows, benchmark, pd.DataFrame({"date": sessions, "is_open": True}))
    first_day = sessions[0].strftime("%Y%m%d")
    final_day = sessions[-1].strftime("%Y%m%d")
    atomic_json(
        leaf / "manifest.json",
        {
            "id": f"capacity-fixture-{scenario}",
            "schema_version": "market-v2",
            "source": SYNTHETIC_SOURCE,
            "is_synthetic": True,
            "universe_type": "fixed_user_selection",
            "codes": CODES,
            "benchmark": "000300.SH",
            "start": first_day,
            "end": final_day,
            "amount_unit": "yuan",
            "files": files,
        },
    )
    plan = root / "capacity-plan.json"
    atomic_json(
        plan,
        {
            "research": {
                "data": {
                    "root": "research/subsets/synthetic-capacity",
                    "start": first_day,
                    "end": final_day,
                    "codes": CODES,
                },
                "factors": [{"name": "momentum", "window": 2, "weight": 1.0}],
                "backtest": {
                    "start": start.strftime("%Y-%m-%d"),
                    "end": end.strftime("%Y-%m-%d"),
                    "topk": 1,
                    "n_drop": 1,
                    "cost_mode": "itemized",
                    "impact_cost": 0.0005,
                },
            },
            "initial_cash_tiers": [100_000, 1_000_000, 10_000_000],
        },
    )
    return data, plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scenario", choices=SCENARIOS, default="base")
    args = parser.parse_args()
    data, plan = create_fixture(args.directory, args.scenario)
    print(f"data root: {data}\nplan request: {plan}")
