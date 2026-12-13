"""Check the same CPU model and tensor handshake as training preflight."""

from finance_quant.alpha_lab.config import Plan
from finance_quant.alpha_lab.policy import probe_policy


def main():
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": "cpu-probe", "fields": ["close", "open"]},
            "training": {"device": "cpu", "vocabulary": "constants-v1"},
            "periods": {"train": ["2020-01-02", "2020-12-31"], "validation": ["2021-01-04", "2021-12-31"]},
        }
    )
    result = probe_policy(plan, None, (plan.training.context_tokens, 10))
    print("AlphaGPT", result["device"], result["parameters"], "parameters")


if __name__ == "__main__":
    main()
