"""Isolated CPU/CUDA formula sampler with REINFORCE and LoRD."""

import json
import sys
from pathlib import Path

import torch
from imbue import config, vocab
from imbue.model import AlphaGPT, LoopedTransformerLayer, MTPHead, NewtonSchulzLowRankDecay, RMSNorm
from torch import nn
from torch.distributions import Categorical


class ConditionedAlphaGPT(AlphaGPT):
    def __init__(self, architecture, context_shape):
        profile = architecture["width"], architecture["outputs"], architecture["layers"]
        original = (64, 3, [{"heads": 4, "neurons": 128, "loops": 3, "dropout": 0.1}] * 2)
        if profile == original:
            super().__init__()
        else:
            nn.Module.__init__(self)
            self.d_model, outputs, layers = profile
            self.token_emb = nn.Embedding(vocab.FORMULA_VOCAB.size, self.d_model)
            self.pos_emb = nn.Parameter(torch.zeros(1, config.ModelConfig.MAX_FORMULA_LEN + 1, self.d_model))
            self.blocks = LayerStack(self.d_model, layers)
            self.ln_f = RMSNorm(self.d_model)
            self.mtp_head = MTPHead(self.d_model, vocab.FORMULA_VOCAB.size, num_tasks=outputs)
            self.head_critic = nn.Linear(self.d_model, 1)
        length, features = context_shape
        self.numeric = nn.Linear(features, self.d_model)
        self.context_position = nn.Parameter(torch.zeros(1, length, self.d_model))
        self.context = None

    def forward(self, idx):
        tokens = self.token_emb(idx) + self.pos_emb[:, : idx.shape[1]]
        numeric = self.numeric(self.context.unsqueeze(0)) + self.context_position
        inputs = torch.cat((numeric.expand(len(idx), -1, -1), tokens), dim=1)
        mask = nn.Transformer.generate_square_subsequent_mask(inputs.shape[1], device=idx.device)
        hidden = self.ln_f(self.blocks(inputs, mask=mask, is_causal=True))[:, -1]
        return self.mtp_head(hidden)[0]


class LayerStack(nn.Module):
    def __init__(self, width, layers):
        super().__init__()
        self.layers = nn.ModuleList(
            LoopedTransformerLayer(width, row["heads"], row["neurons"], row["loops"], row["dropout"]) for row in layers
        )

    def forward(self, x, mask, is_causal):
        for layer in self.layers:
            x = layer(x, mask=mask, is_causal=is_causal)
        return x


def rng(device):
    return torch.get_rng_state(), torch.cuda.get_rng_state(device) if device.type == "cuda" else None


def restore(state, device):
    torch.set_rng_state(state[0])
    if device.type == "cuda" and state[1] is not None:
        torch.cuda.set_rng_state(state[1], device)


def sample(model, arities, size, settings, *, entropy=False):
    maximum = settings["max_tokens"]
    device = arities.device
    prefixes = torch.zeros((size, 1), dtype=torch.long, device=device)
    slots = torch.ones(size, dtype=torch.long, device=device)
    log_probs, entropies = [], []
    for step in range(maximum):
        active = slots > 0
        permitted = (slots[:, None] - 1 + arities <= maximum - step - 1) & active[:, None]
        if step == 0:
            permitted &= arities > 0
        permitted[:, 0] = ~active
        logits = model(prefixes) / settings["temperature"]
        distribution = Categorical(logits=logits.masked_fill(~permitted, -torch.inf))
        action = distribution.sample()
        log_probs.append(distribution.log_prob(action))
        if entropy:
            entropies.append(distribution.entropy().masked_fill(~active, 0))
        prefixes = torch.cat((prefixes, action[:, None]), dim=1)
        slots += torch.where(active, arities[action] - 1, 0)
    formulas = [list(filter(None, row)) for row in prefixes[:, 1:].tolist()]
    return formulas, torch.stack(log_probs).sum(dim=0), torch.stack(entropies).sum(dim=0) if entropy else None


def emit(**document):
    print(json.dumps(document, allow_nan=False), flush=True)


