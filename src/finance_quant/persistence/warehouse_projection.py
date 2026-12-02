"""Publish and verify the bounded immutable files of an explicit stock pool."""

import shutil
from hashlib import sha256

from filelock import FileLock

from finance_quant.checksums import file_sha256, sha256_bytes
from finance_quant.data.warehouse_files import MARKET_PROJECTION_DESCRIPTOR

_CHUNK = 1024 * 1024


def _copy_selected(projection, stage, max_bytes):
    descriptor = projection.descriptor
    used = len(projection.raw_manifest) + len(descriptor)
    for source, relative, expected in projection.files:
        target = stage / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = sha256()
        with source.open("rb") as reader, target.open("xb") as output:
            while chunk := reader.read(min(_CHUNK, max_bytes - used + 1)):
                used += len(chunk)
                if used > max_bytes:
                    raise ValueError(f"仓库方案比较所选冻结字节数超限（超过 {max_bytes} B），请减少所选股票数")
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != expected:
            raise ValueError(f"所选仓库文件校验失败：{relative.as_posix()}")
    (stage / "manifest.json").write_bytes(projection.raw_manifest)
    (stage / MARKET_PROJECTION_DESCRIPTOR).write_bytes(descriptor)


def _verify_frozen(projection, destination, max_bytes):
    expected = {"manifest.json", MARKET_PROJECTION_DESCRIPTOR}
    expected.update(relative.as_posix() for _, relative, _ in projection.files)
    actual = set()
    used = 0
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError("已冻结股票池目录无效")
    for path in destination.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError("已冻结股票池包含无效文件")
        if path.is_file():
            actual.add(path.relative_to(destination).as_posix())
            used += path.stat().st_size
            if used > max_bytes:
                raise ValueError("已冻结股票池超出字节上限")
    if actual != expected:
        raise ValueError("已冻结股票池的文件清单不一致")
    if (destination / "manifest.json").read_bytes() != projection.raw_manifest or (
        destination / MARKET_PROJECTION_DESCRIPTOR
    ).read_bytes() != projection.descriptor:
        raise ValueError("已冻结股票池的清单或描述不一致")
    for _, relative, expected_sha in projection.files:
        if file_sha256(destination / relative) != expected_sha:
            raise ValueError(f"已冻结股票池文件校验失败：{relative.as_posix()}")


def _check_source_manifest(projection):
    with (projection.root / "manifest.json").open("rb") as source:
        if source.read(len(projection.raw_manifest) + 1) != projection.raw_manifest:
            raise ValueError("股票池行情版本在冻结期间发生变化")


def publish_market_projection(projection, storage_root, *, max_bytes):
    storage = storage_root.resolve()
    directory = storage / "datasets"
    directory.mkdir(parents=True, exist_ok=True)
    if directory.resolve() != directory:
        raise ValueError("冻结股票池路径须在存储根内")
    destination = directory / projection.identifier
    stage = directory / ("." + projection.identifier + ".staging")
    with FileLock(directory / ("." + projection.identifier + ".lock"), timeout=30):
        # Only this ID's publisher can own its staging directory.
        if stage.is_symlink():
            raise ValueError("冻结股票池的暂存路径无效")
        if stage.exists():
            shutil.rmtree(stage)
        _check_source_manifest(projection)
        if destination.exists() or destination.is_symlink():
            _verify_frozen(projection, destination, max_bytes)
        else:
            stage.mkdir(mode=0o700)
            try:
                _copy_selected(projection, stage, max_bytes)
                _check_source_manifest(projection)
                stage.rename(destination)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
    return {
        "id": projection.identifier,
        "relative_path": destination.relative_to(storage).as_posix(),
        "status": "ready",
        "path": destination,
        "manifest": {
            "kind": "historical_market_projection",
            "source_manifest_sha256": projection.manifest_sha256,
            "projection_sha256": sha256_bytes(projection.descriptor),
            "codes": list(projection.codes),
            "file_count": len(projection.files) + 2,
        },
    }
