"""Train the conditioned policy and score the complete candidate archive."""

import json
import shutil
import subprocess
from contextlib import closing
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from finance_quant.alpha_lab.artifacts import (
    TRAIN_SELECTION,
    checkpoint,
    create_archive,
    folder,
    read,
    write,
)
from finance_quant.alpha_lab.config import GOALS, PROFILE, UPSTREAM, Plan
from finance_quant.alpha_lab.data import context_panel, fundamentals, load_data, version_for
from finance_quant.alpha_lab.fast_account import MarketTape
from finance_quant.alpha_lab.selection import freeze_candidates, validate_frozen_candidates
from finance_quant.application.alpha_search import _policy_rewards
from finance_quant.application.alpha_search_model import SCRIPTS, _environment, _model_python
from finance_quant.application.benchmark_workflow import publish_benchmark_view
from finance_quant.application.monthly_weights import execute_weight_variants
from finance_quant.application.rolling_validation import formula_period_backtest
from finance_quant.checksums import canonical_json_sha256, file_sha256
from finance_quant.research.alpha_batch_rewards import BatchRewards
from finance_quant.research.alpha_formula_grammar import NUMERIC_CONSTANTS, FormulaGrammar
from finance_quant.research.dynamic_weights import market_evidence, score_history
from finance_quant.research.evaluation import forward_open_labels
from finance_quant.research.fundamentals import fundamentals_for
from finance_quant.research.monthly_weights import weighted_rows
from finance_quant.research.performance import TRADING_DAYS
from finance_quant.research.rolling_maturity import formula_config

WORKER = SCRIPTS / "conditioned_worker.py"


def interval(sessions, dates):
    inside = np.flatnonzero(sessions.to_series().between(*map(pd.Timestamp, dates)))
    if len(inside) < 2 or not inside[0]:
        raise ValueError("回测区间至少需要两个交易日及一个前置交易日")
    return int(inside[0] - 1), int(inside[-1])


def score_statistics(equity, turnover, invested, risk_free):
    nav = np.asarray(equity, dtype=float)
    daily = nav[1:] / nav[:-1] - 1
    if len(daily) < 2 or not np.isfinite(daily).all() or nav[-1] <= 0:
        return None
    volatility = float(daily.std(ddof=1) * np.sqrt(TRADING_DAYS))
    if volatility <= 1e-12 or not turnover:
        return None
    gain, loss = daily[daily > 0], -daily[daily < 0]
    return {
        "net": float(nav[-1] / nav[0] - 1),
        "annual": float((nav[-1] / nav[0]) ** (TRADING_DAYS / len(daily)) - 1),
        "sharpe": float((daily.mean() * TRADING_DAYS - risk_free) / volatility),
        "volatility": volatility,
        "drawdown": float(np.min(nav / np.maximum.accumulate(nav) - 1)),
        "log_payoff": float(np.log(gain.mean() / loss.mean())) if min(len(gain), len(loss)) >= 5 else None,
        "turnover": float(turnover),
        "invested": float(invested),
    }


def rank_ic(values, targets, minimum=2):
    finite = np.isfinite(values) & np.isfinite(targets)
    keep = finite.sum(axis=1) >= minimum
    if not keep.any():
        return None
    mask = finite[keep]
    x = rankdata(np.where(mask, values[keep], np.nan), axis=1, nan_policy="omit")
    y = rankdata(np.where(mask, targets[keep], np.nan), axis=1, nan_policy="omit")
    center = (mask.sum(axis=1, keepdims=True) + 1) / 2
    x, y = np.where(mask, x - center, 0), np.where(mask, y - center, 0)
    scale = np.sqrt((x * x).sum(axis=1) * (y * y).sum(axis=1))
    good = scale > 0
    return float(np.mean((x[good] * y[good]).sum(axis=1) / scale[good])) if good.any() else None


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


def signal_coverage(predictions, minimum):
    valid = np.isfinite(predictions)
    high = np.where(valid, predictions, -np.inf).max(axis=1)
    low = np.where(valid, predictions, np.inf).min(axis=1)
    return valid.sum(axis=1) >= minimum, high > low


