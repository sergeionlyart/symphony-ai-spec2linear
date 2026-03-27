from __future__ import annotations

import re
from typing import Any

from symphony_ai.contracts.spec2linear.manifest import LinearMappingV1
from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanV1

from .documents import (
    ISSUE_RELATIONS_SNAPSHOT_QUERY,
    PROJECT_ISSUE_DETAILS_SNAPSHOT_QUERY,
    PROJECT_METADATA_QUERY,
    PROJECT_MILESTONES_SNAPSHOT_QUERY,
)
from .pagination import fetch_paginated_root_connection
from .resolver import attach_metadata, parse_metadata, project_slug_from_url
from .transport import LinearGraphQLClient


OWNERSHIP_POLICY = {
    "spec2linear_managed": {
        "project": ["name", "description", "content", "priority", "status_name"],
        "milestone": ["name", "description", "target_date", "sort_order"],
        "issue": [
            "title",
            "description",
            "priority",
            "state_name",
            "labels",
            "parent",
            "milestone",
            "dependency_graph",
        ],
    },
    "human_owned": [
        "assignee",
        "cycle",
        "comments",
        "subscribers",
        "attachments",
        "estimates",
    ],
}


class LinearVerifier:
    def __init__(self, client: LinearGraphQLClient) -> None:
        self._client = client

    def get_client_stats(self) -> dict[str, Any]:
        return self._client.stats()

    def audit_managed_drift(
        self,
        project_plan: ProjectPlanV1,
        mapping: LinearMappingV1,
    ) -> dict[str, Any]:
        project_entity = next(
            (entity for entity in mapping.entities if entity.entity_type == "project"),
            None,
        )
        if project_entity is None:
            return {
                "is_valid": True,
                "checks": [],
                "findings": [],
                "ownership_policy": OWNERSHIP_POLICY,
            }
        snapshot = self._fetch_project_snapshot(project_entity.linear_id)
        if snapshot is None:
            return {
                "is_valid": False,
                "checks": [],
                "findings": [
                    {
                        "code": "project_not_found",
                        "message": (
                            f"Linear project not found for id {project_entity.linear_id}."
                        ),
                    }
                ],
                "ownership_policy": OWNERSHIP_POLICY,
            }

        checks: list[dict[str, Any]] = []
        findings: list[dict[str, Any]] = []
        diffs: list[dict[str, Any]] = []

        self._check_project(project_plan, mapping, snapshot, checks, findings, diffs)
        self._check_mapped_milestones(
            project_plan,
            mapping,
            snapshot,
            checks,
            findings,
            diffs,
        )
        self._check_mapped_issues(
            project_plan,
            mapping,
            snapshot,
            checks,
            findings,
            diffs,
        )
        for finding in findings:
            finding["ownership"] = "spec2linear-managed"
        for diff in diffs:
            diff["ownership"] = "spec2linear-managed"
        return {
            "is_valid": not findings,
            "checks": checks,
            "findings": findings,
            "diffs": diffs,
            "ownership_policy": OWNERSHIP_POLICY,
        }

    def verify_plan(
        self,
        project_plan: ProjectPlanV1,
        mapping: LinearMappingV1,
    ) -> dict[str, Any]:
        project_entity = next(
            (entity for entity in mapping.entities if entity.entity_type == "project"),
            None,
        )
        if project_entity is None:
            return {
                "is_valid": False,
                "checks": [],
                "findings": [
                    {
                        "code": "missing_project_mapping",
                        "message": "linear_mapping.json does not contain a project entity.",
                    }
                ],
                "diffs": [],
            }

        snapshot = self._fetch_project_snapshot(project_entity.linear_id)
        if snapshot is None:
            return {
                "is_valid": False,
                "checks": [],
                "findings": [
                    {
                        "code": "project_not_found",
                        "message": f"Linear project not found for id {project_entity.linear_id}.",
                    }
                ],
                "diffs": [],
            }

        findings: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        diffs: list[dict[str, Any]] = []

        self._check_project(project_plan, mapping, snapshot, checks, findings, diffs)
        self._check_milestones(project_plan, mapping, snapshot, checks, findings, diffs)
        self._check_issues(project_plan, mapping, snapshot, checks, findings, diffs)
        actual_relations = self._fetch_actual_relations(mapping)
        self._check_relations(mapping, actual_relations, checks, findings, diffs)
        self._check_mapping_completeness(project_plan, mapping, checks, findings, diffs)

        project_slug = project_slug_from_url(str(snapshot.get("url") or ""))
        recovery_hints = _build_recovery_hints(diffs)
        for finding in findings:
            if finding["code"] in {
                "project_mismatch",
                "milestone_mismatch",
                "issue_mismatch",
            }:
                finding["ownership"] = "spec2linear-managed"
        for diff in diffs:
            if str(diff.get("target", "")).split(":", maxsplit=1)[0] in {
                "project",
                "milestone",
                "issue",
            }:
                diff["ownership"] = "spec2linear-managed"
        return {
            "is_valid": not findings,
            "checks": checks,
            "findings": findings,
            "diffs": diffs,
            "recovery_hints": recovery_hints,
            "ownership_policy": OWNERSHIP_POLICY,
            "manifest_consistency": {
                "is_valid": None,
                "checks": [],
                "findings": [],
            },
            "project": {
                "linear_id": project_entity.linear_id,
                "url": snapshot["url"],
                "name": snapshot["name"],
                "slug": project_slug,
                "priority": int(snapshot.get("priority") or 0),
                "status_name": (
                    None
                    if snapshot.get("status") is None
                    else str(snapshot["status"]["name"])
                ),
            },
            "mapping_completeness": {
                "mapped_entity_count": len(mapping.entities),
                "expected_milestones": len(project_plan.milestones),
                "expected_issues": len(project_plan.issues),
            },
        }

    def _check_project(
        self,
        project_plan: ProjectPlanV1,
        mapping: LinearMappingV1,
        snapshot: dict[str, Any],
        checks: list[dict[str, Any]],
        findings: list[dict[str, Any]],
        diffs: list[dict[str, Any]],
    ) -> None:
        expected = {
            "name": project_plan.project.title,
            "description": project_plan.project.summary,
            "content": attach_metadata(
                project_plan.project.description_md,
                {
                    "entity": "project",
                    "import_key": project_plan.import_key,
                    "project_slug": project_plan.symphony.project_slug,
                },
            ),
            "priority": project_plan.project.priority,
            "status_name": project_plan.project.status_name,
            "slug": mapping.project_slug or project_plan.symphony.project_slug,
            "team_key": project_plan.project.team_key,
        }
        actual = {
            "name": str(snapshot["name"]),
            "description": str(snapshot.get("description") or ""),
            "content": str(snapshot.get("content") or ""),
            "priority": int(snapshot.get("priority") or 0),
            "status_name": (
                None if snapshot.get("status") is None else str(snapshot["status"]["name"])
            ),
            "slug": project_slug_from_url(str(snapshot.get("url") or "")),
            "team_key": next(
                (
                    str(node["key"])
                    for node in snapshot.get("teams", {}).get("nodes", [])
                    if str(node["key"]) == project_plan.project.team_key
                ),
                None,
            ),
        }
        expected_for_compare = dict(expected)
        actual_for_compare = dict(actual)
        expected_for_compare["content"] = _normalize_markdown(expected["content"])
        actual_for_compare["content"] = _normalize_markdown(actual["content"])
        for key, expected_value in expected.items():
            passed = actual_for_compare.get(key) == expected_for_compare.get(key)
            checks.append({"code": f"project:{key}", "passed": passed})
            if not passed:
                findings.append(
                    {
                        "code": "project_mismatch",
                        "message": f"Project field `{key}` does not match.",
                    }
                )
                diffs.append(
                    {
                        "target": "project",
                        "field": key,
                        "expected": expected_value,
                        "actual": actual.get(key),
                        "severity": "error",
                    }
                )

    def _check_milestones(
        self,
        project_plan: ProjectPlanV1,
        mapping: LinearMappingV1,
        snapshot: dict[str, Any],
        checks: list[dict[str, Any]],
        findings: list[dict[str, Any]],
        diffs: list[dict[str, Any]],
    ) -> None:
        milestone_entities = {
            entity.temp_id: entity
            for entity in mapping.entities
            if entity.entity_type == "milestone"
        }
        milestone_by_id = {
            node["id"]: node
            for node in snapshot.get("projectMilestones", {}).get("nodes", [])
        }
        for milestone in project_plan.milestones:
            entity = milestone_entities.get(milestone.temp_id)
            node = None if entity is None else milestone_by_id.get(entity.linear_id)
            metadata = {} if node is None else parse_metadata(str(node.get("description") or ""))
            expected = {
                "name": milestone.name,
                "description": attach_metadata(
                    milestone.description_md,
                    {
                        "entity": "milestone",
                        "import_key": project_plan.import_key,
                        "temp_id": milestone.temp_id,
                    },
                ),
                "target_date": milestone.target_date,
                "temp_id": milestone.temp_id,
            }
            actual = {
                "name": None if node is None else str(node["name"]),
                "description": None if node is None else str(node.get("description") or ""),
                "target_date": None if node is None else node.get("targetDate"),
                "temp_id": metadata.get("temp_id"),
            }
            expected_for_compare = dict(expected)
            actual_for_compare = dict(actual)
            expected_for_compare["description"] = _normalize_markdown(expected["description"])
            actual_for_compare["description"] = _normalize_markdown(actual["description"])
            passed = node is not None and expected_for_compare == actual_for_compare
            checks.append({"code": f"milestone:{milestone.temp_id}", "passed": passed})
            if not passed:
                findings.append(
                    {
                        "code": "milestone_mismatch",
                        "message": f"Milestone {milestone.temp_id} is missing or mismatched.",
                    }
                )
                diffs.append(
                    {
                        "target": f"milestone:{milestone.temp_id}",
                        "field": "payload",
                        "expected": expected,
                        "actual": actual,
                        "severity": "error",
                    }
                )

    def _check_issues(
        self,
        project_plan: ProjectPlanV1,
        mapping: LinearMappingV1,
        snapshot: dict[str, Any],
        checks: list[dict[str, Any]],
        findings: list[dict[str, Any]],
        diffs: list[dict[str, Any]],
    ) -> None:
        issue_entities = {
            entity.temp_id: entity
            for entity in mapping.entities
            if entity.entity_type == "issue"
        }
        issue_by_id = {
            node["id"]: node for node in snapshot.get("issues", {}).get("nodes", [])
        }
        for issue in project_plan.issues:
            entity = issue_entities.get(issue.temp_id)
            node = None if entity is None else issue_by_id.get(entity.linear_id)
            metadata = {} if node is None else parse_metadata(str(node.get("description") or ""))
            labels = (
                sorted(label["name"] for label in node.get("labels", {}).get("nodes", []))
                if node
                else []
            )
            parent_linear_id = None
            if issue.parent_temp_id:
                parent_entity = issue_entities.get(issue.parent_temp_id)
                if parent_entity is not None:
                    parent_linear_id = parent_entity.linear_id
            milestone_linear_id = None
            if issue.milestone_ref:
                milestone_entity = next(
                    (
                        item
                        for item in mapping.entities
                        if item.entity_type == "milestone"
                        and item.temp_id == issue.milestone_ref
                    ),
                    None,
                )
                if milestone_entity is not None:
                    milestone_linear_id = milestone_entity.linear_id
            expected = {
                "title": issue.title,
                "description": attach_metadata(
                    issue.description_md,
                    {
                        "entity": "issue",
                        "import_key": project_plan.import_key,
                        "temp_id": issue.temp_id,
                        "kind": issue.kind,
                    },
                ),
                "priority": issue.priority,
                "state_name": issue.state_name,
                "labels": sorted(issue.labels),
                "parent_linear_id": parent_linear_id,
                "milestone_linear_id": milestone_linear_id,
                "temp_id": issue.temp_id,
            }
            actual = {
                "title": None if node is None else str(node["title"]),
                "description": None if node is None else str(node.get("description") or ""),
                "priority": None if node is None else int(node.get("priority") or 0),
                "state_name": (
                    None if node is None else str(node["state"]["name"])
                ),
                "labels": labels,
                "parent_linear_id": (
                    None
                    if node is None or node.get("parent") is None
                    else str(node["parent"]["id"])
                ),
                "milestone_linear_id": (
                    None
                    if node is None or node.get("projectMilestone") is None
                    else str(node["projectMilestone"]["id"])
                ),
                "temp_id": metadata.get("temp_id"),
            }
            expected_for_compare = dict(expected)
            actual_for_compare = dict(actual)
            expected_for_compare["description"] = _normalize_markdown(expected["description"])
            actual_for_compare["description"] = _normalize_markdown(actual["description"])
            passed = node is not None and expected_for_compare == actual_for_compare
            checks.append({"code": f"issue:{issue.temp_id}", "passed": passed})
            if not passed:
                findings.append(
                    {
                        "code": "issue_mismatch",
                        "message": f"Issue {issue.temp_id} is missing or mismatched.",
                    }
                )
                diffs.append(
                    {
                        "target": f"issue:{issue.temp_id}",
                        "field": "payload",
                        "expected": expected,
                        "actual": actual,
                        "severity": "error",
                    }
                )

    def _check_relations(
        self,
        mapping: LinearMappingV1,
        actual_relations: set[tuple[str, str, str]],
        checks: list[dict[str, Any]],
        findings: list[dict[str, Any]],
        diffs: list[dict[str, Any]],
    ) -> None:
        issue_entities = {
            entity.temp_id: entity
            for entity in mapping.entities
            if entity.entity_type == "issue"
        }
        issue_temp_by_linear_id = {
            entity.linear_id: entity.temp_id
            for entity in mapping.entities
            if entity.entity_type == "issue"
        }
        expected_relations: dict[tuple[str, str, str], str] = {}

        for entity in mapping.entities:
            if entity.entity_type != "relation":
                continue
            source_temp_id, target_temp_id = entity.temp_id.split("->", maxsplit=1)
            source_issue = issue_entities[source_temp_id]
            target_issue = issue_entities[target_temp_id]
            relation_key = (
                source_issue.linear_id,
                target_issue.linear_id,
                "blocks",
            )
            expected_relations[relation_key] = entity.temp_id
            expected = {
                "source_linear_id": source_issue.linear_id,
                "target_linear_id": target_issue.linear_id,
                "type": "blocks",
            }
            passed = relation_key in actual_relations
            checks.append({"code": f"relation:{entity.temp_id}", "passed": passed})
            if not passed:
                findings.append(
                    {
                        "code": "relation_mismatch",
                        "message": f"Relation {entity.temp_id} is missing.",
                    }
                )
                diffs.append(
                    {
                        "target": f"relation:{entity.temp_id}",
                        "field": "payload",
                        "expected": expected,
                        "actual": None,
                        "severity": "error",
                    }
                )
        unexpected_relations = sorted(
            actual_relations - set(expected_relations),
        )
        for source_linear_id, target_linear_id, relation_type in unexpected_relations:
            relation_temp_id = (
                f"{issue_temp_by_linear_id.get(source_linear_id, source_linear_id)}->"
                f"{issue_temp_by_linear_id.get(target_linear_id, target_linear_id)}"
            )
            checks.append(
                {
                    "code": f"relation:unexpected:{relation_temp_id}",
                    "passed": False,
                }
            )
            findings.append(
                {
                    "code": "unexpected_relation",
                    "message": f"Unexpected relation {relation_temp_id} exists in Linear.",
                }
            )
            diffs.append(
                {
                    "target": f"relation:{relation_temp_id}",
                    "field": "unexpected_payload",
                    "expected": None,
                    "actual": {
                        "source_linear_id": source_linear_id,
                        "target_linear_id": target_linear_id,
                        "type": relation_type,
                    },
                    "severity": "error",
                }
            )

    def _fetch_project_snapshot(self, project_id: str) -> dict[str, Any] | None:
        metadata = self._client.execute(PROJECT_METADATA_QUERY, {"id": project_id}).get(
            "project"
        )
        if metadata is None:
            return None
        milestones = fetch_paginated_root_connection(
            self._client,
            PROJECT_MILESTONES_SNAPSHOT_QUERY,
            root_key="project",
            connection_key="projectMilestones",
            variables={"id": project_id},
        )
        issues = fetch_paginated_root_connection(
            self._client,
            PROJECT_ISSUE_DETAILS_SNAPSHOT_QUERY,
            root_key="project",
            connection_key="issues",
            variables={"id": project_id},
        )
        return _merge_project_snapshot(
            metadata,
            milestones=milestones,
            issues=issues,
        )

    def _fetch_actual_relations(
        self,
        mapping: LinearMappingV1,
    ) -> set[tuple[str, str, str]]:
        issue_ids = sorted(
            entity.linear_id
            for entity in mapping.entities
            if entity.entity_type == "issue"
        )
        relations: set[tuple[str, str, str]] = set()
        for issue_id in issue_ids:
            issue = fetch_paginated_root_connection(
                self._client,
                ISSUE_RELATIONS_SNAPSHOT_QUERY,
                root_key="issue",
                connection_key="relations",
                variables={"id": issue_id},
            )
            if not isinstance(issue, dict):
                continue
            for relation in issue.get("relations", {}).get("nodes", []):
                relations.add(
                    (
                        str(issue["id"]),
                        str(relation["relatedIssue"]["id"]),
                        str(relation["type"]),
                    )
                )
        return relations

    def _check_mapping_completeness(
        self,
        project_plan: ProjectPlanV1,
        mapping: LinearMappingV1,
        checks: list[dict[str, Any]],
        findings: list[dict[str, Any]],
        diffs: list[dict[str, Any]],
    ) -> None:
        milestone_ids = {item.temp_id for item in project_plan.milestones}
        issue_ids = {item.temp_id for item in project_plan.issues}
        mapped_milestones = {
            entity.temp_id for entity in mapping.entities if entity.entity_type == "milestone"
        }
        mapped_issues = {
            entity.temp_id for entity in mapping.entities if entity.entity_type == "issue"
        }
        expected_relations = {
            f"{dependency}->{issue.temp_id}"
            for issue in project_plan.issues
            if issue.kind in {"task", "review"}
            for dependency in issue.dependencies
        }
        mapped_relations = {
            entity.temp_id for entity in mapping.entities if entity.entity_type == "relation"
        }
        missing_milestones = sorted(milestone_ids - mapped_milestones)
        missing_issues = sorted(issue_ids - mapped_issues)
        missing_relations = sorted(expected_relations - mapped_relations)
        checks.append(
            {
                "code": "mapping:milestones",
                "passed": not missing_milestones,
            }
        )
        checks.append(
            {
                "code": "mapping:issues",
                "passed": not missing_issues,
            }
        )
        checks.append(
            {
                "code": "mapping:relations",
                "passed": not missing_relations,
            }
        )
        if missing_milestones:
            findings.append(
                {
                    "code": "mapping_missing_milestones",
                    "message": "linear_mapping.json is missing milestone entries.",
                }
            )
            diffs.append(
                {
                    "target": "mapping",
                    "field": "milestones",
                    "expected": sorted(milestone_ids),
                    "actual": sorted(mapped_milestones),
                    "severity": "error",
                }
            )
        if missing_issues:
            findings.append(
                {
                    "code": "mapping_missing_issues",
                    "message": "linear_mapping.json is missing issue entries.",
                }
            )
            diffs.append(
                {
                    "target": "mapping",
                    "field": "issues",
                    "expected": sorted(issue_ids),
                    "actual": sorted(mapped_issues),
                    "severity": "error",
                }
            )
        if missing_relations:
            findings.append(
                {
                    "code": "mapping_missing_relations",
                    "message": "linear_mapping.json is missing relation entries.",
                }
            )
            diffs.append(
                {
                    "target": "mapping",
                    "field": "relations",
                    "expected": sorted(expected_relations),
                    "actual": sorted(mapped_relations),
                    "severity": "error",
                }
            )

    def _check_mapped_milestones(
        self,
        project_plan: ProjectPlanV1,
        mapping: LinearMappingV1,
        snapshot: dict[str, Any],
        checks: list[dict[str, Any]],
        findings: list[dict[str, Any]],
        diffs: list[dict[str, Any]],
    ) -> None:
        milestone_entities = {
            entity.temp_id: entity
            for entity in mapping.entities
            if entity.entity_type == "milestone"
        }
        milestone_nodes = {
            node["id"]: node
            for node in snapshot.get("projectMilestones", {}).get("nodes", [])
        }
        milestones_by_temp_id = {
            item.temp_id: item for item in project_plan.milestones
        }
        for temp_id, entity in sorted(milestone_entities.items()):
            milestone = milestones_by_temp_id.get(temp_id)
            node = milestone_nodes.get(entity.linear_id)
            passed = milestone is not None and node is not None
            checks.append({"code": f"drift:milestone:{temp_id}", "passed": passed})
            if milestone is None or node is None:
                findings.append(
                    {
                        "code": "managed_field_drift",
                        "message": f"Milestone {temp_id} is missing or deleted in Linear.",
                    }
                )
                diffs.append(
                    {
                        "target": f"milestone:{temp_id}",
                        "field": "payload",
                        "expected": None if milestone is None else milestone.model_dump(),
                        "actual": None if node is None else node,
                        "severity": "error",
                    }
                )
                continue
            metadata = parse_metadata(str(node.get("description") or ""))
            expected = {
                "name": milestone.name,
                "description": attach_metadata(
                    milestone.description_md,
                    {
                        "entity": "milestone",
                        "import_key": project_plan.import_key,
                        "temp_id": milestone.temp_id,
                    },
                ),
                "target_date": milestone.target_date,
                "temp_id": milestone.temp_id,
            }
            actual = {
                "name": str(node["name"]),
                "description": str(node.get("description") or ""),
                "target_date": node.get("targetDate"),
                "temp_id": metadata.get("temp_id"),
            }
            expected_cmp = dict(expected)
            actual_cmp = dict(actual)
            expected_cmp["description"] = _normalize_markdown(expected["description"])
            actual_cmp["description"] = _normalize_markdown(actual["description"])
            if expected_cmp == actual_cmp:
                continue
            findings.append(
                {
                    "code": "managed_field_drift",
                    "message": f"Milestone {temp_id} has managed-field drift.",
                }
            )
            diffs.append(
                {
                    "target": f"milestone:{temp_id}",
                    "field": "payload",
                    "expected": expected,
                    "actual": actual,
                    "severity": "error",
                }
            )

    def _check_mapped_issues(
        self,
        project_plan: ProjectPlanV1,
        mapping: LinearMappingV1,
        snapshot: dict[str, Any],
        checks: list[dict[str, Any]],
        findings: list[dict[str, Any]],
        diffs: list[dict[str, Any]],
    ) -> None:
        issue_entities = {
            entity.temp_id: entity
            for entity in mapping.entities
            if entity.entity_type == "issue"
        }
        issue_nodes = {
            node["id"]: node for node in snapshot.get("issues", {}).get("nodes", [])
        }
        issues_by_temp_id = {item.temp_id: item for item in project_plan.issues}
        milestone_entities = {
            entity.temp_id: entity
            for entity in mapping.entities
            if entity.entity_type == "milestone"
        }
        for temp_id, entity in sorted(issue_entities.items()):
            issue = issues_by_temp_id.get(temp_id)
            node = issue_nodes.get(entity.linear_id)
            passed = issue is not None and node is not None
            checks.append({"code": f"drift:issue:{temp_id}", "passed": passed})
            if issue is None or node is None:
                findings.append(
                    {
                        "code": "managed_field_drift",
                        "message": f"Issue {temp_id} is missing or deleted in Linear.",
                    }
                )
                diffs.append(
                    {
                        "target": f"issue:{temp_id}",
                        "field": "payload",
                        "expected": None if issue is None else issue.model_dump(),
                        "actual": None if node is None else node,
                        "severity": "error",
                    }
                )
                continue
            metadata = parse_metadata(str(node.get("description") or ""))
            labels = sorted(label["name"] for label in node.get("labels", {}).get("nodes", []))
            parent_linear_id = None
            if issue.parent_temp_id:
                parent_entity = issue_entities.get(issue.parent_temp_id)
                if parent_entity is not None:
                    parent_linear_id = parent_entity.linear_id
            milestone_linear_id = None
            if issue.milestone_ref:
                milestone_entity = milestone_entities.get(issue.milestone_ref)
                if milestone_entity is not None:
                    milestone_linear_id = milestone_entity.linear_id
            expected = {
                "title": issue.title,
                "description": attach_metadata(
                    issue.description_md,
                    {
                        "entity": "issue",
                        "import_key": project_plan.import_key,
                        "temp_id": issue.temp_id,
                        "kind": issue.kind,
                    },
                ),
                "priority": issue.priority,
                "state_name": issue.state_name,
                "labels": sorted(issue.labels),
                "parent_linear_id": parent_linear_id,
                "milestone_linear_id": milestone_linear_id,
                "temp_id": issue.temp_id,
            }
            actual = {
                "title": str(node["title"]),
                "description": str(node.get("description") or ""),
                "priority": int(node.get("priority") or 0),
                "state_name": str(node["state"]["name"]),
                "labels": labels,
                "parent_linear_id": (
                    None if node.get("parent") is None else str(node["parent"]["id"])
                ),
                "milestone_linear_id": (
                    None
                    if node.get("projectMilestone") is None
                    else str(node["projectMilestone"]["id"])
                ),
                "temp_id": metadata.get("temp_id"),
            }
            expected_cmp = dict(expected)
            actual_cmp = dict(actual)
            expected_cmp["description"] = _normalize_markdown(expected["description"])
            actual_cmp["description"] = _normalize_markdown(actual["description"])
            if expected_cmp == actual_cmp:
                continue
            findings.append(
                {
                    "code": "managed_field_drift",
                    "message": f"Issue {temp_id} has managed-field drift.",
                }
            )
            diffs.append(
                {
                    "target": f"issue:{temp_id}",
                    "field": "payload",
                    "expected": expected,
                    "actual": actual,
                    "severity": "error",
                }
            )


