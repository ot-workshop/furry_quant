"""Read the application identity embedded in the image at build time."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

API_CONTRACT_VERSION = "v1"
_BUILD_IDENTITY_PATH = Path(__file__).with_name("_build_identity")
RELEASE_TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?")
_FULL_REVISION = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class BuildIdentity:
    build_kind: Literal["release", "development", "unknown"]
    release_version: str | None = None
    source_revision: str | None = None


def read_build_identity() -> BuildIdentity:
    """Return only the embedded identity; a source checkout need not have one."""
    try:
        version, revision = _BUILD_IDENTITY_PATH.read_text(encoding="ascii").splitlines()
    except (OSError, ValueError):
        return BuildIdentity("unknown")
    if not _FULL_REVISION.fullmatch(revision):
        return BuildIdentity("unknown")
    if version == "development":
        return BuildIdentity("development", source_revision=revision)
    if RELEASE_TAG.fullmatch(version):
        return BuildIdentity("release", release_version=version, source_revision=revision)
    return BuildIdentity("unknown")
