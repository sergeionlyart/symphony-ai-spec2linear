from __future__ import annotations

import pytest
from pydantic import ValidationError

from symphony_ai.contracts.spec2linear.plan_graph import CoverageSummary
from symphony_ai.contracts.spec2linear.project_plan import (
    ProjectPlanIssue,
    ProjectPlanPlanningSummary,
    ProjectPlanProject,
    ProjectPlanSymphony,
    ProjectPlanV1,
)
from symphony_ai.contracts.spec2linear.spec_facts import (
    DataModel,
    InfrastructureRequirements,
    NonFunctionalRequirements,
    ObservabilityRequirements,
    ResponsibilityBoundaries,
    SecurityRequirements,
    ServiceFacts,
    SpecFactsV1,
    TestingRequirements,
)


def build_spec_facts() -> SpecFactsV1:
    return SpecFactsV1(
        service=ServiceFacts(summary="Short link service"),
        responsibility_boundaries=ResponsibilityBoundaries(),
        data_model=DataModel(),
        infrastructure_requirements=InfrastructureRequirements(),
        testing_requirements=TestingRequirements(),
        observability_requirements=ObservabilityRequirements(),
        security_requirements=SecurityRequirements(),
        non_functional_requirements=NonFunctionalRequirements(),
    )


def test_project_plan_issue_requires_leaf_metadata() -> None:
    with pytest.raises(ValidationError):
        ProjectPlanIssue(
            temp_id="TASK-01",
            kind="task",
            title="Implement API",
            description_md="## Context",
            state_name="Todo",
            priority=2,
        )


def test_project_plan_accepts_minimal_valid_leaf_issue() -> None:
    plan = ProjectPlanV1(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="abc",
        source_spec_path="spec.md",
        requirements=build_spec_facts(),
        project=ProjectPlanProject(
            title="Short Link Service",
            summary="Build service",
            description_md="## Purpose",
            team_key="CORE",
            priority=2,
            status_name="Planned",
        ),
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
            )
        ),
        symphony=ProjectPlanSymphony(
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
        ),
        issues=[
            ProjectPlanIssue(
                temp_id="TASK-01",
                kind="task",
                title="Implement API",
                description_md="## Context\n",
                state_name="Todo",
                priority=2,
                deliverable="FastAPI endpoint",
                acceptance_criteria=["Create endpoint"],
                validation_steps=["python3 -m pytest -q"],
                done_when="Endpoint returns 201",
                agent_executable=True,
                symphony_ready=True,
            )
        ],
    )

    assert plan.issues[0].temp_id == "TASK-01"