def _build_recovery_hints(diffs: list[dict[str, Any]]) -> list[str]:
    hints: list[str] = []
    for diff in diffs:
        target = str(diff.get("target") or "")
        if target == "project":
            hints.append("Re-run `apply` to reconcile the Linear project payload.")
        elif target.startswith("milestone:"):
            hints.append("Re-run `resume --reapply-missing` to repair milestone mappings.")
        elif target.startswith("issue:"):
            hints.append("Re-run `resume --reapply-missing` to repair issue payload drift.")
        elif target.startswith("relation:"):
            hints.append("Re-run `resume --reapply-missing` to recreate missing relations.")
        elif target == "mapping":
            hints.append("Re-run `apply` to rebuild local import mappings from remote state.")
    return sorted(set(hints))


def _merge_project_snapshot(
    project: dict[str, Any],
    *,
    milestones: dict[str, Any] | None,
    issues: dict[str, Any] | None,
    relations: dict[str, Any] | None = None,
) -> dict[str, Any]:
    snapshot = dict(project)
    snapshot["projectMilestones"] = (
        {}
        if milestones is None
        else dict(milestones.get("projectMilestones", {}))
    )
    issue_nodes = [
        dict(node)
        for node in (issues or {}).get("issues", {}).get("nodes", [])
        if isinstance(node, dict)
    ]
    relations_by_issue_id = {
        str(node["id"]): dict(node.get("relations", {}))
        for node in (relations or {}).get("issues", {}).get("nodes", [])
        if isinstance(node, dict) and "id" in node
    }
    for node in issue_nodes:
        node["relations"] = relations_by_issue_id.get(str(node["id"]), {"nodes": []})
    snapshot["issues"] = {"nodes": issue_nodes}
    return snapshot


