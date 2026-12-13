"""Re-score a saved AlphaGPT archive without loading or updating model weights."""

import argparse
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv

from finance_quant.alpha_lab.reselection import execute_reselection, prepare_reselection
from finance_quant.data.postgres_market import PostgresMarketStore
from finance_quant.data.shared_market import configure_store
from finance_quant.paths import data_root, runs_root, storage_root
from finance_quant.persistence.maintenance import write_gate
from finance_quant.persistence.market import MarketRepository
from finance_quant.persistence.results import PgResultStore


def reselect(source_id, identifier, runs, data, store, *, stage, selection=None):
    context = SimpleNamespace(
        identifier=identifier,
        runs_root=runs,
        data_root=data,
        stage=stage,
        store=SimpleNamespace(alpha_search_stop_requested=lambda _: False),
        result_store_factory=lambda: store,
    )

    def perform():
        execution = prepare_reselection(runs, source_id, {"selection": selection})
        return execute_reselection(context, execution)

    if isinstance(store, PgResultStore):
        context.storage_root = store.storage_root
        context.repository = MarketRepository(store.engine)
        context.result_store_factory = lambda dataset_id: PgResultStore(
            runs, engine=store.engine, storage_root=store.storage_root, dataset_id=dataset_id
        )
        with write_gate(store.engine):
            return perform()
    return perform()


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
