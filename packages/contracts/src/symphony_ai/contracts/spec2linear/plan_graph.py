from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class PlanGraphProject(StrictModel):
    title: str
    summary: str
    description_md: str
    priority: int = 0
    status_name: str = "Planned"
    tags: list[str] = Field(default_factory=list)
    team_key: str | None = None
    active_states: list[str] = Field(default_factory=list)
    handoff_state: str


class Milestone(StrictModel):
    temp_id: str
    name: str
    goal: str
    description_md: str
    target_date: str | None = None
    exit_criteria: list[str] = Field(default_factory=list)
    order: int


class Epic(StrictModel):
    temp_id: str
    milestone_ref: str
    title: str
    summary: str
    goal: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)
    order: int


class Task(StrictModel):
    temp_id: str
    kind: Literal["task", "review"] = "task"
    parent_temp_id: str
    milestone_ref: str
    title: str
    summary: str
    goal: str
    deliverable: str
    scope_in: list[str] = Field(default_factory=list)
    scope_out: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    validation_steps: list[str] = Field(default_factory=list)
    done_when: str
    dependencies: list[str] = Field(default_factory=list)
    priority: int = 0
    state_name: Literal["Backlog", "Todo"] = "Backlog"
    labels: list[str] = Field(default_factory=list)
    agent_executable: bool
    human_reason: str | None = None
    repo_paths_hint: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    order: int


class CoverageSummary(StrictModel):
    api: bool
    data_model: bool
    migrations: bool
    testing: bool
    observability: bool
    security: bool
    ci_cd: bool
    docs: bool


class PlanGraphV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    project: PlanGraphProject
    milestones: list[Milestone] = Field(default_factory=list)
    epics: list[Epic] = Field(default_factory=list)
    tasks: list[Task] = Field(default_factory=list)
    planning_assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    coverage_summary: CoverageSummary
    planning_confidence: Literal["low", "medium", "high"] = "medium"
