from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from itertools import count
from pathlib import Path
import re
from threading import Lock
from typing import Callable

from symphony_ai.contracts.spec2linear.config import (
    ResolvedOpenAIPassProfile,
    Spec2LinearConfig,
)
from symphony_ai.contracts.spec2linear.critic_repair import CriticRepairResultV1
from symphony_ai.contracts.spec2linear.eligibility import EligibilityAssessmentV1
from symphony_ai.contracts.spec2linear.issue_draft import IssueDescriptionDraftV1
from symphony_ai.contracts.spec2linear.issue_polish import IssueDescriptionPolishV1
from symphony_ai.contracts.spec2linear.issue_review_summary import IssueReviewSummaryV1
from symphony_ai.contracts.spec2linear.plan_graph import Epic, PlanGraphV1, Task
from symphony_ai.contracts.spec2linear.planning_context import PlanningContextV1
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1
from symphony_ai.contracts.spec2linear.workstream_plan import (
    WorkstreamDescriptorV1,
    WorkstreamPlanV1,
)
from symphony_ai.contracts.spec2linear.workstream_tasks import (
    WorkstreamTaskBundleV1,
)
from symphony_ai.domain.spec2linear.eligibility import resolve_eligibility_assessments
from symphony_ai.domain.spec2linear.issue_materializer import materialize_issue_description
from symphony_ai.domain.spec2linear.issue_review_summary import (
    build_issue_review_summaries,
)
from symphony_ai.domain.spec2linear.planning_context import build_planning_context
from symphony_ai.domain.spec2linear.symphony_policy import (
    effective_dispatch_states,
)
from symphony_ai.domain.spec2linear.spec_parser import ParsedSpec, compact_preparse_for_pass_b
from symphony_ai.shared.errors import InputError, Spec2LinearError
from symphony_ai.shared.errors import LLMTimeoutError

from .client import (
    OpenAIResponsesClient,
    StructuredOutputPassExecution,
    StructuredOutputPassError,
    StructuredOutputPassResult,
)
from .prompt_loader import load_prompt_set


@dataclass(frozen=True, slots=True)
class OpenAIPlanningBundle:
    requirements: SpecFactsV1
    planning_context: PlanningContextV1
    plan_graph: PlanGraphV1
    eligibility_assessments: list[EligibilityAssessmentV1]
    issue_drafts: list[IssueDescriptionDraftV1]
    issue_review_summaries: list[IssueReviewSummaryV1]
    critic_result: CriticRepairResultV1
    raw_pass_results: dict[str, list[StructuredOutputPassResult]]
    planning_artifacts: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _MatrixBlockSummary:
    title: str
    show_condition: str | None
    question_count: int
    answer_types: tuple[str, ...]


