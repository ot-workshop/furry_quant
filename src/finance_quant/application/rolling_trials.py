"""Immutable validation-slot receipts for the local two-fold rolling experiment."""

from __future__ import annotations

from collections import defaultdict

from finance_quant.application.manual_formula import ManualFormulaError
from finance_quant.checksums import canonical_json_sha256


class TrialBudgetError(ManualFormulaError):
    def __init__(self, required: int, available: int, *, enumeration=None):
        super().__init__(
            "budget",
            "insufficient_trial_budget",
            f"Validation trial budget requires {required} slots, {available} available.",
        )
        self.required = required
        self.available = available
        self.enumeration = enumeration


def trial_budget(available, formula_ids, fold_count, *, enumeration=None):
    if type(available) is not int or available < 0:
        raise ValueError("Trial budget must be a nonnegative integer")
    slots = [{"fold": index, "formula_id": key} for index in range(1, fold_count + 1) for key in formula_ids]
    if available < len(slots):
        raise TrialBudgetError(len(slots), available, enumeration=enumeration)
    return {
        "unit": "formula_version_per_validation_fold",
        "available": available,
        "required": len(slots),
        "slots": slots,
    }


class TrialJournal:
    """One start marker and one immutable outcome per reserved slot, under the rolling lock."""

    def __init__(self, store, identifier, budget):
        self.store = store
        self.identifier = identifier
        self.budget = budget
        self.slots = defaultdict(list)
        for slot in budget["slots"]:
            self.slots[slot["fold"]].append(slot)

    def read(self, name):
        try:
            return self.store.read_experiment_record(self.identifier, name)
        except FileNotFoundError:
            return None

    def publish(self, name, payload):
        return self.store.publish_experiment_record(self.identifier, name, payload)

    def start(self):
        self.publish("trial-run", {"rolling_id": self.identifier, "budget_sha256": canonical_json_sha256(self.budget)})

    def _slot(self, index, candidate):
        name = f"trial-{index}-{candidate}"
        slot = self.slots[index][candidate - 1]
        return name, {"rolling_id": self.identifier, **slot}

    def state(self, index, candidate):
        name, identity = self._slot(index, candidate)
        started = self.read(name + "-started")
        outcome = self.read(name)
        if (started is not None and started != identity) or (started is None and outcome is not None):
            raise ValueError("Candidate start marker does not match the reserved slot")
        if outcome is not None:
            payload = outcome["record"]
            status = payload["status"]
            reasons = {
                "evaluated": None,
                "failed": "candidate_execution_failed",
                "interrupted": "candidate_execution_interrupted",
            }
            if (
                outcome != {**identity, "record": payload, "sha256": self._checkpoint_sha(identity, payload)}
                or set(payload) != {"status", "reason", "scores"}
                or status not in reasons
                or payload["reason"] != reasons[status]
                or (not isinstance(payload["scores"], list) if status == "evaluated" else payload["scores"] is not None)
            ):
                raise ValueError("Candidate checkpoint is invalid")
        return started is not None, outcome

    @staticmethod
    def _checkpoint_sha(identity, record):
        # The experiment ID binds the full snapshot. The checkpoint digest binds the
        # decision coordinates and content so they can be compared across snapshots.
        return canonical_json_sha256({"fold": identity["fold"], "formula_id": identity["formula_id"], **record})

    def _finish(self, index, candidate, status, reason, scores=None):
        name, identity = self._slot(index, candidate)
        record = {"status": status, "reason": reason, "scores": scores}
        outcome = {**identity, "record": record, "sha256": self._checkpoint_sha(identity, record)}
        self.publish(name, outcome)
        return outcome

    def evaluate(self, index, candidate, compute, original=None):
        name, identity = self._slot(index, candidate)
        started, outcome = self.state(index, candidate)
        if outcome is not None:
            return outcome
        if started:
            return self._finish(index, candidate, "interrupted", "candidate_execution_interrupted")
        self.publish(name + "-started", identity)
        if original is not None and original["record"]["status"] in {"failed", "interrupted"}:
            # A replay carries the sealed failure and recomputes the successful candidates.
            self.publish(name, original)
            return original
        try:
            scores = [[day, stock, score] for (day, stock), score in sorted(compute().items())]
        except Exception:
            self._finish(index, candidate, "failed", "candidate_execution_failed")
            raise
        return self._finish(index, candidate, "evaluated", None, scores)

    def summary(self):
        run = self.read("trial-run")
        if run is not None and run != {
            "rolling_id": self.identifier,
            "budget_sha256": canonical_json_sha256(self.budget),
        }:
            raise ValueError("Candidate run marker does not match the plan budget")
        rows = []
        for index, slots in self.slots.items():
            fold = self.read(f"selection-{index}")
            for candidate, slot in enumerate(slots, 1):
                rows.append(self._summarize_slot(run, fold, index, candidate, slot))
        return {"budget": self.budget, "candidates": rows}

    def _summarize_slot(self, run, fold, index, candidate, slot):
        started, outcome = self.state(index, candidate)
        if run is None and (started or fold is not None):
            raise ValueError("Candidate records lack a run marker")
        row = {**slot, "checkpoint_sha256": None, "mean_rank_ic": None, "common_valid_dates": None}
        if outcome is None:
            if fold is not None:
                raise ValueError("A sealed choice is missing a candidate checkpoint")
            status = "interrupted" if started else "not_executed"
            reason = (
                "candidate_execution_interrupted"
                if started
                else "run_interrupted_before_candidate"
                if run is not None
                else "awaiting_execution"
            )
        else:
            row["checkpoint_sha256"] = outcome["sha256"]
            status, reason = outcome["record"]["status"], outcome["record"]["reason"]
            if status == "evaluated":
                if fold is None:
                    reason = "awaiting_common_selection"
                else:
                    choice = fold["choice"]
                    key = slot["formula_id"]
                    row["mean_rank_ic"] = choice["mean_rank_ic"][key]
                    row["common_valid_dates"] = len(choice["valid_dates"])
                    if choice["winner"] == key:
                        status, reason = "selected", "highest_common_rank_ic_then_formula_id"
                    elif choice["winner"] is not None:
                        status, reason = "not_selected", "ranked_behind_winner"
                    elif choice["reason"] == "insufficient_common_rank_ic_dates":
                        status, reason = "insufficient_samples", choice["reason"]
                    else:
                        status, reason = "not_selected", choice["reason"]
        return {**row, "status": status, "reason": reason}
