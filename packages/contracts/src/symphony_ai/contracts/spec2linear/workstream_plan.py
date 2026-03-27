from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel
from .plan_graph import CoverageSummary, Milestone, PlanGraphProject


class WorkstreamDescriptorV1(StrictModel):
    temp_id: str
    milestone_ref: str
    title: str
    summary: str
    goal: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)
    required_concerns: list[str] = Field(default_factory=list)
    repo_path_families: list[str] = Field(default_factory=list)
    upstream_workstream_dependencies: list[str] = Field(default_factory=list)
    order: int


class WorkstreamPlanV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    project: PlanGraphProject
    milestones: list[Milestone] = Field(default_factory=list)
    workstreams: list[WorkstreamDescriptorV1] = Field(default_factory=list)
    planning_assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    coverage_summary: CoverageSummary
    planning_confidence: Literal["low", "medium", "high"] = "medium"
