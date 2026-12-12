"""Immutable research snapshots and cached reference queries; no credentials in artifacts."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from stat import S_ISREG

import numpy as np
import pandas as pd
from pyarrow.parquet import read_schema

from finance_quant.checksums import canonical_json_sha256, file_sha256, sha256_bytes, sha256_text
from finance_quant.data.providers import (
    TushareProvider,
)
from finance_quant.data.quality import adjustment_discontinuities, published_adjustment_discontinuities
from finance_quant.data.reconciliation import validate_published_sources
from finance_quant.data.shared_market import validate_snapshot
from finance_quant.data.suspensions import invalid_halt_rows

CAPACITY_SNAPSHOT_LOCATION = ("research", "capacity")
CAPACITY_SNAPSHOT_SOURCE = "synthetic_capacity_v1"
CAPACITY_HALT_EVIDENCE = "synthetic_confirmed_full_day"

SCORE_SNAPSHOT_PREFIX = "forward-score-"
SCORE_SNAPSHOT_LOCATION = ("research", "scores")
SCORE_SNAPSHOT_TYPE = "forward-score-capture-v1"
LABEL_SNAPSHOT_PREFIX = "forward-label-"
LABEL_SNAPSHOT_LOCATION = ("research", "labels")
LABEL_SNAPSHOT_TYPE = "forward-label-capture-v1"


def managed_score_snapshot_id(manifest: dict) -> str:
    """Bind a published score version to its manifest and physical file digests."""
    return _capture_snapshot_id(SCORE_SNAPSHOT_PREFIX, manifest)


def managed_label_snapshot_id(manifest: dict) -> str:
    return _capture_snapshot_id(LABEL_SNAPSHOT_PREFIX, manifest)


def _capture_snapshot_id(prefix: str, manifest: dict) -> str:
    return prefix + canonical_json_sha256(
        {key: value for key, value in manifest.items() if key not in {"id", "snapshot_dir"}}
    )


def score_snapshot_leaf_name(manifest: dict) -> str:
    """Include both the publication operation and the content version in the leaf name."""
    version = manifest["id"].removeprefix(SCORE_SNAPSHOT_PREFIX)
    return f"{manifest['score_capture']['publication_id']}-{version[:24]}"


def label_snapshot_leaf_name(manifest: dict) -> str:
    version = manifest["id"].removeprefix(LABEL_SNAPSHOT_PREFIX)
    return f"{manifest['label_capture']['publication_id']}-{version[:24]}"


def is_score_snapshot_manifest(manifest: dict) -> bool:
    identifier = manifest.get("id")
    return manifest.get("publication_type") == SCORE_SNAPSHOT_TYPE or (
        isinstance(identifier, str) and identifier.startswith(SCORE_SNAPSHOT_PREFIX)
    )


def is_label_snapshot_manifest(manifest: dict) -> bool:
    identifier = manifest.get("id")
    return manifest.get("publication_type") == LABEL_SNAPSHOT_TYPE or (
        isinstance(identifier, str) and identifier.startswith(LABEL_SNAPSHOT_PREFIX)
    )


def validate_score_snapshot_identity(relative_path: Path, manifest: dict) -> None:
    """Cross-check the publication type, canonical location and content for internal snapshots."""
    parts = relative_path.parts
    in_score_store = len(parts) == 3 and parts[:2] == SCORE_SNAPSHOT_LOCATION
    if not in_score_store and not is_score_snapshot_manifest(manifest):
        return
    capture = manifest.get("score_capture")
    if (
        not in_score_store
        or manifest.get("publication_type") != SCORE_SNAPSHOT_TYPE
        or "snapshot_path" in manifest
        or not isinstance(capture, dict)
        or not isinstance(capture.get("publication_id"), str)
        or re.fullmatch(r"fsc-[0-9a-f]{24}", capture["publication_id"]) is None
        or manifest.get("id") != managed_score_snapshot_id(manifest)
        or parts[-1] != score_snapshot_leaf_name(manifest)
    ):
        raise ValueError("score-snapshot-identity-mismatch")


def validate_label_snapshot_identity(relative_path: Path, manifest: dict) -> None:
    parts = relative_path.parts
    in_label_store = len(parts) == 3 and parts[:2] == LABEL_SNAPSHOT_LOCATION
    if not in_label_store and not is_label_snapshot_manifest(manifest):
        return
    capture = manifest.get("label_capture")
    if (
        not in_label_store
        or manifest.get("publication_type") != LABEL_SNAPSHOT_TYPE
        or "snapshot_path" in manifest
        or not isinstance(capture, dict)
        or not isinstance(capture.get("publication_id"), str)
        or re.fullmatch(r"flc-[0-9a-f]{24}", capture["publication_id"]) is None
        or manifest.get("id") != managed_label_snapshot_id(manifest)
        or parts[-1] != label_snapshot_leaf_name(manifest)
    ):
        raise ValueError("label-snapshot-identity-mismatch")


class SnapshotFetcher:
    def __init__(self, provider: TushareProvider, root: Path):
        self.provider, self.root = provider, root
        settings = getattr(provider, "settings", None)
        origin = (
            settings.http_url
            if settings is not None
            else f"offline:{type(provider).__module__}.{type(provider).__qualname__}"
        )
        self.provider_id = sha256_text(origin)
        self.root.mkdir(parents=True, exist_ok=True)
        self.requests: list[dict] = []

    def get(self, api: str, **params) -> pd.DataFrame:
        if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", api) is None:
            raise ValueError("Invalid dataset API identifier")
        if any(key.lower() in {"token", "password", "secret", "authorization"} for key in params):
            raise ValueError("Credentials must not appear in dataset parameters")
        specification = {"api": api, "params": params, "provider_id": self.provider_id}
        key = sha256_text(json.dumps(specification, sort_keys=True))[:16]
        path, metadata_path = self.root / f"{api}-{key}.parquet", self.root / f"{api}-{key}.json"
        if path.exists() and metadata_path.exists():
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if metadata.get("sha256") != file_sha256(path):
                raise ValueError("Cached source checksum does not match; use a new batch directory")
            frame = pd.read_parquet(path)
        else:
            frame = self.provider.query(api, **params)
            temporary = path.with_suffix(".tmp")
            frame.to_parquet(temporary, index=False)
            temporary.replace(path)
            metadata = {
                **specification,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "rows": len(frame),
                "sha256": file_sha256(path),
            }
            metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        self.requests.append(metadata)
        print(f"{api}: {len(frame)} rows", flush=True)
        return frame


def write_market_snapshot_files(
    root: Path, market: pd.DataFrame, benchmark: pd.DataFrame, calendar: pd.DataFrame
) -> dict:
    """Write the three managed payloads and return their physical digests before publishing a manifest."""
    files = {}
    for name, frame in (("market", market), ("benchmark", benchmark), ("calendar", calendar)):
        path = root / f"{name}.parquet"
        temporary = path.with_suffix(".pending.parquet")
        frame.to_parquet(temporary, index=False)
        temporary.replace(path)
        files[path.name] = file_sha256(path)
    return files


def _is_internal_snapshot(root: Path, manifest: dict) -> bool:
    return (
        root.parts[-3:-1] in (SCORE_SNAPSHOT_LOCATION, LABEL_SNAPSHOT_LOCATION)
        or is_score_snapshot_manifest(manifest)
        or is_label_snapshot_manifest(manifest)
    )


def load_market(root: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if _is_internal_snapshot(root, manifest):
        raise ValueError("Internal forward snapshot is unavailable for ordinary research")
    if "snapshot_path" in manifest and root.name != Path(manifest["snapshot_path"]).name:
        snapshot = (root / manifest["snapshot_path"]).resolve()
        if not snapshot.is_relative_to(root.resolve()):
            raise ValueError("Snapshot path escapes batch directory")
        manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
        if _is_internal_snapshot(snapshot, manifest):
            raise ValueError("Internal forward snapshot is unavailable for ordinary research")
        root = snapshot
    return _load_leaf(root, manifest)


@dataclass(frozen=True)
class FrozenMarketSnapshot:
    root: Path
    manifest_sha256: str
    inputs: tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]
    relative_path: Path

    def binding(self) -> dict:
        manifest = self.inputs[3]
        return {
            "snapshot_dir": self.relative_path.as_posix(),
            "manifest_sha256": self.manifest_sha256,
            "data_version": manifest["id"],
            "files": dict(manifest["files"]),
        }


def _frozen_file(path: Path) -> Path:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        raise ValueError("提交时的数据快照文件已不可用，请重新提交") from None
    if not S_ISREG(mode) or path.resolve(strict=True) != path:
        raise ValueError("冻结的数据快照文件路径不合法")
    return path


def snapshot_market_columns(root: Path) -> list[str]:
    """Inspect only a managed leaf's schema. Workers still verify the complete frozen files."""
    return read_schema(_frozen_file(root / "market.parquet")).names


