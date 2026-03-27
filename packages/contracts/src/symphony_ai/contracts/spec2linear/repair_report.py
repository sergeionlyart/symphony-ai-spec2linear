from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel
from .quality_scorecard import PromotionRecommendation


RepairOutcome = Literal["applied", "skipped", "no_change"]


class RepairAttemptV1(StrictModel):
    attempt: int
    action: str
    finding_codes: list[str] = Field(default_factory=list)
    outcome: RepairOutcome = "no_change"
    before_score: int
    after_score: int
    before_recommendation: PromotionRecommendation
    after_recommendation: PromotionRecommendation
    notes: list[str] = Field(default_factory=list)


class RepairReportV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    initial_recommendation: PromotionRecommendation
    final_recommendation: PromotionRecommendation
    initial_score: int
    final_score: int
    repaired: bool = False
    escalation_code: str | None = None
    attempts: list[RepairAttemptV1] = Field(default_factory=list)

