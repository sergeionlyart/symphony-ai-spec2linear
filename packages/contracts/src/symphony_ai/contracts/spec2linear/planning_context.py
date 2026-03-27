from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class PlanningContextService(StrictModel):
    name: str | None = None
    summary: str
    business_goal: str | None = None
    service_type: Literal[
        "api",
        "worker",
        "consumer",
        "producer",
        "scheduler",
        "hybrid",
        "unknown",
    ] = "unknown"
    extraction_confidence: Literal["low", "medium", "high"] = "medium"


class PlanningContextScope(StrictModel):
    in_scope: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    explicit_non_responsibilities: list[str] = Field(default_factory=list)


class PlanningContextAPIItem(StrictModel):
    kind: Literal[
        "http_endpoint",
        "grpc",
        "event_consume",
        "event_produce",
        "queue",
        "cron",
        "internal_call",
        "unknown",
    ] = "unknown"
    direction: Literal["inbound", "outbound"] = "inbound"
    name: str
    interface: str
    purpose: str


class PlanningContextDataSummary(StrictModel):
    entities: list[str] = Field(default_factory=list)
    persistence_requirements: list[str] = Field(default_factory=list)
    migration_requirements: list[str] = Field(default_factory=list)


class PlanningContextQualitySummary(StrictModel):
    testing: list[str] = Field(default_factory=list)
    observability: list[str] = Field(default_factory=list)
    security: list[str] = Field(default_factory=list)
    deployment: list[str] = Field(default_factory=list)
    ci_cd: list[str] = Field(default_factory=list)


class PlanningContextBlockingGap(StrictModel):
    area: str
    description: str
    blocks_agent_execution: bool


class PlanningContextConstraints(StrictModel):
    max_milestones: int
    max_issues: int
    active_states: list[str] = Field(default_factory=list)
    handoff_state: str


class PlanningContextOrganizationDefaults(StrictModel):
    team_key: str
    label_groups: list[str] = Field(default_factory=list)


class PlanningContextV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    service: PlanningContextService
    scope: PlanningContextScope
    api_summary: list[PlanningContextAPIItem] = Field(default_factory=list)
    data_summary: PlanningContextDataSummary
    integration_summary: list[str] = Field(default_factory=list)
    quality_summary: PlanningContextQualitySummary
    blocking_gaps: list[PlanningContextBlockingGap] = Field(default_factory=list)
    global_blockers: list[PlanningContextBlockingGap] = Field(default_factory=list)
    decision_signals: list[str] = Field(default_factory=list)
    operational_guardrails: list[str] = Field(default_factory=list)
    planning_constraints: PlanningContextConstraints
    organization_defaults: PlanningContextOrganizationDefaults
    assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
