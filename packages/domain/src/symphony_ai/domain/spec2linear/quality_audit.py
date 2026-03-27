from __future__ import annotations

from collections import Counter
import re

from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.critic_repair import CriticRepairResultV1
from symphony_ai.contracts.spec2linear.issue_review_summary import IssueReviewSummaryV1
from symphony_ai.contracts.spec2linear.planning_context import PlanningContextV1
from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanV1
from symphony_ai.contracts.spec2linear.quality_scorecard import (
    AuditFindingV1,
    PostRepairAuditV1,
    PromotionRecommendation,
    QualityScorecardV1,
)
from symphony_ai.contracts.spec2linear.traceability import TraceabilityMatrixV1
from symphony_ai.domain.spec2linear.service_profile import (
    classify_service_archetype,
    explain_service_complexity,
    has_explicit_ci_cd_requirement,
    has_explicit_migration_requirement,
    target_leaf_issue_band,
)
from symphony_ai.domain.spec2linear.validator import ValidationReport, find_agent_tasks_missing_repo_paths


def build_quality_scorecard(
    plan: ProjectPlanV1,
    *,
    planning_context: PlanningContextV1,
    traceability_matrix: TraceabilityMatrixV1 | None = None,
) -> QualityScorecardV1:
    leaf_issues = [item for item in plan.issues if item.kind in {"task", "review"}]
    titles = Counter(item.title.strip().lower() for item in leaf_issues)
    duplicate_task_count = sum(count - 1 for count in titles.values() if count > 1)
    agent_task_count = sum(1 for item in leaf_issues if item.agent_executable)
    human_task_count = sum(1 for item in leaf_issues if not item.agent_executable)
    missing_repo_paths_count = len(find_agent_tasks_missing_repo_paths(plan))
    blocking_gaps_count = _count_unmodeled_blocking_gaps(
        plan,
        planning_context=planning_context,
    )
    warnings: list[str] = []

    granularity_ok = True
    archetype = classify_service_archetype(
        title=plan.project.title,
        summary=plan.project.summary,
        planning_context=planning_context,
    )
    complexity_basis = explain_service_complexity(planning_context)
    min_leaf_tasks, max_leaf_tasks = target_leaf_issue_band(archetype=archetype)
    if len(leaf_issues) > max_leaf_tasks:
        granularity_ok = False
        warnings.append("over_decomposed_plan")
    elif len(leaf_issues) < min_leaf_tasks:
        warnings.append("under_decomposed_plan")

    coverage_ok = _coverage_is_sufficient(
        plan,
        planning_context=planning_context,
        traceability_matrix=traceability_matrix,
    )
    overall_score = 100
    overall_score -= duplicate_task_count * 10
    overall_score -= missing_repo_paths_count * 2
    overall_score -= blocking_gaps_count * 5
    if not coverage_ok:
        overall_score -= 20
    if not granularity_ok:
        overall_score -= 10
    overall_score = max(0, overall_score)
    promotion_recommendation = _scorecard_recommendation(
        coverage_ok=coverage_ok,
        granularity_ok=granularity_ok,
        duplicate_task_count=duplicate_task_count,
        missing_repo_paths_count=missing_repo_paths_count,
        blocking_gaps_count=blocking_gaps_count,
        overall_score=overall_score,
    )

    return QualityScorecardV1(
        service_archetype=archetype,
        complexity_basis=complexity_basis,
        coverage_ok=coverage_ok,
        granularity_ok=granularity_ok,
        duplicate_task_count=duplicate_task_count,
        agent_task_count=agent_task_count,
        human_task_count=human_task_count,
        missing_repo_paths_count=missing_repo_paths_count,
        blocking_gaps_count=blocking_gaps_count,
        overall_score=overall_score,
        promotion_recommendation=promotion_recommendation,
        autonomy_confidence=_autonomy_confidence(
            promotion_recommendation=promotion_recommendation,
            overall_score=overall_score,
            warnings=warnings,
        ),
        escalation_code=_scorecard_escalation_code(
            coverage_ok=coverage_ok,
            granularity_ok=granularity_ok,
            missing_repo_paths_count=missing_repo_paths_count,
            blocking_gaps_count=blocking_gaps_count,
            promotion_recommendation=promotion_recommendation,
        ),
        warnings=warnings,
    )


