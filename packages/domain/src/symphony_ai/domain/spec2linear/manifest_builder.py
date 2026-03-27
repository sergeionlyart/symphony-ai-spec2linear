from __future__ import annotations

from pathlib import Path

from symphony_ai.contracts.spec2linear.manifest import (
    LinearMappingV1,
    ManifestArtifacts,
    ManifestLinear,
    ManifestV1,
)
from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanV1

from .symphony_policy import dispatchable_active_states


def build_manifest(
    *,
    project_plan: ProjectPlanV1,
    mapping: LinearMappingV1,
    requirements_path: Path,
    project_plan_path: Path,
    project_plan_validated_path: Path,
    linear_mapping_path: Path,
    preview_path: Path,
    verification_path: Path,
    source_repo_url: str | None,
) -> ManifestV1:
    project_entity = next(
        entity for entity in mapping.entities if entity.entity_type == "project"
    )
    return ManifestV1(
        run_id=project_plan.run_id,
        import_key=project_plan.import_key,
        spec_sha256=project_plan.spec_sha256,
        source_repo_url=source_repo_url,
        linear=ManifestLinear(
            project_id=project_entity.linear_id,
            project_slug=mapping.project_slug or project_plan.symphony.project_slug or "",
            team_key=project_plan.project.team_key,
            active_states=dispatchable_active_states(
                project_plan.symphony.active_states
            ),
            handoff_state=project_plan.symphony.handoff_state,
            milestone_count=len(project_plan.milestones),
            issue_count=len(project_plan.issues),
            agent_issue_count=len(project_plan.symphony.eligible_leaf_issue_ids),
        ),
        artifacts=ManifestArtifacts(
            requirements_path=str(requirements_path),
            project_plan_path=str(project_plan_path),
            project_plan_validated_path=str(project_plan_validated_path),
            linear_mapping_path=str(linear_mapping_path),
            preview_path=str(preview_path),
            verification_path=str(verification_path),
        ),
    )
