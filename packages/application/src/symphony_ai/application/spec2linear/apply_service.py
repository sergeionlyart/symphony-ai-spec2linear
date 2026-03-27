from __future__ import annotations

import json
from pathlib import Path
from hashlib import sha256
from typing import Any

from symphony_ai.contracts.spec2linear.quality_scorecard import PostRepairAuditV1
from symphony_ai.domain.spec2linear.symphony_policy import required_workflow_states
from symphony_ai.domain.spec2linear.validator import (
    find_agent_tasks_with_bad_repo_paths,
    find_agent_tasks_missing_repo_paths,
)
from symphony_ai.integrations.linear.documents import WORKSPACE_SNAPSHOT_QUERY
from symphony_ai.integrations.linear.provisioner import (
    LinearProvisioner,
    ProvisioningProgress,
)
from symphony_ai.integrations.linear.resolver import (
    resolve_project_status_id,
    resolve_team,
)
from symphony_ai.integrations.linear.transport import LinearGraphQLClient
from symphony_ai.shared.config_loader import load_yaml_file
from symphony_ai.shared.errors import (
    ConfigError,
    InputError,
    Spec2LinearError,
    ValidationError,
)
from symphony_ai.shared.json import write_json_file

from .analytics import write_analytics_summary
from .autonomy_policy import resolve_live_approval
from .artifact_integrity import (
    assert_artifact_checksum,
    load_artifact_checksums,
    upsert_artifact_checksums,
)
from .checkpoints import load_runtime_config, write_phase_log
from .decision_engine import (
    build_phase_decision_from_error,
    write_phase_decision_artifacts,
)
from .event_log import append_event
from .run_store import (
    load_import_mapping,
    load_run_record,
    record_apply_attempt,
    record_artifact,
    record_phase_event,
    save_import_mapping,
    update_run_record,
)
from .validated_plan import load_validated_project_plan
from .verify_service import VerifyService, _build_linear_verifier


