from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from symphony_ai.contracts.spec2linear.manifest import LinearMappingV1
from symphony_ai.domain.spec2linear.manifest_builder import build_manifest
from symphony_ai.integrations.linear.transport import LinearGraphQLClient
from symphony_ai.integrations.linear.verifier import LinearVerifier
from symphony_ai.shared.json import write_json_file

from .analytics import write_analytics_summary
from .artifact_integrity import (
    assert_artifact_checksum,
    load_artifact_checksums,
    upsert_artifact_checksums,
)
from .checkpoints import load_runtime_config, write_phase_log
from .decision_engine import build_phase_decision, write_phase_decision_artifacts
from .recovery_scope import (
    build_reapply_scope,
    build_recovery_report,
    is_recoverable_verification,
)
from .run_store import (
    load_import_mapping,
    load_run_record,
    record_artifact,
    save_import_mapping,
    update_run_record,
)
from .validated_plan import load_validated_project_plan


class VerifyService:
    def execute(self, run_id: str) -> dict[str, Any]:
        record = load_run_record(run_id)
        config = load_runtime_config(record)
        artifacts_dir = Path(record.artifacts_dir)
        project_plan = load_validated_project_plan(
            artifacts_dir,
            max_milestones=config.import_settings.max_milestones,
            max_issues=config.import_settings.max_issues,
        )
        mapping_path = artifacts_dir / "linear_mapping.json"
        if not mapping_path.exists():
            imported_mapping = load_import_mapping(record.import_key)
            if imported_mapping is not None:
                write_json_file(mapping_path, imported_mapping.model_dump(by_alias=True))
                record_artifact(run_id, "linear_mapping", mapping_path)

        required_paths = {
            "requirements": artifacts_dir / "requirements.json",
            "planning_context": artifacts_dir / "planning_context.json",
            "project_plan_validated": artifacts_dir / "project_plan.validated.json",
            "preview": artifacts_dir / "preview.md",
            "linear_mapping": mapping_path,
        }
        missing_paths = [
            str(path) for path in required_paths.values() if not path.exists()
        ]
        if missing_paths:
            verification = {
                "run_id": run_id,
                "is_valid": False,
                "checks": [{"code": "artifacts_present", "passed": False}],
                "findings": [
                    {
                        "code": "missing_artifacts",
                        "message": f"Missing required artifacts: {', '.join(missing_paths)}",
                    }
                ],
            }
        else:
            checksums = load_artifact_checksums(artifacts_dir, run_id=run_id)
            assert_artifact_checksum(
                checksums,
                "requirements",
                required_paths["requirements"],
            )
            assert_artifact_checksum(
                checksums,
                "planning_context",
                required_paths["planning_context"],
            )
            assert_artifact_checksum(
                checksums,
                "project_plan_validated",
                required_paths["project_plan_validated"],
            )
            assert_artifact_checksum(
                checksums,
                "linear_mapping",
                required_paths["linear_mapping"],
            )
            mapping = LinearMappingV1.model_validate(
                json.loads(mapping_path.read_text(encoding="utf-8"))
            )
            verifier = _build_linear_verifier(config)
            verification = verifier.verify_plan(project_plan, mapping)
            verification["run_id"] = run_id
            verification["linear_transport"] = verifier.get_client_stats()
            verification = self._auto_reapply_if_recoverable(
                run_id=run_id,
                record=record,
                config=config,
                artifacts_dir=artifacts_dir,
                project_plan=project_plan,
                mapping=mapping,
                verification=verification,
            )

        verification_path = artifacts_dir / "verification.json"
        manifest_path: str | None = None
        if bool(verification.get("is_valid")):
            project = verification.get("project", {})
            verified_slug = (
                str(project.get("slug"))
                if project.get("slug")
                else mapping.project_slug or project_plan.symphony.project_slug or ""
            )
            refreshed_mapping = mapping.model_copy(update={"project_slug": verified_slug})
            write_json_file(
                artifacts_dir / "linear_mapping.json",
                refreshed_mapping.model_dump(by_alias=True),
            )
            record_artifact(run_id, "linear_mapping", artifacts_dir / "linear_mapping.json")
            upsert_artifact_checksums(
                artifacts_dir=artifacts_dir,
                run_id=run_id,
                named_paths={"linear_mapping": artifacts_dir / "linear_mapping.json"},
            )
            save_import_mapping(
                refreshed_mapping,
                project_linear_id=str(project.get("linear_id") or ""),
                project_linear_slug=verified_slug,
            )
            manifest = build_manifest(
                project_plan=project_plan,
                mapping=refreshed_mapping,
                requirements_path=artifacts_dir / "requirements.json",
                project_plan_path=artifacts_dir / "project_plan.json",
                project_plan_validated_path=artifacts_dir / "project_plan.validated.json",
                linear_mapping_path=mapping_path,
                preview_path=artifacts_dir / "preview.md",
                verification_path=verification_path,
                source_repo_url=config.secrets.source_repo_url,
            )
            verification["manifest_consistency"] = _build_manifest_consistency(
                manifest=manifest.model_dump(by_alias=True),
                project_plan=project_plan,
                mapping=refreshed_mapping,
            )
            verification["is_valid"] = bool(verification.get("is_valid")) and bool(
                verification["manifest_consistency"]["is_valid"]
            )
            manifest_path_obj = artifacts_dir / "manifest.json"
            write_json_file(manifest_path_obj, manifest.model_dump(by_alias=True))
            record_artifact(run_id, "manifest", manifest_path_obj)
            manifest_path = str(manifest_path_obj)
        write_json_file(verification_path, verification)
        record_artifact(run_id, "verification", verification_path)
        upsert_artifact_checksums(
            artifacts_dir=artifacts_dir,
            run_id=run_id,
            named_paths={
                "verification": verification_path,
                **(
                    {"manifest": Path(manifest_path)}
                    if manifest_path is not None
                    else {}
                ),
            },
        )
        updated = update_run_record(
            run_id,
            status="verified" if bool(verification.get("is_valid")) else "verification-failed",
            last_phase="verify",
            verification_path=str(verification_path),
            manifest_path=manifest_path,
        )
        payload = {
            "run": updated.to_payload(),
            "verification_path": str(verification_path),
            "verification": verification,
        }
        if manifest_path is not None:
            payload["manifest_path"] = manifest_path
        write_phase_log(
            updated,
            "verify",
            payload,
            status="verified" if bool(verification.get("is_valid")) else "failed",
            error_code=None if bool(verification.get("is_valid")) else "verification_error",
        )
        write_analytics_summary(run_id)
        return payload

    def _auto_reapply_if_recoverable(
        self,
        *,
        run_id: str,
        record,
        config,
        artifacts_dir: Path,
        project_plan,
        mapping: LinearMappingV1,
        verification: dict[str, Any],
    ) -> dict[str, Any]:
        if verification.get("is_valid"):
            decision = build_phase_decision(
                phase_name="verify",
                decision="continue",
                reason_code="verification_passed",
                reason_class="verification",
                message="Verification passed without recovery.",
                safe_to_continue=True,
            )
            decision_paths = write_phase_decision_artifacts(
                artifacts_dir,
                phase_name="verify",
                decision=decision,
            )
            record_artifact(run_id, "phase_decision", decision_paths["latest_path"])
            record_artifact(run_id, "phase_decision.verify", decision_paths["history_path"])
            return verification
        if config.autonomy.mode not in {"assisted", "autonomous"}:
            return verification
        if not is_recoverable_verification(verification):
            return verification

        current_verification = verification
        max_cycles = max(0, config.autonomy.verify_reapply_max_cycles)
        for cycle in range(1, max_cycles + 1):
            scope = build_reapply_scope(
                record,
                verification_payload=current_verification,
            )
            if scope is None:
                break
            recovery_report = build_recovery_report(
                record,
                scope,
                verification_payload=current_verification,
            )
            recovery_report_path = artifacts_dir / "recovery.report.json"
            write_json_file(recovery_report_path, recovery_report)
            record_artifact(run_id, "recovery_report", recovery_report_path)
            decision = build_phase_decision(
                phase_name="verify",
                decision="reapply",
                reason_code="recoverable_verify_diff",
                reason_class="verification",
                message="Verification found recoverable managed diffs; starting scoped reapply.",
                retryable=True,
                safe_to_continue=True,
                attempt_budget_left=max_cycles - cycle,
                details={"cycle": cycle, "scope": recovery_report},
            )
            decision_paths = write_phase_decision_artifacts(
                artifacts_dir,
                phase_name=f"verify-cycle-{cycle:02d}",
                decision=decision,
            )
            record_artifact(run_id, "phase_decision", decision_paths["latest_path"])
            record_artifact(
                run_id,
                f"phase_decision.verify-cycle-{cycle:02d}",
                decision_paths["history_path"],
            )

            from .apply_service import ApplyService

            ApplyService().execute(
                run_id,
                skip_verify=True,
                issue_temp_ids=scope["issue_temp_ids"],
                relation_temp_ids=scope["relation_temp_ids"],
                skip_unchanged_project=bool(scope["skip_unchanged_project"]),
                skip_unchanged_milestones=bool(scope["skip_unchanged_milestones"]),
            )
            refreshed_record = load_run_record(run_id)
            refreshed_mapping = LinearMappingV1.model_validate(
                json.loads(
                    Path(refreshed_record.mapping_path or artifacts_dir / "linear_mapping.json").read_text(
                        encoding="utf-8"
                    )
                )
            )
            verifier = _build_linear_verifier(config)
            current_verification = verifier.verify_plan(project_plan, refreshed_mapping)
            current_verification["run_id"] = run_id
            current_verification["linear_transport"] = verifier.get_client_stats()
            if current_verification.get("is_valid"):
                break
        return current_verification


