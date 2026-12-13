"""Task submission facade used by the HTTP API.

Execution always happens in the separate PostgreSQL worker (``finance_quant.server worker``).
The API only validates requests and records them in the injected task store.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from finance_quant.application.experiment_references import REFERENCE_KEY, capture_experiment_references
from finance_quant.application.experiment_tasks import (
    experiment_total,
    validate_experiment_document,
    validate_experiment_submission_fields,
    validate_selection_reference,
)
from finance_quant.application.mixed_research import (
    has_saved_formulas,
    submit_formula_experiment,
    submit_mixed_research,
)
from finance_quant.application.monthly_weight_tasks import LABEL as MONTHLY_LABEL
from finance_quant.application.research_requests import lookup_snapshot_meta, validate_request
from finance_quant.configuration import _normalize_codes
from finance_quant.data.execution_universe import validate_snapshot_pool
from finance_quant.task_contracts import DYNAMIC_WEIGHT_MODE, MONTHLY_WEIGHT_MODE, TaskStore
from finance_quant.task_contracts import TaskConflict as TaskConflict


class TaskService:
    def __init__(self, runs_root: Path, data_root: Path, *, task_store: TaskStore):
        self.runs_root, self.data_root = Path(runs_root).resolve(), Path(data_root).resolve()
        self.store = task_store

    def start(self) -> None:
        self.store.initialize()

    def close(self) -> None:
        """The API owns no worker resources."""

    def submit(self, document: dict, key: str) -> dict[str, Any]:
        if isinstance(document, dict) and document.get("weight_mode") in (MONTHLY_WEIGHT_MODE, DYNAMIC_WEIGHT_MODE):
            if document["weight_mode"] == MONTHLY_WEIGHT_MODE:
                document = {"name": MONTHLY_LABEL, **document}
            replay = self.store.find_research_replay(document, key)
            if replay is not None:
                return replay
            raise ValueError("旧版调权任务仅支持查看，请在新建研究中选择动态权重")
        if has_saved_formulas(document):
            return submit_mixed_research(self, document, key)
        request, execution = validate_request(document, self.data_root, self.runs_root, defer_scoring=True)
        return self.store.create(request, execution, key)

    def submit_experiment(self, document: dict, key: str, *, result_store=None) -> dict[str, Any]:

        # A replayed submission is answered first: if the caller's first response was lost
        # and the snapshot it froze has since moved or been quarantined, the same key with the
        # same document must still return the original task instead of failing on the lookup.
        replay = self.store.find_experiment_replay(document, key)
        if replay is not None:
            return replay

        plan = document.get("plan") if isinstance(document, dict) else None
        items = plan.get("candidates") if isinstance(plan, dict) else None
        if isinstance(items, list) and any(has_saved_formulas(item) for item in items):
            return submit_formula_experiment(self, document, key, self._prepare_experiment)
        execution, total = self._prepare_experiment(document)
        return self.store.create_experiment(document, execution, key, total=total)

    def _prepare_experiment(self, document, bound=None):
        # Cheap checks only: the expensive validation runs in the worker's prepare stage,
        # so a comparison submission returns as soon as it is queued.
        plan = validate_experiment_document(document, bound_factors=bound)
        validate_experiment_submission_fields(document, plan)
        validate_selection_reference(document, plan)
        execution = {
            "prepare_state": "pending",
            "candidates": [candidate.id for candidate in plan.candidates],
        }
        if document["data"].get("mode") == "snapshot":
            # Freeze the snapshot the caller picked, reading only its manifest: the worker
            # re-checks these fields before it touches any market data.
            relative_dir, manifest, manifest_sha256 = lookup_snapshot_meta(
                self.data_root, document["data"]["snapshot_id"]
            )
            if bound or "codes" in manifest:
                validate_snapshot_pool(_normalize_codes(document["data"]["codes"]), manifest, fixed=bool(bound))
            execution.update(
                snapshot_dir=relative_dir.as_posix(),
                data_version=manifest["id"],
                files=manifest["files"],
                manifest_sha256=manifest_sha256,
            )
        execution[REFERENCE_KEY] = capture_experiment_references(document, plan, self.data_root)
        return execution, experiment_total(document)
