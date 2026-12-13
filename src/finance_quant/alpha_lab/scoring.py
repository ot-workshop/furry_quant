"""One train-bounded scorer for policy sampling, selection and Qlib validation."""

from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from finance_quant.alpha_lab.data import (
    execution_market,
)
from finance_quant.alpha_lab.evidence import account_performance
from finance_quant.alpha_lab.fast_account import MarketTape
from finance_quant.application.benchmark_workflow import publish_benchmark_view
from finance_quant.application.real_workflow import run_signal_account
from finance_quant.application.rolling_validation import formula_period_backtest
from finance_quant.checksums import canonical_json_sha256
from finance_quant.research.alpha_batch_rewards import BatchRewards
from finance_quant.research.dynamic_weights import market_evidence, score_history
from finance_quant.research.evaluation import forward_open_labels, rank_ic_summary
from finance_quant.research.fundamentals import fundamentals_for
from finance_quant.research.performance import RISK_FREE_RATE, apply_reporting_rate, daily_nav
from finance_quant.research.rolling_maturity import formula_config
from finance_quant.research.weight_evidence import weighted_rows


def interval(sessions, dates):
    inside = np.flatnonzero(sessions.to_series().between(*map(pd.Timestamp, dates)))
    if len(inside) < 2 or not inside[0]:
        raise ValueError("回测区间至少需要两个交易日及一个前置交易日")
    return int(inside[0] - 1), int(inside[-1])


def score_statistics(equity, turnover, invested, risk_free):
    account = daily_nav(equity, risk_free)
    return account.reward(turnover, invested) if account else None


def rank_ic(values, targets, minimum=2):
    return rank_ic_summary(values, targets, minimum).mean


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
            risk_free_rate=plan.reward.risk_free_rate,
            formula_source=formula_source,
        )
        run_id = result["run_id"]
        return store.get("backtests", run_id), run_id
    market = execution_market(market, manifest)
    dates = sessions.strftime("%Y-%m-%d").tolist()
    settings = replace(config.backtest, start=dates[left + 1], end=dates[right], benchmark=None)
    identifier = (
        "alpha-validation-"
        + canonical_json_sha256(
            {
                "snapshot": frozen.binding(),
                "quote_status": "exclude-unknown",
                **(
                    {"annual_risk_free_rate": plan.reward.risk_free_rate}
                    if plan.reward.risk_free_rate != RISK_FREE_RATE
                    else {}
                ),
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
        by_date: dict[str, list[dict]] = {}
        for (day, _), row in history.items():
            by_date.setdefault(day, []).append(row)
        signals = []
        for i in range(left, right):
            rows = by_date.get(dates[i], [])
            if len(rows) < settings.topk:
                return None, None
            signals.extend(weighted_rows(rows, factors.weights, dates[i + 1]))
        quotes = market.copy()
        unknown = quotes["is_suspended"].isna()
        quotes.loc[unknown, "is_suspended"] = True
        quotes.loc[unknown, "volume"] = 0.0
        options = asdict(settings)
        del options["benchmark"], options["risk_free_rate"]
        with TemporaryDirectory(dir=config.runs_dir, ignore_cleanup_errors=True) as scratch:
            account = run_signal_account(
                quotes,
                benchmark,
                {
                    "history": signals,
                    "metadata": {
                        "id": "validation-signal-" + canonical_json_sha256(signals),
                        "signal_uses_close": True,
                    },
                },
                Path(scratch),
                sessions,
                dates[left],
                config.data.benchmark,
                **options,
            )
        account = apply_reporting_rate(account, plan.reward.risk_free_rate)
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
        self.tape = (
            MarketTape(
                market,
                benchmark,
                sessions,
                instruments,
                backtest.model_dump(),
                risk_free_rate=plan.reward.risk_free_rate,
            )
            if fast
            else None
        )
        self.measure = lru_cache(maxsize=8192)(self._measure)

    def predictions(self, tree, left, right):
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            return self.evaluator.evaluate_range(tree, left, right).T

    def ic_summary(self, tree, left, right):
        # Exit is T+2, so the last signal in the account cannot contribute an unmatured label.
        return rank_ic_summary(self.predictions(tree, left, right)[:-1], self.labels[left : right - 1], minimum=3)

    def ic(self, tree, left, right):
        return self.ic_summary(tree, left, right).mean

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
        stats, turnover, invested = account_performance(account, self.plan.reward.risk_free_rate)
        return stats.reward(turnover, invested), run_id

    def _measure(self, version, left, right, selection=False):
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
                episode.performance.reward(episode.turnover, episode.average_invested or 0)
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
