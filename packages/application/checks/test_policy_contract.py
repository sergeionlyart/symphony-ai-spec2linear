from __future__ import annotations

from pathlib import Path

from symphony_ai.contracts.spec2linear.critic_repair import (
    CriticRepairResultV1,
    ExtendedCoverageSummary,
)
from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.issue_draft import IssueDescriptionDraftV1
from symphony_ai.contracts.spec2linear.planning_context import (
    PlanningContextBlockingGap,
    PlanningContextV1,
)
from symphony_ai.contracts.spec2linear.plan_graph import (
    CoverageSummary,
    Epic,
    Milestone,
    PlanGraphProject,
    PlanGraphV1,
    Task,
)
from symphony_ai.contracts.spec2linear.project_plan import (
    ProjectPlanIssue,
    ProjectPlanPlanningSummary,
    ProjectPlanProject,
    ProjectPlanSymphony,
    ProjectPlanV1,
)
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1
from symphony_ai.contracts.spec2linear.traceability import (
    TraceabilityMatrixV1,
    TraceabilityRequirementLinkV1,
)
from symphony_ai.domain.spec2linear.eligibility import resolve_eligibility_assessments
from symphony_ai.domain.spec2linear.issue_review_summary import build_issue_review_summaries
from symphony_ai.domain.spec2linear.plan_consolidation import consolidate_plan_graph
from symphony_ai.domain.spec2linear.normalizer import normalize_project_plan
from symphony_ai.domain.spec2linear.planning_context import build_planning_context
from symphony_ai.domain.spec2linear.quality_audit import (
    build_quality_scorecard,
    post_repair_audit,
)
from symphony_ai.domain.spec2linear.spec_parser import parse_spec
from symphony_ai.domain.spec2linear.validator import validate_project_plan


def test_normalizer_uses_runtime_policy_for_team_and_states() -> None:
    requirements = _requirements()
    plan_graph = PlanGraphV1(
        project=PlanGraphProject(
            title="Short Link Service",
            summary="Create short links",
            description_md="## Purpose\nBuild service\n\n## Scope In\nAPI\n\n## Scope Out\nUI\n\n## Key Interfaces\nHTTP\n\n## Delivery Notes\nNotes",
            priority=2,
            status_name="LLM Planned",
            tags=["Platform Core"],
            team_key="LLM",
            active_states=["Wrong"],
            handoff_state="Wrong Handoff",
        ),
        milestones=[
            Milestone(
                temp_id="MS1",
                name="Foundation",
                goal="Start",
                description_md="Desc",
                order=1,
            )
        ],
        epics=[
            Epic(
                temp_id="EPIC1",
                milestone_ref="MS1",
                title="Core API",
                summary="Build API",
                goal="Ship API",
                order=1,
            )
        ],
        tasks=[
            Task(
                temp_id="TASK1",
                kind="task",
                parent_temp_id="EPIC1",
                milestone_ref="MS1",
                title="Implement endpoint",
                summary="Add POST",
                goal="Serve redirects",
                deliverable="FastAPI endpoint",
                acceptance_criteria=["redirect works"],
                validation_steps=["pytest"],
                done_when="tests pass",
                priority=1,
                state_name="Backlog",
                labels=["Area/API Layer", "bad label", "type/task"],
                agent_executable=True,
                scope_in=["Implement redirect endpoint"],
                scope_out=["UI work"],
                repo_paths_hint=["apps/api.py"],
                risk_flags=["Security Review"],
                order=1,
            ),
            Task(
                temp_id="TASK2",
                kind="review",
                parent_temp_id="EPIC1",
                milestone_ref="MS1",
                title="Security review",
                summary="Manual review",
                goal="Validate security",
                deliverable="Review notes",
                acceptance_criteria=["notes attached"],
                validation_steps=["manual review"],
                done_when="review finished",
                priority=1,
                state_name="Todo",
                labels=["exec/human"],
                agent_executable=False,
                human_reason="Needs architectural sign-off",
                repo_paths_hint=["apps/api.py"],
                order=2,
            ),
        ],
        planning_assumptions=[],
        open_questions=[],
        coverage_summary=CoverageSummary(
            api=True,
            data_model=True,
            migrations=False,
            testing=True,
            observability=True,
            security=True,
            ci_cd=False,
            docs=True,
        ),
    )
    issue_drafts = [
        IssueDescriptionDraftV1(
            task_temp_id="TASK1",
            title="Implement endpoint",
            agent_executable=True,
            state_name="Backlog",
            labels=["Area/API Layer", "bad label"],
            symphony_ready=True,
            missing_information=[],
            description_md=_task_body(),
        ),
        IssueDescriptionDraftV1(
            task_temp_id="TASK2",
            title="Security review",
            agent_executable=False,
            state_name="Todo",
            labels=["exec/human"],
            symphony_ready=False,
            missing_information=[],
            description_md=_task_body(),
        ),
    ]
    critic_result = CriticRepairResultV1(
        verdict="pass",
        quality_score=95,
        coverage_report=ExtendedCoverageSummary(
            api=True,
            data_model=True,
            migrations=False,
            testing=True,
            observability=True,
            security=True,
            ci_cd=False,
            docs=True,
            deployment=False,
            symphony_compatibility=True,
        ),
    )

    plan = normalize_project_plan(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=requirements,
        plan_graph=plan_graph,
        issue_drafts=issue_drafts,
        eligibility_assessments=_eligibility(plan_graph),
        critic_result=critic_result,
        team_key="CORE",
        project_status_name="Planned",
        active_states=["Todo", "In Progress"],
        handoff_state="Human Review",
    )

    task_issue = next(issue for issue in plan.issues if issue.temp_id == "TASK1")
    review_issue = next(issue for issue in plan.issues if issue.temp_id == "TASK2")

    assert plan.project.team_key == "CORE"
    assert plan.project.status_name == "Planned"
    assert plan.symphony.active_states == ["Todo", "In Progress"]
    coverage_summary = plan.planning_summary.coverage_summary.model_dump(mode="python")
    for heading in [
        "## Purpose",
        "## Scope In",
        "## Scope Out",
        "## Key Interfaces",
        "## Delivery Notes",
    ]:
        assert heading in plan.project.description_md
    assert task_issue.state_name == "Todo"
    assert "area/api-layer" in task_issue.labels
    assert "risk/security-review" in task_issue.labels
    assert review_issue.state_name == "Backlog"
    assert "deployment" not in coverage_summary
    assert "symphony_compatibility" not in coverage_summary


