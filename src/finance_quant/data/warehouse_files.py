"""Files declared by an immutable warehouse manifest."""

import json
from dataclasses import dataclass
from pathlib import Path

from finance_quant.checksums import sha256_bytes


def warehouse_files(root: Path, manifest: dict, *, codes=None):
    declared = [
        (Path("reference") / name, digest) for name, digest in sorted(manifest.get("reference_files", {}).items())
    ]
    assets = manifest["assets"]
    selected = assets.values() if codes is None else (assets[code] for code in codes)
    declared.extend((Path(asset["file"]), asset["sha256"]) for asset in selected)
    seen = set()
    for relative, digest in declared:
        path = (root / relative).resolve()
        key = relative.as_posix()
        if relative.is_absolute() or not path.is_relative_to(root) or key in seen or not path.is_file():
            raise ValueError("Historical warehouse contains an invalid file path")
        seen.add(key)
        yield path, relative, digest


MARKET_PROJECTION_DESCRIPTOR = "warehouse-projection.json"


@dataclass(frozen=True)
class MarketProjection:
    """One admitted stock set and the original warehouse it depends on."""

    root: Path
    raw_manifest: bytes
    manifest_sha256: str
    codes: tuple[str, ...]
    files: tuple[tuple[Path, Path, str], ...]

    @property
    def descriptor(self) -> bytes:
        document = {
            "version": 1,
            "source_manifest_sha256": self.manifest_sha256,
            "codes": self.codes,
            "files": {relative.as_posix(): digest for _, relative, digest in self.files},
        }
        return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()

    @property
    def identifier(self) -> str:
        return "historical-market-projection-" + sha256_bytes(self.descriptor)
