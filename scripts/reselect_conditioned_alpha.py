"""Re-score a saved AlphaGPT archive without loading or updating model weights."""

import argparse
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv
from filelock import FileLock

from finance_quant.alpha_lab.artifacts import TRAIN_SELECTION, create_archive, folder, read, write
from finance_quant.alpha_lab.config import Plan
from finance_quant.alpha_lab.data import fundamentals, load_data
from finance_quant.alpha_lab.selection import freeze_candidates, validate_frozen_candidates
from finance_quant.alpha_lab.training import build_scorer, interval
from finance_quant.data.postgres_market import PostgresMarketStore
from finance_quant.data.shared_market import configure_store
from finance_quant.paths import data_root, runs_root, storage_root
from finance_quant.persistence.results import PgResultStore


def reselect(source_id, identifier, runs, data, store, *, stage):
    source = folder(runs, source_id)
    target = folder(runs, identifier)
    if source == target:
        raise ValueError("重选结果须使用独立的归档标识")
    original = read(source / "model.json")
    plan = Plan.model_validate(original["plan"])
    snapshot = original["snapshot"]
    target.mkdir(parents=True, exist_ok=True)
    with FileLock(target / ".reselect.lock", timeout=0):
        model_path = target / "model.json"
        if model_path.exists():
            previous = read(model_path)
            if previous.get("selection_source") != source_id or previous.get("selection_policy") != TRAIN_SELECTION:
                raise ValueError("归档标识已被其他任务使用")
            return previous
        archive_path = target / "candidates.sqlite3"
        if not archive_path.exists():
            original_archive = (source / "candidates.sqlite3").resolve()
            copying = archive_path.with_suffix(".copying")
            with (
                closing(sqlite3.connect(original_archive.as_uri() + "?mode=ro", uri=True)) as database,
                closing(sqlite3.connect(copying)) as copy,
            ):
                database.backup(copy)
            copying.replace(archive_path)
        context = SimpleNamespace(
            identifier=identifier,
            stage=stage,
            store=SimpleNamespace(alpha_search_stop_requested=lambda _: False),
        )
        frozen, sessions, instruments, binding, config = load_data(data, target, plan, snapshot)
        train, validation = (interval(sessions, getattr(plan.periods, key)) for key in ("train", "validation"))
        financial = fundamentals(plan, binding)
        with closing(create_archive(archive_path, train_selection=True)) as archive:
            scorer = build_scorer(plan, frozen, sessions, instruments, financial, config, store, through=train[-1])
            seal = freeze_candidates(context, target, archive, scorer, plan, train, snapshot, source_model=source_id)
            stage("evaluation", f"已冻结名单 {seal['sha256']}", 2)
            picks = seal["selection"]["picks"]
            reports, failures = {}, {}
            if picks:
                scorer = build_scorer(
                    plan, frozen, sessions, instruments, financial, config, store, through=validation[-1]
                )
                reports, failures, _ = validate_frozen_candidates(context, target, archive, scorer, plan, validation)
        result = {
            "id": identifier,
            "name": f"{original['name']} · 训练段重选",
            "source": "reselected",
            "status": "published",
            "profile": original["profile"],
            "upstream": original["upstream"],
            "runtime": original["runtime"],
            "plan": plan.model_dump(mode="json"),
            "snapshot": snapshot,
            "candidate_count": seal["selection"]["considered"],
            "selection_eligible": seal["selection"]["eligible"],
            "selected_ids": [pick["formula_id"] for pick in picks],
            "selection_counts": dict(Counter(pick["goal"] for pick in picks)),
            "selection_policy": TRAIN_SELECTION,
            "selection_sha256": seal["sha256"],
            "selection_source": source_id,
            "validation_runs": reports,
            "validation_failures": failures,
            "portfolio_years": [],
        }
        write(model_path, result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("--id", required=True, dest="identifier")
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    if args.env_file is not None:
        load_dotenv(args.env_file)
    configure_store(PostgresMarketStore())
    runs = runs_root()
    result = reselect(
        args.source,
        args.identifier,
        runs,
        data_root(),
        PgResultStore(runs, storage_root=storage_root()),
        stage=lambda _phase, message, _completed: print(message, flush=True),
    )
    print(
        f"归档 {result['id']} · 冻结 {len(result['selected_ids'])} 条 · "
        f"Qlib 报告 {len(result['validation_runs'])} 条 · 验证失败 {len(result['validation_failures'])} 条",
        flush=True,
    )


if __name__ == "__main__":
    main()
