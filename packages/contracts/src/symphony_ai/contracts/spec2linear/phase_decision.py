from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from ._base import StrictModel


PhaseDecisionKind = Literal[
    "continue",
    "repair",
    "retry",
    "reapply",
    "escalate",
    "refuse",
]

PhaseReasonClass = Literal[
    "quality",
    "policy",
    "verification",
    "transport",
    "config",
    "external",
    "unknown",
]


class PhaseDecisionV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    phase_name: str
    decision: PhaseDecisionKind
    reason_code: str
    reason_class: PhaseReasonClass
    retryable: bool = False
    safe_to_continue: bool = False
    attempt_budget_left: int = 0
    message: str
    details: dict[str, Any] = Field(default_factory=dict)

