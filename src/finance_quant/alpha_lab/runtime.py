"""CPU and CUDA runtime discovery for training and preflight."""

import os
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "transformer_cpu"


def _model_python(device):
    key = "FINANCE_QUANT_ALPHA_CUDA_PYTHON" if device == "cuda" else "FINANCE_QUANT_ALPHA_MODEL_PYTHON"
    default = "/opt/alpha-cuda/bin/python" if device == "cuda" else "/opt/alpha-model/bin/python"
    if configured := os.environ.get(key):
        path = Path(configured)
        return path if path.is_absolute() and path.is_file() else None
    project = SCRIPTS.with_name("transformer_cuda") if device == "cuda" else SCRIPTS
    executable = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return next((path for path in (project / ".venv" / executable, Path(default)) if path.is_file()), None)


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
