from __future__ import annotations

from symphony_ai.contracts.spec2linear.manifest import LinearMappingEntity, LinearMappingV1
from symphony_ai.contracts.spec2linear.plan_graph import CoverageSummary
from symphony_ai.contracts.spec2linear.project_plan import (
    ProjectPlanIssue,
    ProjectPlanPlanningSummary,
    ProjectPlanProject,
    ProjectPlanSymphony,
    ProjectPlanV1,
)
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1
from symphony_ai.integrations.linear.verifier import (
    LinearVerifier,
    _normalize_markdown,
)


def test_verifier_reports_project_priority_mismatch_and_unexpected_relation() -> None:
    plan = _project_plan()
    mapping = _mapping(include_relation=True)
    verifier = LinearVerifier(_FakeLinearClient(snapshot=_project_snapshot(priority=4, include_extra_relation=True)))

    verification = verifier.verify_plan(plan, mapping)

    assert verification["is_valid"] is False
    assert verification["project"]["priority"] == 4
    assert any(
        diff["target"] == "project" and diff["field"] == "priority"
        for diff in verification["diffs"]
    )
    assert any(
        finding["code"] == "unexpected_relation"
        for finding in verification["findings"]
    )


def test_verifier_reports_missing_relation_mapping_entries() -> None:
    plan = _project_plan()
    mapping = _mapping(include_relation=False)
    verifier = LinearVerifier(_FakeLinearClient(snapshot=_project_snapshot(priority=1, include_extra_relation=False)))

    verification = verifier.verify_plan(plan, mapping)

    assert verification["is_valid"] is False
    assert any(
        finding["code"] == "mapping_missing_relations"
        for finding in verification["findings"]
    )


def test_verifier_uses_sliced_project_snapshot_queries() -> None:
    client = _FakeLinearClient(
        snapshot=_project_snapshot(priority=1, include_extra_relation=False)
    )
    verifier = LinearVerifier(client)

    verification = verifier.verify_plan(_project_plan(), _mapping(include_relation=True))

    assert verification["project"]["priority"] == 1
    query_texts = client.calls
    assert any("query ProjectMetadata" in query for query in query_texts)
    assert any("query ProjectMilestonesSnapshot" in query for query in query_texts)
    assert any("query ProjectIssueDetailsSnapshot" in query for query in query_texts)
    assert any("query IssueRelationsSnapshot" in query for query in query_texts)
    assert all("query ProjectSnapshot" not in query for query in query_texts)


def test_managed_drift_audit_reports_issue_drift() -> None:
    snapshot = _project_snapshot(priority=1, include_extra_relation=False)
    snapshot["issues"]["nodes"][0]["title"] = "Human-edited title"
    verifier = LinearVerifier(_FakeLinearClient(snapshot=snapshot))

    audit = verifier.audit_managed_drift(
        _project_plan(),
        _mapping(include_relation=True),
    )

    assert audit["is_valid"] is False
    assert audit["ownership_policy"]["spec2linear_managed"]["issue"]
    assert any(
        finding["code"] == "managed_field_drift" for finding in audit["findings"]
    )


def test_normalize_markdown_handles_linear_list_formatting() -> None:
    expected = (
        "## Summary\n"
        "Line one.\n\n"
        "## Acceptance Criteria\n"
        "- item one\n"
        "- item two\n\n"
        "<!-- spec2linear:{\"entity\":\"issue\"} -->"
    )
    actual = (
        "## Summary\n\n"
        "Line one.\n\n"
        "## Acceptance Criteria\n\n"
        "* item one\n\n"
        "* item two\n\n"
        "<!-- spec2linear:{\"entity\":\"issue\"} -->"
    )

    assert _normalize_markdown(actual) == _normalize_markdown(expected)


def test_normalize_markdown_strips_synthetic_self_links() -> None:
    expected = "- repo path hints: README.md, .env.example"
    actual = "- repo path hints: [README.md](<http://README.md>), .env.example"

    assert _normalize_markdown(actual) == _normalize_markdown(expected)


class _FakeLinearClient:
    def __init__(self, *, snapshot: dict[str, object]) -> None:
        self._snapshot = snapshot
        self.calls: list[str] = []

    def execute(
        self,
        query: str,
        variables: dict[str, object] | None = None,
    ) -> dict[str, object]:
        self.calls.append(query)
        if "query IssueRelationsSnapshot" in query:
            issue_id = str((variables or {})["id"])
            issue = next(
                (
                    node
                    for node in self._snapshot["issues"]["nodes"]
                    if str(node["id"]) == issue_id
                ),
                None,
            )
            return {"issue": issue}
        return {"project": self._snapshot}