class ApplyService:
    def preflight(
        self,
        run_id: str,
        *,
        run_approval_path: Path | None = None,
    ) -> dict[str, Any]:
        record = load_run_record(run_id)
        config = load_runtime_config(record)
        artifacts_dir = Path(record.artifacts_dir)
        project_plan = load_validated_project_plan(
            artifacts_dir,
            max_milestones=config.import_settings.max_milestones,
            max_issues=config.import_settings.max_issues,
        )
        try:
            preflight = _run_live_preflight(
                config,
                record,
                artifacts_dir,
                project_plan,
                run_approval_path=run_approval_path,
            )
        except Spec2LinearError as exc:
            phase_decision = build_phase_decision_from_error(
                "preflight-live",
                exc,
            )
            decision_paths = write_phase_decision_artifacts(
                artifacts_dir,
                phase_name="preflight-live",
                decision=phase_decision,
            )
            record_artifact(
                run_id,
                "phase_decision",
                decision_paths["latest_path"],
            )
            record_artifact(
                run_id,
                "phase_decision.preflight-live",
                decision_paths["history_path"],
            )
            write_phase_log(
                record,
                "preflight-live",
                {
                    "run": record.to_payload(),
                    "phase_decision": phase_decision.model_dump(by_alias=True),
                },
                status="failed",
                error_code=exc.error_code,
                code=phase_decision.reason_code,
            )
            write_analytics_summary(run_id)
            raise
        preflight_path = artifacts_dir / "preflight.live.json"
        disposable_approval_path = artifacts_dir / "preflight.disposable_approval.json"
        run_approval_artifact_path = artifacts_dir / "preflight.run_approval.json"
        system_approval_artifact_path = artifacts_dir / "system_approval.json"
        decision_paths = write_phase_decision_artifacts(
            artifacts_dir,
            phase_name="preflight-live",
            decision=preflight["phase_decision"],
        )
        preflight_payload = {
            **preflight,
            "phase_decision": preflight["phase_decision"].model_dump(by_alias=True),
            "system_approval": (
                None
                if preflight["system_approval"] is None
                else preflight["system_approval"].model_dump(by_alias=True)
            ),
        }
        write_json_file(preflight_path, preflight_payload)
        write_json_file(
            disposable_approval_path,
            preflight_payload["disposable_team_approval"],
        )
        if preflight_payload["run_approval"] is not None:
            write_json_file(run_approval_artifact_path, preflight_payload["run_approval"])
        if preflight_payload["system_approval"] is not None:
            write_json_file(
                system_approval_artifact_path,
                preflight_payload["system_approval"],
            )
        record_artifact(run_id, "preflight.live", preflight_path)
        record_artifact(
            run_id,
            "preflight.disposable_approval",
            disposable_approval_path,
        )
        if preflight_payload["run_approval"] is not None:
            record_artifact(
                run_id,
                "preflight.run_approval",
                run_approval_artifact_path,
            )
        if preflight_payload["system_approval"] is not None:
            record_artifact(
                run_id,
                "system_approval",
                system_approval_artifact_path,
            )
        record_artifact(run_id, "phase_decision", decision_paths["latest_path"])
        record_artifact(
            run_id,
            "phase_decision.preflight-live",
            decision_paths["history_path"],
        )
        payload = {
            "run": record.to_payload(),
            "preflight_path": str(preflight_path),
            "preflight": preflight_payload,
            "disposable_approval_path": str(disposable_approval_path),
            "run_approval_path": (
                str(run_approval_artifact_path)
                if preflight_payload["run_approval"] is not None
                else None
            ),
            "system_approval_path": (
                str(system_approval_artifact_path)
                if preflight_payload["system_approval"] is not None
                else None
            ),
            "phase_decision_path": str(decision_paths["history_path"]),
        }
        write_phase_log(
            record,
            "preflight-live",
            payload,
            status="ok",
        )
        write_analytics_summary(run_id)
        return payload

    def execute(
        self,
        run_id: str,
        *,
        skip_verify: bool = False,
        run_approval_path: Path | None = None,
        issue_temp_ids: set[str] | None = None,
        relation_temp_ids: set[str] | None = None,
        skip_unchanged_project: bool = False,
        skip_unchanged_milestones: bool = False,
    ) -> dict[str, Any]:
        record = load_run_record(run_id)
        config = load_runtime_config(record)
        artifacts_dir = Path(record.artifacts_dir)
        project_plan = load_validated_project_plan(
            artifacts_dir,
            max_milestones=config.import_settings.max_milestones,
            max_issues=config.import_settings.max_issues,
        )
        existing_mapping = load_import_mapping(record.import_key)
        mapping_path = artifacts_dir / "linear_mapping.json"
        checkpoint_path = artifacts_dir / "apply.checkpoint.json"
        preflight = self.preflight(run_id, run_approval_path=run_approval_path)[
            "preflight"
        ]
        preflight_path = artifacts_dir / "apply.preflight.json"
        write_json_file(preflight_path, preflight)
        record_artifact(run_id, "apply.preflight", preflight_path)
        disposable_approval_path = artifacts_dir / "apply.disposable_approval.json"
        run_approval_artifact_path = artifacts_dir / "apply.run_approval.json"
        system_approval_artifact_path = artifacts_dir / "apply.system_approval.json"
        write_json_file(
            disposable_approval_path,
            preflight["disposable_team_approval"],
        )
        if preflight.get("run_approval") is not None:
            write_json_file(
                run_approval_artifact_path,
                preflight["run_approval"],
            )
        if preflight.get("system_approval") is not None:
            write_json_file(
                system_approval_artifact_path,
                preflight["system_approval"],
            )
        record_artifact(run_id, "apply.disposable_approval", disposable_approval_path)
        if preflight.get("run_approval") is not None:
            record_artifact(run_id, "apply.run_approval", run_approval_artifact_path)
        if preflight.get("system_approval") is not None:
            record_artifact(
                run_id,
                "apply.system_approval",
                system_approval_artifact_path,
            )

        provisioner = _build_linear_provisioner(config, allow_state_create=False)
        attempt_by_entity: dict[tuple[str, str], int] = {}

        def persist_progress(progress: ProvisioningProgress, mapping) -> None:
            entity = progress.entity
            entity_key = (entity.entity_type, entity.temp_id)
            attempt = attempt_by_entity.get(entity_key, 0) + 1
            attempt_by_entity[entity_key] = attempt
            write_json_file(mapping_path, mapping.model_dump(by_alias=True))
            record_artifact(run_id, "linear_mapping", mapping_path)
            upsert_artifact_checksums(
                artifacts_dir=artifacts_dir,
                run_id=run_id,
                named_paths={"linear_mapping": mapping_path},
            )
            write_json_file(
                checkpoint_path,
                {
                    "run_id": run_id,
                    "import_key": record.import_key,
                    "phase_name": progress.phase_name,
                    "event": progress.event,
                    "entity_type": entity.entity_type,
                    "temp_id": entity.temp_id,
                    "linear_id": entity.linear_id,
                    "mapping_entities": len(mapping.entities),
                },
            )
            record_artifact(run_id, "apply.checkpoint", checkpoint_path)
            save_import_mapping(
                mapping,
                project_linear_id=progress.project_linear_id,
                project_linear_slug=mapping.project_slug,
            )
            record_apply_attempt(
                run_id=run_id,
                import_key=record.import_key,
                phase_name=progress.phase_name,
                entity_type=entity.entity_type,
                temp_id=entity.temp_id,
                linear_id=entity.linear_id,
                attempt=attempt,
                status=progress.event,
            )
            event_payload = {
                "level": "info",
                "run_id": run_id,
                "import_key": record.import_key,
                "phase": "apply",
                "subphase": progress.phase_name,
                "event": f"{progress.entity.entity_type}.{progress.event}",
                "code": progress.phase_name,
                "status": progress.event,
                "entity_type": entity.entity_type,
                "entity_temp_id": entity.temp_id,
                "linear_id": entity.linear_id,
                "attempt": attempt,
                "message": (
                    f"{progress.event} {entity.entity_type} `{entity.temp_id}` "
                    f"as `{entity.linear_id}`"
                ),
            }
            append_event(artifacts_dir, event_payload)
            record_phase_event(
                run_id=run_id,
                import_key=record.import_key,
                phase="apply",
                subphase=progress.phase_name,
                code=progress.phase_name,
                status=progress.event,
                message=event_payload["message"],
                entity_kind=entity.entity_type,
                temp_id=entity.temp_id,
                linear_id=entity.linear_id,
                attempt=attempt,
                payload=event_payload,
            )
            update_run_record(
                run_id,
                status="applying",
                last_phase=progress.phase_name,
                mapping_path=str(mapping_path),
            )
        try:
            mapping = provisioner.apply(
                project_plan,
                existing_mapping,
                on_progress=persist_progress,
                issue_temp_ids=issue_temp_ids,
                relation_temp_ids=relation_temp_ids,
                skip_unchanged_project=skip_unchanged_project,
                skip_unchanged_milestones=skip_unchanged_milestones,
            )
        except Spec2LinearError as exc:
            linear_transport = provisioner.get_client_stats()
            failed_record = load_run_record(run_id)
            failure_payload: dict[str, Any] = {
                "run": failed_record.to_payload(),
                "error": {
                    "code": exc.error_code,
                    "message": exc.message,
                },
                "linear_transport": linear_transport,
            }
            if issue_temp_ids is not None or relation_temp_ids is not None:
                failure_payload["apply_scope"] = {
                    "issue_temp_ids": sorted(issue_temp_ids or set()),
                    "relation_temp_ids": sorted(relation_temp_ids or set()),
                    "skip_unchanged_project": skip_unchanged_project,
                    "skip_unchanged_milestones": skip_unchanged_milestones,
                }
            record_apply_attempt(
                run_id=run_id,
                import_key=record.import_key,
                phase_name="apply",
                entity_type="project",
                temp_id=record.project_slug or record.project_title,
                linear_id=None,
                attempt=1,
                status="failed",
                error_category=exc.error_code,
                error_message=exc.message,
            )
            write_phase_log(
                failed_record,
                "apply",
                failure_payload,
                status="failed",
                error_code=exc.error_code,
            )
            write_analytics_summary(run_id)
            raise

        write_json_file(mapping_path, mapping.model_dump(by_alias=True))
        record_artifact(run_id, "linear_mapping", mapping_path)
        upsert_artifact_checksums(
            artifacts_dir=artifacts_dir,
            run_id=run_id,
            named_paths={"linear_mapping": mapping_path},
        )
        project_entity = next(
            entity for entity in mapping.entities if entity.entity_type == "project"
        )
        save_import_mapping(
            mapping,
            project_linear_id=project_entity.linear_id,
            project_linear_slug=mapping.project_slug,
        )
        record_apply_attempt(
            run_id=run_id,
            import_key=record.import_key,
            phase_name="apply",
            entity_type="project",
            temp_id=project_entity.temp_id,
            linear_id=project_entity.linear_id,
            attempt=1,
            status="success",
        )

        updated = update_run_record(
            run_id,
            status="applied-live",
            last_phase="apply",
            mapping_path=str(mapping_path),
        )
        payload: dict[str, Any] = {
            "run": updated.to_payload(),
            "mapping_path": str(mapping_path),
            "mapping_mode": "linear",
            "preflight_path": str(preflight_path),
            "preflight": preflight,
            "disposable_approval_path": str(disposable_approval_path),
            "run_approval_path": (
                str(run_approval_artifact_path)
                if preflight.get("run_approval") is not None
                else None
            ),
            "system_approval_path": (
                str(system_approval_artifact_path)
                if preflight.get("system_approval") is not None
                else None
            ),
            "linear_transport": provisioner.get_client_stats(),
        }
        if issue_temp_ids is not None or relation_temp_ids is not None:
            payload["apply_scope"] = {
                "issue_temp_ids": sorted(issue_temp_ids or set()),
                "relation_temp_ids": sorted(relation_temp_ids or set()),
                "skip_unchanged_project": skip_unchanged_project,
                "skip_unchanged_milestones": skip_unchanged_milestones,
            }
        write_phase_log(updated, "apply", payload, status="applied-live")

        should_verify = config.import_settings.verify_after_apply and not skip_verify
        if should_verify:
            payload["verification"] = VerifyService().execute(run_id)
        else:
            payload["verification"] = {
                "skipped": True,
                "reason": "skip_verify flag enabled or verify_after_apply is false",
            }
        write_analytics_summary(run_id)
        return payload


