from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from ._base import StrictModel
from .plan_graph import CoverageSummary
from .spec_facts import SpecFactsV1


class ProjectPlanProject(StrictModel):
    title: str
    summary: str
    description_md: str
    team_key: str
    priority: int
    status_name: str
    tags: list[str] = Field(default_factory=list)


class ProjectPlanMilestone(StrictModel):
    temp_id: str
    name: str
    goal: str
    description_md: str
    target_date: str | None = None
    exit_criteria: list[str] = Field(default_factory=list)
    order: int


class ProjectPlanIssue(StrictModel):
    temp_id: str
    kind: Literal["epic", "task", "review"]
    parent_temp_id: str | None = None
    milestone_ref: str | None = None
    title: str
    summary: str | None = None
    goal: str | None = None
    description_md: str
    state_name: str
    priority: int
    labels: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    order: int = 0
    deliverable: str | None = None
    acceptance_criteria: list[str] = Field(default_factory=list)
    validation_steps: list[str] = Field(default_factory=list)
    done_when: str | None = None
    agent_executable: bool | None = None
    symphony_ready: bool | None = None
    missing_information: list[str] = Field(default_factory=list)
    human_reason: str | None = None
    repo_paths: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_leaf_fields(self) -> "ProjectPlanIssue":
        if self.kind in {"task", "review"}:
            required_values = (
                self.deliverable,
                self.done_when,
                self.agent_executable,
                self.symphony_ready,
            )
            if any(value is None for value in required_values):
                raise ValueError("leaf issues require delivery and execution metadata")
        return self


class ProjectPlanPlanningSummary(StrictModel):
    planning_assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    coverage_summary: CoverageSummary
    quality_score: int | None = None
    critic_verdict: Literal["pass", "repairable", "fail"] = "pass"
    critic_summary: list[str] = Field(default_factory=list)
    unresolved_gaps: list[str] = Field(default_factory=list)
    non_blocking_gaps: list[str] = Field(default_factory=list)


class ProjectPlanSymphony(StrictModel):
    project_slug: str | None = None
    active_states: list[str] = Field(default_factory=list)
    handoff_state: str
    eligible_leaf_issue_ids: list[str] = Field(default_factory=list)


class ProjectPlanV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    import_key: str
    spec_sha256: str
    source_spec_path: str
    requirements: SpecFactsV1
    project: ProjectPlanProject
    milestones: list[ProjectPlanMilestone] = Field(default_factory=list)
    issues: list[ProjectPlanIssue] = Field(default_factory=list)
    planning_summary: ProjectPlanPlanningSummary
    symphony: ProjectPlanSymphony
