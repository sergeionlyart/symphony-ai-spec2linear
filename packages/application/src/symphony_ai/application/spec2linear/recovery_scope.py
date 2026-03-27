from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .checkpoints import load_runtime_config
from .run_store import RunRecord
from .validated_plan import load_validated_project_plan


def build_reapply_scope(
    record: RunRecord,
    *,
    verification_payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not record.mapping_path:
        return None
    artifacts_dir = Path(record.artifacts_dir)
    mapping_path = Path(record.mapping_path)
    if not mapping_path.exists():
        return None
    config = load_runtime_config(record)
    project_plan = load_validated_project_plan(
        artifacts_dir,
        max_milestones=config.import_settings.max_milestones,
        max_issues=config.import_settings.max_issues,
    )
    mapping_payload = json.loads(mapping_path.read_text(encoding="utf-8"))
    mapped_issues = {
        entity["temp_id"]
        for entity in mapping_payload.get("entities", [])
        if entity.get("entity_type") == "issue"
    }
    mapped_relations = {
        entity["temp_id"]
        for entity in mapping_payload.get("entities", [])
        if entity.get("entity_type") == "relation"
    }
    mapped_milestones = {
        entity["temp_id"]
        for entity in mapping_payload.get("entities", [])
        if entity.get("entity_type") == "milestone"
    }
    missing_issue_ids = {
        issue.temp_id
        for issue in project_plan.issues
        if issue.temp_id not in mapped_issues
    }
    missing_relation_ids = {
        f"{dependency}->{issue.temp_id}"
        for issue in project_plan.issues
        if issue.kind in {"task", "review"}
        for dependency in issue.dependencies
        if f"{dependency}->{issue.temp_id}" not in mapped_relations
    }
    missing_milestone_ids = {
        milestone.temp_id
        for milestone in project_plan.milestones
        if milestone.temp_id not in mapped_milestones
    }
    verification = verification_payload or load_optional_verification(record.verification_path)
    mismatched_issue_ids = load_mismatched_target_ids(verification, prefix="issue:")
    mismatched_relation_ids = load_mismatched_target_ids(
        verification,
        prefix="relation:",
    )
    mismatched_milestone_ids = load_mismatched_target_ids(
        verification,
        prefix="milestone:",
    )
    project_mismatch = has_target_mismatch(verification, target="project")
    return {
        "issue_temp_ids": missing_issue_ids | mismatched_issue_ids,
        "relation_temp_ids": missing_relation_ids | mismatched_relation_ids,
        "missing_milestone_ids": missing_milestone_ids | mismatched_milestone_ids,
        "skip_unchanged_project": not project_mismatch,
        "skip_unchanged_milestones": not bool(
            missing_milestone_ids or mismatched_milestone_ids
        ),
    }


def build_recovery_report(
    record: RunRecord,
    scope: dict[str, Any],
    *,
    verification_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    verification = verification_payload or load_optional_verification(record.verification_path)
    issue_ids = sorted(scope["issue_temp_ids"])
    relation_ids = sorted(scope["relation_temp_ids"])
    milestone_ids = sorted(scope["missing_milestone_ids"])
    return {
        "run_id": record.run_id,
        "import_key": record.import_key,
        "status": record.status,
        "missing_or_mismatched_issue_ids": issue_ids,
        "missing_relation_ids": relation_ids,
        "missing_or_mismatched_milestone_ids": milestone_ids,
        "recommended_next_action": (
            "Run `spec2linear reapply <run_id>` to repair missing or drifted managed entities."
            if issue_ids or relation_ids or milestone_ids or not scope["skip_unchanged_project"]
            else "No scoped reapply action is required."
        ),
        "skip_unchanged_project": bool(scope["skip_unchanged_project"]),
        "skip_unchanged_milestones": bool(scope["skip_unchanged_milestones"]),
        "verification_findings": [] if verification is None else verification.get("findings", []),
    }


def load_optional_verification(verification_path: str | None) -> dict[str, Any] | None:
    if not verification_path:
        return None
    path = Path(verification_path)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def load_mismatched_target_ids(
    verification_payload: dict[str, Any] | None,
    *,
    prefix: str,
) -> set[str]:
    if verification_payload is None:
        return set()
    ids: set[str] = set()
    for diff in verification_payload.get("diffs", []):
        target = diff.get("target")
        if isinstance(target, str) and target.startswith(prefix):
            ids.add(target.split(":", maxsplit=1)[1])
    return ids


def has_target_mismatch(
    verification_payload: dict[str, Any] | None,
    *,
    target: str,
) -> bool:
    if verification_payload is None:
        return False
    for diff in verification_payload.get("diffs", []):
        if diff.get("target") == target:
            return True
    return False


def is_recoverable_verification(verification_payload: dict[str, Any]) -> bool:
    blocking_codes = {"unexpected_relation", "project_not_found", "missing_project_mapping"}
    finding_codes = {
        str(item.get("code"))
        for item in verification_payload.get("findings", [])
        if item.get("code")
    }
    if finding_codes & blocking_codes:
        return False
    return any(verification_payload.get("diffs", [])) or bool(
        verification_payload.get("recovery_hints")
    )