def _run_live_preflight(
    config,
    record,
    artifacts_dir: Path,
    project_plan,
    *,
    run_approval_path: Path | None,
) -> dict[str, Any]:
    allowlist = sorted(set(config.linear.disposable_team_keys))
    if not allowlist:
        raise ConfigError(
            "apply --live requires linear.disposable_team_keys to explicitly allow a disposable team."
        )
    if project_plan.project.team_key not in allowlist:
        raise InputError(
            f"Linear team `{project_plan.project.team_key}` is not in linear.disposable_team_keys."
        )
    missing_repo_path_tasks = find_agent_tasks_missing_repo_paths(project_plan)
    if missing_repo_path_tasks:
        missing_task_ids = ", ".join(missing_repo_path_tasks)
        raise ValidationError(
            "Live promotion requires repo_paths for all agent-executable tasks. "
            f"Missing repo_paths: {missing_task_ids}."
        )
    low_quality_repo_path_tasks = find_agent_tasks_with_bad_repo_paths(project_plan)
    if low_quality_repo_path_tasks:
        low_quality_task_ids = ", ".join(low_quality_repo_path_tasks)
        raise ValidationError(
            "Live promotion requires scoped repo_paths for all agent-executable tasks. "
            f"Low-quality repo_paths: {low_quality_task_ids}."
        )
    approval = _load_disposable_team_approval(config, project_plan.project.team_key)
    run_approval = _load_run_approval(
        record,
        artifacts_dir,
        run_approval_path,
        required=config.autonomy.mode != "autonomous",
    )
    checksums = load_artifact_checksums(artifacts_dir, run_id=record.run_id)
    assert_artifact_checksum(
        checksums,
        "requirements",
        artifacts_dir / "requirements.json",
    )
    assert_artifact_checksum(
        checksums,
        "planning_context",
        artifacts_dir / "planning_context.json",
    )
    assert_artifact_checksum(
        checksums,
        "project_plan_validated",
        artifacts_dir / "project_plan.validated.json",
    )
    post_repair_audit = _load_post_repair_audit(artifacts_dir, run_id=record.run_id)
    _assert_live_promotion_allowed(post_repair_audit, run_approval or {})
    client = _build_linear_client(config)
    workspace = client.execute(WORKSPACE_SNAPSHOT_QUERY)
    team = resolve_team(workspace, project_plan.project.team_key)
    project_status_id = resolve_project_status_id(
        workspace,
        project_plan.project.status_name,
    )
    drift_audit = _run_managed_drift_audit(config, project_plan, record.import_key)
    if not drift_audit["is_valid"]:
        findings = ", ".join(
            item["message"] for item in drift_audit.get("findings", [])[:3]
        )
        raise ValidationError(
            "Live promotion blocked by managed-field drift in Linear. "
            f"Resolve or acknowledge drift before apply --live. Evidence: {findings}"
        )
    available_states = {
        str(state["name"])
        for state in team.get("states", {}).get("nodes", [])
    }
    required_states = {
        *required_workflow_states(
            active_states=project_plan.symphony.active_states,
            handoff_state=project_plan.symphony.handoff_state,
        ),
        *[issue.state_name for issue in project_plan.issues],
    }
    missing_states = sorted(required_states - available_states)
    remediation: dict[str, Any] | None = None
    if missing_states and _safe_preflight_remediation_allowed(config, project_plan.project.team_key):
        remediation = _run_safe_preflight_remediation(
            config,
            team=team,
            project_plan=project_plan,
            missing_states=set(missing_states),
        )
        workspace = client.execute(WORKSPACE_SNAPSHOT_QUERY)
        team = resolve_team(workspace, project_plan.project.team_key)
        available_states = {
            str(state["name"])
            for state in team.get("states", {}).get("nodes", [])
        }
        missing_states = sorted(required_states - available_states)
    if missing_states:
        raise InputError(
            "Linear live preflight requires existing issue states before apply: "
            + ", ".join(missing_states)
        )
    live_approval = resolve_live_approval(
        config=config,
        record=record,
        artifacts_dir=artifacts_dir,
        project_plan=project_plan,
        audit=post_repair_audit,
        run_approval=run_approval,
    )
    return {
        "team_key": project_plan.project.team_key,
        "team_id": str(team["id"]),
        "project_status_name": project_plan.project.status_name,
        "project_status_id": project_status_id,
        "required_states": sorted(required_states),
        "missing_states": [],
        "disposable_team_keys": allowlist,
        "disposable_team_approval": approval,
        "run_approval": run_approval,
        "system_approval": live_approval.system_approval,
        "approval_kind": live_approval.approval_kind,
        "phase_decision": live_approval.phase_decision,
        "post_repair_audit": post_repair_audit.model_dump(mode="json", by_alias=True),
        "drift_audit": drift_audit,
        "safe_preflight_remediation": remediation,
    }


