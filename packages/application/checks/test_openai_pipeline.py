from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import time

from openai import APITimeoutError, BadRequestError, RateLimitError
from pydantic import BaseModel

from symphony_ai.application.spec2linear import pipeline as planning_pipeline
from symphony_ai.application.spec2linear.critic_patcher import apply_critic_patches
from symphony_ai.application.spec2linear.fixture_provider import FixtureProvider
from symphony_ai.contracts.spec2linear.critic_repair import CriticRepairResultV1
from symphony_ai.contracts.spec2linear.critic_repair import ExtendedCoverageSummary, PlanPatch
from symphony_ai.contracts.spec2linear.plan_graph import PlanGraphV1, Task
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1
from symphony_ai.contracts.spec2linear.workstream_plan import WorkstreamPlanV1
from symphony_ai.contracts.spec2linear.workstream_tasks import WorkstreamTaskBundleV1
from symphony_ai.domain.spec2linear.eligibility import resolve_eligibility_assessments
from symphony_ai.domain.spec2linear.issue_materializer import materialize_issue_description
from symphony_ai.domain.spec2linear.issue_review_summary import (
    build_issue_review_summaries,
)
from symphony_ai.domain.spec2linear.planning_context import build_planning_context
from symphony_ai.domain.spec2linear.spec_parser import parse_spec
from symphony_ai.integrations.openai.client import (
    OpenAIResponsesClient,
    StructuredOutputPassExecution,
    StructuredOutputPassError,
    StructuredOutputPassResult,
)
from symphony_ai.integrations.openai.pass_runner import (
    OpenAIPlanningError,
    OpenAIPlanningBundle,
    PassRunner,
    _compact_issue_drafts_for_critic,
    _compact_spec_markdown_for_pass_a,
    _build_pass_b_context,
    _redact_json_payload,
    _redact_sensitive_content,
)
from symphony_ai.integrations.openai.prompt_loader import load_prompt_set
from symphony_ai.spec2linear.bootstrap import load_config
from symphony_ai.spec2linear.cli import main
from symphony_ai.shared.errors import (
    LLMIncompleteError,
    LLMModelLimitError,
    LLMQualityError,
    LLMRateLimitError,
    LLMRefusalError,
    LLMRequestError,
    LLMTimeoutError,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_ROOT = (
    REPOSITORY_ROOT / "packages" / "application" / "fixtures" / "llm" / "short-link-service"
)
SHORT_LINK_SPEC_PATH = (
    REPOSITORY_ROOT
    / "docs"
    / "plan+Linear"
    / "test_spec_internal_short_link_service.md"
)


def _load_fixture_payload(file_name: str) -> dict[str, object]:
    return json.loads((FIXTURE_ROOT / file_name).read_text(encoding="utf-8"))


def _load_fixture_workstream_plan() -> WorkstreamPlanV1:
    return WorkstreamPlanV1.model_validate(_load_fixture_payload("pass_b1.workstreams.json"))


def _load_fixture_workstream_bundle(workstream_id: str) -> WorkstreamTaskBundleV1:
    return WorkstreamTaskBundleV1.model_validate(
        _load_fixture_payload(f"pass_b2.tasks.{workstream_id}.json")
    )


def test_openai_responses_client_parses_output_text() -> None:
    class _DemoSchema(BaseModel):
        ok: bool
        name: str

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_FakeSDKClient(
            payload={"ok": True, "name": "short-link-service"},
            output_text='{"ok": true, "name": "short-link-service"}',
        ),
    )
    finished: list[StructuredOutputPassResult] = []

    execution = client.create_structured_output(
        model="gpt-5.4",
        reasoning_effort="high",
        store=True,
        schema_name="demo",
        schema=_DemoSchema,
        system_prompt="return json",
        user_prompt="service",
        attempt_finished=finished.append,
    )
    result = execution.final_result

    assert result.parsed == {"ok": True, "name": "short-link-service"}
    assert result.request_payload["text_format"]["name"] == "demo"
    assert result.request_payload["store"] is True
    assert len(execution.attempts) == 1
    assert [item.status for item in finished] == ["success"]
    assert finished[0].attempt == 1


def test_openai_responses_client_classifies_timeout_without_retry() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        max_retries=3,
        sdk_client=_RaisingSDKClient(_FakeTimeoutError("Request timed out.")),
    )
    finished: list[StructuredOutputPassResult] = []

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="service",
            attempt_finished=finished.append,
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMTimeoutError.error_code
        assert len(exc.results) == 1
        assert exc.results[0].retryable is False
        assert exc.results[0].error_type == "APITimeoutError"
        assert [item.status for item in finished] == ["failed"]
        assert finished[0].failure_kind == "timeout_sdk"
    else:  # pragma: no cover - defensive
        raise AssertionError("timeout error should fail the pass")


def test_openai_responses_client_parses_background_structured_output() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_BackgroundSDKClient(
            create_response=_FakeBackgroundResponse(
                response_id="resp_bg_1",
                status="queued",
            ),
            retrieve_responses=[
                _FakeBackgroundResponse(
                    response_id="resp_bg_1",
                    status="completed",
                    output_text='{"ok": true}',
                    usage={"input_tokens": 18, "output_tokens": 7},
                )
            ],
        ),
    )
    progress: list[StructuredOutputPassResult] = []
    finished: list[StructuredOutputPassResult] = []

    execution = client.create_structured_output(
        model="gpt-5.4",
        reasoning_effort="high",
        store=False,
        schema_name="demo",
        schema=_DemoSchema,
        system_prompt="return json",
        user_prompt="service",
        timeout_seconds=5.0,
        profile_snapshot={"pass_name": "pass_a"},
        attempt_progressed=progress.append,
        attempt_finished=finished.append,
    )

    assert execution.final_result.parsed == {"ok": True}
    assert execution.final_result.response_id == "resp_bg_1"
    assert execution.final_result.response_status == "completed"
    assert execution.final_result.poll_count == 1
    assert execution.final_result.cancel_requested is False
    assert [item.response_id for item in progress] == ["resp_bg_1", "resp_bg_1"]
    assert [item.response_status for item in progress] == ["queued", "completed"]
    assert len(finished) == 1
    assert finished[0].status == "success"


def test_openai_responses_client_uses_background_lifecycle_for_pass_c() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    sdk_client = _BackgroundSDKClient(
        create_response=_FakeBackgroundResponse(
            response_id="resp_bg_pass_c_1",
            status="queued",
        ),
        retrieve_responses=[
            _FakeBackgroundResponse(
                response_id="resp_bg_pass_c_1",
                status="completed",
                output_text='{"ok": true}',
                usage={"input_tokens": 12, "output_tokens": 8},
            )
        ],
        cancel_response=None,
    )
    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=sdk_client,
    )

    execution = client.create_structured_output(
        model="gpt-5.4",
        reasoning_effort="high",
        store=False,
        schema_name="demo",
        schema=_DemoSchema,
        system_prompt="return json",
        user_prompt="service",
        timeout_seconds=5.0,
        profile_snapshot={"pass_name": "pass_c"},
    )

    assert execution.final_result.parsed == {"ok": True}
    assert execution.final_result.response_id == "resp_bg_pass_c_1"
    assert sdk_client.responses.create_calls == 1
    assert sdk_client.responses.retrieve_calls == 1


def test_openai_responses_client_cancels_background_timeout_and_emits_inflight() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    snapshots: list[StructuredOutputPassResult] = []
    progress: list[StructuredOutputPassResult] = []
    finished: list[StructuredOutputPassResult] = []
    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_BackgroundSDKClient(
            create_response=_FakeBackgroundResponse(
                response_id="resp_timeout_1",
                status="queued",
            ),
            retrieve_responses=[
                _FakeBackgroundResponse(
                    response_id="resp_timeout_1",
                    status="in_progress",
                )
            ],
            cancel_response=_FakeBackgroundResponse(
                response_id="resp_timeout_1",
                status="cancelled",
            ),
        ),
    )

    started_at = time.perf_counter()
    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="service",
            timeout_seconds=0.01,
            profile_snapshot={"pass_name": "pass_a"},
            attempt_started=snapshots.append,
            attempt_progressed=progress.append,
            attempt_finished=finished.append,
        )
    except StructuredOutputPassError as exc:
        elapsed = time.perf_counter() - started_at
        assert exc.error_code == LLMTimeoutError.error_code
        assert exc.results[0].failure_kind == "timeout_background"
        assert exc.results[0].error_payload is not None
        assert (
            exc.results[0].error_payload["error"]["timeout_source"]
            == "background_poll_deadline"
        )
        assert exc.results[0].response_id == "resp_timeout_1"
        assert exc.results[0].cancel_requested is True
        assert exc.results[0].poll_count >= 1
        assert elapsed < 1.0
    else:  # pragma: no cover - defensive
        raise AssertionError("background timeout should fail the pass")

    assert len(snapshots) == 1
    assert snapshots[0].status == "in_progress"
    assert snapshots[0].attempt == 1
    assert len(progress) >= 2
    assert progress[0].response_id == "resp_timeout_1"
    assert progress[-1].response_status == "cancelled"
    assert len(finished) == 1
    assert finished[0].status == "failed"
    assert finished[0].failure_kind == "timeout_background"
    assert finished[0].response_status == "cancelled"


def test_openai_responses_client_classifies_background_incomplete() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_BackgroundSDKClient(
            create_response=_FakeBackgroundResponse(
                response_id="resp_incomplete_1",
                status="queued",
            ),
            retrieve_responses=[
                _FakeBackgroundResponse(
                    response_id="resp_incomplete_1",
                    status="incomplete",
                    incomplete_details={"reason": "max_output_tokens"},
                )
            ],
        ),
    )

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="service",
            timeout_seconds=5.0,
            profile_snapshot={"pass_name": "pass_a"},
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMIncompleteError.error_code
        assert exc.results[0].failure_kind == "response_incomplete"
        assert exc.results[0].incomplete_details == {"reason": "max_output_tokens"}
        assert exc.results[0].response_status == "incomplete"
    else:  # pragma: no cover - defensive
        raise AssertionError("incomplete response should fail the pass")


