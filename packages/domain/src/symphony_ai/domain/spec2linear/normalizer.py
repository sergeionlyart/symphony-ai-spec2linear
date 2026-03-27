from __future__ import annotations

import heapq
import re

from symphony_ai.contracts.spec2linear.critic_repair import CriticRepairResultV1
from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.issue_draft import IssueDescriptionDraftV1
from symphony_ai.contracts.spec2linear.plan_graph import (
    CoverageSummary,
    Epic,
    Milestone,
    PlanGraphV1,
    Task,
)
from symphony_ai.contracts.spec2linear.project_plan import (
    ProjectPlanIssue,
    ProjectPlanMilestone,
    ProjectPlanPlanningSummary,
    ProjectPlanProject,
    ProjectPlanSymphony,
    ProjectPlanV1,
)
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1
from symphony_ai.shared.ids import slugify

from .symphony_policy import effective_dispatch_states

ALLOWED_LABEL_GROUPS = {"type", "exec", "area", "risk"}


def _bullet_lines(items: list[str], *, fallback: str) -> list[str]:
    normalized = [item.strip() for item in items if item.strip()]
    values = normalized or [fallback]
    return [f"- {item}" for item in values]


def _render_project_description(
    requirements: SpecFactsV1,
    plan_graph: PlanGraphV1,
) -> str:
    scope_in = sorted(
        {
            item.strip()
            for item in requirements.responsibility_boundaries.in_scope
            if item.strip()
        }
    )
    scope_out = sorted(
        {
            item.strip()
            for item in [
                *requirements.responsibility_boundaries.out_of_scope,
                *requirements.responsibility_boundaries.explicit_non_responsibilities,
            ]
            if item.strip()
        }
    )
    key_interfaces = sorted(
        {
            " ".join(part for part in [contract.method, contract.path_or_topic] if part)
            or contract.name
            for contract in requirements.api_contracts
            if contract.name.strip() or contract.path_or_topic.strip()
        }
        | {
            integration.name.strip()
            for integration in requirements.external_integrations
            if integration.name.strip()
        }
    )
    delivery_notes = sorted(
        {
            note.strip()
            for note in [
                *plan_graph.planning_assumptions,
                *[
                    f"open-question: {item}"
                    for item in plan_graph.open_questions
                    if item.strip()
                ],
            ]
            if note.strip()
        }
    )
    purpose = (
        plan_graph.project.summary.strip()
        or requirements.service.business_goal
        or requirements.service.summary
    )
    return "\n".join(
        [
            "## Purpose",
            purpose.strip(),
            "",
            "## Scope In",
            *_bullet_lines(scope_in, fallback="none explicitly specified"),
            "",
            "## Scope Out",
            *_bullet_lines(scope_out, fallback="none explicitly specified"),
            "",
            "## Key Interfaces",
            *_bullet_lines(key_interfaces, fallback="none explicitly specified"),
            "",
            "## Delivery Notes",
            *_bullet_lines(
                delivery_notes,
                fallback="Use the validated plan graph as the source of delivery sequencing.",
            ),
        ]
    )


def _render_epic_description(epic: Epic) -> str:
    acceptance = "\n".join(f"- [ ] {item}" for item in epic.acceptance_criteria) or "- [ ] none"
    return "\n".join(
        [
            "## Summary",
            epic.summary,
            "",
            "## Goal",
            epic.goal,
            "",
            "## Acceptance Criteria",
            acceptance,
        ]
    )


def _canonicalize_priority(priority: int) -> int:
    return max(0, min(priority, 4))