def native_validation_account(plan, frozen, sessions, config, store, version, left, right, *, formula_source=None):
    """Reuse the native single-formula validation account in training and evidence replay."""
    market, benchmark, _, manifest = frozen.inputs
    if not market.is_suspended.isna().any():
        result = formula_period_backtest(
            config,
            frozen,
            sessions,
            {"start_index": left, "end_index": right - 1},
            None,
            version,
            store=store,
            formula_source=formula_source,
        )
        run_id = result["run_id"]
        return store.get("backtests", run_id), run_id
    market = market.copy()
    if not manifest.get("is_synthetic", False):
        for name in ("open_available_at", "close_available_at", "adjustment_available_at"):
            if name not in market:
                market[name] = market.date.dt.strftime("%Y-%m-%dT18:00:00+08:00")
    dates = sessions.strftime("%Y-%m-%d").tolist()
    schedule = [{"signal_date": dates[left], "first_execution": dates[left + 1], "last_execution": dates[right]}]
    settings = replace(config.backtest, start=dates[left + 1], end=dates[right], benchmark=None)
    identifier = (
        "alpha-validation-"
        + canonical_json_sha256(
            {
                "snapshot": frozen.binding(),
                "quote_status": "exclude-unknown",
                "version": version.id,
                "settings": plan.backtest.model_dump(),
                "period": [dates[left], dates[right]],
                "financials": plan.data.financial_version,
                **({"formula_source": formula_source} if formula_source is not None else {}),
            }
        )[:32]
    )
    if not store.exists("backtests", identifier):
        evidence, statuses = market_evidence(market)
        factors = formula_config(version)
        history, _ = score_history(
            market,
            sessions,
            factors,
            fundamentals_for(config.financials, factors, market),
            evidence,
            statuses,
        )
        by_date = {}
        for (day, _), row in history.items():
            by_date.setdefault(day, []).append(row)
        signals = []
        for i in range(left, right):
            rows = by_date.get(dates[i], [])
            if len(rows) < settings.topk:
                return None, None
            signals.extend(weighted_rows(rows, factors.weights, dates[i + 1]))
        variants = {"static": signals}
        sealed = {"signal_sha256": {"static": canonical_json_sha256(signals)}, "months": schedule}
        inputs = market, benchmark, sessions, (), schedule, None, None
        with TemporaryDirectory(dir=config.runs_dir, ignore_cleanup_errors=True) as scratch:
            _, _, _, _, account, _ = next(
                execute_weight_variants(
                    identifier,
                    sealed,
                    SimpleNamespace(backtest=settings, data=config.data),
                    inputs,
                    variants,
                    Path(scratch),
                    fixed={"static": factors.weights},
                )
            )
        account["summary"].update(id=identifier, is_synthetic=bool(manifest.get("is_synthetic")))
        account["metadata"].update(data_version=manifest["id"])
        if formula_source is not None:
            account["metadata"]["formula_source"] = formula_source
        store.publish("backtests", identifier, account)
    if config.backtest.benchmark is not None:
        view = publish_benchmark_view(
            config.runs_dir, identifier, config.backtest.benchmark, calendar=sessions, result_store=store
        )
        identifier = view["run_id"]
    return store.get("backtests", identifier), identifier


