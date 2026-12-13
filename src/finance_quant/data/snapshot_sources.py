"""Presentation labels backed by explicit fixed-pool snapshot provenance."""

from collections.abc import Mapping

from finance_quant.checksums import sha256_text
from finance_quant.data.benchmarks import BENCHMARKS
from finance_quant.data.providers.tushare import DEFAULT_HTTP_URL

_SYNTHETIC_LABELS = {
    "synthetic-mixed-research": "合成行情（四股混选）",
    "synthetic_gbm": "合成行情（几何布朗运动）",
    "synthetic-market-and-company-financials": "合成行情（财务联调样例）",
    "synthetic_template_search_v1": "合成行情",
    "synthetic_monthly_weights": "合成行情",
    "synthetic_market_warehouse": "合成行情",
}
_SUPPLIER_LABELS = {
    "official_tushare_shared": "官方共享行情",
    "official_tushare_market_warehouse": "Tushare 行情",
    "official_tushare_historical_warehouse": "Tushare 行情",
    "tushare_baostock": "联合数据",
    "third_party_tushare_compatible": "Tushare 兼容数据",
    "baostock": "BaoStock 行情",
}
UNKNOWN_SOURCE = "unknown"
_OFFICIAL_PROVIDER_ID = sha256_text(DEFAULT_HTTP_URL)


def snapshot_source(manifest: Mapping) -> str:
    source = manifest.get("source")
    return source if isinstance(source, str) and source.strip() else UNKNOWN_SOURCE


def is_synthetic_snapshot(manifest: Mapping) -> bool:
    return manifest.get("is_synthetic") is True or (
        "is_synthetic" not in manifest and snapshot_source(manifest) in _SYNTHETIC_LABELS
    )


def snapshot_source_label(manifest: Mapping) -> str:
    source = snapshot_source(manifest)
    if is_synthetic_snapshot(manifest):
        return _SYNTHETIC_LABELS.get(source, "合成行情")
    return _SUPPLIER_LABELS.get(source, "来源未标注")


def snapshot_source_metadata(manifest: Mapping) -> dict:
    return {
        "source": snapshot_source(manifest),
        "source_label": snapshot_source_label(manifest),
        "is_synthetic": is_synthetic_snapshot(manifest),
    }


def warehouse_source_metadata(manifest: Mapping) -> dict:
    if is_synthetic_snapshot(manifest):
        source = "synthetic_market_warehouse"
    elif manifest.get("provider_id") == _OFFICIAL_PROVIDER_ID:
        source = (
            "official_tushare_historical_warehouse"
            if manifest.get("schema_version") == "historical-index-warehouse-v1"
            else "official_tushare_market_warehouse"
        )
    else:
        source = UNKNOWN_SOURCE
    return snapshot_source_metadata({"source": source})


def factor_source_name(name: str, source: Mapping) -> str:
    if name.startswith("真实行情：") and (is_synthetic_snapshot(source) or snapshot_source(source) == UNKNOWN_SOURCE):
        return snapshot_source_label(source) + "：" + name.removeprefix("真实行情：")
    return name


def snapshot_benchmark_name(manifest: Mapping, code: str) -> str:
    if is_synthetic_snapshot(manifest):
        name = "合成基准"
    elif snapshot_source(manifest) in _SUPPLIER_LABELS:
        name = BENCHMARKS.get(code, ("价格指数", "price"))[0]
    else:
        return f"基准（{code}，来源未标注）"
    return f"{name}（{code}）"
