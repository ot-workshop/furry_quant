"""Shared result lookup and response helpers for HTTP routes."""

from __future__ import annotations

import re

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from finance_quant.data.snapshot_sources import factor_source_name, snapshot_benchmark_name, warehouse_source_metadata
from finance_quant.persistence.results import PgResultStore
from finance_quant.research.experiments import split_source_limitations

_WAREHOUSE_VERSION = re.compile(r"(?:market|csi300)-[0-9a-f]{20}")


class ArtifactReader:
    """Validate stored artifacts once before route-specific projection."""

    def __init__(self, store):
        self.store = store

    def snapshot_manifest(self, metadata: dict) -> dict | None:
        identifier, version = metadata.get("dataset_id"), metadata.get("data_version")
        if not isinstance(self.store, PgResultStore) or not isinstance(identifier, str) or not isinstance(version, str):
            return None
        try:
            return self.store.snapshot_manifest(identifier, version)
        except SQLAlchemyError:
            # The saved result is still readable when optional label evidence is unavailable.
            return None

    def with_warehouse_source(self, result: dict) -> dict:
        """Project legacy warehouse labels for current reads without editing archived artifacts."""
        metadata = result["metadata"]
        version = metadata.get("data_version")
        if not isinstance(version, str) or not _WAREHOUSE_VERSION.fullmatch(version) or metadata.get("source_label"):
            return result
        manifest = None
        identifier = metadata.get("dataset_id")
        if isinstance(self.store, PgResultStore) and isinstance(identifier, str):
            try:
                manifest = self.store.warehouse_manifest(identifier, version)
            except SQLAlchemyError:
                pass
        source = warehouse_source_metadata(manifest or {})
        metadata = {**metadata, **source}
        if metadata.get("validation_kind") == "retrospective_split" and "limitations" in result:
            result = {**result, "limitations": split_source_limitations(result["limitations"], source)}
        if "summary" in result:
            benchmark = metadata.get("benchmark")
            if not (isinstance(benchmark, dict) and benchmark.get("series_sha256")):
                metadata["benchmark_name"] = snapshot_benchmark_name(source, "000300.SH")
            return {
                **result,
                "metadata": metadata,
                "summary": {**result["summary"], "is_synthetic": source["is_synthetic"]},
            }
        return {**result, "metadata": metadata}

    def get(self, category: str, identifier: str) -> dict:
        try:
            if isinstance(self.store, PgResultStore):
                result = self.store.get(category, identifier, hydrate=False, public=True)
            else:
                result = self.store.get(category, identifier, hydrate=False)
            if not isinstance(result, dict) or not isinstance(result.get("metadata"), dict):
                raise ValueError("Invalid artifact")
            if category == "backtests" and not isinstance(result.get("summary"), dict):
                raise ValueError("Invalid backtest")
            target = "summary" if category == "backtests" else "metadata"
            if category == "backtests":
                stored_id = result["summary"].get("id")
                if stored_id is not None and stored_id != identifier:
                    raise HTTPException(409, "保存的回测编号与所选记录不一致，请重新运行该配置")
            result[target] = {**result[target], "id": identifier}
            return result
        except FileNotFoundError:
            raise HTTPException(404, "结果不存在，请先生成研究结果") from None
        except ValueError:
            try:
                exists = self.store.exists(category, identifier)
            except (FileNotFoundError, ValueError):
                exists = False
            detail = "结果文件损坏或格式异常，请重新运行该配置" if exists else "结果不存在，请先生成研究结果"
            raise HTTPException(409 if exists else 404, detail) from None


def page(items: list, offset: int, limit: int) -> dict:
    """Return the stable pagination envelope used by result tables."""
    return {
        "items": items[offset : offset + limit],
        "total": len(items),
        "offset": offset,
        "limit": limit,
    }


def factor_metadata(result: dict) -> dict:
    """Remove large date-indexed diagnostics from factor list responses."""
    metadata = dict(result["metadata"])
    if metadata.get("source_label") and isinstance(name := metadata.get("name"), str):
        metadata["name"] = factor_source_name(name, metadata)
    metadata.pop("industry_coverage_by_date", None)
    metadata.pop("allocation", None)
    if result.get("tables"):
        for key in [
            "membership_by_execution_date",
            "coverage_by_date",
            "availability_by_date",
            "lifecycle_exclusions",
            "industry_coverage_by_date",
        ]:
            metadata.pop(key, None)
    return metadata
