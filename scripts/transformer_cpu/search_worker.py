"""Train the online AlphaGPT policy on rewards received from the A-share worker."""

import base64
import hashlib
import io
import json
import math
import sys

import torch
from alpha_formula_grammar import MAX_TOKENS, FormulaGrammar
from protocol import ARCHITECTURE, TORCH_VERSION
from torch import nn
from torch.distributions import Categorical

BASELINE_RATE = 0.2
INVALID_ADVANTAGE = -1.0


class FormulaPolicy(nn.Module):
    def __init__(self, grammar):
        super().__init__()
        self.grammar = grammar
        width = ARCHITECTURE["width"]
        vocabulary_size = len(grammar.vocabulary)
        self.token = nn.Embedding(vocabulary_size, width)
        self.position = nn.Embedding(MAX_TOKENS, width)
        layer = nn.TransformerEncoderLayer(
            width, ARCHITECTURE["heads"], ARCHITECTURE["feedforward"], ARCHITECTURE["dropout"], batch_first=True
        )
        self.encoder = nn.TransformerEncoder(layer, ARCHITECTURE["layers"], enable_nested_tensor=False)
        self.output = nn.Linear(width, vocabulary_size)
        self.register_buffer("seed_prior", torch.zeros(vocabulary_size), persistent=False)

    def condition_on_seeds(self, rewards):
        self.seed_prior[self.grammar.seed_offset :] = torch.tensor(
            [2 * (-1 if reward is None else reward) for reward in rewards], device=self.seed_prior.device
        )

    def forward(self, prefix):
        length = prefix.shape[1]
        inputs = self.token(prefix) + self.position(torch.arange(length, device=prefix.device))
        mask = nn.Transformer.generate_square_subsequent_mask(length, device=prefix.device)
        return self.output(self.encoder(inputs, mask=mask, is_causal=True)[:, -1])

    def sample(self, size):
        device = self.token.weight.device
        arity = torch.tensor([arity for _, arity, _ in self.grammar.vocabulary], device=device)
        tokens = torch.zeros((size, 1), dtype=torch.long, device=device)
        open_slots = torch.ones(size, dtype=torch.long, device=device)
        log_probs = []
        for length in range(MAX_TOKENS):
            active = open_slots > 0
            allowed = (open_slots[:, None] - 1 + arity <= MAX_TOKENS - length - 1) & active[:, None]
            if length == 0:
                allowed &= arity > 0
            allowed[:, 0] = ~active
            distribution = Categorical(logits=(self(tokens) + self.seed_prior).masked_fill(~allowed, -torch.inf))
            action = distribution.sample()
            log_probs.append(distribution.log_prob(action))
            tokens = torch.cat((tokens, action[:, None]), dim=1)
            open_slots += torch.where(active, arity[action] - 1, 0)
        return [list(filter(None, row)) for row in tokens[:, 1:].tolist()], torch.stack(log_probs).sum(dim=0)