def _frozen_manifest_bytes(directory: Path) -> bytes:
    with _frozen_file(directory / "manifest.json").open("rb") as stream:
        return stream.read(1024 * 1024 + 1)


def freeze_market_snapshot(data_root: Path, selection: Path) -> FrozenMarketSnapshot:
    """Pin the selected managed batch's current leaf or an explicitly selected leaf."""
    root = data_root.resolve()
    if not selection.is_absolute():
        selection = root / selection
    if not selection.is_relative_to(root):
        raise ValueError("Snapshot selection must be inside the managed data root")
    parts = selection.relative_to(root).parts
    if len(parts) == 3 and parts[:2] == ("research", "downloads") and not parts[-1].startswith("."):
        if selection.resolve(strict=True) != selection:
            raise ValueError("Snapshot batch path is not canonical")
        payload = _frozen_manifest_bytes(selection)
        if len(payload) > 1024 * 1024:
            raise ValueError("Snapshot batch manifest is too large")
        pointer = json.loads(payload)
        path = pointer.get("snapshot_path") if isinstance(pointer, dict) else None
        if not isinstance(path, str) or not re.fullmatch(r"snapshots/[^./\\][^/\\]*", path):
            raise ValueError("Snapshot batch has no managed current leaf")
        selection = selection / path
    return _load_frozen_leaf(root, selection, None, allow_score=False, allow_label=False)


