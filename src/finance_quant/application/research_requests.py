"""Web research requests: strict parameters, pinned snapshots and stock subsets."""

from __future__ import annotations

import copy
import json
import re
import shutil
import tempfile
from dataclasses import asdict, replace
from datetime import datetime
from os import scandir
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from zoneinfo import ZoneInfo

import pandas as pd
from filelock import FileLock

from finance_quant.application import market_download
from finance_quant.application.market_requests import (
    pool_industry_display,
    validate_market_request,
    validate_pool_filters,
)
from finance_quant.application.research_readiness import validate_score_coverage, validate_warmup
from finance_quant.checksums import file_sha256, sha256_bytes, sha256_text
from finance_quant.configuration import BacktestConfig, DataConfig, ResearchConfig
from finance_quant.data.benchmarks import benchmark_options
from finance_quant.data.execution_universe import is_fixed_snapshot, validate_execution_universe, validate_snapshot_pool
from finance_quant.data.financials import FinancialBinding, FinancialStore, covered_codes, financial_root
from finance_quant.data.historical_warehouse import warehouse_header, warehouse_option
from finance_quant.data.industries import optional_industries
from finance_quant.data.managed import atomic_json, coverage_report
from finance_quant.data.market import (
    LABEL_SNAPSHOT_LOCATION,
    LABEL_SNAPSHOT_PREFIX,
    SCORE_SNAPSHOT_LOCATION,
    SCORE_SNAPSHOT_PREFIX,
    FrozenMarketSnapshot,
    load_market,
    validate_label_snapshot_identity,
    validate_score_snapshot_identity,
)
from finance_quant.data.market_universe import market_option, market_roots
from finance_quant.data.pool_inputs import security_coverage
from finance_quant.data.shared_market import validation_counts
from finance_quant.data.snapshot_sources import snapshot_source, snapshot_source_label
from finance_quant.data.symbols import to_qlib
from finance_quant.data.validation_config import CrosscheckConfig
from finance_quant.research.allocation import allocation_config
from finance_quant.research.dynamic_weights import MIN_DYNAMIC_FACTORS
from finance_quant.research.execution_policy import COST_MODES, HISTORICAL_TAX_START
from finance_quant.research.factor_expression import VALUATION_INPUTS
from finance_quant.research.factor_library import FACTOR_LIBRARY, requires_financials, uses_financials
from finance_quant.research.financial_features import FEATURES
from finance_quant.research.fundamentals import fundamentals_for
from finance_quant.research.manual_formula import MANUAL_FORMULA, ExpressionVersion
from finance_quant.research.market_factors import market_factors
from finance_quant.research.neutralization import industry_context, parse_neutralization
from finance_quant.research.registry import EvaluationConfig, FactorConfig, FactorSpec
from finance_quant.research.universe import UniverseFilters
from finance_quant.task_contracts import FinancialVersionChanged

BENCHMARKS = [
    {"code": "000300.SH", "name": "沪深300"},
    {"code": "000905.SH", "name": "中证500"},
    {"code": "000852.SH", "name": "中证1000"},
    {"code": "000001.SH", "name": "上证指数"},
    {"code": "399001.SZ", "name": "深证成指"},
    {"code": "399006.SZ", "name": "创业板指"},
]
FACTOR_DEFINITIONS = [
    definition.public() for definition in FACTOR_LIBRARY.values() if definition.name != MANUAL_FORMULA
]


def _fields(value, required, optional=(), label="配置"):
    if not isinstance(value, dict) or not set(required).issubset(value) or set(value) - set(required) - set(optional):
        raise ValueError(f"{label}字段不完整或包含不支持的参数")
    return value


def _iso(value):
    return pd.Timestamp(value).strftime("%Y-%m-%d")


def _backtest_dict(config):
    result = asdict(config)
    if result.get("benchmark") is None:
        result.pop("benchmark", None)
    return result


def lookup_snapshot_meta(data_root: Path, snapshot_id: str, *, allow_score: bool = False) -> tuple[Path, dict, str]:
    """Bind one published leaf without opening market data or following filesystem aliases."""
    if snapshot_id.startswith(LABEL_SNAPSHOT_PREFIX) or (
        not allow_score and snapshot_id.startswith(SCORE_SNAPSHOT_PREFIX)
    ):
        raise ValueError(f"未找到可用的数据快照：{snapshot_id}")
    matches = _find_snapshot_metas(data_root, snapshot_id, allow_score=allow_score)
    if snapshot_id not in matches:
        raise ValueError(f"未找到可用的数据快照：{snapshot_id}")
    return matches[snapshot_id]


def lookup_label_snapshot_metas(data_root: Path) -> list[tuple[Path, dict, str]]:
    """Find unambiguous managed leaves that advertise a label capture."""
    return list(_find_snapshot_metas(data_root, None).values())


