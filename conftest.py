from __future__ import annotations

import sys
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parent


def _iter_source_paths() -> list[Path]:
    source_paths: list[Path] = []
    excluded = {"00-spec2linear-runtime"}
    for base in ("apps", "packages"):
        base_path = REPOSITORY_ROOT / base
        if not base_path.exists():
            continue
        for child in sorted(base_path.iterdir()):
            if child.name in excluded:
                continue
            src_path = child / "src"
            if src_path.is_dir():
                source_paths.append(src_path)
    return source_paths


for source_path in reversed(_iter_source_paths()):
    sys.path.insert(0, str(source_path))
