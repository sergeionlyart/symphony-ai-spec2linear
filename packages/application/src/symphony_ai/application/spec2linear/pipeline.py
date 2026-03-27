from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable

from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.issue_draft import IssueDescriptionDraftV1
from symphony_ai.contracts.spec2linear.plan_graph import PlanGraphV1
from symphony_ai.contracts.spec2linear.planning_context import PlanningContextV1
from symphony_ai.contracts.spec2linear.project_plan import ProjectPlanV1
from symphony_ai.contracts.spec2linear.quality_scorecard import (
    PostRepairAuditV1,
    QualityScorecardV1,
)
from symphony_ai.contracts.spec2linear.repair_report import RepairReportV1
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1
from symphony_ai.domain.spec2linear.eligibility import resolve_eligibility_assessments
from symphony_ai.domain.spec2linear.ingest import LoadedSpec, load_spec
from symphony_ai.domain.spec2linear.issue_materializer import materialize_issue_description
from symphony_ai.domain.spec2linear.issue_review_summary import (
    build_issue_review_summaries,
)
from symphony_ai.domain.spec2linear.normalizer import normalize_project_plan
from symphony_ai.domain.spec2linear.plan_consolidation import consolidate_plan_graph
from symphony_ai.domain.spec2linear.preview_renderer import render_preview
from symphony_ai.domain.spec2linear.planning_context import build_planning_context
from symphony_ai.domain.spec2linear.quality_audit import (
    build_quality_scorecard,
    post_repair_audit,
)
from symphony_ai.domain.spec2linear.spec_parser import ParsedSpec, parse_spec
from symphony_ai.domain.spec2linear.symphony_policy import (
    effective_dispatch_states,
)
from symphony_ai.domain.spec2linear.traceability import build_traceability_matrix
from symphony_ai.domain.spec2linear.validator import ValidationReport, validate_project_plan
from symphony_ai.integrations.openai.pass_runner import (
    OpenAIPlanningBundle,
    OpenAIPlanningError,
    PassRunner,
)
from symphony_ai.integrations.openai.client import StructuredOutputPassResult
from symphony_ai.shared.errors import InputError
from symphony_ai.shared.ids import build_import_key
from symphony_ai.shared.json import write_json_file

from .artifact_integrity import upsert_artifact_checksums
from .critic_patcher import apply_critic_patches
from .fixture_provider import FixtureProvider
from .quality_repair_service import QualityRepairService, QualityRepairSnapshot


@dataclass(frozen=True, slots=True)
class LLMCallArtifact:
    pass_name: str
    call_index: int
    attempt: int
    model: str
    schema_name: str
    prompt_digest: str
    request_digest: str
    response_digest: str
    prompt_snapshot_path: Path
    request_path: Path
    schema_snapshot_path: Path
    response_path: Path
    context_path: Path | None
    error_path: Path | None
    usage: dict[str, Any] | None
    duration_ms: int
    timeout_seconds: float | None
    payload_bytes: int
    status: str
    error_code: str | None
    error_type: str | None
    failure_kind: str | None
    retryable: bool
    retry_reason: str | None
    estimated_input_tokens: int
    schema_bytes: int
    max_output_tokens: int | None
    profile_snapshot: dict[str, Any] | None
    guardrail_warnings: list[dict[str, Any]] | None
    cache_key: str | None
    response_id: str | None
    response_status: str | None
    incomplete_details: dict[str, Any] | None
    timeout_source: str | None
    poll_count: int
    cancel_requested: bool


@dataclass(frozen=True, slots=True)
class InflightLLMCallArtifact:
    pass_name: str
    call_index: int
    prompt_snapshot_path: Path
    request_path: Path
    schema_snapshot_path: Path
    inflight_path: Path
    context_path: Path | None


@dataclass(frozen=True, slots=True)
class OpenAIAttemptArtifactPaths:
    call_index: int
    prompt_snapshot_path: Path
    request_path: Path
    schema_snapshot_path: Path
    context_path: Path | None


@dataclass(frozen=True, slots=True)
class PlanRunResult:
    run_id: str
    import_key: str
    artifacts_dir: Path
    requirements_path: Path
    spec_preparse_path: Path
    planning_context_path: Path
    plan_graph_path: Path
    traceability_matrix_path: Path
    eligibility_assessments_path: Path
    issue_drafts_path: Path
    issue_review_summaries_path: Path
    critic_result_path: Path
    project_plan_path: Path
    project_plan_validated_path: Path
    validation_report_path: Path
    quality_scorecard_path: Path
    post_repair_audit_path: Path
    repair_report_path: Path
    artifact_checksums_path: Path
    preview_path: Path
    validation_report: ValidationReport
    project_plan: ProjectPlanV1
    quality_scorecard: QualityScorecardV1
    post_repair_audit: PostRepairAuditV1
    repair_report: RepairReportV1
    llm_call_artifacts: list[LLMCallArtifact]
    additional_artifacts: dict[str, Path]