def _normalize_markdown(value: str | None) -> str:
    text = (value or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    normalized_lines: list[str] = []
    in_fence = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            normalized_lines.append(line.rstrip())
            continue
        if in_fence:
            normalized_lines.append(line.rstrip())
            continue
        normalized_lines.append(_normalize_markdown_line(line))

    compacted: list[str] = []
    for index, line in enumerate(normalized_lines):
        stripped = line.strip()
        if stripped:
            compacted.append(line)
            continue
        prev_line = compacted[-1] if compacted else ""
        next_line = _next_non_empty_line(normalized_lines, index + 1)
        if not compacted or not prev_line.strip():
            continue
        if _is_markdown_heading(prev_line):
            continue
        if _is_markdown_list_item(prev_line) and _is_markdown_list_item(next_line):
            continue
        compacted.append("")
    return "\n".join(compacted).strip()


def _normalize_markdown_line(line: str) -> str:
    stripped = line.lstrip()
    indent = line[: len(line) - len(stripped)]
    stripped = _normalize_synthetic_self_links(stripped)
    if stripped.startswith("* "):
        return f"{indent}- {stripped[2:].rstrip()}"
    return f"{indent}{stripped.rstrip()}" if stripped else ""


def _next_non_empty_line(lines: list[str], start_index: int) -> str:
    for line in lines[start_index:]:
        if line.strip():
            return line
    return ""


def _is_markdown_heading(line: str) -> bool:
    stripped = line.lstrip()
    return stripped.startswith("#")


def _is_markdown_list_item(line: str) -> bool:
    stripped = line.lstrip()
    return stripped.startswith("- ") or stripped.startswith("* ")


def _normalize_synthetic_self_links(value: str) -> str:
    return _SELF_LINK_PATTERN.sub(_replace_self_link, value)


def _replace_self_link(match: re.Match[str]) -> str:
    label = match.group("label")
    target = match.group("target")
    if label == target:
        return label
    return match.group(0)


_SELF_LINK_PATTERN = re.compile(
    r"\[(?P<label>[^\]]+)\]\(<https?://(?P<target>[^>]+)>\)"
)
