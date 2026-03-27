from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class ArtifactChecksumV1(StrictModel):
    artifact_name: str
    relative_path: str
    sha256: str


class ArtifactChecksumsV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    checksums: list[ArtifactChecksumV1] = Field(default_factory=list)
