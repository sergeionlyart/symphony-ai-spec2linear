from __future__ import annotations

from pathlib import Path
from typing import Any

from symphony_ai.domain.spec2linear.preview_renderer import render_preview
from symphony_ai.shared.json import write_json_file

from .analytics import write_analytics_summary
from .checkpoints import load_runtime_config, write_phase_log
from .run_store import load_run_record, record_artifact, update_run_record
from .validated_plan import revalidate_validated_project_plan


class ValidateService:
    def execute(self, run_id: str) -> dict[str, Any]:
        record = load_run_record(run_id)
        config = load_runtime_config(record)
        artifacts_dir = Path(record.artifacts_dir)
        project_plan, validation_report = revalidate_validated_project_plan(
            artifacts_dir,
            max_milestones=config.import_settings.max_milestones,
            max_issues=config.import_settings.max_issues,
        )

        project_plan_validated_path = artifacts_dir / "project_plan.validated.json"
        validation_report_path = artifacts_dir / "validation_report.json"
        preview_path = artifacts_dir / "preview.md"
        write_json_file(validation_report_path, validation_report.to_payload())
        preview_path.write_text(
            render_preview(project_plan, validation_report),
            encoding="utf-8",
        )

        updated = update_run_record(
            run_id,
            status="validated" if validation_report.is_valid else "invalid",
            last_phase="validate",
            validation_report_path=str(validation_report_path),
        )
        record_artifact(run_id, "validation_report", validation_report_path)
        record_artifact(run_id, "preview", preview_path)
        record_artifact(run_id, "project_plan_validated", project_plan_validated_path)
        payload = {
            "run": updated.to_payload(),
            "validation_report": validation_report.to_payload(),
            "project_plan_validated_path": str(project_plan_validated_path),
            "validation_report_path": str(validation_report_path),
            "preview_path": str(preview_path),
        }
        write_phase_log(
            updated,
            "validate",
            payload,
            status=updated.status,
            error_code=None if validation_report.is_valid else "validation_error",
        )
        write_analytics_summary(run_id)
        return payload
