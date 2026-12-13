"""PG result records with large detail tables in immutable Parquet files."""

from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path
from stat import S_ISREG

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from finance_quant.checksums import sha256_bytes, sha256_text
from finance_quant.storage import ResultStore as FileResultStore
from finance_quant.storage_tables import StreamingTables, hydrate_tables

from .backtest_lifecycle import (
    backtest_is_hidden,
    check_experiment_backtests,
    lock_publication,
    require_publishable,
)
from .database import make_engine
from .market import chunks, file_digest
from .schema import backtest_lifecycle, dataset, research_run, run_artifact, run_equity, run_metrics, run_trade

_FORMULA_METADATA = "_formula_metadata_json"


def _unpack_metadata(metadata: dict) -> dict:
    result = copy.deepcopy(metadata)
    if exact := result.pop(_FORMULA_METADATA, None):
        result.update(json.loads(exact))
    return result


def _same_json_value(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same_json_value(value, right[key]) for key, value in left.items())
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same_json_value(a, b) for a, b in zip(left, right, strict=True))
    return left == right


def formula_evaluations(connection, reference):
    """Project only matching version records. Daily observations stay in the evaluation reader."""
    runs = research_run.c
    match = runs.metadata["formula_source"].contains(reference) | runs.metadata["factor_config"].contains(
        [{"saved_formula": reference}]
    )
    query = (
        select(runs.id, runs.metadata, runs.dataset_id)
        .where(runs.category == "evaluations", match)
        .order_by(runs.created_at.desc(), runs.id)
    )
    for row in connection.execute(query).mappings():
        yield row["id"], row["dataset_id"], _unpack_metadata(row["metadata"])


def visible_account_summaries(connection, run_ids, *, model_ids=(), formula_id=None):
    """Only expose active accounts and their recorded fees-inclusive metrics."""
    if not run_ids and not model_ids:
        return {}
    runs = research_run.c
    match = runs.id.in_(run_ids)
    source = runs.metadata["formula_source"]
    if model_ids:
        match |= source.contains({"kind": "candidate_validation", "formula_id": formula_id}) & source[
            "model_id"
        ].astext.in_(model_ids)
    filled = select(run_trade.c.run_id).where(run_trade.c.run_id == runs.id).exists()
    query = (
        select(
            runs.id,
            runs.metadata["factor_run_id"].astext.label("factor_run_id"),
            runs.summary["metrics"].label("metrics"),
            filled.label("filled"),
            source.label("source"),
        )
        .where(runs.category == "backtests", match, ~backtest_is_hidden())
        .order_by(runs.created_at.desc(), runs.id)
    )
    return {row["id"]: row for row in connection.execute(query).mappings()}