def _load_disposable_team_approval(config, team_key: str) -> dict[str, Any]:
    approval_path = config.linear.disposable_team_approval_path
    if approval_path is None:
        raise ConfigError(
            "apply --live requires linear.disposable_team_approval_path to point to a disposable-team approval artifact."
        )
    if not approval_path.exists():
        raise ConfigError(
            f"Disposable-team approval artifact does not exist: {approval_path}"
        )
    payload = load_yaml_file(approval_path)
    if not isinstance(payload, dict):
        raise ConfigError(
            "Disposable-team approval artifact must be a mapping payload."
        )
    approved_team_key = str(payload.get("team_key", "")).strip()
    workspace_name = str(payload.get("workspace_name", "")).strip()
    approved_at = str(payload.get("approved_at", "")).strip()
    approval_source = str(
        payload.get("approval_source") or payload.get("source") or ""
    ).strip()
    if approved_team_key != team_key:
        raise InputError(
            f"Disposable-team approval artifact is for `{approved_team_key or 'unknown'}`, not `{team_key}`."
        )
    if not workspace_name or not approved_at or not approval_source:
        raise ConfigError(
            "Disposable-team approval artifact must include team_key, workspace_name, approved_at, and approval_source."
        )
    if not bool(payload.get("safe_disposable_confirmed", False)):
        raise ConfigError(
            "Disposable-team approval artifact must set safe_disposable_confirmed=true before apply --live."
        )
    return {
        "artifact_path": str(approval_path),
        "team_key": approved_team_key,
        "workspace_name": workspace_name,
        "approved_at": approved_at,
        "approval_source": approval_source,
        "safe_disposable_confirmed": True,
        "notes": payload.get("notes"),
    }