def post_repair_audit(
    plan: ProjectPlanV1,
    *,
    validation_report: ValidationReport,
    quality_scorecard: QualityScorecardV1,
    planning_context: PlanningContextV1,
    eligibility_assessments: list[EligibilityAssessmentV1],
    issue_review_summaries: list[IssueReviewSummaryV1],
    critic_result: CriticRepairResultV1,
    traceability_matrix: TraceabilityMatrixV1 | None = None,
) -> PostRepairAuditV1:
    coverage_findings = _build_coverage_findings(
        plan=plan,
        planning_context=planning_context,
        quality_scorecard=quality_scorecard,
        traceability_matrix=traceability_matrix,
    )
    granularity_findings = _build_granularity_findings(
        quality_scorecard=quality_scorecard,
    )
    dependency_findings = _build_dependency_findings(plan)
    readiness_findings = _build_readiness_findings(
        plan=plan,
        planning_context=planning_context,
        quality_scorecard=quality_scorecard,
        eligibility_assessments=eligibility_assessments,
        issue_review_summaries=issue_review_summaries,
    )
    advisory_findings = [
        f"[{item.severity}] {item.target_type}:{item.target_id} - {item.message}"
        for item in (
            coverage_findings
            + granularity_findings
            + dependency_findings
            + readiness_findings
        )
    ]
    promotion_recommendation = _final_recommendation(
        validation_report=validation_report,
        quality_scorecard=quality_scorecard,
        coverage_findings=coverage_findings,
        granularity_findings=granularity_findings,
        dependency_findings=dependency_findings,
        readiness_findings=readiness_findings,
    )
    return PostRepairAuditV1(
        is_valid=validation_report.is_valid,
        validation_report=validation_report.to_payload(),
        quality_scorecard=quality_scorecard,
        critic_advisory_verdict=critic_result.verdict,
        promotion_recommendation=promotion_recommendation,
        autonomy_confidence=quality_scorecard.autonomy_confidence,
        escalation_code=(
            "external_system_invalid"
            if not validation_report.is_valid
            else quality_scorecard.escalation_code
        ),
        advisory_findings=advisory_findings,
        coverage_findings=coverage_findings,
        granularity_findings=granularity_findings,
        dependency_findings=dependency_findings,
        readiness_findings=readiness_findings,
    )


def _scorecard_recommendation(
    *,
    coverage_ok: bool,
    granularity_ok: bool,
    duplicate_task_count: int,
    missing_repo_paths_count: int,
    blocking_gaps_count: int,
    overall_score: int,
) -> PromotionRecommendation:
    if (
        not coverage_ok
        or blocking_gaps_count > 0
        or missing_repo_paths_count > 0
        or overall_score < 60
    ):
        return "blocked"
    if not granularity_ok or duplicate_task_count > 0 or overall_score < 80:
        return "needs_review"
    return "ready_for_live"


def _autonomy_confidence(
    *,
    promotion_recommendation: PromotionRecommendation,
    overall_score: int,
    warnings: list[str],
) -> str:
    if promotion_recommendation == "ready_for_live" and overall_score >= 90 and not warnings:
        return "high"
    if promotion_recommendation == "blocked" or overall_score < 70:
        return "low"
    return "medium"


def _scorecard_escalation_code(
    *,
    coverage_ok: bool,
    granularity_ok: bool,
    missing_repo_paths_count: int,
    blocking_gaps_count: int,
    promotion_recommendation: PromotionRecommendation,
) -> str | None:
    if not coverage_ok:
        return "coverage_blocker"
    if missing_repo_paths_count > 0:
        return "needs_human_review"
    if blocking_gaps_count > 0:
        return "needs_human_review"
    if not granularity_ok and promotion_recommendation != "ready_for_live":
        return "granularity_repair_exhausted"
    return None