def test_normalizer_dedupes_entities_and_orders_leaf_tasks_by_dependencies() -> None:
    requirements = _requirements()
    plan_graph = PlanGraphV1(
        project=PlanGraphProject(
            title="Short Link Service",
            summary="Create short links",
            description_md="## Purpose\nBuild service\n\n## Scope In\nAPI\n\n## Scope Out\nUI\n\n## Key Interfaces\nHTTP\n\n## Delivery Notes\nNotes",
            priority=2,
            status_name="Planned",
            tags=["Platform Core"],
            team_key="CORE",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
        ),
        milestones=[
            Milestone(
                temp_id="MS1",
                name="Foundation",
                goal="Start",
                description_md="Desc",
                order=1,
            ),
            Milestone(
                temp_id="MS1",
                name="Duplicate Foundation",
                goal="Duplicate",
                description_md="Duplicate",
                order=99,
            ),
        ],
        epics=[
            Epic(
                temp_id="EPIC1",
                milestone_ref="MS1",
                title="Core API",
                summary="Build API",
                goal="Ship API",
                order=1,
            ),
            Epic(
                temp_id="EPIC1",
                milestone_ref="MS1",
                title="Duplicate Epic",
                summary="Duplicate",
                goal="Duplicate",
                order=99,
            ),
        ],
        tasks=[
            Task(
                temp_id="TASK3",
                kind="task",
                parent_temp_id="EPIC1",
                milestone_ref="MS1",
                title="Third task",
                summary="Third",
                goal="Third",
                deliverable="third",
                acceptance_criteria=["done"],
                validation_steps=["pytest"],
                done_when="done",
                priority=3,
                state_name="Backlog",
                labels=["area/backend", "area/backend", "type/task"],
                dependencies=["TASK2", "TASK2", "TASK1"],
                agent_executable=True,
                order=3,
            ),
            Task(
                temp_id="TASK2",
                kind="task",
                parent_temp_id="EPIC1",
                milestone_ref="MS1",
                title="Second task",
                summary="Second",
                goal="Second",
                deliverable="second",
                acceptance_criteria=["done"],
                validation_steps=["pytest"],
                done_when="done",
                priority=2,
                state_name="Backlog",
                labels=["area/backend", "type/task"],
                dependencies=["TASK1"],
                agent_executable=True,
                order=2,
            ),
            Task(
                temp_id="TASK1",
                kind="task",
                parent_temp_id="EPIC1",
                milestone_ref="MS1",
                title="First task",
                summary="First",
                goal="First",
                deliverable="first",
                acceptance_criteria=["done"],
                validation_steps=["pytest"],
                done_when="done",
                priority=1,
                state_name="Backlog",
                labels=["area/backend", "type/task"],
                dependencies=[],
                agent_executable=True,
                order=1,
            ),
            Task(
                temp_id="TASK2",
                kind="task",
                parent_temp_id="EPIC1",
                milestone_ref="MS1",
                title="Duplicate second task",
                summary="Duplicate",
                goal="Duplicate",
                deliverable="duplicate",
                acceptance_criteria=["duplicate"],
                validation_steps=["pytest"],
                done_when="done",
                priority=9,
                state_name="Backlog",
                labels=["area/backend", "type/task"],
                dependencies=[],
                agent_executable=True,
                order=99,
            ),
        ],
        planning_assumptions=[],
        open_questions=[],
        coverage_summary=CoverageSummary(
            api=True,
            data_model=True,
            migrations=False,
            testing=True,
            observability=True,
            security=True,
            ci_cd=False,
            docs=True,
        ),
    )
    issue_drafts = [
        IssueDescriptionDraftV1(
            task_temp_id=task.temp_id,
            title=task.title,
            agent_executable=task.agent_executable,
            state_name=task.state_name,
            labels=list(task.labels),
            symphony_ready=True,
            missing_information=[],
            description_md=_task_body(),
        )
        for task in plan_graph.tasks
    ]
    critic_result = CriticRepairResultV1(
        verdict="pass",
        quality_score=95,
        coverage_report=ExtendedCoverageSummary(
            api=True,
            data_model=True,
            migrations=False,
            testing=True,
            observability=True,
            security=True,
            ci_cd=False,
            docs=True,
            deployment=False,
            symphony_compatibility=True,
        ),
    )

    plan = normalize_project_plan(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=requirements,
        plan_graph=plan_graph,
        issue_drafts=issue_drafts,
        eligibility_assessments=_eligibility(plan_graph),
        critic_result=critic_result,
        team_key="CORE",
        project_status_name="Planned",
        active_states=["Todo", "In Progress"],
        handoff_state="Human Review",
    )

    leaf_issue_ids = [
        issue.temp_id for issue in plan.issues if issue.kind in {"task", "review"}
    ]
    task3 = next(issue for issue in plan.issues if issue.temp_id == "TASK3")

    assert [milestone.temp_id for milestone in plan.milestones] == ["MS1"]
    assert [issue.temp_id for issue in plan.issues if issue.kind == "epic"] == ["EPIC1"]
    assert leaf_issue_ids == ["TASK1", "TASK2", "TASK3"]
    assert task3.dependencies == ["TASK1", "TASK2"]
    assert task3.labels.count("area/backend") == 1


def test_validator_blocks_invalid_symphony_leaf_contract() -> None:
    plan = ProjectPlanV1(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_requirements(),
        project=ProjectPlanProject(
            title="Svc",
            summary="summary",
            description_md="## Purpose\nA\n\n## Scope In\nB\n\n## Scope Out\nC\n\n## Key Interfaces\nD\n\n## Delivery Notes\nE",
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK1",
                kind="task",
                title="Broken task",
                description_md=_task_body(),
                state_name="Todo",
                priority=1,
                labels=["type/task", "exec/agent", "area/platform"],
                order=1,
                deliverable="",
                acceptance_criteria=[],
                validation_steps=[],
                done_when="",
                agent_executable=True,
                symphony_ready=True,
                repo_paths=[],
            ),
            ProjectPlanIssue(
                temp_id="TASK2",
                kind="review",
                title="Human task",
                description_md=_task_body(),
                state_name="Todo",
                priority=1,
                labels=["type/review", "exec/human", "area/platform"],
                order=2,
                deliverable="notes",
                acceptance_criteria=["note"],
                validation_steps=["review"],
                done_when="done",
                agent_executable=False,
                symphony_ready=False,
                repo_paths=["docs/note.md"],
            ),
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
            ),
        ),
        symphony=ProjectPlanSymphony(
            project_slug="svc",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=["TASK1"],
        ),
    )

    report = validate_project_plan(plan, max_milestones=8, max_issues=80)
    error_codes = {finding.code for finding in report.errors}
    warning_codes = {finding.code for finding in report.warnings}

    assert report.is_valid is False
    assert "missing_deliverable" in error_codes
    assert "missing_acceptance_criteria" in error_codes
    assert "missing_validation_steps" in error_codes
    assert "missing_done_when" in error_codes
    assert "human_state_policy" in error_codes
    assert "missing_human_reason" in error_codes
    assert "missing_repo_paths" in warning_codes