def _load_run_approval(
    record,
    artifacts_dir: Path,
    approval_path: Path | None,
    *,
    required: bool = True,
) -> dict[str, Any] | None:
    resolved_path = _resolve_run_approval_path(artifacts_dir, approval_path)
    if resolved_path is None:
        if required:
            raise InputError(
                "apply --live requires --run-approval or an existing saved run approval artifact."
            )
        return None
    approval_path = resolved_path
    if not approval_path.exists():
        raise InputError(f"Run approval artifact does not exist: {approval_path}")
    payload = load_yaml_file(approval_path)
    if not isinstance(payload, dict):
        raise ConfigError("Run approval artifact must be a mapping payload.")
    validated_plan_path = artifacts_dir / "project_plan.validated.json"
    validated_plan_sha256 = sha256(validated_plan_path.read_bytes()).hexdigest()
    approved_run_id = str(payload.get("run_id", "")).strip()
    approved_spec_sha256 = str(payload.get("spec_sha256", "")).strip()
    approved_plan_sha256 = str(payload.get("validated_plan_sha256", "")).strip()
    approver = str(payload.get("approver", "")).strip()
    approved_at = str(payload.get("approved_at", "")).strip()
    approval_source = str(payload.get("approval_source", "")).strip()
    allow_needs_review_live = bool(payload.get("allow_needs_review_live", False))
    if approved_run_id != record.run_id:
        raise InputError(
            f"Run approval artifact is for `{approved_run_id or 'unknown'}`, not `{record.run_id}`."
        )
    if approved_spec_sha256 != record.spec_sha256:
        raise InputError("Run approval artifact spec_sha256 does not match this run.")
    if approved_plan_sha256 != validated_plan_sha256:
        raise InputError(
            "Run approval artifact validated_plan_sha256 does not match project_plan.validated.json."
        )
    if not approver or not approved_at or not approval_source:
        raise ConfigError(
            "Run approval artifact must include approver, approved_at, and approval_source."
        )
    return {
        "artifact_path": str(approval_path),
        "run_id": approved_run_id,
        "spec_sha256": approved_spec_sha256,
        "validated_plan_sha256": approved_plan_sha256,
        "approver": approver,
        "approved_at": approved_at,
        "approval_source": approval_source,
        "allow_needs_review_live": allow_needs_review_live,
        "notes": payload.get("notes"),
    }


