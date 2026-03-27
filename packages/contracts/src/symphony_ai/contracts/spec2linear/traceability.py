from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class TraceabilityRequirementLinkV1(StrictModel):
    requirement_id: str
    category: str
    text: str
    milestone_ids: list[str] = Field(default_factory=list)
    epic_ids: list[str] = Field(default_factory=list)
    issue_ids: list[str] = Field(default_factory=list)
    coverage_status: Literal["covered", "uncovered"] = "uncovered"


class TraceabilityTaskLinkV1(StrictModel):
    issue_id: str
    title: str
    requirement_ids: list[str] = Field(default_factory=list)


class TraceabilityMatrixV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    links: list[TraceabilityRequirementLinkV1] = Field(default_factory=list)
    task_links: list[TraceabilityTaskLinkV1] = Field(default_factory=list)
    uncovered_requirement_ids: list[str] = Field(default_factory=list)
    orphan_issue_ids: list[str] = Field(default_factory=list)
