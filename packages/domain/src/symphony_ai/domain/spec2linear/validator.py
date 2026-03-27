from __future__ import annotations

from dataclasses import asdict, dataclass
import re

from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanIssue, ProjectPlanV1

from .symphony_policy import dispatchable_active_states

ALLOWED_LABEL_GROUPS = {"type", "exec", "area", "risk"}

REQUIRED_TASK_HEADINGS = [
    "## Context",
    "## Goal",
    "## In Scope",
    "## Out of Scope",
    "## Deliverable",
    "## Acceptance Criteria",
    "## Validation",
    "## Dependencies",
    "## Execution Notes",
    "## Done When",
    "## Missing Information",
]

REQUIRED_PROJECT_HEADINGS = [
    "## Purpose",
    "## Scope In",
    "## Scope Out",
    "## Key Interfaces",
    "## Delivery Notes",
]


@dataclass(frozen=True, slots=True)
class ValidationFinding:
    code: str
    message: str
    severity: str


@dataclass(frozen=True, slots=True)
class ValidationReport:
    errors: list[ValidationFinding]
    warnings: list[ValidationFinding]

    @property
    def is_valid(self) -> bool:
        return not self.errors

    def to_payload(self) -> dict[str, object]:
        return {
            "errors": [asdict(item) for item in self.errors],
            "warnings": [asdict(item) for item in self.warnings],
            "is_valid": self.is_valid,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> "ValidationReport":
        return cls(
            errors=[
                ValidationFinding(**item)
                for item in payload.get("errors", [])
                if isinstance(item, dict)
            ],
            warnings=[
                ValidationFinding(**item)
                for item in payload.get("warnings", [])
                if isinstance(item, dict)
            ],
        )


def _contains_headings_in_order(markdown_text: str, headings: list[str]) -> bool:
    position = 0
    for heading in headings:
        position = markdown_text.find(heading, position)
        if position == -1:
            return False
        position += len(heading)
    return True


def _validate_dag(issues: list[ProjectPlanIssue]) -> list[ValidationFinding]:
    graph = {
        issue.temp_id: list(issue.dependencies)
        for issue in issues
        if issue.kind in {"task", "review"}
    }
    findings: list[ValidationFinding] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visited:
            return
        if node in visiting:
            findings.append(
                ValidationFinding(
                    code="dependency_cycle",
                    message=f"Dependency cycle detected at {node}",
                    severity="error",
                )
            )
            return
        visiting.add(node)
        for dependency in graph.get(node, []):
            visit(dependency)
        visiting.remove(node)
        visited.add(node)

    for issue_id in graph:
        visit(issue_id)
    return findings


def _has_text(value: str | None) -> bool:
    return bool(value and value.strip())


def _has_non_empty_items(items: list[str]) -> bool:
    return any(item.strip() for item in items)


def find_agent_tasks_missing_repo_paths(plan: ProjectPlanV1) -> list[str]:
    missing: list[str] = []
    for issue in plan.issues:
        if issue.kind not in {"task", "review"}:
            continue
        if not issue.agent_executable:
            continue
        if _has_non_empty_items(issue.repo_paths):
            continue
        missing.append(issue.temp_id)
    return missing


def evaluate_agent_repo_paths_quality(plan: ProjectPlanV1) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for issue in plan.issues:
        if issue.kind not in {"task", "review"} or not issue.agent_executable:
            continue
        repo_paths = [item.strip() for item in issue.repo_paths if item.strip()]
        if not repo_paths:
            continue
        top_levels = {path.split("/", maxsplit=1)[0] for path in repo_paths}
        if any(path in {".", "./", "/"} for path in repo_paths):
            findings.append(
                ValidationFinding(
                    code="repo_paths_too_broad",
                    message=f"{issue.temp_id} uses an unbounded repo path hint.",
                    severity="warning",
                )
            )
        if len(top_levels) > 3:
            findings.append(
                ValidationFinding(
                    code="repo_paths_too_scattered",
                    message=f"{issue.temp_id} spans too many unrelated top-level paths.",
                    severity="warning",
                )
            )
        if all(path.startswith("docs/") for path in repo_paths):
            findings.append(
                ValidationFinding(
                    code="repo_paths_docs_only",
                    message=f"{issue.temp_id} is implementation work but only points at docs paths.",
                    severity="warning",
                )
            )
    return findings


def find_agent_tasks_with_bad_repo_paths(plan: ProjectPlanV1) -> list[str]:
    bad_ids: set[str] = set()
    for finding in evaluate_agent_repo_paths_quality(plan):
        issue_id = finding.message.split()[0]
        bad_ids.add(issue_id)
    return sorted(bad_ids)


def validate_project_plan(
    plan: ProjectPlanV1,
    *,
    max_milestones: int,
    max_issues: int,
) -> ValidationReport:
    errors: list[ValidationFinding] = []
    warnings: list[ValidationFinding] = []
    dispatch_states = dispatchable_active_states(plan.symphony.active_states)
    missing_repo_path_ids = set(find_agent_tasks_missing_repo_paths(plan))
    bad_repo_path_ids = set(find_agent_tasks_with_bad_repo_paths(plan))

    milestone_ids = {milestone.temp_id for milestone in plan.milestones}
    issue_ids = {issue.temp_id for issue in plan.issues}
    leaf_issue_ids = {
        issue.temp_id for issue in plan.issues if issue.kind in {"task", "review"}
    }

    if len(plan.milestones) > max_milestones:
        errors.append(
            ValidationFinding(
                code="too_many_milestones",
                message=f"Expected at most {max_milestones} milestones",
                severity="error",
            )
        )

    if len(plan.issues) > max_issues:
        errors.append(
            ValidationFinding(
                code="too_many_issues",
                message=f"Expected at most {max_issues} issues",
                severity="error",
            )
        )

    if not _contains_headings_in_order(plan.project.description_md, REQUIRED_PROJECT_HEADINGS):
        errors.append(
            ValidationFinding(
                code="project_description_headings",
                message="Project description is missing required headings",
                severity="error",
            )
        )

    for issue in plan.issues:
        if issue.milestone_ref is not None and issue.milestone_ref not in milestone_ids:
            errors.append(
                ValidationFinding(
                    code="invalid_milestone_ref",
                    message=f"{issue.temp_id} references unknown milestone {issue.milestone_ref}",
                    severity="error",
                )
            )
        if issue.parent_temp_id is not None and issue.parent_temp_id not in issue_ids:
            errors.append(
                ValidationFinding(
                    code="invalid_parent_ref",
                    message=f"{issue.temp_id} references unknown parent {issue.parent_temp_id}",
                    severity="error",
                )
            )
        if issue.kind in {"task", "review"}:
            if not _contains_headings_in_order(issue.description_md, REQUIRED_TASK_HEADINGS):
                errors.append(
                    ValidationFinding(
                        code="issue_description_headings",
                        message=f"{issue.temp_id} is missing required issue headings",
                        severity="error",
                    )
                )
            if issue.agent_executable and issue.state_name not in dispatch_states:
                errors.append(
                    ValidationFinding(
                        code="agent_state_policy",
                        message=f"{issue.temp_id} is agent-executable but not in an active state",
                        severity="error",
                    )
                )
            if not any(label.startswith("type/") for label in issue.labels):
                errors.append(
                    ValidationFinding(
                        code="missing_type_label",
                        message=f"{issue.temp_id} is missing a type label",
                        severity="error",
                    )
                )
            if not any(label.startswith("exec/") for label in issue.labels):
                errors.append(
                    ValidationFinding(
                        code="missing_exec_label",
                        message=f"{issue.temp_id} is missing an exec label",
                        severity="error",
                    )
                )
            if not any(label.startswith("area/") for label in issue.labels):
                warnings.append(
                    ValidationFinding(
                        code="missing_area_label",
                        message=f"{issue.temp_id} has no area label",
                        severity="warning",
                        )
                    )
            for label in issue.labels:
                if "/" not in label or label != label.lower():
                    errors.append(
                        ValidationFinding(
                            code="invalid_label_format",
                            message=f"{issue.temp_id} has non-canonical label `{label}`",
                            severity="error",
                        )
                    )
                    continue
                group, _, value = label.partition("/")
                if group not in ALLOWED_LABEL_GROUPS or not value or " " in value:
                    errors.append(
                        ValidationFinding(
                            code="invalid_label_group",
                            message=f"{issue.temp_id} has unsupported label `{label}`",
                            severity="error",
                        )
                    )
            for dependency in issue.dependencies:
                if dependency not in leaf_issue_ids:
                    errors.append(
                        ValidationFinding(
                            code="invalid_dependency_ref",
                            message=f"{issue.temp_id} references unknown dependency {dependency}",
                            severity="error",
                        )
                    )
            if issue.agent_executable and issue.temp_id not in plan.symphony.eligible_leaf_issue_ids:
                errors.append(
                    ValidationFinding(
                        code="eligible_leaf_mismatch",
                        message=(
                            f"{issue.temp_id} is agent-executable but missing from "
                            "eligible_leaf_issue_ids"
                        ),
                        severity="error",
                    )
                )
            if issue.agent_executable and not issue.symphony_ready:
                errors.append(
                    ValidationFinding(
                        code="symphony_ready_required",
                        message=f"{issue.temp_id} must be symphony_ready",
                        severity="error",
                    )
                )
            if issue.agent_executable:
                if not _has_text(issue.deliverable):
                    errors.append(
                        ValidationFinding(
                            code="missing_deliverable",
                            message=f"{issue.temp_id} must define a deliverable",
                            severity="error",
                        )
                    )
                if not _has_non_empty_items(issue.acceptance_criteria):
                    errors.append(
                        ValidationFinding(
                            code="missing_acceptance_criteria",
                            message=f"{issue.temp_id} must define acceptance criteria",
                            severity="error",
                        )
                    )
                if not _has_non_empty_items(issue.validation_steps):
                    errors.append(
                        ValidationFinding(
                            code="missing_validation_steps",
                            message=f"{issue.temp_id} must define validation steps",
                            severity="error",
                        )
                    )
                if not _has_text(issue.done_when):
                    errors.append(
                        ValidationFinding(
                            code="missing_done_when",
                            message=f"{issue.temp_id} must define done_when",
                            severity="error",
                        )
                    )
                if issue.temp_id in missing_repo_path_ids:
                    warnings.append(
                        ValidationFinding(
                            code="missing_repo_paths",
                            message=(
                                f"{issue.temp_id} is missing repo_paths; dry-run can proceed, "
                                "but live promotion requires explicit repo paths"
                            ),
                            severity="warning",
                        )
                    )
                if issue.temp_id in bad_repo_path_ids:
                    warnings.append(
                        ValidationFinding(
                            code="low_quality_repo_paths",
                            message=(
                                f"{issue.temp_id} has repo_paths, but the path hints are too broad "
                                "or too weak for reliable execution"
                            ),
                            severity="warning",
                        )
                    )
                if _looks_multi_deliverable(issue.deliverable or ""):
                    warnings.append(
                        ValidationFinding(
                            code="multi_deliverable_leaf_task",
                            message=f"{issue.temp_id} appears to bundle multiple deliverables.",
                            severity="warning",
                        )
                    )
                if _is_over_broad_scope(issue):
                    warnings.append(
                        ValidationFinding(
                            code="over_broad_leaf_scope",
                            message=f"{issue.temp_id} has unusually broad scope for one leaf task.",
                            severity="warning",
                        )
                    )
                if _has_vague_acceptance_criteria(issue.acceptance_criteria):
                    warnings.append(
                        ValidationFinding(
                            code="vague_acceptance_criteria",
                            message=f"{issue.temp_id} contains vague acceptance criteria.",
                            severity="warning",
                        )
                    )
                if _has_decorative_validation_steps(issue.validation_steps):
                    warnings.append(
                        ValidationFinding(
                            code="decorative_validation_steps",
                            message=f"{issue.temp_id} contains decorative or non-verifiable validation steps.",
                            severity="warning",
                        )
                    )
                if not _has_requirement_anchor(issue, plan):
                    warnings.append(
                        ValidationFinding(
                            code="weak_requirement_anchor",
                            message=f"{issue.temp_id} is not clearly anchored to API, data, integration, or infra concerns.",
                            severity="warning",
                        )
                    )
            else:
                if issue.state_name in dispatch_states:
                    errors.append(
                        ValidationFinding(
                            code="human_state_policy",
                            message=f"{issue.temp_id} is human-only and cannot be active",
                            severity="error",
                        )
                    )
                if not _has_text(issue.human_reason):
                    errors.append(
                        ValidationFinding(
                            code="missing_human_reason",
                            message=f"{issue.temp_id} is human-only and requires human_reason",
                            severity="error",
                        )
                    )

    errors.extend(_validate_dag(plan.issues))
    warnings.extend(evaluate_agent_repo_paths_quality(plan))
    return ValidationReport(errors=errors, warnings=warnings)


def _looks_multi_deliverable(value: str) -> bool:
    lowered = value.lower()
    separator_count = sum(lowered.count(token) for token in (" and ", " / ", ", "))
    return separator_count >= 2


def _is_over_broad_scope(issue: ProjectPlanIssue) -> bool:
    scope_items = [item for item in [*issue.acceptance_criteria, *issue.validation_steps] if item.strip()]
    title_terms = re.findall(r"[a-zа-я0-9._-]+", issue.title.lower())
    return len(scope_items) > 10 or len(title_terms) > 12


def _has_vague_acceptance_criteria(items: list[str]) -> bool:
    vague_patterns = (
        r"\bworks\b",
        r"\bdone\b",
        r"\bimplemented\b",
        r"\bcomplete\b",
        r"\bready\b",
    )
    normalized = [item.strip().lower() for item in items if item.strip()]
    if not normalized:
        return True
    return any(re.fullmatch(rf"(?:- \[ \]\s*)?{pattern}", item) for item in normalized for pattern in vague_patterns)


def _has_decorative_validation_steps(items: list[str]) -> bool:
    if not items:
        return True
    action_keywords = (
        "run",
        "assert",
        "verify",
        "check",
        "open",
        "curl",
        "pytest",
        "ruff",
        "observe",
        "compare",
        "confirm",
    )
    for item in items:
        lowered = item.lower()
        if any(keyword in lowered for keyword in action_keywords):
            return False
    return True


def _has_requirement_anchor(issue: ProjectPlanIssue, plan: ProjectPlanV1) -> bool:
    area_labels = [label for label in issue.labels if label.startswith("area/")]
    if area_labels and not all(label == "area/platform" for label in area_labels):
        return True
    tokens = {
        token
        for token in re.findall(
            r"[a-zа-я0-9._-]+",
            " ".join(
                part
                for part in (
                    issue.title,
                    issue.summary or "",
                    issue.goal or "",
                    issue.deliverable or "",
                    " ".join(issue.repo_paths),
                )
                if part
            ).lower(),
        )
        if len(token) > 2
    }
    anchors: set[str] = set()
    for item in plan.requirements.api_contracts:
        anchors.update(re.findall(r"[a-zа-я0-9._-]+", f"{item.name} {item.path_or_topic or ''}".lower()))
    for item in plan.requirements.data_model.entities:
        anchors.update(re.findall(r"[a-zа-я0-9._-]+", f"{item.name} {item.purpose or ''}".lower()))
    for item in plan.requirements.external_integrations:
        anchors.update(re.findall(r"[a-zа-я0-9._-]+", f"{item.name} {item.purpose}".lower()))
    anchors.update(
        token
        for group in (
            plan.requirements.infrastructure_requirements.runtime,
            plan.requirements.infrastructure_requirements.platform_constraints,
            plan.requirements.infrastructure_requirements.configuration_and_secrets,
        )
        for entry in group
        for token in re.findall(r"[a-zа-я0-9._-]+", entry.lower())
    )
    return bool(tokens & {token for token in anchors if len(token) > 2})