def test_validator_treats_backlog_as_non_dispatch_state_in_legacy_active_states() -> None:
    plan = ProjectPlanV1(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_requirements(),
        project=ProjectPlanProject(
            title="Svc",
            summary="summary",
            description_md="## Purpose\nA\n\n## Scope In\nB\n\n## Scope Out\nC\n\n## Key Interfaces\nD\n\n## Delivery Notes\nE",
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK1",
                kind="review",
                title="Human review",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["type/review", "exec/human", "area/platform"],
                order=1,
                deliverable="notes",
                acceptance_criteria=["note"],
                validation_steps=["review"],
                done_when="done",
                agent_executable=False,
                symphony_ready=False,
                human_reason="Needs manual sign-off",
                repo_paths=["docs/review.md"],
            )
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
            ),
        ),
        symphony=ProjectPlanSymphony(
            project_slug="svc",
            active_states=["Backlog", "Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=[],
        ),
    )

    report = validate_project_plan(plan, max_milestones=8, max_issues=80)
    error_codes = {finding.code for finding in report.errors}

    assert "human_state_policy" not in error_codes


def test_validator_treats_critic_verdict_as_advisory_only() -> None:
    plan = ProjectPlanV1(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_requirements(),
        project=ProjectPlanProject(
            title="Svc",
            summary="summary",
            description_md="## Purpose\nA\n\n## Scope In\nB\n\n## Scope Out\nC\n\n## Key Interfaces\nD\n\n## Delivery Notes\nE",
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK1",
                kind="task",
                title="Ready task",
                description_md=_task_body(),
                state_name="Todo",
                priority=1,
                labels=["type/task", "exec/agent", "area/platform"],
                order=1,
                deliverable="artifact",
                acceptance_criteria=["works"],
                validation_steps=["pytest -q"],
                done_when="tests pass",
                agent_executable=True,
                symphony_ready=True,
                repo_paths=["src/app.py"],
            )
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=True,
                testing=True,
                observability=True,
                security=True,
                ci_cd=True,
                docs=True,
            ),
            critic_verdict="fail",
            unresolved_gaps=["historical advisory gap"],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="svc",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=["TASK1"],
        ),
    )

    report = validate_project_plan(plan, max_milestones=8, max_issues=80)

    assert report.is_valid is True
    assert {item.code for item in report.errors}.isdisjoint(
        {"critic_verdict_fail", "critic_unresolved_gaps"}
    )


def test_planning_context_ignores_non_contract_organization_defaults() -> None:
    context = build_planning_context(
        _requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "project_status_name": "Planned",
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )

    assert context.organization_defaults.team_key == "CORE"
    assert context.organization_defaults.label_groups == [
        "type/*",
        "exec/*",
        "area/*",
    ]


def test_planning_context_exposes_global_blockers_and_decision_signals() -> None:
    context = build_planning_context(
        SpecFactsV1.model_validate(
            {
                **_requirements().model_dump(mode="python"),
                "missing_information": [
                    {
                        "area": "runtime",
                        "description": "Fallback OCR provider is not selected.",
                        "impact": "high",
                        "blocks_agent_execution": True,
                    }
                ],
                "open_questions": [
                    {
                        "question_id": "Q1",
                        "area": "routing",
                        "question": "Which default pipeline should handle large PDFs?",
                        "impact": "high",
                    }
                ],
            }
        ),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )

    assert context.global_blockers[0].area == "runtime"
    assert any("routing:" in item.lower() for item in context.decision_signals)


def test_issue_review_summaries_keep_project_risks_separate_from_local_blockers() -> None:
    plan_graph = PlanGraphV1(
        project=PlanGraphProject(
            title="OCR CLI",
            summary="Normalize docs",
            description_md="desc",
            priority=1,
            status_name="Planned",
            team_key="CORE",
            active_states=["Todo"],
            handoff_state="Human Review",
        ),
        milestones=[
            Milestone(
                temp_id="MS1",
                name="Ship",
                goal="Ship",
                description_md="desc",
                order=1,
            )
        ],
        epics=[
            Epic(
                temp_id="EPIC1",
                milestone_ref="MS1",
                title="Core",
                summary="core",
                goal="goal",
                order=1,
            )
        ],
        tasks=[
            Task(
                temp_id="TASK1",
                kind="task",
                parent_temp_id="EPIC1",
                milestone_ref="MS1",
                title="Implement CLI command",
                summary="cmd",
                goal="run locally",
                deliverable="CLI command",
                acceptance_criteria=["works"],
                validation_steps=["pytest -q"],
                done_when="done",
                priority=1,
                state_name="Todo",
                labels=["type/task"],
                agent_executable=True,
                repo_paths_hint=["apps/cli.py"],
                order=1,
            )
        ],
        coverage_summary=CoverageSummary(
            api=False,
            data_model=False,
            migrations=False,
            testing=True,
            observability=False,
            security=False,
            ci_cd=True,
            docs=True,
        ),
    )
    eligibility = _eligibility(plan_graph)
    drafts = [
        IssueDescriptionDraftV1(
            task_temp_id="TASK1",
            title="Implement CLI command",
            agent_executable=True,
            state_name="Todo",
            labels=["type/task"],
            symphony_ready=True,
            missing_information=["exact exit code handling is unspecified"],
            description_md=_task_body(),
        )
    ]
    planning_context = PlanningContextV1.model_validate(
        {
            **_planning_context().model_dump(mode="python"),
            "global_blockers": [
                {
                    "area": "runtime",
                    "description": "OCR provider fallback policy is unresolved.",
                    "blocks_agent_execution": True,
                }
            ],
        }
    )

    summaries = build_issue_review_summaries(
        list(plan_graph.tasks),
        drafts,
        eligibility,
        planning_context=planning_context,
    )

    assert summaries[0].issue_local_blockers == [
        "exact exit code handling is unspecified"
    ]
    assert summaries[0].project_risks == []


