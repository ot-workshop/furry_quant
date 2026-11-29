"""Plan, run and replay a local synthetic capacity experiment."""

import argparse
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from finance_quant.application.capacity_experiment import plan_capacity, run_capacity, write_failure
from finance_quant.storage import ResultStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--runs-dir", required=True, type=Path)
    commands = parser.add_subparsers(dest="operation", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--config", required=True, type=Path)
    run = commands.add_parser("run")
    run.add_argument("capacity_id")
    replay = commands.add_parser("replay")
    replay.add_argument("capacity_id")
    replay.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    store = ResultStore(args.runs_dir)
    output = ResultStore(args.output) if args.operation == "replay" else None
    identifier = getattr(args, "capacity_id", None)
    status = "planned"
    summary = None
    try:
        with redirect_stdout(sys.stderr):
            if args.operation == "plan":
                identifier = plan_capacity(args.config, data_root=args.data_root, store=store)
            else:
                result = run_capacity(args.capacity_id, data_root=args.data_root, store=store, replay=output)
                status, summary = result["status"], result["summary_sha256"]
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        try:
            failure = str(write_failure(output or store, args.operation, identifier, error))
        except (OSError, ValueError):
            failure = "failure receipt unavailable"
        print(f"{error} ({failure})", file=sys.stderr)
        return 1
    print(json.dumps({"capacity_id": identifier, "status": status, "summary_sha256": summary}))
    return 0 if status in {"planned", "succeeded"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
