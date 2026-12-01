"""Causal CPU Transformer with a masked three-token formula grammar."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from time import perf_counter_ns

import torch
from protocol import ARCHITECTURE, TOKEN_GROUPS, TORCH_VERSION
from torch import nn
from torch.distributions import Categorical


class Policy(nn.Module):
    def __init__(self):
        super().__init__()
        arch = ARCHITECTURE
        width = arch["width"]
        self.token = nn.Embedding(8, width)
        self.position = nn.Embedding(len(TOKEN_GROUPS), width)
        layer = nn.TransformerEncoderLayer(
            d_model=width,
            nhead=arch["heads"],
            dim_feedforward=arch["feedforward"],
            dropout=arch["dropout"],
            batch_first=True,
        )
        self.encoder = nn.TransformerEncoder(layer, arch["layers"], enable_nested_tensor=False)
        self.output = nn.Linear(width, 8)

    def forward(self, prefix):
        position = torch.arange(len(prefix))
        inputs = self.token(torch.tensor(prefix)) + self.position(position)
        mask = nn.Transformer.generate_square_subsequent_mask(len(prefix))
        return self.output(self.encoder(inputs[None], mask=mask, is_causal=True)[0, -1])

    def propose(self):
        prefix, probabilities = [0], []
        for allowed in TOKEN_GROUPS:
            distribution = Categorical(logits=self(prefix)[list(allowed)])
            action = distribution.sample()
            prefix.append(allowed[action.item()])
            probabilities.append(distribution.log_prob(action))
        return prefix[1:], torch.stack(probabilities).sum()


def weights(policy):
    return {name: tensor.detach().tolist() for name, tensor in sorted(policy.state_dict().items())}


def digest(state):
    encoded = json.dumps(state, separators=(",", ":"), allow_nan=False, sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def emit(payload, started):
    print(json.dumps({**payload, "elapsed_ns": perf_counter_ns() - started}, allow_nan=False), flush=True)


def main(seed):
    if torch.__version__ != TORCH_VERSION:
        raise ValueError(f"Expected {TORCH_VERSION}, received {torch.__version__}")
    started = perf_counter_ns()
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    torch.manual_seed(seed)
    policy = Policy()
    optimizer = torch.optim.AdamW(policy.parameters(), lr=ARCHITECTURE["lr"])
    initial = digest(weights(policy))
    pending = None
    updates = 0
    emit({"torch": str(torch.__version__), "seed": seed, "initial_weights_sha256": initial}, started)
    for line in sys.stdin:
        started = perf_counter_ns()
        request = json.loads(line)
        if request == {"action": "propose"} and pending is None:
            proposal, pending = policy.propose()
            emit({"tokens": proposal}, started)
        elif set(request) == {"action", "reward"} and request["action"] == "feedback" and pending is not None:
            reward = request["reward"]
            if type(reward) not in (int, float) or not math.isfinite(reward) or not -1 <= reward <= 1:
                raise ValueError("Invalid training reward")
            optimizer.zero_grad(set_to_none=True)
            loss = -pending * reward
            loss.backward()
            optimizer.step()
            updates += 1
            pending = None
            emit({"loss": float(loss.detach())}, started)
        elif request == {"action": "seal"}:
            state = weights(policy)
            emit({"weights": state, "weights_sha256": digest(state), "updates": updates}, started)
            return
        else:
            raise ValueError("Unexpected model protocol message")


if __name__ == "__main__":
    main(int(sys.argv[1]))