@dataclass(frozen=True, slots=True)
class PreparedPlanRun:
    spec_path: Path
    loaded_spec: LoadedSpec
    parsed_spec: ParsedSpec
    service_name: str
    project_title: str
    run_id: str
    import_key: str
    artifacts_dir: Path


class PlanningArtifactsError(Exception):
    def __init__(
        self,
        cause: OpenAIPlanningError,
        *,
        prepared_run: PreparedPlanRun,
        llm_call_artifacts: list[LLMCallArtifact],
    ) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.prepared_run = prepared_run
        self.llm_call_artifacts = llm_call_artifacts


class Spec2LinearPipeline:
    def __init__(
        self,
        config: Spec2LinearConfig,
        *,
        attempt_started_recorder: Callable[
            [str, str, Path, str, StructuredOutputPassResult], None
        ]
        | None = None,
        attempt_progress_recorder: Callable[
            [str, str, Path, str, StructuredOutputPassResult], None
        ]
        | None = None,
        attempt_finished_recorder: Callable[
            [str, str, Path, str, StructuredOutputPassResult], None
        ]
        | None = None,
    ) -> None:
        self.config = config
        self.fixture_provider = FixtureProvider(config.pipeline.fixtures_root)
        self._attempt_started_recorder = attempt_started_recorder
        self._attempt_progress_recorder = attempt_progress_recorder
        self._attempt_finished_recorder = attempt_finished_recorder

    def prepare_run(
        self,
        spec_path: Path,
        *,
        run_id: str | None = None,
        import_key: str | None = None,
    ) -> PreparedPlanRun:
        loaded_spec = load_spec(spec_path)
        parsed_spec = parse_spec(loaded_spec.text)
        service_name = _resolve_service_name(parsed_spec, spec_path)
        project_title = _resolve_project_title(parsed_spec, spec_path)
        effective_run_id = run_id or loaded_spec.run_id
        effective_import_key = import_key or build_import_key(
            f"{self.config.linear.team_key}:{service_name}",
            loaded_spec.sha256,
        )
        artifacts_dir = self.config.storage.runs_root / effective_run_id
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        (artifacts_dir / "spec.raw.md").write_text(loaded_spec.text, encoding="utf-8")
        return PreparedPlanRun(
            spec_path=spec_path,
            loaded_spec=loaded_spec,
            parsed_spec=parsed_spec,
            service_name=service_name,
            project_title=project_title,
            run_id=effective_run_id,
            import_key=effective_import_key,
            artifacts_dir=artifacts_dir,
        )

    def run_plan(
        self,
        spec_path: Path,
        *,
        run_id: str | None = None,
        import_key: str | None = None,
    ) -> PlanRunResult:
        prepared_run = self.prepare_run(
            spec_path,
            run_id=run_id,
            import_key=import_key,
        )
        return self.run_prepared(prepared_run)

    def run_prepared(self, prepared_run: PreparedPlanRun) -> PlanRunResult:
        try:
            bundle = self._load_planning_bundle(
                run_id=prepared_run.run_id,
                import_key=prepared_run.import_key,
                artifacts_dir=prepared_run.artifacts_dir,
                loaded_spec=prepared_run.loaded_spec,
                parsed_spec=prepared_run.parsed_spec,
                spec_path=prepared_run.spec_path,
            )
        except OpenAIPlanningError as exc:
            llm_call_artifacts = _write_openai_pass_artifacts(
                prepared_run.artifacts_dir,
                exc.raw_pass_results,
            )
            raise PlanningArtifactsError(
                exc,
                prepared_run=prepared_run,
                llm_call_artifacts=llm_call_artifacts,
            ) from exc
        patched_result = apply_critic_patches(
            bundle.plan_graph,
            bundle.issue_drafts,
            bundle.critic_result,
        )
        patched_plan_graph = consolidate_plan_graph(
            patched_result.plan_graph,
            planning_context=bundle.planning_context,
        )
        evaluation = self._evaluate_plan_graph(
            prepared_run=prepared_run,
            bundle=bundle,
            plan_graph=patched_plan_graph,
        )
        repair_service = QualityRepairService(self.config)
        if evaluation.audit.promotion_recommendation == "needs_review":
            evaluation, repair_report = repair_service.execute(
                run_id=prepared_run.run_id,
                artifacts_dir=prepared_run.artifacts_dir,
                planning_context=bundle.planning_context,
                initial_snapshot=evaluation,
                evaluate_candidate=lambda candidate: self._evaluate_plan_graph(
                    prepared_run=prepared_run,
                    bundle=bundle,
                    plan_graph=candidate,
                ),
            )
        else:
            repair_report = RepairReportV1(
                run_id=prepared_run.run_id,
                initial_recommendation=evaluation.audit.promotion_recommendation,
                final_recommendation=evaluation.audit.promotion_recommendation,
                initial_score=evaluation.quality_scorecard.overall_score,
                final_score=evaluation.quality_scorecard.overall_score,
                repaired=False,
                attempts=[],
            )
            write_json_file(
                prepared_run.artifacts_dir / "repair.report.json",
                repair_report.model_dump(by_alias=True),
            )

        patched_plan_graph = evaluation.plan_graph
        patched_eligibility_assessments = evaluation.eligibility_assessments
        patched_issue_drafts = evaluation.issue_drafts
        patched_issue_review_summaries = evaluation.issue_review_summaries
        project_plan = evaluation.project_plan
        validation_report = evaluation.validation_report
        traceability_matrix = evaluation.traceability_matrix
        quality_scorecard = evaluation.quality_scorecard
        audit = evaluation.audit

        requirements_path = prepared_run.artifacts_dir / "requirements.json"
        spec_preparse_path = prepared_run.artifacts_dir / "spec_preparse.json"
        planning_context_path = prepared_run.artifacts_dir / "planning_context.json"
        plan_graph_path = prepared_run.artifacts_dir / "plan_graph.json"
        traceability_matrix_path = (
            prepared_run.artifacts_dir / "traceability_matrix.json"
        )
        eligibility_assessments_path = (
            prepared_run.artifacts_dir / "eligibility_assessments.json"
        )
        issue_drafts_path = prepared_run.artifacts_dir / "issue_drafts.json"
        issue_review_summaries_path = (
            prepared_run.artifacts_dir / "issue_review_summaries.json"
        )
        critic_result_path = prepared_run.artifacts_dir / "critic_result.json"
        project_plan_path = prepared_run.artifacts_dir / "project_plan.json"
        project_plan_validated_path = (
            prepared_run.artifacts_dir / "project_plan.validated.json"
        )
        validation_report_path = prepared_run.artifacts_dir / "validation_report.json"
        quality_scorecard_path = prepared_run.artifacts_dir / "quality_scorecard.json"
        post_repair_audit_path = prepared_run.artifacts_dir / "post_repair_audit.json"
        repair_report_path = prepared_run.artifacts_dir / "repair.report.json"
        artifact_checksums_path = prepared_run.artifacts_dir / "artifact_checksums.json"
        preview_path = prepared_run.artifacts_dir / "preview.md"
        additional_artifact_paths: dict[str, Path] = {}

        for file_name, payload in sorted(bundle.planning_artifacts.items()):
            artifact_path = prepared_run.artifacts_dir / file_name
            write_json_file(artifact_path, payload)
            additional_artifact_paths[file_name] = artifact_path

        write_json_file(requirements_path, bundle.requirements.model_dump(by_alias=True))
        write_json_file(
            spec_preparse_path,
            prepared_run.parsed_spec.preparse.model_dump(by_alias=True),
        )
        write_json_file(
            planning_context_path,
            bundle.planning_context.model_dump(by_alias=True),
        )
        write_json_file(plan_graph_path, patched_plan_graph.model_dump(by_alias=True))
        write_json_file(
            traceability_matrix_path,
            traceability_matrix.model_dump(by_alias=True),
        )
        write_json_file(
            eligibility_assessments_path,
            [item.model_dump(by_alias=True) for item in patched_eligibility_assessments],
        )
        write_json_file(
            issue_drafts_path,
            [item.model_dump(by_alias=True) for item in patched_issue_drafts],
        )
        write_json_file(
            issue_review_summaries_path,
            [item.model_dump(by_alias=True) for item in patched_issue_review_summaries],
        )
        write_json_file(
            critic_result_path,
            bundle.critic_result.model_dump(by_alias=True),
        )
        write_json_file(project_plan_path, project_plan.model_dump(by_alias=True))
        if validation_report.is_valid:
            write_json_file(
                project_plan_validated_path,
                project_plan.model_dump(by_alias=True),
            )
        write_json_file(validation_report_path, validation_report.to_payload())
        write_json_file(quality_scorecard_path, quality_scorecard.model_dump(by_alias=True))
        write_json_file(post_repair_audit_path, audit.model_dump(by_alias=True))
        write_json_file(repair_report_path, repair_report.model_dump(by_alias=True))
        preview_path.write_text(
            render_preview(
                project_plan,
                validation_report,
                traceability_matrix=traceability_matrix,
            ),
            encoding="utf-8",
        )
        upsert_artifact_checksums(
            artifacts_dir=prepared_run.artifacts_dir,
            run_id=prepared_run.run_id,
            named_paths={
                "requirements": requirements_path,
                "spec_preparse": spec_preparse_path,
                "planning_context": planning_context_path,
                "traceability_matrix": traceability_matrix_path,
                "project_plan_validated": project_plan_validated_path,
                "post_repair_audit": post_repair_audit_path,
                "repair_report": repair_report_path,
                **{
                    _artifact_checksum_name(file_name): path
                    for file_name, path in additional_artifact_paths.items()
                },
            },
        )
        llm_call_artifacts = _write_openai_pass_artifacts(
            prepared_run.artifacts_dir,
            bundle.raw_pass_results,
        )

        return PlanRunResult(
            run_id=prepared_run.run_id,
            import_key=prepared_run.import_key,
            artifacts_dir=prepared_run.artifacts_dir,
            requirements_path=requirements_path,
            spec_preparse_path=spec_preparse_path,
            planning_context_path=planning_context_path,
            plan_graph_path=plan_graph_path,
            traceability_matrix_path=traceability_matrix_path,
            eligibility_assessments_path=eligibility_assessments_path,
            issue_drafts_path=issue_drafts_path,
            issue_review_summaries_path=issue_review_summaries_path,
            critic_result_path=critic_result_path,
            project_plan_path=project_plan_path,
            project_plan_validated_path=project_plan_validated_path,
            validation_report_path=validation_report_path,
            quality_scorecard_path=quality_scorecard_path,
            post_repair_audit_path=post_repair_audit_path,
            repair_report_path=repair_report_path,
            artifact_checksums_path=artifact_checksums_path,
            preview_path=preview_path,
            validation_report=validation_report,
            project_plan=project_plan,
            quality_scorecard=quality_scorecard,
            post_repair_audit=audit,
            repair_report=repair_report,
            llm_call_artifacts=llm_call_artifacts,
            additional_artifacts=additional_artifact_paths,
        )

    def _evaluate_plan_graph(
        self,
        *,
        prepared_run: PreparedPlanRun,
        bundle: OpenAIPlanningBundle,
        plan_graph: PlanGraphV1,
    ) -> QualityRepairSnapshot:
        eligibility_assessments = resolve_eligibility_assessments(
            plan_graph,
            planning_context=bundle.planning_context,
        )
        issue_drafts = _build_issue_drafts(
            requirements=bundle.requirements,
            plan_graph=plan_graph,
            eligibility_assessments=eligibility_assessments,
        )
        issue_review_summaries = build_issue_review_summaries(
            list(plan_graph.tasks),
            issue_drafts,
            eligibility_assessments,
            planning_context=bundle.planning_context,
        )
        project_plan = normalize_project_plan(
            run_id=prepared_run.run_id,
            import_key=prepared_run.import_key,
            spec_sha256=prepared_run.loaded_spec.sha256,
            source_spec_path=str(prepared_run.spec_path),
            requirements=bundle.requirements,
            plan_graph=plan_graph,
            issue_drafts=issue_drafts,
            eligibility_assessments=eligibility_assessments,
            critic_result=bundle.critic_result,
            team_key=self.config.linear.team_key,
            project_status_name=self.config.linear.project_status_name,
            active_states=effective_dispatch_states(
                self.config.linear.active_issue_states
            ),
            handoff_state=self.config.linear.handoff_state,
        )
        validation_report = validate_project_plan(
            project_plan,
            max_milestones=self.config.import_settings.max_milestones,
            max_issues=self.config.import_settings.max_issues,
        )
        traceability_matrix = build_traceability_matrix(
            prepared_run.parsed_spec.preparse,
            project_plan,
        )
        quality_scorecard = build_quality_scorecard(
            project_plan,
            planning_context=bundle.planning_context,
            traceability_matrix=traceability_matrix,
        )
        audit = post_repair_audit(
            project_plan,
            validation_report=validation_report,
            quality_scorecard=quality_scorecard,
            planning_context=bundle.planning_context,
            eligibility_assessments=eligibility_assessments,
            issue_review_summaries=issue_review_summaries,
            critic_result=bundle.critic_result,
            traceability_matrix=traceability_matrix,
        )
        return QualityRepairSnapshot(
            plan_graph=plan_graph,
            eligibility_assessments=eligibility_assessments,
            issue_drafts=issue_drafts,
            issue_review_summaries=issue_review_summaries,
            project_plan=project_plan,
            validation_report=validation_report,
            traceability_matrix=traceability_matrix,
            quality_scorecard=quality_scorecard,
            audit=audit,
        )

    def _load_planning_bundle(
        self,
        *,
        run_id: str,
        import_key: str,
        artifacts_dir: Path,
        loaded_spec,
        parsed_spec: ParsedSpec,
        spec_path: Path,
    ) -> OpenAIPlanningBundle:
        if self.config.pipeline.backend == "fixtures":
            service_name = _resolve_service_name(parsed_spec, spec_path)
            fixture_bundle = self.fixture_provider.load(
                service_name=service_name,
            )
            planning_context = _build_fixture_planning_context(
                fixture_bundle.requirements,
                config=self.config,
            )
            eligibility_assessments = resolve_eligibility_assessments(
                fixture_bundle.plan_graph,
                planning_context=planning_context,
            )
            issue_drafts = _build_issue_drafts(
                requirements=fixture_bundle.requirements,
                plan_graph=fixture_bundle.plan_graph,
                eligibility_assessments=eligibility_assessments,
            )
            issue_review_summaries = build_issue_review_summaries(
                list(fixture_bundle.plan_graph.tasks),
                issue_drafts,
                eligibility_assessments,
                planning_context=planning_context,
            )
            return OpenAIPlanningBundle(
                requirements=fixture_bundle.requirements,
                planning_context=planning_context,
                plan_graph=fixture_bundle.plan_graph,
                eligibility_assessments=eligibility_assessments,
                issue_drafts=issue_drafts,
                issue_review_summaries=issue_review_summaries,
                critic_result=fixture_bundle.critic_result,
                raw_pass_results={},
                planning_artifacts=fixture_bundle.planning_artifacts,
            )

        if self.config.pipeline.backend == "openai":
            runner = PassRunner(
                self.config,
                attempt_started_recorder=self._build_attempt_started_recorder(
                    run_id=run_id,
                    import_key=import_key,
                    artifacts_dir=artifacts_dir,
                ),
                attempt_progress_recorder=self._build_attempt_progress_recorder(
                    run_id=run_id,
                    import_key=import_key,
                    artifacts_dir=artifacts_dir,
                ),
                attempt_finished_recorder=self._build_attempt_finished_recorder(
                    run_id=run_id,
                    import_key=import_key,
                    artifacts_dir=artifacts_dir,
                ),
            )
            return runner.run(
                run_id=run_id,
                spec_path=spec_path,
                spec_sha256=loaded_spec.sha256,
                parsed_spec=parsed_spec,
                raw_markdown=loaded_spec.text,
            )

        raise InputError(
            f"Unsupported planning backend: {self.config.pipeline.backend}"
        )

    def _build_attempt_started_recorder(
        self,
        *,
        run_id: str,
        import_key: str,
        artifacts_dir: Path,
    ) -> Callable[[str, StructuredOutputPassResult], None] | None:
        if self._attempt_started_recorder is None:
            return None

        def _record(pass_name: str, result: StructuredOutputPassResult) -> None:
            self._attempt_started_recorder(
                run_id,
                import_key,
                artifacts_dir,
                pass_name,
                result,
            )

        return _record

    def _build_attempt_finished_recorder(
        self,
        *,
        run_id: str,
        import_key: str,
        artifacts_dir: Path,
    ) -> Callable[[str, StructuredOutputPassResult], None] | None:
        if self._attempt_finished_recorder is None:
            return None

        def _record(pass_name: str, result: StructuredOutputPassResult) -> None:
            self._attempt_finished_recorder(
                run_id,
                import_key,
                artifacts_dir,
                pass_name,
                result,
            )

        return _record

    def _build_attempt_progress_recorder(
        self,
        *,
        run_id: str,
        import_key: str,
        artifacts_dir: Path,
    ) -> Callable[[str, StructuredOutputPassResult], None] | None:
        if self._attempt_progress_recorder is None:
            return None

        def _record(pass_name: str, result: StructuredOutputPassResult) -> None:
            self._attempt_progress_recorder(
                run_id,
                import_key,
                artifacts_dir,
                pass_name,
                result,
            )

        return _record


