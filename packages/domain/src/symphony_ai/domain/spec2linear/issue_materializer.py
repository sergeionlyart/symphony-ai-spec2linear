from __future__ import annotations

import re

from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.issue_draft import IssueDescriptionDraftV1
from symphony_ai.contracts.spec2linear.plan_graph import Epic, Milestone, PlanGraphProject, Task
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1


def _render_bullets(items: list[str]) -> str:
    if not items:
        return "- none"
    return "\n".join(f"- {item}" for item in items)


def _render_checklist(items: list[str]) -> str:
    if not items:
        return "- [ ] none"
    return "\n".join(f"- [ ] {item}" for item in items)


def _render_dependencies(items: list[str]) -> str:
    if not items:
        return "- none"
    return "\n".join(f"- blocked by: {item}" for item in items)


def _render_validation(items: list[str]) -> str:
    if not items:
        return "# validation steps not defined"
    return "\n".join(items)


def _build_description(
    *,
    project: PlanGraphProject,
    milestone: Milestone,
    epic: Epic,
    task: Task,
    eligibility: EligibilityAssessmentV1,
    requirements: SpecFactsV1,
) -> str:
    context_lines = [
        f"Project: {project.title}",
        f"Milestone: {milestone.name}",
        f"Epic: {epic.title}",
    ]
    if requirements.service.summary:
        context_lines.append(f"Service summary: {requirements.service.summary}")

    execution_notes = [
        f"execution mode: {eligibility.execution_mode}",
        f"eligibility status: {eligibility.eligibility_status}",
        f"labels: {', '.join(task.labels) if task.labels else 'none'}",
        f"risk flags: {', '.join(task.risk_flags) if task.risk_flags else 'none'}",
        f"repo path hints: {', '.join(task.repo_paths_hint) if task.repo_paths_hint else 'none'}",
    ]

    missing_information = [
        *eligibility.missing_inputs,
        *eligibility.blocking_reasons,
    ]
    if not missing_information and task.human_reason:
        missing_information = [task.human_reason]
    if not missing_information:
        missing_information = ["none"]

    impacted_interfaces = _grounded_api_items(task, requirements)
    data_touchpoints = _grounded_data_items(task, requirements)
    integration_notes = _grounded_integrations(task, requirements)
    operational_notes = _grounded_operational_notes(task, eligibility)

    extra_sections: list[str] = []
    if impacted_interfaces:
        extra_sections.extend(["", "## Impacted Interfaces", _render_bullets(impacted_interfaces)])
    if data_touchpoints:
        extra_sections.extend(["", "## Data Touchpoints", _render_bullets(data_touchpoints)])
    if integration_notes:
        extra_sections.extend(["", "## Integration Notes", _render_bullets(integration_notes)])
    if operational_notes:
        extra_sections.extend(["", "## Operational / Safety Notes", _render_bullets(operational_notes)])

    return "\n".join(
        [
            "## Context",
            _render_bullets(context_lines),
            "",
            "## Goal",
            task.goal,
            "",
            "## In Scope",
            _render_bullets(task.scope_in),
            "",
            "## Out of Scope",
            _render_bullets(task.scope_out),
            "",
            "## Deliverable",
            f"- {task.deliverable}",
            "",
            "## Acceptance Criteria",
            _render_checklist(task.acceptance_criteria),
            "",
            "## Validation",
            "```bash",
            _render_validation(task.validation_steps),
            "```",
            "",
            "## Dependencies",
            _render_dependencies(task.dependencies),
            *extra_sections,
            "",
            "## Execution Notes",
            _render_bullets(execution_notes),
            "",
            "## Done When",
            f"- {task.done_when}",
            "",
            "## Missing Information",
            _render_bullets(missing_information),
        ]
    )


def _grounded_api_items(task: Task, requirements: SpecFactsV1) -> list[str]:
    return _grounded_matches(
        task,
        (
            f"{item.name}: {item.method or item.protocol or 'interface'} {item.path_or_topic or ''}".strip()
            for item in requirements.api_contracts
        ),
    )


def _grounded_data_items(task: Task, requirements: SpecFactsV1) -> list[str]:
    return _grounded_matches(
        task,
        (
            f"{item.name}: {item.purpose or 'data entity'}".strip()
            for item in requirements.data_model.entities
        ),
    )


def _grounded_integrations(task: Task, requirements: SpecFactsV1) -> list[str]:
    return _grounded_matches(
        task,
        (
            f"{item.name}: {item.direction} {item.purpose}".strip()
            for item in requirements.external_integrations
        ),
    )


def _grounded_operational_notes(
    task: Task,
    eligibility: EligibilityAssessmentV1,
) -> list[str]:
    notes = [*task.risk_flags, *eligibility.blocking_reasons, *eligibility.missing_inputs]
    if task.repo_paths_hint:
        notes.append("Touched code areas: " + ", ".join(task.repo_paths_hint))
    return sorted({item for item in notes if item and item.strip()}, key=str.lower)


def _grounded_matches(task: Task, items) -> list[str]:
    task_terms = {
        token
        for token in re.findall(
            r"[a-zа-я0-9._-]+",
            " ".join(
                [
                    task.title,
                    task.summary,
                    task.goal,
                    task.deliverable,
                    *task.scope_in,
                    *task.labels,
                    *task.repo_paths_hint,
                ]
            ).lower(),
        )
        if len(token) > 2
    }
    grounded = []
    for item in items:
        item_terms = {
            token
            for token in re.findall(r"[a-zа-я0-9._-]+", item.lower())
            if len(token) > 2
        }
        if item_terms & task_terms:
            grounded.append(item)
    return sorted(set(grounded), key=str.lower)


def materialize_issue_description(
    *,
    project: PlanGraphProject,
    milestone: Milestone,
    epic: Epic,
    task: Task,
    eligibility: EligibilityAssessmentV1,
    requirements: SpecFactsV1,
) -> IssueDescriptionDraftV1:
    return IssueDescriptionDraftV1(
        task_temp_id=task.temp_id,
        title=task.title,
        agent_executable=eligibility.execution_mode == "agent",
        state_name=eligibility.derived_state_name,
        labels=list(task.labels),
        symphony_ready=eligibility.symphony_ready,
        missing_information=[
            *eligibility.missing_inputs,
            *eligibility.blocking_reasons,
        ],
        description_md=_build_description(
            project=project,
            milestone=milestone,
            epic=epic,
            task=task,
            eligibility=eligibility,
            requirements=requirements,
        ),
    )