def _resolve_run_approval_path(
    artifacts_dir: Path,
    approval_path: Path | None,
) -> Path | None:
    if approval_path is not None:
        return approval_path
    for candidate in (
        artifacts_dir / "preflight.run_approval.json",
        artifacts_dir / "apply.run_approval.json",
    ):
        if candidate.exists():
            return candidate
    return None


def _build_linear_client(config) -> LinearGraphQLClient:
    return LinearGraphQLClient(
        api_key=config.secrets.linear_api_key.get_secret_value(),
        endpoint=str(config.linear.endpoint),
        timeout_seconds=float(config.linear.request_timeout_seconds),
        max_retries=int(config.linear.max_retries),
        min_request_interval_seconds=float(config.linear.min_request_interval_seconds),
        usage_limit_cooldown_seconds=int(config.linear.usage_limit_cooldown_seconds),
        usage_limit_retries=int(config.linear.usage_limit_retries),
    )


def _build_linear_provisioner(config, *, allow_state_create: bool = True) -> LinearProvisioner:
    client = _build_linear_client(config)
    return LinearProvisioner(
        client,
        create_missing_labels=bool(config.linear.create_missing_labels),
        allow_state_create=allow_state_create,
    )


def _safe_preflight_remediation_allowed(config, team_key: str) -> bool:
    if not bool(config.autonomy.allow_safe_preflight_remediation):
        return False
    if config.autonomy.mode not in {"assisted", "autonomous"}:
        return False
    return team_key in set(config.linear.disposable_team_keys)


