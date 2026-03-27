from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class ManifestLinear(StrictModel):
    project_id: str
    project_slug: str
    team_key: str
    active_states: list[str] = Field(default_factory=list)
    handoff_state: str
    milestone_count: int
    issue_count: int
    agent_issue_count: int


class ManifestArtifacts(StrictModel):
    requirements_path: str
    project_plan_path: str
    project_plan_validated_path: str
    linear_mapping_path: str
    preview_path: str
    verification_path: str


class ManifestV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    import_key: str
    spec_sha256: str
    source_repo_url: str | None = None
    linear: ManifestLinear
    artifacts: ManifestArtifacts


class LinearMappingEntity(StrictModel):
    entity_type: Literal["project", "milestone", "issue", "relation"]
    temp_id: str
    linear_id: str
    payload_sha256: str
    phase_name: str


class LinearMappingV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    import_key: str
    project_slug: str | None = None
    entities: list[LinearMappingEntity] = Field(default_factory=list)
