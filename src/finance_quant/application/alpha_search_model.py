"""Run the pinned Transformer in its CPU or CUDA environment."""

from __future__ import annotations

import json
import os
import subprocess
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from finance_quant.checksums import canonical_json_sha256, file_sha256
from finance_quant.research import alpha_formula_grammar
from finance_quant.research.alpha_formula_grammar import FormulaGrammar
from finance_quant.research.factor_expression import parse_expression

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "transformer_cpu"
SEARCH_WORKER = SCRIPTS / "search_worker.py"
GRAMMAR_PATH = Path(alpha_formula_grammar.__file__).resolve()
TORCH_VERSION = "2.7.1+cpu"
CUDA_TORCH_VERSION = "2.7.1+cu128"
DEVICES = ("cpu", "cuda")


def _model_python(device):
    key = "FINANCE_QUANT_ALPHA_CUDA_PYTHON" if device == "cuda" else "FINANCE_QUANT_ALPHA_MODEL_PYTHON"
    default = "/opt/alpha-cuda/bin/python" if device == "cuda" else "/opt/alpha-model/bin/python"
    if configured := os.environ.get(key):
        path = Path(configured)
        return path if path.is_absolute() and path.is_file() else None
    project = SCRIPTS.with_name("transformer_cuda") if device == "cuda" else SCRIPTS
    executable = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return next((path for path in (project / ".venv" / executable, Path(default)) if path.is_file()), None)


@lru_cache(maxsize=8)
def _cuda_available(python, _visible_devices, _probe_period):
    script = (
        "import torch; "
        f"assert torch.__version__ == {CUDA_TORCH_VERSION!r} and torch.cuda.is_available(); "
        "assert (torch.ones(1, device='cuda') + 1).item() == 2"
    )
    try:
        return (
            subprocess.run(
                [str(python), "-I", "-c", script], capture_output=True, env=_environment(), timeout=20
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def transformer_binding(device="cpu"):
    if device not in DEVICES:
        return None
    python = _model_python(device)
    protocol = SCRIPTS / "protocol.py"
    if python is None or not SEARCH_WORKER.is_file() or not protocol.is_file():
        return None
    if device == "cuda" and not _cuda_available(python, os.environ.get("CUDA_VISIBLE_DEVICES"), int(monotonic() // 60)):
        return None
    return {
        "engine": "transformer-policy-v3",
        "torch": CUDA_TORCH_VERSION if device == "cuda" else TORCH_VERSION,
        "device": device,
        "worker_sha256": file_sha256(SEARCH_WORKER),
        "protocol_sha256": file_sha256(protocol),
        "grammar": "bounded-prefix-with-seeds-v2",
        "grammar_sha256": file_sha256(GRAMMAR_PATH),
        "initialization": "seeded_random",
        "training": "reinforce",
    }


class _Proposer:
    def __init__(self, process, grammar, cancelled):
        self.process = process
        self.grammar = grammar
        self.cancelled = cancelled
        self.initial_weights_sha256 = None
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
        return {
            "expression": self.grammar.decode(proposed["tokens"]),
            "operator": "transformer",
            "model_evidence": {
                **proposed,
                "initial_weights_sha256": self.initial_weights_sha256,
                "response_sha256": canonical_json_sha256(proposed),
            },
        }

    def observe(self, reward, *, deadline):
        if reward is not None:
            reward = max(-1.0, min(1.0, reward))
        return self.call({"action": "feedback", "reward": reward}, deadline)

    def propose_batch(self, size, *, deadline):
        return self.call({"action": "propose_batch", "size": size}, deadline)["tokens"]

    def condition_on_seeds(self, rewards, *, deadline):
        return self.call({"action": "seed_priors", "rewards": rewards}, deadline)["seed_priors"]

    def observe_batch(self, rewards, *, deadline):
        return self.call({"action": "feedback_batch", "rewards": rewards}, deadline)

    def state(self, *, deadline):
        return self.call({"action": "state"}, deadline)

    def checkpoint(self, *, deadline):
        return self.call({"action": "checkpoint"}, deadline)["checkpoint"]

    def restore(self, checkpoint, *, deadline):
        return self.call({"action": "restore", "checkpoint": checkpoint}, deadline)


def _environment():
    env = {
        key: os.environ[key]
        for key in ("PATH", "SystemRoot", "TEMP", "TMP", "LD_LIBRARY_PATH", "CUDA_VISIBLE_DEVICES")
        if key in os.environ
    }
    env.update(
        {key: "1" for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")}
    )
    env["CUBLAS_WORKSPACE_CONFIG"] = ":4096:8"
    return env


@contextmanager
def transformer_proposer(plan, horizon, fold, deadline, *, cancelled=lambda: False):
    model = plan.get("model") or {}
    device = model.get("device", "cpu")
    python = _model_python(device)
    if python is None:
        raise RuntimeError(f"Transformer environment is unavailable for {device}")
    seed = 20261200 + fold + 10 * plan["horizon_ids"].index(horizon)
    configured = plan.get("seed_overrides", {}).get(f"{horizon}:{fold}", plan["seeds"]) if plan.get("training") else []
    seed_trees = [parse_expression(expression).as_list() for expression in configured]
    grammar = FormulaGrammar(plan["field_names"], seed_trees)
    with subprocess.Popen(
        [
            str(python),
            "-I",
            "-u",
            "-c",
            "import runpy,sys; sys.path[:0]=[sys.argv.pop(1),sys.argv.pop(1)]; "
            "runpy.run_path(sys.argv.pop(1),run_name='__main__')",
            str(SCRIPTS),
            str(GRAMMAR_PATH.parent),
            str(SEARCH_WORKER),
            str(seed),
            json.dumps(plan["field_names"]),
            device,
            json.dumps(seed_trees),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        env=_environment(),
    ) as process:
        proposer = _Proposer(process, grammar, cancelled)
        try:
            ready = proposer.receive(deadline)
            if (
                ready.get("torch") != model.get("torch", TORCH_VERSION)
                or ready.get("seed") != seed
                or ready.get("device", "").split(":")[0] != device
            ):
                raise RuntimeError("Transformer does not match its frozen runtime")
            proposer.runtime = ready
            proposer.initial_weights_sha256 = ready["initial_weights_sha256"]
            yield proposer
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            proposer.reader.join(5)