def test_post_repair_audit_blocks_live_when_scorecard_is_semantically_weak() -> None:
    plan = ProjectPlanV1(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_requirements(),
        project=ProjectPlanProject(
            title="OCR CLI",
            summary="Normalize docs",
            description_md=(
                "## Purpose\nBuild CLI\n\n## Scope In\nCLI\n\n## Scope Out\n"
                "Cloud\n\n## Key Interfaces\nFilesystem\n\n## Delivery Notes\nNotes"
            ),
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK1",
                kind="task",
                title="Implement CLI",
                description_md=_task_body(),
                state_name="Todo",
                priority=1,
                labels=["type/task"],
                order=1,
                deliverable="cli",
                acceptance_criteria=["works"],
                validation_steps=["pytest -q"],
                done_when="done",
                agent_executable=True,
                symphony_ready=True,
                repo_paths=["apps/cli.py"],
            )
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=False,
                data_model=False,
                migrations=False,
                testing=True,
                observability=False,
                security=False,
                ci_cd=True,
                docs=True,
            ),
            critic_verdict="pass",
            unresolved_gaps=[],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="ocr-cli",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=["TASK1"],
        ),
    )
    planning_context = PlanningContextV1.model_validate(
        {
            **_planning_context().model_dump(mode="python"),
            "blocking_gaps": [
                {
                    "area": "runtime",
                    "description": "Fallback OCR provider is unresolved.",
                    "blocks_agent_execution": True,
                }
            ],
        }
    )
    scorecard = build_quality_scorecard(plan, planning_context=planning_context)
    audit = post_repair_audit(
        plan,
        validation_report=validate_project_plan(plan, max_milestones=8, max_issues=80),
        quality_scorecard=scorecard,
        planning_context=planning_context,
        eligibility_assessments=[
            EligibilityAssessmentV1(
                task_temp_id="TASK1",
                execution_mode="agent",
                eligibility_status="eligible",
                derived_state_name="Todo",
                symphony_ready=True,
                blocking_reasons=[],
                missing_inputs=[],
                policy_notes=[],
            )
        ],
        issue_review_summaries=[],
        critic_result=CriticRepairResultV1(
            verdict="pass",
            quality_score=70,
            coverage_report=ExtendedCoverageSummary(
                api=False,
                data_model=False,
                migrations=False,
                testing=True,
                observability=False,
                security=False,
                ci_cd=True,
                docs=True,
                deployment=False,
                symphony_compatibility=True,
            ),
        ),
    )

    assert scorecard.promotion_recommendation == "blocked"
    assert audit.promotion_recommendation == "blocked"
    assert any(item.code == "blocking_gaps_present" for item in audit.readiness_findings)


