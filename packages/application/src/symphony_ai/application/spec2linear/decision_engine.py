from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from symphony_ai.contracts.spec2linear.phase_decision import (
    PhaseDecisionKind,
    PhaseDecisionV1,
)
from symphony_ai.shared.errors import (
    ConfigError,
    InputError,
    LinearGraphQLError,
    LinearTransportError,
    Spec2LinearError,
    ValidationError,
)
from symphony_ai.shared.json import write_json_file


def build_phase_decision(
    *,
    phase_name: str,
    decision: PhaseDecisionKind,
    reason_code: str,
    reason_class: str,
    message: str,
    retryable: bool = False,
    safe_to_continue: bool = False,
    attempt_budget_left: int = 0,
    details: dict[str, object] | None = None,
) -> PhaseDecisionV1:
    return PhaseDecisionV1(
        phase_name=phase_name,
        decision=decision,
        reason_code=reason_code,
        reason_class=reason_class,  # type: ignore[arg-type]
        retryable=retryable,
        safe_to_continue=safe_to_continue,
        attempt_budget_left=attempt_budget_left,
        message=message,
        details=details or {},
    )


def build_phase_decision_from_error(
    phase_name: str,
    error: Spec2LinearError,
    *,
    attempt_budget_left: int = 0,
    default_decision: PhaseDecisionKind = "escalate",
) -> PhaseDecisionV1:
    reason_class = "unknown"
    reason_code = str(
        error.details.get("phase_decision_reason_code")
        or error.details.get("escalation_code")
        or error.error_code
    )
    if isinstance(error, (InputError, ValidationError)):
        reason_class = "policy"
    elif isinstance(error, ConfigError):
        reason_class = "config"
    elif isinstance(error, (LinearTransportError, LinearGraphQLError)):
        reason_class = "external"
    return build_phase_decision(
        phase_name=phase_name,
        decision=default_decision,
        reason_code=reason_code,
        reason_class=reason_class,
        message=error.message,
        retryable=False,
        safe_to_continue=False,
        attempt_budget_left=attempt_budget_left,
        details=error.details,
    )


def write_phase_decision_artifacts(
    artifacts_dir: Path,
    *,
    phase_name: str,
    decision: PhaseDecisionV1,
) -> dict[str, Path]:
    history_dir = artifacts_dir / "phase_decisions"
    history_dir.mkdir(parents=True, exist_ok=True)
    history_path = history_dir / f"{phase_name}.json"
    latest_path = artifacts_dir / "phase_decision.json"
    write_json_file(history_path, decision.model_dump(by_alias=True))
    write_json_file(latest_path, decision.model_dump(by_alias=True))
    return {
        "history_path": history_path,
        "latest_path": latest_path,
    }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