def _resolve_service_name(parsed_spec: ParsedSpec, spec_path: Path) -> str:
    raw_value = parsed_spec.front_matter.get("service_name")
    if isinstance(raw_value, str) and raw_value:
        return raw_value
    return spec_path.stem


def _resolve_project_title(parsed_spec: ParsedSpec, spec_path: Path) -> str:
    raw_value = parsed_spec.front_matter.get("title")
    if isinstance(raw_value, str) and raw_value.strip():
        return raw_value.strip()
    return _resolve_service_name(parsed_spec, spec_path)


def _artifact_checksum_name(file_name: str) -> str:
    stem = file_name.removesuffix(".json")
    normalized = stem.replace(".", "_").replace("-", "_")
    return f"planning_{normalized}"


def _build_fixture_planning_context(
    requirements: SpecFactsV1,
    *,
    config: Spec2LinearConfig,
) -> PlanningContextV1:
    return build_planning_context(
        requirements,
        planning_constraints={
            "max_milestones": config.import_settings.max_milestones,
            "max_issues": config.import_settings.max_issues,
            "active_states": effective_dispatch_states(config.linear.active_issue_states),
            "handoff_state": config.linear.handoff_state,
        },
        organization_defaults={
            "team_key": config.linear.team_key,
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )


def _build_issue_drafts(
    *,
    requirements: SpecFactsV1,
    plan_graph: PlanGraphV1,
    eligibility_assessments: list[EligibilityAssessmentV1],
) -> list[IssueDescriptionDraftV1]:
    milestones = {item.temp_id: item for item in plan_graph.milestones}
    epics = {item.temp_id: item for item in plan_graph.epics}
    eligibility_by_id = {item.task_temp_id: item for item in eligibility_assessments}
    drafts: list[IssueDescriptionDraftV1] = []
    for task in sorted(plan_graph.tasks, key=lambda item: (item.order, item.temp_id)):
        milestone = milestones.get(task.milestone_ref)
        epic = epics.get(task.parent_temp_id)
        eligibility = eligibility_by_id.get(task.temp_id)
        if milestone is None or epic is None or eligibility is None:
            continue
        drafts.append(
            materialize_issue_description(
                project=plan_graph.project,
                milestone=milestone,
                epic=epic,
                task=task,
                eligibility=eligibility,
                requirements=requirements,
            )
        )
    return drafts


def _rerender_issue_drafts(
    *,
    requirements: SpecFactsV1,
    plan_graph: PlanGraphV1,
    issue_drafts: list[IssueDescriptionDraftV1],
    rerender_task_ids: set[str],
) -> list[IssueDescriptionDraftV1]:
    _ = (issue_drafts, rerender_task_ids)
    planning_context = build_planning_context(
        requirements,
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo", "In Progress"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    )
    eligibility_assessments = resolve_eligibility_assessments(
        plan_graph,
        planning_context=planning_context,
    )
    return _build_issue_drafts(
        requirements=requirements,
        plan_graph=plan_graph,
        eligibility_assessments=eligibility_assessments,
    )


def _write_openai_pass_artifacts(
    artifacts_dir: Path,
    raw_pass_results: dict[str, list[Any]],
) -> list[LLMCallArtifact]:
    llm_calls: list[LLMCallArtifact] = []
    for pass_name, results in raw_pass_results.items():
        request_payload: Any = (
            results[0].request_payload
            if len(results) == 1
            else [result.request_payload for result in results]
        )
        response_payload: Any = (
            _response_artifact_payload(results[0], pass_name=pass_name)
            if len(results) == 1
            else [
                _response_artifact_payload(result, pass_name=pass_name)
                for result in results
            ]
        )
        write_json_file(artifacts_dir / f"{pass_name}.request.json", request_payload)
        write_json_file(artifacts_dir / f"{pass_name}.response.json", response_payload)
        schema_payload: Any
        if len(results) == 1:
            schema_payload = results[0].schema_snapshot
        else:
            schema_payload = [result.schema_snapshot for result in results]
        write_json_file(artifacts_dir / f"{pass_name}.schema.json", schema_payload)
        context_results = [
            result.context_payload for result in results if result.context_payload is not None
        ]
        if context_results:
            context_payload: Any = (
                context_results[0]
                if len(context_results) == 1
                else context_results
            )
            write_json_file(artifacts_dir / f"{pass_name}.context.json", context_payload)
        resolved_call_indexes = _resolve_call_indexes(results)
        for result, call_index in zip(results, resolved_call_indexes, strict=False):
            llm_calls.append(
                write_openai_attempt_outcome_artifact(
                    artifacts_dir,
                    pass_name=pass_name,
                    result=result,
                    attempt_count=len(results),
                    call_index=call_index,
                )
            )
    return llm_calls


def write_openai_inflight_artifact(
    artifacts_dir: Path,
    *,
    pass_name: str,
    result: StructuredOutputPassResult,
) -> InflightLLMCallArtifact:
    base_paths = _write_openai_attempt_base_artifacts(
        artifacts_dir,
        pass_name=pass_name,
        result=result,
        call_index=_call_index_for_result(result),
    )
    inflight_path = (
        artifacts_dir / f"{pass_name}.inflight.{base_paths.call_index}.json"
    )
    write_json_file(inflight_path, _inflight_artifact_payload(result, pass_name=pass_name))
    return InflightLLMCallArtifact(
        pass_name=pass_name,
        call_index=base_paths.call_index,
        prompt_snapshot_path=base_paths.prompt_snapshot_path,
        request_path=base_paths.request_path,
        schema_snapshot_path=base_paths.schema_snapshot_path,
        inflight_path=inflight_path,
        context_path=base_paths.context_path,
    )


def write_openai_attempt_outcome_artifact(
    artifacts_dir: Path,
    *,
    pass_name: str,
    result: Any,
    attempt_count: int,
    call_index: int | None = None,
) -> LLMCallArtifact:
    base_paths = _write_openai_attempt_base_artifacts(
        artifacts_dir,
        pass_name=pass_name,
        result=result,
        call_index=call_index or _call_index_for_result(result),
    )
    response_payload = _response_artifact_payload(result, pass_name=pass_name)
    response_path = artifacts_dir / f"{pass_name}.response.{base_paths.call_index}.json"
    write_json_file(response_path, response_payload)
    error_path = None
    if result.error_payload is not None:
        error_path = artifacts_dir / f"{pass_name}.error.{base_paths.call_index}.json"
        write_json_file(
            error_path,
            _error_artifact_payload(
                result,
                pass_name=pass_name,
                attempt_count=attempt_count,
            ),
        )
    return LLMCallArtifact(
        pass_name=pass_name,
        call_index=base_paths.call_index,
        attempt=result.attempt,
        model=result.model,
        schema_name=result.schema_name,
        prompt_digest=_sha256_text("\n".join([result.system_prompt, result.user_prompt])),
        request_digest=_sha256_json(result.request_payload),
        response_digest=_sha256_json(response_payload),
        prompt_snapshot_path=base_paths.prompt_snapshot_path,
        request_path=base_paths.request_path,
        schema_snapshot_path=base_paths.schema_snapshot_path,
        response_path=response_path,
        context_path=base_paths.context_path,
        error_path=error_path,
        usage=result.usage,
        duration_ms=result.duration_ms,
        timeout_seconds=result.timeout_seconds,
        payload_bytes=result.payload_bytes,
        status=result.status,
        error_code=result.error_code,
        error_type=result.error_type,
        failure_kind=result.failure_kind,
        retryable=result.retryable,
        retry_reason=result.retry_reason,
        estimated_input_tokens=result.estimated_input_tokens,
        schema_bytes=result.schema_bytes,
        max_output_tokens=result.max_output_tokens,
        profile_snapshot=result.profile_snapshot,
        guardrail_warnings=result.guardrail_warnings,
        cache_key=result.cache_key,
        response_id=result.response_id,
        response_status=result.response_status,
        incomplete_details=result.incomplete_details,
        timeout_source=result.timeout_source,
        poll_count=result.poll_count,
        cancel_requested=result.cancel_requested,
    )


def _write_openai_attempt_base_artifacts(
    artifacts_dir: Path,
    *,
    pass_name: str,
    result: Any,
    call_index: int,
) -> OpenAIAttemptArtifactPaths:
    prompt_snapshot_path = artifacts_dir / f"{pass_name}.prompt.{call_index}.txt"
    prompt_snapshot_path.write_text(
        "\n\n".join(
            [
                "## System Prompt",
                result.system_prompt,
                "## User Prompt",
                result.user_prompt,
            ]
        ),
        encoding="utf-8",
    )
    request_path = artifacts_dir / f"{pass_name}.request.{call_index}.json"
    schema_snapshot_path = artifacts_dir / f"{pass_name}.schema.{call_index}.json"
    context_path = (
        artifacts_dir / f"{pass_name}.context.{call_index}.json"
        if result.context_payload is not None
        else None
    )
    write_json_file(request_path, result.request_payload)
    write_json_file(schema_snapshot_path, result.schema_snapshot)
    if context_path is not None:
        write_json_file(context_path, result.context_payload)
        write_json_file(
            artifacts_dir / f"{pass_name}.context.json",
            result.context_payload,
        )
    return OpenAIAttemptArtifactPaths(
        call_index=call_index,
        prompt_snapshot_path=prompt_snapshot_path,
        request_path=request_path,
        schema_snapshot_path=schema_snapshot_path,
        context_path=context_path,
    )


def _response_artifact_payload(result: Any, *, pass_name: str) -> dict[str, Any]:
    return {
        "pass_name": pass_name,
        "call_index": _call_index_for_result(result),
        "attempt": result.attempt,
        "status": result.status,
        "duration_ms": result.duration_ms,
        "timeout_seconds": result.timeout_seconds,
        "payload_bytes": result.payload_bytes,
        "estimated_input_tokens": result.estimated_input_tokens,
        "schema_bytes": result.schema_bytes,
        "max_output_tokens": result.max_output_tokens,
        "profile": result.profile_snapshot or {},
        "guardrail_warnings": result.guardrail_warnings or [],
        "cache_key": result.cache_key,
        "usage": result.usage or {},
        "error_code": result.error_code,
        "error_type": result.error_type,
        "failure_kind": result.failure_kind,
        "retryable": result.retryable,
        "retry_reason": result.retry_reason,
        "response_id": result.response_id,
        "response_status": result.response_status,
        "incomplete_details": result.incomplete_details,
        "timeout_source": result.timeout_source,
        "poll_count": result.poll_count,
        "cancel_requested": result.cancel_requested,
        "response": result.raw_response,
    }


def _error_artifact_payload(
    result: Any,
    *,
    pass_name: str,
    attempt_count: int,
) -> dict[str, Any]:
    return {
        "failed_stage": pass_name,
        "call_index": _call_index_for_result(result),
        "attempt": result.attempt,
        "attempt_count": attempt_count,
        "timeout_seconds": result.timeout_seconds,
        "duration_ms": result.duration_ms,
        "payload_bytes": result.payload_bytes,
        "estimated_input_tokens": result.estimated_input_tokens,
        "schema_bytes": result.schema_bytes,
        "max_output_tokens": result.max_output_tokens,
        "error": {
            "code": result.error_code,
            "type": result.error_type,
            "retryable": result.retryable,
            "retry_reason": result.retry_reason,
            "payload": result.error_payload or {},
        },
        "response_id": result.response_id,
        "response_status": result.response_status,
        "incomplete_details": result.incomplete_details,
        "timeout_source": result.timeout_source,
        "poll_count": result.poll_count,
        "cancel_requested": result.cancel_requested,
        "profile": result.profile_snapshot or {},
        "guardrail_warnings": result.guardrail_warnings or [],
        "cache_key": result.cache_key,
    }


def _inflight_artifact_payload(result: Any, *, pass_name: str) -> dict[str, Any]:
    return {
        "pass_name": pass_name,
        "call_index": _call_index_for_result(result),
        "attempt": result.attempt,
        "status": result.status,
        "timeout_seconds": result.timeout_seconds,
        "payload_bytes": result.payload_bytes,
        "estimated_input_tokens": result.estimated_input_tokens,
        "schema_bytes": result.schema_bytes,
        "max_output_tokens": result.max_output_tokens,
        "profile": result.profile_snapshot or {},
        "guardrail_warnings": result.guardrail_warnings or [],
        "response_id": result.response_id,
        "response_status": result.response_status,
        "request": result.request_payload,
    }


def _call_index_for_result(result: Any) -> int:
    call_index = getattr(result, "call_index", None)
    if isinstance(call_index, int) and call_index > 0:
        return call_index
    return int(result.attempt)


def _resolve_call_indexes(results: list[Any]) -> list[int]:
    resolved: list[int] = []
    used = {
        int(call_index)
        for result in results
        if isinstance((call_index := getattr(result, "call_index", None)), int)
        and call_index > 0
    }
    next_fallback = 1
    for result in results:
        call_index = getattr(result, "call_index", None)
        if isinstance(call_index, int) and call_index > 0:
            resolved.append(call_index)
            continue
        while next_fallback in used:
            next_fallback += 1
        used.add(next_fallback)
        resolved.append(next_fallback)
        next_fallback += 1
    return resolved


def _sha256_json(payload: Any) -> str:
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _sha256_text(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()
