from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from symphony_ai.contracts.spec2linear.artifact_checksums import (
    ArtifactChecksumV1,
    ArtifactChecksumsV1,
)
from symphony_ai.shared.errors import ValidationError
from symphony_ai.shared.json import write_json_file


def load_artifact_checksums(
    artifacts_dir: Path,
    *,
    run_id: str,
) -> ArtifactChecksumsV1:
    checksum_path = artifacts_dir / "artifact_checksums.json"
    if not checksum_path.exists():
        raise ValidationError(
            "artifact_checksums.json is required in the run artifacts."
        )
    payload = ArtifactChecksumsV1.model_validate(
        json.loads(checksum_path.read_text(encoding="utf-8"))
    )
    if payload.run_id != run_id:
        raise ValidationError(
            "artifact_checksums.json does not belong to this run."
        )
    return payload


def assert_artifact_checksum(
    payload: ArtifactChecksumsV1,
    artifact_name: str,
    artifact_path: Path,
) -> None:
    for item in payload.checksums:
        if item.artifact_name != artifact_name:
            continue
        actual_sha = sha256(artifact_path.read_bytes()).hexdigest()
        if actual_sha != item.sha256:
            raise ValidationError(
                f"{artifact_name} checksum mismatch; rerun the producing phase before promotion."
            )
        return
    raise ValidationError(
        f"artifact_checksums.json does not contain checksum for {artifact_name}."
    )


def upsert_artifact_checksums(
    *,
    artifacts_dir: Path,
    run_id: str,
    named_paths: dict[str, Path],
) -> ArtifactChecksumsV1:
    checksum_path = artifacts_dir / "artifact_checksums.json"
    if checksum_path.exists():
        payload = load_artifact_checksums(artifacts_dir, run_id=run_id)
        checksums_by_name = {
            item.artifact_name: item for item in payload.checksums
        }
    else:
        checksums_by_name = {}

    for name, path in named_paths.items():
        if not path.exists():
            continue
        checksums_by_name[name] = ArtifactChecksumV1(
            artifact_name=name,
            relative_path=str(path.relative_to(artifacts_dir)),
            sha256=sha256(path.read_bytes()).hexdigest(),
        )

    payload = ArtifactChecksumsV1(
        run_id=run_id,
        checksums=[
            checksums_by_name[name]
            for name in sorted(checksums_by_name)
        ],
    )
    write_json_file(checksum_path, payload.model_dump(by_alias=True))
    return payload
