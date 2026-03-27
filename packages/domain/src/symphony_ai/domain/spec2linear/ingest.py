from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path

from symphony_ai.shared.ids import build_run_id


@dataclass(frozen=True, slots=True)
class LoadedSpec:
    path: Path
    text: str
    run_id: str
    sha256: str


def load_spec(path: Path) -> LoadedSpec:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    spec_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return LoadedSpec(
        path=path,
        text=text,
        run_id=build_run_id(),
        sha256=spec_sha256,
    )