def _run_safe_preflight_remediation(
    config,
    *,
    team: dict[str, Any],
    project_plan,
    missing_states: set[str],
) -> dict[str, Any]:
    provisioner = _build_linear_provisioner(config, allow_state_create=True)
    label_names = {label for issue in project_plan.issues for label in issue.labels}
    setup = provisioner.ensure_workspace_setup(
        team=team,
        state_names=missing_states,
        label_names=label_names,
    )
    setup["linear_transport"] = provisioner.get_client_stats()
    return setup


def _load_post_repair_audit(artifacts_dir: Path, *, run_id: str) -> PostRepairAuditV1:
    audit_path = artifacts_dir / "post_repair_audit.json"
    if not audit_path.exists():
        raise ValidationError(
            "Live promotion requires post_repair_audit.json in the run artifacts."
        )
    checksums = load_artifact_checksums(artifacts_dir, run_id=run_id)
    assert_artifact_checksum(checksums, "post_repair_audit", audit_path)
    return PostRepairAuditV1.model_validate(
        json.loads(audit_path.read_text(encoding="utf-8"))
    )


def _assert_live_promotion_allowed(
    audit: PostRepairAuditV1,
    run_approval: dict[str, Any],
) -> None:
    recommendation = audit.promotion_recommendation
    if recommendation == "blocked":
        raise ValidationError(
            "Live promotion is blocked by post-repair audit. "
            "Review post_repair_audit.json and quality_scorecard.json before apply --live.",
            details={
                "escalation_code": audit.escalation_code or "promotion_blocked",
                "phase_decision_reason_code": (
                    audit.escalation_code or "promotion_blocked"
                ),
                "promotion_recommendation": recommendation,
            },
        )
    if recommendation == "needs_review" and not bool(
        run_approval.get("allow_needs_review_live", False)
    ):
        raise ValidationError(
            "Live promotion requires explicit override for promotion_recommendation=needs_review. "
            "Set allow_needs_review_live=true in the run approval artifact after human review.",
            details={
                "phase_decision_reason_code": "needs_review_override_required",
                "promotion_recommendation": recommendation,
            },
        )


def _run_managed_drift_audit(
    config,
    project_plan,
    import_key: str,
) -> dict[str, Any]:
    mapping = load_import_mapping(import_key)
    if mapping is None or not mapping.entities:
        return {
            "is_valid": True,
            "checks": [],
            "findings": [],
            "ownership_policy": {},
        }
    verifier = _build_linear_verifier(config)
    audit = verifier.audit_managed_drift(project_plan, mapping)
    audit["linear_transport"] = verifier.get_client_stats()
    return audit