class PgResultStore(FileResultStore):
    """PostgreSQL-backed result repository with an explicit dataset binding."""

    def __init__(
        self,
        root=None,
        *,
        engine=None,
        storage_root: Path | None = None,
        dataset_id: str | None = None,
    ):
        super().__init__(root)
        self.engine = engine or make_engine()
        self.storage_root = (storage_root or self.root.parent).resolve()
        if dataset_id and (len(dataset_id) > 100 or not dataset_id.replace("-", "").isalnum()):
            raise ValueError("Invalid active dataset identifier")
        self.dataset_id = dataset_id

    @staticmethod
    def _validate_dataset(connection, dataset_id):
        if dataset_id is None:
            return
        status = connection.execute(select(dataset.c.status).where(dataset.c.id == dataset_id)).scalar_one_or_none()
        if status != "ready":
            raise ValueError("Research output requires a registered ready dataset")

    def snapshot_manifest(self, identifier: str, data_version: str) -> dict | None:
        """Read bounded presentation metadata for this exact registered market snapshot."""
        if not identifier.startswith("snapshot-") or len(identifier) != 73:
            return None
        record = self._ready_dataset_manifest(identifier)
        if record is None:
            return None
        binding = record["manifest"]
        if (
            not isinstance(binding, dict)
            or binding.get("kind") != "market_snapshot"
            or binding.get("source_id") != data_version
            or binding.get("source_manifest_sha256") != identifier.removeprefix("snapshot-")
        ):
            return None
        manifest = self._read_bound_manifest(record["relative_path"], binding["source_manifest_sha256"], 1024 * 1024)
        if (
            manifest is not None
            and manifest.get("id") == data_version
            and manifest.get("files") == binding.get("files")
        ):
            return manifest
        return None

    def warehouse_manifest(self, identifier: str, data_version: str) -> dict | None:
        """Verify the original manifest carried by a frozen warehouse or stock projection."""
        record = self._ready_dataset_manifest(identifier)
        if record is None or not isinstance(binding := record["manifest"], dict):
            return None
        kind = binding.get("kind")
        if kind in ("historical_market_projection", "historical_market_warehouse"):
            prefix, schema = "market-", "historical-market-warehouse-v1"
        elif kind == "historical_index_warehouse":
            prefix, schema = "csi300-", "historical-index-warehouse-v1"
        else:
            return None
        digest = binding.get("source_manifest_sha256")
        if not isinstance(digest, str) or len(digest) != 64 or data_version != prefix + digest[:20]:
            return None
        manifest = self._read_bound_manifest(record["relative_path"], digest, 16 * 1024 * 1024)
        if manifest is not None and manifest.get("schema_version") == schema:
            return manifest
        return None

    def _ready_dataset_manifest(self, identifier):
        with self.engine.connect() as connection:
            return (
                connection.execute(
                    select(dataset.c.relative_path, dataset.c.manifest).where(
                        dataset.c.id == identifier, dataset.c.status == "ready"
                    )
                )
                .mappings()
                .one_or_none()
            )

    def _read_bound_manifest(self, relative_path, digest, limit):
        try:
            path = self.storage_root / relative_path / "manifest.json"
            if not path.is_relative_to(self.storage_root) or path.resolve(strict=True) != path:
                return None
            if not S_ISREG(path.lstat().st_mode):
                return None
            with path.open("rb") as source:
                raw = source.read(limit + 1)
            if len(raw) > limit or sha256_bytes(raw) != digest:
                return None
            manifest = json.loads(raw)
        except (OSError, RecursionError, TypeError, ValueError):
            return None
        return manifest if isinstance(manifest, dict) else None

    def attach_dataset(self, category, run_id, dataset_id):
        """Link reused immutable results without changing their document digest."""
        self.path(category, run_id)
        with self.engine.begin() as connection:
            lock_publication(connection, run_id)
            require_publishable(connection, run_id)
            self._attach_dataset(connection, category, run_id, dataset_id)

    def _attach_dataset(self, connection, category, run_id, dataset_id):
        self._validate_dataset(connection, dataset_id)
        current = connection.execute(
            select(research_run.c.dataset_id).where(research_run.c.id == run_id, research_run.c.category == category)
        ).scalar_one_or_none()
        if current is None:
            changed = connection.execute(
                research_run.update()
                .where(
                    research_run.c.id == run_id,
                    research_run.c.category == category,
                    research_run.c.dataset_id.is_(None),
                )
                .values(dataset_id=dataset_id)
            ).rowcount
            if changed != 1:
                raise FileNotFoundError("Result does not exist")
        elif current != dataset_id:
            raise ValueError("Result is already linked to a different research dataset")

    def _record(self, category, run_id, connection, *, public=False):
        self.path(category, run_id)  # Validate identifiers before file access.
        statement = select(research_run).where(research_run.c.id == run_id, research_run.c.category == category)
        if public and category == "backtests":
            statement = statement.where(~backtest_is_hidden())
        row = connection.execute(statement).mappings().first()
        if row is None:
            raise FileNotFoundError("结果不存在")
        return row

    def account_metadata(self, run_id):
        """Read provenance without hydrating positions, trades and the full equity curve."""
        with self.engine.connect() as connection:
            return _unpack_metadata(self._record("backtests", run_id, connection)["metadata"])

    def digest(self, category, run_id):
        with self.engine.connect() as connection:
            return self._record(category, run_id, connection)["document_sha256"]

    def exists(self, category, run_id):
        with self.engine.connect() as connection:
            return (
                connection.execute(
                    select(research_run.c.id).where(research_run.c.id == run_id, research_run.c.category == category)
                ).first()
                is not None
            )

    def get(self, category, run_id, *, hydrate=True, public=False):
        with self.engine.connect() as connection:
            row = self._record(category, run_id, connection, public=public)
            result = copy.deepcopy(row["payload"])
            result["metadata"] = _unpack_metadata(row["metadata"])
            if row["dataset_id"]:
                result["metadata"]["dataset_id"] = row["dataset_id"]
            if category == "backtests":
                result["summary"] = row["summary"]
                result["equity"] = [
                    record["details"]
                    for record in connection.execute(
                        select(run_equity.c.details)
                        .where(run_equity.c.run_id == run_id)
                        .order_by(run_equity.c.trade_date)
                    ).mappings()
                ]
                result["trades"] = [
                    record["details"]
                    for record in connection.execute(
                        select(run_trade.c.details).where(run_trade.c.run_id == run_id).order_by(run_trade.c.sequence)
                    ).mappings()
                ]
        if category == "experiments" and result["metadata"].get("validation_kind") == "retrospective_split":
            self._restore_split_report_order(run_id, result, strict=not public)
        if hydrate and result.get("tables"):
            hydrate_tables(self, category, run_id, result)
        return result

    def _restore_split_report_order(self, run_id, result, *, strict):
        """Use the frozen plan to recover the original order of Markdown fields."""
        try:
            frozen = self.read_experiment_record(run_id, "plan")
        except (OSError, ValueError):
            return
        fields = ("plan", "shared_parameters")
        if not isinstance(frozen, dict) or not all(isinstance(frozen.get(field), dict) for field in fields):
            return

        metadata = result["metadata"]
        provenance = metadata.get("provenance")
        if not isinstance(provenance, dict):
            return
        if (
            not _same_json_value(frozen, provenance)
            or any(not _same_json_value(frozen[field], result.get(field)) for field in fields)
            or not _same_json_value(frozen.get("factor_selection"), metadata.get("factor_selection"))
        ):
            if strict:
                raise ValueError("分段比较的封存计划与已存结果不一致")
            return

        for field in fields:
            result[field] = frozen[field]
        if "factor_selection" in frozen:
            metadata["factor_selection"] = frozen["factor_selection"]

    def project(self, category, run_id, *, public=False):
        """Narrow read: explicit columns, no detail tables, no full payload.

        Only the summary, metadata, dataset binding and the stored performance
        version are selected; equity, trades and Parquet tables are never touched.
        """

        self.path(category, run_id)
        statement = select(
            research_run.c.summary,
            research_run.c.metadata,
            research_run.c.dataset_id,
            research_run.c.payload.op("->")("performance").op("->>")("version").label("performance_version"),
        ).where(research_run.c.id == run_id, research_run.c.category == category)
        if public and category == "backtests":
            statement = statement.where(~backtest_is_hidden())
        with self.engine.connect() as connection:
            row = connection.execute(statement).mappings().first()
        if row is None:
            raise FileNotFoundError("结果不存在")
        metadata = _unpack_metadata(row["metadata"])
        if row["dataset_id"]:
            metadata["dataset_id"] = row["dataset_id"]
        document: dict = {"metadata": metadata}
        if category == "backtests":
            document["summary"] = copy.deepcopy(row["summary"])
        if row["performance_version"]:
            document["performance"] = {"version": row["performance_version"]}
        return document

    def list(self, category):
        self.path(category, "listing-validation")
        with self.engine.connect() as connection:
            ids = (
                connection.execute(
                    select(research_run.c.id)
                    .where(research_run.c.category == category)
                    .order_by(research_run.c.created_at, research_run.c.id)
                )
                .scalars()
                .all()
            )
        return [self.get(category, identifier, hydrate=False, public=category == "experiments") for identifier in ids]

    def list_metadata(self, category, *, state="active"):
        self.path(category, "listing-validation")
        statement = (
            select(research_run.c.id, research_run.c.summary, research_run.c.metadata, research_run.c.dataset_id)
            .where(research_run.c.category == category)
            .order_by(research_run.c.created_at.desc(), research_run.c.id)
        )
        if category == "backtests":
            if state == "soft_deleted":
                statement = (
                    statement.add_columns(backtest_lifecycle.c.state.label("lifecycle_state"))
                    .join(backtest_lifecycle, backtest_lifecycle.c.run_id == research_run.c.id)
                    .where(backtest_lifecycle.c.state.in_(("soft_deleted", "purging", "purge_failed")))
                )
            else:
                statement = statement.where(~backtest_is_hidden())
        with self.engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()
        records = []
        for row in rows:
            record = {"metadata": {**_unpack_metadata(row["metadata"]), "id": row["id"]}}
            if row["dataset_id"]:
                record["metadata"]["dataset_id"] = row["dataset_id"]
            if category == "backtests":
                record["summary"] = {**row["summary"], "id": row["id"]}
                if state == "soft_deleted":
                    record["summary"]["lifecycle_state"] = row["lifecycle_state"]
            records.append(record)
        return records, []

    def publish(self, category, run_id, document):
        destination = self._publication_path(category, run_id)
        # Validate before publishing either SQL or files; NaN must not enter JSONB.
        encoded = json.dumps(document, ensure_ascii=False, sort_keys=True, allow_nan=False)
        digest = sha256_text(encoded)
        with self.engine.begin() as connection:
            lock_publication(connection, run_id)
            require_publishable(connection, run_id)
            return self._publish_in(connection, category, run_id, document, destination, digest)

    def _publication_path(self, category, run_id):
        destination = self.path(category, run_id)
        if destination != self.root / category / run_id / "result.json":
            raise ValueError("Cannot publish to an aliased result path")
        return destination

    def _publish_in(self, connection, category, run_id, document, destination, digest):
        dataset_id = self.dataset_id
        existing = connection.scalar(
            select(research_run.c.document_sha256).where(
                research_run.c.id == run_id, research_run.c.category == category
            )
        )
        if existing:
            if digest != existing:
                raise FileExistsError(f"Artifact {run_id} already exists with different content")
            if dataset_id:
                self._attach_dataset(connection, category, run_id, dataset_id)
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        compact = copy.deepcopy(document)

        external = ["positions"] if category == "backtests" else ["history"] if category == "factors" else []
        with StreamingTables(self, category, run_id) as writer:
            for key in external:
                rows = compact.get(key, [])
                if rows:
                    writer.append(
                        key, sorted(rows, key=lambda item: (item.get("date", ""), item.get("instrument", "")))
                    )
                    compact[key] = []
            compact.setdefault("tables", {}).update(writer.finish())
        artifacts = []
        for name, reference in compact.get("tables", {}).items():
            path = (destination.parent / reference["file"]).resolve()
            if not path.is_relative_to(destination.parent) or file_digest(path) != reference["sha256"]:
                raise ValueError("Result table is missing or corrupt")
            artifacts.append(
                dict(
                    run_id=run_id,
                    category=category,
                    name=name,
                    relative_path=path.relative_to(self.storage_root).as_posix(),
                    row_count=reference["rows"],
                    sha256=reference["sha256"],
                    format="parquet",
                )
            )
        summary = compact.pop("summary", {})
        meta = compact.pop("metadata")
        factors = meta.get("factor_config")
        if "formula_source" in meta or (
            isinstance(factors, list) and any(isinstance(spec, dict) and "formula_version" in spec for spec in factors)
        ):
            # JSONB can turn 1e308 into an integer and -0.0 into zero. Preserve
            # the exact JSON used in formula versions and provenance hashes.
            fields = ("formula_source", "provenance", "factor_config", "factor_definitions")
            meta[_FORMULA_METADATA] = json.dumps(
                {key: meta[key] for key in fields if key in meta}, ensure_ascii=False, allow_nan=False
            )
        equities = compact.pop("equity", []) if category == "backtests" else []
        trades = compact.pop("trades", []) if category == "backtests" else []
        # API diagnostic reports remain in the compact payload; numeric execution
        # facts and complete holdings each have one authoritative storage path.
        connection.execute(text("SELECT pg_advisory_xact_lock(663420122)"))
        self._validate_dataset(connection, dataset_id)
        if category in ("experiments", "alpha_archives"):
            check_experiment_backtests(connection, compact)
        connection.execute(
            research_run.insert().values(
                id=run_id,
                category=category,
                dataset_id=dataset_id,
                name=summary.get("name", meta.get("name", run_id)),
                status=summary.get("status", "succeeded"),
                summary=summary,
                configuration=meta.get("config", {}),
                metadata=meta,
                payload=compact,
                document_sha256=digest,
            )
        )
        metrics = [
            {"run_id": run_id, "name": key, "value": value}
            for key, value in (summary.get("metrics") or {}).items()
            if value is None or isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
        for batch in chunks(metrics):
            connection.execute(run_metrics.insert(), batch)
        account = {row["date"]: row for row in compact.get("qlib_report", [])}
        points = []
        for row in equities:
            report = account.get(row["date"], {})
            points.append(
                dict(
                    run_id=run_id,
                    trade_date=date.fromisoformat(row["date"]),
                    equity=row["equity"],
                    benchmark=row.get("benchmark"),
                    cash=report.get("cash"),
                    total_value=report.get("account"),
                    daily_return=report.get("return"),
                    turnover=report.get("turnover"),
                    cost=row.get("cost"),
                    details=row,
                )
            )
        for batch in chunks(points):
            connection.execute(run_equity.insert(), batch)
        records = []
        for sequence, row in enumerate(trades):
            costs = row.get("cost_breakdown", {})
            records.append(
                dict(
                    run_id=run_id,
                    sequence=sequence,
                    trade_date=date.fromisoformat(row["date"]),
                    signal_date=date.fromisoformat(row["signal_date"]) if row.get("signal_date") else None,
                    ts_code=row["instrument"],
                    side=row["side"],
                    quantity=row["amount"],
                    price=row["price"],
                    commission=costs.get("commission"),
                    stamp_tax=costs.get("stamp_tax"),
                    impact_cost=costs.get("impact"),
                    total_cost=row.get("cost"),
                    details=row,
                )
            )
        for batch in chunks(records):
            connection.execute(run_trade.insert(), batch)
        if artifacts:
            connection.execute(run_artifact.insert(), artifacts)
        return destination

    def publish_report(self, run_id, markdown, *, category="evaluations"):
        self._publication_path(category, run_id)
        with self.engine.begin() as connection:
            lock_publication(connection, run_id)
            require_publishable(connection, run_id)
            path = super().publish_report(run_id, markdown, category=category)
            statement = insert(run_artifact).values(
                run_id=run_id,
                category=category,
                name="report",
                relative_path=path.relative_to(self.storage_root).as_posix(),
                sha256=file_digest(path),
                format="markdown",
            )
            connection.execute(statement.on_conflict_do_nothing())
        return path
