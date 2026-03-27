from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel
from .plan_graph import Task


class WorkstreamTaskBundleV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    workstream_id: str
    workstream_title: str
    milestone_ref: str
    tasks: list[Task] = Field(default_factory=list)
    planning_notes: list[str] = Field(default_factory=list)
