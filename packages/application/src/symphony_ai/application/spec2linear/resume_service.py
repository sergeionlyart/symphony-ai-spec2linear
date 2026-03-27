from __future__ import annotations

from pathlib import Path
from typing import Any

from .analytics import write_analytics_summary
from .checkpoints import write_phase_log
from .apply_service import ApplyService
from .recovery_scope import build_reapply_scope, build_recovery_report
from .run_store import load_run_record, record_artifact
from .validate_service import ValidateService
from .verify_service import VerifyService
from symphony_ai.shared.json import write_json_file


_build_reapply_scope = build_reapply_scope
_build_recovery_report = build_recovery_report


class ResumeService:
    def execute(
        self,
        run_id: str,
        *,
        from_phase: str | None = None,
        reapply_missing: bool = False,
    ) -> dict[str, Any]:
        record = load_run_record(run_id)
        validate_service = ValidateService()
        apply_service = ApplyService()
        verify_service = VerifyService()

        if from_phase == "validate":
            return validate_service.execute(run_id)
        if from_phase == "apply":
            return apply_service.execute(run_id, skip_verify=False)
        if from_phase == "verify":
            return verify_service.execute(run_id)

        responses: list[dict[str, Any]] = []
        current = record

        responses.append(validate_service.execute(run_id))
        current = load_run_record(run_id)
        if current.status == "invalid":
            payload = {
                "run": current.to_payload(),
                "steps": responses,
                "message": "resume stopped because validation is invalid",
            }
            write_phase_log(
                current,
                "resume",
                payload,
                status="invalid",
                error_code="validation_error",
            )
            write_analytics_summary(run_id)
            return payload

        if reapply_missing or current.status == "applying" or not current.mapping_path:
            resume_scope = build_reapply_scope(current) if reapply_missing else None
            if resume_scope is not None:
                recovery_report_path = Path(current.artifacts_dir) / "recovery.report.json"
                recovery_report = build_recovery_report(current, resume_scope)
                write_json_file(recovery_report_path, recovery_report)
                record_artifact(run_id, "recovery_report", recovery_report_path)
                responses.append({"recovery_report": recovery_report})
            responses.append(
                apply_service.execute(
                    run_id,
                    skip_verify=True,
                    issue_temp_ids=(
                        None
                        if resume_scope is None
                        else resume_scope["issue_temp_ids"]
                    ),
                    relation_temp_ids=(
                        None
                        if resume_scope is None
                        else resume_scope["relation_temp_ids"]
                    ),
                    skip_unchanged_project=bool(
                        resume_scope and resume_scope["skip_unchanged_project"]
                    ),
                    skip_unchanged_milestones=bool(
                        resume_scope and resume_scope["skip_unchanged_milestones"]
                    ),
                )
            )
            current = load_run_record(run_id)

        if not current.verification_path:
            responses.append(verify_service.execute(run_id))
            current = load_run_record(run_id)

        if not responses:
            responses.append(
                {"run": current.to_payload(), "message": "run is already complete"}
            )

        payload = {
            "run": current.to_payload(),
            "steps": responses,
        }
        write_phase_log(
            current,
            "resume",
            payload,
            status=current.status,
            error_code=(
                "verification_error"
                if current.status == "verification-failed"
                else None
            ),
        )
        write_analytics_summary(run_id)
        return payload
