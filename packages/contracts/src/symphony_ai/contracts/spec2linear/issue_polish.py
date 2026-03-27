from __future__ import annotations

from typing import Literal

from ._base import StrictModel


class IssueDescriptionPolishV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    task_temp_id: str
    description_md: str