def _find_snapshot_metas(
    data_root: Path,
    snapshot_id: str | None,
    *,
    allow_score: bool = False,
) -> dict[str, tuple[Path, dict, str]]:

    # Manifest metadata includes security history, not the actual market rows.
    max_manifest_bytes = 1024 * 1024
    bytes_left = 32 * max_manifest_bytes
    entries_left = 4096

    def mode(path):
        try:
            return path.lstat().st_mode
        except FileNotFoundError:
            return None

    def require_direct(path):
        if path.resolve(strict=True) != path:
            raise ValueError("数据快照路径必须位于受管目录内，且不能是链接")

    def directories(parent):
        nonlocal entries_left
        parent_mode = mode(parent)
        if parent_mode is None:
            return
        require_direct(parent)
        if not S_ISDIR(parent_mode):
            raise ValueError("数据快照路径不是目录")
        # scandir streams entries; stop rather than silently scan a partial inventory.
        with scandir(parent) as entries:
            for entry in entries:
                entries_left -= 1
                if entries_left < 0:
                    raise ValueError("数据快照目录超过扫描上限，无法确认快照唯一")
                if entry.name.startswith("."):
                    continue  # Publisher staging directories are not snapshots.
                path = parent / entry.name
                if entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                    require_direct(path)
                    if not entry.is_dir(follow_symlinks=False):
                        raise ValueError("数据快照路径不能是链接")
                    yield path

    def candidates(research):
        if snapshot_id is None:
            yield from directories(research / LABEL_SNAPSHOT_LOCATION[1])
            return
        yield from directories(research / "subsets")
        for batch in directories(research / "downloads"):
            yield from directories(batch / "snapshots")
        if allow_score:
            yield from directories(research / SCORE_SNAPSHOT_LOCATION[1])

    def unique_fields(pairs):
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError("Duplicate manifest key")
            fields[key] = value
        return fields

    matches: dict[str, tuple[Path, dict, str]] = {}
    seen: set[str] = set()
    try:
        root = Path(data_root).resolve()
        research = root / "research"
        if mode(research) is not None:
            require_direct(research)
        for leaf in candidates(research):
            manifest_path = leaf / "manifest.json"
            manifest_mode = mode(manifest_path)
            if manifest_mode is None:
                continue  # A leaf without its atomically published manifest is not yet visible.
            require_direct(manifest_path)
            if not S_ISREG(manifest_mode):
                raise ValueError("数据快照清单路径不是普通文件")
            with manifest_path.open("rb") as manifest_file:
                payload = manifest_file.read(min(max_manifest_bytes, bytes_left) + 1)
            if len(payload) > max_manifest_bytes:
                raise ValueError("数据快照清单超过大小上限")
            bytes_left -= len(payload)
            if bytes_left < 0:
                raise ValueError("数据快照清单超过读取总量上限，无法确认快照唯一")
            try:
                manifest = json.loads(payload, object_pairs_hook=unique_fields)
            except (ValueError, RecursionError) as error:
                raise ValueError("无法读取数据快照清单，无法确认快照唯一") from error
            if not isinstance(manifest, dict) or not isinstance(manifest.get("id"), str) or not manifest["id"]:
                raise ValueError("无法读取数据快照清单标识，无法确认快照唯一")
            identifier = manifest["id"]
            if snapshot_id is not None and identifier != snapshot_id:
                continue
            relative = leaf.relative_to(root)
            if snapshot_id is None:
                try:
                    validate_label_snapshot_identity(relative, manifest)
                except ValueError:
                    continue
                if identifier in seen:
                    matches.pop(identifier, None)
                    continue
                seen.add(identifier)
            else:
                validate_score_snapshot_identity(relative, manifest)
                validate_label_snapshot_identity(relative, manifest)
            if mode(leaf / "rejected.json") is not None:
                if snapshot_id is None:
                    continue
                raise ValueError(f"数据快照已被隔离：{snapshot_id}")
            if identifier in matches:
                raise ValueError(f"数据快照标识重复：{snapshot_id}")
            if "snapshot_path" in manifest and manifest["snapshot_path"] != f"snapshots/{leaf.name}":
                if snapshot_id is None:
                    continue
                raise ValueError("数据快照清单指向其他路径")
            files = manifest.get("files")
            if not isinstance(files, dict) or set(files) != {"market.parquet", "benchmark.parquet", "calendar.parquet"}:
                if snapshot_id is None:
                    continue
                raise ValueError("数据快照文件摘要不完整")
            if any(
                not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                for digest in files.values()
            ):
                if snapshot_id is None:
                    continue
                raise ValueError("数据快照文件摘要无效")
            matches[identifier] = relative, manifest, sha256_bytes(payload)
    except (OSError, RuntimeError) as error:
        # Missing published manifests are handled explicitly; any other I/O failure
        # means the scan cannot prove uniqueness, even if it already saw a match.
        raise ValueError("无法读取数据快照目录或清单，无法确认快照唯一") from error
    return matches


