"""Conditioned policy process, reward updates and candidate collection."""

import json
import subprocess
from random import Random
from statistics import pstdev

from finance_quant.alpha_lab.artifacts import (
    write,
)
from finance_quant.alpha_lab.data import (
    version_for,
)
from finance_quant.alpha_lab.runtime import SCRIPTS, _environment, _model_python
from finance_quant.research.alpha_formula_grammar import NUMERIC_CONSTANTS, FormulaGrammar


def _policy_rewards(rewards):
    valid = [reward for reward in rewards if reward is not None]
    mean = sum(valid) / len(valid) if valid else 0.0
    scale = pstdev(valid) if len(valid) > 1 else 0.0
    if not scale:
        return [-1.0 if reward is None else 0.0 for reward in rewards]
    return [-1.0 if reward is None else max(-0.9, min(0.9, (reward - mean) / (3 * scale))) for reward in rewards]


WORKER = SCRIPTS / "conditioned_worker.py"


def rewards(rows, weights, complexity, *, turnover_penalty=0.0):
    scaled = {}
    for key, weight in weights.items():
        if not weight:
            continue
        direction = -1 if key in ("volatility", "turnover") else 1
        scaled[key] = _policy_rewards(
            [direction * row[key] if row and row.get(key) is not None else None for row, _ in rows]
        )
    total = sum(weights[key] for key in scaled)
    return [
        sum(weights[k] * values[i] for k, values in scaled.items()) / total
        - complexity * size
        - (turnover_penalty * row["turnover"] if turnover_penalty else 0.0)
        if row
        else (-2 if size else -5)
        for i, (row, size) in enumerate(rows)
    ]


def exchange(process, payload):
    process.stdin.write(json.dumps(payload, allow_nan=False) + "\n")
    process.stdin.flush()
    line = process.stdout.readline()
    if not line:
        raise RuntimeError("Transformer 进程已退出，请查看训练任务日志")
    return json.loads(line)


def policy_job(plan, saved, shape):
    options = plan.training
    grammar = FormulaGrammar(
        plan.data.fields,
        max_tokens=options.max_tokens,
        constants=NUMERIC_CONSTANTS if options.vocabulary == "constants-v1" else (),
    )
    python = _model_python(options.device)
    if not python:
        raise ValueError("所选设备的 Transformer Python 环境未配置")
    return (
        python,
        grammar,
        {
            "training": options.model_dump(),
            "architecture": plan.architecture.model_dump(),
            "context_shape": shape,
            "vocabulary": grammar.vocabulary,
            "checkpoint": str(saved) if saved else None,
            "entropy": plan.reward.entropy,
        },
    )


def probe_policy(plan, saved, shape):
    """Use the real worker's initialization handshake. No draw, update or checkpoint write."""
    python, _, job = policy_job(plan, saved, shape)
    try:
        completed = subprocess.run(
            [str(python), "-B", "-u", str(WORKER)],
            input=json.dumps({**job, "probe": True}) + "\n",
            encoding="utf-8",
            capture_output=True,
            env=_environment(),
            timeout=60,
            check=True,
        )
        runtime = json.loads(completed.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as error:
        detail = "请检查设备、词表及检查点结构" if saved else "请检查设备、运行环境和模型结构"
        raise ValueError(f"Transformer {plan.training.device} 预检失败，{detail}") from error
    if runtime["device"].split(":")[0] != plan.training.device or runtime.get("probe") != 2:
        raise ValueError("Transformer 实测张量设备与配置不一致")
    return runtime


def run_policy(context, root, plan, saved, scorer, train, anchors, panels, archive, state):
    options = plan.training
    left, right = train
    cancelled = False
    model_path = root / "checkpoint.pt"
    python, grammar, job = policy_job(plan, saved, panels.shape[1:])
    context.stage("prepare", "启动模型进程并评估种子公式", 0)
    with (
        (root / "worker.log").open("w", encoding="utf-8") as log,
        subprocess.Popen(
            [str(python), "-B", "-u", str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            encoding="utf-8",
            env=_environment(),
        ) as process,
    ):
        try:

            def remember(version, expression, batch, stats):
                archive.execute(
                    "INSERT INTO candidates (formula_id,expression,first_batch,sample_count,training_net) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(formula_id) DO UPDATE SET sample_count=sample_count+1, "
                    "training_net=max(coalesce(training_net,excluded.training_net),excluded.training_net)",
                    (version.id, expression, batch, 1, stats["net"]),
                )

            for expression in plan.seeds:
                version = version_for(expression, plan.data.fields)
                stats = scorer.measure(version, left, right)
                if stats:
                    remember(version, expression, 0, stats)
            archive.commit()
            runtime = exchange(process, job)
            if saved:
                archive.execute("UPDATE candidates SET selected_goal=NULL")
            updates = runtime["updates"]
            context.stage("factors", f"开始训练第 {updates + 1} 批 · {options.batch_size} 条公式", 1)
            schedule: list[int] = []
            rng = Random(options.seed)
            while len(schedule) < updates + options.updates:
                schedule.extend(rng.sample(range(len(anchors)), len(anchors)))
            for update in range(updates, updates + options.updates):
                if context.store.alpha_search_stop_requested(context.identifier):
                    cancelled = True
                    break
                anchor_index = schedule[update]
                anchor = anchors[anchor_index]
                tokens = exchange(process, {"action": "draw", "context": panels[anchor_index].tolist()})["tokens"]
                formulas, samples = [], []
                for token in tokens:
                    expression = grammar.decode(token)
                    try:
                        version = version_for(expression, plan.data.fields)
                    except ValueError:
                        version = None
                    formulas.append(expression)
                    samples.append((version, len(token) / options.max_tokens if version is not None else 0))
                measured = scorer.measure_batch(samples, anchor, anchor + options.episode_sessions)
                for (version, _), expression, (stats, _) in zip(samples, formulas, measured, strict=True):
                    if stats:
                        remember(version, expression, update + 1, stats)
                receipt = exchange(
                    process,
                    {
                        "action": "update",
                        "rewards": rewards(
                            measured,
                            plan.reward.weights,
                            plan.reward.complexity,
                            turnover_penalty=plan.reward.turnover_penalty,
                        ),
                        "output": str(model_path),
                    },
                )
                archive.commit()
                updates = receipt["updates"]
                state["batches"].append({**receipt, "unique_token_rows": len(set(map(tuple, tokens)))})
                state.update(
                    updates=updates,
                    target=runtime["updates"] + options.updates,
                    candidate_count=archive.execute("SELECT count(*) FROM candidates").fetchone()[0],
                )
                write(root / "progress.json", state)
                context.stage("factors", f"已完成 {updates} / {state['target']} 批", 1)
        finally:
            if process.stdin is not None:
                process.stdin.close()
            process.wait()
    return runtime, updates, cancelled