def test_quality_scorecard_uses_contextual_coverage_for_simple_local_cli() -> None:
    plan = ProjectPlanV1(
        run_id="run-cli",
        import_key="import-cli",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_cli_requirements(),
        project=ProjectPlanProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md=(
                "## Purpose\nBuild CLI\n\n## Scope In\nCLI\n\n## Scope Out\n"
                "Cloud\n\n## Key Interfaces\nFilesystem\n\n## Delivery Notes\nNotes"
            ),
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK-REVIEW",
                kind="review",
                title="Finalize overwrite policy",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["type/review"],
                order=1,
                deliverable="approved policy",
                acceptance_criteria=["approved"],
                validation_steps=["manual review"],
                done_when="approved",
                agent_executable=False,
                symphony_ready=False,
            )
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
            ),
            critic_verdict="pass",
            unresolved_gaps=[],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="local-markdown-normalizer-cli",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=[],
        ),
    )
    planning_context = build_planning_context(
        _cli_requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    scorecard = build_quality_scorecard(plan, planning_context=planning_context)

    assert scorecard.coverage_ok is True
    assert scorecard.blocking_gaps_count == 0


def test_quality_scorecard_ignores_generic_runtime_notes_in_ci_cd_bucket() -> None:
    plan = ProjectPlanV1(
        run_id="run-cli",
        import_key="import-cli",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_cli_requirements(),
        project=ProjectPlanProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md=(
                "## Purpose\nBuild CLI\n\n## Scope In\nCLI\n\n## Scope Out\n"
                "Cloud\n\n## Key Interfaces\nFilesystem\n\n## Delivery Notes\nNotes"
            ),
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK-REVIEW",
                kind="review",
                title="Finalize overwrite policy",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["type/review"],
                order=1,
                deliverable="approved policy",
                acceptance_criteria=["approved"],
                validation_steps=["manual review"],
                done_when="approved",
                agent_executable=False,
                symphony_ready=False,
            )
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
            ),
            critic_verdict="pass",
            unresolved_gaps=[],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="local-markdown-normalizer-cli",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=[],
        ),
    )
    base_context = build_planning_context(
        _cli_requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    planning_context = base_context.model_copy(
        update={
            "quality_summary": base_context.quality_summary.model_copy(
                update={
                    "ci_cd": [
                        "Локальный ручной CLI-запуск на одной рабочей машине.",
                        "Не требуется распределённая архитектура, очереди задач или сервисный режим.",
                    ],
                    "deployment": [
                        "Скрипт устанавливается и запускается локально вручную из CLI."
                    ],
                }
            ),
            "operational_guardrails": [
                "Локальный ручной CLI-запуск на одной рабочей машине.",
                "Не требуется распределённая архитектура, очереди задач или сервисный режим.",
            ],
        }
    )
    scorecard = build_quality_scorecard(plan, planning_context=planning_context)

    assert scorecard.coverage_ok is True
    assert scorecard.promotion_recommendation == "ready_for_live"


def test_quality_scorecard_ignores_non_blocking_traceability_noise() -> None:
    plan = ProjectPlanV1(
        run_id="run-cli",
        import_key="import-cli",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_cli_requirements(),
        project=ProjectPlanProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md="## Purpose\nBuild service",
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK-01",
                kind="task",
                title="Implement local normalization command",
                description_md=_task_body(),
                state_name="Todo",
                priority=1,
                labels=["type/task"],
                order=1,
                deliverable="CLI command",
                acceptance_criteria=["works"],
                validation_steps=["pytest -q"],
                done_when="done",
                agent_executable=True,
                symphony_ready=True,
                repo_paths=["apps/api.py"],
            )
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
            ),
            critic_verdict="pass",
            unresolved_gaps=[],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="short-link-service",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=["TASK-01"],
        ),
    )
    planning_context = build_planning_context(
        _requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    traceability_matrix = TraceabilityMatrixV1(
        links=[
            TraceabilityRequirementLinkV1(
                requirement_id="PURPOSE-001",
                category="purpose",
                text="Нужно разработать простой внутренний сервис коротких ссылок.",
                coverage_status="uncovered",
            ),
            TraceabilityRequirementLinkV1(
                requirement_id="OTHER-001",
                category="other",
                text="Отдельную HTML-документацию писать не нужно.",
                coverage_status="uncovered",
            ),
        ],
    )

    scorecard = build_quality_scorecard(
        plan,
        planning_context=planning_context,
        traceability_matrix=traceability_matrix,
    )

    assert scorecard.coverage_ok is True
    assert scorecard.promotion_recommendation == "ready_for_live"


def test_quality_scorecard_blocks_uncovered_api_traceability() -> None:
    plan = ProjectPlanV1(
        run_id="run-api",
        import_key="import-api",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_requirements(),
        project=ProjectPlanProject(
            title="Short Link Service",
            summary="Internal API for short links",
            description_md="## Purpose\nBuild service",
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK-01",
                kind="task",
                title="Implement create endpoint",
                description_md=_task_body(),
                state_name="Todo",
                priority=1,
                labels=["type/task"],
                order=1,
                deliverable="POST endpoint",
                acceptance_criteria=["works"],
                validation_steps=["pytest -q"],
                done_when="done",
                agent_executable=True,
                symphony_ready=True,
                repo_paths=["apps/api.py"],
            )
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=True,
                testing=True,
                observability=True,
                security=True,
                ci_cd=True,
                docs=True,
            ),
            critic_verdict="pass",
            unresolved_gaps=[],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="short-link-service",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=["TASK-01"],
        ),
    )
    planning_context = build_planning_context(
        _requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    traceability_matrix = TraceabilityMatrixV1(
        links=[
            TraceabilityRequirementLinkV1(
                requirement_id="API-001",
                category="api",
                text="Нужно реализовать GET /healthz и GET /readyz.",
                coverage_status="uncovered",
            )
        ],
        uncovered_requirement_ids=["API-001"],
    )

    scorecard = build_quality_scorecard(
        plan,
        planning_context=planning_context,
        traceability_matrix=traceability_matrix,
    )

    assert scorecard.coverage_ok is False
    assert scorecard.promotion_recommendation == "blocked"


def test_parse_spec_classifies_smoke_runtime_prelude_as_constraint() -> None:
    spec_path = (
        Path(__file__).resolve().parents[3]
        / "docs"
        / "plan+Linear"
        / "test_spec_internal_short_link_service_smoke.md"
    )

    parsed = parse_spec(spec_path.read_text(encoding="utf-8"))

    intro_section = parsed.preparse.sections[0]
    intro_requirements = [
        requirement
        for requirement in parsed.preparse.requirements
        if requirement.source_section_id == intro_section.section_id
    ]

    assert intro_section.category == "constraint"
    assert intro_requirements
    assert all(requirement.category == "constraint" for requirement in intro_requirements)


def test_post_repair_audit_ignores_stale_critic_readiness_findings() -> None:
    plan_graph = PlanGraphV1(
        project=PlanGraphProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md="desc",
            priority=1,
            status_name="Planned",
            team_key="CORE",
            active_states=["Todo"],
            handoff_state="Human Review",
        ),
        milestones=[
            Milestone(
                temp_id="MS1",
                name="Ship",
                goal="Ship",
                description_md="desc",
                order=1,
            )
        ],
        epics=[
            Epic(
                temp_id="EPIC1",
                milestone_ref="MS1",
                title="Core",
                summary="core",
                goal="goal",
                order=1,
            )
        ],
        tasks=[
            Task(
                temp_id="TASK1",
                kind="task",
                parent_temp_id="EPIC1",
                milestone_ref="MS1",
                title="Implement local CLI",
                summary="cli",
                goal="run locally",
                deliverable="CLI command",
                acceptance_criteria=["works"],
                validation_steps=["pytest -q"],
                done_when="done",
                priority=1,
                state_name="Backlog",
                labels=["type/task"],
                agent_executable=False,
                human_reason="Needs review",
                repo_paths_hint=["apps/cli.py"],
                order=1,
            )
        ],
        coverage_summary=CoverageSummary(
            api=True,
            data_model=True,
            migrations=False,
            testing=True,
            observability=True,
            security=True,
            ci_cd=False,
            docs=True,
        ),
    )
    planning_context = build_planning_context(
        _cli_requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    eligibility = resolve_eligibility_assessments(
        plan_graph,
        planning_context=planning_context,
    )
    drafts = [
        IssueDescriptionDraftV1(
            task_temp_id="TASK1",
            title="Implement local CLI",
            agent_executable=False,
            state_name="Backlog",
            labels=["type/task"],
            symphony_ready=False,
            missing_information=[],
            description_md=_task_body(),
        )
    ]
    summaries = build_issue_review_summaries(
        list(plan_graph.tasks),
        drafts,
        eligibility,
        planning_context=planning_context,
    )
    plan = normalize_project_plan(
        run_id="run-cli",
        import_key="import-cli",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_cli_requirements(),
        plan_graph=plan_graph,
        issue_drafts=drafts,
        eligibility_assessments=eligibility,
        critic_result=CriticRepairResultV1(
            verdict="repairable",
            quality_score=62,
            findings=[
                {
                    "finding_id": "F-001",
                    "severity": "major",
                    "category": "symphony",
                    "target_type": "task",
                    "target_id": "TASK1",
                    "message": "Task still looks agent-ready in stale critic state.",
                    "recommended_action": "downgrade",
                }
            ],
            coverage_report=ExtendedCoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
                deployment=False,
                symphony_compatibility=True,
            ),
        ),
        team_key="CORE",
        project_status_name="Planned",
        active_states=["Todo", "In Progress"],
        handoff_state="Human Review",
    )
    scorecard = build_quality_scorecard(plan, planning_context=planning_context)
    audit = post_repair_audit(
        plan,
        validation_report=validate_project_plan(plan, max_milestones=8, max_issues=80),
        quality_scorecard=scorecard,
        planning_context=planning_context,
        eligibility_assessments=eligibility,
        issue_review_summaries=summaries,
        critic_result=CriticRepairResultV1(
            verdict="repairable",
            quality_score=62,
            findings=[
                {
                    "finding_id": "F-001",
                    "severity": "major",
                    "category": "symphony",
                    "target_type": "task",
                    "target_id": "TASK1",
                    "message": "Task still looks agent-ready in stale critic state.",
                    "recommended_action": "downgrade",
                }
            ],
            coverage_report=ExtendedCoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
                deployment=False,
                symphony_compatibility=True,
            ),
        ),
    )

    assert all(item.target_id != "TASK1" for item in audit.readiness_findings)


