"""Resolve and validate the frozen warehouse inputs for a comparison."""

import json
from pathlib import Path

import pandas as pd

from finance_quant.application import market_download
from finance_quant.checksums import file_sha256, sha256_bytes
from finance_quant.data.index_universe import historical_codes
from finance_quant.data.market_universe import SCHEMA, market_roots
from finance_quant.data.warehouse_files import MARKET_PROJECTION_DESCRIPTOR, MarketProjection, warehouse_files
from finance_quant.research.experiments import ExperimentPlan
from finance_quant.research.universe import parse_filters

WAREHOUSE_SCHEMAS = {
    "market_warehouse": ("market", SCHEMA),
    "index_warehouse": ("csi300", "historical-index-warehouse-v1"),
}


def _days(plan: ExperimentPlan) -> tuple[str, str]:
    return plan.periods[0].start, plan.periods[-1].end


def _warmup(data: dict, plan: ExperimentPlan) -> int:
    filters = parse_filters(data["filters"]) if "filters" in data else None
    amount = filters.amount_window - 1 if filters is not None and filters.min_avg_amount is not None else 0
    return max(amount, max(spec.lookback for candidate in plan.candidates for spec in candidate.factors.specs)) + 1


def _pinned_manifest(data_root: Path, data: dict, execution: dict | None):
    mode = data["mode"]
    prefix, schema = WAREHOUSE_SCHEMAS[mode]
    roots = market_roots(data_root) if mode == "market_warehouse" else market_download.warehouse_roots(data_root)
    if execution is not None:
        pinned = Path(execution["warehouse_dir"]).resolve()
        if pinned not in roots or execution["mode"] != mode:
            raise ValueError("已排队任务的历史仓库已不可用，请刷新数据后重新提交")
        roots = [pinned]
    for root in roots:
        try:
            raw = (root / "manifest.json").read_bytes()
        except OSError:
            continue
        digest = sha256_bytes(raw)
        if data["warehouse_id"] != f"{prefix}-{digest[:20]}":
            continue
        if execution is not None and digest != execution["manifest_sha256"]:
            break
        return root, digest, raw, schema
    raise ValueError("所选仓库版本不存在或已变化，请刷新数据列表后重新提交")


def check_warehouse(data_root: Path, data: dict, plan: ExperimentPlan, *, execution: dict | None = None):
    """Resolve the whole warehouse and validate dates and references."""
    root, digest, _ = _check_warehouse(data_root, data, plan, execution=execution)
    return root, digest


def check_market_projection(data_root: Path, data: dict, plan: ExperimentPlan) -> MarketProjection:
    """Resolve an explicit stock set and return the exact files to freeze."""
    _, _, selected = _check_warehouse(data_root, data, plan, project_market=True)
    assert selected is not None
    return selected


def _check_warehouse(data_root, data, plan, *, execution=None, project_market=False):
    root, digest, raw, schema = _pinned_manifest(data_root, data, execution)
    manifest = json.loads(raw)
    if manifest.get("schema_version") != schema or not manifest.get("assets"):
        raise ValueError("历史仓库发布不完整，请选择已发布版本")
    refs, assets = manifest["reference_files"], manifest["assets"]
    is_market = data["mode"] == "market_warehouse"
    required = {"calendar.parquet", "instruments.parquet", "benchmark.parquet"}
    if not is_market:
        required.add("memberships.parquet")
    if required - refs.keys():
        raise ValueError("历史仓库缺少已冻结的参考文件，请重新发布该版本")
    codes = None
    if project_market:
        codes = tuple(sorted(data["codes"]))
        if not is_market or len(codes) < 2 or len(set(codes)) != len(codes) or set(codes) - assets.keys():
            raise ValueError("自选股票须至少两只、不重复，且位于所选行情覆盖范围内")
    declared = tuple(warehouse_files(root, manifest, codes=codes))
    files = {relative: (path, sha) for path, relative, sha in declared}
    projection = None
    if codes is not None:
        if files.keys() & {Path("manifest.json"), Path(MARKET_PROJECTION_DESCRIPTOR)}:
            raise ValueError("历史仓库包含保留的冻结文件路径")
        projection = MarketProjection(root, raw, digest, codes, declared)

    def reference(name):
        path, sha = files[Path("reference") / name]
        if file_sha256(path) != sha:
            raise ValueError(f"历史仓库参考文件 {name} 已变化，请刷新数据后重新提交")
        return pd.read_parquet(path)

    calendar = reference("calendar.parquet")
    sessions = pd.DatetimeIndex(calendar.loc[calendar.is_open, "date"])
    if not sessions.is_unique or not sessions.is_monotonic_increasing:
        raise ValueError("历史仓库交易日历顺序或日期无效，请重新发布该版本")
    start, end = _days(plan)
    begin, finish = pd.Timestamp(start), pd.Timestamp(end)
    if not (manifest["start"] <= start <= end <= manifest["end"] and begin in sessions and finish in sessions):
        raise ValueError("回测区间须在所选仓库内，且起止为交易日")
    warmup = _warmup(data, plan)
    first = sessions.get_loc(begin)
    if first < warmup or sessions[first - warmup] < pd.Timestamp(manifest["data_start"]):
        raise ValueError(f"请选择有至少 {warmup} 个预热交易日的回测起点")

    if is_market:
        pool = data.get("codes", assets.keys())
    else:
        pool = historical_codes(reference("memberships.parquet"), begin, finish)
    if set(pool) - assets.keys():
        raise ValueError("所选股票超出冻结仓库的行情覆盖范围，请缩小选股范围")
    return root, digest, projection
