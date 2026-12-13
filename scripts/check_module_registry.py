"""Verify registered public entry points and links without importing application code."""

from __future__ import annotations

import ast
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = Path("docs/module-registry.md")
ENTRY = re.compile(r"\[`(\w+)`\]\(\.\./(src/finance_quant/[\w/]+\.py)\)")
LINK = re.compile(r"\]\(([^)#]+)(?:#[^)]*)?\)")
REQUIRED = {
    "freeze_market_snapshot",
    "calculate_factor_values",
    "calculate_performance",
    "run_qlib",
    "TaskService",
    "execute_training",
    "freeze_candidates",
    "save_frozen_candidates",
    "mutate_seeds",
    "submit_alpha_lab",
    "bound_candidates",
    "candidate_evidence",
    "project_bound_snapshot",
    "daily_nav",
    "fit_weight_schedule",
}


def check(root: Path) -> list[str]:
    document = root / REGISTRY
    text = document.read_text(encoding="utf-8")
    errors = []
    for link in LINK.findall(text):
        if "://" not in link and not (document.parent / link).is_file():
            errors.append(f"Missing file linked from {REGISTRY}: {link}")
    entries = ENTRY.findall(text)
    names = {name for name, _ in entries}
    for missing in sorted(REQUIRED - names):
        errors.append(f"Missing registry entry: {missing}")
    if len(names) != len(entries):
        errors.append("Register each Python entry point only once")
    definitions: dict[str, list[str]] = defaultdict(list)
    for path in sorted((root / "src/finance_quant").rglob("*.py")):
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names:
                definitions[node.name].append(path.relative_to(root).as_posix())
    for name, expected in entries:
        if definitions[name] != [expected]:
            errors.append(f"{name} must be defined only in {expected}. Found {definitions[name]}")
    return errors


if __name__ == "__main__":
    problems = check(ROOT)
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(f"Module registry verified: {REGISTRY}")
    sys.exit(bool(problems))