def snapshot_registry(data_root: Path) -> dict:
    """Only published, valid snapshots below server-controlled locations are selectable.

    ``research/downloads`` holds fixed-pool exports of the shared market download;
    ``research/subsets`` holds stock-pool projections created for submitted research.
    """
    root = data_root.resolve()
    paths = [
        *sorted(root.glob("research/downloads/*/snapshots/*")),
        *sorted(root.glob("research/subsets/*")),
    ]
    found = {}
    for path in paths:
        try:
            if not path.resolve().is_relative_to(root) or not (path / "manifest.json").is_file():
                continue
            market, benchmark, calendar, manifest = load_market(path)
            identifier = manifest["id"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", identifier):
                continue
            found.setdefault(identifier, (market, benchmark, calendar, manifest))
        except (OSError, ValueError, KeyError, TypeError):
            # Quarantined, partially published and corrupt data is never offered.
            continue
    return found


def pool_capabilities(mode, *, filtered=False, fixed=True):
    """A null reason means supported. Only a plain fixed pool supports early evidence."""
    snapshot = mode == "snapshot" and fixed
    return {
        "saved_formulas": (
            None
            if snapshot or mode in ("index_warehouse", "market_warehouse")
            else "已保存公式需要受管固定快照、沪深300历史成分或全市场行情仓库"
        ),
        "early_allocation": None if snapshot and not filtered else "提前调权或提前冻结证据需要未筛选的固定股票池",
    }


def validate_allocation_scope(data, policy, start, *, fixed=True):
    reason = pool_capabilities(data["mode"], filtered="filters" in data, fixed=fixed)["early_allocation"]
    if reason and ("weight_start" in policy or policy.get("holdout_start", start) < start):
        raise ValueError(reason)


def research_options(
    data_root: Path,
    runs_root: Path,
    *,
    industry_version=None,
    financial_version=None,
    allow_latest_references=True,
    frozen_snapshot: FrozenMarketSnapshot | None = None,
) -> dict:
    registry = (
        snapshot_registry(data_root)
        if frozen_snapshot is None
        else {frozen_snapshot.inputs[3]["id"]: frozen_snapshot.inputs}
    )
    snapshots = []
    for identifier, (market, _, calendar, manifest) in registry.items():
        names = market.drop_duplicates("instrument").set_index("instrument")["name"].to_dict()
        codes = [{"code": code, "name": names.get(to_qlib(code), code)} for code in sorted(manifest["codes"])]
        source_label = snapshot_source_label(manifest)
        snapshots.append(
            {
                "id": identifier,
                "label": f"{source_label} · {len(codes)}只 · {_iso(manifest['start'])} 至 {_iso(manifest['end'])}",
                "start": _iso(manifest["start"]),
                "end": _iso(manifest["end"]),
                "trading_days": manifest.get("trading_days", int(calendar.is_open.sum())),
                "trading_dates": calendar.loc[
                    calendar.is_open
                    & calendar.date.between(pd.Timestamp(manifest["start"]), pd.Timestamp(manifest["end"])),
                    "date",
                ]
                .dt.strftime("%Y-%m-%d")
                .tolist(),
                "benchmark": manifest.get("benchmark", "000300.SH"),
                "is_subset": "projection" in manifest,
                "fixed_pool": is_fixed_snapshot(manifest),
                "market_fields": sorted(map(str, market.columns)),
                "is_synthetic": manifest.get("is_synthetic") is True
                and manifest.get("universe_type") == "fixed_user_selection",
                "codes": codes,
                "formula_valuation_fields": [
                    field for field in VALUATION_INPUTS if field in market and market[field].gt(0).any()
                ],
                **security_coverage(manifest["snapshot_dir"], manifest, sorted(manifest["codes"])),
                "validation_mode": manifest.get("cross_validation", {}).get("mode", "off"),
                "source": snapshot_source(manifest),
            }
        )
    # Shared exports are listed before derived subsets; the first export is the default.
    snapshots.sort(key=lambda row: row["is_subset"])
    selected = snapshots[0] if snapshots else None
    end = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    data = (
        {"mode": "snapshot", "snapshot_id": selected["id"], "codes": [c["code"] for c in selected["codes"]]}
        if selected
        else {"mode": "snapshot", "snapshot_id": None, "codes": []}
    )

    # A fixed-pool selection handoff must validate its source against the pinned
    # snapshot only. Interactive options still enumerate all selectable datasets.
    historical_indices = []
    market_universes = []
    if frozen_snapshot is None:
        historical_indices = [
            option for root in market_download.warehouse_roots(data_root) if (option := warehouse_option(root))
        ]
        market_universes = [option for root in market_roots(data_root) if (option := market_option(root))]
    if not selected and historical_indices:
        # Only a CSI 300 version exists: default to its newest research range.
        latest = historical_indices[0]
        end = latest["end"]
        start = max(latest["start"], str(int(end[:4]) - 1) + "-03-03")
        start = next((day for day in latest["trading_dates"] if day >= start), latest["start"])
    elif selected:
        calendar = registry[selected["id"]][2]
        days = pd.DatetimeIndex(
            calendar.loc[
                calendar.is_open
                & calendar.date.between(pd.Timestamp(selected["start"]), pd.Timestamp(selected["end"])),
                "date",
            ]
        )
        start = days[min(21, len(days) - 1)].strftime("%Y-%m-%d")
        end = selected["end"]
    elif market_universes:
        latest = market_universes[0]
        end = latest["end"]
        history = max(spec.lookback for spec in FactorConfig().specs) + 1
        start = latest["trading_dates"][min(history, len(latest["trading_dates"]) - 1)]
        start = max(start, latest["start"])
        data = {"mode": "market_warehouse", "warehouse_id": latest["id"], "filters": UniverseFilters().as_dict()}
    else:
        start = str(int(end[:4]) - 1) + "-03-03"
    backtest = BacktestConfig(start, end, topk=min(3, len(data.get("codes", [])) or 3))
    factors, evaluation = FactorConfig(), EvaluationConfig.automatic()
    neutralization = parse_neutralization()

    industry = optional_industries(industry_version) if industry_version or allow_latest_references else None
    financial = (
        financial_summary(data_root, version=financial_version)
        if financial_version or allow_latest_references
        else None
    )
    return {
        "capabilities": {
            "snapshot": pool_capabilities("snapshot"),
            "filtered": pool_capabilities("snapshot", filtered=True),
            "warehouse": pool_capabilities("market_warehouse"),
            "financial_fields": None if financial else "当前没有已发布的财务版本",
            "industry": None if industry else "历史行业数据尚未准备，暂不能开启行业中性化。",
            "allocation": None,
            "minimum_dynamic_factors": MIN_DYNAMIC_FACTORS,
            "historical_tax_start": HISTORICAL_TAX_START,
            "cost_modes": list(COST_MODES),
        },
        "snapshots": [
            {**row, "financial_coverage": coverage_row(financial, [code["code"] for code in row["codes"]], data_root)}
            for row in snapshots
        ],
        "historical_indices": [
            {**row, "financial_coverage": coverage_row(financial, row["codes"], data_root)}
            for row in historical_indices
        ],
        "market_universes": [
            {**row, "financial_coverage": coverage_row(financial, row["codes"], data_root)} for row in market_universes
        ],
        "financial_data": financial,
        "comparison_benchmarks": benchmark_options(),
        "industry_data": (
            {
                **{
                    k: industry.manifest[k]
                    for k in ["id", "source", "rows", "instruments", "policy", "point_in_time_certified"]
                },
                "data_asof": industry.data_asof,
                "levels": industry.levels,
                "sectors": industry.frame[["level", "industry_code", "industry_name"]]
                .drop_duplicates()
                .sort_values(["level", "industry_code"])
                .to_dict("records"),
            }
            if industry
            else None
        ),
        "factor_definitions": FACTOR_DEFINITIONS,
        "benchmarks": BENCHMARKS,
        "defaults": {
            "name": "我的研究",
            "data": data,
            "backtest": _backtest_dict(backtest),
            "factors": factors.as_list(),
            "evaluation": evaluation.as_dict(),
            **({"neutralization": neutralization.as_dict()} if neutralization.as_dict() != {"mode": "off"} else {}),
        },
        "limits": {"max_codes": max((len(item["codes"]) for item in snapshots), default=0), "max_queued_tasks": 20},
    }


def financial_summary(data_root: Path, *, version=None) -> dict | None:
    """Current financial version, described for the research form and the data page."""

    store = FinancialStore(financial_root(data_root))
    try:
        manifest = store.version(version) if version else store.current()
    except (OSError, ValueError):
        return None
    if manifest is None:
        return None
    stocks = manifest["stocks"]
    periods = sorted(entry["latest_period"] for entry in stocks.values() if entry["latest_period"])
    return {
        "version": manifest["id"],
        "created_at": manifest.get("created_at"),
        "codes": len(stocks),
        "rows": sum(entry["rows"] for entry in stocks.values()),
        "quarantined": sum(entry["quarantined"] for entry in stocks.values()),
        "latest_report_period": periods[-1] if periods else None,
        "earliest_report_period": periods[0] if periods else None,
        "calendar_start": manifest["calendar"]["start"],
        "calendar_end": manifest["calendar"]["end"],
        "policy": manifest["policy"],
        "point_in_time_certified": False,
    }


def coverage_row(financial: dict | None, codes, data_root: Path) -> dict | None:
    """How many of these codes hold a usable report in the current financial version."""
    if financial is None:
        return None

    try:
        manifest = FinancialStore(financial_root(data_root)).version(financial["version"])
    except (OSError, ValueError, KeyError):
        return {"covered": 0, "total": len(set(codes))}
    covered = covered_codes(manifest, codes)
    total = len(set(codes))
    # A partially covered dataset needs per-stock membership for the custom stock selector.
    return {
        "covered": len(covered),
        "total": total,
        **({"covered_codes": covered} if 0 < len(covered) < total else {}),
    }


def builtin_factor(item) -> FactorSpec:
    return FactorSpec(
        **_fields(item, ("name", "weight"), ("window", "skip", "baseline_window", "id", "missing_policy"), "因子")
    )


def research_name(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise ValueError("研究名称须为1至80个字符，不含换行")
    return name.strip()


def validate_request(
    document: dict,
    data_root: Path,
    runs_root: Path,
    *,
    financials=None,
    defer_scoring=False,
    references_frozen=False,
    frozen_snapshot: FrozenMarketSnapshot | None = None,
    warehouse_source: tuple[Path, str] | None = None,
    bound_factors: FactorConfig | None = None,
) -> tuple[dict, dict]:
    _fields(
        document,
        ("name", "data", "backtest", "factors", "evaluation"),
        ("neutralization", "financial_policy", "allocation", "financial_version"),
        label="研究",
    )
    neutralization = parse_neutralization(document.get("neutralization"))
    if references_frozen:
        neutralization = replace(neutralization, allow_latest=False)
    industry = industry_context(neutralization) if "neutralization" in document else None
    neutral_extra = {}
    if "neutralization" in document:
        neutral_extra = {
            "neutralization": {
                **neutralization.as_dict(),
                **({"industry_version": industry.manifest["id"]} if industry else {}),
            }
        }
        neutralization = replace(
            neutralization, industry_version=neutral_extra["neutralization"].get("industry_version")
        )
    name = research_name(document["name"])
    _fields(document["backtest"], ("start", "end"), tuple(BacktestConfig.__dataclass_fields__)[2:], "回测")
    backtest = BacktestConfig(**document["backtest"])
    if neutralization.mode == "industry":
        industry.validate_range(backtest.end)
    _fields(document["evaluation"], (), tuple(EvaluationConfig.__dataclass_fields__), "因子评估")
    evaluation = EvaluationConfig(**document["evaluation"])
    factor_list = document["factors"]
    if not isinstance(factor_list, list):
        raise ValueError("请选择因子并设置权重")
    factors = bound_factors or FactorConfig(tuple(builtin_factor(item) for item in factor_list))
    if "financial_version" in document and not references_frozen and financials is None:
        binding = pin_displayed_financials(factors, data_root, document["financial_version"])
        if not uses_financials(factors):
            binding = None
    else:
        binding = financials if financials is not None or references_frozen else pin_financials(factors, data_root)
    if any(spec.name == "gross_margin_ttm" for spec in factors.specs) and not neutralization.industry_version:
        industry = industry_context(neutralization)
        if industry:
            neutral_extra = {
                "neutralization": {**neutralization.as_dict(), "industry_version": industry.manifest["id"]}
            }
            neutralization = replace(neutralization, industry_version=industry.manifest["id"])
    financial_extra = {"financials": binding.as_dict()} if binding else {}
    if "allocation" in document:
        financial_extra["allocation"] = allocation_config(
            document["allocation"], factors.weights, backtest.start, backtest.end
        )
    obj = document["data"]
    if not isinstance(obj, dict) or obj.get("mode") not in {"snapshot", "index_warehouse", "market_warehouse"}:
        raise ValueError("请选择数据集：固定股票池快照、沪深300历史成分或全市场行情仓库")
    policy = financial_extra.get("allocation", {})
    validate_allocation_scope(obj, policy, backtest.start)
    if obj["mode"] == "market_warehouse":
        selected, pins, option = validate_market_request(
            obj, data_root, backtest, factors, evaluation, warehouse_source=warehouse_source
        )
        evaluation.validate_pool(len(selected.get("codes") or option["codes"]))
        neutral_extra = pool_industry_display(selected, neutral_extra, neutralization)
        require_financial_coverage(binding, option["codes"], factors)
        if binding:
            pins["financials"] = binding.as_dict()
        return {
            "name": name.strip(),
            "data": selected,
            "backtest": _backtest_dict(backtest),
            "factors": factors.as_list(),
            "evaluation": evaluation.as_dict(),
            **neutral_extra,
            **financial_extra,
        }, pins
    if obj["mode"] == "index_warehouse":
        _fields(obj, ("mode", "warehouse_id"), ("filters",), label="历史成分仓库")

        root, expected_sha = warehouse_source or (
            next(
                (
                    r
                    for r in market_download.warehouse_roots(data_root)
                    if (o := warehouse_option(r)) and o["id"] == obj["warehouse_id"]
                ),
                None,
            ),
            None,
        )
        option = warehouse_option(root, expected_sha=expected_sha) if root is not None else None
        if option is None or obj["warehouse_id"] != option["id"]:
            raise ValueError("沪深300历史成分版本不存在或已变化，请刷新数据列表")
        _, calendar, digest = warehouse_header(root, expected_sha=expected_sha)
        if not option["start"] <= backtest.start <= backtest.end <= option["end"]:
            raise ValueError("回测区间超出历史仓库研究范围")
        sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
        if pd.Timestamp(backtest.start) not in sessions or pd.Timestamp(backtest.end) not in sessions:
            raise ValueError("回测起止日期必须为交易日")
        if ((sessions >= pd.Timestamp(backtest.start)) & (sessions <= pd.Timestamp(backtest.end))).sum() <= max(
            evaluation.horizons
        ):
            raise ValueError("回测交易日数须超过最长评估持有期")
        evaluation.validate_pool(min(300, len(option["codes"])))
        if backtest.topk > 300 or backtest.initial_cash > 1e12:
            raise ValueError("目标持股最多300只，资金不超过一万亿元")
        validate_warmup(option["data_start"], option["end"], backtest.start, factors, calendar)
        filter_extra = (
            {"filters": validate_pool_filters(obj["filters"], option, backtest, factors, calendar)}
            if "filters" in obj
            else {}
        )
        if filter_extra:
            neutral_extra = pool_industry_display(filter_extra, neutral_extra, neutralization)
        require_financial_coverage(binding, option["codes"], factors)
        normalized = {
            "name": name.strip(),
            "data": {"mode": "index_warehouse", "warehouse_id": option["id"], **filter_extra},
            "backtest": _backtest_dict(backtest),
            "factors": factors.as_list(),
            "evaluation": evaluation.as_dict(),
        }
        normalized.update(neutral_extra)
        normalized.update(financial_extra)
        pins = {"mode": "index_warehouse", "warehouse_dir": str(root.resolve()), "manifest_sha256": digest}
        if binding:
            pins["financials"] = binding.as_dict()
        return normalized, pins
    _fields(obj, ("mode", "snapshot_id", "codes"), ("filters",), label="快照")
    identifier = obj["snapshot_id"]
    if frozen_snapshot is not None:
        market, _, calendar, manifest = frozen_snapshot.inputs
        if identifier != manifest["id"]:
            raise ValueError("请求的快照标识与提交时冻结版本不一致")
    else:
        if not isinstance(identifier, str) or identifier not in (registry := snapshot_registry(data_root)):
            raise ValueError("数据快照不存在或未通过校验，请刷新数据列表")
        market, _, calendar, manifest = registry[identifier]
    data = DataConfig(
        Path(manifest["snapshot_dir"]),
        manifest["start"],
        manifest["end"],
        obj["codes"],
        manifest.get("benchmark", "000300.SH"),
        CrosscheckConfig(manifest.get("cross_validation", {}).get("mode", "off")),
    )
    validate_snapshot_pool(data.codes, manifest)
    evaluation.validate_pool(len(data.codes))
    if policy:
        validate_allocation_scope(obj, policy, backtest.start, fixed=is_fixed_snapshot(manifest))
    if bound_factors:
        validate_expression_fields([factors], market.columns)
    execution = {
        "mode": "snapshot",
        "snapshot_dir": str(data.root),
        "data_version": manifest["id"],
        "files": manifest["files"],
        **({"financials": binding.as_dict()} if binding else {}),
    }
    normalized_data = {"mode": "snapshot", "snapshot_id": identifier, "codes": sorted(data.codes)}
    if backtest.initial_cash > 1e12:
        raise ValueError("初始资金不能超过一万亿元")
    require_financial_coverage(binding, list(data.codes), factors)
    config = ResearchConfig(
        data, backtest, runs_root, factors, evaluation, neutralization, binding, financial_extra.get("allocation")
    )
    if frozen_snapshot is not None:
        execution["manifest_sha256"] = frozen_snapshot.manifest_sha256
    if "filters" in obj:
        if frozen_snapshot is None:
            execution["manifest_sha256"] = file_sha256(Path(manifest["snapshot_dir"]) / "manifest.json")
        validate_warmup(data.start, data.end, backtest.start, factors, calendar)
        sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
        if (
            pd.Timestamp(backtest.start) not in sessions
            or pd.Timestamp(backtest.end) not in sessions
            or not _iso(manifest["start"]) <= backtest.start <= backtest.end <= _iso(manifest["end"])
        ):
            raise ValueError("回测区间须在所选行情范围内，且起止为交易日")
        if len(sessions[(sessions >= backtest.start) & (sessions <= backtest.end)]) <= max(evaluation.horizons):
            raise ValueError("回测交易日数须超过最长评估持有期")
        option = {
            "data_start": _iso(manifest["start"]),
            **security_coverage(manifest["snapshot_dir"], manifest, list(data.codes)),
        }
        normalized_data["filters"] = validate_pool_filters(obj["filters"], option, backtest, factors, calendar)
        neutral_extra = pool_industry_display(normalized_data, neutral_extra, neutralization)
    else:
        validate_research_data(config, market, calendar, check_scores=not defer_scoring)
    return {
        "name": name.strip(),
        "data": normalized_data,
        "backtest": _backtest_dict(backtest),
        "factors": factors.as_list(),
        "evaluation": evaluation.as_dict(),
        **neutral_extra,
        **financial_extra,
    }, execution


def pin_financials(factors: FactorConfig, data_root: Path):
    """Pin the current financial version when any factor needs statements."""

    return _pin_financials(data_root, required=requires_financials(factors)) if uses_financials(factors) else None


def pin_displayed_financials(factors: FactorConfig, data_root: Path, version: str | None) -> FinancialBinding | None:
    """Verify the displayed version and reuse the same binding snapshot for submission."""
    if version is not None and not isinstance(version, str):
        raise ValueError("财务版本须为版本号或空值")
    binding = _pin_financials(data_root, required=False)
    if version != (binding.version if binding else None):
        raise FinancialVersionChanged("当前财务版本已更新，请刷新财务版本并确认后重新提交。")
    required = requires_financials(factors) or any(
        spec.name == "gross_margin_ttm" and spec.missing_policy == "exclude" for spec in factors.specs
    )
    if binding is None and required:
        raise ValueError("所选因子的缺失处理需要财务数据，请发布财务版本后重新提交。")
    return binding


def pin_financials_for(configs, data_root: Path):
    """Pin for a set of alternative factor configurations (experiment candidates)."""

    return (
        _pin_financials(data_root, required=any(requires_financials(config) for config in configs))
        if any(uses_financials(config) for config in configs)
        else None
    )


def _pin_financials(data_root: Path, *, required=True):

    root = financial_root(data_root)
    manifest = FinancialStore(root).current()
    if manifest is None:
        if not required:
            return None
        raise ValueError("所选基本面因子需要财务数据：请先在“数据管理 → 财务数据”下载财务数据")
    return FinancialBinding(root, manifest["id"])


def require_financial_coverage(binding, codes, factors=None) -> None:
    """Refuse a request whose universe holds no usable report in the pinned version."""
    if binding is None or (factors is not None and not requires_financials(factors)):
        return

    manifest = FinancialStore(binding.root).version(binding.version)
    covered = covered_codes(manifest, codes)
    if not covered:
        raise ValueError("所选股票在该财务数据版本中没有任何财报，请先更新财务数据或更换股票池")
    if len(covered) < 2:
        raise ValueError(f"该财务数据版本只覆盖 {len(covered)} 只所选股票，不足以进行横截面评分")


def request_config(
    request: dict,
    data: DataConfig,
    runs_root: Path,
    data_root: Path,
    *,
    references_frozen=False,
    bound_factors: FactorConfig | None = None,
) -> ResearchConfig:

    pinned = request.get("financials", {}).get("version")
    binding = FinancialBinding.from_dict(financial_root(data_root), request["financials"]) if pinned else None
    return ResearchConfig(
        data,
        BacktestConfig(**request["backtest"]),
        runs_root,
        bound_factors or FactorConfig(tuple(FactorSpec(**item) for item in request["factors"])),
        EvaluationConfig(**request["evaluation"]),
        replace(parse_neutralization(request.get("neutralization")), allow_latest=not references_frozen),
        binding,
        request.get("allocation"),
    )


def validate_expression_fields(configs, columns):
    fields = {
        field
        for config in configs
        for spec in config.specs
        if isinstance(spec.formula_version, ExpressionVersion)
        for field in spec.formula_version.expression.market_fields
    }
    if missing := fields.difference(columns):
        raise ValueError(f"所选因子缺少数据字段：{', '.join(sorted(missing))}")


def validate_research_data(config: ResearchConfig, market, calendar, *, check_scores=True) -> None:
    validate_execution_universe(config.data.codes)
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
    start, end = pd.Timestamp(config.backtest.start), pd.Timestamp(config.backtest.end)
    if start not in sessions or end not in sessions:
        raise ValueError("回测起止日期必须是实际交易日")
    if end > market.date.max():
        raise ValueError("回测结束日期超出已有行情")
    left, right = sessions.get_loc(start), sessions.get_loc(end)
    if left == 0:
        raise ValueError("回测开始前至少需要一个交易日的评分数据，请延后开始日期")
    if right - left + 1 <= max(config.evaluation.horizons):
        raise ValueError("回测交易日数须超过最长评估持有期；可延长回测或调小评估持有期")
    validate_warmup(config.data.start, config.data.end, config.backtest.start, config.factors, calendar)
    if config.allocation:
        first = config.allocation.get("weight_start", config.backtest.start)
        holdout = config.allocation.get("holdout_start")
        if first not in sessions or sessions.get_loc(first) < 2:
            raise ValueError("调权起点须为交易日，且至少有两个前置交易日")
        if holdout and (holdout not in sessions or not sessions.get_loc(holdout)):
            raise ValueError("留出起点须为有前置历史的交易日")
    # Inspect dependencies without calculating a panel or loading financial statements.
    # A fillable earnings yield can score missing valuations. An expression still needs
    # every market column it references, even when another factor permits imputation.
    validate_expression_fields([config.factors], market.columns)
    required: set[str] = set()
    for spec in config.factors.specs:
        if not isinstance(spec.formula_version, ExpressionVersion) and (
            spec.name != "value" or spec.missing_policy == "exclude"
        ):
            required.update(set(FACTOR_LIBRARY[spec.name].required_fields).difference(FEATURES))
    if missing := required.difference(market.columns):
        raise ValueError(f"所选因子缺少数据字段：{', '.join(sorted(missing))}")
    saved = any(spec.saved_formula is not None for spec in config.factors.specs)
    if not check_scores and not saved:
        return
    codes = {to_qlib(code) for code in config.data.codes}
    selected = market.loc[market.instrument.isin(codes)]
    if saved:
        expected = sessions[(sessions >= pd.Timestamp(config.data.start)) & (sessions <= pd.Timestamp(config.data.end))]
        if (
            len(selected) != len(expected) * len(codes)
            or selected.duplicated(["instrument", "date"]).any()
            or not selected.date.isin(expected).all()
        ):
            raise ValueError("公式混选要求每只所选股票覆盖固定快照的全部交易日")
    if not check_scores:
        return
    try:
        result = market_factors(
            selected,
            "preflight",
            config.factors,
            neutralization=config.neutralization,
            financials=fundamentals_for(config.financials, config.factors, selected),
            exchange_calendar=sessions if saved else None,
        )
    except ValueError as error:
        if str(error).startswith(
            ("行业中性化", "历史行业", "所选因子缺少数据字段", "有效评分不足", "因子输入股票池", "所选基本面因子")
        ):
            raise
        raise ValueError("历史预热数据不足或所选因子没有有效值，请缩短窗口或延后回测开始日期") from None
    validate_score_coverage(config.backtest, sessions, result["metadata"])


def project_snapshot(
    snapshot_dir: Path, codes: tuple[str, ...], data_root: Path, *, frozen_parent: FrozenMarketSnapshot | None = None
) -> Path:
    """Recompute the scoring universe without altering or advancing the source snapshot."""
    market, benchmark, calendar, parent = frozen_parent.inputs if frozen_parent else load_market(snapshot_dir)
    if set(codes) == set(parent["codes"]):
        return Path(parent["snapshot_dir"])
    if not set(codes).issubset(parent["codes"]):
        raise ValueError("股票池超出父快照")
    projection = {
        "parent_data_version": parent["id"],
        "parent_files": parent["files"],
        "codes": sorted(codes),
        "code_sha256": file_sha256(Path(__file__)),
    }
    digest = sha256_text(json.dumps(projection, sort_keys=True))[:20]
    target = data_root / "research/subsets" / digest
    target.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(target.with_suffix(".lock"), timeout=0):
        if target.exists():
            saved = load_market(target)[3]
            if saved.get("projection") != projection:
                raise ValueError("派生快照与已有内容冲突")
            return target
        chosen = market.loc[market.instrument.isin({to_qlib(code) for code in codes})].copy()
        sessions = pd.DatetimeIndex(
            calendar.loc[
                calendar.is_open & calendar.date.between(pd.Timestamp(parent["start"]), pd.Timestamp(parent["end"])),
                "date",
            ]
        )
        coverage = coverage_report(chosen, benchmark, sessions, codes, parent.get("benchmark", "000300.SH"))
        if coverage["status"] != "complete":
            raise ValueError("所选股票池数据不完整")
        manifest = copy.deepcopy(parent)
        for key in ("snapshot_path", "snapshot_dir"):
            manifest.pop(key, None)
        manifest.update(
            id="subset-" + digest, codes=sorted(codes), rows=len(chosen), coverage=coverage, projection=projection
        )
        if manifest.get("schema_version") == "market-v4-shared":
            manifest["validation_counts"] = validation_counts(chosen)
        if "cross_validation" in manifest:
            report = manifest["cross_validation"]
            report["stocks"] = [s for s in report["stocks"] if s["code"] in codes]
            report["fallback_codes"] = [s["code"] for s in report["stocks"] if s["status"] == "fallback"]
            report["conflict_codes"] = []
            report["status"] = "fallback" if report["fallback_codes"] else "verified"
            coverage["cross_validation"] = report
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=target.parent))
        try:
            chosen.to_parquet(staging / "market.parquet", index=False)
            for name in ("benchmark.parquet", "calendar.parquet"):
                shutil.copyfile(Path(parent["snapshot_dir"]) / name, staging / name)
            manifest["files"] = {
                name: file_sha256(staging / name)
                for name in ("market.parquet", "benchmark.parquet", "calendar.parquet")
            }
            if frozen_parent and any(
                manifest["files"][name] != parent["files"][name] for name in ("benchmark.parquet", "calendar.parquet")
            ):
                raise ValueError("派生快照的基准或交易日历与冻结版本不一致")
            atomic_json(staging / "manifest.json", manifest)
            load_market(staging)
            staging.rename(target)
        finally:
            if staging.exists():
                # Only the three files and manifest created by this call are removed.
                for name in ("market.parquet", "benchmark.parquet", "calendar.parquet", "manifest.json"):
                    (staging / name).unlink(missing_ok=True)
                staging.rmdir()
        return target
