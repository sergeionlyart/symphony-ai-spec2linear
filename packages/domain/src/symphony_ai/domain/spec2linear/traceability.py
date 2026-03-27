from __future__ import annotations

import re

from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanIssue, ProjectPlanV1
from symphony_ai.contracts.spec2linear.spec_preparse import SpecPreparseV1
from symphony_ai.contracts.spec2linear.traceability import (
    TraceabilityMatrixV1,
    TraceabilityRequirementLinkV1,
    TraceabilityTaskLinkV1,
)


def build_traceability_matrix(
    spec_preparse: SpecPreparseV1,
    project_plan: ProjectPlanV1,
) -> TraceabilityMatrixV1:
    milestones = {item.temp_id: item for item in project_plan.milestones}
    epics = {
        item.temp_id: item
        for item in project_plan.issues
        if item.kind == "epic"
    }
    tasks = {
        item.temp_id: item
        for item in project_plan.issues
        if item.kind in {"task", "review"}
    }
    linked_requirements_by_task: dict[str, set[str]] = {task_id: set() for task_id in tasks}
    links: list[TraceabilityRequirementLinkV1] = []

    for requirement in spec_preparse.requirements:
        milestone_ids = [
            item_id
            for item_id, item in milestones.items()
            if _matches_requirement(requirement.text, requirement.keywords, item.name, item.goal)
        ]
        epic_ids = [
            item_id
            for item_id, item in epics.items()
            if _matches_requirement(
                requirement.text,
                requirement.keywords,
                item.title,
                item.summary or "",
                item.goal or "",
            )
        ]
        issue_ids = [
            item_id
            for item_id, item in tasks.items()
            if _matches_issue(requirement.text, requirement.keywords, item)
        ]
        for issue_id in issue_ids:
            linked_requirements_by_task.setdefault(issue_id, set()).add(
                requirement.requirement_id
            )
        links.append(
            TraceabilityRequirementLinkV1(
                requirement_id=requirement.requirement_id,
                category=requirement.category,
                text=requirement.text,
                milestone_ids=milestone_ids,
                epic_ids=epic_ids,
                issue_ids=issue_ids,
                coverage_status="covered"
                if (milestone_ids or epic_ids or issue_ids)
                else "uncovered",
            )
        )

    task_links = [
        TraceabilityTaskLinkV1(
            issue_id=item_id,
            title=item.title,
            requirement_ids=sorted(linked_requirements_by_task.get(item_id, set())),
        )
        for item_id, item in sorted(tasks.items())
    ]

    return TraceabilityMatrixV1(
        links=links,
        task_links=task_links,
        uncovered_requirement_ids=sorted(
            item.requirement_id for item in links if item.coverage_status == "uncovered"
        ),
        orphan_issue_ids=sorted(
            item_id
            for item_id, requirement_ids in linked_requirements_by_task.items()
            if not requirement_ids
        ),
    )


def _matches_issue(
    requirement_text: str,
    requirement_keywords: list[str],
    issue: ProjectPlanIssue,
) -> bool:
    return _matches_requirement(
        requirement_text,
        requirement_keywords,
        issue.title,
        issue.summary or "",
        issue.goal or "",
        issue.deliverable or "",
        *issue.labels,
        *issue.repo_paths,
    )


def _matches_requirement(
    requirement_text: str,
    requirement_keywords: list[str],
    *parts: str,
) -> bool:
    combined = " ".join(part for part in parts if part)
    if not combined.strip():
        return False
    candidate_terms = _keywords(combined)
    required_terms = set(requirement_keywords or _keywords(requirement_text))
    return len(required_terms & candidate_terms) >= 1


def _keywords(value: str) -> set[str]:
    stopwords = {
        "task",
        "issue",
        "project",
        "service",
        "system",
        "для",
        "как",
        "или",
        "and",
        "the",
        "with",
    }
    return {
        token
        for token in re.findall(r"[a-zа-я0-9._-]+", value.lower())
        if len(token) > 2 and token not in stopwords
    }
