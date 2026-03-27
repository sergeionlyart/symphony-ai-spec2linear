from __future__ import annotations

import os
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[6]


def runtime_home() -> Path:
    override = os.environ.get("SPEC2LINEAR_RUNTIME_HOME")
    if override:
        return Path(override)
    return REPOSITORY_ROOT / ".spec2linear-runtime"
