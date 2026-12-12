"""Preflight the frozen training panel and actual policy runtime before queueing."""

from hashlib import sha256

import numpy as np

from finance_quant.alpha_lab.artifacts import checkpoint
from finance_quant.alpha_lab.config import Plan, plan_notices
from finance_quant.alpha_lab.data import context_panel, fundamentals, load_data, version_for
from finance_quant.alpha_lab.inputs import load_model
from finance_quant.alpha_lab.policy import probe_policy
from finance_quant.alpha_lab.scoring import build_scorer, interval
from finance_quant.alpha_lab.training import training_anchors


def inspect_training(service, execution):
    plan = Plan.model_validate(execution["plan"])
    options = plan.training
    notices = plan_notices(plan)
    frozen, sessions, instruments, binding, config = load_data(
        service.data_root, service.runs_root, plan, execution["snapshot"]
    )
    periods = {}
    for key in ("train", "validation", "holdout"):
        first, last = interval(sessions, getattr(plan.periods, key))
        periods[key] = {
            "first": str(sessions[first + 1].date()),
            "last": str(sessions[last].date()),
            "days": last - first,
        }
    train = interval(sessions, plan.periods.train)
    left, right = train
    anchors = training_anchors(options, train)
    if len(anchors) < options.anchors:
        notices.append(f"训练窗口只容纳 {len(anchors)} 个不同锚点，重复日期会被合并。")
    if plan.backtest.topk > len(instruments):
        raise ValueError("目标持仓数超过冻结股票池数量")
    if len(instruments) < 3:
        if plan.reward.weights.get("rank_ic"):
            raise ValueError("训练 Rank IC 至少需要三只股票")
        notices.append("少于三只股票，训练和验证的 Rank IC 将不可用。")
    seed_history = max((version_for(expr, plan.data.fields).expression.lookback for expr in plan.seeds), default=0)
    if seed_history > left:
        notices.append(f"种子最长回看 {seed_history} 日，超过已有预热历史，前段信号可能缺失。")
    scorer = build_scorer(plan, frozen, sessions, instruments, fundamentals(plan, binding), config, None, through=right)
    coverage = {}
    for name in plan.data.fields:
        matrix = scorer.predictions(version_for(name, plan.data.fields).expression, left, right)
        valid = np.isfinite(matrix)
        coverage[name] = float(valid.mean())
        if not valid.any():
            raise ValueError(f"训练段字段 {name} 没有可用数据，请核对财务可见日或移除该字段")
        if coverage[name] < plan.selection.coverage:
            notices.append(f"{name} 训练段有效值占比 {coverage[name]:.1%}，低于公式覆盖门槛。")
    panels = context_panel(
        scorer.evaluator, plan.data.fields, [a - 1 for a in anchors], options.lookback, options.context_tokens
    )
    saved = None
    if plan.parent:
        parent, model = load_model(service.runs_root, plan.parent)
        saved = checkpoint(parent, model)
        if model.get("context_sha256") and model["context_sha256"] != sha256(panels.tobytes()).hexdigest():
            raise ValueError("续训的上下文摘要与父模型不一致")
    runtime = probe_policy(plan, saved, panels.shape[1:])
    if plan.parent and runtime["updates"] != model["runtime"]["updates"]:
        raise ValueError("检查点更新次数与父模型记录不一致")
    total = options.batch_size * options.updates
    return {
        "notices": notices,
        "periods": periods,
        "fields": coverage,
        "stock_count": len(instruments),
        "anchors": len(anchors),
        "history": left,
        "required_history": max(options.lookback + 1, seed_history),
        "samples": total,
        "stock_days": total * options.episode_sessions * len(instruments),
        "device": runtime["device"],
        "parameters": runtime["parameters"],
        "updates": runtime["updates"],
        "torch_version": runtime["torch_version"],
        "fast_account": scorer.tape is not None,
    }