def _build_coverage_findings(
    *,
    plan: ProjectPlanV1,
    planning_context: PlanningContextV1,
    quality_scorecard: QualityScorecardV1,
    traceability_matrix: TraceabilityMatrixV1 | None = None,
) -> list[AuditFindingV1]:
    findings: list[AuditFindingV1] = []
    required_concerns = _required_coverage_concerns(
        plan,
        planning_context=planning_context,
    )
    missing_concerns = [
        concern
        for concern, required in required_concerns.items()
        if required
        and not bool(
            plan.planning_summary.coverage_summary.model_dump(mode="python").get(concern)
        )
    ]
    if missing_concerns:
        findings.append(
            AuditFindingV1(
                code="coverage_summary_incomplete",
                severity="error",
                target_type="project",
                target_id="project",
                message=(
                    "Planning summary still reports missing required coverage areas: "
                    + ", ".join(sorted(missing_concerns))
                    + "."
                ),
            )
        )
    uncovered_requirement_ids = _relevant_uncovered_requirement_ids(
        plan,
        traceability_matrix=traceability_matrix,
    )
    if uncovered_requirement_ids:
        findings.append(
            AuditFindingV1(
                code="uncovered_requirements",
                severity="error",
                target_type="project",
                target_id="project",
                message=(
                    "Traceability still has uncovered requirements: "
                    + ", ".join(uncovered_requirement_ids[:10])
                    + "."
                ),
            )
        )
    if traceability_matrix is not None and traceability_matrix.orphan_issue_ids:
        findings.append(
            AuditFindingV1(
                code="orphan_tasks_present",
                severity="warning",
                target_type="project",
                target_id="project",
                message=(
                    "Some leaf tasks are not linked to any source requirement: "
                    + ", ".join(traceability_matrix.orphan_issue_ids[:10])
                    + "."
                ),
            )
        )
    return _dedupe_findings(findings)


def _build_granularity_findings(
    *,
    quality_scorecard: QualityScorecardV1,
) -> list[AuditFindingV1]:
    findings: list[AuditFindingV1] = []
    if not quality_scorecard.granularity_ok:
        findings.append(
            AuditFindingV1(
                code="over_decomposed_plan",
                severity="warning",
                target_type="project",
                target_id="project",
                message="Plan appears over-decomposed for the current service shape.",
            )
        )
    if quality_scorecard.duplicate_task_count > 0:
        findings.append(
            AuditFindingV1(
                code="duplicate_tasks_present",
                severity="warning",
                target_type="project",
                target_id="project",
                message=(
                    "Duplicate or near-duplicate leaf tasks are still present in the"
                    " backlog."
                ),
            )
        )
    return _dedupe_findings(findings)


def _build_dependency_findings(
    plan: ProjectPlanV1,
) -> list[AuditFindingV1]:
    findings: list[AuditFindingV1] = []
    issues_by_id = {
        item.temp_id: item
        for item in plan.issues
        if item.kind in {"task", "review"}
    }
    for issue in issues_by_id.values():
        dependency_ids = set(issue.dependencies)
        if _requires_resume_policy_dependency(issue):
            policy_targets = {
                candidate.temp_id
                for candidate in issues_by_id.values()
                if candidate.temp_id != issue.temp_id
                and _is_resume_policy_issue(candidate)
            }
            if policy_targets and not (dependency_ids & policy_targets):
                findings.append(
                    AuditFindingV1(
                        code="resume_policy_dependency_missing",
                        severity="warning",
                        target_type="issue",
                        target_id=issue.temp_id,
                        message=(
                            f"{issue.temp_id} uses resume semantics but does not depend on"
                            " the review task that fixes overwrite/resume policy."
                        ),
                    )
                )
        if _is_documentation_issue(issue):
            missing_concepts = _missing_documentation_dependencies(
                issue,
                issues_by_id=issues_by_id,
            )
            if missing_concepts:
                findings.append(
                    AuditFindingV1(
                        code="documentation_dependencies_incomplete",
                        severity="warning",
                        target_type="issue",
                        target_id=issue.temp_id,
                        message=(
                            f"{issue.temp_id} documents concepts without depending on their"
                            " implementation tasks: "
                            + ", ".join(sorted(missing_concepts))
                            + "."
                        ),
                    )
                )
    return _dedupe_findings(findings)


