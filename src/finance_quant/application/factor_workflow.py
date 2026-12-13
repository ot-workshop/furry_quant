"""Versioned factor artifacts shared by execution and research diagnostics."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from filelock import FileLock, Timeout

from finance_quant.application.research_readiness import validate_score_coverage
from finance_quant.data.financials import FinancialBinding
from finance_quant.data.market import FrozenMarketSnapshot, load_market
from finance_quant.provenance import fingerprint, source_provenance
from finance_quant.research.allocation import SectionAllocation, execution_market
from finance_quant.research.dynamic_weights import market_evidence, signal_visibility
from finance_quant.research.fundamentals import financial_provenance, fundamentals_for
from finance_quant.research.manual_formula import MANUAL_FORMULA
from finance_quant.research.market_factors import market_factors
from finance_quant.research.neutralization import NeutralizationConfig, industry_context
from finance_quant.research.registry import FactorConfig
from finance_quant.storage import ResultStore

__all__ = ["fingerprint", "load_configured_snapshot", "publish_factor_run", "source_provenance"]


def load_configured_snapshot(config, *, frozen_snapshot: FrozenMarketSnapshot | None = None):
    if frozen_snapshot is not None and config.data.root != frozen_snapshot.root:
        raise ValueError("Configured data must name the frozen leaf")
    snapshot = frozen_snapshot.inputs if frozen_snapshot is not None else load_market(config.data.root)
    manifest = snapshot[3]
    if (
        set(manifest["codes"]) != set(config.data.codes)
        or manifest["start"] != config.data.start
        or manifest["end"] != config.data.end
        or manifest.get("benchmark", "000300.SH") != config.data.benchmark
        or manifest.get("cross_validation", {}).get("mode", "off") != config.data.validation.mode
    ):
        raise ValueError(
            "Published snapshot differs from configured data range, stock pool or benchmark; run download with this config first"
        )
    return snapshot


def allocation_binding(config):
    if not config.allocation:
        return None
    return {"start": config.backtest.start, "end": config.backtest.end, "policy": config.allocation}


def fixed_signal_visibility(market, manifest, sessions, config):
    """Check explicit quote availability for both sample intersection and full ranking."""
    if not any(name in market for name in ("close_available_at", "adjustment_available_at")):
        return None
    evidence, statuses = market_evidence(execution_market(market, manifest))
    return signal_visibility(
        market.instrument.unique(),
        pd.DatetimeIndex(sessions if sessions is not None else sorted(market.date.unique())),
        config,
        evidence,
        statuses,
        include_suspended=True,
    )


def publish_factor_run(
    market,
    manifest: dict,
    runs_dir: Path,
    config: FactorConfig | None = None,
    neutralization=None,
    *,
    result_store=None,
    allocation=None,
    on_progress=None,
    coverage_for=None,
    scoring_universe=None,
    sessions=None,
    financials: FinancialBinding | None = None,
    frozen_snapshot: FrozenMarketSnapshot | None = None,
) -> dict:
    config = config or FactorConfig()
    if frozen_snapshot is None and any(spec.name == MANUAL_FORMULA for spec in config.specs):
        raise ValueError("Manual formulas require the local workflow with a verified snapshot")

    neutralization = neutralization or NeutralizationConfig()
    industry = industry_context(neutralization)
    provenance = {
        **source_provenance(),
        "data_version": manifest["id"],
        "factors": config.as_list(),
        "neutralization": neutralization.as_dict(),
        **({"allocation": allocation} if allocation else {}),
        **financial_provenance(financials, config),
    }
    if scoring_universe is not None:
        provenance["scoring_sample"] = {"policy": "signal_date_common_v1", "sha256": fingerprint(scoring_universe)}
    if industry:
        provenance["industry_version"] = industry.manifest["id"]
    if frozen_snapshot is not None:
        provenance["frozen_snapshot"] = frozen_snapshot.binding()
    run_id = "real-factors-" + fingerprint(provenance)
    store = result_store or ResultStore(runs_dir)
    locks = runs_dir / ".locks"
    locks.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(locks / (run_id + ".lock"), timeout=0):
            if store.exists("factors", run_id):
                existing = store.get("factors", run_id)
                if existing["metadata"]["provenance"] != provenance:
                    raise ValueError("Factor artifact provenance conflict")
                if coverage_for is not None:
                    validate_score_coverage(coverage_for, sessions, existing["metadata"])
                return existing
            visible = None if allocation else fixed_signal_visibility(market, manifest, sessions, config)
            result = market_factors(
                market,
                manifest["id"],
                config,
                neutralization=neutralization,
                visible=visible,
                scoring_universe=scoring_universe,
                on_progress=on_progress,
                allocation=SectionAllocation(market, sessions, config, allocation, manifest, on_progress=on_progress)
                if allocation
                else None,
                industry_history=industry,
                financials=fundamentals_for(financials, config, market),
                exchange_calendar=(
                    frozen_snapshot.inputs[2].loc[lambda frame: frame["is_open"], "date"]
                    if frozen_snapshot is not None
                    else None
                ),
            )
            if coverage_for is not None:
                validate_score_coverage(coverage_for, sessions, result["metadata"])
            result["metadata"].update(
                id=run_id, provenance=provenance, created_at=datetime.now(timezone.utc).isoformat()
            )
            result["metadata"].update(
                source=manifest.get("source", "third_party_tushare_compatible"),
                is_synthetic=manifest.get("is_synthetic") is True,
            )
            if manifest.get("cross_validation"):
                result["metadata"]["cross_validation"] = {
                    "policy": manifest["cross_validation"]["policy"],
                    "status": manifest["cross_validation"]["status"],
                    "stocks": [
                        {k: row[k] for k in ["code", "status", "price_source", "adjustment_source"]}
                        for row in manifest["cross_validation"]["stocks"]
                    ],
                }
                result["metadata"]["notes"] += [
                    "联合数据：回退股票的整段行情与复权来自BaoStock；估值仍取自Tushare，详见数据管理中的来源报告"
                ]
            store.publish("factors", run_id, result)
            return result
    except Timeout:
        raise ValueError("This factor configuration is already running") from None
