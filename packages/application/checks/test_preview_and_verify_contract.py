from __future__ import annotations

from pathlib import Path

from symphony_ai.application.spec2linear.verify_service import _build_manifest_consistency
from symphony_ai.contracts.spec2linear.manifest import LinearMappingEntity, LinearMappingV1
from symphony_ai.contracts.spec2linear.project_plan import (
    ProjectPlanIssue,
    ProjectPlanPlanningSummary,
    ProjectPlanProject,
    ProjectPlanSymphony,
    ProjectPlanV1,
)
from symphony_ai.domain.spec2linear.preview_renderer import render_preview
from symphony_ai.domain.spec2linear.validator import ValidationReport
from symphony_ai.contracts.spec2linear.plan_graph import CoverageSummary


def test_preview_includes_operator_sections() -> None:
    plan = _sample_plan()
    report = ValidationReport(errors=[], warnings=[])

    preview = render_preview(plan, report)

    assert "description_excerpt:" in preview
    assert "## Human-only Tasks" in preview
    assert "reason=Needs manual approval" in preview
    assert "unresolved blocking gaps:" in preview
    assert "unresolved non-blocking gaps:" in preview


def test_manifest_consistency_reports_mismatch() -> None:
    plan = _sample_plan()
    mapping = LinearMappingV1(
        run_id=plan.run_id,
        import_key=plan.import_key,
        project_slug="svc",
        entities=[
            LinearMappingEntity(
                entity_type="project",
                temp_id="svc",
                linear_id="linear-project-1",
                payload_sha256="sha-project",
                phase_name="apply.project",
            )
        ],
    )
    manifest = {
        "run_id": "other-run",
        "import_key": "wrong-import",
        "linear": {"project_slug": "wrong-slug"},
        "artifacts": {"preview_path": str(Path("/tmp/preview.md"))},
    }

    consistency = _build_manifest_consistency(
        manifest=manifest,
        project_plan=plan,
        mapping=mapping,
    )

    assert consistency["is_valid"] is False
    assert len(consistency["findings"]) == 3


def _sample_plan() -> ProjectPlanV1:
    return ProjectPlanV1(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_requirements(),
        project=ProjectPlanProject(
            title="Svc",
            summary="summary",
            description_md=(
                "## Purpose\nBuild the service\n\n## Scope In\nAPI\n\n## Scope Out\nUI"
                "\n\n## Key Interfaces\nHTTP\n\n## Delivery Notes\nShip"
            ),
            team_key="CORE",
            priority=1,
            status_name="Planned",
            tags=["platform"],
        ),
        milestones=[],
        issues=[
            ProjectPlanIssue(
                temp_id="TASK1",
                kind="task",
                title="Agent task",
                description_md=_task_body(),
                state_name="Todo",
                priority=1,
                labels=["type/task", "exec/agent", "area/platform"],
                order=1,
                deliverable="endpoint",
                acceptance_criteria=["done"],
                validation_steps=["pytest"],
                done_when="tests pass",
                agent_executable=True,
                symphony_ready=True,
                repo_paths=["apps/api.py"],
            ),
            ProjectPlanIssue(
                temp_id="TASK2",
                kind="review",
                title="Human review",
                description_md=_task_body(),
                state_name="Backlog",
                priority=2,
                labels=["type/review", "exec/human", "area/platform"],
                order=2,
                deliverable="review notes",
                acceptance_criteria=["notes"],
                validation_steps=["manual review"],
                done_when="review done",
                agent_executable=False,
                symphony_ready=False,
                human_reason="Needs manual approval",
                repo_paths=["docs/review.md"],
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
            critic_verdict="repairable",
            critic_summary=["[major] docs: clarify rollout"],
            unresolved_gaps=["security: missing rate limit policy"],
            non_blocking_gaps=["docs: expand readme"],
        ),
        symphony=ProjectPlanSymphony(
            project_slug="svc",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=["TASK1"],
        ),
    )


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


def _requirements():
    from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1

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
