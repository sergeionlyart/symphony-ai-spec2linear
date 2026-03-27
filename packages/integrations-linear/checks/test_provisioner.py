from __future__ import annotations

import pytest

from symphony_ai.contracts.spec2linear.plan_graph import CoverageSummary
from symphony_ai.contracts.spec2linear.manifest import LinearMappingEntity, LinearMappingV1
from symphony_ai.contracts.spec2linear.project_plan import (
    ProjectPlanIssue,
    ProjectPlanMilestone,
    ProjectPlanPlanningSummary,
    ProjectPlanProject,
    ProjectPlanSymphony,
    ProjectPlanV1,
)
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1
from symphony_ai.integrations.linear.documents import TEAM_LABELS_QUERY, WORKSPACE_SNAPSHOT_QUERY
from symphony_ai.integrations.linear.resolver import attach_metadata, payload_sha256, resolve_team
from symphony_ai.integrations.linear.provisioner import LinearProvisioner
from symphony_ai.shared.errors import (
    InputError,
    LinearGraphQLError,
    LinearLookupError,
    LinearTransportError,
)


def test_fetch_existing_project_does_not_adopt_by_slug_or_title() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[
            {
                "id": "project-1",
                "name": "Short Link Service",
                "url": "https://linear.app/example/project/short-link-service",
                "content": "No metadata",
            }
        ],
    )
    provisioner = LinearProvisioner(client)
    project_plan = _project_plan()
    team = {"id": "team-1"}

    project, event = provisioner._fetch_existing_project(  # noqa: SLF001
        project_plan=project_plan,
        team=team,
        mapping=None,
    )

    assert project is None
    assert event == "created"


def test_apply_fails_fast_when_project_status_is_missing() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=False),
        team_projects=[],
    )
    provisioner = LinearProvisioner(client)

    with pytest.raises(LinearLookupError):
        provisioner.apply(_project_plan())

    assert len(client.calls) == 1
    assert client.calls[0][0] == WORKSPACE_SNAPSHOT_QUERY


def test_fetch_existing_project_creates_when_team_lookup_is_too_complex() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[],
        fail_team_projects=True,
    )
    provisioner = LinearProvisioner(client)
    project_plan = _project_plan()
    team = {"id": "team-1"}

    project, event = provisioner._fetch_existing_project(  # noqa: SLF001
        project_plan=project_plan,
        team=team,
        mapping=None,
    )

    assert project is None
    assert event == "created"


def test_apply_uses_sliced_project_snapshot_queries() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[],
    )
    provisioner = LinearProvisioner(client)

    mapping = provisioner.apply(_project_plan())

    assert mapping.entities[0].entity_type == "project"
    query_texts = [query for query, _ in client.calls]
    assert any("query ProjectMilestonesSnapshot" in query for query in query_texts)
    assert any("query ProjectIssueMetadataSnapshot" in query for query in query_texts)
    assert all("query ProjectSnapshot" not in query for query in query_texts)
    assert all("query ProjectRelationsSnapshot" not in query for query in query_texts)


def test_apply_updates_milestone_with_explicit_id_argument() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[],
        project_milestones=[
            {
                "id": "milestone-1",
                "name": "Phase 1",
                "description": (
                    "<!-- spec2linear:{\"entity\":\"milestone\","
                    "\"import_key\":\"import-1\",\"temp_id\":\"M1\"} -->"
                ),
                "targetDate": None,
                "sortOrder": 1.0,
            }
        ],
    )
    provisioner = LinearProvisioner(client)

    provisioner.apply(_project_plan_with_milestone())

    update_calls = [
        variables
        for query, variables in client.calls
        if "mutation ProjectMilestoneUpdate" in query
    ]
    assert len(update_calls) == 1
    assert update_calls[0]["id"] == "milestone-1"
    assert "id" not in update_calls[0]["input"]


