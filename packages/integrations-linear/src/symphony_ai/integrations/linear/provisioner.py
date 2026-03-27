from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from symphony_ai.contracts.spec2linear.manifest import LinearMappingEntity, LinearMappingV1
from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanIssue, ProjectPlanV1
from symphony_ai.shared.errors import InputError, LinearGraphQLError, Spec2LinearError

from .documents import (
    ISSUE_RELATIONS_SNAPSHOT_QUERY,
    ISSUE_CREATE_MUTATION,
    ISSUE_LABEL_CREATE_MUTATION,
    ISSUE_RELATION_CREATE_MUTATION,
    ISSUE_UPDATE_MUTATION,
    PROJECT_ISSUE_METADATA_SNAPSHOT_QUERY,
    PROJECT_METADATA_QUERY,
    PROJECT_MILESTONES_SNAPSHOT_QUERY,
    PROJECT_CREATE_MUTATION,
    PROJECT_MILESTONE_CREATE_MUTATION,
    PROJECT_MILESTONE_UPDATE_MUTATION,
    TEAM_LABELS_QUERY,
    TEAM_PROJECTS_QUERY,
    PROJECT_UPDATE_MUTATION,
    WORKFLOW_STATE_CREATE_MUTATION,
    WORKSPACE_SNAPSHOT_QUERY,
)
from .pagination import fetch_paginated_root_connection
from .resolver import (
    attach_metadata,
    infer_state_type,
    parse_metadata,
    payload_sha256,
    project_slug_from_url,
    resolve_project_status_id,
    resolve_team,
    stable_color,
)
from .transport import LinearGraphQLClient


@dataclass(frozen=True, slots=True)
class ProvisioningProgress:
    event: str
    phase_name: str
    entity: LinearMappingEntity
    project_linear_id: str | None = None
    project_slug: str | None = None


ProgressCallback = Callable[[ProvisioningProgress, LinearMappingV1], None]


