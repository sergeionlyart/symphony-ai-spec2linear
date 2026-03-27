from __future__ import annotations

from collections import defaultdict

from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanIssue, ProjectPlanV1
from symphony_ai.contracts.spec2linear.traceability import TraceabilityMatrixV1
from symphony_ai.domain.spec2linear.validator import ValidationReport


def _excerpt(markdown_text: str, *, limit: int = 220) -> str:
    compact = " ".join(markdown_text.split())
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 3]}..."


def render_preview(
    plan: ProjectPlanV1,
    report: ValidationReport,
    *,
    traceability_matrix: TraceabilityMatrixV1 | None = None,
) -> str:
    lines: list[str] = [
        "# spec2linear Preview",
        "",
        "## Run",
        f"- run_id: {plan.run_id}",
        f"- import_key: {plan.import_key}",
        f"- source_spec_path: {plan.source_spec_path}",
        "",
        "## Summary",
        f"- title: {plan.project.title}",
        f"- team: {plan.project.team_key}",
        f"- priority: {plan.project.priority}",
        f"- status: {plan.project.status_name}",
        f"- project_slug: {plan.symphony.project_slug}",
        f"- tags: {', '.join(plan.project.tags) if plan.project.tags else 'none'}",
        f"- description_excerpt: {_excerpt(plan.project.description_md)}",
        "",
        "## Coverage",
    ]
    coverage = plan.planning_summary.coverage_summary.model_dump()
    lines.extend(f"- {key}: {value}" for key, value in coverage.items())

    lines.extend(["", "## Milestones"])
    issues_by_milestone: dict[str, list[ProjectPlanIssue]] = defaultdict(list)
    for issue in plan.issues:
        issues_by_milestone[issue.milestone_ref or "none"].append(issue)

    for milestone in plan.milestones:
        lines.extend(
            [
                f"### {milestone.temp_id} {milestone.name}",
                f"- goal: {milestone.goal}",
                f"- target_date: {milestone.target_date or 'none'}",
                f"- exit criteria: {', '.join(milestone.exit_criteria) if milestone.exit_criteria else 'none'}",
            ]
        )
        parents = [
            issue for issue in issues_by_milestone.get(milestone.temp_id, []) if issue.kind == "epic"
        ]
        leaves = [
            issue
            for issue in issues_by_milestone.get(milestone.temp_id, [])
            if issue.kind in {"task", "review"}
        ]
        lines.append("- parent issues:")
        if parents:
            for parent in parents:
                lines.append(f"  - {parent.temp_id} {parent.title}")
                child_issues = [
                    issue for issue in leaves if issue.parent_temp_id == parent.temp_id
                ]
                if child_issues:
                    lines.extend(
                        _format_leaf_issue(issue, indent="    - ") for issue in child_issues
                    )
        else:
            lines.append("  - none")
        lines.append("- leaf issues:")
        if leaves:
            unparented = [
                issue for issue in leaves if issue.parent_temp_id not in {item.temp_id for item in parents}
            ]
            lines.extend(_format_leaf_issue(issue, indent="  - ") for issue in unparented)
        else:
            lines.append("  - none")

    lines.extend(["", "## Dependencies"])
    dependency_lines = [
        f"- {dependency} -> {issue.temp_id}"
        for issue in plan.issues
        if issue.kind in {"task", "review"}
        for dependency in issue.dependencies
    ]
    lines.extend(dependency_lines or ["- none"])

    lines.extend(["", "## Critic Summary"])
    lines.append(f"- verdict: {plan.planning_summary.critic_verdict}")
    lines.append(f"- quality_score: {plan.planning_summary.quality_score}")
    if plan.planning_summary.critic_summary:
        lines.extend(f"- {item}" for item in plan.planning_summary.critic_summary)
    else:
        lines.append("- no critic findings")
    lines.append("- unresolved blocking gaps:")
    if plan.planning_summary.unresolved_gaps:
        lines.extend(f"  - {item}" for item in plan.planning_summary.unresolved_gaps)
    else:
        lines.append("  - none")
    lines.append("- unresolved non-blocking gaps:")
    if plan.planning_summary.non_blocking_gaps:
        lines.extend(f"  - {item}" for item in plan.planning_summary.non_blocking_gaps)
    else:
        lines.append("  - none")

    lines.extend(["", "## Open Questions"])
    if plan.planning_summary.open_questions:
        lines.extend(f"- {item}" for item in plan.planning_summary.open_questions)
    else:
        lines.append("- none")

    lines.extend(["", "## Missing Information"])
    missing_information = sorted(
        {
            item
            for issue in plan.issues
            for item in issue.missing_information
            if item.strip()
        }
    )
    if missing_information:
        lines.extend(f"- {item}" for item in missing_information)
    else:
        lines.append("- none")

    lines.extend(["", "## Human-only Tasks"])
    human_only = [
        issue
        for issue in plan.issues
        if issue.kind in {"task", "review"} and not issue.agent_executable
    ]
    if human_only:
        for issue in human_only:
            lines.append(
                f"- {issue.temp_id} {issue.title} [{issue.state_name}] reason={issue.human_reason or 'none'}"
            )
    else:
        lines.append("- none")

    lines.extend(["", "## Symphony-ready leaf issues"])
    if plan.symphony.eligible_leaf_issue_ids:
        lines.extend(f"- {item}" for item in plan.symphony.eligible_leaf_issue_ids)
    else:
        lines.append("- none")

    lines.extend(["", "## Traceability"])
    if traceability_matrix is None:
        lines.append("- traceability matrix not available")
    else:
        lines.append(
            f"- uncovered requirements: {len(traceability_matrix.uncovered_requirement_ids)}"
        )
        lines.append(f"- orphan issues: {len(traceability_matrix.orphan_issue_ids)}")
        if traceability_matrix.uncovered_requirement_ids:
            lines.extend(
                f"  - uncovered: {item}"
                for item in traceability_matrix.uncovered_requirement_ids[:10]
            )
        if traceability_matrix.orphan_issue_ids:
            lines.extend(
                f"  - orphan issue: {item}"
                for item in traceability_matrix.orphan_issue_ids[:10]
            )

    lines.extend(["", "## Validation"])
    if report.errors:
        lines.append("### Errors")
        lines.extend(f"- {item.code}: {item.message}" for item in report.errors)
    else:
        lines.append("- no blocking errors")
    if report.warnings:
        lines.extend(["", "### Warnings"])
        lines.extend(f"- {item.code}: {item.message}" for item in report.warnings)
    return "\n".join(lines) + "\n"


def _format_leaf_issue(issue: ProjectPlanIssue, *, indent: str) -> str:
    dependency_text = ", ".join(issue.dependencies) if issue.dependencies else "none"
    label_text = ", ".join(issue.labels) if issue.labels else "none"
    execution = "agent" if issue.agent_executable else "human"
    return (
        f"{indent}{issue.temp_id} {issue.title} "
        f"[state={issue.state_name}; priority={issue.priority}; exec={execution}; "
        f"labels={label_text}; depends_on={dependency_text}]"
    )
