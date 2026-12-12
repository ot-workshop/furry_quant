"""Import the completed joint-objective run without training or executing a backtest."""

import argparse
import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from finance_quant.alpha_lab.artifacts import IMPORTED, create_archive, folder, read, write
from finance_quant.alpha_lab.config import PROFILE, UPSTREAM, Backtest, Plan
from finance_quant.alpha_lab.data import fundamentals, load_data, version_for
from finance_quant.alpha_lab.training import interval, rank_ic
from finance_quant.checksums import file_sha256
from finance_quant.research.alpha_batch_rewards import BatchRewards
from finance_quant.research.evaluation import forward_open_labels


def saved_pool_rank_ic(data, runs, plan, snapshot, picks):
    """Calculate only missing diagnostic ICs from frozen quotes; leave accounts and selections intact."""
    frozen, sessions, instruments, binding, _ = load_data(data, runs, plan, snapshot)
    market = frozen.inputs[0]
    through = str(plan.periods.validation[1])
    labels = (
        forward_open_labels(market, sessions, 1, through)
        .pivot(index="date", columns="instrument", values="forward_return")
        .reindex(index=sessions.strftime("%Y-%m-%d"), columns=instruments)
        .to_numpy()
    )
    evaluator = BatchRewards(
        market, sessions, instruments, through, plan.data.fields, [], fundamentals(plan, binding), 2
    )
    ranges = [interval(sessions, period) for period in (plan.periods.train, plan.periods.validation)]
    result = {}
    for identifier, row in picks.items():
        signals = evaluator.evaluate(version_for(row["expression"], plan.data.fields).expression).T
        result[identifier] = tuple(rank_ic(signals[a : b - 1], labels[a : b - 1], minimum=3) for a, b in ranges)
    return result


def import_run(training, portfolios, runs, data=None):
    protocol, joint = read(training / "protocol.json"), training / "joint"
    summary = read(joint / "training-summary.json")
    portfolio_root = portfolios / "joint"
    study = read(portfolio_root / "comparison.json")
    selection = read(portfolio_root / "pool-selection.json")
    settings = protocol["settings"]
    picks = {row["formula_id"]: row for row in selection["winners"]}
    assert len(picks) == 9 and summary["updates"] == summary["lord_steps"] == 400
    assert selection["snapshot"] == settings["snapshot"] and protocol["upstream"] == UPSTREAM
    parent = folder(runs, IMPORTED)
    parent.mkdir(parents=True, exist_ok=True)
    backtest = {key: settings["portfolio"][key] for key in Backtest.model_fields}
    plan = Plan.model_validate(
        {
            "data": {
                "snapshot_id": settings["snapshot"]["data_version"],
                "financial_version": settings["financial_version"],
                "codes": settings["codes"],
                "fields": settings["fields"],
            },
            "periods": {
                "train": [protocol["anchors"][0]["execution_start"], protocol["anchors"][-1]["execution_end"]],
                "validation": protocol["validation_execution"],
                "holdout": protocol["holdout_execution"],
            },
            "backtest": backtest,
        }
    )
    rank_scores = saved_pool_rank_ic(data, runs, plan, settings["snapshot"], picks) if data is not None else {}
    source_checkpoint = joint / "checkpoints" / "batch-0400.pt"
    shutil.copyfile(source_checkpoint, parent / "checkpoint.pt")
    digest = file_sha256(parent / "checkpoint.pt")
    assert digest == file_sha256(source_checkpoint)
    validation_path = portfolios / "pool-candidates.sqlite3"
    with sqlite3.connect(validation_path.as_uri() + "?mode=ro", uri=True) as risk:
        metrics = {
            row[0]: row[1:]
            for row in risk.execute(
                "SELECT id,sharpe,volatility,drawdown,invested FROM candidates WHERE status='eligible'"
            )
        }
    with (
        sqlite3.connect((joint / "research.sqlite3").as_uri() + "?mode=ro", uri=True) as origin,
        create_archive(parent / "candidates.sqlite3") as archive,
    ):
        rows = origin.execute(
            "SELECT f.formula_id, f.expression, f.first_batch, f.sample_count, f.training_best, v.net, v.turnover "
            "FROM formulas f LEFT JOIN validation v USING(formula_id)"
        )
        for identifier, formula, batch, count, train, net, turn in rows:
            sh, vol, dd, invested = metrics.get(identifier, (None,) * 4)
            winner = picks.get(identifier)
            if winner:
                actual = winner["qlib_validation"]
                net, turn = actual["validation_net"], actual["validation_turnover"]
                sh, vol, dd = (actual[k] for k in ("sharpe", "volatility", "drawdown"))
            train_ic, validation_ic = rank_scores.get(identifier, (None, None))
            archive.execute(
                "INSERT OR REPLACE INTO candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    identifier,
                    formula,
                    batch,
                    count,
                    train,
                    train_ic,
                    net,
                    validation_ic,
                    turn,
                    sh,
                    vol,
                    dd,
                    invested,
                    winner["goal"] if winner else None,
                ),
            )
        assert archive.execute("SELECT count(*) FROM candidates WHERE selected_goal IS NOT NULL").fetchone() == (9,)
    with sqlite3.connect((joint / "research.sqlite3").as_uri() + "?mode=ro", uri=True) as origin:
        receipts = [json.loads(row[0]) for row in origin.execute("SELECT receipt FROM batches ORDER BY number")]
    write(
        parent / "progress.json",
        {
            "stage": "published",
            "updates": 400,
            "target": 400,
            "batches": receipts,
            "candidate_count": summary["distinct_valid_formulas"],
        },
    )
    for year, variants in study["years"].items():
        accounts = {}
        for frequency in variants:
            account = read(portfolio_root / f"qlib-{year}-{frequency}.json")
            assert account["metadata"]["engine"] == "qlib"
            weights = read(portfolio_root / f"seal-{year}-{frequency}.json")["months"]
            accounts[frequency] = {
                "metrics": account["summary"]["metrics"],
                "equity": account["equity"],
                "weights": weights,
                "trade_count": len(account["trades"]),
                "trades": account["trades"],
            }
        write(
            parent / f"portfolio-{year}.json",
            {
                "id": IMPORTED,
                "source": "imported",
                "year": year,
                "dates": study["protocol"]["windows"][year],
                "accounts": accounts,
                "backtest": backtest,
                "rules": study["protocol"]["rules"],
                "candidate_ids": list(picks),
            },
        )
    write(
        parent / "model.json",
        {
            "id": IMPORTED,
            "name": "日线＋基本面 · 三目标联合",
            "source": "imported",
            "status": "succeeded",
            "profile": PROFILE,
            "upstream": UPSTREAM,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "plan": plan.model_dump(mode="json"),
            "snapshot": settings["snapshot"],
            "runtime": summary,
            "checkpoint_sha256": digest,
            "candidate_count": summary["distinct_valid_formulas"],
            "selected_ids": list(picks),
            "portfolio_years": sorted(study["years"]),
            "weight_start": study["protocol"]["windows"]["2024"][0],
            "context_sha256": protocol["context_sha256"],
            "validation_source": "本地实验原生 Qlib 已复算入池公式",
        },
    )
    print(f"Imported {len(picks)} selections and checkpoint {digest} into {parent}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--training", type=Path, required=True)
    parser.add_argument("--portfolios", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--data", type=Path, help="Frozen market and financial root for optional Rank IC diagnostics")
    args = parser.parse_args()
    import_run(args.training.resolve(), args.portfolios.resolve(), args.runs.resolve(), args.data)
