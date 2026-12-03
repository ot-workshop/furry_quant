"""Create the deterministic local monthly factor weights fixture."""

import argparse
from pathlib import Path

from finance_quant.application.monthly_weights_sample import SCENARIOS
from finance_quant.application.monthly_weights_sample import create_fixture as create_fixture

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scenario", choices=SCENARIOS, default="baseline")
    args = parser.parse_args()
    data, request = create_fixture(args.directory, args.scenario)
    print(f"data root: {data}\nplan request: {request}")