def load_frozen_snapshot(
    data_root: Path, execution: dict, *, allow_score: bool = False, allow_label: bool = False
) -> FrozenMarketSnapshot:
    """Verify and load exactly the queued snapshot leaf, never a latest pointer."""
    raw = execution.get("snapshot_dir")
    if not isinstance(raw, str) or not raw:
        raise ValueError("提交时未冻结数据快照")
    root = data_root.resolve()
    # Accept absolute paths from earlier pending payloads, but require the same topology.
    return _load_frozen_leaf(root, root / raw, execution, allow_score=allow_score, allow_label=allow_label)


def freeze_capacity_snapshot(data_root: Path, selection: Path, *, expected: dict | None = None) -> FrozenMarketSnapshot:
    """Read synthetic fixtures in the CLI-specific namespace with the normal freeze checks."""
    root = data_root.resolve()
    directory = root / selection
    if (
        not directory.is_relative_to(root)
        or len(directory.relative_to(root).parts) != 3
        or directory.relative_to(root).parts[:2] != CAPACITY_SNAPSHOT_LOCATION
    ):
        raise ValueError("Use a local synthetic capacity snapshot leaf")
    return _load_frozen_leaf(root, directory, expected, allow_score=False, allow_label=False, capacity=True)


def _load_frozen_leaf(
    root: Path,
    directory: Path,
    execution: dict | None,
    *,
    allow_score: bool,
    allow_label: bool,
    capacity: bool = False,
) -> FrozenMarketSnapshot:
    if not directory.is_relative_to(root):
        raise ValueError("冻结的数据快照路径不在受控目录内")
    parts = directory.relative_to(root).parts
    managed = (
        (len(parts) == 3 and parts[:2] == ("research", "subsets"))
        or (len(parts) == 5 and parts[:2] == ("research", "downloads") and parts[3] == "snapshots")
        or (allow_score and len(parts) == 3 and parts[:2] == SCORE_SNAPSHOT_LOCATION)
        or (allow_label and len(parts) == 3 and parts[:2] == LABEL_SNAPSHOT_LOCATION)
        or capacity
    )
    if not managed or any(part.startswith(".") for part in parts):
        raise ValueError("冻结的数据快照路径不在受控目录内")
    try:
        resolved = directory.resolve(strict=True)
    except FileNotFoundError:
        raise ValueError("提交时的数据快照已不可用，请重新提交") from None
    if resolved != directory:
        raise ValueError("冻结的数据快照路径不在受控目录内")

    try:
        (directory / "rejected.json").lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("提交时的数据快照已被隔离，请重新提交")
    payload = _frozen_manifest_bytes(directory)
    digest = sha256_bytes(payload)
    if len(payload) > 1024 * 1024 or (execution is not None and digest != execution.get("manifest_sha256")):
        raise ValueError("排队期间股票池历史状态发生变化，请重新提交")
    manifest = json.loads(payload)
    if (
        not isinstance(manifest, dict)
        or not isinstance(manifest.get("id"), str)
        or not isinstance(manifest.get("files"), dict)
        or (
            execution is not None
            and (manifest["id"] != execution.get("data_version") or manifest["files"] != execution.get("files"))
        )
    ):
        raise ValueError("排队期间数据版本发生变化，请重新提交")
    validate_score_snapshot_identity(directory.relative_to(root), manifest)
    validate_label_snapshot_identity(directory.relative_to(root), manifest)
    if "snapshot_path" in manifest and manifest["snapshot_path"] != f"snapshots/{directory.name}":
        raise ValueError("冻结的数据快照清单指向其他路径")
    # Check physical paths before the normal leaf loader hashes and decodes the three files.
    for name in ("market.parquet", "benchmark.parquet", "calendar.parquet"):
        _frozen_file(directory / name)
    return FrozenMarketSnapshot(
        directory, digest, _load_leaf(directory, manifest, capacity=capacity), directory.relative_to(root)
    )