def test_fetch_existing_issue_relations_uses_issue_scoped_queries() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[],
        issue_relations={
            "issue-1": [
                {
                    "id": "rel-1",
                    "type": "blocks",
                    "relatedIssue": {"id": "issue-2"},
                }
            ]
        },
    )
    provisioner = LinearProvisioner(client)

    snapshot = provisioner._fetch_existing_issue_relations(  # noqa: SLF001
        project_plan=_project_plan_with_dependency(),
        issue_mapping={
            "TASK1": {"linear_id": "issue-1"},
            "TASK2": {"linear_id": "issue-2"},
        },
    )

    assert snapshot["issues"]["nodes"] == [
        {
            "id": "issue-1",
            "relations": {
                "nodes": [
                    {
                        "id": "rel-1",
                        "type": "blocks",
                        "relatedIssue": {"id": "issue-2"},
                    }
                ]
            },
        }
    ]
    query_texts = [query for query, _ in client.calls]
    assert any("query IssueRelationsSnapshot" in query for query in query_texts)
    assert all("query ProjectRelationsSnapshot" not in query for query in query_texts)


def test_team_labels_query_requests_explicit_page_size() -> None:
    assert "labels(first: $first, after: $after)" in TEAM_LABELS_QUERY


def test_ensure_issue_labels_reuses_existing_team_label() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(
            include_status=True,
        ),
        team_labels=[
            {"id": "label-1", "name": "type/task", "color": "#123456"},
        ],
        team_projects=[],
    )
    provisioner = LinearProvisioner(client)
    team = resolve_team(client.execute(WORKSPACE_SNAPSHOT_QUERY), "CORE")

    mapping = provisioner._ensure_issue_labels(team, {"type/task"})  # noqa: SLF001

    assert mapping["type/task"]["linear_id"] == "label-1"
    assert all("mutation IssueLabelCreate" not in query for query, _ in client.calls)


def test_fetch_issue_labels_paginates() -> None:
    client = _PagingLinearClient(
        pages_by_query={
            "query TeamLabels": [
                {
                    "team": {
                        "id": "team-1",
                        "key": "CORE",
                        "labels": {
                            "nodes": [{"id": "label-1", "name": "type/task", "color": "#111111"}],
                            "pageInfo": {"hasNextPage": True, "endCursor": "page-2"},
                        },
                    }
                },
                {
                    "team": {
                        "id": "team-1",
                        "key": "CORE",
                        "labels": {
                            "nodes": [{"id": "label-2", "name": "area/platform", "color": "#222222"}],
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        },
                    }
                },
            ]
        }
    )
    provisioner = LinearProvisioner(client)

    mapping = provisioner._fetch_issue_label_mapping({"id": "team-1"})  # noqa: SLF001

    assert mapping == {
        "type/task": {"linear_id": "label-1", "color": "#111111"},
        "area/platform": {"linear_id": "label-2", "color": "#222222"},
    }


def test_ensure_issue_labels_recovers_duplicate_name_by_refetching_workspace() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_label_sequence=[
            [],
            [
                {"id": "label-1", "name": "type/task", "color": "#123456"},
            ],
        ],
        team_projects=[],
        issue_label_create_errors={"type/task": "duplicate label name"},
    )
    provisioner = LinearProvisioner(client)
    team = resolve_team(client.execute(WORKSPACE_SNAPSHOT_QUERY), "CORE")

    mapping = provisioner._ensure_issue_labels(team, {"type/task"})  # noqa: SLF001

    assert mapping["type/task"]["linear_id"] == "label-1"
    assert sum("query TeamLabels" in query for query, _ in client.calls) == 2
    assert sum("mutation IssueLabelCreate" in query for query, _ in client.calls) == 1


def test_ensure_issue_labels_reraises_duplicate_name_when_refetch_still_missing() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_label_sequence=[[], []],
        team_projects=[],
        issue_label_create_errors={"type/task": "duplicate label name"},
    )
    provisioner = LinearProvisioner(client)
    team = resolve_team(client.execute(WORKSPACE_SNAPSHOT_QUERY), "CORE")

    with pytest.raises(LinearGraphQLError, match="duplicate label name"):
        provisioner._ensure_issue_labels(team, {"type/task"})  # noqa: SLF001