class LinearProvisioner:
    def __init__(
        self,
        client: LinearGraphQLClient,
        *,
        create_missing_labels: bool = True,
        allow_state_create: bool = True,
    ) -> None:
        self._client = client
        self._create_missing_labels = create_missing_labels
        self._allow_state_create = allow_state_create

    def apply(
        self,
        project_plan: ProjectPlanV1,
        existing_mapping: LinearMappingV1 | None = None,
        *,
        on_progress: ProgressCallback | None = None,
        issue_temp_ids: set[str] | None = None,
        relation_temp_ids: set[str] | None = None,
        skip_unchanged_project: bool = False,
        skip_unchanged_milestones: bool = False,
    ) -> LinearMappingV1:
        workspace = self._client.execute(WORKSPACE_SNAPSHOT_QUERY)
        team = resolve_team(workspace, project_plan.project.team_key)
        status_id = resolve_project_status_id(
            workspace,
            project_plan.project.status_name,
        )

        state_names = {
            project_plan.symphony.handoff_state,
            *project_plan.symphony.active_states,
            *[issue.state_name for issue in project_plan.issues],
        }
        state_mapping = self._ensure_states(team, state_names)

        label_names = {
            label for issue in project_plan.issues for label in issue.labels
        }
        label_mapping = self._ensure_issue_labels(team, label_names)

        scoped_resume = any(
            value
            for value in (
                issue_temp_ids is not None,
                relation_temp_ids is not None,
                skip_unchanged_project,
                skip_unchanged_milestones,
            )
        )
        entities: dict[tuple[str, str], LinearMappingEntity] = (
            self._seed_existing_entities(existing_mapping)
            if scoped_resume and existing_mapping is not None
            else {}
        )

        current_project, project_event = self._fetch_existing_project(
            project_plan=project_plan,
            team=team,
            mapping=existing_mapping,
        )
        project_entity_payload_hash = self._project_entity_payload_hash(project_plan)
        if (
            skip_unchanged_project
            and current_project is not None
            and self._can_reuse_project_entity(
                project_plan=project_plan,
                existing_mapping=existing_mapping,
                expected_payload_sha256=project_entity_payload_hash,
            )
        ):
            project_record = current_project
            project_event = "adopted"
        else:
            project_record, project_event = self._upsert_project(
                project_plan=project_plan,
                team=team,
                project_status_id=status_id,
                current_project=current_project,
                current_project_event=project_event,
            )
        project_id = str(project_record["id"])
        project_temp_id = project_plan.symphony.project_slug or project_plan.project.title
        project_slug = project_slug_from_url(str(project_record.get("url") or ""))
        project_entity = LinearMappingEntity(
            entity_type="project",
            temp_id=project_temp_id,
            linear_id=project_id,
            payload_sha256=project_entity_payload_hash,
            phase_name="apply.project",
        )
        entities[(project_entity.entity_type, project_entity.temp_id)] = project_entity
        self._emit_progress(
            project_plan=project_plan,
            entities=entities,
            progress=ProvisioningProgress(
                event=project_event,
                phase_name="apply.project",
                entity=project_entity,
                project_linear_id=project_id,
                project_slug=project_slug or project_plan.symphony.project_slug,
                ),
            on_progress=on_progress,
        )

        milestone_mapping = self._upsert_milestones(
            project_plan=project_plan,
            project_id=project_id,
            project_snapshot=(
                None
                if (
                    skip_unchanged_milestones
                    and self._can_reuse_milestones(
                        project_plan=project_plan,
                        project_id=project_id,
                        existing_mapping=existing_mapping,
                    )
                )
                else self._fetch_project_milestones_snapshot(project_id)
            ),
            existing_mapping=existing_mapping,
            entities=entities,
            project_slug=project_slug or project_plan.symphony.project_slug,
            on_progress=on_progress,
            skip_unchanged=skip_unchanged_milestones,
        )

        issue_mapping = self._upsert_issues(
            project_plan=project_plan,
            project_id=project_id,
            team_id=str(team["id"]),
            state_mapping=state_mapping,
            label_mapping=label_mapping,
            milestone_mapping=milestone_mapping,
            project_snapshot=(
                None
                if issue_temp_ids is not None
                else self._fetch_project_issue_metadata_snapshot(project_id)
            ),
            existing_mapping=existing_mapping,
            entities=entities,
            project_slug=project_slug or project_plan.symphony.project_slug,
            on_progress=on_progress,
            selected_issue_temp_ids=issue_temp_ids,
        )

        if relation_temp_ids is None or relation_temp_ids:
            snapshot = self._fetch_existing_issue_relations(
                project_plan=project_plan,
                issue_mapping=issue_mapping,
                relation_temp_ids=relation_temp_ids,
            )
            self._upsert_relations(
                project_plan=project_plan,
                issue_mapping=issue_mapping,
                project_snapshot=snapshot,
                entities=entities,
                project_slug=project_slug or project_plan.symphony.project_slug,
                on_progress=on_progress,
                selected_relation_temp_ids=relation_temp_ids,
            )

        return LinearMappingV1(
            run_id=project_plan.run_id,
            import_key=project_plan.import_key,
            project_slug=project_slug or project_plan.symphony.project_slug,
            entities=[
                entities[key]
                for key in sorted(entities, key=lambda item: (item[0], item[1]))
            ],
        )

    def _emit_progress(
        self,
        *,
        project_plan: ProjectPlanV1,
        entities: dict[tuple[str, str], LinearMappingEntity],
        progress: ProvisioningProgress,
        on_progress: ProgressCallback | None,
    ) -> None:
        if on_progress is None:
            return
        on_progress(
            progress,
            LinearMappingV1(
                run_id=project_plan.run_id,
                import_key=project_plan.import_key,
                project_slug=progress.project_slug or project_plan.symphony.project_slug,
                entities=[
                    entities[key]
                    for key in sorted(entities, key=lambda item: (item[0], item[1]))
                ],
            ),
        )

    def get_client_stats(self) -> dict[str, Any]:
        return self._client.stats()

    def ensure_workspace_setup(
        self,
        *,
        team: dict[str, Any],
        state_names: set[str],
        label_names: set[str],
    ) -> dict[str, Any]:
        state_mapping = self._ensure_states(team, state_names)
        label_mapping = self._ensure_issue_labels(team, label_names)
        return {
            "state_names": sorted(state_mapping),
            "label_names": sorted(label_mapping),
        }

    def _ensure_states(
        self,
        team: dict[str, Any],
        state_names: set[str],
    ) -> dict[str, dict[str, Any]]:
        mapping = {
            str(state["name"]): {
                "linear_id": str(state["id"]),
                "type": str(state["type"]),
                "color": str(state["color"]),
            }
            for state in team.get("states", {}).get("nodes", [])
        }
        for name in sorted(state_names):
            if name in mapping:
                continue
            if not self._allow_state_create:
                raise InputError(
                    f"Linear workflow state is missing and auto-create is disabled: {name}"
                )
            payload = self._client.execute(
                WORKFLOW_STATE_CREATE_MUTATION,
                {
                    "input": {
                        "name": name,
                        "type": infer_state_type(name),
                        "color": stable_color(name),
                        "teamId": str(team["id"]),
                    }
                },
            )
            state = payload["workflowStateCreate"]["workflowState"]
            mapping[name] = {
                "linear_id": str(state["id"]),
                "type": str(state["type"]),
                "color": str(state["color"]),
            }
        return mapping

    def _ensure_issue_labels(
        self,
        team: dict[str, Any],
        label_names: set[str],
    ) -> dict[str, dict[str, Any]]:
        mapping = self._fetch_issue_label_mapping(team)
        for name in sorted(label_names):
            if name in mapping:
                continue
            if not self._create_missing_labels:
                raise InputError(f"Linear label is missing and auto-create is disabled: {name}")
            try:
                payload = self._client.execute(
                    ISSUE_LABEL_CREATE_MUTATION,
                    {
                        "input": {
                            "name": name,
                            "color": stable_color(name),
                            "description": f"Managed by spec2linear for label {name}.",
                            "teamId": str(team["id"]),
                        }
                    }
                )
            except LinearGraphQLError as exc:
                if not _is_duplicate_label_error(exc):
                    raise
                refreshed_mapping = self._fetch_issue_label_mapping(team)
                if name in refreshed_mapping:
                    mapping = refreshed_mapping
                    continue
                raise
            label = payload["issueLabelCreate"]["issueLabel"]
            mapping[name] = {
                "linear_id": str(label["id"]),
                "color": str(label["color"]),
            }
        return mapping

    def _build_issue_label_mapping(
        self,
        labels: list[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        return {
            str(label["name"]): {
                "linear_id": str(label["id"]),
                "color": str(label["color"]),
            }
            for label in labels
        }

    def _fetch_issue_label_mapping(
        self,
        team: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        team_payload = fetch_paginated_root_connection(
            self._client,
            TEAM_LABELS_QUERY,
            root_key="team",
            connection_key="labels",
            variables={"teamId": str(team["id"])},
        )
        if not isinstance(team_payload, dict):
            return {}
        return self._build_issue_label_mapping(
            [
                label
                for label in team_payload.get("labels", {}).get("nodes", [])
                if isinstance(label, dict)
            ]
        )

    def _fetch_existing_project(
        self,
        *,
        project_plan: ProjectPlanV1,
        team: dict[str, Any],
        mapping: LinearMappingV1 | None,
    ) -> tuple[dict[str, Any] | None, str]:
        if mapping is not None:
            project_entity = next(
                (entity for entity in mapping.entities if entity.entity_type == "project"),
                None,
            )
            if project_entity is not None:
                snapshot = self._fetch_project_lookup(project_entity.linear_id)
                if snapshot is not None:
                    return snapshot, "adopted"

        try:
            candidates = self._fetch_team_projects(str(team["id"]))
        except Spec2LinearError as exc:
            if _is_query_too_complex(exc):
                return None, "created"
            raise
        import_matches = [
            project
            for project in candidates
            if parse_metadata(str(project.get("content") or "")).get("import_key")
            == project_plan.import_key
        ]
        if len(import_matches) == 1:
            return import_matches[0], "adopted"
        if len(import_matches) > 1:
            raise InputError(
                f"Multiple Linear projects found for import_key `{project_plan.import_key}`."
            )

        return None, "created"

    def _upsert_project(
        self,
        *,
        project_plan: ProjectPlanV1,
        team: dict[str, Any],
        project_status_id: str,
        current_project: dict[str, Any] | None,
        current_project_event: str,
    ) -> tuple[dict[str, Any], str]:
        content = attach_metadata(
            project_plan.project.description_md,
            {
                "entity": "project",
                "import_key": project_plan.import_key,
                "project_slug": project_plan.symphony.project_slug,
            },
        )
        input_payload: dict[str, Any] = {
            "name": project_plan.project.title,
            "description": project_plan.project.summary,
            "content": content,
            "teamIds": [str(team["id"])],
            "priority": project_plan.project.priority,
            "statusId": project_status_id,
        }

        if current_project is None:
            payload = self._client.execute(
                PROJECT_CREATE_MUTATION,
                {"input": input_payload},
            )
            project = payload["projectCreate"]["project"]
            if project is None:
                raise Spec2LinearError("Linear projectCreate returned no project.")
            return project, "created"

        payload = self._client.execute(
            PROJECT_UPDATE_MUTATION,
            {
                "id": str(current_project["id"]),
                "input": input_payload,
            },
        )
        project = payload["projectUpdate"]["project"]
        if project is None:
            raise Spec2LinearError("Linear projectUpdate returned no project.")
        return project, "updated" if current_project_event == "updated" else current_project_event

    def _upsert_milestones(
        self,
        *,
        project_plan: ProjectPlanV1,
        project_id: str,
        project_snapshot: dict[str, Any] | None,
        existing_mapping: LinearMappingV1 | None,
        entities: dict[tuple[str, str], LinearMappingEntity],
        project_slug: str | None,
        on_progress: ProgressCallback | None,
        skip_unchanged: bool = False,
    ) -> dict[str, dict[str, Any]]:
        if (
            skip_unchanged
            and project_snapshot is None
            and existing_mapping is not None
            and self._can_reuse_milestones(
                project_plan=project_plan,
                project_id=project_id,
                existing_mapping=existing_mapping,
            )
        ):
            return self._build_existing_milestone_mapping(existing_mapping)
        existing_by_temp_id: dict[str, dict[str, Any]] = {}
        for milestone in (project_snapshot or {}).get("projectMilestones", {}).get(
            "nodes", []
        ):
            metadata = parse_metadata(str(milestone.get("description") or ""))
            temp_id = metadata.get("temp_id")
            if isinstance(temp_id, str):
                existing_by_temp_id[temp_id] = milestone

        mapping: dict[str, dict[str, Any]] = {}
        for milestone in sorted(project_plan.milestones, key=lambda item: item.order):
            description = attach_metadata(
                milestone.description_md,
                {
                    "entity": "milestone",
                    "import_key": project_plan.import_key,
                    "temp_id": milestone.temp_id,
                },
            )
            payload_data = {
                "name": milestone.name,
                "description": description,
                "sortOrder": float(milestone.order),
                "projectId": project_id,
            }
            if milestone.target_date:
                payload_data["targetDate"] = milestone.target_date
            existing = existing_by_temp_id.get(milestone.temp_id)
            if existing is None:
                payload = self._client.execute(
                    PROJECT_MILESTONE_CREATE_MUTATION,
                    {"input": payload_data},
                )
                record = payload["projectMilestoneCreate"]["projectMilestone"]
                event = "created"
            else:
                payload = self._client.execute(
                    PROJECT_MILESTONE_UPDATE_MUTATION,
                    {
                        "id": str(existing["id"]),
                        "input": payload_data,
                    },
                )
                record = payload["projectMilestoneUpdate"]["projectMilestone"]
                event = "adopted"
            mapping[milestone.temp_id] = {
                "linear_id": str(record["id"]),
                "payload": payload_data,
            }
            entity = LinearMappingEntity(
                entity_type="milestone",
                temp_id=milestone.temp_id,
                linear_id=str(record["id"]),
                payload_sha256=payload_sha256(payload_data),
                phase_name="apply.milestones",
            )
            entities[(entity.entity_type, entity.temp_id)] = entity
            self._emit_progress(
                project_plan=project_plan,
                entities=entities,
                progress=ProvisioningProgress(
                    event=event,
                    phase_name="apply.milestones",
                    entity=entity,
                    project_linear_id=project_id,
                    project_slug=project_slug,
                ),
                on_progress=on_progress,
            )
        return mapping

    def _upsert_issues(
        self,
        *,
        project_plan: ProjectPlanV1,
        project_id: str,
        team_id: str,
        state_mapping: dict[str, dict[str, Any]],
        label_mapping: dict[str, dict[str, Any]],
        milestone_mapping: dict[str, dict[str, Any]],
        project_snapshot: dict[str, Any] | None,
        existing_mapping: LinearMappingV1 | None,
        entities: dict[tuple[str, str], LinearMappingEntity],
        project_slug: str | None,
        on_progress: ProgressCallback | None,
        selected_issue_temp_ids: set[str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        existing_by_temp_id: dict[str, dict[str, Any]] = {}
        for issue in (project_snapshot or {}).get("issues", {}).get("nodes", []):
            metadata = parse_metadata(str(issue.get("description") or ""))
            temp_id = metadata.get("temp_id")
            if isinstance(temp_id, str):
                existing_by_temp_id[temp_id] = issue
        if selected_issue_temp_ids is not None and existing_mapping is not None:
            for entity in existing_mapping.entities:
                if (
                    entity.entity_type == "issue"
                    and entity.temp_id in selected_issue_temp_ids
                    and entity.temp_id not in existing_by_temp_id
                ):
                    existing_by_temp_id[entity.temp_id] = {"id": entity.linear_id}

        milestone_order = {item.temp_id: item.order for item in project_plan.milestones}
        ordered_issues = sorted(
            project_plan.issues,
            key=lambda item: (
                0 if item.parent_temp_id is None else 1,
                milestone_order.get(item.milestone_ref or "", 0),
                item.order,
                item.temp_id,
            ),
        )
        if selected_issue_temp_ids is not None:
            ordered_issues = [
                issue for issue in ordered_issues if issue.temp_id in selected_issue_temp_ids
            ]

        mapping: dict[str, dict[str, Any]] = (
            self._build_existing_issue_mapping(existing_mapping)
            if selected_issue_temp_ids is not None and existing_mapping is not None
            else {}
        )
        for issue in ordered_issues:
            payload_data = self._issue_input_payload(
                issue=issue,
                import_key=project_plan.import_key,
                project_id=project_id,
                team_id=team_id,
                state_mapping=state_mapping,
                label_mapping=label_mapping,
                milestone_mapping=milestone_mapping,
                issue_mapping=mapping,
            )
            existing = existing_by_temp_id.get(issue.temp_id)
            if existing is None:
                payload = self._client.execute(
                    ISSUE_CREATE_MUTATION,
                    {"input": payload_data},
                )
                record = payload["issueCreate"]["issue"]
                event = "created"
            else:
                update_payload = {key: value for key, value in payload_data.items() if key != "teamId"}
                payload = self._client.execute(
                    ISSUE_UPDATE_MUTATION,
                    {"id": str(existing["id"]), "input": update_payload},
                )
                record = payload["issueUpdate"]["issue"]
                event = "updated" if selected_issue_temp_ids is not None else "adopted"

            mapping[issue.temp_id] = {
                "linear_id": str(record["id"]),
                "identifier": str(record["identifier"]),
                "url": str(record["url"]),
                "parent_linear_id": (
                    None if record.get("parent") is None else str(record["parent"]["id"])
                ),
                "milestone_linear_id": (
                    None
                    if record.get("projectMilestone") is None
                    else str(record["projectMilestone"]["id"])
                ),
                "payload": payload_data,
            }
            entity = LinearMappingEntity(
                entity_type="issue",
                temp_id=issue.temp_id,
                linear_id=str(record["id"]),
                payload_sha256=payload_sha256(payload_data),
                phase_name="apply.issues",
            )
            entities[(entity.entity_type, entity.temp_id)] = entity
            self._emit_progress(
                project_plan=project_plan,
                entities=entities,
                progress=ProvisioningProgress(
                    event=event,
                    phase_name="apply.issues",
                    entity=entity,
                    project_linear_id=project_id,
                    project_slug=project_slug,
                ),
                on_progress=on_progress,
            )
        return mapping

    def _issue_input_payload(
        self,
        *,
        issue: ProjectPlanIssue,
        import_key: str,
        project_id: str,
        team_id: str,
        state_mapping: dict[str, dict[str, Any]],
        label_mapping: dict[str, dict[str, Any]],
        milestone_mapping: dict[str, dict[str, Any]],
        issue_mapping: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        parent_id = None
        if issue.parent_temp_id:
            parent_id = issue_mapping[issue.parent_temp_id]["linear_id"]
        payload: dict[str, Any] = {
            "title": issue.title,
            "description": attach_metadata(
                issue.description_md,
                {
                    "entity": "issue",
                    "import_key": import_key,
                    "temp_id": issue.temp_id,
                    "kind": issue.kind,
                },
            ),
            "teamId": team_id,
            "projectId": project_id,
            "stateId": state_mapping[issue.state_name]["linear_id"],
            "labelIds": [label_mapping[name]["linear_id"] for name in issue.labels],
            "priority": issue.priority,
        }
        if issue.milestone_ref:
            payload["projectMilestoneId"] = milestone_mapping[issue.milestone_ref][
                "linear_id"
            ]
        if parent_id:
            payload["parentId"] = parent_id
        return payload

    def _upsert_relations(
        self,
        *,
        project_plan: ProjectPlanV1,
        issue_mapping: dict[str, dict[str, Any]],
        project_snapshot: dict[str, Any] | None,
        entities: dict[tuple[str, str], LinearMappingEntity],
        project_slug: str | None,
        on_progress: ProgressCallback | None,
        selected_relation_temp_ids: set[str] | None = None,
    ) -> None:
        existing_relations = {
            (
                str(issue["id"]),
                str(relation["relatedIssue"]["id"]),
                str(relation["type"]),
            ): str(relation["id"])
            for issue in (project_snapshot or {}).get("issues", {}).get("nodes", [])
            for relation in issue.get("relations", {}).get("nodes", [])
        }

        for issue in project_plan.issues:
            if issue.kind not in {"task", "review"}:
                continue
            for dependency in issue.dependencies:
                temp_id = f"{dependency}->{issue.temp_id}"
                if (
                    selected_relation_temp_ids is not None
                    and temp_id not in selected_relation_temp_ids
                ):
                    continue
                source_linear_id = issue_mapping[dependency]["linear_id"]
                target_linear_id = issue_mapping[issue.temp_id]["linear_id"]
                key = (source_linear_id, target_linear_id, "blocks")
                relation_id = existing_relations.get(key)
                if relation_id is None:
                    payload = self._client.execute(
                        ISSUE_RELATION_CREATE_MUTATION,
                        {
                            "input": {
                                "type": "blocks",
                                "issueId": source_linear_id,
                                "relatedIssueId": target_linear_id,
                            }
                        },
                    )
                    relation_id = str(
                        payload["issueRelationCreate"]["issueRelation"]["id"]
                    )
                    event = "created"
                else:
                    event = "adopted"
                entity = LinearMappingEntity(
                    entity_type="relation",
                    temp_id=temp_id,
                    linear_id=relation_id,
                    payload_sha256=payload_sha256(
                        {
                            "source_temp_id": dependency,
                            "target_temp_id": issue.temp_id,
                        }
                    ),
                    phase_name="apply.relations",
                )
                entities[(entity.entity_type, entity.temp_id)] = entity
                self._emit_progress(
                    project_plan=project_plan,
                    entities=entities,
                    progress=ProvisioningProgress(
                        event=event,
                        phase_name="apply.relations",
                        entity=entity,
                        project_linear_id=None,
                        project_slug=project_slug,
                    ),
                    on_progress=on_progress,
                )

    def _fetch_project_lookup(self, project_id: str) -> dict[str, Any] | None:
        payload = self._client.execute(PROJECT_METADATA_QUERY, {"id": project_id})
        return payload.get("project")

    def _fetch_project_milestones_snapshot(
        self,
        project_id: str,
    ) -> dict[str, Any] | None:
        return fetch_paginated_root_connection(
            self._client,
            PROJECT_MILESTONES_SNAPSHOT_QUERY,
            root_key="project",
            connection_key="projectMilestones",
            variables={"id": project_id},
        )

    def _fetch_project_issue_metadata_snapshot(
        self,
        project_id: str,
    ) -> dict[str, Any] | None:
        return fetch_paginated_root_connection(
            self._client,
            PROJECT_ISSUE_METADATA_SNAPSHOT_QUERY,
            root_key="project",
            connection_key="issues",
            variables={"id": project_id},
        )

    def _fetch_existing_issue_relations(
        self,
        *,
        project_plan: ProjectPlanV1,
        issue_mapping: dict[str, dict[str, Any]],
        relation_temp_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        source_issue_ids = sorted(
            {
                issue_mapping[dependency]["linear_id"]
                for issue in project_plan.issues
                if issue.kind in {"task", "review"}
                for dependency in issue.dependencies
                if (
                    relation_temp_ids is None
                    or f"{dependency}->{issue.temp_id}" in relation_temp_ids
                )
            }
        )
        issue_nodes: list[dict[str, Any]] = []
        for issue_id in source_issue_ids:
            issue = fetch_paginated_root_connection(
                self._client,
                ISSUE_RELATIONS_SNAPSHOT_QUERY,
                root_key="issue",
                connection_key="relations",
                variables={"id": issue_id},
            )
            if isinstance(issue, dict):
                issue_nodes.append(issue)
        return {"issues": {"nodes": issue_nodes}}

    def _fetch_team_projects(self, team_id: str) -> list[dict[str, Any]]:
        team = fetch_paginated_root_connection(
            self._client,
            TEAM_PROJECTS_QUERY,
            root_key="team",
            connection_key="projects",
            variables={"teamId": team_id},
        )
        if not isinstance(team, dict):
            return []
        return [
            node
            for node in team.get("projects", {}).get("nodes", [])
            if isinstance(node, dict)
        ]

    def _seed_existing_entities(
        self,
        mapping: LinearMappingV1,
    ) -> dict[tuple[str, str], LinearMappingEntity]:
        return {
            (entity.entity_type, entity.temp_id): entity
            for entity in mapping.entities
        }

    def _project_entity_payload_hash(
        self,
        project_plan: ProjectPlanV1,
    ) -> str:
        return payload_sha256(
            {
                "title": project_plan.project.title,
                "summary": project_plan.project.summary,
                "description_md": project_plan.project.description_md,
                "status_name": project_plan.project.status_name,
            }
        )

    def _can_reuse_project_entity(
        self,
        *,
        project_plan: ProjectPlanV1,
        existing_mapping: LinearMappingV1 | None,
        expected_payload_sha256: str,
    ) -> bool:
        if existing_mapping is None:
            return False
        project_temp_id = project_plan.symphony.project_slug or project_plan.project.title
        project_entity = next(
            (
                entity
                for entity in existing_mapping.entities
                if entity.entity_type == "project" and entity.temp_id == project_temp_id
            ),
            None,
        )
        return (
            project_entity is not None
            and project_entity.payload_sha256 == expected_payload_sha256
        )

    def _build_existing_milestone_mapping(
        self,
        existing_mapping: LinearMappingV1,
    ) -> dict[str, dict[str, Any]]:
        return {
            entity.temp_id: {"linear_id": entity.linear_id}
            for entity in existing_mapping.entities
            if entity.entity_type == "milestone"
        }

    def _can_reuse_milestones(
        self,
        *,
        project_plan: ProjectPlanV1,
        project_id: str,
        existing_mapping: LinearMappingV1 | None,
    ) -> bool:
        if existing_mapping is None:
            return False
        milestone_entities = {
            entity.temp_id: entity
            for entity in existing_mapping.entities
            if entity.entity_type == "milestone"
        }
        for milestone in project_plan.milestones:
            entity = milestone_entities.get(milestone.temp_id)
            if entity is None:
                return False
            payload_data = {
                "name": milestone.name,
                "description": attach_metadata(
                    milestone.description_md,
                    {
                        "entity": "milestone",
                        "import_key": project_plan.import_key,
                        "temp_id": milestone.temp_id,
                    },
                ),
                "sortOrder": float(milestone.order),
                "projectId": project_id,
            }
            if milestone.target_date:
                payload_data["targetDate"] = milestone.target_date
            if entity.payload_sha256 != payload_sha256(payload_data):
                return False
        return True

    def _build_existing_issue_mapping(
        self,
        existing_mapping: LinearMappingV1 | None,
    ) -> dict[str, dict[str, Any]]:
        if existing_mapping is None:
            return {}
        return {
            entity.temp_id: {"linear_id": entity.linear_id}
            for entity in existing_mapping.entities
            if entity.entity_type == "issue"
        }


def _is_query_too_complex(exc: Spec2LinearError) -> bool:
    return "query too complex" in exc.message.lower()


def _is_duplicate_label_error(exc: LinearGraphQLError) -> bool:
    return "duplicate label name" in exc.message.lower()
