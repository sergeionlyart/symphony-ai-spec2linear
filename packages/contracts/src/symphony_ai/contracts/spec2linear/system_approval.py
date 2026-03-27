from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class SystemApprovalV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    spec_sha256: str
    validated_plan_sha256: str
    team_key: str
    autonomy_mode: Literal["autonomous"] = "autonomous"
    promotion_recommendation: Literal["ready_for_live"] = "ready_for_live"
    approved_at: str
    approval_source: Literal["system_autonomy_policy"] = "system_autonomy_policy"
    checks_passed: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

