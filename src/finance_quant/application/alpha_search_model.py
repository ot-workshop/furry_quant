"""Adapt the pinned CPU model worker to causal web search folds."""

from __future__ import annotations

import json
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from finance_quant.checksums import canonical_json_sha256, file_sha256
from finance_quant.research.factor_expression import FINANCIAL_INPUTS
from finance_quant.research.formula_templates import TEMPLATES

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "transformer_cpu"
TORCH_VERSION = "2.7.1+cpu"


def _model_python():
    configured = os.environ.get("FINANCE_QUANT_ALPHA_MODEL_PYTHON", "/opt/alpha-model/bin/python")
    path = Path(configured)
    return path if path.is_absolute() and path.is_file() else None


def transformer_binding():
    if _model_python() is None or not all((SCRIPTS / name).is_file() for name in ("model_worker.py", "protocol.py")):
        return None
    return {
        "engine": "cpu-transformer-policy-v1",
        "torch": TORCH_VERSION,
        "worker_sha256": file_sha256(SCRIPTS / "model_worker.py"),
        "protocol_sha256": file_sha256(SCRIPTS / "protocol.py"),
        "grammar": "field-aware-three-token-v2",
    }


def _expression(plan, tokens, proposal_index):
    if (
        not isinstance(tokens, list)
        or len(tokens) != 3
        or any(
            type(token) is not int or token not in group
            for token, group in zip(tokens, ((1, 2, 3), (4, 5), (6, 7)), strict=True)
        )
    ):
        raise ValueError("Transformer proposal does not satisfy the token grammar")
    family, window, direction = tokens
    window -= 2
    fields = plan["field_names"]
    field = fields[proposal_index % len(fields)]
    finances = [name for name in fields if name in FINANCIAL_INPUTS]
    template = tuple(TEMPLATES.values())[family - 1]
    expression = template.format(window=window).replace("close", field)
    if field not in FINANCIAL_INPUTS and family in (2, 3) and finances:
        financial = finances[(proposal_index + family - 2) % len(finances)]
        input_term = (
            "ttm_net_profit / total_mv" if financial == "ttm_net_profit" and "total_mv" in fields else financial
        )
        expression = f"({expression}) + ({input_term})"
    if direction == 7:
        expression = f"-({expression})"
    return expression


class _Proposer:
    def __init__(self, process, plan, cancelled):
        self.process = process
        self.plan = plan
        self.cancelled = cancelled
        self.proposal_index = 0
        self.responses: Queue[str | None] = Queue()
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.responses.put(line)
        self.responses.put(None)

    def receive(self, deadline):
        while (remaining := deadline - monotonic()) > 0:
            if self.cancelled():
                raise TimeoutError("Transformer search stopped")
            try:
                response = self.responses.get(timeout=min(remaining, 0.25))
            except Empty:
                continue
            if response is None:
                raise RuntimeError("CPU Transformer exited before its response")
            return json.loads(response)
        raise TimeoutError("CPU Transformer exceeded the search deadline")

    def call(self, command, deadline):
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(command, allow_nan=False) + "\n")
        self.process.stdin.flush()
        return self.receive(deadline)

    def propose(self, slot, previous, *, deadline):
        proposed = self.call({"action": "propose"}, deadline)
        tokens = proposed["tokens"]
        expression = _expression(self.plan, tokens, self.proposal_index)
        self.proposal_index += 1
        return {
            "expression": expression,
            "operator": "transformer",
            "model_evidence": {"tokens": tokens, "response_sha256": canonical_json_sha256(proposed)},
        }

    def observe(self, reward, *, deadline):
        self.call({"action": "feedback", "reward": max(-1.0, min(1.0, reward))}, deadline)


@contextmanager
def transformer_proposer(plan, horizon, fold, deadline, *, cancelled=lambda: False):
    python = _model_python()
    if python is None:
        raise RuntimeError("CPU Transformer is unavailable")
    seed = 20261200 + fold + 10 * plan["horizon_ids"].index(horizon)
    env = {
        key: os.environ[key] for key in ("PATH", "SystemRoot", "TEMP", "TMP", "LD_LIBRARY_PATH") if key in os.environ
    }
    env.update(
        {key: "1" for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")}
    )
    with subprocess.Popen(
        [
            str(python),
            "-I",
            "-u",
            "-c",
            "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_path(sys.argv.pop(1),run_name='__main__')",
            str(SCRIPTS),
            str(SCRIPTS / "model_worker.py"),
            str(seed),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        env=env,
    ) as process:
        proposer = _Proposer(process, plan, cancelled)
        try:
            ready = proposer.receive(deadline)
            if ready.get("torch") != TORCH_VERSION or ready.get("seed") != seed:
                raise RuntimeError("CPU Transformer does not match its frozen version")
            yield proposer
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            proposer.reader.join(5)