def test_post_repair_audit_does_not_flag_resume_policy_for_review_or_model_tasks() -> None:
    planning_context = build_planning_context(
        _cli_requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    plan = ProjectPlanV1(
        run_id="run-cli",
        import_key="import-cli",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_cli_requirements(),
        project=ProjectPlanProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md=(
                "## Purpose\nBuild CLI\n\n## Scope In\nCLI\n\n## Scope Out\n"
                "Cloud\n\n## Key Interfaces\nFilesystem\n\n## Delivery Notes\nNotes"
            ),
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK-03",
                kind="review",
                title="Определить safe overwrite policy",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["type/review"],
                order=1,
                deliverable="approved policy",
                acceptance_criteria=["approved"],
                validation_steps=["manual review"],
                done_when="approved",
                agent_executable=False,
                symphony_ready=False,
            ),
            ProjectPlanIssue(
                temp_id="TASK-11",
                kind="task",
                title="Определить manifest record model и resume fingerprinting",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["area/data", "type/feature"],
                order=2,
                deliverable="manifest model",
                acceptance_criteria=["documented"],
                validation_steps=["manual review"],
                done_when="approved",
                agent_executable=False,
                symphony_ready=False,
            ),
            ProjectPlanIssue(
                temp_id="TASK-24",
                kind="task",
                title="Интегрировать `--resume` execution flow",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["area/observability", "type/feature"],
                order=3,
                deliverable="resume flow",
                acceptance_criteria=["works"],
                validation_steps=["pytest -q"],
                done_when="done",
                dependencies=["TASK-03", "TASK-11"],
                agent_executable=False,
                symphony_ready=False,
            ),
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
            ),
            critic_verdict="pass",
            unresolved_gaps=[],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="local-markdown-normalizer-cli",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=[],
        ),
    )
    scorecard = build_quality_scorecard(plan, planning_context=planning_context)
    audit = post_repair_audit(
        plan,
        validation_report=validate_project_plan(plan, max_milestones=8, max_issues=80),
        quality_scorecard=scorecard,
        planning_context=planning_context,
        eligibility_assessments=[],
        issue_review_summaries=[],
        critic_result=CriticRepairResultV1(
            verdict="pass",
            quality_score=70,
            coverage_report=ExtendedCoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
                deployment=False,
                symphony_compatibility=True,
            ),
        ),
    )

    assert not any(
        item.code == "resume_policy_dependency_missing"
        for item in audit.dependency_findings
    )


def test_quality_scorecard_treats_cost_review_package_as_modeled_gap() -> None:
    base_context = build_planning_context(
        _cli_requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    planning_context = base_context.model_copy(
        update={
            "blocking_gaps": [
                PlanningContextBlockingGap(
                    area="Формула оценки OCR-стоимости",
                    description=(
                        "Требуются estimated_cost_sync_usd и actual_cost_estimate_usd,"
                        " но источник цены не зафиксирован."
                    ),
                    blocks_agent_execution=True,
                )
            ]
        }
    )
    plan = ProjectPlanV1(
        run_id="run-cli",
        import_key="import-cli",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_cli_requirements(),
        project=ProjectPlanProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md=(
                "## Purpose\nBuild CLI\n\n## Scope In\nCLI\n\n## Scope Out\n"
                "Cloud\n\n## Key Interfaces\nFilesystem\n\n## Delivery Notes\nNotes"
            ),
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK-REVIEW",
                kind="review",
                title="Утвердить OCR/runtime контракт, cost model и routing-решения",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["type/review"],
                order=1,
                deliverable="approved OCR cost model",
                acceptance_criteria=["approved"],
                validation_steps=["manual review"],
                done_when="approved",
                agent_executable=False,
                symphony_ready=False,
            )
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
            ),
            critic_verdict="pass",
            unresolved_gaps=[],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="local-markdown-normalizer-cli",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=[],
        ),
    )

    scorecard = build_quality_scorecard(plan, planning_context=planning_context)

    assert scorecard.blocking_gaps_count == 0


def test_post_repair_audit_does_not_treat_document_processing_task_as_docs_issue() -> None:
    planning_context = build_planning_context(
        _cli_requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    plan = ProjectPlanV1(
        run_id="run-cli",
        import_key="import-cli",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_cli_requirements(),
        project=ProjectPlanProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md=(
                "## Purpose\nBuild CLI\n\n## Scope In\nCLI\n\n## Scope Out\n"
                "Cloud\n\n## Key Interfaces\nFilesystem\n\n## Delivery Notes\nNotes"
            ),
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=[],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK-05",
                kind="task",
                title="Собрать file discovery и output planning",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["area/data", "type/implementation"],
                order=1,
                deliverable="planning flow",
                acceptance_criteria=["done"],
                validation_steps=["pytest -q"],
                done_when="done",
                agent_executable=False,
                symphony_ready=False,
            ),
            ProjectPlanIssue(
                temp_id="TASK-07",
                kind="task",
                title="Реализовать `_normalize_manifest.jsonl` и resume matching",
                description_md=_task_body(),
                state_name="Backlog",
                priority=1,
                labels=["area/data", "type/implementation"],
                order=2,
                deliverable="manifest and resume matching",
                acceptance_criteria=["done"],
                validation_steps=["pytest -q"],
                done_when="done",
                dependencies=["TASK-05"],
                summary=(
                    "Собрать file-based state store по входным документам и логику"
                    " `--resume`."
                ),
                agent_executable=False,
                symphony_ready=False,
            ),
        ],
        planning_summary=ProjectPlanPlanningSummary(
            coverage_summary=CoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
            ),
            critic_verdict="pass",
            unresolved_gaps=[],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="local-markdown-normalizer-cli",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=[],
        ),
    )
    scorecard = build_quality_scorecard(plan, planning_context=planning_context)
    audit = post_repair_audit(
        plan,
        validation_report=validate_project_plan(plan, max_milestones=8, max_issues=80),
        quality_scorecard=scorecard,
        planning_context=planning_context,
        eligibility_assessments=[],
        issue_review_summaries=[],
        critic_result=CriticRepairResultV1(
            verdict="pass",
            quality_score=70,
            coverage_report=ExtendedCoverageSummary(
                api=True,
                data_model=True,
                migrations=False,
                testing=True,
                observability=True,
                security=True,
                ci_cd=False,
                docs=True,
                deployment=False,
                symphony_compatibility=True,
            ),
        ),
    )

    assert not any(
        item.code == "documentation_dependencies_incomplete"
        for item in audit.dependency_findings
    )


