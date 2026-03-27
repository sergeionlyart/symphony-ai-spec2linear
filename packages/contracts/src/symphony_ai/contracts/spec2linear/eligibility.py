from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class EligibilityAssessmentV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    task_temp_id: str
    execution_mode: Literal["agent", "human"]
    eligibility_status: Literal["eligible", "needs_human", "blocked"]
    derived_state_name: str
    symphony_ready: bool
    blocking_reasons: list[str] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list)
    policy_notes: list[str] = Field(default_factory=list)