def _build_readiness_findings(
    *,
    plan: ProjectPlanV1,
    planning_context: PlanningContextV1,
    quality_scorecard: QualityScorecardV1,
    eligibility_assessments: list[EligibilityAssessmentV1],
    issue_review_summaries: list[IssueReviewSummaryV1],
) -> list[AuditFindingV1]:
    findings: list[AuditFindingV1] = []
    if quality_scorecard.blocking_gaps_count > 0:
        findings.append(
            AuditFindingV1(
                code="blocking_gaps_present",
                severity="error",
                target_type="project",
                target_id="project",
                message="Planning context still contains blocking gaps for agent execution.",
            )
        )
    missing_repo_paths = find_agent_tasks_missing_repo_paths(plan)
    if missing_repo_paths:
        findings.append(
            AuditFindingV1(
                code="missing_repo_paths",
                severity="error",
                target_type="project",
                target_id="project",
                message="Agent-executable tasks still miss explicit repo_paths.",
            )
        )
    eligibility_by_id = {
        item.task_temp_id: item for item in eligibility_assessments
    }
    for issue in plan.issues:
        if issue.kind not in {"task", "review"}:
            continue
        eligibility = eligibility_by_id.get(issue.temp_id)
        if eligibility is None or not issue.agent_executable:
            continue
        if (
            not issue.symphony_ready
            or eligibility.execution_mode != "agent"
            or eligibility.eligibility_status != "eligible"
        ):
            findings.append(
                AuditFindingV1(
                    code="agent_issue_not_ready_in_final_state",
                    severity="error",
                    target_type="issue",
                    target_id=issue.temp_id,
                    message=(
                        f"{issue.temp_id} is still marked as agent-executable in the final"
                        " plan but the final eligibility state is not ready for agent"
                        " execution."
                    ),
                )
            )
    duplicated_risk_count = _duplicated_project_risk_count(
        issue_review_summaries,
        planning_context=planning_context,
    )
    if duplicated_risk_count > 0:
        findings.append(
            AuditFindingV1(
                code="project_risks_too_broad",
                severity="info",
                target_type="project",
                target_id="project",
                message=(
                    "Issue review summaries still repeat broad project risks across"
                    " unrelated local tasks."
                ),
            )
        )
    return _dedupe_findings(findings)
def _dedupe_findings(findings: list[AuditFindingV1]) -> list[AuditFindingV1]:
    ordered: list[AuditFindingV1] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for item in findings:
        key = (
            item.code,
            item.severity,
            item.target_type,
            item.target_id,
            item.message,
        )
        if key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    return ordered


def _final_recommendation(
    *,
    validation_report: ValidationReport,
    quality_scorecard: QualityScorecardV1,
    coverage_findings: list[AuditFindingV1],
    granularity_findings: list[AuditFindingV1],
    dependency_findings: list[AuditFindingV1],
    readiness_findings: list[AuditFindingV1],
) -> PromotionRecommendation:
    if not validation_report.is_valid:
        return "blocked"
    blocking_findings = [
        *coverage_findings,
        *dependency_findings,
        *readiness_findings,
    ]
    if any(item.severity == "error" for item in blocking_findings):
        return "blocked"
    if (
        quality_scorecard.promotion_recommendation == "blocked"
        or any(item.severity == "warning" for item in granularity_findings)
    ):
        return "needs_review"
    if any(item.severity == "warning" for item in blocking_findings):
        return "needs_review"
    return quality_scorecard.promotion_recommendation


def _coverage_is_sufficient(
    plan: ProjectPlanV1,
    *,
    planning_context: PlanningContextV1,
    traceability_matrix: TraceabilityMatrixV1 | None = None,
) -> bool:
    coverage_summary = plan.planning_summary.coverage_summary.model_dump(mode="python")
    required_concerns = _required_coverage_concerns(
        plan,
        planning_context=planning_context,
    )
    concerns_ok = all(
        coverage_summary.get(concern, False)
        for concern, required in required_concerns.items()
        if required
    )
    traceability_ok = not _relevant_uncovered_requirement_ids(
        plan,
        traceability_matrix=traceability_matrix,
    )
    return concerns_ok and traceability_ok