class Scorer:
    def __init__(self, plan, frozen, sessions, instruments, evaluator, config, result_store, *, last_index=None):
        self.plan, self.frozen, self.sessions = plan, frozen, sessions
        self.evaluator, self.config, self.store = evaluator, config, result_store
        self.scoring_config = replace(config, backtest=replace(config.backtest, benchmark=None))
        market, benchmark, _, _ = frozen.inputs
        self.unknown_status = market.is_suspended.isna().any()
        available = sessions if last_index is None else sessions[: last_index + 1]
        self.labels = (
            forward_open_labels(
                market.loc[market.date.isin(available)], available, 1, available[-1].strftime("%Y-%m-%d")
            )
            .pivot(index="date", columns="instrument", values="forward_return")
            .reindex(index=sessions.strftime("%Y-%m-%d"), columns=instruments)
            .to_numpy()
        )
        backtest = plan.backtest
        fast = (
            backtest.cost_mode == "legacy"
            and backtest.rebalance_frequency == "daily"
            and backtest.n_drop == 1
            and backtest.initial_cash == 100000
            and not self.unknown_status
            and len(market) == len(instruments) * len(sessions)
        )
        self.tape = MarketTape(market, benchmark, sessions, instruments, backtest.model_dump()) if fast else None
        self.measure = lru_cache(maxsize=8192)(self.measure)

    def predictions(self, tree, left, right):
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            return self.evaluator.evaluate_range(tree, left, right).T

    def ic(self, tree, left, right):
        # Exit is T+2, so the last signal in the account cannot contribute an unmatured label.
        return rank_ic(self.predictions(tree, left, right - 1), self.labels[left : right - 1], minimum=3)

    def native(self, version, left, right, *, report=True, formula_source=None):
        account, run_id = native_validation_account(
            self.plan,
            self.frozen,
            self.sessions,
            self.config if report else self.scoring_config,
            self.store,
            version,
            left,
            right,
            formula_source=formula_source,
        )
        if account is None:
            return None, None
        equity = account["equity"]
        invested = sum(row["weight"] for row in account["positions"]) / (len(equity) - 1)
        stats = score_statistics(
            [row["equity"] for row in equity],
            account["summary"]["metrics"]["avg_turnover"],
            invested,
            self.plan.reward.risk_free_rate,
        )
        return stats, run_id

    def measure(self, version, left, right, selection=False):
        tree = version.expression
        predictions = self.predictions(tree, left, right)
        minimum = max(self.plan.backtest.topk, self.plan.selection.coverage * predictions.shape[1]) if selection else 2
        enough, variable = signal_coverage(predictions, minimum)
        if (
            np.mean(variable & enough) < self.plan.selection.valid_days
            if selection
            else not enough.all() or np.count_nonzero(variable) < 2
        ):
            return None
        if self.tape is None:
            stats = self.native(version, left, right, report=False)[0]
        else:
            episode = self.tape.replay(predictions, left, right, exact_ties=True, track_exposure=selection)
            stats = (
                score_statistics(
                    episode.equity, episode.turnover, episode.average_invested or 0, self.plan.reward.risk_free_rate
                )
                if episode is not None
                else None
            )
        if stats and not selection and self.plan.reward.weights.get("rank_ic"):
            stats["rank_ic"] = self.ic(tree, left, right)
        return stats

    def measure_batch(self, samples, left, right):
        results = []
        for version, size in samples:
            stats = self.measure(version, left, right) if version is not None else None
            if stats is None and version is not None:
                enough, variable = signal_coverage(self.predictions(version.expression, left, right), 2)
                size = size if enough.all() and np.count_nonzero(variable) < 2 else 0
            results.append((stats, size))
        return results


def exchange(process, payload):
    process.stdin.write(json.dumps(payload, allow_nan=False) + "\n")
    process.stdin.flush()
    line = process.stdout.readline()
    if not line:
        raise RuntimeError("Transformer 进程已退出，请查看训练任务日志")
    return json.loads(line)


def build_scorer(plan, frozen, sessions, instruments, financial, config, store, *, through):
    evaluator = BatchRewards(
        frozen.inputs[0],
        sessions,
        instruments,
        sessions[through].strftime("%Y-%m-%d"),
        plan.data.fields,
        [],
        financial,
        2,
    )
    return Scorer(plan, frozen, sessions, instruments, evaluator, config, store, last_index=through)


