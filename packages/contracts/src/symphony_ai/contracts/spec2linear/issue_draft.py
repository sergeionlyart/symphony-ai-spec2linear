from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class IssueDescriptionDraftV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    task_temp_id: str
    title: str
    agent_executable: bool
    state_name: Literal["Backlog", "Todo"] = "Backlog"
    labels: list[str] = Field(default_factory=list)
    symphony_ready: bool
    missing_information: list[str] = Field(default_factory=list)
    description_md: str