def test_ensure_issue_labels_fails_when_auto_create_disabled() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[],
    )
    provisioner = LinearProvisioner(client, create_missing_labels=False)
    team = resolve_team(client.execute(WORKSPACE_SNAPSHOT_QUERY), "CORE")

    with pytest.raises(InputError, match="Linear label is missing"):
        provisioner._ensure_issue_labels(team, {"type/task"})  # noqa: SLF001


def test_apply_resume_scope_skips_unchanged_project_and_milestones() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[],
    )
    provisioner = LinearProvisioner(client)
    project_plan = _project_plan_with_milestone()
    existing_mapping = LinearMappingV1(
        run_id=project_plan.run_id,
        import_key=project_plan.import_key,
        project_slug=project_plan.symphony.project_slug,
        entities=[
            LinearMappingEntity(
                entity_type="project",
                temp_id=project_plan.symphony.project_slug or project_plan.project.title,
                linear_id="project-1",
                payload_sha256=payload_sha256(
                    {
                        "title": project_plan.project.title,
                        "summary": project_plan.project.summary,
                        "description_md": project_plan.project.description_md,
                        "status_name": project_plan.project.status_name,
                    }
                ),
                phase_name="apply.project",
            ),
            LinearMappingEntity(
                entity_type="milestone",
                temp_id="M1",
                linear_id="milestone-1",
                payload_sha256=payload_sha256(
                    {
                        "name": "Phase 1",
                        "description": attach_metadata(
                            "Milestone description",
                            {
                                "entity": "milestone",
                                "import_key": project_plan.import_key,
                                "temp_id": "M1",
                            },
                        ),
                        "sortOrder": 1.0,
                        "projectId": "project-1",
                    }
                ),
                phase_name="apply.milestones",
            ),
        ],
    )

    mapping = provisioner.apply(
        project_plan,
        existing_mapping,
        issue_temp_ids=set(),
        relation_temp_ids=set(),
        skip_unchanged_project=True,
        skip_unchanged_milestones=True,
    )

    assert any(entity.entity_type == "project" for entity in mapping.entities)
    assert any(entity.entity_type == "milestone" for entity in mapping.entities)
    query_texts = [query for query, _ in client.calls]
    assert "query ProjectMetadata" in "".join(query_texts)
    assert all("mutation ProjectUpdate" not in query for query in query_texts)
    assert all("query ProjectMilestonesSnapshot" not in query for query in query_texts)
    assert all("mutation ProjectMilestoneCreate" not in query for query in query_texts)
    assert all("mutation ProjectMilestoneUpdate" not in query for query in query_texts)


