from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class IssueReviewSummaryV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    task_temp_id: str
    title: str
    execution_mode: Literal["agent", "human"]
    eligibility_status: Literal["eligible", "needs_human", "blocked"]
    deliverable: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    validation_steps: list[str] = Field(default_factory=list)
    done_when: str
    dependencies: list[str] = Field(default_factory=list)
    repo_paths: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    issue_local_blockers: list[str] = Field(default_factory=list)
    project_risks: list[str] = Field(default_factory=list)
    sections_present: list[str] = Field(default_factory=list)