class OpenAIPlanningError(Spec2LinearError):
    def __init__(
        self,
        message: str,
        *,
        pass_name: str,
        error_code: str,
        error_type: str | None,
        attempt_count: int,
        raw_pass_results: dict[str, list[StructuredOutputPassResult]],
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.pass_name = pass_name
        self.error_type = error_type
        self.attempt_count = attempt_count
        self.raw_pass_results = raw_pass_results


PassAttemptStartedRecorder = Callable[[str, StructuredOutputPassResult], None]
PassAttemptProgressRecorder = Callable[[str, StructuredOutputPassResult], None]
PassAttemptFinishedRecorder = Callable[[str, StructuredOutputPassResult], None]


class PassRunner:
    def __init__(
        self,
        config: Spec2LinearConfig,
        client: OpenAIResponsesClient | None = None,
        attempt_started_recorder: PassAttemptStartedRecorder | None = None,
        attempt_progress_recorder: PassAttemptProgressRecorder | None = None,
        attempt_finished_recorder: PassAttemptFinishedRecorder | None = None,
    ) -> None:
        self._config = config
        self._client = client or OpenAIResponsesClient(
            api_key=config.secrets.openai_api_key.get_secret_value(),
            timeout_seconds=float(config.openai.timeout_seconds),
            max_retries=int(config.openai.max_retries),
        )
        self._attempt_started_recorder = attempt_started_recorder
        self._attempt_progress_recorder = attempt_progress_recorder
        self._attempt_finished_recorder = attempt_finished_recorder
        self._prompts = load_prompt_set(config)
        self._cache_root = config.storage.runs_root / "_pass_cache"
        self._cache_root.mkdir(parents=True, exist_ok=True)
        self._call_index_lock = Lock()
        self._call_index_counters: dict[str, count] = {}
        self._runtime_call_index_lock = Lock()
        self._runtime_call_indexes: dict[tuple[str, int, str], int] = {}

    def run(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        parsed_spec: ParsedSpec,
        raw_markdown: str,
    ) -> OpenAIPlanningBundle:
        if not raw_markdown.strip():
            raise InputError("OpenAI backend requires a readable specification markdown.")

        organization_defaults = _build_organization_defaults(self._config)
        safe_markdown = _redact_sensitive_content(raw_markdown)
        compact_pass_a_markdown = _compact_spec_markdown_for_pass_a(safe_markdown)
        safe_front_matter = _redact_json_payload(parsed_spec.front_matter)
        raw_pass_results: dict[str, list[StructuredOutputPassResult]] = {}
        pass_a_payload = {
            "run_context": _build_run_context(run_id, spec_path, spec_sha256),
            "front_matter": safe_front_matter,
            "organization_defaults": organization_defaults,
            "spec_md": compact_pass_a_markdown,
        }
        pass_a = self._execute_single_pass(
            "pass_a",
            raw_pass_results,
            lambda profile, attempt_number_base: self._run_pass_a(
                payload=pass_a_payload,
                profile=profile,
                attempt_number_base=attempt_number_base,
            ),
            spec_sha256=spec_sha256,
            context_payload=pass_a_payload,
        )
        requirements = SpecFactsV1.model_validate(pass_a.parsed)

        planning_constraints = {
            "max_milestones": self._config.import_settings.max_milestones,
            "max_issues": self._config.import_settings.max_issues,
            "active_states": effective_dispatch_states(
                self._config.linear.active_issue_states
            ),
            "handoff_state": self._config.linear.handoff_state,
        }
        planning_context = build_planning_context(
            requirements,
            planning_constraints=planning_constraints,
            organization_defaults=organization_defaults,
        )
        plan_graph, planning_artifacts = self._run_hierarchical_pass_b(
            run_id=run_id,
            spec_path=spec_path,
            spec_sha256=spec_sha256,
            parsed_spec=parsed_spec,
            planning_context=planning_context,
            raw_pass_results=raw_pass_results,
        )

        eligibility_assessments = resolve_eligibility_assessments(
            plan_graph,
            planning_context=planning_context,
        )
        issue_drafts = _build_deterministic_issue_drafts(
            requirements=requirements,
            plan_graph=plan_graph,
            eligibility_assessments=eligibility_assessments,
        )
        if self._config.openai.enable_issue_polish:
            issue_drafts = self._run_pass_c(
                run_id=run_id,
                spec_path=spec_path,
                spec_sha256=spec_sha256,
                plan_graph=plan_graph,
                issue_drafts=issue_drafts,
                eligibility_assessments=eligibility_assessments,
                raw_pass_results=raw_pass_results,
            )
        issue_review_summaries = build_issue_review_summaries(
            list(plan_graph.tasks),
            issue_drafts,
            eligibility_assessments,
            planning_context=planning_context,
        )

        pass_d = self._execute_single_pass(
            "pass_d",
            raw_pass_results,
            lambda profile, attempt_number_base: self._run_pass_d(
                run_id=run_id,
                spec_path=spec_path,
                spec_sha256=spec_sha256,
                planning_context=planning_context,
                plan_graph=plan_graph,
                eligibility_assessments=eligibility_assessments,
                issue_review_summaries=issue_review_summaries,
                profile=profile,
                attempt_number_base=attempt_number_base,
            ),
            spec_sha256=spec_sha256,
            context_payload={
                "planning_context": planning_context.model_dump(by_alias=True),
                "task_count": len(plan_graph.tasks),
            },
        )
        critic_result = CriticRepairResultV1.model_validate(pass_d.parsed)

        return OpenAIPlanningBundle(
            requirements=requirements,
            planning_context=planning_context,
            plan_graph=plan_graph,
            eligibility_assessments=eligibility_assessments,
            issue_drafts=issue_drafts,
            issue_review_summaries=issue_review_summaries,
            critic_result=critic_result,
            raw_pass_results=raw_pass_results,
            planning_artifacts=planning_artifacts,
        )

    def _run_hierarchical_pass_b(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        parsed_spec: ParsedSpec,
        planning_context: PlanningContextV1,
        raw_pass_results: dict[str, list[StructuredOutputPassResult]],
    ) -> tuple[PlanGraphV1, dict[str, object]]:
        run_context = _build_run_context(run_id, spec_path, spec_sha256)
        planning_context_payload = planning_context.model_dump(by_alias=True)
        compact_preparse = compact_preparse_for_pass_b(parsed_spec.preparse)
        pass_b1_payload = {
            "run_context": run_context,
            "planning_context": planning_context_payload,
            "spec_preparse": compact_preparse,
        }
        pass_b1_cache_payload = {
            "planning_context": planning_context_payload,
            "spec_preparse": compact_preparse,
        }
        pass_b1 = self._execute_single_pass(
            "pass_b1",
            raw_pass_results,
            lambda profile, attempt_number_base: self._run_pass_b1(
                payload=pass_b1_payload,
                planning_context=planning_context_payload,
                profile=profile,
                attempt_number_base=attempt_number_base,
            ),
            spec_sha256=spec_sha256,
            context_payload=planning_context_payload,
            task_payload=pass_b1_cache_payload,
            profile_name="pass_b",
            prompt_name="pass_b1",
            schema_name="workstream_plan_v1",
        )
        workstream_plan = WorkstreamPlanV1.model_validate(pass_b1.parsed)

        task_bundles: list[WorkstreamTaskBundleV1] = []
        pass_b2_payloads: list[dict[str, object]] = []
        pass_b4_payloads: list[dict[str, object]] = []
        repaired_workstream_ids: list[str] = []
        retried_workstream_ids: list[str] = []
        reused_workstream_ids: list[str] = []

        for workstream in sorted(workstream_plan.workstreams, key=lambda item: item.order):
            workstream_preparse = _compact_preparse_for_workstream(
                parsed_spec.preparse,
                workstream,
            )
            payload = {
                "run_context": run_context,
                "planning_context": planning_context_payload,
                "workstream": workstream.model_dump(by_alias=True),
                "spec_preparse": workstream_preparse,
            }
            cache_payload = {
                "planning_context": planning_context_payload,
                "workstream": workstream.model_dump(by_alias=True),
                "spec_preparse": workstream_preparse,
            }
            pass_b2_payloads.append(payload)
            try:
                pass_b2 = self._execute_single_pass(
                    "pass_b2",
                    raw_pass_results,
                    lambda profile, attempt_number_base, payload=payload: self._run_pass_b2(
                        payload=payload,
                        workstream=workstream.model_dump(by_alias=True),
                        profile=profile,
                        attempt_number_base=attempt_number_base,
                    ),
                    spec_sha256=spec_sha256,
                    context_payload={"workstream_id": workstream.temp_id},
                    task_payload=cache_payload,
                    cache_scope="workstream",
                    profile_name="pass_b",
                    prompt_name="pass_b2",
                    schema_name="workstream_task_bundle_v1",
                    append_results=True,
                )
                if pass_b2.status == "reused":
                    reused_workstream_ids.append(workstream.temp_id)
                elif pass_b2.attempt > 1:
                    retried_workstream_ids.append(workstream.temp_id)
                bundle = _normalize_workstream_task_bundle(
                    WorkstreamTaskBundleV1.model_validate(pass_b2.parsed),
                    workstream,
                )
            except OpenAIPlanningError as exc:
                failure_payload = {
                    "run_context": run_context,
                    "planning_context": planning_context_payload,
                    "workstream": workstream.model_dump(by_alias=True),
                    "spec_preparse": workstream_preparse,
                    "failure": _planning_failure_payload(exc),
                }
                failure_cache_payload = {
                    "planning_context": planning_context_payload,
                    "workstream": workstream.model_dump(by_alias=True),
                    "spec_preparse": workstream_preparse,
                    "failure": _planning_failure_payload(exc),
                }
                pass_b4_payloads.append(failure_payload)
                pass_b4 = self._execute_single_pass(
                    "pass_b4",
                    raw_pass_results,
                    lambda profile, attempt_number_base, payload=failure_payload: self._run_pass_b4(
                        payload=payload,
                        workstream=workstream.model_dump(by_alias=True),
                        profile=profile,
                        attempt_number_base=attempt_number_base,
                    ),
                    spec_sha256=spec_sha256,
                    context_payload={"workstream_id": workstream.temp_id},
                    task_payload=failure_cache_payload,
                    cache_scope="workstream",
                    profile_name="pass_b",
                    prompt_name="pass_b4",
                    schema_name="workstream_task_bundle_v1",
                    append_results=True,
                )
                repaired_workstream_ids.append(workstream.temp_id)
                if pass_b4.status == "reused":
                    reused_workstream_ids.append(workstream.temp_id)
                bundle = _normalize_workstream_task_bundle(
                    WorkstreamTaskBundleV1.model_validate(pass_b4.parsed),
                    workstream,
                )
            task_bundles.append(bundle)

        pass_b3_payload = {
            "run_context": run_context,
            "planning_context": planning_context_payload,
            "workstream_plan": workstream_plan.model_dump(by_alias=True),
            "workstream_task_bundles": [
                bundle.model_dump(by_alias=True) for bundle in task_bundles
            ],
        }
        pass_b3_cache_payload = {
            "planning_context": planning_context_payload,
            "workstream_plan": workstream_plan.model_dump(by_alias=True),
            "workstream_task_bundles": [
                bundle.model_dump(by_alias=True) for bundle in task_bundles
            ],
        }
        pass_b3 = self._execute_single_pass(
            "pass_b3",
            raw_pass_results,
            lambda profile, attempt_number_base: self._run_pass_b3(
                payload=pass_b3_payload,
                planning_context=planning_context_payload,
                profile=profile,
                attempt_number_base=attempt_number_base,
            ),
            spec_sha256=spec_sha256,
            context_payload={
                "workstream_ids": [item.temp_id for item in workstream_plan.workstreams],
                "workstream_count": len(workstream_plan.workstreams),
            },
            task_payload=pass_b3_cache_payload,
            profile_name="pass_b",
            prompt_name="pass_b3",
            schema_name="plan_graph_v1",
        )
        stitched_plan_graph = _overlay_workstream_structure(
            PlanGraphV1.model_validate(pass_b3.parsed),
            workstream_plan=workstream_plan,
        )

        planning_artifacts = _build_pass_b_artifacts(
            planning_context=planning_context_payload,
            pass_b1_payload=pass_b1_payload,
            pass_b2_payloads=pass_b2_payloads,
            pass_b4_payloads=pass_b4_payloads,
            workstream_plan=workstream_plan,
            task_bundles=task_bundles,
            stitched_plan_graph=stitched_plan_graph,
            repaired_workstream_ids=repaired_workstream_ids,
            retried_workstream_ids=retried_workstream_ids,
            reused_workstream_ids=reused_workstream_ids,
        )
        return stitched_plan_graph, planning_artifacts

    def _execute_single_pass(
        self,
        pass_name: str,
        raw_pass_results: dict[str, list[StructuredOutputPassResult]],
        runner: Callable[
            [ResolvedOpenAIPassProfile, int], StructuredOutputPassExecution
        ],
        *,
        spec_sha256: str,
        context_payload: dict[str, object] | None = None,
        task_payload: dict[str, object] | None = None,
        cache_scope: str = "global",
        profile_name: str | None = None,
        prompt_name: str | None = None,
        schema_name: str | None = None,
        append_results: bool = False,
    ) -> StructuredOutputPassResult:
        resolved_profile_name = profile_name or pass_name
        resolved_prompt_name = prompt_name or pass_name
        resolved_schema_name = schema_name or _schema_name_for_pass(pass_name)
        profile = self._config.openai.resolve_profile(  # type: ignore[arg-type]
            resolved_profile_name
        )
        cache_key = _build_cache_key(
            spec_sha256=spec_sha256,
            pass_name=pass_name,
            prompt_text=self._prompts[resolved_prompt_name],
            schema_name=resolved_schema_name,
            profile=profile,
            context_payload=context_payload,
            task_payload=task_payload,
            cache_scope=cache_scope,
        )
        assign_call_index, normalized_profile_snapshot = self._build_call_index_assigner(
            pass_name=pass_name,
            profile=profile,
        )

        def _with_profile_snapshot(
            result: StructuredOutputPassResult,
            *,
            profile_snapshot: dict[str, object],
        ) -> StructuredOutputPassResult:
            merged_snapshot = dict(result.profile_snapshot or profile_snapshot)
            merged_snapshot["pass_name"] = pass_name
            return replace(result, profile_snapshot=merged_snapshot)

        def _record_attempts(results: list[StructuredOutputPassResult]) -> None:
            normalized = [assign_call_index(item) for item in results]
            if append_results:
                raw_pass_results[pass_name] = [
                    *raw_pass_results.get(pass_name, []),
                    *normalized,
                ]
            else:
                raw_pass_results[pass_name] = normalized

        cached = self._load_cached_result(pass_name, cache_key)
        if cached is not None:
            reused = assign_call_index(
                _with_profile_snapshot(
                    replace(
                        cached,
                        status="reused",
                        duration_ms=0,
                        attempt=1,
                        retryable=False,
                        retry_reason="cache.hit",
                        cache_key=cache_key,
                    ),
                    profile_snapshot=normalized_profile_snapshot,
                )
            )
            _record_attempts([reused])
            return reused
        try:
            execution = runner(profile, 0)
        except StructuredOutputPassError as exc:
            fallback_profile = _build_timeout_fallback_profile(
                profile,
                exc.results,
            )
            if fallback_profile is not None:
                fallback_profile_snapshot = _profile_snapshot_for_pass(
                    fallback_profile,
                    pass_name,
                )
                primary_attempts = [
                    assign_call_index(
                        _with_profile_snapshot(
                            replace(
                                attempt,
                                cache_key=cache_key,
                                retryable=True,
                                retry_reason="policy.timeout_fallback",
                            ),
                            profile_snapshot=normalized_profile_snapshot,
                        )
                    )
                    for attempt in exc.results
                ]
                try:
                    execution = runner(fallback_profile, len(primary_attempts))
                except StructuredOutputPassError as fallback_exc:
                    fallback_attempts = [
                        assign_call_index(
                            _with_profile_snapshot(
                                replace(
                                    attempt,
                                    cache_key=cache_key,
                                ),
                                profile_snapshot=fallback_profile_snapshot,
                            )
                        )
                        for attempt in fallback_exc.results
                    ]
                    all_attempts = [*primary_attempts, *fallback_attempts]
                    _record_attempts(all_attempts)
                    final_attempt = all_attempts[-1]
                    raise OpenAIPlanningError(
                        _result_error_message(final_attempt),
                        pass_name=pass_name,
                        error_code=final_attempt.error_code or exc.error_code,
                        error_type=final_attempt.error_type,
                        attempt_count=len(all_attempts),
                        raw_pass_results=dict(raw_pass_results),
                    ) from fallback_exc
                attempts = [
                    *primary_attempts,
                    *[
                        assign_call_index(
                            _with_profile_snapshot(
                                replace(
                                    attempt,
                                    cache_key=cache_key,
                                ),
                                profile_snapshot=fallback_profile_snapshot,
                            )
                        )
                        for attempt in execution.attempts
                    ],
                ]
                _record_attempts(attempts)
                final_result = attempts[-1]
                if final_result.status == "success":
                    self._save_cached_result(pass_name, cache_key, final_result)
                return final_result
            _record_attempts(
                [
                    _with_profile_snapshot(
                        attempt,
                        profile_snapshot=normalized_profile_snapshot,
                    )
                    for attempt in exc.results
                ]
            )
            raise OpenAIPlanningError(
                exc.message,
                pass_name=pass_name,
                error_code=exc.error_code,
                error_type=exc.error_type,
                attempt_count=len(exc.results),
                raw_pass_results=dict(raw_pass_results),
            ) from exc
        attempts = [
            assign_call_index(
                _with_profile_snapshot(
                    replace(
                        attempt,
                        cache_key=cache_key,
                    ),
                    profile_snapshot=normalized_profile_snapshot,
                )
            )
            for attempt in execution.attempts
        ]
        _record_attempts(attempts)
        final_result = attempts[-1]
        if final_result.status == "success":
            self._save_cached_result(pass_name, cache_key, final_result)
        return final_result

    def _load_cached_result(
        self,
        pass_name: str,
        cache_key: str,
    ) -> StructuredOutputPassResult | None:
        cache_path = self._cache_root / pass_name / f"{cache_key}.json"
        if not cache_path.exists():
            return None
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        return StructuredOutputPassResult(**payload)

    def _save_cached_result(
        self,
        pass_name: str,
        cache_key: str,
        result: StructuredOutputPassResult,
    ) -> None:
        cache_dir = self._cache_root / pass_name
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_path = cache_dir / f"{cache_key}.json"
        cache_path.write_text(
            json.dumps(
                _result_to_cache_payload(result),
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            ),
            encoding="utf-8",
        )

    def _build_call_index_assigner(
        self,
        *,
        pass_name: str,
        profile: ResolvedOpenAIPassProfile,
    ) -> tuple[
        Callable[[StructuredOutputPassResult], StructuredOutputPassResult],
        dict[str, object],
    ]:
        profile_snapshot = profile.model_dump(mode="json", by_alias=True)
        profile_snapshot["pass_name"] = pass_name

        def _assign(
            result: StructuredOutputPassResult,
        ) -> StructuredOutputPassResult:
            return self._assign_runtime_call_index(pass_name, result)

        return _assign, profile_snapshot

    def _assign_runtime_call_index(
        self,
        pass_name: str,
        result: StructuredOutputPassResult,
    ) -> StructuredOutputPassResult:
        call_index = result.call_index
        if isinstance(call_index, int) and call_index > 0:
            return result
        request_fingerprint = sha256(
            json.dumps(
                {
                    "attempt": result.attempt,
                    "request": result.request_payload,
                    "response_id": result.response_id,
                    "schema_name": result.schema_name,
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()
        key = (pass_name, result.attempt, request_fingerprint)
        with self._runtime_call_index_lock:
            assigned = self._runtime_call_indexes.get(key)
            if assigned is None:
                counter = self._call_index_counters.setdefault(pass_name, count(1))
                assigned = next(counter)
                self._runtime_call_indexes[key] = assigned
        return replace(result, call_index=assigned)

    def _run_pass_a(
        self,
        *,
        payload: dict[str, object],
        profile: ResolvedOpenAIPassProfile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return self._client.create_structured_output(
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            store=bool(profile.store),
            schema_name="spec_facts_v1",
            schema=SpecFactsV1,
            system_prompt=self._prompts["pass_a"],
            user_prompt=_json_prompt(payload),
            timeout_seconds=float(profile.timeout_seconds),
            max_retries=int(profile.max_retries),
            max_output_tokens=profile.max_output_tokens,
            profile_snapshot=_profile_snapshot_for_pass(profile, "pass_a"),
            budget_thresholds=_budget_thresholds_for_profile(profile),
            attempt_number_base=attempt_number_base,
            attempt_started=self._build_attempt_started_callback("pass_a"),
            attempt_progressed=self._build_attempt_progress_callback("pass_a"),
            attempt_finished=self._build_attempt_finished_callback("pass_a"),
        )

    def _run_pass_b(
        self,
        *,
        payload: dict[str, object],
        planning_context: dict[str, object],
        profile: ResolvedOpenAIPassProfile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return self._client.create_structured_output(
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            store=bool(profile.store),
            schema_name="plan_graph_v1",
            schema=PlanGraphV1,
            system_prompt=self._prompts["pass_b"],
            context_payload=planning_context,
            user_prompt=_json_prompt(payload),
            timeout_seconds=float(profile.timeout_seconds),
            max_retries=int(profile.max_retries),
            max_output_tokens=profile.max_output_tokens,
            profile_snapshot=_profile_snapshot_for_pass(profile, "pass_b"),
            budget_thresholds=_budget_thresholds_for_profile(profile),
            attempt_number_base=attempt_number_base,
            attempt_started=self._build_attempt_started_callback("pass_b"),
            attempt_progressed=self._build_attempt_progress_callback("pass_b"),
            attempt_finished=self._build_attempt_finished_callback("pass_b"),
        )

    def _run_pass_b1(
        self,
        *,
        payload: dict[str, object],
        planning_context: dict[str, object],
        profile: ResolvedOpenAIPassProfile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return self._client.create_structured_output(
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            store=bool(profile.store),
            schema_name="workstream_plan_v1",
            schema=WorkstreamPlanV1,
            system_prompt=self._prompts["pass_b1"],
            context_payload=planning_context,
            user_prompt=_json_prompt(payload),
            timeout_seconds=float(profile.timeout_seconds),
            max_retries=int(profile.max_retries),
            max_output_tokens=profile.max_output_tokens,
            profile_snapshot=_profile_snapshot_for_pass(profile, "pass_b1"),
            budget_thresholds=_budget_thresholds_for_profile(profile),
            attempt_number_base=attempt_number_base,
            attempt_started=self._build_attempt_started_callback("pass_b1"),
            attempt_progressed=self._build_attempt_progress_callback("pass_b1"),
            attempt_finished=self._build_attempt_finished_callback("pass_b1"),
        )

    def _run_pass_b2(
        self,
        *,
        payload: dict[str, object],
        workstream: dict[str, object],
        profile: ResolvedOpenAIPassProfile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return self._client.create_structured_output(
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            store=bool(profile.store),
            schema_name="workstream_task_bundle_v1",
            schema=WorkstreamTaskBundleV1,
            system_prompt=self._prompts["pass_b2"],
            context_payload={"workstream": workstream},
            user_prompt=_json_prompt(payload),
            timeout_seconds=float(profile.timeout_seconds),
            max_retries=int(profile.max_retries),
            max_output_tokens=profile.max_output_tokens,
            profile_snapshot=_profile_snapshot_for_pass(profile, "pass_b2"),
            budget_thresholds=_budget_thresholds_for_profile(profile),
            attempt_number_base=attempt_number_base,
            attempt_started=self._build_attempt_started_callback("pass_b2"),
            attempt_progressed=self._build_attempt_progress_callback("pass_b2"),
            attempt_finished=self._build_attempt_finished_callback("pass_b2"),
        )

    def _run_pass_b3(
        self,
        *,
        payload: dict[str, object],
        planning_context: dict[str, object],
        profile: ResolvedOpenAIPassProfile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return self._client.create_structured_output(
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            store=bool(profile.store),
            schema_name="plan_graph_v1",
            schema=PlanGraphV1,
            system_prompt=self._prompts["pass_b3"],
            context_payload=planning_context,
            user_prompt=_json_prompt(payload),
            timeout_seconds=float(profile.timeout_seconds),
            max_retries=int(profile.max_retries),
            max_output_tokens=profile.max_output_tokens,
            profile_snapshot=_profile_snapshot_for_pass(profile, "pass_b3"),
            budget_thresholds=_budget_thresholds_for_profile(profile),
            attempt_number_base=attempt_number_base,
            attempt_started=self._build_attempt_started_callback("pass_b3"),
            attempt_progressed=self._build_attempt_progress_callback("pass_b3"),
            attempt_finished=self._build_attempt_finished_callback("pass_b3"),
        )

    def _run_pass_b4(
        self,
        *,
        payload: dict[str, object],
        workstream: dict[str, object],
        profile: ResolvedOpenAIPassProfile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return self._client.create_structured_output(
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            store=bool(profile.store),
            schema_name="workstream_task_bundle_v1",
            schema=WorkstreamTaskBundleV1,
            system_prompt=self._prompts["pass_b4"],
            context_payload={"workstream": workstream},
            user_prompt=_json_prompt(payload),
            timeout_seconds=float(profile.timeout_seconds),
            max_retries=int(profile.max_retries),
            max_output_tokens=profile.max_output_tokens,
            profile_snapshot=_profile_snapshot_for_pass(profile, "pass_b4"),
            budget_thresholds=_budget_thresholds_for_profile(profile),
            attempt_number_base=attempt_number_base,
            attempt_started=self._build_attempt_started_callback("pass_b4"),
            attempt_progressed=self._build_attempt_progress_callback("pass_b4"),
            attempt_finished=self._build_attempt_finished_callback("pass_b4"),
        )

    def _run_pass_c(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        plan_graph: PlanGraphV1,
        issue_drafts: list[IssueDescriptionDraftV1],
        eligibility_assessments: list[EligibilityAssessmentV1],
        raw_pass_results: dict[str, list[StructuredOutputPassResult]],
    ) -> list[IssueDescriptionDraftV1]:
        milestones = {item.temp_id: item for item in plan_graph.milestones}
        epics = {item.temp_id: item for item in plan_graph.epics}
        draft_by_id = {item.task_temp_id: item for item in issue_drafts}
        eligibility_by_id = {item.task_temp_id: item for item in eligibility_assessments}

        ordered_tasks = sorted(plan_graph.tasks, key=lambda item: item.order)
        profile = self._config.openai.resolve_profile("pass_c")
        call_index_counter = count(1)
        call_index_lock = Lock()

        def next_call_index() -> int:
            with call_index_lock:
                return next(call_index_counter)

        def submit_task(task: Task) -> StructuredOutputPassExecution:
            attempt_call_indexes: dict[int, int] = {}

            def assign_call_index(
                result: StructuredOutputPassResult,
            ) -> StructuredOutputPassResult:
                call_index = result.call_index
                if call_index is None:
                    call_index = attempt_call_indexes.get(result.attempt)
                if call_index is None:
                    call_index = next_call_index()
                attempt_call_indexes[result.attempt] = call_index
                if result.call_index == call_index:
                    return result
                return replace(result, call_index=call_index)

            def build_callback(
                recorder: PassAttemptStartedRecorder
                | PassAttemptProgressRecorder
                | PassAttemptFinishedRecorder
                | None,
            ) -> Callable[[StructuredOutputPassResult], None] | None:
                if recorder is None:
                    return None

                def _callback(result: StructuredOutputPassResult) -> None:
                    recorder("pass_c", assign_call_index(result))

                return _callback

            payload = {
                "run_context": _build_run_context(run_id, spec_path, spec_sha256),
                "project_context": {
                    "project_title": plan_graph.project.title,
                    "milestone_name": milestones[task.milestone_ref].name,
                    "epic_title": epics[task.parent_temp_id].title,
                },
                "task": task.model_dump(by_alias=True),
                "eligibility": eligibility_by_id[task.temp_id].model_dump(by_alias=True),
                "deterministic_issue_draft": {
                    "schema_version": "1.0",
                    "task_temp_id": task.temp_id,
                    "description_md": draft_by_id[task.temp_id].description_md,
                },
            }
            cache_key = _build_cache_key(
                spec_sha256=spec_sha256,
                pass_name="pass_c",
                prompt_text=self._prompts["pass_c"],
                schema_name="issue_description_polish_v1",
                profile=profile,
                context_payload={"task_temp_id": task.temp_id},
                task_payload=payload,
                cache_scope="task",
            )
            cached = self._load_cached_result("pass_c", cache_key)
            if cached is not None:
                reused = replace(
                    cached,
                    status="reused",
                    duration_ms=0,
                    attempt=1,
                    retryable=False,
                    retry_reason="cache.hit",
                    cache_key=cache_key,
                    call_index=next_call_index(),
                    profile_snapshot=profile.model_dump(mode="json", by_alias=True),
                )
                return StructuredOutputPassExecution(
                    final_result=reused,
                    attempts=[reused],
                )
            execution = self._client.create_structured_output(
                model=profile.model,
                reasoning_effort=profile.reasoning_effort,
                store=bool(profile.store),
                schema_name=f"issue_description_polish_v1_{task.temp_id.lower()}",
                schema=IssueDescriptionPolishV1,
                system_prompt=self._prompts["pass_c"],
                user_prompt=_json_prompt(payload),
                context_payload={"task_temp_id": task.temp_id},
                timeout_seconds=float(profile.timeout_seconds),
                max_retries=int(profile.max_retries),
                max_output_tokens=profile.max_output_tokens,
                profile_snapshot=profile.model_dump(mode="json", by_alias=True),
                budget_thresholds=_budget_thresholds_for_profile(profile),
                attempt_started=build_callback(self._attempt_started_recorder),
                attempt_progressed=build_callback(self._attempt_progress_recorder),
                attempt_finished=build_callback(self._attempt_finished_recorder),
            )
            attempts = [
                replace(assign_call_index(attempt), cache_key=cache_key)
                for attempt in execution.attempts
            ]
            final_result = attempts[-1]
            if final_result.status == "success":
                self._save_cached_result("pass_c", cache_key, final_result)
            return StructuredOutputPassExecution(
                final_result=final_result,
                attempts=attempts,
            )

        max_workers = max(1, int(self._config.openai.max_pass_c_workers))
        if max_workers == 1 or len(ordered_tasks) <= 1:
            results: list[IssueDescriptionDraftV1] = []
            attempt_results: list[StructuredOutputPassResult] = []
            for task in ordered_tasks:
                try:
                    execution = submit_task(task)
                except StructuredOutputPassError as exc:
                    raw_pass_results["pass_c"] = [*attempt_results, *exc.results]
                    raise OpenAIPlanningError(
                        exc.message,
                        pass_name="pass_c",
                        error_code=exc.error_code,
                        error_type=exc.error_type,
                        attempt_count=len(exc.results),
                        raw_pass_results=dict(raw_pass_results),
                    ) from exc
                polish = IssueDescriptionPolishV1.model_validate(execution.final_result.parsed)
                results.append(
                    draft_by_id[task.temp_id].model_copy(
                        update={"description_md": polish.description_md}
                    )
                )
                attempt_results.extend(execution.attempts)
            raw_pass_results["pass_c"] = attempt_results
            return results
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(submit_task, task) for task in ordered_tasks]
            results: list[IssueDescriptionDraftV1] = []
            attempt_results = []
            for task, future in zip(ordered_tasks, futures, strict=True):
                try:
                    execution = future.result()
                except StructuredOutputPassError as exc:
                    raw_pass_results["pass_c"] = [*attempt_results, *exc.results]
                    raise OpenAIPlanningError(
                        exc.message,
                        pass_name="pass_c",
                        error_code=exc.error_code,
                        error_type=exc.error_type,
                        attempt_count=len(exc.results),
                        raw_pass_results=dict(raw_pass_results),
                    ) from exc
                polish = IssueDescriptionPolishV1.model_validate(execution.final_result.parsed)
                results.append(
                    draft_by_id[task.temp_id].model_copy(
                        update={"description_md": polish.description_md}
                    )
                )
                attempt_results.extend(execution.attempts)
            raw_pass_results["pass_c"] = attempt_results
            return results

    def _run_pass_d(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        planning_context: PlanningContextV1,
        plan_graph: PlanGraphV1,
        eligibility_assessments: list[EligibilityAssessmentV1],
        issue_review_summaries: list[IssueReviewSummaryV1],
        profile: ResolvedOpenAIPassProfile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        validation_constraints = {
            "max_milestones": self._config.import_settings.max_milestones,
            "max_issues": self._config.import_settings.max_issues,
            "require_symphony_ready_for_agent_tasks": True,
        }
        return self._client.create_structured_output(
            model=profile.model,
            reasoning_effort=profile.reasoning_effort,
            store=bool(profile.store),
            schema_name="critic_repair_result_v1",
            schema=CriticRepairResultV1,
            system_prompt=self._prompts["pass_d"],
            user_prompt=_json_prompt(
                {
                    "run_context": _build_run_context(run_id, spec_path, spec_sha256),
                    "planning_context": planning_context.model_dump(by_alias=True),
                    "plan_graph": plan_graph.model_dump(by_alias=True),
                    "eligibility_assessments": [
                        item.model_dump(by_alias=True)
                        for item in eligibility_assessments
                    ],
                    "issue_review_summaries": [
                        item.model_dump(by_alias=True)
                        for item in issue_review_summaries
                    ],
                    "validation_constraints": validation_constraints,
                    "optional_issue_polish_mode": bool(
                        self._config.openai.enable_issue_polish
                    ),
                }
            ),
            timeout_seconds=float(profile.timeout_seconds),
            max_retries=int(profile.max_retries),
            max_output_tokens=profile.max_output_tokens,
            profile_snapshot=_profile_snapshot_for_pass(profile, "pass_d"),
            budget_thresholds=_budget_thresholds_for_profile(profile),
            attempt_number_base=attempt_number_base,
            attempt_started=self._build_attempt_started_callback("pass_d"),
            attempt_progressed=self._build_attempt_progress_callback("pass_d"),
            attempt_finished=self._build_attempt_finished_callback("pass_d"),
        )

    def _build_attempt_started_callback(
        self,
        pass_name: str,
    ) -> Callable[[StructuredOutputPassResult], None] | None:
        if self._attempt_started_recorder is None:
            return None

        def _callback(result: StructuredOutputPassResult) -> None:
            self._attempt_started_recorder(
                pass_name,
                self._assign_runtime_call_index(pass_name, result),
            )

        return _callback

    def _build_attempt_finished_callback(
        self,
        pass_name: str,
    ) -> Callable[[StructuredOutputPassResult], None] | None:
        if self._attempt_finished_recorder is None:
            return None

        def _callback(result: StructuredOutputPassResult) -> None:
            self._attempt_finished_recorder(
                pass_name,
                self._assign_runtime_call_index(pass_name, result),
            )

        return _callback

    def _build_attempt_progress_callback(
        self,
        pass_name: str,
    ) -> Callable[[StructuredOutputPassResult], None] | None:
        if self._attempt_progress_recorder is None:
            return None

        def _callback(result: StructuredOutputPassResult) -> None:
            self._attempt_progress_recorder(
                pass_name,
                self._assign_runtime_call_index(pass_name, result),
            )

        return _callback


def _build_run_context(run_id: str, spec_path: Path, spec_sha256: str) -> dict[str, str]:
    return {
        "run_id": run_id,
        "spec_sha256": spec_sha256,
        "source_name": spec_path.name,
    }


def _build_organization_defaults(config: Spec2LinearConfig) -> dict[str, object]:
    return {
        "team_key": config.linear.team_key,
        "project_status_name": config.linear.project_status_name,
        "active_states": effective_dispatch_states(config.linear.active_issue_states),
        "handoff_state": config.linear.handoff_state,
        "label_groups": ["type/*", "exec/*", "area/*"],
    }


def _build_pass_b_context(requirements: SpecFactsV1) -> dict[str, object]:
    return build_planning_context(
        requirements,
        planning_constraints={
            "max_milestones": 8,
            "max_issues": 80,
            "active_states": ["Todo"],
            "handoff_state": "Human Review",
        },
        organization_defaults={
            "team_key": "CORE",
            "label_groups": ["type/*", "exec/*", "area/*"],
        },
    ).model_dump(by_alias=True)


def _compact_issue_drafts_for_critic(
    issue_drafts: list[IssueDescriptionDraftV1],
) -> list[IssueDescriptionDraftV1]:
    return [
        draft.model_copy(
            update={
                "description_md": _compact_issue_review_markdown(
                    draft.description_md
                ),
            }
        )
        for draft in issue_drafts
    ]


def _compact_issue_review_markdown(value: str) -> str:
    sections = _parse_markdown_sections(value)
    if not sections:
        return _compact_text(value, max_length=1200) or value

    compacted_sections: list[str] = []
    for title, content in sections.items():
        compacted = _compact_issue_section(title, content)
        if compacted is None:
            continue
        compacted_sections.append(f"## {title}\n{compacted}")
    return "\n\n".join(compacted_sections).strip() or value


def _parse_markdown_sections(value: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current_title: str | None = None
    current_lines: list[str] = []
    for line in value.splitlines():
        if line.startswith("## "):
            if current_title is not None:
                sections[current_title] = "\n".join(current_lines).strip()
            current_title = line[3:].strip()
            current_lines = []
            continue
        if current_title is not None:
            current_lines.append(line)
    if current_title is not None:
        sections[current_title] = "\n".join(current_lines).strip()
    return sections


def _compact_issue_section(title: str, content: str) -> str | None:
    if not content.strip():
        return None
    compactors = {
        "Context": lambda: _compact_paragraph_section(content, max_length=260),
        "Goal": lambda: _compact_paragraph_section(content, max_length=200),
        "In Scope": lambda: _compact_bullet_section(content, limit=4, max_length=120),
        "Out of Scope": lambda: _compact_bullet_section(content, limit=3, max_length=120),
        "Deliverable": lambda: _compact_paragraph_section(content, max_length=200),
        "Acceptance Criteria": lambda: _compact_checkbox_section(
            content,
            limit=4,
            max_length=120,
        ),
        "Validation": lambda: _compact_validation_section(content, limit=5),
        "Dependencies": lambda: _compact_bullet_section(content, limit=4, max_length=120),
        "Execution Notes": lambda: _compact_bullet_section(
            content,
            limit=4,
            max_length=120,
        ),
        "Done When": lambda: _compact_paragraph_section(content, max_length=200),
        "Missing Information": lambda: _compact_bullet_section(
            content,
            limit=4,
            max_length=120,
        ),
    }
    compact = compactors.get(title, lambda: _compact_paragraph_section(content, max_length=180))
    return compact()


def _compact_paragraph_section(content: str, *, max_length: int) -> str:
    paragraph = _compact_text(" ".join(content.split()), max_length=max_length)
    return paragraph or "- none"


def _compact_bullet_section(
    content: str,
    *,
    limit: int,
    max_length: int,
) -> str:
    items = _extract_markdown_items(content)
    if not items:
        paragraph = _compact_paragraph_section(content, max_length=max_length)
        return f"- {paragraph}" if paragraph != "- none" else paragraph
    compacted = _compact_list(items, limit=limit, max_length=max_length)
    return "\n".join(f"- {item}" for item in compacted)


def _compact_checkbox_section(
    content: str,
    *,
    limit: int,
    max_length: int,
) -> str:
    items = _extract_markdown_items(content)
    if not items:
        paragraph = _compact_paragraph_section(content, max_length=max_length)
        return f"- [ ] {paragraph}" if paragraph != "- none" else "- [ ] none"
    compacted = _compact_list(items, limit=limit, max_length=max_length)
    return "\n".join(f"- [ ] {item}" for item in compacted)


def _compact_validation_section(content: str, *, limit: int) -> str:
    commands = _extract_markdown_items(content)
    compacted = _compact_list(commands, limit=limit, max_length=140)
    if not compacted:
        compacted = ["# Validation steps remain unresolved."]
    return "```bash\n" + "\n".join(compacted) + "\n```"


def _compact_spec_markdown_for_pass_a(value: str) -> str:
    first_section_match = re.search(r"^## ", value, flags=re.MULTILINE)
    if first_section_match is None:
        return value

    sections = _parse_markdown_sections(value)
    if not sections:
        return value

    preamble = value[: first_section_match.start()].strip()
    compacted_sections: list[str] = []
    has_compaction = False
    for title, content in sections.items():
        if "Матрица анкеты" in title:
            compacted_content = _compact_survey_matrix_section(content)
            compacted_sections.append(f"## {title}\n{compacted_content}")
            has_compaction = True
            continue
        compacted_sections.append(f"## {title}\n{content}")

    if not has_compaction:
        return value

    parts = [part for part in [preamble, *compacted_sections] if part]
    return "\n\n".join(parts).strip() + "\n"


def _compact_survey_matrix_section(content: str) -> str:
    intro_lines: list[str] = []
    blocks = _extract_matrix_block_summaries(content, intro_lines=intro_lines)
    intro = _compact_text(" ".join(intro_lines), max_length=240)
    lines = [
        "_Compacted appendix summary for Pass A. Detailed matrix rows are omitted to keep requirement extraction focused on block structure, conditional rules, and question coverage._",
    ]
    if intro:
        lines.append(intro)
    if not blocks:
        fallback = _compact_text(content, max_length=1200)
        if fallback is not None:
            lines.append(fallback)
        return "\n\n".join(lines).strip()

    total_questions = sum(block.question_count for block in blocks)
    lines.append(f"- blocks: {len(blocks)}")
    lines.append(f"- matrix_rows: {total_questions}")
    for block in blocks:
        summary = (
            f"- {block.title}; "
            f"{block.show_condition or 'Показ блока: не указан'}; "
            f"question_rows={block.question_count}"
        )
        if block.answer_types:
            summary += f"; answer_types={', '.join(block.answer_types)}"
        lines.append(summary)
    return "\n".join(lines).strip()


def _extract_matrix_block_summaries(
    content: str,
    *,
    intro_lines: list[str] | None = None,
) -> list[_MatrixBlockSummary]:
    summaries: list[_MatrixBlockSummary] = []
    current_title: str | None = None
    current_show_condition: str | None = None
    current_question_count = 0
    current_answer_types: list[str] = []

    def _flush_block() -> None:
        nonlocal current_title
        nonlocal current_show_condition
        nonlocal current_question_count
        nonlocal current_answer_types
        if current_title is None:
            return
        summaries.append(
            _MatrixBlockSummary(
                title=current_title,
                show_condition=current_show_condition,
                question_count=current_question_count,
                answer_types=tuple(current_answer_types),
            )
        )
        current_title = None
        current_show_condition = None
        current_question_count = 0
        current_answer_types = []

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("**Блок "):
            _flush_block()
            current_title = line.strip("*")
            continue
        if current_title is None:
            if intro_lines is not None:
                intro_lines.append(line)
            continue
        if line.startswith("*Показ блока:"):
            current_show_condition = line.strip("*")
            continue
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 2:
            continue
        if _is_table_separator_row(cells):
            continue
        first_cell = cells[0]
        if not first_cell or "Код / machine key" in first_cell:
            continue
        current_question_count += 1
        answer_type = _compact_text(cells[1], max_length=36)
        if (
            answer_type
            and answer_type not in current_answer_types
            and len(current_answer_types) < 4
        ):
            current_answer_types.append(answer_type)

    _flush_block()
    return summaries


def _is_table_separator_row(cells: list[str]) -> bool:
    normalized_cells = [cell.replace(" ", "") for cell in cells if cell.strip()]
    if not normalized_cells:
        return False
    return all(set(cell) <= {"-"} for cell in normalized_cells)


def _compact_interface_reference(
    *,
    method: str | None,
    path_or_topic: str | None,
    protocol: str | None,
) -> str | None:
    parts = [part for part in [method, path_or_topic] if part]
    if protocol and protocol not in {"http", "https"}:
        parts.append(f"via {protocol}")
    if not parts:
        return None
    return _compact_text(" ".join(parts), max_length=80)


def _extract_markdown_items(content: str) -> list[str]:
    items: list[str] = []
    for raw_line in content.splitlines():
        normalized = raw_line.strip()
        if not normalized or normalized.startswith("```"):
            continue
        normalized = re.sub(r"^[-*]\s+\[[xX ]\]\s*", "", normalized)
        normalized = re.sub(r"^[-*]\s+", "", normalized)
        normalized = re.sub(r"^\d+\.\s+", "", normalized)
        if normalized:
            items.append(normalized)
    return items


def _build_upstream_task_summaries(
    task: Task,
    tasks: dict[str, Task],
) -> list[dict[str, object]]:
    summaries: list[dict[str, object]] = []
    for dependency in task.dependencies:
        upstream = tasks.get(dependency)
        if upstream is None:
            continue
        summaries.append(
            {
                "temp_id": upstream.temp_id,
                "title": upstream.title,
                "summary": upstream.summary,
                "deliverable": upstream.deliverable,
                "done_when": upstream.done_when,
            }
        )
    return summaries


def _compact_list(values: list[str], *, limit: int = 8, max_length: int = 240) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = value.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(_compact_text(normalized, max_length=max_length))
        if len(deduped) >= limit:
            break
    return deduped


def _compact_text(value: str | None, *, max_length: int = 240) -> str | None:
    if value is None:
        return None
    normalized = " ".join(value.split())
    if len(normalized) <= max_length:
        return normalized
    return normalized[: max_length - 3].rstrip() + "..."


def _json_prompt(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)


def _schema_name_for_pass(pass_name: str) -> str:
    return {
        "pass_a": "spec_facts_v1",
        "pass_b": "plan_graph_v1",
        "pass_b1": "workstream_plan_v1",
        "pass_b2": "workstream_task_bundle_v1",
        "pass_b3": "plan_graph_v1",
        "pass_b4": "workstream_task_bundle_v1",
        "pass_c": "issue_description_polish_v1",
        "pass_d": "critic_repair_result_v1",
    }[pass_name]


def _build_deterministic_issue_drafts(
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


def _profile_snapshot_for_pass(
    profile: ResolvedOpenAIPassProfile,
    pass_name: str,
) -> dict[str, object]:
    snapshot = profile.model_dump(mode="json", by_alias=True)
    snapshot["pass_name"] = pass_name
    return snapshot


def _normalize_workstream_task_bundle(
    bundle: WorkstreamTaskBundleV1,
    workstream: WorkstreamDescriptorV1,
) -> WorkstreamTaskBundleV1:
    normalized_tasks = [
        task.model_copy(
            update={
                "parent_temp_id": workstream.temp_id,
                "milestone_ref": workstream.milestone_ref,
            }
        )
        for task in bundle.tasks
    ]
    return bundle.model_copy(
        update={
            "workstream_id": workstream.temp_id,
            "workstream_title": workstream.title,
            "milestone_ref": workstream.milestone_ref,
            "tasks": normalized_tasks,
        }
    )


def _overlay_workstream_structure(
    plan_graph: PlanGraphV1,
    *,
    workstream_plan: WorkstreamPlanV1,
) -> PlanGraphV1:
    epics = [
        Epic(
            temp_id=workstream.temp_id,
            milestone_ref=workstream.milestone_ref,
            title=workstream.title,
            summary=workstream.summary,
            goal=workstream.goal,
            acceptance_criteria=list(workstream.acceptance_criteria),
            labels=list(workstream.labels),
            order=workstream.order,
        )
        for workstream in workstream_plan.workstreams
    ]
    return plan_graph.model_copy(
        update={
            "project": workstream_plan.project,
            "milestones": list(workstream_plan.milestones),
            "epics": epics,
            "planning_assumptions": list(workstream_plan.planning_assumptions),
            "open_questions": list(workstream_plan.open_questions),
            "coverage_summary": workstream_plan.coverage_summary,
            "planning_confidence": workstream_plan.planning_confidence,
        }
    )


def _planning_failure_payload(exc: OpenAIPlanningError) -> dict[str, object]:
    return {
        "pass_name": exc.pass_name,
        "error_code": exc.error_code,
        "error_type": exc.error_type,
        "attempt_count": exc.attempt_count,
        "message": exc.message,
    }


def _build_pass_b_artifacts(
    *,
    planning_context: dict[str, object],
    pass_b1_payload: dict[str, object],
    pass_b2_payloads: list[dict[str, object]],
    pass_b4_payloads: list[dict[str, object]],
    workstream_plan: WorkstreamPlanV1,
    task_bundles: list[WorkstreamTaskBundleV1],
    stitched_plan_graph: PlanGraphV1,
    repaired_workstream_ids: list[str],
    retried_workstream_ids: list[str],
    reused_workstream_ids: list[str],
) -> dict[str, object]:
    artifacts: dict[str, object] = {
        "pass_b1.workstreams.json": workstream_plan.model_dump(by_alias=True),
        "pass_b3.stitch.json": stitched_plan_graph.model_dump(by_alias=True),
        "pass_b.request.json": {
            "pass_b1": pass_b1_payload,
            "pass_b2": pass_b2_payloads,
            "pass_b4": pass_b4_payloads,
        },
        "pass_b.context.json": {
            "planning_context": planning_context,
            "workstream_ids": [item.temp_id for item in workstream_plan.workstreams],
            "workstream_count": len(workstream_plan.workstreams),
        },
        "pass_b.response.json": {
            "workstream_plan": workstream_plan.model_dump(by_alias=True),
            "workstream_task_bundles": [
                bundle.model_dump(by_alias=True) for bundle in task_bundles
            ],
            "stitched_plan_graph": stitched_plan_graph.model_dump(by_alias=True),
            "repaired_workstream_ids": repaired_workstream_ids,
            "retried_workstream_ids": retried_workstream_ids,
            "reused_workstream_ids": reused_workstream_ids,
        },
    }
    for bundle in task_bundles:
        artifacts[f"pass_b2.tasks.{bundle.workstream_id}.json"] = bundle.model_dump(
            by_alias=True
        )
    for workstream_id in repaired_workstream_ids:
        matching = next(
            bundle for bundle in task_bundles if bundle.workstream_id == workstream_id
        )
        artifacts[f"pass_b4.repair.{workstream_id}.json"] = matching.model_dump(
            by_alias=True
        )
    return artifacts


def _compact_preparse_for_workstream(
    preparse,
    workstream: WorkstreamDescriptorV1,
) -> dict[str, object]:
    keyword_tokens = {
        token
        for value in (
            workstream.title,
            workstream.summary,
            workstream.goal,
            *workstream.required_concerns,
            *workstream.repo_path_families,
            *workstream.labels,
        )
        for token in re.findall(r"[a-zа-я0-9._-]+", value.lower())
        if len(token) > 2
    }
    relevant_categories = _workstream_relevant_categories(workstream)
    compact = compact_preparse_for_pass_b(preparse)
    sections = [
        section
        for section in compact["sections"]
        if section.get("category") in relevant_categories
        or _contains_keyword_match(section, keyword_tokens)
    ]
    requirements = [
        requirement
        for requirement in compact["requirements"]
        if requirement.get("category") in relevant_categories
        or _contains_keyword_match(requirement, keyword_tokens)
    ]
    if not sections:
        sections = list(compact["sections"][:8])
    if not requirements:
        requirements = list(compact["requirements"][:24])
    return {
        "schema_version": compact["schema_version"],
        "category_distribution": compact["category_distribution"],
        "sections": sections[:12],
        "requirements": requirements[:32],
    }


def _workstream_relevant_categories(
    workstream: WorkstreamDescriptorV1,
) -> set[str]:
    labels_and_concerns = " ".join(
        [
            workstream.title,
            workstream.summary,
            *workstream.labels,
            *workstream.required_concerns,
        ]
    ).lower()
    categories: set[str] = {"purpose", "scope"}
    mapping = {
        "api": "api",
        "data": "data",
        "db": "data",
        "migration": "constraint",
        "security": "security",
        "observability": "nfr",
        "testing": "testing",
        "infra": "deployment",
        "deploy": "deployment",
        "integration": "integration",
        "docs": "testing",
    }
    for hint, category in mapping.items():
        if hint in labels_and_concerns:
            categories.add(category)
    return categories


def _contains_keyword_match(
    payload: dict[str, object],
    keyword_tokens: set[str],
) -> bool:
    if not keyword_tokens:
        return False
    haystack = json.dumps(payload, ensure_ascii=False, sort_keys=True).lower()
    return any(token in haystack for token in keyword_tokens)


def _build_cache_key(
    *,
    spec_sha256: str,
    pass_name: str,
    prompt_text: str,
    schema_name: str,
    profile: ResolvedOpenAIPassProfile,
    context_payload: dict[str, object] | None,
    task_payload: dict[str, object] | None,
    cache_scope: str,
) -> str:
    prompt_digest = sha256(prompt_text.encode("utf-8")).hexdigest()
    schema_digest = sha256(schema_name.encode("utf-8")).hexdigest()
    config_digest = sha256(
        json.dumps(
            profile.model_dump(mode="json", by_alias=True),
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    context_digest = sha256(
        json.dumps(
            context_payload or {},
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    task_digest = sha256(
        json.dumps(
            task_payload or {},
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    return sha256(
        ":".join(
            [
                pass_name,
                cache_scope,
                spec_sha256,
                prompt_digest,
                schema_digest,
                config_digest,
                context_digest,
                task_digest,
            ]
        ).encode("utf-8")
    ).hexdigest()


def _result_to_cache_payload(result: StructuredOutputPassResult) -> dict[str, object]:
    return asdict(
        replace(
            result,
            retry_reason=None,
            cache_key=None,
            call_index=None,
        )
    )


def _build_timeout_fallback_profile(
    profile: ResolvedOpenAIPassProfile,
    results: list[StructuredOutputPassResult],
) -> ResolvedOpenAIPassProfile | None:
    if profile.timeout_fallback is None:
        return None
    if not results:
        return None
    if any(result.error_code != LLMTimeoutError.error_code for result in results):
        return None
    fallback = profile.timeout_fallback
    return profile.model_copy(
        update={
            "reasoning_effort": fallback.reasoning_effort or profile.reasoning_effort,
            "timeout_seconds": fallback.timeout_seconds or profile.timeout_seconds,
            "max_retries": (
                fallback.max_retries
                if fallback.max_retries is not None
                else 0
            ),
            "max_output_tokens": (
                fallback.max_output_tokens
                if fallback.max_output_tokens is not None
                else profile.max_output_tokens
            ),
            "budget": profile.budget.model_copy(
                update=fallback.budget.model_dump(
                    mode="json",
                    by_alias=True,
                    exclude_none=True,
                )
            ),
            "timeout_fallback": None,
        }
    )


def _budget_thresholds_for_profile(
    profile: ResolvedOpenAIPassProfile,
) -> dict[str, object]:
    thresholds: dict[str, object] = profile.budget.model_dump(mode="json", by_alias=True)
    thresholds["budget_source"] = profile.budget_source
    thresholds["model_max_input_tokens"] = profile.model_caps.input_tokens
    thresholds["model_max_output_tokens"] = profile.model_caps.output_tokens
    thresholds["working_max_output_tokens"] = profile.working_limits.output_tokens
    return thresholds


def _result_error_message(result: StructuredOutputPassResult) -> str:
    if isinstance(result.error_payload, dict):
        error = result.error_payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                return message
    return "OpenAI structured output request failed."


SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*['\"]?([^\s'\"`]+)"),
    re.compile(r"(?i)bearer\s+[a-z0-9._\-]+"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]+@"),
]


def _redact_sensitive_content(value: str) -> str:
    redacted = value
    for pattern in SECRET_PATTERNS:
        redacted = pattern.sub(_redaction_replacement, redacted)
    return redacted


def _redact_json_payload(value: object) -> object:
    if isinstance(value, dict):
        return {
            str(key): (
                "[REDACTED]"
                if _is_sensitive_key(str(key)) and isinstance(item, str)
                else _redact_json_payload(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_json_payload(item) for item in value]
    if isinstance(value, str):
        return _redact_sensitive_content(value)
    return value


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower()
    return any(token in normalized for token in ("token", "secret", "password", "api_key", "apikey"))


def _redaction_replacement(match: re.Match[str]) -> str:
    text = match.group(0)
    separator = ":" if ":" in text else "="
    if separator in text:
        key, _, _ = text.partition(separator)
        return f"{key}{separator} [REDACTED]"
    return "[REDACTED]"