def _slug_token(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", value.strip().lower())
    return normalized.strip("-")


def _normalize_label(raw_label: str) -> str | None:
    if not raw_label.strip():
        return None
    if "/" not in raw_label:
        group = "area"
        value = raw_label
    else:
        group, _, value = raw_label.partition("/")
    group_slug = _slug_token(group)
    value_slug = _slug_token(value)
    if not group_slug or not value_slug or group_slug not in ALLOWED_LABEL_GROUPS:
        return None
    return f"{group_slug}/{value_slug}"


def _canonicalize_labels(
    labels: list[str],
    *,
    issue_kind: str,
    agent_executable: bool,
    risk_flags: list[str],
) -> list[str]:
    normalized = {
        item
        for raw_label in labels
        if (item := _normalize_label(raw_label)) is not None
    }
    normalized.update(
        {
            label
            for flag in risk_flags
            if (label := _normalize_label(f"risk/{flag}")) is not None
        }
    )
    if not any(item.startswith("type/") for item in normalized):
        normalized.add(f"type/{issue_kind}")
    if not any(item.startswith("exec/") for item in normalized):
        normalized.add("exec/agent" if agent_executable else "exec/human")
    if not any(item.startswith("area/") for item in normalized):
        normalized.add("area/platform")
    return sorted(normalized)


def _canonicalize_state(
    desired_state: str,
    *,
    agent_executable: bool,
    active_states: list[str],
    handoff_state: str,
) -> str:
    if not agent_executable:
        return "Backlog"
    if desired_state in active_states or desired_state == handoff_state:
        return desired_state
    return active_states[0] if active_states else "Todo"


def _dedupe_by_temp_id(
    items: list[Milestone] | list[Epic] | list[Task],
    *,
    sort_key,
) -> list[Milestone] | list[Epic] | list[Task]:
    deduped: list[Milestone] | list[Epic] | list[Task] = []
    seen: set[str] = set()
    for item in sorted(items, key=sort_key):
        temp_id = str(getattr(item, "temp_id"))
        if temp_id in seen:
            continue
        seen.add(temp_id)
        deduped.append(item)
    return deduped


def _canonicalize_dependencies(
    dependencies: list[str],
    *,
    task_rank: dict[str, int],
) -> list[str]:
    unique_dependencies = {item.strip() for item in dependencies if item.strip()}
    return sorted(
        unique_dependencies,
        key=lambda item: (task_rank.get(item, len(task_rank)), item),
    )


def _topologically_order_tasks(
    tasks: list[Task],
    *,
    task_sort_key,
) -> list[Task]:
    task_by_id = {task.temp_id: task for task in tasks}
    dependency_graph = {
        task.temp_id: {
            dependency
            for dependency in task.dependencies
            if dependency in task_by_id and dependency != task.temp_id
        }
        for task in tasks
    }
    dependents: dict[str, set[str]] = {task.temp_id: set() for task in tasks}
    indegree = {
        task.temp_id: len(dependencies)
        for task, dependencies in zip(tasks, dependency_graph.values(), strict=True)
    }

    for task_id, dependencies in dependency_graph.items():
        for dependency in dependencies:
            dependents[dependency].add(task_id)

    ready: list[tuple[tuple[int, int, int, str], str]] = [
        (task_sort_key(task_by_id[task_id]), task_id)
        for task_id, count in indegree.items()
        if count == 0
    ]
    heapq.heapify(ready)

    ordered: list[Task] = []
    visited: set[str] = set()
    while ready:
        _, task_id = heapq.heappop(ready)
        if task_id in visited:
            continue
        visited.add(task_id)
        ordered.append(task_by_id[task_id])
        for dependent_id in sorted(dependents.get(task_id, set())):
            indegree[dependent_id] -= 1
            if indegree[dependent_id] == 0:
                heapq.heappush(
                    ready,
                    (task_sort_key(task_by_id[dependent_id]), dependent_id),
                )

    remaining = [
        task_by_id[task_id]
        for task_id in task_by_id
        if task_id not in visited
    ]
    ordered.extend(sorted(remaining, key=task_sort_key))
    return ordered


def _render_task_description(task: Task, draft: IssueDescriptionDraftV1) -> str:
    return draft.description_md


def _build_epic_issue(epic: Epic, project_priority: int) -> ProjectPlanIssue:
    return ProjectPlanIssue(
        temp_id=epic.temp_id,
        kind="epic",
        milestone_ref=epic.milestone_ref,
        title=epic.title,
        summary=epic.summary,
        goal=epic.goal,
        description_md=_render_epic_description(epic),
        state_name="Backlog",
        priority=_canonicalize_priority(project_priority),
        labels=_canonicalize_labels(
            list(epic.labels),
            issue_kind="epic",
            agent_executable=False,
            risk_flags=[],
        ),
        order=epic.order,
    )


def _build_task_issue(
    task: Task,
    draft: IssueDescriptionDraftV1,
    eligibility: EligibilityAssessmentV1,
    *,
    active_states: list[str],
    handoff_state: str,
    task_rank: dict[str, int],
) -> ProjectPlanIssue:
    state_name = _canonicalize_state(
        eligibility.derived_state_name,
        agent_executable=eligibility.execution_mode == "agent",
        active_states=active_states,
        handoff_state=handoff_state,
    )
    symphony_ready = eligibility.symphony_ready
    agent_executable = eligibility.execution_mode == "agent"
    missing_information = sorted(
        {
            *draft.missing_information,
            *eligibility.missing_inputs,
            *eligibility.blocking_reasons,
        }
    )
    human_reason = task.human_reason
    if not agent_executable and not human_reason:
        human_reason = "; ".join(
            item
            for item in [*eligibility.blocking_reasons, *eligibility.missing_inputs]
            if item
        ) or "Requires human follow-up"
    return ProjectPlanIssue(
        temp_id=task.temp_id,
        kind=task.kind,
        parent_temp_id=task.parent_temp_id,
        milestone_ref=task.milestone_ref,
        title=task.title,
        summary=task.summary,
        goal=task.goal,
        description_md=_render_task_description(task, draft),
        state_name=state_name,
        priority=_canonicalize_priority(task.priority),
        labels=_canonicalize_labels(
            [*draft.labels, *task.labels],
            issue_kind=task.kind,
            agent_executable=agent_executable,
            risk_flags=list(task.risk_flags),
        ),
        dependencies=_canonicalize_dependencies(
            list(task.dependencies),
            task_rank=task_rank,
        ),
        order=task.order,
        deliverable=task.deliverable,
        acceptance_criteria=list(task.acceptance_criteria),
        validation_steps=list(task.validation_steps),
        done_when=task.done_when,
        agent_executable=agent_executable,
        symphony_ready=symphony_ready,
        missing_information=missing_information,
        human_reason=human_reason,
        repo_paths=list(task.repo_paths_hint),
        risk_flags=list(task.risk_flags),
    )


def normalize_project_plan(
    *,
    run_id: str,
    import_key: str,
    spec_sha256: str,
    source_spec_path: str,
    requirements: SpecFactsV1,
    plan_graph: PlanGraphV1,
    issue_drafts: list[IssueDescriptionDraftV1],
    eligibility_assessments: list[EligibilityAssessmentV1],
    critic_result: CriticRepairResultV1,
    team_key: str,
    project_status_name: str,
    active_states: list[str],
    handoff_state: str,
) -> ProjectPlanV1:
    service_name = requirements.service.name or plan_graph.project.title
    project_slug = slugify(service_name)
    effective_active_states = effective_dispatch_states(active_states)
    effective_handoff_state = handoff_state or "Human Review"
    draft_by_temp_id = {draft.task_temp_id: draft for draft in issue_drafts}
    eligibility_by_temp_id = {
        item.task_temp_id: item for item in eligibility_assessments
    }
    milestone_items = _dedupe_by_temp_id(
        list(plan_graph.milestones),
        sort_key=lambda item: (item.order, item.temp_id),
    )
    milestones = [
        ProjectPlanMilestone(
            temp_id=milestone.temp_id,
            name=milestone.name,
            goal=milestone.goal,
            description_md=milestone.description_md,
            target_date=milestone.target_date,
            exit_criteria=list(milestone.exit_criteria),
            order=milestone.order,
        )
        for milestone in milestone_items
    ]
    milestone_rank = {
        milestone.temp_id: index for index, milestone in enumerate(milestone_items)
    }
    epic_items = _dedupe_by_temp_id(
        list(plan_graph.epics),
        sort_key=lambda item: (
            milestone_rank.get(item.milestone_ref, len(milestone_rank)),
            item.order,
            item.temp_id,
        ),
    )
    epic_rank = {epic.temp_id: index for index, epic in enumerate(epic_items)}
    task_items = _dedupe_by_temp_id(
        list(plan_graph.tasks),
        sort_key=lambda item: (
            milestone_rank.get(item.milestone_ref, len(milestone_rank)),
            epic_rank.get(item.parent_temp_id, len(epic_rank)),
            item.order,
            item.temp_id,
        ),
    )
    ordered_tasks = _topologically_order_tasks(
        list(task_items),
        task_sort_key=lambda item: (
            milestone_rank.get(item.milestone_ref, len(milestone_rank)),
            epic_rank.get(item.parent_temp_id, len(epic_rank)),
            item.order,
            item.temp_id,
        ),
    )
    task_rank = {
        task.temp_id: index for index, task in enumerate(ordered_tasks)
    }
    issues = [
        *[
            _build_epic_issue(epic, plan_graph.project.priority)
            for epic in epic_items
        ],
        *[
            _build_task_issue(
                task,
                draft_by_temp_id[task.temp_id],
                eligibility_by_temp_id[task.temp_id],
                active_states=effective_active_states,
                handoff_state=effective_handoff_state,
                task_rank=task_rank,
            )
            for task in ordered_tasks
        ],
    ]
    eligible_leaf_issue_ids = [
        item.task_temp_id
        for item in eligibility_assessments
        if item.execution_mode == "agent"
        and item.eligibility_status == "eligible"
        and item.derived_state_name in effective_active_states
    ]
    critic_findings = [
        f"[{item.severity}] {item.category}: {item.message}"
        for item in critic_result.findings
    ]
    unresolved_gaps = [
        f"{gap.area}: {gap.description}"
        for gap in critic_result.unresolved_gaps
        if gap.blocks_apply
    ]
    non_blocking_gaps = [
        f"{gap.area}: {gap.description}"
        for gap in critic_result.unresolved_gaps
        if not gap.blocks_apply
    ]

    return ProjectPlanV1(
        run_id=run_id,
        import_key=import_key,
        spec_sha256=spec_sha256,
        source_spec_path=source_spec_path,
        requirements=requirements,
        project=ProjectPlanProject(
            title=plan_graph.project.title,
            summary=plan_graph.project.summary,
            description_md=_render_project_description(requirements, plan_graph),
            team_key=team_key,
            priority=_canonicalize_priority(plan_graph.project.priority),
            status_name=project_status_name,
            tags=sorted({item.strip().lower() for item in plan_graph.project.tags if item.strip()}),
        ),
        milestones=milestones,
        issues=issues,
        planning_summary=ProjectPlanPlanningSummary(
            planning_assumptions=list(plan_graph.planning_assumptions),
            open_questions=list(plan_graph.open_questions),
            coverage_summary=CoverageSummary.model_validate(
                critic_result.coverage_report.model_dump(
                    include=set(CoverageSummary.model_fields)
                )
            ),
            quality_score=critic_result.quality_score,
            critic_verdict=critic_result.verdict,
            critic_summary=critic_findings,
            unresolved_gaps=unresolved_gaps,
            non_blocking_gaps=non_blocking_gaps,
        ),
        symphony=ProjectPlanSymphony(
            project_slug=project_slug,
            active_states=effective_active_states,
            handoff_state=effective_handoff_state,
            eligible_leaf_issue_ids=eligible_leaf_issue_ids,
        ),
    )