def main():
    job = json.loads(sys.stdin.readline())
    settings = job["training"]
    device = torch.device(settings["device"])
    if device.type == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA 不可用")
    torch.manual_seed(settings["seed"])
    torch.set_num_threads(1)
    torch.use_deterministic_algorithms(True)
    vocabulary = job["vocabulary"]
    names = tuple(name if arg is None else f"{name}:{arg}" for name, _, arg in vocabulary)
    vocab.FORMULA_VOCAB.token_names = names
    vocab.FORMULA_VOCAB.size = len(names)
    vocab.FORMULA_VOCAB.feature_names = tuple(
        token for token, row in zip(names, vocabulary, strict=True) if row[0] == "field"
    )
    vocab.FORMULA_VOCAB.operator_names = tuple(
        token for token, row in zip(names, vocabulary, strict=True) if row[0] != "field"
    )
    config.ModelConfig.MAX_FORMULA_LEN = settings["max_tokens"]
    model = ConditionedAlphaGPT(job["architecture"], job["context_shape"]).to(device).train()
    optimizer = torch.optim.AdamW(
        model.parameters(), lr=settings["learning_rate"], weight_decay=settings["weight_decay"]
    )
    lord = NewtonSchulzLowRankDecay(
        model.named_parameters(),
        settings["lord_rate"],
        settings["lord_iterations"],
        ["q_proj", "k_proj", "attention", "qk_norm"],
    )
    arities = torch.tensor([arity for _, arity, _ in vocabulary], device=device)
    updates = 0
    if job.get("checkpoint"):
        state = torch.load(job["checkpoint"], map_location="cpu", weights_only=True)
        if "vocabulary" in state and tuple(state["vocabulary"]) != names:
            raise ValueError("检查点词表与当前训练设置不一致")
        model.load_state_dict(state["model"], strict=True)
        optimizer.load_state_dict(state["optimizer"])
        restore(state["rng"], device)
        updates = state["updates"]
    emit(
        probe=(torch.ones(1, device=device) + 1).item() if job.get("probe") else None,
        device=str(model.token_emb.weight.device),
        updates=updates,
        parameters=sum(p.numel() for p in model.parameters()),
        torch_version=torch.__version__,
        lord_targets=[name for name, _ in lord.params_to_decay],
    )
    if job.get("probe"):
        return
    pending = None
    for line in sys.stdin:
        request = json.loads(line)
        if request["action"] == "draw" and pending is None:
            model.context = torch.tensor(request["context"], dtype=torch.float32, device=device)
            pending, drawn = [], []
            with torch.no_grad():
                for start in range(0, settings["batch_size"], settings["microbatch"]):
                    count = min(settings["microbatch"], settings["batch_size"] - start)
                    before = rng(device)
                    rows, log_prob, _ = sample(model, arities, count, settings)
                    pending.append((before, rows, log_prob))
                    drawn.extend(rows)
            after = rng(device)
            emit(tokens=drawn)
        elif request["action"] == "update" and pending:
            rewards = torch.as_tensor(request["rewards"], dtype=torch.float32, device=device)
            entropy_weight = job["entropy"]
            advantage = (rewards - rewards.mean()) / (rewards.std() + 1e-5)
            optimizer.zero_grad(set_to_none=True)
            offset, total_loss, total_entropy = 0, 0.0, 0.0
            for before, actions, original in pending:
                restore(before, device)
                rows, probs, entropy = sample(model, arities, len(actions), settings, entropy=bool(entropy_weight))
                if rows != actions or not torch.allclose(probs.detach(), original, rtol=0, atol=0.002):
                    raise RuntimeError("抽样与梯度重放不一致")
                end = offset + len(actions)
                loss = -(probs * advantage[offset:end]).sum() / len(rewards)
                if entropy_weight:
                    contribution = entropy.sum() / len(rewards)
                    loss -= entropy_weight * contribution
                    total_entropy += contribution.item()
                loss.backward()
                total_loss += loss.item()
                offset = end
            restore(after, device)
            optimizer.step()
            lord.step()
            updates += 1
            pending = None
            target = Path(request["output"])
            temporary = target.with_suffix(".writing")
            torch.save(
                {
                    "model": model.state_dict(),
                    "optimizer": optimizer.state_dict(),
                    "updates": updates,
                    "rng": rng(device),
                    "vocabulary": names,
                },
                temporary,
            )
            temporary.replace(target)
            emit(
                updates=updates,
                loss=total_loss,
                entropy=total_entropy,
                lord_steps=updates,
                gradient_device=str(model.token_emb.weight.grad.device),
                context_gradient=model.numeric.weight.grad.norm().item(),
            )
        else:
            raise ValueError("Invalid sampler request")


if __name__ == "__main__":
    main()
