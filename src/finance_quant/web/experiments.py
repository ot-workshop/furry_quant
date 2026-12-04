"""Experiment catalogue and immutable export routes."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse, PlainTextResponse

from finance_quant.data.snapshot_sources import is_synthetic_snapshot, snapshot_source, snapshot_source_label
from finance_quant.research.experiments import experiment_markdown
from finance_quant.web.artifacts import ArtifactReader


def experiment_router(store) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    artifacts = ArtifactReader(store)

    @router.get("/experiments")
    def experiments():
        items = [result["metadata"] for result in store.list("experiments")]
        items.sort(key=lambda row: row["created_at"], reverse=True)
        return {"items": items, "total": len(items)}

    @router.get("/experiments/{run_id}")
    def experiment(run_id: str):
        result = read_experiment(run_id)
        metadata = result["metadata"]
        if (
            metadata.get("validation_kind") == "retrospective_split"
            and not result.get("shared_parameters", {}).get("universe")
            and "source_label" not in metadata
        ):
            manifest = artifacts.snapshot_manifest(metadata)
            if manifest is not None and manifest.get("files") == metadata.get("provenance", {}).get("data_checksums"):
                metadata.update(
                    source=snapshot_source(manifest),
                    source_label=snapshot_source_label(manifest),
                    is_synthetic=is_synthetic_snapshot(manifest),
                )
        return result

    def read_experiment(run_id):
        return artifacts.with_warehouse_source(artifacts.get("experiments", run_id))

    @router.get("/experiments/{run_id}/download")
    def download_experiment(run_id: str):
        return JSONResponse(
            read_experiment(run_id),
            headers={"Content-Disposition": f'attachment; filename="{run_id}.json"'},
        )

    @router.get("/experiments/{run_id}/report")
    def download_experiment_report(run_id: str):
        report = experiment_markdown(read_experiment(run_id))
        return PlainTextResponse(
            report,
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{run_id}.md"'},
        )

    return router
