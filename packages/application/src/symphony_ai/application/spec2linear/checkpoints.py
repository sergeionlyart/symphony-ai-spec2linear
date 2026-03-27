from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.shared.config_loader import current_environment, load_dotenv_file
from symphony_ai.shared.json import write_json_file

from .event_log import append_event
from .run_store import RunRecord, record_artifact, record_phase_event
from .runtime_paths import REPOSITORY_ROOT

PHASES = ("plan", "validate", "apply", "verify")


def load_runtime_config(record: RunRecord) -> Spec2LinearConfig:
    config_data = json.loads(Path(record.config_snapshot_path).read_text(encoding="utf-8"))
    env_data = current_environment()

    project_env = REPOSITORY_ROOT / ".env"
    if project_env.exists():
        try:
            env_data = {**load_dotenv_file(project_env), **env_data}
        except PermissionError:
            pass

    return Spec2LinearConfig.from_sources(config_data=config_data, env_data=env_data)


def write_phase_log(
    record: RunRecord,
    phase_name: str,
    payload: dict[str, Any],
    *,
    code: str = "phase_complete",
    status: str = "ok",
    subphase: str | None = None,
    error_code: str | None = None,
) -> None:
    artifacts_dir = Path(record.artifacts_dir)
    phase_path = artifacts_dir / f"{phase_name}.phase.json"
    write_json_file(phase_path, payload)
    record_artifact(record.run_id, f"{phase_name}.phase", phase_path)
    event_payload = {
        "level": "info",
        "run_id": record.run_id,
        "import_key": record.import_key,
        "phase": phase_name,
        "subphase": subphase,
        "event": "phase.complete" if error_code is None else "phase.failed",
        "code": code,
        "status": status,
        "message": f"{phase_name} completed with status={status}",
        "error_code": error_code,
        "payload": payload,
    }
    append_event(artifacts_dir, event_payload)
    record_phase_event(
        run_id=record.run_id,
        import_key=record.import_key,
        phase=phase_name,
        subphase=subphase,
        code=code,
        status=status,
        message=event_payload["message"],
        error_category=error_code,
        payload=event_payload,
    )