def test_openai_responses_client_classifies_background_refusal() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_BackgroundSDKClient(
            create_response=_FakeBackgroundResponse(
                response_id="resp_refusal_1",
                status="queued",
            ),
            retrieve_responses=[
                _FakeBackgroundResponse(
                    response_id="resp_refusal_1",
                    status="completed",
                    output=[
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "refusal",
                                    "refusal": "Cannot provide that structured answer.",
                                }
                            ],
                        }
                    ],
                )
            ],
        ),
    )

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="service",
            timeout_seconds=5.0,
            profile_snapshot={"pass_name": "pass_a"},
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMRefusalError.error_code
        assert exc.results[0].failure_kind == "response_refusal"
        assert exc.results[0].response_status == "completed"
    else:  # pragma: no cover - defensive
        raise AssertionError("refusal response should fail the pass")


def test_openai_responses_client_classifies_invalid_request() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_BackgroundSDKClient(
            create_error=_FakeBadRequestError("Invalid response format."),
        ),
    )

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="service",
            timeout_seconds=5.0,
            profile_snapshot={"pass_name": "pass_a"},
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMRequestError.error_code
        assert exc.results[0].failure_kind == "request_invalid"
        assert exc.results[0].error_type == "BadRequestError"
    else:  # pragma: no cover - defensive
        raise AssertionError("invalid request should fail the pass")


def test_openai_responses_client_retries_rate_limit_once() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        max_retries=2,
        sdk_client=_RetryingSDKClient(
            first_error=_FakeRateLimitError("Too many requests."),
            payload={"ok": True},
        ),
    )

    execution = client.create_structured_output(
        model="gpt-5.4",
        reasoning_effort="high",
        store=False,
        schema_name="demo",
        schema=_DemoSchema,
        system_prompt="return json",
        user_prompt="service",
    )

    assert len(execution.attempts) == 2
    assert execution.attempts[0].error_code == LLMRateLimitError.error_code
    assert execution.attempts[0].retryable is True
    assert execution.final_result.attempt == 2
    assert execution.final_result.parsed == {"ok": True}


def test_build_pass_b_context_is_compact_and_excludes_evidence() -> None:
    requirements = SpecFactsV1.model_validate(_load_json("requirements.json"))

    context = _build_pass_b_context(requirements)

    serialized = json.dumps(context, ensure_ascii=False, sort_keys=True)
    assert "evidence" not in serialized
    assert "service" in context
    assert "quality_summary" in context
    assert "data_summary" in context
    assert "traceability" not in serialized
    assert len(serialized) < 8000


def test_compact_spec_markdown_for_pass_a_summarizes_matrix_appendices() -> None:
    spec_markdown = "\n".join(
        [
            "---",
            "service_name: demo",
            "---",
            "",
            "# Demo",
            "",
            "Intro paragraph.",
            "",
            "## 1. Основная часть",
            "",
            "Ключевые требования к сервису.",
            "",
            "## Приложение B. Матрица анкеты адвокатов",
            "",
            "Ниже фиксируются machine keys и логика показа.",
            "",
            "**Блок 0. Общая информация**",
            "",
            "*Показ блока: Всегда*",
            "",
            "| **Код / machine key** | **Тип** | **Обяз.** | **Условие показа** | **Правило / комментарий** |",
            "|----|----|----|----|----|",
            "| 0.1 / adv_0_1_region | single_choice | Да | Всегда | Регион основной деятельности. |",
            "| 0.2 / adv_0_2_gender | single_choice | Да | Всегда | Пол / отказ от ответа. |",
            "",
            "**Блок 6. ГГЮП**",
            "",
            "*Показ блока: Только если adv_0_7 != no*",
            "",
            "| **Код / machine key** | **Тип** | **Обяз.** | **Условие показа** | **Правило / комментарий** |",
            "|----|----|----|----|----|",
            "| 6.1 / adv_6_1_knows_selection_criteria | custom_scale_short | Да | Если 0.7 != Нет | Осведомлённость о критериях. |",
            "",
        ]
    )

    compacted = _compact_spec_markdown_for_pass_a(spec_markdown)

    assert len(compacted) < len(spec_markdown)
    assert "## 1. Основная часть" in compacted
    assert "Compacted appendix summary for Pass A" in compacted
    assert "Блок 0. Общая информация" in compacted
    assert "question_rows=2" in compacted
    assert "question_rows=1" in compacted
    assert "| **Код / machine key** |" not in compacted


def test_compact_issue_drafts_for_critic_preserves_review_sections() -> None:
    _, _, issue_drafts = _fixture_issue_bundle()

    compacted = _compact_issue_drafts_for_critic(issue_drafts)
    original_size = sum(len(item.description_md) for item in issue_drafts)
    compacted_size = sum(len(item.description_md) for item in compacted)

    assert compacted_size < original_size
    sample = compacted[0].description_md
    assert "## Context" in sample
    assert "## Acceptance Criteria" in sample
    assert "## Validation" in sample
    assert "## Missing Information" in sample


def test_openai_responses_client_fails_fast_on_budget_guardrail() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_UnreachableSDKClient(),
    )

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="x" * 500,
            budget_thresholds={"fail_payload_bytes": 64},
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMQualityError.error_code
        assert exc.results[0].failure_kind == "budget_guardrail"
        assert exc.results[0].retryable is False
    else:  # pragma: no cover - defensive
        raise AssertionError("budget guardrail should fail before SDK call")


def test_openai_responses_client_fails_fast_on_model_output_limit() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_UnreachableSDKClient(),
    )

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="service",
            max_output_tokens=128001,
            budget_thresholds={"model_max_output_tokens": 128000},
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMModelLimitError.error_code
        assert exc.results[0].failure_kind == "model_limit"
        assert exc.results[0].retryable is False
        assert exc.results[0].error_type == "ModelLimitError"
    else:  # pragma: no cover - defensive
        raise AssertionError("model output limit should fail before SDK call")


def test_openai_responses_client_fails_fast_on_model_input_limit() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_UnreachableSDKClient(),
    )

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="x" * 128,
            budget_thresholds={"model_max_input_tokens": 10},
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMModelLimitError.error_code
        assert exc.results[0].failure_kind == "model_limit"
        assert exc.results[0].retryable is False
        assert exc.results[0].error_type == "ModelLimitError"
    else:  # pragma: no cover - defensive
        raise AssertionError("model input limit should fail before SDK call")


def test_openai_responses_client_fails_fast_on_working_output_limit() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_UnreachableSDKClient(),
    )

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="service",
            max_output_tokens=120001,
            budget_thresholds={
                "budget_source": "token_first",
                "working_max_output_tokens": 120000,
            },
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMQualityError.error_code
        assert exc.results[0].failure_kind == "working_limit"
        assert exc.results[0].retryable is False
        assert exc.results[0].error_type == "WorkingLimitError"
    else:  # pragma: no cover - defensive
        raise AssertionError("working output limit should fail before SDK call")


def test_openai_responses_client_allows_working_output_limit_boundary() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_FakeSDKClient(
            payload={"ok": True},
            output_text='{"ok": true}',
        ),
    )

    execution = client.create_structured_output(
        model="gpt-5.4",
        reasoning_effort="high",
        store=False,
        schema_name="demo",
        schema=_DemoSchema,
        system_prompt="return json",
        user_prompt="service",
        max_output_tokens=120000,
        budget_thresholds={
            "budget_source": "token_first",
            "working_max_output_tokens": 120000,
        },
    )

    assert execution.final_result.parsed == {"ok": True}


def test_openai_responses_client_fails_fast_on_working_input_limit() -> None:
    class _DemoSchema(BaseModel):
        ok: bool

    client = OpenAIResponsesClient(
        api_key="test-openai",
        sdk_client=_UnreachableSDKClient(),
    )

    try:
        client.create_structured_output(
            model="gpt-5.4",
            reasoning_effort="high",
            store=False,
            schema_name="demo",
            schema=_DemoSchema,
            system_prompt="return json",
            user_prompt="x" * 128,
            budget_thresholds={
                "budget_source": "token_first",
                "warn_estimated_input_tokens": 10,
                "fail_estimated_input_tokens": 20,
            },
        )
    except StructuredOutputPassError as exc:
        assert exc.error_code == LLMQualityError.error_code
        assert exc.results[0].failure_kind == "working_limit"
        assert exc.results[0].retryable is False
        assert exc.results[0].error_type == "WorkingLimitError"
    else:  # pragma: no cover - defensive
        raise AssertionError("working input limit should fail before SDK call")