def execute_training(context, execution):
    context.stage("prepare", "读取冻结行情和财务数据", 0)
    plan = Plan.model_validate(execution["plan"])
    root = folder(context.runs_root, context.identifier)
    root.mkdir(parents=True, exist_ok=True)
    parent = folder(context.runs_root, plan.parent) if plan.parent else None
    previous = read(parent / "model.json") if parent else {}
    saved = checkpoint(parent, previous) if parent else None
    frozen, sessions, instruments, binding, config = load_data(context.data_root, root, plan, execution["snapshot"])
    train, validation = (interval(sessions, getattr(plan.periods, key)) for key in ("train", "validation"))
    financial = fundamentals(plan, binding)
    context.stage("prepare", "构建训练窗口与模型上下文", 0)
    store = context.result_store_factory()
    scorer = build_scorer(plan, frozen, sessions, instruments, financial, config, store, through=train[-1])
    options = plan.training
    left, right = train
    last_anchor = right - options.episode_sessions
    if left > last_anchor or left < options.lookback + 1:
        raise ValueError("训练区间或预热行情不足以容纳评分窗口和上下文")
    anchors = sorted({left + (last_anchor - left) * i // max(1, options.anchors - 1) for i in range(options.anchors)})
    panels = context_panel(
        scorer.evaluator, plan.data.fields, [a - 1 for a in anchors], options.lookback, options.context_tokens
    )
    context_digest = sha256(panels.tobytes()).hexdigest()
    if previous.get("context_sha256") and previous["context_sha256"] != context_digest:
        raise ValueError("续训的上下文摘要与父模型不一致")
    grammar = FormulaGrammar(
        plan.data.fields,
        max_tokens=options.max_tokens,
        constants=NUMERIC_CONSTANTS if options.vocabulary == "constants-v1" else (),
    )
    python = _model_python(options.device)
    if not python:
        raise ValueError("所选设备的 Transformer Python 环境未配置")
    state = {"stage": "training", "updates": 0, "target": options.updates, "batches": []}
    runtime, updates, cancelled, started = {}, 0, False, monotonic()
    model_path = root / "checkpoint.pt"
    archive_path = root / "candidates.sqlite3"
    if parent:
        shutil.copyfile(parent / "candidates.sqlite3", archive_path)
    context.stage("prepare", "启动模型进程并评估种子公式", 0)
    with (
        closing(create_archive(archive_path, train_selection=True)) as archive,
        archive,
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
            runtime = exchange(
                process,
                {
                    "training": options.model_dump(),
                    "architecture": plan.architecture.model_dump(),
                    "context_shape": panels.shape[1:],
                    "vocabulary": grammar.vocabulary,
                    "checkpoint": str(saved) if saved else None,
                    "entropy": plan.reward.entropy,
                },
            )
            if parent:
                archive.execute("UPDATE candidates SET selected_goal=NULL")
            updates = runtime["updates"]
            context.stage("factors", f"开始训练第 {updates + 1} 批 · {options.batch_size} 条公式", 1)
            schedule, rng = [], Random(options.seed)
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
            process.stdin.close()
            process.wait()
        seal, reports, failures = None, {}, {}
        if not cancelled:
            seal = freeze_candidates(context, root, archive, scorer, plan, train, execution["snapshot"])
            if seal is None:
                cancelled = True
            elif seal["selection"]["picks"]:
                validation_scorer = build_scorer(
                    plan, frozen, sessions, instruments, financial, config, store, through=validation[-1]
                )
                reports, failures, cancelled = validate_frozen_candidates(
                    context, root, archive, validation_scorer, plan, validation, task_id=context.identifier
                )
        count = archive.execute("SELECT count(*) FROM candidates").fetchone()[0]
    if cancelled and not model_path.exists() and saved:
        shutil.copyfile(saved, model_path)
    counts = dict.fromkeys(GOALS, 0)
    picks = seal["selection"]["picks"] if seal is not None else []
    for pick in picks:
        counts[pick["goal"]] += 1
    state["stage"] = "paused" if cancelled else "published"
    write(root / "progress.json", state)
    write(
        root / "model.json",
        {
            "id": context.identifier,
            "name": plan.name,
            "source": "trained",
            "status": state["stage"],
            "profile": PROFILE,
            "upstream": UPSTREAM,
            "snapshot": execution["snapshot"],
            "plan": plan.model_dump(mode="json"),
            "runtime": {**runtime, "updates": updates, "training_seconds": monotonic() - started},
            "checkpoint_sha256": file_sha256(model_path) if model_path.exists() else None,
            "candidate_count": count,
            "selected_ids": [pick["formula_id"] for pick in picks],
            "validation_runs": reports,
            "validation_failures": failures,
            "selection_policy": TRAIN_SELECTION,
            "selection_sha256": seal["sha256"] if seal is not None else None,
            "portfolio_years": [],
            "selection_counts": counts,
            "context_sha256": context_digest,
        },
    )
    return {"alpha_lab_model": context.identifier}, cancelled