def _mapping(*, include_relation: bool) -> LinearMappingV1:
    entities = [
        LinearMappingEntity(
            entity_type="project",
            temp_id="svc",
            linear_id="project-1",
            payload_sha256="sha-project",
            phase_name="apply.project",
        ),
        LinearMappingEntity(
            entity_type="issue",
            temp_id="TASK1",
            linear_id="issue-1",
            payload_sha256="sha-issue-1",
            phase_name="apply.issues",
        ),
        LinearMappingEntity(
            entity_type="issue",
            temp_id="TASK2",
            linear_id="issue-2",
            payload_sha256="sha-issue-2",
            phase_name="apply.issues",
        ),
    ]
    if include_relation:
        entities.append(
            LinearMappingEntity(
                entity_type="relation",
                temp_id="TASK1->TASK2",
                linear_id="relation-1",
                payload_sha256="sha-relation-1",
                phase_name="apply.relations",
            )
        )
    return LinearMappingV1(
        run_id="run-1",
        import_key="import-1",
        project_slug="svc",
        entities=entities,
    )


def _project_snapshot(*, priority: int, include_extra_relation: bool) -> dict[str, object]:
    relations = [
        {
            "id": "relation-1",
            "type": "blocks",
            "relatedIssue": {"id": "issue-2"},
        }
    ]
    if include_extra_relation:
        relations.append(
            {
                "id": "relation-2",
                "type": "blocks",
                "relatedIssue": {"id": "issue-1"},
            }
        )
    return {
        "id": "project-1",
        "name": "Svc",
        "url": "https://linear.app/example/project/svc",
        "description": "summary",
        "priority": priority,
        "content": "<!-- spec2linear:{\"entity\":\"project\",\"import_key\":\"import-1\",\"project_slug\":\"svc\"} -->",
        "status": {"id": "status-1", "name": "Planned", "type": "planned"},
        "teams": {"nodes": [{"id": "team-1", "key": "CORE", "name": "Core"}]},
        "projectMilestones": {"nodes": []},
        "issues": {
            "nodes": [
                {
                    "id": "issue-1",
                    "title": "Agent task 1",
                    "identifier": "CORE-1",
                    "url": "https://linear.app/example/issue/CORE-1",
                    "priority": 1,
                    "description": "<!-- spec2linear:{\"entity\":\"issue\",\"import_key\":\"import-1\",\"kind\":\"task\",\"temp_id\":\"TASK1\"} -->",
                    "state": {"id": "state-1", "name": "Todo", "type": "unstarted"},
                    "labels": {"nodes": [{"id": "label-1", "name": "area/platform"}]},
                    "parent": None,
                    "projectMilestone": None,
                    "relations": {"nodes": relations},
                },
                {
                    "id": "issue-2",
                    "title": "Agent task 2",
                    "identifier": "CORE-2",
                    "url": "https://linear.app/example/issue/CORE-2",
                    "priority": 2,
                    "description": "<!-- spec2linear:{\"entity\":\"issue\",\"import_key\":\"import-1\",\"kind\":\"task\",\"temp_id\":\"TASK2\"} -->",
                    "state": {"id": "state-1", "name": "Todo", "type": "unstarted"},
                    "labels": {"nodes": [{"id": "label-1", "name": "area/platform"}]},
                    "parent": None,
                    "projectMilestone": None,
                    "relations": {"nodes": []},
                },
            ]
        },
    }


def _project_plan() -> ProjectPlanV1:
    return ProjectPlanV1(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_requirements(),
        project=ProjectPlanProject(
            title="Svc",
            summary="summary",
            description_md="<!-- spec2linear:{\"entity\":\"project\",\"import_key\":\"import-1\",\"project_slug\":\"svc\"} -->",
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
                title="Agent task 1",
                description_md="<!-- spec2linear:{\"entity\":\"issue\",\"import_key\":\"import-1\",\"kind\":\"task\",\"temp_id\":\"TASK1\"} -->",
                state_name="Todo",
                priority=1,
                labels=["area/platform"],
                order=1,
                deliverable="api",
                acceptance_criteria=["done"],
                validation_steps=["pytest"],
                done_when="done",
                agent_executable=True,
                symphony_ready=True,
                repo_paths=["apps/api.py"],
            ),
            ProjectPlanIssue(
                temp_id="TASK2",
                kind="task",
                title="Agent task 2",
                description_md="<!-- spec2linear:{\"entity\":\"issue\",\"import_key\":\"import-1\",\"kind\":\"task\",\"temp_id\":\"TASK2\"} -->",
                state_name="Todo",
                priority=2,
                labels=["area/platform"],
                order=2,
                deliverable="worker",
                acceptance_criteria=["done"],
                validation_steps=["pytest"],
                done_when="done",
                dependencies=["TASK1"],
                agent_executable=True,
                symphony_ready=True,
                repo_paths=["apps/worker.py"],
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
            eligible_leaf_issue_ids=["TASK1", "TASK2"],
        ),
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
