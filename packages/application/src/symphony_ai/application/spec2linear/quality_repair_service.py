from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.issue_draft import IssueDescriptionDraftV1
from symphony_ai.contracts.spec2linear.issue_review_summary import IssueReviewSummaryV1
from symphony_ai.contracts.spec2linear.plan_graph import PlanGraphV1, Task
from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanV1
from symphony_ai.contracts.spec2linear.quality_scorecard import (
    PostRepairAuditV1,
    QualityScorecardV1,
)
from symphony_ai.contracts.spec2linear.repair_report import (
    RepairAttemptV1,
    RepairReportV1,
)
from symphony_ai.contracts.spec2linear.traceability import TraceabilityMatrixV1
from symphony_ai.domain.spec2linear.plan_consolidation import consolidate_plan_graph
from symphony_ai.shared.json import write_json_file

from .decision_engine import build_phase_decision, write_phase_decision_artifacts


@dataclass(frozen=True, slots=True)
class QualityRepairSnapshot:
    plan_graph: PlanGraphV1
    eligibility_assessments: list[EligibilityAssessmentV1]
    issue_drafts: list[IssueDescriptionDraftV1]
    issue_review_summaries: list[IssueReviewSummaryV1]
    project_plan: ProjectPlanV1
    validation_report: object
    traceability_matrix: TraceabilityMatrixV1
    quality_scorecard: QualityScorecardV1
    audit: PostRepairAuditV1


class QualityRepairService:
    def __init__(self, config: Spec2LinearConfig) -> None:
        self._config = config

    def execute(
        self,
        *,
        run_id: str,
        artifacts_dir: Path,
        planning_context,
        initial_snapshot: QualityRepairSnapshot,
        evaluate_candidate: Callable[[PlanGraphV1], QualityRepairSnapshot],
    ) -> tuple[QualityRepairSnapshot, RepairReportV1]:
        current = initial_snapshot
        attempts: list[RepairAttemptV1] = []
        max_attempts = max(0, self._config.autonomy.quality_repair_max_attempts)

        for attempt_index in range(1, max_attempts + 1):
            action = self._choose_action(current)
            if action is None:
                break
            candidate_plan_graph = self._apply_action(
                action,
                current.plan_graph,
                planning_context=planning_context,
                traceability_matrix=current.traceability_matrix,
            )
            if candidate_plan_graph.model_dump(mode="python") == current.plan_graph.model_dump(
                mode="python"
            ):
                attempts.append(
                    RepairAttemptV1(
                        attempt=attempt_index,
                        action=action,
                        finding_codes=_finding_codes(current.audit),
                        outcome="no_change",
                        before_score=current.quality_scorecard.overall_score,
                        after_score=current.quality_scorecard.overall_score,
                        before_recommendation=current.audit.promotion_recommendation,
                        after_recommendation=current.audit.promotion_recommendation,
                        notes=["Repair action produced no deterministic delta."],
                    )
                )
                break
            repaired = evaluate_candidate(candidate_plan_graph)
            attempts.append(
                RepairAttemptV1(
                    attempt=attempt_index,
                    action=action,
                    finding_codes=_finding_codes(current.audit),
                    outcome="applied",
                    before_score=current.quality_scorecard.overall_score,
                    after_score=repaired.quality_scorecard.overall_score,
                    before_recommendation=current.audit.promotion_recommendation,
                    after_recommendation=repaired.audit.promotion_recommendation,
                    notes=_attempt_notes(current, repaired),
                )
            )
            current = repaired
            if current.audit.promotion_recommendation == "ready_for_live":
                break

        report = RepairReportV1(
            run_id=run_id,
            initial_recommendation=initial_snapshot.audit.promotion_recommendation,
            final_recommendation=current.audit.promotion_recommendation,
            initial_score=initial_snapshot.quality_scorecard.overall_score,
            final_score=current.quality_scorecard.overall_score,
            repaired=current.audit.promotion_recommendation
            != initial_snapshot.audit.promotion_recommendation,
            escalation_code=(
                "granularity_repair_exhausted"
                if current.audit.promotion_recommendation != "ready_for_live"
                and bool(attempts)
                else None
            ),
            attempts=attempts,
        )
        self._write_artifacts(artifacts_dir, report)
        decision = build_phase_decision(
            phase_name="plan-repair",
            decision=(
                "continue"
                if current.audit.promotion_recommendation == "ready_for_live"
                else "escalate"
            ),
            reason_code=report.escalation_code or "repair_completed",
            reason_class="quality",
            message=(
                "Quality repair loop finished with ready_for_live."
                if current.audit.promotion_recommendation == "ready_for_live"
                else "Quality repair loop exhausted without reaching ready_for_live."
            ),
            safe_to_continue=current.audit.promotion_recommendation == "ready_for_live",
            attempt_budget_left=max(0, max_attempts - len(attempts)),
            details={"attempt_count": len(attempts)},
        )
        write_phase_decision_artifacts(
            artifacts_dir,
            phase_name="plan-repair",
            decision=decision,
        )
        return current, report

    def _choose_action(self, snapshot: QualityRepairSnapshot) -> str | None:
        codes = _finding_codes(snapshot.audit)
        if "over_decomposed_plan" in codes or not snapshot.quality_scorecard.granularity_ok:
            return "consolidate_plan_graph"
        if snapshot.quality_scorecard.duplicate_task_count > 0:
            return "dedupe_duplicate_leaf_tasks"
        if "orphan_tasks_present" in codes:
            return "drop_orphan_review_tasks"
        return None

    def _apply_action(
        self,
        action: str,
        plan_graph: PlanGraphV1,
        *,
        planning_context,
        traceability_matrix: TraceabilityMatrixV1,
    ) -> PlanGraphV1:
        if action == "consolidate_plan_graph":
            return consolidate_plan_graph(plan_graph, planning_context=planning_context)
        if action == "dedupe_duplicate_leaf_tasks":
            return _dedupe_duplicate_leaf_tasks(plan_graph)
        if action == "drop_orphan_review_tasks":
            return _drop_orphan_review_tasks(plan_graph, traceability_matrix=traceability_matrix)
        return plan_graph

    def _write_artifacts(self, artifacts_dir: Path, report: RepairReportV1) -> None:
        attempts_dir = artifacts_dir / "repair.attempts"
        attempts_dir.mkdir(parents=True, exist_ok=True)
        for attempt in report.attempts:
            write_json_file(
                attempts_dir / f"attempt-{attempt.attempt:02d}.json",
                attempt.model_dump(by_alias=True),
            )
        write_json_file(
            artifacts_dir / "repair.report.json",
            report.model_dump(by_alias=True),
        )


