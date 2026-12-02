"""Write the build version and full checked-out revision as workflow outputs."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# This module only needs the standard library on the build runner.
PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from finance_quant.web.version import RELEASE_TAG


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True, help="Build trigger, such as push or workflow_dispatch")
    parser.add_argument("--ref", required=True, help="Build ref, such as refs/heads/master or refs/tags/v1.2.3")
    options = parser.parse_args()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD^{commit}"], cwd=PROJECT, text=True).strip()
    tag = options.ref.removeprefix("refs/tags/")
    version = "development"
    if options.event == "push" and options.ref.startswith("refs/tags/") and RELEASE_TAG.fullmatch(tag):
        version = tag
    publish_latest = str(version != "development" and "-" not in version).lower()
    print(f"version={version}\nchecked_sha={revision}\npublish_latest={publish_latest}")


if __name__ == "__main__":
    main()