def test_apply_resume_scope_updates_only_selected_issue() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[],
    )
    provisioner = LinearProvisioner(client)
    project_plan = _project_plan_with_dependency()
    existing_mapping = LinearMappingV1(
        run_id=project_plan.run_id,
        import_key=project_plan.import_key,
        project_slug=project_plan.symphony.project_slug,
        entities=[
            LinearMappingEntity(
                entity_type="project",
                temp_id=project_plan.symphony.project_slug or project_plan.project.title,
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
        ],
    )

    provisioner.apply(
        project_plan,
        existing_mapping,
        issue_temp_ids={"TASK2"},
        relation_temp_ids=set(),
        skip_unchanged_project=True,
        skip_unchanged_milestones=True,
    )

    query_texts = [query for query, _ in client.calls]
    assert all("query ProjectIssueMetadataSnapshot" not in query for query in query_texts)
    assert sum("mutation IssueUpdate" in query for query in query_texts) == 1


def test_fetch_existing_issue_relations_scopes_to_selected_sources() -> None:
    client = _FakeLinearClient(
        workspace=_workspace_snapshot(include_status=True),
        team_projects=[],
        issue_relations={
            "issue-1": [
                {
                    "id": "rel-1",
                    "type": "blocks",
                    "relatedIssue": {"id": "issue-2"},
                }
            ],
            "issue-3": [
                {
                    "id": "rel-2",
                    "type": "blocks",
                    "relatedIssue": {"id": "issue-2"},
                }
            ],
        },
    )
    provisioner = LinearProvisioner(client)
    project_plan = _project_plan().model_copy(
        update={
            "issues": [
                ProjectPlanIssue(
                    temp_id="TASK1",
                    kind="task",
                    title="Task 1",
                    description_md="Task 1 description",
                    state_name="Todo",
                    priority=1,
                    labels=[],
                    order=1,
                    deliverable="Task 1 deliverable",
                    acceptance_criteria=["done"],
                    validation_steps=["pytest"],
                    done_when="done",
                    agent_executable=True,
                    symphony_ready=True,
                    repo_paths=["apps/task1.py"],
                ),
                ProjectPlanIssue(
                    temp_id="TASK2",
                    kind="task",
                    title="Task 2",
                    description_md="Task 2 description",
                    state_name="Todo",
                    priority=1,
                    labels=[],
                    dependencies=["TASK1", "TASK3"],
                    order=2,
                    deliverable="Task 2 deliverable",
                    acceptance_criteria=["done"],
                    validation_steps=["pytest"],
                    done_when="done",
                    agent_executable=True,
                    symphony_ready=True,
                    repo_paths=["apps/task2.py"],
                ),
                ProjectPlanIssue(
                    temp_id="TASK3",
                    kind="task",
                    title="Task 3",
                    description_md="Task 3 description",
                    state_name="Todo",
                    priority=1,
                    labels=[],
                    order=3,
                    deliverable="Task 3 deliverable",
                    acceptance_criteria=["done"],
                    validation_steps=["pytest"],
                    done_when="done",
                    agent_executable=True,
                    symphony_ready=True,
                    repo_paths=["apps/task3.py"],
                ),
            ]
        }
    )

    snapshot = provisioner._fetch_existing_issue_relations(  # noqa: SLF001
        project_plan=project_plan,
        issue_mapping={
            "TASK1": {"linear_id": "issue-1"},
            "TASK2": {"linear_id": "issue-2"},
            "TASK3": {"linear_id": "issue-3"},
        },
        relation_temp_ids={"TASK1->TASK2"},
    )

    assert snapshot["issues"]["nodes"] == [
        {
            "id": "issue-1",
            "relations": {
                "nodes": [
                    {
                        "id": "rel-1",
                        "type": "blocks",
                        "relatedIssue": {"id": "issue-2"},
                    }
                ]
            },
        }
    ]
    relation_calls = [
        variables
        for query, variables in client.calls
        if "query IssueRelationsSnapshot" in query
    ]
    assert relation_calls == [{"id": "issue-1", "first": 100, "after": None}]


class _FakeLinearClient:
    def __init__(
        self,
        *,
        workspace: dict[str, object],
        team_projects: list[dict[str, object]],
        team_labels: list[dict[str, object]] | None = None,
        team_label_sequence: list[list[dict[str, object]]] | None = None,
        fail_team_projects: bool = False,
        project_milestones: list[dict[str, object]] | None = None,
        issue_relations: dict[str, list[dict[str, object]]] | None = None,
        issue_label_create_errors: dict[str, str] | None = None,
    ) -> None:
        self._workspace = workspace
        self._team_labels = team_labels or []
        self._team_label_sequence = team_label_sequence or []
        self._team_projects = team_projects
        self._fail_team_projects = fail_team_projects
        self._project_milestones = project_milestones or []
        self._issue_relations = issue_relations or {}
        self._issue_label_create_errors = issue_label_create_errors or {}
        self.calls: list[tuple[str, dict[str, object]]] = []
        self._team_label_call_count = 0

    def execute(
        self,
        query: str,
        variables: dict[str, object] | None = None,
    ) -> dict[str, object]:
        self.calls.append((query, variables or {}))
        if "query WorkspaceSnapshot" in query:
            return self._workspace
        if "query TeamLabels" in query:
            if self._team_label_call_count < len(self._team_label_sequence):
                labels = self._team_label_sequence[self._team_label_call_count]
            else:
                labels = self._team_labels
            self._team_label_call_count += 1
            return {
                "team": {
                    "id": "team-1",
                    "key": "CORE",
                    "labels": {"nodes": list(labels)},
                }
            }
        if "mutation IssueLabelCreate" in query:
            name = str((variables or {})["input"]["name"])
            if name in self._issue_label_create_errors:
                raise LinearGraphQLError(
                    f"Linear GraphQL error: {self._issue_label_create_errors[name]}"
                )
            return {
                "issueLabelCreate": {
                    "issueLabel": {
                        "id": f"label-{name.replace('/', '-')}",
                        "name": name,
                        "color": str((variables or {})["input"]["color"]),
                    }
                }
            }
        if "query TeamProjects" in query:
            if self._fail_team_projects:
                raise LinearTransportError(
                    "Linear GraphQL HTTP 400: Query too complex"
                )
            return {
                "team": {
                    "projects": {
                        "nodes": list(self._team_projects),
                    }
                }
            }
        if "mutation ProjectCreate" in query:
            return {
                "projectCreate": {
                    "project": {
                        "id": "project-1",
                        "name": "Short Link Service",
                        "url": "https://linear.app/example/project/short-link-service",
                        "description": "Build service",
                        "content": "Managed by spec2linear",
                        "status": {"id": "status-1", "name": "Planned"},
                    }
                }
            }
        if "mutation ProjectUpdate" in query:
            return {
                "projectUpdate": {
                    "project": {
                        "id": "project-1",
                        "name": "Short Link Service",
                        "url": "https://linear.app/example/project/short-link-service",
                        "description": "Build service",
                        "content": "Managed by spec2linear",
                        "status": {"id": "status-1", "name": "Planned"},
                    }
                }
            }
        if "query ProjectMetadata" in query:
            return {
                "project": {
                    "id": "project-1",
                    "name": "Short Link Service",
                    "url": "https://linear.app/example/project/short-link-service",
                    "description": "Build service",
                    "priority": 2,
                    "content": "Managed by spec2linear",
                    "status": {"id": "status-1", "name": "Planned", "type": "planned"},
                    "teams": {"nodes": [{"id": "team-1", "key": "CORE", "name": "Core"}]},
                }
            }
        if "query ProjectMilestonesSnapshot" in query:
            return {
                "project": {
                    "id": "project-1",
                    "projectMilestones": {"nodes": list(self._project_milestones)},
                }
            }
        if "query ProjectIssueMetadataSnapshot" in query:
            return {"project": {"id": "project-1", "issues": {"nodes": []}}}
        if "query IssueRelationsSnapshot" in query:
            issue_id = str((variables or {})["id"])
            return {
                "issue": {
                    "id": issue_id,
                    "relations": {
                        "nodes": list(self._issue_relations.get(issue_id, [])),
                    },
                }
            }
        if "mutation WorkflowStateCreate" in query:
            return {
                "workflowStateCreate": {
                    "workflowState": {
                        "id": "state-new",
                        "name": str((variables or {})["input"]["name"]),
                        "type": str((variables or {})["input"]["type"]),
                        "color": str((variables or {})["input"]["color"]),
                    }
                }
            }
        if "mutation ProjectMilestoneUpdate" in query:
            return {
                "projectMilestoneUpdate": {
                    "projectMilestone": {
                        "id": str((variables or {})["id"]),
                        "name": str((variables or {})["input"]["name"]),
                        "description": str((variables or {})["input"]["description"]),
                        "targetDate": (variables or {})["input"].get("targetDate"),
                        "sortOrder": float((variables or {})["input"]["sortOrder"]),
                    }
                }
            }
        if "mutation IssueCreate" in query:
            return {
                "issueCreate": {
                    "issue": {
                        "id": "issue-created",
                        "identifier": "CORE-100",
                        "url": "https://linear.app/example/issue/CORE-100",
                        "parent": None,
                        "projectMilestone": None,
                    }
                }
            }
        if "mutation IssueUpdate" in query:
            issue_id = str((variables or {})["id"])
            milestone_id = (variables or {})["input"].get("projectMilestoneId")
            parent_id = (variables or {})["input"].get("parentId")
            return {
                "issueUpdate": {
                    "issue": {
                        "id": issue_id,
                        "identifier": f"CORE-{issue_id.split('-')[-1]}",
                        "url": f"https://linear.app/example/issue/{issue_id}",
                        "parent": None if parent_id is None else {"id": str(parent_id)},
                        "projectMilestone": (
                            None
                            if milestone_id is None
                            else {"id": str(milestone_id)}
                        ),
                    }
                }
            }
        raise AssertionError(f"Unexpected GraphQL query: {query}")


class _PagingLinearClient:
    def __init__(self, *, pages_by_query: dict[str, list[dict[str, object]]]) -> None:
        self._pages_by_query = {key: list(value) for key, value in pages_by_query.items()}
        self.calls: list[tuple[str, dict[str, object]]] = []

    def execute(
        self,
        query: str,
        variables: dict[str, object] | None = None,
    ) -> dict[str, object]:
        self.calls.append((query, variables or {}))
        for marker, pages in self._pages_by_query.items():
            if marker in query:
                if not pages:
                    raise AssertionError(f"No pages left for query marker: {marker}")
                return pages.pop(0)
        raise AssertionError(f"Unexpected GraphQL query: {query}")


def _workspace_snapshot(
    *,
    include_status: bool,
) -> dict[str, object]:
    statuses = [{"id": "status-1", "name": "Planned", "type": "planned"}]
    if not include_status:
        statuses = []
    return {
        "teams": {
            "nodes": [
                {
                    "id": "team-1",
                    "key": "CORE",
                    "name": "Core",
                    "states": {
                        "nodes": [
                            {
                                "id": "state-1",
                                "name": "Todo",
                                "type": "unstarted",
                                "color": "#000000",
                            },
                            {
                                "id": "state-2",
                                "name": "Backlog",
                                "type": "backlog",
                                "color": "#111111",
                            },
                            {
                                "id": "state-3",
                                "name": "Human Review",
                                "type": "started",
                                "color": "#222222",
                            },
                        ]
                    },
                }
            ]
        },
        "projectStatuses": {"nodes": statuses},
    }


def _project_plan() -> ProjectPlanV1:
    return ProjectPlanV1(
        run_id="run-1",
        import_key="import-1",
        spec_sha256="sha",
        source_spec_path="spec.md",
        requirements=_requirements(),
        project=ProjectPlanProject(
            title="Short Link Service",
            summary="Build service",
            description_md="## Purpose\nBuild service\n\n## Scope In\nAPI\n\n## Scope Out\nUI\n\n## Key Interfaces\nHTTP\n\n## Delivery Notes\nNotes",
            team_key="CORE",
            priority=2,
            status_name="Planned",
            tags=[],
        ),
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
            project_slug="short-link-service",
            active_states=["Todo", "In Progress"],
            handoff_state="Human Review",
            eligible_leaf_issue_ids=[],
        ),
    )


