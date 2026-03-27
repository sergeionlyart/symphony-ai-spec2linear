from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel
from .issue_draft import IssueDescriptionDraftV1
from .plan_graph import CoverageSummary, Epic, Milestone, Task


class Finding(StrictModel):
    finding_id: str
    severity: Literal["critical", "major", "minor"]
    category: Literal[
        "coverage",
        "granularity",
        "dependency",
        "validation",
        "symphony",
        "hallucination",
        "docs",
        "testing",
        "observability",
        "security",
        "ci_cd",
        "migrations",
        "consistency",
    ]
    target_type: Literal["project", "milestone", "epic", "task", "issue_draft"]
    target_id: str
    message: str
    recommended_action: str


class ProjectPatch(StrictModel):
    title: str | None = None
    summary: str | None = None
    description_md: str | None = None
    priority: int | None = None
    status_name: str | None = None
    tags: list[str] = Field(default_factory=list)
    team_key: str | None = None
    active_states: list[str] = Field(default_factory=list)
    handoff_state: str | None = None


class PlanPatch(StrictModel):
    update_project: ProjectPatch = Field(default_factory=ProjectPatch)
    upsert_milestones: list[Milestone] = Field(default_factory=list)
    upsert_epics: list[Epic] = Field(default_factory=list)
    upsert_tasks: list[Task] = Field(default_factory=list)
    remove_task_ids: list[str] = Field(default_factory=list)
    remove_epic_ids: list[str] = Field(default_factory=list)


class IssuePatch(StrictModel):
    upsert: list[IssueDescriptionDraftV1] = Field(default_factory=list)
    remove_task_ids: list[str] = Field(default_factory=list)


class UnresolvedGap(StrictModel):
    gap_id: str
    area: str
    description: str
    impact: Literal["low", "medium", "high"]
    blocks_apply: bool


class ExtendedCoverageSummary(CoverageSummary):
    deployment: bool
    symphony_compatibility: bool


class CriticRepairResultV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    verdict: Literal["pass", "repairable", "fail"]
    quality_score: int
    findings: list[Finding] = Field(default_factory=list)
    plan_patch: PlanPatch = Field(default_factory=PlanPatch)
    issue_patch: IssuePatch = Field(default_factory=IssuePatch)
    coverage_report: ExtendedCoverageSummary
    unresolved_gaps: list[UnresolvedGap] = Field(default_factory=list)
