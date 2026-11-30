"""Plan, run and replay a local two-month dynamic factor weighting experiment."""

import argparse
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from filelock import Timeout

from finance_quant.application.monthly_weights import plan_monthly_weights, run_monthly_weights, write_failure
from finance_quant.storage import ResultStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--runs-dir", required=True, type=Path)
    commands = parser.add_subparsers(dest="operation", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--config", required=True, type=Path)
    run = commands.add_parser("run")
    run.add_argument("plan_id")
    replay = commands.add_parser("replay")
    replay.add_argument("plan_id")
    replay.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    store = ResultStore(args.runs_dir)
    output = ResultStore(args.output) if args.operation == "replay" else None
    identifier = getattr(args, "plan_id", None)
    status = "planned"
    digest = None
    try:
        with redirect_stdout(sys.stderr):
            if args.operation == "plan":
                identifier = plan_monthly_weights(args.config, data_root=args.data_root, store=store)
            else:
                result = run_monthly_weights(args.plan_id, data_root=args.data_root, store=store, replay=output)
                digest = result["summary_sha256"]
                status = "succeeded"
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, Timeout) as error:
        # Keep the fresh replay output reserved for successful artifacts.
        try:
            receipt = str(write_failure(store, args.operation, identifier, error))
        except (OSError, ValueError):
            receipt = "failure receipt unavailable"
        print(f"{error} ({receipt})", file=sys.stderr)
        return 1
    print(json.dumps({"plan_id": identifier, "status": status, "summary_sha256": digest}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