def _project_plan_with_milestone() -> ProjectPlanV1:
    plan = _project_plan()
    return plan.model_copy(
        update={
            "milestones": [
                ProjectPlanMilestone(
                    temp_id="M1",
                    name="Phase 1",
                    goal="Ship phase 1",
                    description_md="Milestone description",
                    order=1,
                )
            ]
        }
    )


def _project_plan_with_dependency() -> ProjectPlanV1:
    plan = _project_plan()
    return plan.model_copy(
        update={
            "issues": [
                ProjectPlanIssue(
                    temp_id="TASK1",
                    kind="task",
                    title="Task 1",
                    description_md="Task 1 description",
                    state_name="Todo",
                    priority=1,
                    labels=[],
                    order=1,
                    deliverable="Task 1 deliverable",
                    acceptance_criteria=["done"],
                    validation_steps=["pytest"],
                    done_when="done",
                    agent_executable=True,
                    symphony_ready=True,
                    repo_paths=["apps/task1.py"],
                ),
                ProjectPlanIssue(
                    temp_id="TASK2",
                    kind="task",
                    title="Task 2",
                    description_md="Task 2 description",
                    state_name="Todo",
                    priority=1,
                    labels=[],
                    dependencies=["TASK1"],
                    order=2,
                    deliverable="Task 2 deliverable",
                    acceptance_criteria=["done"],
                    validation_steps=["pytest"],
                    done_when="done",
                    agent_executable=True,
                    symphony_ready=True,
                    repo_paths=["apps/task2.py"],
                ),
            ]
        }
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
