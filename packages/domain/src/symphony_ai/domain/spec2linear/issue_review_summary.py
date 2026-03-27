from __future__ import annotations

import re

from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.issue_draft import IssueDescriptionDraftV1
from symphony_ai.contracts.spec2linear.issue_review_summary import IssueReviewSummaryV1
from symphony_ai.contracts.spec2linear.plan_graph import Task
from symphony_ai.contracts.spec2linear.planning_context import PlanningContextV1


def build_issue_review_summaries(
    tasks: list[Task],
    issue_drafts: list[IssueDescriptionDraftV1],
    eligibility_assessments: list[EligibilityAssessmentV1],
    *,
    planning_context: PlanningContextV1 | None = None,
) -> list[IssueReviewSummaryV1]:
    draft_by_id = {item.task_temp_id: item for item in issue_drafts}
    eligibility_by_id = {item.task_temp_id: item for item in eligibility_assessments}
    return [
        IssueReviewSummaryV1(
            task_temp_id=task.temp_id,
            title=task.title,
            execution_mode=eligibility_by_id[task.temp_id].execution_mode,
            eligibility_status=eligibility_by_id[task.temp_id].eligibility_status,
            deliverable=task.deliverable,
            acceptance_criteria=list(task.acceptance_criteria),
            validation_steps=list(task.validation_steps),
            done_when=task.done_when,
            dependencies=list(task.dependencies),
            repo_paths=list(task.repo_paths_hint),
            missing_information=_sorted_unique(draft_by_id[task.temp_id].missing_information),
            issue_local_blockers=_sorted_unique(draft_by_id[task.temp_id].missing_information),
            project_risks=_project_risks_for_task(task, planning_context),
            sections_present=_sections_present(draft_by_id[task.temp_id].description_md),
        )
        for task in sorted(tasks, key=lambda item: (item.order, item.temp_id))
        if task.temp_id in draft_by_id and task.temp_id in eligibility_by_id
    ]


def _sections_present(markdown_text: str) -> list[str]:
    sections = []
    for line in markdown_text.splitlines():
        if not line.startswith("## "):
            continue
        name = line[3:].strip()
        if name and name not in sections:
            sections.append(name)
    return sections


def _project_risks_for_task(
    task: Task,
    planning_context: PlanningContextV1 | None,
) -> list[str]:
    if planning_context is None:
        return []
    candidates = [
        *(f"{item.area}: {item.description}" for item in planning_context.global_blockers),
        *planning_context.decision_signals,
        *planning_context.operational_guardrails,
    ]
    if not candidates:
        return []
    task_terms = _meaningful_terms(
        " ".join(
            [
                task.title,
                task.summary,
                task.goal,
                task.deliverable,
                *task.scope_in,
                *task.scope_out,
                *task.labels,
                *task.risk_flags,
            ]
        )
    )
    if len(task_terms) < 2:
        return []
    matched = [
        item
        for item in candidates
        if _matches_task_terms(item, task_terms)
    ]
    return _sorted_unique(matched)


def _matches_task_terms(candidate: str, task_terms: set[str]) -> bool:
    candidate_terms = _meaningful_terms(candidate)
    if not candidate_terms:
        return False
    overlap = candidate_terms & task_terms
    if len(overlap) >= 2:
        return True
    candidate_text = candidate.lower()
    if any(token in candidate_text for token in ("ocr", "mistral", "resume", "overwrite")):
        return bool(overlap)
    return False


def _sorted_unique(items: list[str]) -> list[str]:
    return sorted({item for item in items if item and item.strip()}, key=str.lower)


def _meaningful_terms(value: str) -> set[str]:
    stopwords = {
        "task",
        "review",
        "runtime",
        "policy",
        "local",
        "flow",
        "with",
        "для",
        "как",
        "при",
        "task",
        "review",
        "policy",
        "local",
        "flow",
    }
    return {
        token
        for token in re.findall(r"[a-zа-я0-9._-]+", value.lower())
        if len(token) > 2 and token not in stopwords
    }
