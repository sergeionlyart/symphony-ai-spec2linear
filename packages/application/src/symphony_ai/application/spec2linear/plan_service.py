from __future__ import annotations

from pathlib import Path
from typing import Any

from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.integrations.openai.client import StructuredOutputPassResult
from symphony_ai.shared.errors import Spec2LinearError
from symphony_ai.shared.json import write_json_file

from .analytics import write_analytics_summary
from .checkpoints import write_phase_log
from .event_log import append_event
from .pipeline import (
    PlanRunResult,
    PlanningArtifactsError,
    Spec2LinearPipeline,
    write_openai_attempt_outcome_artifact,
    write_openai_inflight_artifact,
)
from .run_store import (
    RunRecord,
    llm_call_exists,
    record_artifact,
    record_llm_call,
    record_phase_event,
    resolve_store_path,
    save_run_record,
    update_run_record,
)


class PlanService:
    def __init__(self, config: Spec2LinearConfig) -> None:
        self._config = config
        self._pipeline = Spec2LinearPipeline(
            config,
            attempt_started_recorder=self._record_llm_attempt_started,
            attempt_progress_recorder=self._record_llm_attempt_progress,
            attempt_finished_recorder=self._record_llm_attempt_finished,
        )

    def execute(
        self,
        spec_path: Path,
        *,
        run_id: str | None = None,
        import_key: str | None = None,
    ) -> PlanRunResult:
        prepared_run = self._pipeline.prepare_run(
            spec_path,
            run_id=run_id,
            import_key=import_key,
        )
        config_snapshot_path = prepared_run.artifacts_dir / "config.snapshot.json"
        write_json_file(
            config_snapshot_path,
            self._config.model_dump(
                by_alias=True,
                exclude={"secrets"},
            ),
        )

        initial_record = RunRecord(
            run_id=prepared_run.run_id,
            import_key=prepared_run.import_key,
            spec_path=str(spec_path),
            spec_sha256=prepared_run.loaded_spec.sha256,
            artifacts_dir=str(prepared_run.artifacts_dir),
            status="planning",
            last_phase="plan",
            project_slug=prepared_run.service_name,
            project_title=prepared_run.project_title,
            config_snapshot_path=str(config_snapshot_path),
        )
        db_path = resolve_store_path(self._config.storage.dsn)
        persisted = save_run_record(initial_record, db_path=db_path)
        record_artifact(prepared_run.run_id, "config.snapshot", config_snapshot_path)

        try:
            result = self._pipeline.run_prepared(prepared_run)
        except PlanningArtifactsError as exc:
            self._persist_llm_artifacts(
                run_id=prepared_run.run_id,
                import_key=prepared_run.import_key,
                artifacts_dir=prepared_run.artifacts_dir,
                llm_call_artifacts=exc.llm_call_artifacts,
            )
            failed_stage_results = exc.cause.raw_pass_results.get(exc.cause.pass_name, [])
            last_attempt = failed_stage_results[-1] if failed_stage_results else None
            failed = update_run_record(
                prepared_run.run_id,
                status="planning-failed",
                last_phase="plan",
            )
            if isinstance(exc.cause, Spec2LinearError):
                write_phase_log(
                    failed,
                    "plan",
                    {
                        "run": failed.to_payload(),
                        "failed_stage": exc.cause.pass_name,
                        "attempt_count": exc.cause.attempt_count,
                        "artifacts_dir": str(prepared_run.artifacts_dir),
                        "timeout_seconds": (
                            last_attempt.timeout_seconds if last_attempt else None
                        ),
                        "duration_ms": last_attempt.duration_ms if last_attempt else None,
                        "payload_bytes": (
                            last_attempt.payload_bytes if last_attempt else None
                        ),
                        "error": {
                            "code": exc.cause.error_code,
                            "type": exc.cause.error_type,
                            "message": exc.cause.message,
                        },
                    },
                    status="failed",
                    error_code=exc.cause.error_code,
                    code="llm_stage_failed",
                    subphase=exc.cause.pass_name,
                )
                write_analytics_summary(prepared_run.run_id)
                raise exc.cause
            raise
        persisted = update_run_record(
            result.run_id,
            status="validated" if result.validation_report.is_valid else "invalid",
            last_phase="validate",
            project_slug=result.project_plan.symphony.project_slug or "",
            project_title=result.project_plan.project.title,
            validation_report_path=str(result.validation_report_path),
        )
        for artifact_name, artifact_path in {
            "requirements": result.requirements_path,
            "spec_preparse": result.spec_preparse_path,
            "planning_context": result.planning_context_path,
            "plan_graph": result.plan_graph_path,
            "traceability_matrix": result.traceability_matrix_path,
            "eligibility_assessments": result.eligibility_assessments_path,
            "issue_drafts": result.issue_drafts_path,
            "issue_review_summaries": result.issue_review_summaries_path,
            "critic_result": result.critic_result_path,
            "project_plan": result.project_plan_path,
            "validation_report": result.validation_report_path,
            "quality_scorecard": result.quality_scorecard_path,
            "post_repair_audit": result.post_repair_audit_path,
            "repair_report": result.repair_report_path,
            "artifact_checksums": result.artifact_checksums_path,
            "preview": result.preview_path,
        }.items():
            record_artifact(result.run_id, artifact_name, artifact_path)
        for artifact_name, artifact_path in sorted(result.additional_artifacts.items()):
            record_artifact(
                result.run_id,
                artifact_name.removesuffix(".json").replace("/", "_"),
                artifact_path,
            )
        if result.project_plan_validated_path.exists():
            record_artifact(
                result.run_id,
                "project_plan_validated",
                result.project_plan_validated_path,
            )
        self._persist_llm_artifacts(
            run_id=result.run_id,
            import_key=result.import_key,
            artifacts_dir=result.artifacts_dir,
            llm_call_artifacts=result.llm_call_artifacts,
        )
        write_json_file(
            result.artifacts_dir / "run_summary.json",
            {
                "run": persisted.to_payload(),
                "validation_report": result.validation_report.to_payload(),
            },
        )
        record_artifact(result.run_id, "run_summary", result.artifacts_dir / "run_summary.json")
        write_phase_log(
            persisted,
            "plan",
            {
                "run": persisted.to_payload(),
                "validation_report": result.validation_report.to_payload(),
            },
            status=persisted.status,
            error_code=None if result.validation_report.is_valid else "validation_error",
        )
        write_analytics_summary(result.run_id)
        return result

    def _persist_llm_artifacts(
        self,
        *,
        run_id: str,
        import_key: str,
        artifacts_dir: Path,
        llm_call_artifacts,
    ) -> None:
        recorded_pass_contexts: set[str] = set()
        for llm_call in llm_call_artifacts:
            already_recorded = llm_call_exists(
                run_id=run_id,
                pass_name=llm_call.pass_name,
                call_index=llm_call.call_index,
            )
            record_artifact(
                run_id,
                f"{llm_call.pass_name}.prompt.{llm_call.call_index}",
                llm_call.prompt_snapshot_path,
            )
            record_artifact(
                run_id,
                f"{llm_call.pass_name}.request.{llm_call.call_index}",
                llm_call.request_path,
            )
            record_artifact(
                run_id,
                f"{llm_call.pass_name}.schema.{llm_call.call_index}",
                llm_call.schema_snapshot_path,
            )
            record_artifact(
                run_id,
                f"{llm_call.pass_name}.response.{llm_call.call_index}",
                llm_call.response_path,
            )
            if llm_call.error_path is not None:
                record_artifact(
                    run_id,
                    f"{llm_call.pass_name}.error.{llm_call.call_index}",
                    llm_call.error_path,
                )
            if llm_call.context_path is not None:
                record_artifact(
                    run_id,
                    f"{llm_call.pass_name}.context.{llm_call.call_index}",
                    llm_call.context_path,
                )
                if llm_call.pass_name not in recorded_pass_contexts:
                    aggregate_context_path = llm_call.context_path.with_name(
                        f"{llm_call.pass_name}.context.json"
                    )
                    if aggregate_context_path.exists():
                        record_artifact(
                            run_id,
                            f"{llm_call.pass_name}.context",
                            aggregate_context_path,
                        )
                    recorded_pass_contexts.add(llm_call.pass_name)
            record_llm_call(
                run_id=run_id,
                import_key=import_key,
                pass_name=llm_call.pass_name,
                call_index=llm_call.call_index,
                attempt=llm_call.attempt,
                model=llm_call.model,
                schema_name=llm_call.schema_name,
                prompt_digest=llm_call.prompt_digest,
                request_digest=llm_call.request_digest,
                response_digest=llm_call.response_digest,
                prompt_snapshot_path=str(llm_call.prompt_snapshot_path),
                request_path=str(llm_call.request_path),
                response_path=str(llm_call.response_path),
                usage=llm_call.usage,
                duration_ms=llm_call.duration_ms,
                timeout_seconds=llm_call.timeout_seconds,
                payload_bytes=llm_call.payload_bytes,
                estimated_input_tokens=llm_call.estimated_input_tokens,
                schema_bytes=llm_call.schema_bytes,
                max_output_tokens=llm_call.max_output_tokens,
                status=llm_call.status,
                error_code=llm_call.error_code,
                error_type=llm_call.error_type,
                retry_reason=llm_call.retry_reason,
                failure_kind=llm_call.failure_kind,
                profile=llm_call.profile_snapshot,
                cache_key=llm_call.cache_key,
                response_id=llm_call.response_id,
                response_status=llm_call.response_status,
                incomplete_details=llm_call.incomplete_details,
                timeout_source=llm_call.timeout_source,
                poll_count=llm_call.poll_count,
                cancel_requested=llm_call.cancel_requested,
            )
            event_payload = {
                "level": "info" if llm_call.status != "failed" else "error",
                "run_id": run_id,
                "import_key": import_key,
                "phase": "plan",
                "subphase": llm_call.pass_name,
                "event": f"llm.{llm_call.status}",
                "code": llm_call.pass_name,
                "status": llm_call.status,
                "duration_ms": llm_call.duration_ms,
                "attempt": llm_call.attempt,
                "error_code": llm_call.error_code,
                "message": (
                    f"{llm_call.pass_name} {llm_call.status} "
                    f"(call_index={llm_call.call_index}, attempt={llm_call.attempt}, "
                    f"payload_bytes={llm_call.payload_bytes})"
                ),
                "payload": {
                    "call_index": llm_call.call_index,
                    "schema_name": llm_call.schema_name,
                    "model": llm_call.model,
                    "timeout_seconds": llm_call.timeout_seconds,
                    "payload_bytes": llm_call.payload_bytes,
                    "estimated_input_tokens": llm_call.estimated_input_tokens,
                    "schema_bytes": llm_call.schema_bytes,
                    "max_output_tokens": llm_call.max_output_tokens,
                    "retry_reason": llm_call.retry_reason,
                    "failure_kind": llm_call.failure_kind,
                    "cache_key": llm_call.cache_key,
                    "response_id": llm_call.response_id,
                    "response_status": llm_call.response_status,
                    "incomplete_details": llm_call.incomplete_details or {},
                    "timeout_source": llm_call.timeout_source,
                    "poll_count": llm_call.poll_count,
                    "cancel_requested": llm_call.cancel_requested,
                    "profile": llm_call.profile_snapshot or {},
                    "guardrail_warnings": llm_call.guardrail_warnings or [],
                },
            }
            append_event(
                artifacts_dir,
                event_payload,
            ) if not already_recorded else None
            if not already_recorded:
                record_phase_event(
                    run_id=run_id,
                    import_key=import_key,
                    phase="plan",
                    subphase=llm_call.pass_name,
                    code=llm_call.pass_name,
                    status=llm_call.status,
                    message=event_payload["message"],
                    attempt=llm_call.attempt,
                    duration_ms=llm_call.duration_ms,
                    error_category=llm_call.error_code,
                    payload=event_payload,
                )

    def _record_llm_attempt_started(
        self,
        run_id: str,
        import_key: str,
        artifacts_dir: Path,
        pass_name: str,
        result: StructuredOutputPassResult,
    ) -> None:
        call_index = result.call_index or result.attempt
        self._persist_llm_attempt_inflight_state(
            run_id=run_id,
            artifacts_dir=artifacts_dir,
            pass_name=pass_name,
            result=result,
        )
        event_payload = {
            "level": "info",
            "run_id": run_id,
            "import_key": import_key,
            "phase": "plan",
            "subphase": pass_name,
            "event": "llm.in_progress",
            "code": pass_name,
            "status": "in_progress",
            "message": (
                f"{pass_name} in_progress "
                f"(call_index={call_index}, attempt={result.attempt}, "
                f"payload_bytes={result.payload_bytes})"
            ),
            "attempt": result.attempt,
            "payload": {
                "call_index": call_index,
                "schema_name": result.schema_name,
                "model": result.model,
                "timeout_seconds": result.timeout_seconds,
                "payload_bytes": result.payload_bytes,
                "estimated_input_tokens": result.estimated_input_tokens,
                "schema_bytes": result.schema_bytes,
                "max_output_tokens": result.max_output_tokens,
                "profile": result.profile_snapshot or {},
                "guardrail_warnings": result.guardrail_warnings or [],
            },
        }
        append_event(artifacts_dir, event_payload)
        record_phase_event(
            run_id=run_id,
            import_key=import_key,
            phase="plan",
            subphase=pass_name,
            code=pass_name,
            status="in_progress",
            message=event_payload["message"],
            attempt=result.attempt,
            error_category=None,
            payload=event_payload,
        )

    def _record_llm_attempt_progress(
        self,
        run_id: str,
        import_key: str,
        artifacts_dir: Path,
        pass_name: str,
        result: StructuredOutputPassResult,
    ) -> None:
        _ = import_key
        self._persist_llm_attempt_inflight_state(
            run_id=run_id,
            artifacts_dir=artifacts_dir,
            pass_name=pass_name,
            result=result,
        )

    def _persist_llm_attempt_inflight_state(
        self,
        *,
        run_id: str,
        artifacts_dir: Path,
        pass_name: str,
        result: StructuredOutputPassResult,
    ) -> None:
        run_record = update_run_record(
            run_id,
            status="planning",
            last_phase="plan",
        )
        inflight_artifact = write_openai_inflight_artifact(
            artifacts_dir,
            pass_name=pass_name,
            result=result,
        )
        record_artifact(
            run_id,
            f"{pass_name}.prompt.{inflight_artifact.call_index}",
            inflight_artifact.prompt_snapshot_path,
        )
        record_artifact(
            run_id,
            f"{pass_name}.request.{inflight_artifact.call_index}",
            inflight_artifact.request_path,
        )
        record_artifact(
            run_id,
            f"{pass_name}.schema.{inflight_artifact.call_index}",
            inflight_artifact.schema_snapshot_path,
        )
        record_artifact(
            run_id,
            f"{pass_name}.inflight.{inflight_artifact.call_index}",
            inflight_artifact.inflight_path,
        )
        if inflight_artifact.context_path is not None:
            record_artifact(
                run_id,
                f"{pass_name}.context.{inflight_artifact.call_index}",
                inflight_artifact.context_path,
            )
            aggregate_context_path = inflight_artifact.context_path.with_name(
                f"{pass_name}.context.json"
            )
            if aggregate_context_path.exists():
                record_artifact(
                    run_id,
                    f"{pass_name}.context",
                    aggregate_context_path,
                )

        phase_payload: dict[str, Any] = {
            "run": run_record.to_payload(),
            "artifacts_dir": str(artifacts_dir),
            "subphase": pass_name,
            "call_index": inflight_artifact.call_index,
            "attempt": result.attempt,
            "status": "in_progress",
            "timeout_seconds": result.timeout_seconds,
            "payload_bytes": result.payload_bytes,
            "estimated_input_tokens": result.estimated_input_tokens,
            "schema_bytes": result.schema_bytes,
            "max_output_tokens": result.max_output_tokens,
            "response_id": result.response_id,
            "response_status": result.response_status,
            "incomplete_details": result.incomplete_details or {},
            "timeout_source": result.timeout_source,
            "poll_count": result.poll_count,
            "cancel_requested": result.cancel_requested,
            "profile": result.profile_snapshot or {},
            "guardrail_warnings": result.guardrail_warnings or [],
        }
        phase_path = artifacts_dir / "plan.phase.json"
        write_json_file(phase_path, phase_payload)
        record_artifact(run_id, "plan.phase", phase_path)

    def _record_llm_attempt_finished(
        self,
        run_id: str,
        import_key: str,
        artifacts_dir: Path,
        pass_name: str,
        result: StructuredOutputPassResult,
    ) -> None:
        run_record = update_run_record(
            run_id,
            status="planning",
            last_phase="plan",
        )
        llm_call = write_openai_attempt_outcome_artifact(
            artifacts_dir,
            pass_name=pass_name,
            result=result,
            attempt_count=result.attempt,
            call_index=result.call_index,
        )
        record_artifact(
            run_id,
            f"{pass_name}.prompt.{llm_call.call_index}",
            llm_call.prompt_snapshot_path,
        )
        record_artifact(
            run_id,
            f"{pass_name}.request.{llm_call.call_index}",
            llm_call.request_path,
        )
        record_artifact(
            run_id,
            f"{pass_name}.schema.{llm_call.call_index}",
            llm_call.schema_snapshot_path,
        )
        record_artifact(
            run_id,
            f"{pass_name}.response.{llm_call.call_index}",
            llm_call.response_path,
        )
        if llm_call.error_path is not None:
            record_artifact(
                run_id,
                f"{pass_name}.error.{llm_call.call_index}",
                llm_call.error_path,
            )
        if llm_call.context_path is not None:
            record_artifact(
                run_id,
                f"{pass_name}.context.{llm_call.call_index}",
                llm_call.context_path,
            )
            aggregate_context_path = llm_call.context_path.with_name(
                f"{pass_name}.context.json"
            )
            if aggregate_context_path.exists():
                record_artifact(
                    run_id,
                    f"{pass_name}.context",
                    aggregate_context_path,
                )

        record_llm_call(
            run_id=run_id,
            import_key=import_key,
            pass_name=llm_call.pass_name,
            call_index=llm_call.call_index,
            attempt=llm_call.attempt,
            model=llm_call.model,
            schema_name=llm_call.schema_name,
            prompt_digest=llm_call.prompt_digest,
            request_digest=llm_call.request_digest,
            response_digest=llm_call.response_digest,
            prompt_snapshot_path=str(llm_call.prompt_snapshot_path),
            request_path=str(llm_call.request_path),
            response_path=str(llm_call.response_path),
            usage=llm_call.usage,
            duration_ms=llm_call.duration_ms,
            timeout_seconds=llm_call.timeout_seconds,
            payload_bytes=llm_call.payload_bytes,
            estimated_input_tokens=llm_call.estimated_input_tokens,
            schema_bytes=llm_call.schema_bytes,
            max_output_tokens=llm_call.max_output_tokens,
            status=llm_call.status,
            error_code=llm_call.error_code,
            error_type=llm_call.error_type,
            retry_reason=llm_call.retry_reason,
            failure_kind=llm_call.failure_kind,
            profile=llm_call.profile_snapshot,
            cache_key=llm_call.cache_key,
            response_id=llm_call.response_id,
            response_status=llm_call.response_status,
            incomplete_details=llm_call.incomplete_details,
            timeout_source=llm_call.timeout_source,
            poll_count=llm_call.poll_count,
            cancel_requested=llm_call.cancel_requested,
        )

        phase_payload: dict[str, Any] = {
            "run": run_record.to_payload(),
            "artifacts_dir": str(artifacts_dir),
            "subphase": pass_name,
            "call_index": llm_call.call_index,
            "attempt": result.attempt,
            "status": result.status,
            "timeout_seconds": result.timeout_seconds,
            "duration_ms": result.duration_ms,
            "payload_bytes": result.payload_bytes,
            "estimated_input_tokens": result.estimated_input_tokens,
            "schema_bytes": result.schema_bytes,
            "max_output_tokens": result.max_output_tokens,
            "response_id": result.response_id,
            "response_status": result.response_status,
            "incomplete_details": result.incomplete_details or {},
            "timeout_source": result.timeout_source,
            "poll_count": result.poll_count,
            "cancel_requested": result.cancel_requested,
            "profile": result.profile_snapshot or {},
            "guardrail_warnings": result.guardrail_warnings or [],
            "cache_key": result.cache_key,
        }
        if result.error_payload is not None:
            phase_payload["error"] = {
                "code": result.error_code,
                "type": result.error_type,
                "retryable": result.retryable,
                "retry_reason": result.retry_reason,
                "payload": result.error_payload,
            }
        phase_path = artifacts_dir / "plan.phase.json"
        write_json_file(phase_path, phase_payload)
        record_artifact(run_id, "plan.phase", phase_path)

        event_payload = {
            "level": "info" if result.status != "failed" else "error",
            "run_id": run_id,
            "import_key": import_key,
            "phase": "plan",
            "subphase": pass_name,
            "event": f"llm.{result.status}",
            "code": pass_name,
            "status": result.status,
            "duration_ms": result.duration_ms,
            "attempt": result.attempt,
            "error_code": result.error_code,
            "message": (
                f"{pass_name} {result.status} "
                f"(call_index={llm_call.call_index}, attempt={result.attempt}, "
                f"payload_bytes={result.payload_bytes})"
            ),
            "payload": {
                "call_index": llm_call.call_index,
                "schema_name": result.schema_name,
                "model": result.model,
                "timeout_seconds": result.timeout_seconds,
                "payload_bytes": result.payload_bytes,
                "estimated_input_tokens": result.estimated_input_tokens,
                "schema_bytes": result.schema_bytes,
                "max_output_tokens": result.max_output_tokens,
                "retry_reason": result.retry_reason,
                "failure_kind": result.failure_kind,
                "cache_key": result.cache_key,
                "response_id": result.response_id,
                "response_status": result.response_status,
                "incomplete_details": result.incomplete_details or {},
                "timeout_source": result.timeout_source,
                "poll_count": result.poll_count,
                "cancel_requested": result.cancel_requested,
                "profile": result.profile_snapshot or {},
                "guardrail_warnings": result.guardrail_warnings or [],
                "error_payload": result.error_payload or {},
            },
        }
        append_event(artifacts_dir, event_payload)
        record_phase_event(
            run_id=run_id,
            import_key=import_key,
            phase="plan",
            subphase=pass_name,
            code=pass_name,
            status=result.status,
            message=event_payload["message"],
            attempt=result.attempt,
            duration_ms=result.duration_ms,
            error_category=result.error_code,
            payload=event_payload,
        )