def _build_linear_verifier(config) -> LinearVerifier:
    client = LinearGraphQLClient(
        api_key=config.secrets.linear_api_key.get_secret_value(),
        endpoint=str(config.linear.endpoint),
        timeout_seconds=float(config.linear.request_timeout_seconds),
        max_retries=int(config.linear.max_retries),
        min_request_interval_seconds=float(config.linear.min_request_interval_seconds),
        usage_limit_cooldown_seconds=int(config.linear.usage_limit_cooldown_seconds),
        usage_limit_retries=int(config.linear.usage_limit_retries),
    )
    return LinearVerifier(client)


def _build_manifest_consistency(
    *,
    manifest: dict[str, Any],
    project_plan,
    mapping: LinearMappingV1,
) -> dict[str, Any]:
    checks = [
        {
            "code": "manifest:import_key",
            "passed": manifest.get("import_key") == project_plan.import_key,
        },
        {
            "code": "manifest:project_slug",
            "passed": manifest.get("linear", {}).get("project_slug")
            == (mapping.project_slug or project_plan.symphony.project_slug),
        },
        {
            "code": "manifest:run_id",
            "passed": manifest.get("run_id") == project_plan.run_id,
        },
    ]
    findings = [
        {
            "code": item["code"],
            "message": f"{item['code']} is inconsistent.",
        }
        for item in checks
        if not item["passed"]
    ]
    return {
        "is_valid": not findings,
        "checks": checks,
        "findings": findings,
    }
