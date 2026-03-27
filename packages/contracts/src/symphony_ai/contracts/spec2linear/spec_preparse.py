from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


SpecRequirementCategory = Literal[
    "purpose",
    "scope",
    "out_of_scope",
    "api",
    "data",
    "integration",
    "nfr",
    "security",
    "deployment",
    "testing",
    "constraint",
    "assumption",
    "open_question",
    "other",
]


class SpecPreparseSectionV1(StrictModel):
    section_id: str
    title: str
    normalized_title: str | None = None
    category: SpecRequirementCategory
    content: str
    bullets: list[str] = Field(default_factory=list)
    classification_basis: list[str] = Field(default_factory=list)


class SpecRequirementV1(StrictModel):
    requirement_id: str
    category: SpecRequirementCategory
    source_section_id: str
    text: str
    keywords: list[str] = Field(default_factory=list)


class SpecPreparseV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    sections: list[SpecPreparseSectionV1] = Field(default_factory=list)
    requirements: list[SpecRequirementV1] = Field(default_factory=list)
    category_distribution: dict[str, int] = Field(default_factory=dict)