def _validate_capacity_halts(market):
    required = {
        "instrument",
        "date",
        "is_suspended",
        "halt_evidence",
        "volume",
        "amount",
        "change",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "adj_factor",
    }
    if not required.issubset(market.columns) or invalid_halt_rows(market).any():
        raise ValueError("Synthetic capacity suspension records must preserve a valid prior quote and zero activity")
    verified = market["halt_evidence"].eq(CAPACITY_HALT_EVIDENCE).fillna(False)
    if not verified.eq(market["is_suspended"]).all():
        raise ValueError("Synthetic capacity suspension records must have explicit full-day evidence")


def _load_leaf(root, manifest, *, capacity=False):
    if capacity:
        if (
            manifest.get("schema_version") != "market-v2"
            or manifest.get("source") != CAPACITY_SNAPSHOT_SOURCE
            or manifest.get("is_synthetic") is not True
        ):
            raise ValueError("Invalid synthetic capacity snapshot declaration")
    elif manifest.get("source") == CAPACITY_SNAPSHOT_SOURCE:
        raise ValueError("Synthetic capacity snapshots are available only to the capacity CLI")
    if manifest.get("schema_version") not in {"market-v1", "market-v2", "market-v3", "market-v4-shared"}:
        raise ValueError("Unsupported market snapshot schema")
    if set(manifest["files"]) != {"market.parquet", "benchmark.parquet", "calendar.parquet"}:
        raise ValueError("Incomplete market snapshot file manifest")
    for name, digest in manifest["files"].items():
        if name not in {"market.parquet", "benchmark.parquet", "calendar.parquet"}:
            raise ValueError("Unexpected snapshot file")
        if file_sha256(root / name) != digest:
            raise ValueError("Market snapshot checksum mismatch")
    if (root / "rejected.json").exists():
        raise ValueError("This snapshot was quarantined after a failed quality audit")
    manifest["snapshot_dir"] = str(root.resolve())
    market = pd.read_parquet(root / "market.parquet")
    if manifest.get("publication_type") == LABEL_SNAPSHOT_TYPE:
        change = market.get("change")
        if (
            change is None
            or not pd.api.types.is_numeric_dtype(change)
            or pd.api.types.is_bool_dtype(change)
            or not np.isfinite(change.to_numpy(dtype=float, na_value=np.nan)).all()
        ):
            raise ValueError("Managed label snapshot requires finite daily change evidence")
    if capacity:
        _validate_capacity_halts(market)
    elif market.get("is_suspended", pd.Series(False, index=market.index)).any() and manifest.get(
        "schema_version"
    ) not in {"market-v3", "market-v4-shared"}:
        raise ValueError("Suspended valuation rows require an independently validated joint snapshot")
    if manifest.get("schema_version") == "market-v3":
        validate_published_sources(market, manifest)
    if manifest.get("schema_version") == "market-v4-shared":
        validate_snapshot(market, manifest)
    anomalies = (
        published_adjustment_discontinuities(market)
        if manifest.get("schema_version") == "market-v4-shared"
        else adjustment_discontinuities(market)
    )
    if anomalies:
        raise ValueError(
            "Market adjustment continuity failed; verify supplier data or corporate actions before backtesting"
        )
    return (market, pd.read_parquet(root / "benchmark.parquet"), pd.read_parquet(root / "calendar.parquet"), manifest)
