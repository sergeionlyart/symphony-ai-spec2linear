from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError as PydanticValidationError

from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanV1
from symphony_ai.domain.spec2linear.validator import (
    ValidationReport,
    validate_project_plan,
)
from symphony_ai.shared.errors import InputError, ValidationError


def load_project_plan(path: Path) -> ProjectPlanV1:
    try:
        return ProjectPlanV1.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except PydanticValidationError as exc:
        raise ValidationError(f"Invalid ProjectPlan artifact at `{path.name}`.") from exc


def load_validation_report(path: Path) -> ValidationReport:
    return ValidationReport.from_payload(
        json.loads(path.read_text(encoding="utf-8"))
    )


def revalidate_validated_project_plan(
    artifacts_dir: Path,
    *,
    max_milestones: int,
    max_issues: int,
) -> tuple[ProjectPlanV1, ValidationReport]:
    validated_path = artifacts_dir / "project_plan.validated.json"
    if not validated_path.exists():
        raise InputError(
            "project_plan.validated.json is required as the authoritative import artifact."
        )
    project_plan = load_project_plan(validated_path)
    validation_report = validate_project_plan(
        project_plan,
        max_milestones=max_milestones,
        max_issues=max_issues,
    )
    return project_plan, validation_report


def load_validated_project_plan(
    artifacts_dir: Path,
    *,
    max_milestones: int,
    max_issues: int,
) -> ProjectPlanV1:
    project_plan, validation_report = revalidate_validated_project_plan(
        artifacts_dir,
        max_milestones=max_milestones,
        max_issues=max_issues,
    )
    if not validation_report.is_valid:
        raise ValidationError(
            "project_plan.validated.json contains blocking validation errors."
        )
    return project_plan