def _required_coverage_concerns(
    plan: ProjectPlanV1,
    *,
    planning_context: PlanningContextV1,
) -> dict[str, bool]:
    coverage_summary = plan.planning_summary.coverage_summary.model_dump(mode="python")
    required = {concern: True for concern in coverage_summary}
    archetype = classify_service_archetype(
        title=plan.project.title,
        summary=plan.project.summary,
        planning_context=planning_context,
    )
    if archetype == "cli_internal_utility":
        required["migrations"] = has_explicit_migration_requirement(planning_context)
        required["ci_cd"] = has_explicit_ci_cd_requirement(planning_context)
    elif archetype == "worker":
        required["api"] = False
    elif archetype == "integration_heavy":
        required["docs"] = True
    return required


def _relevant_uncovered_requirement_ids(
    plan: ProjectPlanV1,
    *,
    traceability_matrix: TraceabilityMatrixV1 | None,
) -> list[str]:
    if traceability_matrix is None:
        return []
    relevant_ids: list[str] = []
    for link in traceability_matrix.links:
        if link.coverage_status != "uncovered":
            continue
        if not _traceability_requirement_needs_task_coverage(link.category, link.text):
            continue
        if _project_metadata_covers_requirement(plan, link.text):
            continue
        relevant_ids.append(link.requirement_id)
    return relevant_ids


def _traceability_requirement_needs_task_coverage(
    category: str,
    text: str,
) -> bool:
    lowered = text.lower()
    if category in {"purpose", "other", "out_of_scope", "constraint"}:
        return False
    negative_markers = (
        "не входит",
        "не входят",
        "не требуется",
        "не требу",
        "не нужно",
        "не нужна",
        "не нужен",
        "не отвечает",
        "не должен",
        "достаточно",
        "вне объема",
        "out of scope",
        "non-goal",
        "not required",
        "does not require",
    )
    if any(marker in lowered for marker in negative_markers):
        return False
    response_detail_markers = (
        "успешный ответ",
        "ответ 200",
        "ответ 201",
        "ошибки:",
        "bad request",
        "unauthorized",
        "not found",
        "internal server error",
    )
    if any(marker in lowered for marker in response_detail_markers):
        return False
    if category == "purpose" and any(
        marker in lowered
        for marker in (
            "простым",
            "понятным",
            "быстро реализуемым",
            "небольшим",
        )
    ):
        return False
    return True


def _project_metadata_covers_requirement(
    plan: ProjectPlanV1,
    requirement_text: str,
) -> bool:
    candidate_terms = _meaningful_terms(
        " ".join(
            part
            for part in (
                plan.project.title,
                plan.project.summary,
                plan.project.description_md,
            )
            if part
        )
    )
    if not candidate_terms:
        return False
    requirement_terms = _meaningful_terms(requirement_text)
    return len(candidate_terms & requirement_terms) >= 2


def _count_unmodeled_blocking_gaps(
    plan: ProjectPlanV1,
    *,
    planning_context: PlanningContextV1,
) -> int:
    review_issues = [item for item in plan.issues if item.kind == "review"]
    return sum(
        1
        for gap in planning_context.blocking_gaps
        if gap.blocks_agent_execution and not _gap_is_modeled_by_review_issue(gap, review_issues)
    )


def _gap_is_modeled_by_review_issue(gap, review_issues) -> bool:
    gap_terms = _meaningful_terms(f"{gap.area} {gap.description}")
    gap_keywords = _gap_keywords(gap.area, gap.description)
    if not gap_terms:
        return False
    for issue in review_issues:
        issue_text = " ".join(
            part
            for part in (
                issue.title,
                issue.summary or "",
                issue.goal or "",
                issue.deliverable or "",
            )
            if part
        )
        issue_terms = _meaningful_terms(issue_text)
        if len(gap_terms & issue_terms) >= 1 or any(
            keyword in issue_text.lower() for keyword in gap_keywords
        ):
            return True
    return False


def _gap_keywords(area: str, description: str) -> set[str]:
    text = f"{area} {description}".lower()
    keywords = _meaningful_terms(text)
    if any(token in text for token in ("cost", "pricing", "стоим", "тариф", "формул")):
        keywords.update({"cost", "pricing", "стоим", "стоимости", "тариф", "формул"})
    if any(token in text for token in ("overwrite", "resume", "перезап")):
        keywords.update({"overwrite", "resume", "перезап"})
    if any(token in text for token in ("toolchain", "конверт", "markdown", "pdf", "docx")):
        keywords.update({"toolchain", "конверт", "markdown", "pdf", "docx"})
    if any(
        token in text
        for token in ("mistral", "ocr", "endpoint", "auth", "batch", "poll", "download")
    ):
        keywords.update(
            {
                "mistral",
                "ocr",
                "contract",
                "endpoint",
                "auth",
                "batch",
                "poll",
                "download",
                "routing",
            }
        )
    return keywords