def _finding_codes(audit: PostRepairAuditV1) -> list[str]:
    findings = (
        audit.coverage_findings
        + audit.granularity_findings
        + audit.dependency_findings
        + audit.readiness_findings
    )
    return sorted({item.code for item in findings})


def _attempt_notes(
    before: QualityRepairSnapshot,
    after: QualityRepairSnapshot,
) -> list[str]:
    notes: list[str] = []
    if after.quality_scorecard.overall_score > before.quality_scorecard.overall_score:
        notes.append("overall_score_improved")
    if after.quality_scorecard.granularity_ok and not before.quality_scorecard.granularity_ok:
        notes.append("granularity_improved")
    if (
        len(after.traceability_matrix.orphan_issue_ids)
        < len(before.traceability_matrix.orphan_issue_ids)
    ):
        notes.append("orphan_issue_count_reduced")
    if not notes:
        notes.append("quality_delta_recorded")
    return notes


def _dedupe_duplicate_leaf_tasks(plan_graph: PlanGraphV1) -> PlanGraphV1:
    groups: dict[tuple[str, str, str, str], list[Task]] = {}
    for task in plan_graph.tasks:
        key = (
            task.kind,
            task.parent_temp_id,
            task.milestone_ref,
            task.title.strip().lower(),
        )
        groups.setdefault(key, []).append(task)
    replacement_by_temp_id: dict[str, str] = {}
    merged_tasks: dict[str, Task] = {}
    removed_ids: set[str] = set()
    for group in groups.values():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda item: (item.order, item.temp_id))
        anchor = ordered[0]
        merged_tasks[anchor.temp_id] = anchor.model_copy(
            update={
                "dependencies": _unique(
                    dependency
                    for task in ordered
                    for dependency in task.dependencies
                    if dependency not in {item.temp_id for item in ordered}
                ),
                "acceptance_criteria": _unique(
                    item for task in ordered for item in task.acceptance_criteria
                ),
                "validation_steps": _unique(
                    item for task in ordered for item in task.validation_steps
                ),
                "repo_paths_hint": _unique(
                    item for task in ordered for item in task.repo_paths_hint
                ),
                "labels": _unique(item for task in ordered for item in task.labels),
                "risk_flags": _unique(item for task in ordered for item in task.risk_flags),
            }
        )
        for task in ordered:
            replacement_by_temp_id[task.temp_id] = anchor.temp_id
            if task.temp_id != anchor.temp_id:
                removed_ids.add(task.temp_id)
    if not removed_ids:
        return plan_graph
    tasks: list[Task] = []
    for task in plan_graph.tasks:
        if task.temp_id in removed_ids:
            continue
        candidate = merged_tasks.get(task.temp_id, task)
        tasks.append(
            candidate.model_copy(
                update={
                    "dependencies": _rewrite_dependencies(
                        candidate.dependencies,
                        replacement_by_temp_id,
                        self_id=candidate.temp_id,
                    )
                }
            )
        )
    return plan_graph.model_copy(update={"tasks": tasks})


def _drop_orphan_review_tasks(
    plan_graph: PlanGraphV1,
    *,
    traceability_matrix: TraceabilityMatrixV1,
) -> PlanGraphV1:
    orphan_ids = {
        issue_id
        for issue_id in traceability_matrix.orphan_issue_ids
        if issue_id.startswith("TASK-")
    }
    if not orphan_ids:
        return plan_graph
    downstream_dependencies = {
        dependency for task in plan_graph.tasks for dependency in task.dependencies
    }
    removable = {
        task.temp_id
        for task in plan_graph.tasks
        if task.kind == "review"
        and task.temp_id in orphan_ids
        and task.temp_id not in downstream_dependencies
    }
    if not removable:
        return plan_graph
    return plan_graph.model_copy(
        update={
            "tasks": [
                task for task in plan_graph.tasks if task.temp_id not in removable
            ]
        }
    )


def _rewrite_dependencies(
    dependencies: list[str],
    replacement_by_temp_id: dict[str, str],
    *,
    self_id: str,
) -> list[str]:
    rewritten: list[str] = []
    for dependency in dependencies:
        target = replacement_by_temp_id.get(dependency, dependency)
        if target == self_id or target in rewritten:
            continue
        rewritten.append(target)
    return rewritten


def _unique(items) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return seen
