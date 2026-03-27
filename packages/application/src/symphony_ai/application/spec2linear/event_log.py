from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EVENT_DEFAULTS = {
    "run_id": None,
    "import_key": None,
    "level": "info",
    "phase": None,
    "subphase": None,
    "event": None,
    "code": None,
    "status": None,
    "duration_ms": None,
    "entity_type": None,
    "entity_temp_id": None,
    "linear_id": None,
    "attempt": 1,
    "error_code": None,
    "message": None,
    "payload": None,
}


def append_event(artifacts_dir: Path, payload: dict[str, Any]) -> None:
    events_path = artifacts_dir / "events.jsonl"
    events_path.parent.mkdir(parents=True, exist_ok=True)
    event = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **EVENT_DEFAULTS,
        **payload,
    }
    with events_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True, default=str))
        handle.write("\n")
