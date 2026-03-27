from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


PromotionRecommendation = Literal["ready_for_live", "needs_review", "blocked"]
AutonomyConfidence = Literal["high", "medium", "low"]


class AuditFindingV1(StrictModel):
    code: str
    severity: Literal["info", "warning", "error"]
    target_type: str
    target_id: str
    message: str


class QualityScorecardV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    service_archetype: str = "unknown"
    complexity_basis: list[str] = Field(default_factory=list)
    coverage_ok: bool
    granularity_ok: bool
    duplicate_task_count: int = 0
    agent_task_count: int = 0
    human_task_count: int = 0
    missing_repo_paths_count: int = 0
    blocking_gaps_count: int = 0
    overall_score: int = 100
    promotion_recommendation: PromotionRecommendation = "needs_review"
    autonomy_confidence: AutonomyConfidence = "medium"
    escalation_code: str | None = None
    warnings: list[str] = Field(default_factory=list)


class PostRepairAuditV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    is_valid: bool
    validation_report: dict[str, object]
    quality_scorecard: QualityScorecardV1
    critic_advisory_verdict: Literal["pass", "repairable", "fail"]
    promotion_recommendation: PromotionRecommendation = "needs_review"
    autonomy_confidence: AutonomyConfidence = "medium"
    escalation_code: str | None = None
    advisory_findings: list[str] = Field(default_factory=list)
    coverage_findings: list[AuditFindingV1] = Field(default_factory=list)
    granularity_findings: list[AuditFindingV1] = Field(default_factory=list)
    dependency_findings: list[AuditFindingV1] = Field(default_factory=list)
    readiness_findings: list[AuditFindingV1] = Field(default_factory=list)
