"""Index AlphaLab provenance using the same immutable results and locks as experiments."""

from finance_quant.alpha_lab.artifacts import artifact_root, read, write
from finance_quant.checksums import canonical_json_sha256, file_sha256


def register_archive(store, kind, owner, model_id, name, accounts, **lineage):
    """The compact index pins exact report and underlying execution accounts."""
    key = "alpha-ref-" + canonical_json_sha256([kind, owner, lineage.get("formula_id")])
    rows = []
    digests = {}
    for role, item, run_id in accounts:
        if not run_id:
            continue
        metadata = store.account_metadata(run_id)
        for identifier in dict.fromkeys((run_id, metadata.get("execution_run_id"))):
            if not identifier:
                continue
            if identifier not in digests:
                digests[identifier] = store.digest("backtests", identifier)
            rows.append(
                {
                    "backtest_run_id": identifier,
                    "artifact_sha256": {"backtests": digests[identifier]},
                    "role": role if identifier == run_id else role + "_execution",
                    "item": item,
                }
            )
    store.publish(
        "alpha_archives",
        key,
        {
            "metadata": {"name": name, "kind": kind, "owner": owner, "model_id": model_id, **lineage},
            "rows": rows,
        },
    )
    return key


def publish_model(root, model, store, picks):
    model["candidate_sha256"] = file_sha256(root / "candidates.sqlite3")
    accounts = [("training", row["formula_id"], row.get("training_run_id")) for row in picks]
    accounts.extend(("validation", fid, run) for fid, run in model["validation_runs"].items())
    model["archive_id"] = register_archive(
        store,
        "model",
        model["id"],
        model["id"],
        model["name"],
        accounts,
        parent=model.get("selection_source") or model["plan"].get("parent"),
        snapshot=model.get("snapshot"),
        candidate_sha256=model["candidate_sha256"],
        checkpoint_sha256=model.get("checkpoint_sha256"),
        selection_sha256=model.get("selection_sha256"),
    )
    write(root / "model.json", model)


def legacy_references(root, related, indexed):
    """Resolve unindexed historical archives in place, including superseded backfills."""
    for leaf in artifact_root(root).glob("*/*.json"):
        if leaf.name != "model.json" and not leaf.name.startswith("portfolio"):
            continue
        try:
            record = read(leaf)
        except FileNotFoundError:
            continue
        owner = leaf.parent.name
        if leaf.name.startswith("portfolio"):
            if record.get("archive_id"):
                continue
            if any(account.get("run_id") in related for account in record.get("accounts", {}).values()):
                yield {
                    "id": f"portfolio-{owner}-{leaf.stem}",
                    "validation_kind": "portfolio",
                    "owner": record.get("id", owner),
                    "model_id": record.get("model_id", owner),
                    "name": "历史组合回测",
                }
            continue
        for task, history in record.get("validation_history", {}).items():
            if ("backfill", task) in indexed:
                continue
            for fid, receipt in history.items():
                if receipt.get("run_id") in related:
                    yield {
                        "id": f"validation-{task}-{fid}",
                        "validation_kind": "backfill",
                        "model_id": owner,
                        "owner": task,
                        "formula_id": fid,
                        "name": "历史单因子补跑",
                    }
        if record.get("archive_id"):
            continue
        ids = set((record.get("original_validation_runs") or record.get("validation_runs") or {}).values())
        seal = leaf.with_name("selection-freeze.json")
        if seal.is_file():
            ids.update(pick.get("training_run_id") for pick in read(seal)["selection"]["picks"])
        if ids.intersection(related):
            yield {
                "id": f"model-{owner}",
                "validation_kind": "model",
                "model_id": owner,
                "owner": owner,
                "name": record.get("name", owner),
            }