def test_consolidate_plan_graph_reduces_simple_local_cli_fragments() -> None:
    planning_context = build_planning_context(
        _cli_requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    tasks = [
        _task("TASK-01", "review", "Finalize Mistral OCR API contract", ["type/review"], 1),
        _task("TASK-02", "review", "Approve OCR cost formula", ["type/review"], 2),
        _task("TASK-03", "review", "Select local conversion toolchain", ["type/review"], 3),
        _task("TASK-04", "review", "Approve overwrite and naming policy", ["type/review"], 4),
        _task("TASK-05", "task", "Implement file discovery", ["type/task"], 5),
        _task("TASK-06", "task", "Implement output path planner", ["type/task"], 6, dependencies=["TASK-04"]),
        _task("TASK-07", "task", "Implement .docx adapter", ["type/task"], 7, dependencies=["TASK-03"]),
        _task("TASK-08", "task", "Implement .pdf adapter", ["type/task"], 8, dependencies=["TASK-03"]),
        _task("TASK-09", "task", "Implement .doc conversion adapter", ["type/task"], 9, dependencies=["TASK-03"]),
        _task("TASK-10", "task", "Implement run logger", ["type/task", "area/observability"], 10),
        _task("TASK-11", "task", "Implement manifest and report writers", ["type/task", "area/observability"], 11),
        _task("TASK-12", "task", "Implement --dry-run flow", ["type/task", "area/observability"], 12),
        _task("TASK-13", "task", "Implement --resume flow", ["type/task", "area/observability"], 13, dependencies=["TASK-04"]),
        _task("TASK-14", "task", "Build fixture corpus", ["type/test"], 14),
        _task("TASK-15", "task", "Add integration validation", ["type/test"], 15),
        _task("TASK-16", "task", "Add OCR integration validation", ["type/test"], 16),
    ]
    for index in range(17, 22):
        tasks.append(
            _task(
                f"TASK-{index:02d}",
                "task",
                f"Additional local CLI task {index}",
                ["type/task"],
                index,
            )
        )
    plan_graph = PlanGraphV1(
        project=PlanGraphProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md="desc",
            priority=1,
            status_name="Planned",
            team_key="CORE",
            active_states=["Todo"],
            handoff_state="Human Review",
        ),
        milestones=[Milestone(temp_id="MS1", name="Ship", goal="Ship", description_md="d", order=1)],
        epics=[Epic(temp_id="EPIC1", milestone_ref="MS1", title="Core", summary="s", goal="g", order=1)],
        tasks=tasks,
        coverage_summary=CoverageSummary(
            api=True,
            data_model=True,
            migrations=False,
            testing=True,
            observability=True,
            security=True,
            ci_cd=False,
            docs=True,
        ),
    )

    consolidated = consolidate_plan_graph(plan_graph, planning_context=planning_context)
    consolidated_ids = {item.temp_id for item in consolidated.tasks}
    titles = [item.title for item in consolidated.tasks]

    assert len(consolidated.tasks) < len(plan_graph.tasks)
    assert len(titles) == len(set(titles))
    assert "TASK-02" not in consolidated_ids
    assert "TASK-08" not in consolidated_ids
    assert any(
        item.title == "Build execution controls, logging, and report artifacts"
        for item in consolidated.tasks
    )


