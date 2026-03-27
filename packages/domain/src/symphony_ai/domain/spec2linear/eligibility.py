from __future__ import annotations

from collections.abc import Iterable

from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.plan_graph import PlanGraphV1, Task
from symphony_ai.contracts.spec2linear.planning_context import PlanningContextV1


def resolve_eligibility_assessments(
    plan_graph: PlanGraphV1,
    *,
    planning_context: PlanningContextV1,
) -> list[EligibilityAssessmentV1]:
    return [
        resolve_task_eligibility(
            task,
            planning_context=planning_context,
        )
        for task in sorted(plan_graph.tasks, key=lambda item: (item.order, item.temp_id))
    ]


def resolve_task_eligibility(
    task: Task,
    *,
    planning_context: PlanningContextV1,
) -> EligibilityAssessmentV1:
    missing_inputs = _missing_inputs_for_task(task)
    blocking_reasons = [
        f"{gap.area}: {gap.description}"
        for gap in planning_context.blocking_gaps
        if gap.blocks_agent_execution
    ]
    policy_notes: list[str] = []
    if not task.repo_paths_hint:
        policy_notes.append("repo_paths_hint missing")
    if not task.agent_executable and task.human_reason:
        policy_notes.append(task.human_reason)

    if blocking_reasons:
        execution_mode = "human"
        eligibility_status = "blocked"
        derived_state_name = "Backlog"
        symphony_ready = False
    elif task.agent_executable and not missing_inputs:
        execution_mode = "agent"
        eligibility_status = "eligible"
        derived_state_name = _derive_active_state(
            task.state_name,
            active_states=planning_context.planning_constraints.active_states,
        )
        symphony_ready = True
    else:
        execution_mode = "human"
        eligibility_status = "needs_human"
        derived_state_name = "Backlog"
        symphony_ready = False

    return EligibilityAssessmentV1(
        task_temp_id=task.temp_id,
        execution_mode=execution_mode,
        eligibility_status=eligibility_status,
        derived_state_name=derived_state_name,
        symphony_ready=symphony_ready,
        blocking_reasons=blocking_reasons,
        missing_inputs=missing_inputs,
        policy_notes=policy_notes,
    )


def eligible_leaf_issue_ids(
    assessments: Iterable[EligibilityAssessmentV1],
) -> list[str]:
    return [
        item.task_temp_id
        for item in assessments
        if item.execution_mode == "agent" and item.eligibility_status == "eligible"
    ]


def _missing_inputs_for_task(task: Task) -> list[str]:
    missing: list[str] = []
    if not task.deliverable.strip():
        missing.append("deliverable")
    if not any(item.strip() for item in task.acceptance_criteria):
        missing.append("acceptance criteria")
    if not any(item.strip() for item in task.validation_steps):
        missing.append("validation steps")
    if not task.done_when.strip():
        missing.append("done_when")
    if not any(item.strip() for item in task.scope_in + task.scope_out):
        missing.append("bounded scope")
    return missing


def _derive_active_state(desired_state: str, *, active_states: list[str]) -> str:
    if desired_state in active_states:
        return desired_state
    if active_states:
        return active_states[0]
    return "Todo"