def test_pass_runner_uses_timeout_fallback_profile(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "openai:",
                "  model: gpt-5.4",
                "  reasoning_effort: high",
                "  pass_profiles:",
                "    pass_d:",
                "      timeout_fallback:",
                "        reasoning_effort: medium",
                "        timeout_seconds: 600",
                "        max_retries: 0",
                "linear:",
                "  team_key: CORE",
                "  active_issue_states: [Todo, In Progress]",
                "  handoff_state: Human Review",
                "storage:",
                f"  runs_root: {tmp_path / 'runs'}",
                f"  dsn: {tmp_path / '.spec2linear' / 'spec2linear.db'}",
                "import:",
                "  max_milestones: 8",
                "  max_issues: 80",
                "pipeline:",
                "  backend: openai",
                "  fixtures_root: packages/application/fixtures/llm",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    config = load_config(config_path)
    runner = PassRunner(config, client=_FakeOpenAIClient())
    raw_pass_results: dict[str, list[StructuredOutputPassResult]] = {}
    profiles = []

    def _runner(profile, attempt_number_base):
        _ = attempt_number_base
        profiles.append(profile)
        profile_snapshot = profile.model_dump(mode="json", by_alias=True)
        if len(profiles) == 1:
            timeout_result = StructuredOutputPassResult(
                parsed=None,
                raw_response={"error": {"message": "Request timed out."}},
                request_payload={"pass": "pass_d"},
                output_text="",
                schema_snapshot={"title": "critic_repair_result_v1"},
                model=profile.model,
                schema_name="critic_repair_result_v1",
                system_prompt="system",
                user_prompt="user",
                duration_ms=180_000,
                status="failed",
                error_payload={
                    "error": {
                        "type": "APITimeoutError",
                        "message": "Request timed out.",
                    }
                },
                attempt=1,
                timeout_seconds=float(profile.timeout_seconds),
                error_code=LLMTimeoutError.error_code,
                error_type="APITimeoutError",
                failure_kind=LLMTimeoutError.error_code,
                retryable=False,
                retry_reason="policy.non_retryable",
                profile_snapshot=profile_snapshot,
            )
            raise StructuredOutputPassError([timeout_result])
        success = StructuredOutputPassResult(
            parsed={"schema_version": "1.0", "verdict": "pass"},
            raw_response={"output_parsed": {"schema_version": "1.0", "verdict": "pass"}},
            request_payload={"pass": "pass_d"},
            output_text='{"schema_version":"1.0","verdict":"pass"}',
            schema_snapshot={"title": "critic_repair_result_v1"},
            model=profile.model,
            schema_name="critic_repair_result_v1",
            system_prompt="system",
            user_prompt="user",
            duration_ms=90_000,
            status="success",
            attempt=1,
            timeout_seconds=float(profile.timeout_seconds),
            profile_snapshot=profile_snapshot,
        )
        return StructuredOutputPassExecution(
            final_result=success,
            attempts=[success],
        )

    result = runner._execute_single_pass(
        "pass_d",
        raw_pass_results,
        _runner,
        spec_sha256="spec-sha",
        context_payload={"task_count": 8},
    )

    assert result.status == "success"
    assert len(profiles) == 2
    assert profiles[0].reasoning_effort == "high"
    assert profiles[1].reasoning_effort == "medium"
    assert profiles[0].timeout_seconds == 900
    assert profiles[1].timeout_seconds == 900
    assert len(raw_pass_results["pass_d"]) == 2
    assert raw_pass_results["pass_d"][0].retry_reason == "policy.timeout_fallback"
    assert (
        raw_pass_results["pass_d"][1].profile_snapshot["reasoning_effort"] == "medium"
    )


def test_pass_runner_reuses_cached_successful_pass_result(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    config = load_config(_write_openai_config(tmp_path))
    runner = PassRunner(config, client=_FakeOpenAIClient())
    raw_pass_results: dict[str, list[StructuredOutputPassResult]] = {}
    expected = StructuredOutputPassResult(
        parsed={"schema_version": "1.0", "service": {"summary": "demo"}},
        raw_response={"output_parsed": {"schema_version": "1.0"}},
        request_payload={"pass": "pass_a"},
        output_text='{"schema_version":"1.0"}',
        schema_snapshot={"title": "spec_facts_v1"},
        model="gpt-5.4",
        schema_name="spec_facts_v1",
        system_prompt="system",
        user_prompt="user",
        duration_ms=12,
        profile_snapshot=config.openai.resolve_profile("pass_a").model_dump(
            mode="json",
            by_alias=True,
        ),
    )

    call_count = {"value": 0}

    def _runner(profile, attempt_number_base):
        _ = (profile, attempt_number_base)
        call_count["value"] += 1
        return StructuredOutputPassExecution(
            final_result=expected,
            attempts=[expected],
        )

    first = runner._execute_single_pass(
        "pass_a",
        raw_pass_results,
        _runner,
        spec_sha256="spec-sha",
        context_payload={"demo": True},
    )
    second = runner._execute_single_pass(
        "pass_a",
        raw_pass_results,
        _runner,
        spec_sha256="spec-sha",
        context_payload={"demo": True},
    )

    assert call_count["value"] == 1
    assert first.status == "success"
    assert second.status == "reused"
    assert second.retry_reason == "cache.hit"


def test_prompt_loader_loads_pass_b_subpass_prompts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    config = load_config(_write_openai_config(tmp_path))

    prompt_set = load_prompt_set(config)

    assert "pass_b1" in prompt_set
    assert "pass_b2" in prompt_set
    assert "pass_b3" in prompt_set
    assert "pass_b4" in prompt_set
    assert "Workstream Planning" in prompt_set["pass_b1"]
    assert "Dependency Stitching" in prompt_set["pass_b3"]


def test_fixture_provider_supports_subpass_layout_and_legacy_fallback(
    tmp_path: Path,
) -> None:
    provider = FixtureProvider(FIXTURE_ROOT.parent)

    bundle = provider.load(service_name="short-link-service")

    assert "pass_b1.workstreams.json" in bundle.planning_artifacts
    assert "pass_b3.stitch.json" in bundle.planning_artifacts
    assert any(
        name.startswith("pass_b2.tasks.") for name in bundle.planning_artifacts
    )
    assert bundle.plan_graph.project.title == "Short Link Service"

    legacy_dir = tmp_path / "legacy-service"
    legacy_dir.mkdir(parents=True)
    for file_name in ("requirements.json", "plan_graph.json", "critic_result.json"):
        (legacy_dir / file_name).write_text(
            (FIXTURE_ROOT / file_name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    legacy_provider = FixtureProvider(tmp_path)
    legacy_bundle = legacy_provider.load(service_name="legacy-service")

    assert legacy_bundle.planning_artifacts == {}
    assert legacy_bundle.plan_graph.project.title == "Short Link Service"


def test_pass_b_subpass_timeout_retries_only_failed_workstream(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    config = load_config(_write_openai_config(tmp_path))
    runner = _HierarchicalFakePassRunner(config, failing_workstream="EPIC-02")
    raw_markdown = SHORT_LINK_SPEC_PATH.read_text(encoding="utf-8")

    bundle = runner.run(
        run_id="run-subpass-timeout",
        spec_path=SHORT_LINK_SPEC_PATH,
        spec_sha256="spec-sha",
        parsed_spec=parse_spec(raw_markdown),
        raw_markdown=raw_markdown,
    )

    assert bundle.plan_graph.project.title == "Short Link Service"
    assert runner.pass_b2_calls == ["EPIC-01", "EPIC-02", "EPIC-03"]
    assert runner.pass_b4_calls == ["EPIC-02"]
    assert "pass_b1.workstreams.json" in bundle.planning_artifacts
    assert "pass_b2.tasks.EPIC-01.json" in bundle.planning_artifacts
    assert "pass_b2.tasks.EPIC-03.json" in bundle.planning_artifacts
    assert "pass_b4.repair.EPIC-02.json" in bundle.planning_artifacts
    assert "pass_b3" in bundle.raw_pass_results
    assert "pass_b4" in bundle.raw_pass_results


def test_subpass_cache_reuses_successful_workstreams(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    config = load_config(_write_openai_config(tmp_path))
    raw_markdown = SHORT_LINK_SPEC_PATH.read_text(encoding="utf-8")
    parsed_spec = parse_spec(raw_markdown)

    first_runner = _HierarchicalFakePassRunner(config, failing_workstream="EPIC-02")
    first_runner.run(
        run_id="run-subpass-cache-1",
        spec_path=SHORT_LINK_SPEC_PATH,
        spec_sha256="spec-sha",
        parsed_spec=parsed_spec,
        raw_markdown=raw_markdown,
    )

    second_runner = _HierarchicalFakePassRunner(config, failing_workstream="EPIC-02")
    bundle = second_runner.run(
        run_id="run-subpass-cache-2",
        spec_path=SHORT_LINK_SPEC_PATH,
        spec_sha256="spec-sha",
        parsed_spec=parsed_spec,
        raw_markdown=raw_markdown,
    )

    assert second_runner.pass_b2_calls == ["EPIC-02"]
    reused_ids = {
        str(result.parsed["workstream_id"])
        for result in bundle.raw_pass_results["pass_b2"]
        if result.status == "reused" and isinstance(result.parsed, dict)
    }
    assert {"EPIC-01", "EPIC-03"} <= reused_ids


def test_openai_backend_pipeline_writes_pass_artifacts(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(
        "\n".join(
            [
                "---",
                "service_name: short-link-service",
                "title: Short Link Service",
                "summary: Test spec for openai backend",
                "---",
                "",
                "# Overview",
                "",
                "Create an internal short link service.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "openai:",
                "  model: gpt-5.4",
                "  reasoning_effort: high",
                "linear:",
                "  team_key: CORE",
                "  active_issue_states: [Todo, In Progress]",
                "  handoff_state: Human Review",
                "storage:",
                f"  runs_root: {tmp_path / 'runs'}",
                f"  dsn: {tmp_path / '.spec2linear' / 'spec2linear.db'}",
                "import:",
                "  max_milestones: 8",
                "  max_issues: 80",
                "pipeline:",
                "  backend: openai",
                "  fixtures_root: packages/application/fixtures/llm",
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")
    monkeypatch.setattr(planning_pipeline, "PassRunner", _FakePassRunner)

    exit_code = main(["plan", str(spec_path), "--config", str(config_path)])
    payload = json.loads(capsys.readouterr().out)
    artifacts_dir = Path(payload["details"]["artifacts_dir"])

    assert exit_code == 0
    assert payload["details"]["validation_report"]["is_valid"] is True
    assert (artifacts_dir / "pass_a.request.json").exists()
    assert (artifacts_dir / "pass_a.response.json").exists()
    assert (artifacts_dir / "pass_b.request.json").exists()
    assert (artifacts_dir / "pass_b.context.json").exists()
    assert (artifacts_dir / "pass_b1.workstreams.json").exists()
    assert (artifacts_dir / "pass_b2.tasks.EPIC-01.json").exists()
    assert (artifacts_dir / "pass_b3.stitch.json").exists()
    assert (artifacts_dir / "pass_d.request.json").exists()
    assert (artifacts_dir / "pass_a.schema.json").exists()
    assert (artifacts_dir / "pass_a.prompt.1.txt").exists()
    assert (artifacts_dir / "planning_context.json").exists()
    assert (artifacts_dir / "eligibility_assessments.json").exists()
    assert (artifacts_dir / "issue_review_summaries.json").exists()
    assert (artifacts_dir / "quality_scorecard.json").exists()
    assert (artifacts_dir / "post_repair_audit.json").exists()
    assert (artifacts_dir / "project_plan.validated.json").exists()
    assert (artifacts_dir / "analytics.summary.json").exists()


def test_openai_pipeline_persists_failed_stage_artifacts(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(
        "\n".join(
            [
                "---",
                "service_name: short-link-service",
                "title: Short Link Service",
                "---",
                "",
                "# Overview",
                "",
                "Create an internal short link service.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "openai:",
                "  model: gpt-5.4",
                "  reasoning_effort: high",
                "linear:",
                "  team_key: CORE",
                "  active_issue_states: [Todo, In Progress]",
                "  handoff_state: Human Review",
                "storage:",
                f"  runs_root: {tmp_path / 'runs'}",
                f"  dsn: {tmp_path / '.spec2linear' / 'spec2linear.db'}",
                "import:",
                "  max_milestones: 8",
                "  max_issues: 80",
                "pipeline:",
                "  backend: openai",
                "  fixtures_root: packages/application/fixtures/llm",
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")
    monkeypatch.setattr(planning_pipeline, "PassRunner", _FailingPassRunner)

    exit_code = main(["plan", str(spec_path), "--config", str(config_path)])
    payload = json.loads(capsys.readouterr().out)
    run_dirs = list((tmp_path / "runs").iterdir())
    artifacts_dir = run_dirs[0]
    db_path = tmp_path / ".spec2linear" / "spec2linear.db"

    assert exit_code == 69
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "llm_schema_error"
    assert len(run_dirs) == 1
    assert (artifacts_dir / "config.snapshot.json").exists()
    assert (artifacts_dir / "pass_a.prompt.1.txt").exists()
    assert (artifacts_dir / "pass_a.request.1.json").exists()
    assert (artifacts_dir / "pass_a.schema.1.json").exists()
    assert (artifacts_dir / "pass_a.inflight.1.json").exists()
    assert (artifacts_dir / "pass_a.response.1.json").exists()
    assert (artifacts_dir / "pass_a.error.1.json").exists()
    assert (artifacts_dir / "plan.phase.json").exists()
    inflight_payload = json.loads(
        (artifacts_dir / "pass_a.inflight.1.json").read_text(encoding="utf-8")
    )
    error_payload = json.loads(
        (artifacts_dir / "pass_a.error.1.json").read_text(encoding="utf-8")
    )
    phase_payload = json.loads(
        (artifacts_dir / "plan.phase.json").read_text(encoding="utf-8")
    )

    with sqlite3.connect(db_path) as connection:
        llm_calls_count = connection.execute(
            "SELECT COUNT(*) FROM llm_calls"
        ).fetchone()[0]
        run_status = connection.execute(
            "SELECT status FROM runs"
        ).fetchone()[0]
        phase_statuses = [
            row[0]
            for row in connection.execute(
                "SELECT status FROM phase_events ORDER BY created_at"
            ).fetchall()
        ]
        pass_a_events = connection.execute(
            """
            SELECT code, status, attempt
            FROM phase_events
            WHERE code = 'pass_a'
            ORDER BY id
            """
        ).fetchall()

    assert llm_calls_count == 1
    assert run_status == "planning-failed"
    assert "in_progress" in phase_statuses
    assert "failed" in phase_statuses
    assert pass_a_events == [("pass_a", "in_progress", 1), ("pass_a", "failed", 1)]
    assert inflight_payload["response_id"] == "resp_fail_1"
    assert inflight_payload["response_status"] == "queued"
    assert error_payload["failed_stage"] == "pass_a"
    assert error_payload["attempt_count"] == 1
    assert error_payload["error"]["code"] == "llm_schema_error"
    assert phase_payload["failed_stage"] == "pass_a"
    assert phase_payload["attempt_count"] == 1


def test_openai_pipeline_preserves_pass_c_call_indexes_without_collisions(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(
        "\n".join(
            [
                "---",
                "service_name: short-link-service",
                "title: Short Link Service",
                "---",
                "",
                "# Overview",
                "",
                "Create an internal short link service.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    config_path = _write_openai_config(tmp_path)

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")
    monkeypatch.setattr(planning_pipeline, "PassRunner", _PassCCallIndexRunner)

    exit_code = main(["plan", str(spec_path), "--config", str(config_path)])
    payload = json.loads(capsys.readouterr().out)
    artifacts_dir = next((tmp_path / "runs").iterdir())
    db_path = tmp_path / ".spec2linear" / "spec2linear.db"

    assert exit_code == 0
    assert payload["status"] == "ok"
    assert (artifacts_dir / "pass_c.inflight.1.json").exists()
    assert (artifacts_dir / "pass_c.inflight.2.json").exists()
    assert (artifacts_dir / "pass_c.response.1.json").exists()
    assert (artifacts_dir / "pass_c.response.2.json").exists()

    request_one = json.loads(
        (artifacts_dir / "pass_c.request.1.json").read_text(encoding="utf-8")
    )
    request_two = json.loads(
        (artifacts_dir / "pass_c.request.2.json").read_text(encoding="utf-8")
    )
    response_one = json.loads(
        (artifacts_dir / "pass_c.response.1.json").read_text(encoding="utf-8")
    )
    response_two = json.loads(
        (artifacts_dir / "pass_c.response.2.json").read_text(encoding="utf-8")
    )
    inflight_one = json.loads(
        (artifacts_dir / "pass_c.inflight.1.json").read_text(encoding="utf-8")
    )
    inflight_two = json.loads(
        (artifacts_dir / "pass_c.inflight.2.json").read_text(encoding="utf-8")
    )

    with sqlite3.connect(db_path) as connection:
        llm_rows = connection.execute(
            """
            SELECT call_index, attempt, request_path
            FROM llm_calls
            WHERE pass_name = 'pass_c'
            ORDER BY call_index
            """
        ).fetchall()

    assert request_one["task_temp_id"] == "TASK-01"
    assert request_two["task_temp_id"] == "TASK-02"
    assert response_one["call_index"] == 1
    assert response_two["call_index"] == 2
    assert inflight_one["call_index"] == 1
    assert inflight_two["call_index"] == 2
    assert llm_rows == [
        (1, 1, str(artifacts_dir / "pass_c.request.1.json")),
        (2, 1, str(artifacts_dir / "pass_c.request.2.json")),
    ]


def test_pass_runner_assigns_unique_call_indexes_for_pass_c(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config_path = _write_openai_config(tmp_path)
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "  reasoning_effort: high\n",
            "  reasoning_effort: high\n  max_pass_c_workers: 1\n  enable_issue_polish: true\n",
            1,
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")

    config = load_config(config_path)
    client = _FakePassCClient()
    started: list[tuple[str, StructuredOutputPassResult]] = []
    progressed: list[tuple[str, StructuredOutputPassResult]] = []
    finished: list[tuple[str, StructuredOutputPassResult]] = []
    runner = PassRunner(
        config,
        client=client,
        attempt_started_recorder=lambda pass_name, result: started.append(
            (pass_name, result)
        ),
        attempt_progress_recorder=lambda pass_name, result: progressed.append(
            (pass_name, result)
        ),
        attempt_finished_recorder=lambda pass_name, result: finished.append(
            (pass_name, result)
        ),
    )
    requirements, plan_graph, issue_drafts = _fixture_issue_bundle()
    eligibility_assessments = _eligibility_for_plan_graph(requirements, plan_graph)
    raw_pass_results: dict[str, list[StructuredOutputPassResult]] = {}

    results = runner._run_pass_c(
        run_id="test-run",
        spec_path=tmp_path / "spec.md",
        spec_sha256="spec-sha",
        plan_graph=plan_graph,
        issue_drafts=issue_drafts,
        eligibility_assessments=eligibility_assessments,
        raw_pass_results=raw_pass_results,
    )

    assert client.task_temp_ids[:2] == ["TASK-01", "TASK-02"]
    assert [item[1].call_index for item in started[:2]] == [1, 2]
    assert [item[1].call_index for item in progressed[:2]] == [1, 2]
    assert [item[1].call_index for item in finished[:2]] == [1, 2]
    assert [result.task_temp_id for result in results[:2]] == ["TASK-01", "TASK-02"]
    assert all(result.call_index is not None for result in raw_pass_results["pass_c"][:2])
    assert raw_pass_results["pass_c"][0].call_index == 1
    assert raw_pass_results["pass_c"][1].call_index == 2


def test_openai_pipeline_finalizes_timeout_fallback_attempts_immediately(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(
        "\n".join(
            [
                "---",
                "service_name: short-link-service",
                "title: Short Link Service",
                "---",
                "",
                "# Overview",
                "",
                "Create an internal short link service.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    config_path = _write_openai_config(tmp_path)

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")
    monkeypatch.setattr(planning_pipeline, "PassRunner", _TwoAttemptFailingPassRunner)

    exit_code = main(["plan", str(spec_path), "--config", str(config_path)])
    payload = json.loads(capsys.readouterr().out)
    artifacts_dir = next((tmp_path / "runs").iterdir())
    db_path = tmp_path / ".spec2linear" / "spec2linear.db"

    assert exit_code == 69
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "llm_timeout_error"
    assert (artifacts_dir / "pass_a.inflight.1.json").exists()
    assert (artifacts_dir / "pass_a.response.1.json").exists()
    assert (artifacts_dir / "pass_a.error.1.json").exists()
    assert (artifacts_dir / "pass_a.inflight.2.json").exists()
    assert (artifacts_dir / "pass_a.response.2.json").exists()
    assert (artifacts_dir / "pass_a.error.2.json").exists()

    with sqlite3.connect(db_path) as connection:
        llm_calls_count = connection.execute(
            "SELECT COUNT(*) FROM llm_calls"
        ).fetchone()[0]
        pass_a_events = connection.execute(
            """
            SELECT code, status, attempt
            FROM phase_events
            WHERE code = 'pass_a'
            ORDER BY id
            """
        ).fetchall()
        run_status = connection.execute(
            "SELECT status FROM runs"
        ).fetchone()[0]

    assert llm_calls_count == 2
    assert pass_a_events == [
        ("pass_a", "in_progress", 1),
        ("pass_a", "failed", 1),
        ("pass_a", "in_progress", 2),
        ("pass_a", "failed", 2),
    ]
    assert run_status == "planning-failed"


def test_benchmark_openai_writes_aggregate_report(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    spec_path = tmp_path / "spec.md"
    spec_path.write_text(
        "\n".join(
            [
                "---",
                "service_name: short-link-service",
                "title: Short Link Service",
                "---",
                "",
                "# Overview",
                "",
                "Create an internal short link service.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    corpus_path = tmp_path / "corpus.yaml"
    corpus_path.write_text(f"specs:\n  - {spec_path}\n", encoding="utf-8")
    config_path = _write_openai_config(tmp_path)

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")
    monkeypatch.setattr(planning_pipeline, "PassRunner", _FakePassRunner)

    exit_code = main(
        [
            "benchmark-openai",
            "--config",
            str(config_path),
            "--corpus",
            str(corpus_path),
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    report_path = Path(payload["details"]["report_path"])

    assert exit_code == 0
    assert payload["details"]["summary"]["success_rate"] == 1.0
    assert "quality_metrics" in payload["details"]["summary"]
    assert "release_gate" in payload["details"]["summary"]
    assert report_path.exists()


def test_benchmark_openai_accepts_fixtures_backend_and_enforces_release_gate(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    corpus_path = tmp_path / "corpus.yaml"
    smoke_spec_path = (
        REPOSITORY_ROOT
        / "docs"
        / "plan+Linear"
        / "test_spec_internal_short_link_service_smoke.md"
    )
    corpus_path.write_text(
        "\n".join(
            [
                    f"specs:\n  - {SHORT_LINK_SPEC_PATH}",
                f"  - {smoke_spec_path}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "openai:",
                "  model: gpt-5.4",
                "  reasoning_effort: high",
                "linear:",
                "  team_key: CORE",
                "  active_issue_states: [Todo, In Progress]",
                "  handoff_state: Human Review",
                "storage:",
                f"  runs_root: {tmp_path / 'runs'}",
                f"  dsn: {tmp_path / '.spec2linear' / 'spec2linear.db'}",
                "import:",
                "  dry_run_default: true",
                "  max_milestones: 8",
                "  max_issues: 80",
                "pipeline:",
                "  backend: fixtures",
                "  fixtures_root: packages/application/fixtures/llm",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")

    exit_code = main(
        [
            "benchmark-openai",
            "--config",
            str(config_path),
            "--corpus",
            str(corpus_path),
            "--enforce-release-gate",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["details"]["summary"]["release_gate"]["release_gate_passed"] is True


def test_redaction_filters_secrets_from_markdown_and_front_matter() -> None:
    markdown = "Authorization: Bearer secret-token\napi_key=my-key\nhttps://user:pass@example.com"
    payload = {
        "token": "Bearer abc123",
        "nested": {"password": "hunter2", "plain": "ok"},
    }

    redacted_markdown = _redact_sensitive_content(markdown)
    redacted_payload = _redact_json_payload(payload)

    assert "secret-token" not in redacted_markdown
    assert "my-key" not in redacted_markdown
    assert "user:pass" not in redacted_markdown
    assert "abc123" not in json.dumps(redacted_payload)
    assert "hunter2" not in json.dumps(redacted_payload)


def test_rerender_issue_drafts_for_critic_added_task() -> None:
    requirements, plan_graph, issue_drafts = _fixture_issue_bundle()
    template_task = plan_graph.tasks[0]
    critic_result = CriticRepairResultV1(
        verdict="repairable",
        quality_score=91,
        coverage_report=_coverage_report(),
        plan_patch=PlanPatch(
            upsert_tasks=[
                Task(
                    temp_id="TASK-AUDIT",
                    kind=template_task.kind,
                    parent_temp_id=template_task.parent_temp_id,
                    milestone_ref=template_task.milestone_ref,
                    title="Add audit logging",
                    summary="Persist redirect audit events",
                    goal="Capture redirect audit events in a durable log",
                    deliverable="Audit log writer",
                    scope_in=list(template_task.scope_in),
                    scope_out=list(template_task.scope_out),
                    acceptance_criteria=["Audit events are persisted"],
                    validation_steps=["python3 -m pytest -q"],
                    done_when="Audit events are written for every redirect",
                    dependencies=[template_task.temp_id],
                    priority=template_task.priority,
                    state_name=template_task.state_name,
                    labels=list(template_task.labels),
                    agent_executable=True,
                    repo_paths_hint=list(template_task.repo_paths_hint),
                    risk_flags=list(template_task.risk_flags),
                    order=template_task.order + 100,
                )
            ]
        ),
    )

    patched_result = apply_critic_patches(plan_graph, issue_drafts, critic_result)
    rerendered_drafts = planning_pipeline._rerender_issue_drafts(
        requirements=requirements,
        plan_graph=patched_result.plan_graph,
        issue_drafts=patched_result.issue_drafts,
        rerender_task_ids=patched_result.rerender_task_ids,
    )

    audit_draft = next(draft for draft in rerendered_drafts if draft.task_temp_id == "TASK-AUDIT")

    assert "Capture redirect audit events in a durable log" in audit_draft.description_md
    assert "Audit log writer" in audit_draft.description_md


def test_rerender_issue_drafts_for_critic_modified_task() -> None:
    requirements, plan_graph, issue_drafts = _fixture_issue_bundle()
    original_task = plan_graph.tasks[0]
    critic_result = CriticRepairResultV1(
        verdict="repairable",
        quality_score=90,
        coverage_report=_coverage_report(),
        plan_patch=PlanPatch(
            upsert_tasks=[
                original_task.model_copy(
                    update={
                        "goal": "Return redirect metadata together with the short link",
                        "deliverable": "Redirect API with metadata payload",
                    }
                )
            ]
        ),
    )

    patched_result = apply_critic_patches(plan_graph, issue_drafts, critic_result)
    rerendered_drafts = planning_pipeline._rerender_issue_drafts(
        requirements=requirements,
        plan_graph=patched_result.plan_graph,
        issue_drafts=patched_result.issue_drafts,
        rerender_task_ids=patched_result.rerender_task_ids,
    )

    modified_draft = next(
        draft for draft in rerendered_drafts if draft.task_temp_id == original_task.temp_id
    )

    assert "Return redirect metadata together with the short link" in modified_draft.description_md
    assert "Redirect API with metadata payload" in modified_draft.description_md


class _HierarchicalFakePassRunner(PassRunner):
    def __init__(self, config, *, failing_workstream: str | None = None) -> None:
        super().__init__(config, client=_FakeOpenAIClient())
        self.failing_workstream = failing_workstream
        self.pass_b2_calls: list[str] = []
        self.pass_b4_calls: list[str] = []
        self._failed_workstreams: set[str] = set()

    def _run_pass_a(
        self,
        *,
        payload: dict[str, object],
        profile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return _structured_success_execution(
            pass_name="pass_a",
            schema_name="spec_facts_v1",
            parsed=_load_fixture_payload("requirements.json"),
            request_payload=payload,
            context_payload=None,
            profile=profile,
            attempt_number_base=attempt_number_base,
        )

    def _run_pass_b1(
        self,
        *,
        payload: dict[str, object],
        planning_context: dict[str, object],
        profile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return _structured_success_execution(
            pass_name="pass_b1",
            schema_name="workstream_plan_v1",
            parsed=_load_fixture_payload("pass_b1.workstreams.json"),
            request_payload=payload,
            context_payload=planning_context,
            profile=profile,
            attempt_number_base=attempt_number_base,
        )

    def _run_pass_b2(
        self,
        *,
        payload: dict[str, object],
        workstream: dict[str, object],
        profile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        workstream_id = str(workstream["temp_id"])
        self.pass_b2_calls.append(workstream_id)
        if (
            self.failing_workstream == workstream_id
            and workstream_id not in self._failed_workstreams
        ):
            self._failed_workstreams.add(workstream_id)
            raise StructuredOutputPassError(
                [
                    _structured_failure_result(
                        pass_name="pass_b2",
                        schema_name="workstream_task_bundle_v1",
                        request_payload=payload,
                        context_payload={"workstream": workstream},
                        profile=profile,
                        attempt_number=attempt_number_base + 1,
                        error_code=LLMTimeoutError.error_code,
                        error_type="APITimeoutError",
                        message="Request timed out.",
                    )
                ]
            )
        return _structured_success_execution(
            pass_name="pass_b2",
            schema_name="workstream_task_bundle_v1",
            parsed=_load_fixture_workstream_bundle(workstream_id).model_dump(
                by_alias=True
            ),
            request_payload=payload,
            context_payload={"workstream": workstream},
            profile=profile,
            attempt_number_base=attempt_number_base,
        )

    def _run_pass_b3(
        self,
        *,
        payload: dict[str, object],
        planning_context: dict[str, object],
        profile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        return _structured_success_execution(
            pass_name="pass_b3",
            schema_name="plan_graph_v1",
            parsed=_load_fixture_payload("plan_graph.json"),
            request_payload=payload,
            context_payload=planning_context,
            profile=profile,
            attempt_number_base=attempt_number_base,
        )

    def _run_pass_b4(
        self,
        *,
        payload: dict[str, object],
        workstream: dict[str, object],
        profile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        workstream_id = str(workstream["temp_id"])
        self.pass_b4_calls.append(workstream_id)
        return _structured_success_execution(
            pass_name="pass_b4",
            schema_name="workstream_task_bundle_v1",
            parsed=_load_fixture_workstream_bundle(workstream_id).model_dump(
                by_alias=True
            ),
            request_payload=payload,
            context_payload={"workstream": workstream},
            profile=profile,
            attempt_number_base=attempt_number_base,
        )

    def _run_pass_d(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        planning_context,
        plan_graph,
        eligibility_assessments,
        issue_review_summaries,
        profile,
        attempt_number_base: int = 0,
    ) -> StructuredOutputPassExecution:
        _ = (
            run_id,
            spec_path,
            spec_sha256,
            plan_graph,
            eligibility_assessments,
            issue_review_summaries,
        )
        return _structured_success_execution(
            pass_name="pass_d",
            schema_name="critic_repair_result_v1",
            parsed=_load_fixture_payload("critic_result.json"),
            request_payload={"pass": "pass_d"},
            context_payload=planning_context.model_dump(by_alias=True),
            profile=profile,
            attempt_number_base=attempt_number_base,
        )


class _FakePassRunner:
    def __init__(
        self,
        config,
        attempt_started_recorder=None,
        attempt_progress_recorder=None,
        attempt_finished_recorder=None,
    ) -> None:
        self._config = config
        self._attempt_started_recorder = attempt_started_recorder
        self._attempt_progress_recorder = attempt_progress_recorder
        self._attempt_finished_recorder = attempt_finished_recorder

    def run(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        parsed_spec,
        raw_markdown: str,
    ) -> OpenAIPlanningBundle:
        _ = (run_id, spec_path, spec_sha256, parsed_spec, raw_markdown, self._config)
        requirements = SpecFactsV1.model_validate(_load_json("requirements.json"))
        plan_graph = PlanGraphV1.model_validate(_load_json("plan_graph.json"))
        critic_result = CriticRepairResultV1.model_validate(_load_json("critic_result.json"))
        workstream_plan = _load_fixture_workstream_plan()
        workstream_bundles = [
            _load_fixture_workstream_bundle(workstream.temp_id)
            for workstream in workstream_plan.workstreams
        ]
        planning_context = _planning_context_for(requirements)
        eligibility_assessments = _eligibility_for_plan_graph(requirements, plan_graph)
        eligibility_by_id = {
            item.task_temp_id: item for item in eligibility_assessments
        }

        milestones = {item.temp_id: item for item in plan_graph.milestones}
        epics = {item.temp_id: item for item in plan_graph.epics}
        issue_drafts = [
            materialize_issue_description(
                project=plan_graph.project,
                milestone=milestones[task.milestone_ref],
                epic=epics[task.parent_temp_id],
                task=task,
                eligibility=eligibility_by_id[task.temp_id],
                requirements=requirements,
            )
            for task in sorted(plan_graph.tasks, key=lambda item: item.order)
        ]
        issue_review_summaries = build_issue_review_summaries(
            list(plan_graph.tasks),
            issue_drafts,
            eligibility_assessments,
        )

        raw_pass_results = {
            pass_name: [
                StructuredOutputPassResult(
                    parsed={"pass": pass_name},
                    raw_response={"output_text": f'{{"pass":"{pass_name}"}}'},
                    request_payload={"pass": pass_name},
                    output_text=f'{{"pass":"{pass_name}"}}',
                    schema_snapshot={"title": pass_name},
                    context_payload=(
                        {"summary": "compact planning context"}
                        if pass_name == "pass_b"
                        else None
                    ),
                )
            ]
            for pass_name in ("pass_a", "pass_b", "pass_d")
        }
        planning_artifacts = {
            "pass_b1.workstreams.json": workstream_plan.model_dump(by_alias=True),
            "pass_b3.stitch.json": plan_graph.model_dump(by_alias=True),
            "pass_b.request.json": {
                "subpasses": ["pass_b1", "pass_b2", "pass_b3"],
            },
            "pass_b.context.json": {
                "workstream_ids": [item.temp_id for item in workstream_plan.workstreams],
            },
            "pass_b.response.json": {
                "workstream_task_bundles": [
                    bundle.model_dump(by_alias=True) for bundle in workstream_bundles
                ],
            },
        }
        for bundle in workstream_bundles:
            planning_artifacts[
                f"pass_b2.tasks.{bundle.workstream_id}.json"
            ] = bundle.model_dump(by_alias=True)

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


def _load_json(file_name: str) -> dict[str, object]:
    return json.loads((FIXTURE_ROOT / file_name).read_text(encoding="utf-8"))


def _structured_success_execution(
    *,
    pass_name: str,
    schema_name: str,
    parsed: dict[str, object],
    request_payload: dict[str, object],
    context_payload: dict[str, object] | None,
    profile,
    attempt_number_base: int,
) -> StructuredOutputPassExecution:
    attempt = attempt_number_base + 1
    result = StructuredOutputPassResult(
        parsed=parsed,
        raw_response={"output_parsed": parsed},
        request_payload=request_payload,
        output_text=json.dumps(parsed, ensure_ascii=False, sort_keys=True),
        schema_snapshot={"title": schema_name},
        model=profile.model,
        schema_name=schema_name,
        system_prompt="system",
        user_prompt="user",
        duration_ms=100,
        status="success",
        attempt=attempt,
        timeout_seconds=float(profile.timeout_seconds),
        profile_snapshot={"pass_name": pass_name},
        context_payload=context_payload,
    )
    return StructuredOutputPassExecution(
        final_result=result,
        attempts=[result],
    )


def _structured_failure_result(
    *,
    pass_name: str,
    schema_name: str,
    request_payload: dict[str, object],
    context_payload: dict[str, object] | None,
    profile,
    attempt_number: int,
    error_code: str,
    error_type: str,
    message: str,
) -> StructuredOutputPassResult:
    return StructuredOutputPassResult(
        parsed=None,
        raw_response={"error": {"message": message}},
        request_payload=request_payload,
        output_text="",
        schema_snapshot={"title": schema_name},
        model=profile.model,
        schema_name=schema_name,
        system_prompt="system",
        user_prompt="user",
        duration_ms=100,
        status="failed",
        attempt=attempt_number,
        timeout_seconds=float(profile.timeout_seconds),
        error_payload={"error": {"type": error_type, "message": message}},
        error_code=error_code,
        error_type=error_type,
        failure_kind=error_code,
        retryable=False,
        retry_reason="policy.non_retryable",
        profile_snapshot={"pass_name": pass_name},
        context_payload=context_payload,
    )


def _fixture_issue_bundle() -> tuple[SpecFactsV1, PlanGraphV1, list]:
    requirements = SpecFactsV1.model_validate(_load_json("requirements.json"))
    plan_graph = PlanGraphV1.model_validate(_load_json("plan_graph.json"))
    milestones = {item.temp_id: item for item in plan_graph.milestones}
    epics = {item.temp_id: item for item in plan_graph.epics}
    eligibility_assessments = _eligibility_for_plan_graph(requirements, plan_graph)
    eligibility_by_id = {
        item.task_temp_id: item for item in eligibility_assessments
    }
    issue_drafts = [
        materialize_issue_description(
            project=plan_graph.project,
            milestone=milestones[task.milestone_ref],
            epic=epics[task.parent_temp_id],
            task=task,
            eligibility=eligibility_by_id[task.temp_id],
            requirements=requirements,
        )
        for task in sorted(plan_graph.tasks, key=lambda item: item.order)
    ]
    return requirements, plan_graph, issue_drafts


def _coverage_report() -> ExtendedCoverageSummary:
    return ExtendedCoverageSummary(
        api=True,
        data_model=True,
        migrations=True,
        testing=True,
        observability=True,
        security=True,
        ci_cd=True,
        docs=True,
        deployment=True,
        symphony_compatibility=True,
    )


def _planning_context_for(requirements: SpecFactsV1):
    return build_planning_context(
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


def _eligibility_for_plan_graph(requirements: SpecFactsV1, plan_graph: PlanGraphV1):
    return resolve_eligibility_assessments(
        plan_graph,
        planning_context=_planning_context_for(requirements),
    )


class _FakeSDKClient:
    def __init__(self, payload: dict[str, object], output_text: str) -> None:
        self.responses = _FakeResponses(payload, output_text)


class _RaisingSDKClient:
    def __init__(self, error: Exception) -> None:
        self.responses = _RaisingResponses(error)


class _RetryingSDKClient:
    def __init__(self, *, first_error: Exception, payload: dict[str, object]) -> None:
        self.responses = _RetryingResponses(first_error=first_error, payload=payload)


class _UnreachableSDKClient:
    def __init__(self) -> None:
        self.responses = _UnreachableResponses()


class _BackgroundSDKClient:
    def __init__(
        self,
        *,
        create_response=None,
        retrieve_responses=None,
        cancel_response=None,
        create_error: Exception | None = None,
    ) -> None:
        self.responses = _BackgroundResponses(
            create_response=create_response,
            retrieve_responses=retrieve_responses or [],
            cancel_response=cancel_response,
            create_error=create_error,
        )


class _FakePassCClient:
    def __init__(self) -> None:
        self.task_temp_ids: list[str] = []

    def create_structured_output(
        self,
        *,
        model: str,
        reasoning_effort: str,
        store: bool,
        schema_name: str,
        schema,
        system_prompt: str,
        user_prompt: str,
        context_payload: dict[str, object] | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        max_output_tokens: int | None = None,
        profile_snapshot: dict[str, object] | None = None,
        budget_thresholds: dict[str, object] | None = None,
        attempt_number_base: int = 0,
        attempt_started=None,
        attempt_progressed=None,
        attempt_finished=None,
    ) -> StructuredOutputPassExecution:
        _ = (
            model,
            reasoning_effort,
            store,
            schema_name,
            schema,
            system_prompt,
            user_prompt,
            timeout_seconds,
            max_retries,
            max_output_tokens,
            profile_snapshot,
            budget_thresholds,
            attempt_number_base,
        )
        task_temp_id = str((context_payload or {}).get("task_temp_id", "TASK-UNKNOWN"))
        self.task_temp_ids.append(task_temp_id)
        inflight = StructuredOutputPassResult(
            parsed=None,
            raw_response={},
            request_payload={"task_temp_id": task_temp_id},
            output_text="",
            schema_snapshot={"title": task_temp_id},
            model="gpt-5.4",
            schema_name=schema_name,
            system_prompt="system",
            user_prompt="user",
            status="in_progress",
            attempt=1,
            timeout_seconds=600,
            payload_bytes=256,
            estimated_input_tokens=64,
            schema_bytes=24,
            max_output_tokens=2048,
            profile_snapshot={"pass_name": "pass_c"},
            context_payload={"task_temp_id": task_temp_id},
        )
        progressed_result = replace(
            inflight,
            response_id=f"resp-{task_temp_id.lower()}",
            response_status="queued",
            poll_count=1,
        )
        finished_result = replace(
            inflight,
            parsed={
                "schema_version": "1.0",
                "task_temp_id": task_temp_id,
                "description_md": f"draft for {task_temp_id}",
            },
            raw_response={"output_text": f"draft for {task_temp_id}"},
            output_text=f"draft for {task_temp_id}",
            status="success",
            duration_ms=100,
            response_id=f"resp-{task_temp_id.lower()}",
            response_status="completed",
            poll_count=2,
        )
        if attempt_started is not None:
            attempt_started(inflight)
        if attempt_progressed is not None:
            attempt_progressed(progressed_result)
        if attempt_finished is not None:
            attempt_finished(finished_result)
        return StructuredOutputPassExecution(
            final_result=finished_result,
            attempts=[finished_result],
        )


class _FakeResponses:
    def __init__(self, payload: dict[str, object], output_text: str) -> None:
        self._payload = payload
        self._output_text = output_text

    def parse(self, **kwargs):
        _ = kwargs
        return _FakeParsedResponse(self._payload, self._output_text)


class _RaisingResponses:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def parse(self, **kwargs):
        _ = kwargs
        raise self._error


class _RetryingResponses:
    def __init__(self, *, first_error: Exception, payload: dict[str, object]) -> None:
        self._first_error = first_error
        self._payload = payload
        self._calls = 0

    def parse(self, **kwargs):
        _ = kwargs
        self._calls += 1
        if self._calls == 1:
            raise self._first_error
        return _FakeParsedResponse(self._payload, '{"ok": true}')


class _UnreachableResponses:
    def parse(self, **kwargs):
        _ = kwargs
        raise AssertionError("SDK parse should not be called when budget guardrail fails")


class _BackgroundResponses:
    def __init__(
        self,
        *,
        create_response,
        retrieve_responses: list["_FakeBackgroundResponse"],
        cancel_response,
        create_error: Exception | None,
    ) -> None:
        self._create_response = create_response
        self._retrieve_responses = list(retrieve_responses)
        self._cancel_response = cancel_response
        self._create_error = create_error
        self.create_calls = 0
        self.retrieve_calls = 0
        self.cancel_calls = 0

    def create(self, **kwargs):
        _ = kwargs
        self.create_calls += 1
        if self._create_error is not None:
            raise self._create_error
        return self._create_response

    def retrieve(self, response_id):
        _ = response_id
        self.retrieve_calls += 1
        if self._retrieve_responses:
            return self._retrieve_responses.pop(0)
        return self._create_response

    def cancel(self, response_id):
        _ = response_id
        self.cancel_calls += 1
        if self._cancel_response is not None:
            return self._cancel_response
        return _FakeBackgroundResponse(
            response_id=getattr(self._create_response, "id", "resp_cancelled"),
            status="cancelled",
        )


class _FakeParsedResponse:
    def __init__(self, payload: dict[str, object], output_text: str) -> None:
        self.id = "resp_sync_1"
        self.status = "completed"
        self.model = "gpt-5.4"
        self.output_parsed = _FakeParsedPayload(payload)
        self.output_text = output_text
        self.usage = {"input_tokens": 10, "output_tokens": 5}
        self.output = []
        self.error = None
        self.incomplete_details = None

    def model_dump(
        self,
        mode: str = "python",
        by_alias: bool = False,
    ) -> dict[str, object]:
        _ = (mode, by_alias)
        return {
            "output_text": self.output_text,
            "usage": self.usage,
        }


class _FakeParsedPayload:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def model_dump(
        self,
        mode: str = "python",
        by_alias: bool = False,
    ) -> dict[str, object]:
        _ = (mode, by_alias)
        return dict(self._payload)


class _FakeBackgroundResponse:
    def __init__(
        self,
        *,
        response_id: str,
        status: str,
        output_text: str = "",
        usage: dict[str, object] | None = None,
        incomplete_details: dict[str, object] | None = None,
        output: list[object] | None = None,
        error: dict[str, object] | None = None,
    ) -> None:
        self.id = response_id
        self.status = status
        self.model = "gpt-5.4"
        self.output_text = output_text
        self.usage = usage or {}
        self.incomplete_details = incomplete_details
        self.output = output or []
        self.error = error

    def model_dump(
        self,
        mode: str = "python",
        by_alias: bool = False,
    ) -> dict[str, object]:
        _ = (mode, by_alias)
        return {
            "id": self.id,
            "status": self.status,
            "model": self.model,
            "output_text": self.output_text,
            "usage": self.usage,
            "incomplete_details": self.incomplete_details,
            "output": self.output,
            "error": self.error,
        }


class _FakeOpenAIClient(OpenAIResponsesClient):
    def __init__(self) -> None:
        super().__init__(api_key="test-openai", sdk_client=_FakeSDKClient({}, "{}"))


def _write_openai_config(tmp_path: Path) -> Path:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "openai:",
                "  model: gpt-5.4",
                "  reasoning_effort: high",
                "linear:",
                "  team_key: CORE",
                "  active_issue_states: [Todo, In Progress]",
                "  handoff_state: Human Review",
                "storage:",
                f"  runs_root: {tmp_path / 'runs'}",
                f"  dsn: {tmp_path / '.spec2linear' / 'spec2linear.db'}",
                "import:",
                "  max_milestones: 8",
                "  max_issues: 80",
                "pipeline:",
                "  backend: openai",
                "  fixtures_root: packages/application/fixtures/llm",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return config_path


class _FailingPassRunner:
    def __init__(
        self,
        config,
        attempt_started_recorder=None,
        attempt_progress_recorder=None,
        attempt_finished_recorder=None,
    ) -> None:
        self._config = config
        self._attempt_started_recorder = attempt_started_recorder
        self._attempt_progress_recorder = attempt_progress_recorder
        self._attempt_finished_recorder = attempt_finished_recorder

    def run(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        parsed_spec,
        raw_markdown: str,
    ) -> OpenAIPlanningBundle:
        _ = (run_id, spec_path, spec_sha256, parsed_spec, raw_markdown, self._config)
        if self._attempt_started_recorder is not None:
            self._attempt_started_recorder(
                "pass_a",
                StructuredOutputPassResult(
                    parsed=None,
                    raw_response={},
                    request_payload={"pass": "pass_a"},
                    output_text="",
                    schema_snapshot={"title": "spec_facts_v1"},
                    model="gpt-5.4",
                    schema_name="spec_facts_v1",
                    system_prompt="system",
                    user_prompt="user",
                    status="in_progress",
                    attempt=1,
                    timeout_seconds=900,
                    payload_bytes=128,
                    estimated_input_tokens=32,
                    schema_bytes=24,
                    max_output_tokens=120000,
                    profile_snapshot={"reasoning_effort": "high"},
                ),
            )
        if self._attempt_progress_recorder is not None:
            self._attempt_progress_recorder(
                "pass_a",
                StructuredOutputPassResult(
                    parsed=None,
                    raw_response={},
                    request_payload={"pass": "pass_a"},
                    output_text="",
                    schema_snapshot={"title": "spec_facts_v1"},
                    model="gpt-5.4",
                    schema_name="spec_facts_v1",
                    system_prompt="system",
                    user_prompt="user",
                    status="in_progress",
                    attempt=1,
                    timeout_seconds=900,
                    payload_bytes=128,
                    estimated_input_tokens=32,
                    schema_bytes=24,
                    max_output_tokens=120000,
                    profile_snapshot={"reasoning_effort": "high"},
                    response_id="resp_fail_1",
                    response_status="queued",
                    poll_count=0,
                ),
            )
        failed_result = StructuredOutputPassResult(
            parsed=None,
            raw_response={
                "error": {
                    "type": "BadRequestError",
                    "message": "invalid_json_schema",
                }
            },
            request_payload={"pass": "pass_a"},
            output_text="",
            schema_snapshot={"title": "spec_facts_v1"},
            model="gpt-5.4",
            schema_name="spec_facts_v1",
            system_prompt="system",
            user_prompt="user",
            duration_ms=12,
            status="failed",
            error_code="llm_schema_error",
            error_type="BadRequestError",
            failure_kind="llm_schema_error",
            error_payload={
                "error": {
                    "type": "BadRequestError",
                    "message": "invalid_json_schema",
                }
            },
        )
        if self._attempt_finished_recorder is not None:
            self._attempt_finished_recorder("pass_a", failed_result)
        raise OpenAIPlanningError(
            "invalid_json_schema",
            pass_name="pass_a",
            error_code="llm_schema_error",
            error_type="BadRequestError",
            attempt_count=1,
            raw_pass_results={"pass_a": [failed_result]},
        )


class _PassCCallIndexRunner:
    def __init__(
        self,
        config,
        attempt_started_recorder=None,
        attempt_progress_recorder=None,
        attempt_finished_recorder=None,
    ) -> None:
        self._config = config
        self._attempt_started_recorder = attempt_started_recorder
        self._attempt_progress_recorder = attempt_progress_recorder
        self._attempt_finished_recorder = attempt_finished_recorder

    def run(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        parsed_spec,
        raw_markdown: str,
    ) -> OpenAIPlanningBundle:
        _ = (run_id, spec_path, spec_sha256, parsed_spec, raw_markdown, self._config)
        requirements = SpecFactsV1.model_validate(_load_json("requirements.json"))
        plan_graph = PlanGraphV1.model_validate(_load_json("plan_graph.json"))
        critic_result = CriticRepairResultV1.model_validate(_load_json("critic_result.json"))
        planning_context = _planning_context_for(requirements)
        eligibility_assessments = _eligibility_for_plan_graph(requirements, plan_graph)
        eligibility_by_id = {
            item.task_temp_id: item for item in eligibility_assessments
        }
        milestones = {item.temp_id: item for item in plan_graph.milestones}
        epics = {item.temp_id: item for item in plan_graph.epics}
        issue_drafts = [
            materialize_issue_description(
                project=plan_graph.project,
                milestone=milestones[task.milestone_ref],
                epic=epics[task.parent_temp_id],
                task=task,
                eligibility=eligibility_by_id[task.temp_id],
                requirements=requirements,
            )
            for task in sorted(plan_graph.tasks, key=lambda item: item.order)
        ]
        issue_review_summaries = build_issue_review_summaries(
            list(plan_graph.tasks),
            issue_drafts,
            eligibility_assessments,
        )

        task_one, task_two = plan_graph.tasks[:2]
        result_one = StructuredOutputPassResult(
            parsed={
                "schema_version": "1.0",
                "task_temp_id": task_one.temp_id,
                "description_md": "draft-1",
            },
            raw_response={"output_text": "draft-1"},
            request_payload={"task_temp_id": task_one.temp_id},
            output_text="draft-1",
            schema_snapshot={"title": task_one.temp_id},
            model="gpt-5.4",
            schema_name=f"issue_description_polish_v1_{task_one.temp_id.lower()}",
            system_prompt="system",
            user_prompt="user",
            status="success",
            attempt=1,
            call_index=1,
            duration_ms=100,
            timeout_seconds=600,
            payload_bytes=256,
            estimated_input_tokens=64,
            schema_bytes=24,
            max_output_tokens=2048,
            profile_snapshot={"pass_name": "pass_c"},
            context_payload={"task_temp_id": task_one.temp_id},
            response_id="resp-pass-c-1",
            response_status="completed",
        )
        result_two = StructuredOutputPassResult(
            parsed={
                "schema_version": "1.0",
                "task_temp_id": task_two.temp_id,
                "description_md": "draft-2",
            },
            raw_response={"output_text": "draft-2"},
            request_payload={"task_temp_id": task_two.temp_id},
            output_text="draft-2",
            schema_snapshot={"title": task_two.temp_id},
            model="gpt-5.4",
            schema_name=f"issue_description_polish_v1_{task_two.temp_id.lower()}",
            system_prompt="system",
            user_prompt="user",
            status="success",
            attempt=1,
            call_index=2,
            duration_ms=120,
            timeout_seconds=600,
            payload_bytes=288,
            estimated_input_tokens=72,
            schema_bytes=24,
            max_output_tokens=2048,
            profile_snapshot={"pass_name": "pass_c"},
            context_payload={"task_temp_id": task_two.temp_id},
            response_id="resp-pass-c-2",
            response_status="completed",
        )
        if self._attempt_started_recorder is not None:
            self._attempt_started_recorder(
                "pass_c",
                replace(result_one, status="in_progress", duration_ms=0),
            )
            self._attempt_started_recorder(
                "pass_c",
                replace(result_two, status="in_progress", duration_ms=0),
            )
        if self._attempt_finished_recorder is not None:
            self._attempt_finished_recorder("pass_c", result_one)
            self._attempt_finished_recorder("pass_c", result_two)

        raw_pass_results = {
            "pass_a": [
                StructuredOutputPassResult(
                    parsed={"pass": "pass_a"},
                    raw_response={"output_text": '{"pass":"pass_a"}'},
                    request_payload={"pass": "pass_a"},
                    output_text='{"pass":"pass_a"}',
                    schema_snapshot={"title": "pass_a"},
                )
            ],
            "pass_b": [
                StructuredOutputPassResult(
                    parsed={"pass": "pass_b"},
                    raw_response={"output_text": '{"pass":"pass_b"}'},
                    request_payload={"pass": "pass_b"},
                    output_text='{"pass":"pass_b"}',
                    schema_snapshot={"title": "pass_b"},
                    context_payload={"summary": "compact planning context"},
                )
            ],
            "pass_c": [result_two, result_one],
            "pass_d": [
                StructuredOutputPassResult(
                    parsed={"pass": "pass_d"},
                    raw_response={"output_text": '{"pass":"pass_d"}'},
                    request_payload={"pass": "pass_d"},
                    output_text='{"pass":"pass_d"}',
                    schema_snapshot={"title": "pass_d"},
                )
            ],
        }

        return OpenAIPlanningBundle(
            requirements=requirements,
            planning_context=planning_context,
            plan_graph=plan_graph,
            eligibility_assessments=eligibility_assessments,
            issue_drafts=issue_drafts,
            issue_review_summaries=issue_review_summaries,
            critic_result=critic_result,
            raw_pass_results=raw_pass_results,
        )


class _TwoAttemptFailingPassRunner:
    def __init__(
        self,
        config,
        attempt_started_recorder=None,
        attempt_progress_recorder=None,
        attempt_finished_recorder=None,
    ) -> None:
        self._config = config
        self._attempt_started_recorder = attempt_started_recorder
        self._attempt_progress_recorder = attempt_progress_recorder
        self._attempt_finished_recorder = attempt_finished_recorder

    def run(
        self,
        *,
        run_id: str,
        spec_path: Path,
        spec_sha256: str,
        parsed_spec,
        raw_markdown: str,
    ) -> OpenAIPlanningBundle:
        _ = (run_id, spec_path, spec_sha256, parsed_spec, raw_markdown, self._config)
        attempt_one = StructuredOutputPassResult(
            parsed=None,
            raw_response={"error": {"type": "APITimeoutError", "message": "timeout"}},
            request_payload={"pass": "pass_a", "attempt": 1},
            output_text="",
            schema_snapshot={"title": "spec_facts_v1"},
            model="gpt-5.4",
            schema_name="spec_facts_v1",
            system_prompt="system",
            user_prompt="user",
            status="failed",
            attempt=1,
            duration_ms=900001,
            timeout_seconds=900,
            payload_bytes=256,
            error_code="llm_timeout_error",
            error_type="APITimeoutError",
            failure_kind="timeout_background",
            retryable=True,
            retry_reason="policy.timeout_fallback",
            error_payload={
                "error": {
                    "type": "APITimeoutError",
                    "message": "timeout",
                    "timeout_source": "background_poll_deadline",
                }
            },
            estimated_input_tokens=64,
            schema_bytes=24,
            max_output_tokens=120000,
            profile_snapshot={"reasoning_effort": "high"},
        )
        attempt_two = StructuredOutputPassResult(
            parsed=None,
            raw_response={"error": {"type": "APITimeoutError", "message": "timeout"}},
            request_payload={"pass": "pass_a", "attempt": 2},
            output_text="",
            schema_snapshot={"title": "spec_facts_v1"},
            model="gpt-5.4",
            schema_name="spec_facts_v1",
            system_prompt="system",
            user_prompt="user",
            status="failed",
            attempt=2,
            duration_ms=900002,
            timeout_seconds=900,
            payload_bytes=192,
            error_code="llm_timeout_error",
            error_type="APITimeoutError",
            failure_kind="timeout_background",
            retryable=False,
            retry_reason="policy.non_retryable",
            error_payload={
                "error": {
                    "type": "APITimeoutError",
                    "message": "timeout",
                    "timeout_source": "background_poll_deadline",
                }
            },
            estimated_input_tokens=48,
            schema_bytes=24,
            max_output_tokens=60000,
            profile_snapshot={"reasoning_effort": "medium"},
        )
        if self._attempt_started_recorder is not None:
            self._attempt_started_recorder(
                "pass_a",
                replace(attempt_one, status="in_progress", duration_ms=0),
            )
        if self._attempt_finished_recorder is not None:
            self._attempt_finished_recorder("pass_a", attempt_one)
        if self._attempt_started_recorder is not None:
            self._attempt_started_recorder(
                "pass_a",
                replace(attempt_two, status="in_progress", duration_ms=0),
            )
        if self._attempt_finished_recorder is not None:
            self._attempt_finished_recorder("pass_a", attempt_two)
        raise OpenAIPlanningError(
            "timeout",
            pass_name="pass_a",
            error_code="llm_timeout_error",
            error_type="APITimeoutError",
            attempt_count=2,
            raw_pass_results={"pass_a": [attempt_one, attempt_two]},
        )


class _FakeTimeoutError(APITimeoutError):
    def __init__(self, message: str) -> None:
        Exception.__init__(self, message)


class _FakeBadRequestError(BadRequestError):
    def __init__(self, message: str) -> None:
        Exception.__init__(self, message)
        self.status_code = 400


class _FakeRateLimitError(RateLimitError):
    def __init__(self, message: str) -> None:
        Exception.__init__(self, message)