def weights_digest(policy):
    state = {key: tensor.tolist() for key, tensor in policy.state_dict().items()}
    payload = json.dumps(state, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def emit(**payload):
    print(json.dumps(payload, allow_nan=False), flush=True)


def main(seed, fields, device_name="cpu", seed_trees=()):
    expected = TORCH_VERSION if device_name == "cpu" else "2.7.1+cu128"
    if torch.__version__ != expected:
        raise ValueError(f"Expected {expected}, received {torch.__version__}")
    device = torch.device(device_name)
    if device.type == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    torch.manual_seed(seed)
    policy = FormulaPolicy(FormulaGrammar(fields, seed_trees)).to(device)
    optimizer = torch.optim.AdamW(policy.parameters(), lr=ARCHITECTURE["lr"])
    baseline, updates = 0.0, 0
    pending = None
    weights_sha256 = weights_digest(policy)
    emit(
        torch=str(torch.__version__),
        seed=seed,
        initial_weights_sha256=weights_sha256,
        device=str(policy.token.weight.device),
        device_name=torch.cuda.get_device_name(device) if device.type == "cuda" else "CPU",
    )
    for line in sys.stdin:
        request = json.loads(line)
        if (
            set(request) == {"action", "checkpoint"}
            and request["action"] == "restore"
            and not updates
            and pending is None
        ):
            payload = io.BytesIO(base64.b64decode(request["checkpoint"], validate=True))
            state = torch.load(payload, map_location="cpu", weights_only=True)
            policy.load_state_dict(state["policy"])
            optimizer.load_state_dict(state["optimizer"])
            torch.set_rng_state(state["rng"])
            if device.type == "cuda" and state["cuda_rng"] is not None:
                torch.cuda.set_rng_state(state["cuda_rng"], device)
            updates = state["updates"]
            baseline = state["baseline"]
            weights_sha256 = weights_digest(policy)
            emit(updates=updates, weights_sha256=weights_sha256)
        elif request == {"action": "checkpoint"} and pending is None:
            payload = io.BytesIO()
            torch.save(
                {
                    "policy": policy.state_dict(),
                    "optimizer": optimizer.state_dict(),
                    "rng": torch.get_rng_state(),
                    "cuda_rng": torch.cuda.get_rng_state(device) if device.type == "cuda" else None,
                    "updates": updates,
                    "baseline": baseline,
                },
                payload,
            )
            emit(checkpoint=base64.b64encode(payload.getvalue()).decode("ascii"))
        elif (
            set(request) == {"action", "rewards"}
            and request["action"] == "seed_priors"
            and updates == 0
            and pending is None
        ):
            rewards = request["rewards"]
            if len(rewards) != policy.grammar.seed_count or any(
                value is not None and (type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 1)
                for value in rewards
            ):
                raise ValueError("Invalid Transformer seed rewards")
            policy.condition_on_seeds(rewards)
            emit(seed_priors=policy.seed_prior[policy.grammar.seed_offset :].tolist())
        elif request == {"action": "propose"} and pending is None:
            tokens, pending = policy.sample(1)
            pending = pending[0]
            emit(tokens=tokens[0], updates_before=updates, weights_sha256=weights_sha256)
        elif set(request) == {"action", "size"} and request["action"] == "propose_batch" and pending is None:
            size = request["size"]
            if type(size) is not int or not 1 <= size <= 8192:
                raise ValueError("Invalid batch size")
            tokens, pending = policy.sample(size)
            emit(tokens=tokens, updates_before=updates)
        elif set(request) == {"action", "rewards"} and request["action"] == "feedback_batch" and pending is not None:
            rewards = request["rewards"]
            if (
                pending.ndim != 1
                or len(rewards) != len(pending)
                or any(type(r) not in (int, float) or not math.isfinite(r) or abs(r) > 1 for r in rewards)
            ):
                raise ValueError("Invalid batch rewards")
            received = torch.tensor(rewards, dtype=pending.dtype, device=device)
            mean = received.mean()
            loss = -(pending * (received - mean)).mean()
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            optimizer.step()
            updates += 1
            pending = None
            emit(
                updates=updates,
                reward_mean=float(mean),
                loss=float(loss.detach()),
                parameter_device=str(policy.token.weight.device),
                gradient_device=str(policy.output.weight.grad.device),
                peak_cuda_bytes=torch.cuda.max_memory_allocated(device) if device.type == "cuda" else 0,
            )
        elif request == {"action": "state"} and pending is None:
            emit(updates=updates, weights_sha256=weights_digest(policy))
        elif set(request) == {"action", "reward"} and request["action"] == "feedback" and pending is not None:
            reward = request["reward"]
            if reward is not None and (
                type(reward) not in (int, float) or not math.isfinite(reward) or abs(reward) > 1
            ):
                raise ValueError("Invalid training reward")
            advantage = INVALID_ADVANTAGE if reward is None else reward - baseline
            loss = -pending * advantage
            if advantage != 0:
                optimizer.zero_grad(set_to_none=True)
                loss.backward()
                optimizer.step()
                updates += 1
                weights_sha256 = weights_digest(policy)
            emit(
                reward=reward,
                baseline=baseline,
                advantage=advantage,
                loss=float(loss.detach()),
                updates=updates,
                weights_sha256=weights_sha256,
            )
            if reward is not None:
                baseline += BASELINE_RATE * advantage
            pending = None
        else:
            raise ValueError("Unexpected model protocol message")


if __name__ == "__main__":
    main(int(sys.argv[1]), json.loads(sys.argv[2]), sys.argv[3], json.loads(sys.argv[4]) if len(sys.argv) > 4 else ())
