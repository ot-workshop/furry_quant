"""Check all backend modules, including those outside the zero-error mypy targets."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts" / "mypy-baseline.txt"


@lru_cache(maxsize=None)
def source_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8-sig").splitlines()


def collect() -> list[tuple[str, int]]:
    workers = sorted((ROOT / "scripts/transformer_cpu").glob("*.py"))
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--output=json",
            "src/finance_quant",
            *(str(path.relative_to(ROOT)) for path in workers),
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        stdout=subprocess.PIPE,
        encoding="utf-8",
    )
    if result.returncode not in (0, 1):
        raise SystemExit(result.stdout or "mypy did not finish")
    issues = []
    for line in result.stdout.splitlines():
        item = json.loads(line)
        if item["severity"] != "error":
            continue
        path = ROOT / item["file"]
        number = item["line"]
        source = source_lines(path)[number - 1].strip()
        # Moving an unchanged line is fine. Changing a failing statement requires fixing it.
        key = f"{path.relative_to(ROOT).as_posix()} [{item['code']}] {item['message']} | {source}"
        issues.append((key, number))
    if result.returncode and not issues:
        raise SystemExit("mypy failed without reporting any diagnostics")
    return issues


def check(issues: list[tuple[str, int]], baseline: list[str]) -> int:
    outstanding = Counter(baseline)
    added = 0
    for key, number in issues:
        if outstanding[key]:
            outstanding[key] -= 1
        else:
            print(f"New mypy error (line {number}): {key}")
            added += 1
    for key in outstanding.elements():
        print(f"Remove resolved entry from {BASELINE.name}: {key}")
    print(f"mypy: {len(issues)} errors, {added} new, {outstanding.total()} stale baseline entries")
    return int(bool(added or outstanding.total()))


if __name__ == "__main__":
    sys.exit(check(collect(), BASELINE.read_text(encoding="utf-8").splitlines()))
