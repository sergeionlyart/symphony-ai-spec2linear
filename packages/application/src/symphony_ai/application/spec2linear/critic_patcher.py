from __future__ import annotations

from dataclasses import dataclass

from symphony_ai.contracts.spec2linear.critic_repair import (
    CriticRepairResultV1,
    IssuePatch,
    PlanPatch,
    ProjectPatch,
)
from symphony_ai.contracts.spec2linear.issue_draft import IssueDescriptionDraftV1
from symphony_ai.contracts.spec2linear.plan_graph import (
    Epic,
    Milestone,
    PlanGraphProject,
    PlanGraphV1,
    Task,
)


@dataclass(frozen=True, slots=True)
class CriticPatchResult:
    plan_graph: PlanGraphV1
    issue_drafts: list[IssueDescriptionDraftV1]
    rerender_task_ids: set[str]


def apply_critic_patches(
    plan_graph: PlanGraphV1,
    issue_drafts: list[IssueDescriptionDraftV1],
    critic_result: CriticRepairResultV1,
) -> CriticPatchResult:
    patched_plan = _apply_plan_patch(plan_graph, critic_result.plan_patch)
    patched_drafts = _apply_issue_patch(
        issue_drafts,
        critic_result.issue_patch,
        removed_task_ids=set(critic_result.plan_patch.remove_task_ids),
        removed_epic_ids=set(critic_result.plan_patch.remove_epic_ids),
        tasks=patched_plan.tasks,
    )
    rerender_task_ids = _collect_rerender_task_ids(
        patched_plan=patched_plan,
        plan_patch=critic_result.plan_patch,
    )
    return CriticPatchResult(
        plan_graph=patched_plan,
        issue_drafts=patched_drafts,
        rerender_task_ids=rerender_task_ids,
    )


def summarize_critic_result(critic_result: CriticRepairResultV1) -> tuple[list[str], list[str]]:
    findings = [
        f"[{item.severity}] {item.target_type}:{item.target_id} - {item.message}"
        for item in critic_result.findings
    ]
    unresolved = [
        f"{gap.area}: {gap.description}"
        for gap in critic_result.unresolved_gaps
        if gap.blocks_apply
    ]
    return findings, unresolved


def _apply_plan_patch(plan_graph: PlanGraphV1, patch: PlanPatch) -> PlanGraphV1:
    project = _apply_project_patch(plan_graph.project, patch.update_project)
    milestones = _upsert_items(
        items=plan_graph.milestones,
        upserts=patch.upsert_milestones,
        removed_ids=set(),
        sort_key=lambda item: item.order,
    )
    epics = _upsert_items(
        items=plan_graph.epics,
        upserts=patch.upsert_epics,
        removed_ids=set(patch.remove_epic_ids),
        sort_key=lambda item: item.order,
    )
    tasks = _upsert_items(
        items=plan_graph.tasks,
        upserts=patch.upsert_tasks,
        removed_ids=set(patch.remove_task_ids),
        sort_key=lambda item: item.order,
    )
    allowed_epics = {epic.temp_id for epic in epics}
    tasks = [task for task in tasks if task.parent_temp_id in allowed_epics]
    return plan_graph.model_copy(
        update={
            "project": project,
            "milestones": milestones,
            "epics": epics,
            "tasks": tasks,
        }
    )


def _apply_project_patch(
    project: PlanGraphProject,
    patch: ProjectPatch,
) -> PlanGraphProject:
    update: dict[str, object] = {}
    if patch.title is not None:
        update["title"] = patch.title
    if patch.summary is not None:
        update["summary"] = patch.summary
    if patch.description_md is not None:
        update["description_md"] = patch.description_md
    if patch.priority is not None:
        update["priority"] = patch.priority
    if patch.status_name is not None:
        update["status_name"] = patch.status_name
    if patch.team_key is not None:
        update["team_key"] = patch.team_key
    if patch.handoff_state is not None:
        update["handoff_state"] = patch.handoff_state
    if patch.tags:
        update["tags"] = list(patch.tags)
    if patch.active_states:
        update["active_states"] = list(patch.active_states)
    if not update:
        return project
    return project.model_copy(update=update)


def _apply_issue_patch(
    issue_drafts: list[IssueDescriptionDraftV1],
    patch: IssuePatch,
    *,
    removed_task_ids: set[str],
    removed_epic_ids: set[str],
    tasks: list[Task],
) -> list[IssueDescriptionDraftV1]:
    allowed_task_ids = {
        task.temp_id
        for task in tasks
        if task.parent_temp_id not in removed_epic_ids
    }
    drafts = {
        item.task_temp_id: item
        for item in issue_drafts
        if item.task_temp_id in allowed_task_ids
        and item.task_temp_id not in removed_task_ids
        and item.task_temp_id not in patch.remove_task_ids
    }
    for item in patch.upsert:
        if item.task_temp_id in allowed_task_ids:
            drafts[item.task_temp_id] = item
    return [drafts[temp_id] for temp_id in sorted(drafts)]


def _collect_rerender_task_ids(
    *,
    patched_plan: PlanGraphV1,
    plan_patch: PlanPatch,
) -> set[str]:
    if _project_patch_has_updates(plan_patch.update_project):
        return {task.temp_id for task in patched_plan.tasks}

    changed_milestone_ids = {item.temp_id for item in plan_patch.upsert_milestones}
    changed_epic_ids = {item.temp_id for item in plan_patch.upsert_epics}
    changed_task_ids = {item.temp_id for item in plan_patch.upsert_tasks}
    removed_task_ids = set(plan_patch.remove_task_ids)

    rerender_task_ids: set[str] = set()
    for task in patched_plan.tasks:
        if task.temp_id in changed_task_ids:
            rerender_task_ids.add(task.temp_id)
            continue
        if task.milestone_ref in changed_milestone_ids:
            rerender_task_ids.add(task.temp_id)
            continue
        if task.parent_temp_id in changed_epic_ids:
            rerender_task_ids.add(task.temp_id)
            continue
        if any(
            dependency in changed_task_ids or dependency in removed_task_ids
            for dependency in task.dependencies
        ):
            rerender_task_ids.add(task.temp_id)
    return rerender_task_ids


def _project_patch_has_updates(patch: ProjectPatch) -> bool:
    return bool(
        patch.model_dump(
            exclude_defaults=True,
            exclude_none=True,
        )
    )


def _upsert_items(
    *,
    items: list[Milestone] | list[Epic] | list[Task],
    upserts: list[Milestone] | list[Epic] | list[Task],
    removed_ids: set[str],
    sort_key,
) -> list[Milestone] | list[Epic] | list[Task]:
    mapping = {
        str(getattr(item, "temp_id")): item
        for item in items
        if str(getattr(item, "temp_id")) not in removed_ids
    }
    for item in upserts:
        mapping[str(getattr(item, "temp_id"))] = item
    return sorted(mapping.values(), key=sort_key)