def test_consolidate_plan_graph_skips_merge_that_would_create_cycle() -> None:
    planning_context = build_planning_context(
        _cli_requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    tasks = [
        _task("TASK-01", "task", "Implement run logger", ["type/task", "area/observability"], 1),
        _task(
            "TASK-02",
            "task",
            "Build config loading",
            ["type/task", "area/runtime"],
            2,
            dependencies=["TASK-01"],
        ),
        _task(
            "TASK-03",
            "task",
            "Implement manifest and report writers",
            ["type/task", "area/observability"],
            3,
            dependencies=["TASK-01", "TASK-02"],
        ),
    ]
    for index in range(4, 16):
        tasks.append(
            _task(
                f"TASK-{index:02d}",
                "task",
                f"Additional local CLI task {index}",
                ["type/task"],
                index,
            )
        )

    plan_graph = PlanGraphV1(
        project=PlanGraphProject(
            title="Local Markdown Normalizer CLI",
            summary="CLI utility for local normalization",
            description_md="desc",
            priority=1,
            status_name="Planned",
            team_key="CORE",
            active_states=["Todo"],
            handoff_state="Human Review",
        ),
        milestones=[Milestone(temp_id="MS1", name="Ship", goal="Ship", description_md="d", order=1)],
        epics=[Epic(temp_id="EPIC1", milestone_ref="MS1", title="Core", summary="s", goal="g", order=1)],
        tasks=tasks,
        coverage_summary=CoverageSummary(
            api=True,
            data_model=True,
            migrations=False,
            testing=True,
            observability=True,
            security=True,
            ci_cd=False,
            docs=True,
        ),
    )

    consolidated = consolidate_plan_graph(plan_graph, planning_context=planning_context)
    consolidated_ids = {item.temp_id for item in consolidated.tasks}

    graph = {
        item.temp_id: list(item.dependencies)
        for item in consolidated.tasks
        if item.kind in {"task", "review"}
    }
    visiting: list[str] = []
    found_cycle = False

    def visit(node: str) -> None:
        nonlocal found_cycle
        if found_cycle:
            return
        if node in visiting:
            found_cycle = True
            return
        visiting.append(node)
        for dependency in graph.get(node, []):
            visit(dependency)
        visiting.pop()

    for node in graph:
        visit(node)

    assert found_cycle is False
    assert "TASK-01" in consolidated_ids
    assert "TASK-03" in consolidated_ids


def _task_body() -> str:
    return "\n".join(
        [
            "## Context",
            "Context",
            "",
            "## Goal",
            "Goal",
            "",
            "## In Scope",
            "- item",
            "",
            "## Out of Scope",
            "- item",
            "",
            "## Deliverable",
            "Deliverable",
            "",
            "## Acceptance Criteria",
            "- [ ] AC",
            "",
            "## Validation",
            "- [ ] pytest",
            "",
            "## Dependencies",
            "- none",
            "",
            "## Execution Notes",
            "- note",
            "",
            "## Done When",
            "Done",
            "",
            "## Missing Information",
            "- none",
        ]
    )


def _planning_context() -> PlanningContextV1:
    return build_planning_context(
        _requirements(),
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )


def _eligibility(plan_graph: PlanGraphV1) -> list[EligibilityAssessmentV1]:
    return resolve_eligibility_assessments(
        plan_graph,
        planning_context=_planning_context(),
    )


def _requirements() -> SpecFactsV1:
    return SpecFactsV1.model_validate(
        {
            "service": {
                "name": "short-link-service",
                "summary": "Internal short link service",
                "business_goal": "Enable internal redirects",
                "service_type": "api",
            },
            "responsibility_boundaries": {
                "in_scope": ["redirect API"],
                "out_of_scope": ["frontend"],
                "explicit_non_responsibilities": [],
            },
            "api_contracts": [],
            "data_model": {
                "entities": [],
                "state_transitions": [],
                "persistence_requirements": [],
                "migration_requirements": [],
            },
            "external_integrations": [],
            "infrastructure_requirements": {
                "runtime": ["python"],
                "storage": [],
                "messaging": [],
                "cache": [],
                "environments": ["test"],
                "configuration_and_secrets": [],
                "scaling_and_resilience": [],
                "networking": [],
                "platform_constraints": [],
            },
            "testing_requirements": {
                "unit": ["pytest"],
                "integration": [],
                "contract": [],
                "end_to_end": [],
                "performance": [],
                "security": [],
                "other": [],
            },
            "observability_requirements": {
                "logging": ["structured logs"],
                "metrics": [],
                "tracing": [],
                "alerting": [],
                "dashboards": [],
                "operability": [],
            },
            "security_requirements": {
                "authentication": [],
                "authorization": [],
                "data_protection": [],
                "secret_management": [],
                "network_security": [],
                "auditability": [],
                "abuse_protection": [],
                "compliance": [],
                "other": [],
            },
            "deployment_assumptions": [],
            "non_functional_requirements": {
                "availability": [],
                "latency": [],
                "throughput": [],
                "consistency": [],
                "durability": [],
                "cost": [],
                "operational_constraints": [],
            },
            "open_questions": [],
            "assumptions": [],
            "missing_information": [],
            "extraction_confidence": "high",
        }
    )


def _cli_requirements() -> SpecFactsV1:
    return SpecFactsV1.model_validate(
        {
            "service": {
                "name": "local-markdown-normalizer-cli",
                "summary": "Local CLI utility for normalizing office documents into Markdown",
                "business_goal": "Normalize documents locally without a server deployment",
                "service_type": "unknown",
            },
            "responsibility_boundaries": {
                "in_scope": ["local CLI execution", "document normalization", "Markdown output"],
                "out_of_scope": ["hosted API", "shared deployment platform"],
                "explicit_non_responsibilities": [],
            },
            "api_contracts": [],
            "data_model": {
                "entities": [],
                "state_transitions": [],
                "persistence_requirements": ["write manifest and reports to local output directory"],
                "migration_requirements": [],
            },
            "external_integrations": [],
            "infrastructure_requirements": {
                "runtime": ["python cli"],
                "storage": [],
                "messaging": [],
                "cache": [],
                "environments": ["local workstation"],
                "configuration_and_secrets": ["MISTRAL_API_KEY from environment when OCR is enabled"],
                "scaling_and_resilience": [],
                "networking": [],
                "platform_constraints": ["local execution only"],
            },
            "testing_requirements": {
                "unit": ["pytest"],
                "integration": ["fixture corpus for local formats"],
                "contract": [],
                "end_to_end": [],
                "performance": [],
                "security": [],
                "other": [],
            },
            "observability_requirements": {
                "logging": ["run log file", "report artifacts"],
                "metrics": [],
                "tracing": [],
                "alerting": [],
                "dashboards": [],
                "operability": ["dry-run and resume behavior must be observable"],
            },
            "security_requirements": {
                "authentication": [],
                "authorization": [],
                "data_protection": ["local output should avoid accidental overwrite"],
                "secret_management": ["OCR key from environment"],
                "network_security": [],
                "auditability": ["manifest/report artifacts"],
                "abuse_protection": [],
                "compliance": [],
                "other": [],
            },
            "deployment_assumptions": ["no hosted deployment required"],
            "non_functional_requirements": {
                "availability": [],
                "latency": [],
                "throughput": [],
                "consistency": [],
                "durability": [],
                "cost": ["track OCR cost estimates when OCR is used"],
                "operational_constraints": [],
            },
            "open_questions": [],
            "assumptions": [],
            "missing_information": [
                {
                    "area": "overwrite policy",
                    "description": "Safe overwrite and resume semantics must be approved before implementation.",
                    "impact": "high",
                    "blocks_agent_execution": True,
                }
            ],
            "extraction_confidence": "high",
        }
    )


def _task(
    temp_id: str,
    kind: str,
    title: str,
    labels: list[str],
    order: int,
    *,
    dependencies: list[str] | None = None,
) -> Task:
    return Task(
        temp_id=temp_id,
        kind=kind,
        parent_temp_id="EPIC1",
        milestone_ref="MS1",
        title=title,
        summary=title,
        goal=title,
        deliverable=title,
        acceptance_criteria=["done"],
        validation_steps=["pytest -q"],
        done_when="done",
        dependencies=dependencies or [],
        priority=1,
        state_name="Backlog",
        labels=labels,
        agent_executable=False,
        human_reason="Manual planning decision",
        order=order,
    )