def _is_documentation_issue(issue) -> bool:
    labels = {label.lower() for label in issue.labels}
    if "type/docs" in labels or "area/docs" in labels:
        return True
    text = " ".join(part for part in (issue.title, issue.summary or "") if part).lower()
    return any(
        token in text
        for token in (
            "documentation",
            "setup/usage",
            "usage guide",
            "setup guide",
            "operator guide",
            "readme",
            "manual",
            "документац",
            "инструкц",
            "руководств",
            "использован",
        )
    )


def _is_resume_policy_issue(issue) -> bool:
    if issue.kind != "review":
        return False
    text = " ".join(
        part
        for part in (
            issue.title,
            issue.summary or "",
            issue.goal or "",
            issue.deliverable or "",
        )
        if part
    ).lower()
    return (
        "overwrite" in text
        or "resume policy" in text
        or "перезап" in text
        or ("resume" in text and "policy" in text)
    )


def _requires_resume_policy_dependency(issue) -> bool:
    if issue.kind != "task" or _is_documentation_issue(issue):
        return False
    if not issue.agent_executable and issue.state_name == "Backlog":
        return False
    labels = {label.lower() for label in issue.labels}
    if "type/review" in labels or "area/data" in labels:
        return False
    text = " ".join(
        part for part in (issue.title, issue.summary or "", issue.goal or "") if part
    ).lower()
    if "resume" not in text:
        return False
    strong_runtime_tokens = (
        "execution flow",
        "cli flow",
        "planner",
        "writer",
        "artifacts",
        "report",
        "execution",
        "интегрировать",
        "flow",
    )
    return any(token in text for token in strong_runtime_tokens)


def _missing_documentation_dependencies(issue, *, issues_by_id) -> set[str]:
    dependency_ids = set(issue.dependencies)
    text = " ".join(part for part in (issue.title, issue.summary or "") if part).lower()
    concept_tokens = {
        "resume": ("resume",),
        "dry-run": ("dry-run",),
        "report": ("report", "artifact"),
        "logging": ("log", "logger"),
    }
    missing: set[str] = set()
    for concept, tokens in concept_tokens.items():
        if not any(token in text for token in tokens):
            continue
        matching_tasks = {
            candidate.temp_id
            for candidate in issues_by_id.values()
            if candidate.temp_id != issue.temp_id
            and not _is_documentation_issue(candidate)
            and any(
                token in " ".join(
                    part
                    for part in (
                        candidate.title,
                        candidate.summary or "",
                        candidate.goal or "",
                    )
                    if part
                ).lower()
                for token in tokens
            )
        }
        if matching_tasks and not (dependency_ids & matching_tasks):
            missing.add(concept)
    return missing


def _duplicated_project_risk_count(
    issue_review_summaries: list[IssueReviewSummaryV1],
    *,
    planning_context: PlanningContextV1,
) -> int:
    if not planning_context.global_blockers and not planning_context.decision_signals:
        return 0
    repeated = 0
    for item in issue_review_summaries:
        if len(item.project_risks) < 2:
            continue
        item_terms = _meaningful_terms(
            " ".join(
                part for part in (item.title, item.deliverable) if part
            )
        )
        risk_terms = _meaningful_terms(" ".join(item.project_risks))
        if risk_terms and not (item_terms & risk_terms):
            repeated += 1
    return repeated


def _meaningful_terms(value: str) -> set[str]:
    stopwords = {
        "and",
        "the",
        "for",
        "with",
        "task",
        "review",
        "local",
        "build",
        "flow",
        "mode",
        "work",
        "runtime",
        "policy",
        "package",
        "для",
        "как",
        "что",
        "при",
        "это",
        "work",
        "package",
        "задач",
        "задача",
        "policy",
        "flow",
        "local",
    }
    return {
        token
        for token in re.findall(r"[a-zа-я0-9._-]+", value.lower())
        if len(token) > 2 and token not in stopwords
    }
