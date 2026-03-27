from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def dumps_pretty_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, default=str)


def write_json_file(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps_pretty_json(payload), encoding="utf-8")
