from __future__ import annotations

import copy
import json
import time
from dataclasses import dataclass, replace
from typing import Any, Callable

from openai import (
    APIConnectionError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    OpenAI,
    OpenAIError,
    PermissionDeniedError,
    RateLimitError,
)
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from symphony_ai.shared.errors import (
    LLMAuthError,
    LLMIncompleteError,
    LLMModelLimitError,
    LLMQualityError,
    LLMRefusalError,
    LLMRequestError,
    LLMSchemaError,
    LLMRateLimitError,
    LLMServiceError,
    LLMTimeoutError,
    LLMTransportError,
    Spec2LinearError,
)


class OpenAIResponsesError(Spec2LinearError):
    """Raised when the Responses API call fails or returns invalid content."""

    error_code = LLMServiceError.error_code

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        error_type: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code or self.error_code
        self.error_type = error_type
        self.retryable = retryable


class StructuredOutputPassError(OpenAIResponsesError):
    def __init__(self, results: list["StructuredOutputPassResult"]) -> None:
        if not results:
            raise ValueError("StructuredOutputPassError requires at least one result.")
        result = results[-1]
        message = _error_message(result.error_payload)
        super().__init__(
            message,
            error_code=result.error_code,
            error_type=result.error_type,
            retryable=result.retryable,
        )
        self.results = results
        self.result = result


@dataclass(frozen=True, slots=True)
class StructuredOutputPassResult:
    parsed: dict[str, Any] | None
    raw_response: dict[str, Any]
    request_payload: dict[str, Any]
    output_text: str
    schema_snapshot: dict[str, Any]
    model: str = ""
    schema_name: str = ""
    system_prompt: str = ""
    user_prompt: str = ""
    usage: dict[str, Any] | None = None
    duration_ms: int = 0
    status: str = "success"
    error_payload: dict[str, Any] | None = None
    attempt: int = 1
    timeout_seconds: float | None = None
    payload_bytes: int = 0
    error_code: str | None = None
    error_type: str | None = None
    failure_kind: str | None = None
    retryable: bool = False
    retry_reason: str | None = None
    context_payload: dict[str, Any] | None = None
    estimated_input_tokens: int = 0
    schema_bytes: int = 0
    max_output_tokens: int | None = None
    profile_snapshot: dict[str, Any] | None = None
    guardrail_warnings: list[dict[str, Any]] | None = None
    cache_key: str | None = None
    response_id: str | None = None
    response_status: str | None = None
    incomplete_details: dict[str, Any] | None = None
    timeout_source: str | None = None
    poll_count: int = 0
    cancel_requested: bool = False
    call_index: int | None = None


@dataclass(frozen=True, slots=True)
class StructuredOutputPassExecution:
    final_result: StructuredOutputPassResult
    attempts: list[StructuredOutputPassResult]


BACKGROUND_RESPONSE_PASSES = frozenset(
    {"pass_a", "pass_b", "pass_b1", "pass_b2", "pass_b3", "pass_b4", "pass_c", "pass_d"}
)
BACKGROUND_POLL_INTERVAL_SECONDS = 2.0


class _BackgroundResponseTimeoutError(LLMTimeoutError):
    def __init__(
        self,
        timeout_seconds: float,
        *,
        response: Any | None,
        poll_count: int,
        cancel_requested: bool,
    ) -> None:
        super().__init__("OpenAI background response exceeded the configured deadline.")
        self.timeout_source = "background_poll_deadline"
        self.timeout_seconds = timeout_seconds
        self.response = response
        self.response_id = getattr(response, "id", None)
        self.response_status = getattr(response, "status", None)
        self.poll_count = poll_count
        self.cancel_requested = cancel_requested


class _StructuredOutputValidationError(LLMSchemaError):
    def __init__(self, message: str, *, response: Any) -> None:
        super().__init__(message)
        self.response = response
        self.response_id = getattr(response, "id", None)
        self.response_status = getattr(response, "status", None)


class _ResponseIncompleteError(LLMIncompleteError):
    def __init__(self, response: Any) -> None:
        incomplete_details = _dump_payload(getattr(response, "incomplete_details", None))
        reason = None
        if isinstance(incomplete_details, dict):
            reason = incomplete_details.get("reason")
        message = "OpenAI response is incomplete."
        if isinstance(reason, str) and reason:
            message = f"OpenAI response is incomplete: {reason}."
        super().__init__(message)
        self.response = response
        self.response_id = getattr(response, "id", None)
        self.response_status = getattr(response, "status", None)
        self.incomplete_details = incomplete_details


class _ResponseRefusalError(LLMRefusalError):
    def __init__(self, response: Any, refusal_message: str) -> None:
        super().__init__(f"OpenAI refused the structured output request: {refusal_message}")
        self.response = response
        self.response_id = getattr(response, "id", None)
        self.response_status = getattr(response, "status", None)
        self.refusal_message = refusal_message


class _ResponseFailedError(LLMServiceError):
    def __init__(self, response: Any) -> None:
        error_payload = _dump_payload(getattr(response, "error", None)) or {}
        message = "OpenAI response finished with failed status."
        raw_message = error_payload.get("message")
        if isinstance(raw_message, str) and raw_message:
            message = raw_message
        super().__init__(message)
        self.response = response
        self.response_id = getattr(response, "id", None)
        self.response_status = getattr(response, "status", None)
        self.response_error = error_payload


class OpenAIResponsesClient:
    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        timeout_seconds: float = 120.0,
        max_retries: int = 3,
        sdk_client: Any | None = None,
    ) -> None:
        if not api_key:
            raise Spec2LinearError("OPENAI_API_KEY is required for OpenAI planning.")
        self._api_key = api_key
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(max_retries, 0)
        self._sdk_client = sdk_client
        self._client = sdk_client or OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_seconds,
            max_retries=0,
        )

    def create_structured_output(
        self,
        *,
        model: str,
        reasoning_effort: str,
        store: bool,
        schema_name: str,
        schema: type[BaseModel],
        system_prompt: str,
        user_prompt: str,
        context_payload: dict[str, Any] | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        max_output_tokens: int | None = None,
        profile_snapshot: dict[str, Any] | None = None,
        budget_thresholds: dict[str, Any] | None = None,
        attempt_number_base: int = 0,
        attempt_started: Callable[[StructuredOutputPassResult], None] | None = None,
        attempt_progressed: Callable[[StructuredOutputPassResult], None] | None = None,
        attempt_finished: Callable[[StructuredOutputPassResult], None] | None = None,
    ) -> StructuredOutputPassExecution:
        effective_timeout = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else float(self._timeout_seconds)
        )
        effective_retries = (
            int(max_retries)
            if max_retries is not None
            else int(self._max_retries)
        )
        use_background_lifecycle = _should_use_background_lifecycle(profile_snapshot)
        schema_snapshot = (
            _to_openai_strict_json_schema(schema)
            if use_background_lifecycle
            else schema.model_json_schema()
        )
        request_payload = _build_request_payload(
            model=model,
            reasoning_effort=reasoning_effort,
            schema_name=schema_name,
            schema=schema,
            schema_snapshot=schema_snapshot,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            store=store,
            timeout_seconds=effective_timeout,
            max_retries=effective_retries,
            max_output_tokens=max_output_tokens,
            profile_snapshot=profile_snapshot,
            use_background_lifecycle=use_background_lifecycle,
        )
        payload_bytes = _json_size(request_payload)
        schema_bytes = _json_size(schema_snapshot)
        estimated_input_tokens = _estimate_input_tokens(
            system_prompt,
            user_prompt,
            context_payload,
        )
        guardrail_warnings, guardrail_failure = _evaluate_budget_guardrails(
            payload_bytes=payload_bytes,
            schema_bytes=schema_bytes,
            estimated_input_tokens=estimated_input_tokens,
            max_output_tokens=max_output_tokens,
            thresholds=budget_thresholds or {},
        )
        attempts: list[StructuredOutputPassResult] = []
        max_attempts = max(1, effective_retries + 1)

        if guardrail_failure is not None:
            failure_result = StructuredOutputPassResult(
                parsed=None,
                raw_response={"error": {"message": guardrail_failure["message"]}},
                request_payload=request_payload,
                output_text="",
                schema_snapshot=schema_snapshot,
                model=model,
                schema_name=schema_name,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                duration_ms=0,
                status="failed",
                error_payload={
                    "error": {
                        "type": guardrail_failure["error_type"],
                        "message": guardrail_failure["message"],
                    },
                    "guardrail": guardrail_failure,
                },
                attempt=1,
                timeout_seconds=effective_timeout,
                payload_bytes=payload_bytes,
                error_code=guardrail_failure["error_code"],
                error_type=guardrail_failure["error_type"],
                failure_kind=guardrail_failure["failure_kind"],
                retryable=False,
                retry_reason="policy.non_retryable",
                context_payload=context_payload,
                estimated_input_tokens=estimated_input_tokens,
                schema_bytes=schema_bytes,
                max_output_tokens=max_output_tokens,
                profile_snapshot=profile_snapshot,
                guardrail_warnings=guardrail_warnings,
            )
            if attempt_finished is not None:
                attempt_finished(failure_result)
            raise StructuredOutputPassError([failure_result])

        for attempt in range(1, max_attempts + 1):
            effective_attempt = attempt_number_base + attempt
            inflight_result = StructuredOutputPassResult(
                parsed=None,
                raw_response={},
                request_payload=request_payload,
                output_text="",
                schema_snapshot=schema_snapshot,
                model=model,
                schema_name=schema_name,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                duration_ms=0,
                status="in_progress",
                attempt=effective_attempt,
                timeout_seconds=effective_timeout,
                payload_bytes=payload_bytes,
                context_payload=context_payload,
                estimated_input_tokens=estimated_input_tokens,
                schema_bytes=schema_bytes,
                max_output_tokens=max_output_tokens,
                profile_snapshot=profile_snapshot,
                guardrail_warnings=guardrail_warnings,
            )
            if attempt_started is not None:
                attempt_started(inflight_result)
            started_at = time.perf_counter()
            inflight_progress_callback = None
            if attempt_progressed is not None:

                def _notify_inflight_progress(
                    response: Any,
                    *,
                    poll_count: int,
                    cancel_requested: bool,
                ) -> None:
                    nonlocal inflight_result
                    inflight_result = replace(
                        inflight_result,
                        response_id=getattr(response, "id", None),
                        response_status=getattr(response, "status", None),
                        incomplete_details=_dump_payload(
                            getattr(response, "incomplete_details", None)
                        ),
                        poll_count=poll_count,
                        cancel_requested=cancel_requested,
                    )
                    attempt_progressed(inflight_result)

                inflight_progress_callback = _notify_inflight_progress
            try:
                response_payload = self._invoke_structured_response(
                    model=model,
                    reasoning_effort=reasoning_effort,
                    schema_name=schema_name,
                    schema=schema,
                    schema_snapshot=schema_snapshot,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    store=store,
                    timeout_seconds=effective_timeout,
                    max_output_tokens=max_output_tokens,
                    profile_snapshot=profile_snapshot,
                    inflight_progress_callback=inflight_progress_callback,
                )
                duration_ms = int((time.perf_counter() - started_at) * 1000)
                result = StructuredOutputPassResult(
                    parsed=response_payload["parsed"],
                    raw_response=response_payload["raw_response"],
                    request_payload=request_payload,
                    output_text=response_payload["output_text"],
                    schema_snapshot=schema_snapshot,
                    model=model,
                    schema_name=schema_name,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    usage=_extract_usage(response_payload["raw_response"]),
                    duration_ms=duration_ms,
                    attempt=effective_attempt,
                    timeout_seconds=effective_timeout,
                    payload_bytes=payload_bytes,
                    context_payload=context_payload,
                    estimated_input_tokens=estimated_input_tokens,
                    schema_bytes=schema_bytes,
                    max_output_tokens=max_output_tokens,
                    profile_snapshot=profile_snapshot,
                    guardrail_warnings=guardrail_warnings,
                    response_id=response_payload.get("response_id"),
                    response_status=response_payload.get("response_status"),
                    incomplete_details=response_payload.get("incomplete_details"),
                    timeout_source=response_payload.get("timeout_source"),
                    poll_count=int(response_payload.get("poll_count", 0) or 0),
                    cancel_requested=bool(
                        response_payload.get("cancel_requested", False)
                    ),
                )
                attempts.append(result)
                if attempt_finished is not None:
                    attempt_finished(result)
                return StructuredOutputPassExecution(
                    final_result=result,
                    attempts=attempts,
                )
            except Exception as exc:
                duration_ms = int((time.perf_counter() - started_at) * 1000)
                error_code, retryable, error_type, failure_kind = _classify_exception(
                    exc
                )
                error_payload = _serialize_exception(exc)
                error_response = _build_error_raw_response(error_payload)
                error_metadata = _response_metadata_from_error_payload(error_payload)
                result = StructuredOutputPassResult(
                    parsed=None,
                    raw_response=error_response,
                    request_payload=request_payload,
                    output_text="",
                    schema_snapshot=schema_snapshot,
                    model=model,
                    schema_name=schema_name,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    usage=_extract_usage(error_payload),
                    duration_ms=duration_ms,
                    status="failed",
                    error_payload=error_payload,
                    attempt=effective_attempt,
                    timeout_seconds=effective_timeout,
                    payload_bytes=payload_bytes,
                    error_code=error_code,
                    error_type=error_type,
                    failure_kind=failure_kind,
                    retryable=retryable,
                    retry_reason=_retry_reason(
                        error_code=error_code,
                        retryable=retryable,
                        attempt=attempt,
                        max_attempts=max_attempts,
                    ),
                    context_payload=context_payload,
                    estimated_input_tokens=estimated_input_tokens,
                    schema_bytes=schema_bytes,
                    max_output_tokens=max_output_tokens,
                    profile_snapshot=profile_snapshot,
                    guardrail_warnings=guardrail_warnings,
                    response_id=error_metadata["response_id"],
                    response_status=error_metadata["response_status"],
                    incomplete_details=error_metadata["incomplete_details"],
                    timeout_source=error_metadata["timeout_source"],
                    poll_count=error_metadata["poll_count"],
                    cancel_requested=error_metadata["cancel_requested"],
                )
                attempts.append(result)
                if attempt_finished is not None:
                    attempt_finished(result)
                if not retryable or attempt >= max_attempts:
                    raise StructuredOutputPassError(attempts) from exc

        raise AssertionError("OpenAI structured output retry loop terminated unexpectedly.")

    def _invoke_structured_response(
        self,
        *,
        model: str,
        reasoning_effort: str,
        schema_name: str,
        schema: type[BaseModel],
        schema_snapshot: dict[str, Any],
        system_prompt: str,
        user_prompt: str,
        store: bool,
        timeout_seconds: float,
        max_output_tokens: int | None,
        profile_snapshot: dict[str, Any] | None,
        inflight_progress_callback: Callable[[Any], None] | None = None,
    ) -> dict[str, Any]:
        if _should_use_background_lifecycle(profile_snapshot):
            return self._invoke_background_structured_response(
                model=model,
                reasoning_effort=reasoning_effort,
                schema_name=schema_name,
                schema=schema,
                schema_snapshot=schema_snapshot,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                timeout_seconds=timeout_seconds,
                max_output_tokens=max_output_tokens,
                inflight_progress_callback=inflight_progress_callback,
            )
        request_kwargs: dict[str, Any] = {
            "model": model,
            "reasoning": {"effort": reasoning_effort},
            "instructions": system_prompt,
            "input": user_prompt,
            "text_format": schema,
            "store": store,
            "timeout": timeout_seconds,
        }
        if max_output_tokens is not None:
            request_kwargs["max_output_tokens"] = max_output_tokens
        return _parse_response_payload(self._client.responses.parse(**request_kwargs))

    def _invoke_background_structured_response(
        self,
        *,
        model: str,
        reasoning_effort: str,
        schema_name: str,
        schema: type[BaseModel],
        schema_snapshot: dict[str, Any],
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float,
        max_output_tokens: int | None,
        inflight_progress_callback: Callable[..., None] | None = None,
    ) -> dict[str, Any]:
        request_kwargs: dict[str, Any] = {
            "model": model,
            "reasoning": {"effort": reasoning_effort},
            "instructions": system_prompt,
            "input": user_prompt,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "schema": schema_snapshot,
                    "strict": True,
                }
            },
            "background": True,
            "store": True,
            "timeout": timeout_seconds,
        }
        if max_output_tokens is not None:
            request_kwargs["max_output_tokens"] = max_output_tokens
        response = self._client.responses.create(**request_kwargs)
        if inflight_progress_callback is not None:
            inflight_progress_callback(
                response,
                poll_count=0,
                cancel_requested=False,
            )
        poll_count = 0
        deadline = time.perf_counter() + max(timeout_seconds, 0.001)
        while getattr(response, "status", None) in {"queued", "in_progress"}:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                cancel_requested = False
                cancel_response: Any | None = response
                try:
                    cancel_response = self._client.responses.cancel(response.id)
                    cancel_requested = True
                except Exception:
                    cancel_response = response
                if inflight_progress_callback is not None:
                    inflight_progress_callback(
                        cancel_response,
                        poll_count=poll_count,
                        cancel_requested=cancel_requested,
                    )
                raise _BackgroundResponseTimeoutError(
                    timeout_seconds,
                    response=cancel_response,
                    poll_count=poll_count,
                    cancel_requested=cancel_requested,
                )
            time.sleep(min(BACKGROUND_POLL_INTERVAL_SECONDS, remaining))
            response = self._client.responses.retrieve(response.id)
            poll_count += 1
            if inflight_progress_callback is not None:
                inflight_progress_callback(
                    response,
                    poll_count=poll_count,
                    cancel_requested=False,
                )
        response_payload = _parse_background_response_payload(response, schema=schema)
        response_payload["poll_count"] = poll_count
        response_payload["cancel_requested"] = False
        return response_payload


def _extract_usage(response_payload: dict[str, Any]) -> dict[str, Any] | None:
    usage = response_payload.get("usage")
    if isinstance(usage, dict):
        return usage
    return None


def _serialize_response(
    response: Any,
    *,
    output_text: str,
    parsed: dict[str, Any],
) -> dict[str, Any]:
    return {
        "id": getattr(response, "id", None),
        "response_id": getattr(response, "id", None),
        "status": getattr(response, "status", None),
        "model": getattr(response, "model", None),
        "output_text": output_text,
        "usage": _dump_json_value(getattr(response, "usage", None)) or {},
        "output_parsed": parsed,
        "error": _dump_json_value(getattr(response, "error", None)),
        "incomplete_details": _dump_json_value(
            getattr(response, "incomplete_details", None)
        ),
        "output": _dump_json_value(getattr(response, "output", None)) or [],
    }


def _dump_json_value(payload: Any) -> Any:
    if payload is None:
        return None
    if isinstance(payload, BaseModel):
        return _safe_model_dump(payload)
    if isinstance(payload, dict):
        return {
            str(key): _dump_json_value(value) for key, value in payload.items()
        }
    if isinstance(payload, list):
        return [_dump_json_value(value) for value in payload]
    if isinstance(payload, tuple):
        return [_dump_json_value(value) for value in payload]
    if hasattr(payload, "model_dump"):
        return _dump_json_value(_safe_model_dump(payload))
    if isinstance(payload, (str, int, float, bool)):
        return payload
    if hasattr(payload, "__dict__"):
        return _dump_json_value(vars(payload))
    return payload


def _safe_model_dump(payload: Any) -> Any:
    model_dump = getattr(payload, "model_dump")
    try:
        return model_dump(mode="json", by_alias=True, warnings=False)
    except TypeError:
        return model_dump(mode="json", by_alias=True)


def _dump_payload(payload: Any) -> dict[str, Any] | None:
    dumped = _dump_json_value(payload)
    if isinstance(dumped, dict):
        return dumped
    return None


def _serialize_exception(exc: Exception) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": {
            "type": exc.__class__.__name__,
            "message": str(exc),
        }
    }
    for attribute in (
        "status_code",
        "code",
        "request_id",
        "timeout_source",
        "response_id",
        "response_status",
        "poll_count",
        "cancel_requested",
        "refusal_message",
    ):
        value = getattr(exc, attribute, None)
        if value is not None:
            payload["error"][attribute] = value
    incomplete_details = getattr(exc, "incomplete_details", None)
    if incomplete_details is not None:
        payload["error"]["incomplete_details"] = _dump_json_value(incomplete_details)
    body = getattr(exc, "body", None)
    if body is not None:
        payload["error"]["body"] = _dump_json_value(body)
    response = getattr(exc, "response", None)
    dumped_response = _dump_json_value(response)
    if dumped_response is not None:
        payload["response"] = dumped_response
    elif payload["error"].get("response_id") or payload["error"].get("response_status"):
        payload["response"] = {
            "id": payload["error"].get("response_id"),
            "response_id": payload["error"].get("response_id"),
            "status": payload["error"].get("response_status"),
            "incomplete_details": payload["error"].get("incomplete_details"),
        }
    return payload


def _classify_exception(exc: Exception) -> tuple[str, bool, str, str]:
    if isinstance(exc, LLMModelLimitError):
        return (
            LLMModelLimitError.error_code,
            False,
            exc.__class__.__name__,
            "model_limit",
        )
    if isinstance(exc, LLMQualityError):
        return (
            LLMQualityError.error_code,
            False,
            exc.__class__.__name__,
            "working_limit",
        )
    if isinstance(exc, _ResponseIncompleteError):
        return (
            LLMIncompleteError.error_code,
            False,
            exc.__class__.__name__,
            "response_incomplete",
        )
    if isinstance(exc, _ResponseRefusalError):
        return (
            LLMRefusalError.error_code,
            False,
            exc.__class__.__name__,
            "response_refusal",
        )
    if isinstance(exc, _BackgroundResponseTimeoutError):
        return (
            LLMTimeoutError.error_code,
            False,
            exc.__class__.__name__,
            "timeout_background",
        )
    if isinstance(exc, LLMRequestError):
        return (
            LLMRequestError.error_code,
            False,
            exc.__class__.__name__,
            "request_invalid",
        )
    if isinstance(exc, (LLMSchemaError, PydanticValidationError, APIResponseValidationError)):
        return (
            LLMSchemaError.error_code,
            False,
            exc.__class__.__name__,
            LLMSchemaError.error_code,
        )
    if isinstance(exc, APITimeoutError):
        return (
            LLMTimeoutError.error_code,
            False,
            APITimeoutError.__name__,
            "timeout_sdk",
        )
    if isinstance(exc, RateLimitError):
        return (
            LLMRateLimitError.error_code,
            True,
            RateLimitError.__name__,
            LLMRateLimitError.error_code,
        )
    if isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        return (
            LLMAuthError.error_code,
            False,
            exc.__class__.__name__,
            LLMAuthError.error_code,
        )
    if isinstance(exc, InternalServerError):
        return (
            LLMServiceError.error_code,
            True,
            InternalServerError.__name__,
            LLMServiceError.error_code,
        )
    if isinstance(exc, APIConnectionError):
        return (
            LLMTransportError.error_code,
            True,
            APIConnectionError.__name__,
            LLMTransportError.error_code,
        )
    if isinstance(exc, BadRequestError):
        return (
            LLMRequestError.error_code,
            False,
            BadRequestError.__name__,
            "request_invalid",
        )
    if isinstance(exc, APIStatusError):
        status_code = int(getattr(exc, "status_code", 0) or 0)
        if status_code == 429:
            return (
                LLMRateLimitError.error_code,
                True,
                RateLimitError.__name__,
                LLMRateLimitError.error_code,
            )
        if status_code in {401, 403}:
            return (
                LLMAuthError.error_code,
                False,
                exc.__class__.__name__,
                LLMAuthError.error_code,
            )
        if status_code >= 500:
            return (
                LLMServiceError.error_code,
                True,
                exc.__class__.__name__,
                LLMServiceError.error_code,
            )
        return (
            LLMRequestError.error_code,
            False,
            exc.__class__.__name__,
            "request_invalid",
        )
    if isinstance(exc, OpenAIError):
        return (
            LLMServiceError.error_code,
            False,
            exc.__class__.__name__,
            LLMServiceError.error_code,
        )
    return (
        LLMServiceError.error_code,
        False,
        exc.__class__.__name__,
        LLMServiceError.error_code,
    )


def _parse_response_payload(response: Any) -> dict[str, Any]:
    refusal_message = _extract_refusal_message(response)
    if refusal_message is not None:
        raise _ResponseRefusalError(response, refusal_message)
    status = getattr(response, "status", None)
    if status == "incomplete":
        raise _ResponseIncompleteError(response)
    if status == "failed":
        raise _ResponseFailedError(response)
    parsed = _dump_payload(getattr(response, "output_parsed", None))
    if not isinstance(parsed, dict):
        raise _StructuredOutputValidationError(
            "OpenAI response does not contain parsed structured output.",
            response=response,
        )
    output_text = getattr(response, "output_text", "") or json.dumps(
        parsed,
        ensure_ascii=False,
    )
    raw_response = _serialize_response(
        response,
        output_text=output_text,
        parsed=parsed,
    )
    return {
        "parsed": parsed,
        "output_text": output_text,
        "raw_response": raw_response,
        "response_id": getattr(response, "id", None),
        "response_status": getattr(response, "status", None),
        "incomplete_details": _dump_payload(
            getattr(response, "incomplete_details", None)
        ),
        "timeout_source": None,
        "poll_count": 0,
        "cancel_requested": False,
    }


def _parse_background_response_payload(
    response: Any,
    *,
    schema: type[BaseModel],
) -> dict[str, Any]:
    refusal_message = _extract_refusal_message(response)
    if refusal_message is not None:
        raise _ResponseRefusalError(response, refusal_message)
    status = getattr(response, "status", None)
    if status == "incomplete":
        raise _ResponseIncompleteError(response)
    if status == "failed":
        raise _ResponseFailedError(response)
    output_text = getattr(response, "output_text", "")
    if not isinstance(output_text, str) or not output_text.strip():
        raise _StructuredOutputValidationError(
            "OpenAI background response completed without output_text.",
            response=response,
        )
    try:
        parsed_model = schema.model_validate_json(output_text)
    except PydanticValidationError as exc:
        raise _StructuredOutputValidationError(
            f"Structured output validation failed: {exc}",
            response=response,
        ) from exc
    parsed = parsed_model.model_dump(mode="json", by_alias=True)
    raw_response = _serialize_response(
        response,
        output_text=output_text,
        parsed=parsed,
    )
    return {
        "parsed": parsed,
        "output_text": output_text,
        "raw_response": raw_response,
        "response_id": getattr(response, "id", None),
        "response_status": getattr(response, "status", None),
        "incomplete_details": _dump_payload(
            getattr(response, "incomplete_details", None)
        ),
        "timeout_source": None,
    }


def _extract_refusal_message(response: Any) -> str | None:
    output_payload = _dump_json_value(getattr(response, "output", None))
    stack: list[Any] = [output_payload]
    while stack:
        current = stack.pop()
        if isinstance(current, list):
            stack.extend(reversed(current))
            continue
        if not isinstance(current, dict):
            continue
        if current.get("type") == "refusal":
            for key in ("refusal", "text", "summary"):
                value = current.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        for nested_key in ("content", "output", "items"):
            nested_value = current.get(nested_key)
            if nested_value is not None:
                stack.append(nested_value)
    return None


def _build_request_payload(
    *,
    model: str,
    reasoning_effort: str,
    schema_name: str,
    schema: type[BaseModel],
    schema_snapshot: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    store: bool,
    timeout_seconds: float,
    max_retries: int,
    max_output_tokens: int | None,
    profile_snapshot: dict[str, Any] | None,
    use_background_lifecycle: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "api_mode": "responses.create" if use_background_lifecycle else "responses.parse",
        "model": model,
        "reasoning": {"effort": reasoning_effort},
        "instructions": system_prompt,
        "input": user_prompt,
        "store": True if use_background_lifecycle else store,
        "timeout": timeout_seconds,
        "max_retries": max_retries,
        "schema_name": schema_name,
        "profile": profile_snapshot or {},
    }
    if max_output_tokens is not None:
        payload["max_output_tokens"] = max_output_tokens
    if use_background_lifecycle:
        payload["background"] = True
        payload["text"] = {
            "format": {
                "type": "json_schema",
                "name": schema_name,
                "schema": schema_snapshot,
                "strict": True,
            }
        }
    else:
        payload["background"] = False
        payload["text_format"] = {
            "type": "pydantic",
            "name": schema_name,
            "model": schema.__name__,
        }
    return payload


def _should_use_background_lifecycle(
    profile_snapshot: dict[str, Any] | None,
) -> bool:
    if not isinstance(profile_snapshot, dict):
        return False
    pass_name = profile_snapshot.get("pass_name")
    return isinstance(pass_name, str) and pass_name in BACKGROUND_RESPONSE_PASSES


def _build_error_raw_response(error_payload: dict[str, Any]) -> dict[str, Any]:
    response_payload = error_payload.get("response")
    if isinstance(response_payload, dict):
        payload = copy.deepcopy(response_payload)
    else:
        payload = {}
    payload["error"] = _dump_json_value(error_payload.get("error")) or {}
    return payload


def _response_metadata_from_error_payload(error_payload: dict[str, Any]) -> dict[str, Any]:
    response_payload = error_payload.get("response")
    response = response_payload if isinstance(response_payload, dict) else {}
    error = error_payload.get("error")
    error_dict = error if isinstance(error, dict) else {}
    return {
        "response_id": response.get("id")
        or response.get("response_id")
        or error_dict.get("response_id"),
        "response_status": response.get("status") or error_dict.get("response_status"),
        "incomplete_details": response.get("incomplete_details")
        or error_dict.get("incomplete_details"),
        "timeout_source": error_dict.get("timeout_source"),
        "poll_count": int(error_dict.get("poll_count", 0) or 0),
        "cancel_requested": bool(error_dict.get("cancel_requested", False)),
    }


def _to_openai_strict_json_schema(schema: type[BaseModel]) -> dict[str, Any]:
    return _ensure_openai_strict_json_schema(schema.model_json_schema())


def _ensure_openai_strict_json_schema(payload: dict[str, Any]) -> dict[str, Any]:
    root = copy.deepcopy(payload)
    _normalize_openai_json_schema(root, root=root)
    return root


def _normalize_openai_json_schema(
    payload: Any,
    *,
    root: dict[str, Any],
) -> None:
    if isinstance(payload, list):
        for item in payload:
            _normalize_openai_json_schema(item, root=root)
        return
    if not isinstance(payload, dict):
        return

    if payload.get("default") is None:
        payload.pop("default", None)

    ref = payload.get("$ref")
    if isinstance(ref, str) and len(payload) > 1:
        resolved = _resolve_openai_json_schema_ref(root, ref)
        if resolved is not None:
            merged = copy.deepcopy(resolved)
            for key, value in payload.items():
                if key == "$ref":
                    continue
                merged[key] = value
            payload.clear()
            payload.update(merged)

    for key in ("$defs", "definitions"):
        definitions = payload.get(key)
        if isinstance(definitions, dict):
            for value in definitions.values():
                _normalize_openai_json_schema(value, root=root)

    properties = payload.get("properties")
    if isinstance(properties, dict):
        payload.setdefault("type", "object")
        payload["additionalProperties"] = False
        payload["required"] = list(properties.keys())
        for value in properties.values():
            _normalize_openai_json_schema(value, root=root)

    items = payload.get("items")
    if items is not None:
        _normalize_openai_json_schema(items, root=root)

    for key in ("anyOf", "allOf", "oneOf"):
        branch = payload.get(key)
        if isinstance(branch, list):
            for item in branch:
                _normalize_openai_json_schema(item, root=root)


def _resolve_openai_json_schema_ref(
    root: dict[str, Any],
    ref: str,
) -> dict[str, Any] | None:
    if not ref.startswith("#/"):
        return None
    current: Any = root
    for segment in ref[2:].split("/"):
        part = segment.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    if isinstance(current, dict):
        return current
    return None


def _retry_reason(
    *,
    error_code: str,
    retryable: bool,
    attempt: int,
    max_attempts: int,
) -> str | None:
    if not retryable:
        return "policy.non_retryable"
    if attempt >= max_attempts:
        return "policy.retry_limit_exhausted"
    return f"policy.retryable:{error_code}"


def _error_message(payload: dict[str, Any] | None) -> str:
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    message = error.get("message")
    if isinstance(message, str) and message:
        return message
    return "OpenAI structured output request failed."


def _json_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def _estimate_input_tokens(
    system_prompt: str,
    user_prompt: str,
    context_payload: dict[str, Any] | None,
) -> int:
    context_text = ""
    if context_payload is not None:
        context_text = json.dumps(
            context_payload,
            sort_keys=True,
            ensure_ascii=False,
        )
    total_bytes = len(system_prompt.encode("utf-8"))
    total_bytes += len(user_prompt.encode("utf-8"))
    total_bytes += len(context_text.encode("utf-8"))
    return max(1, total_bytes // 4)


def _evaluate_budget_guardrails(
    *,
    payload_bytes: int,
    schema_bytes: int,
    estimated_input_tokens: int,
    max_output_tokens: int | None,
    thresholds: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    warnings: list[dict[str, Any]] = []
    failure: dict[str, Any] | None = None
    budget_source = str(thresholds.get("budget_source") or "standard")
    model_input_token_cap = thresholds.get("model_max_input_tokens")
    model_output_token_cap = thresholds.get("model_max_output_tokens")
    working_output_token_cap = thresholds.get("working_max_output_tokens")

    if model_input_token_cap is not None and estimated_input_tokens > model_input_token_cap:
        return warnings, _build_guardrail_failure(
            metric="estimated_input_tokens",
            value=estimated_input_tokens,
            threshold=model_input_token_cap,
            error_code=LLMModelLimitError.error_code,
            error_type="ModelLimitError",
            failure_kind="model_limit",
            message=(
                "OpenAI request exceeds model input token ceiling: "
                f"{estimated_input_tokens} > {model_input_token_cap}."
            ),
        )

    if (
        model_output_token_cap is not None
        and max_output_tokens is not None
        and max_output_tokens > model_output_token_cap
    ):
        return warnings, _build_guardrail_failure(
            metric="max_output_tokens",
            value=max_output_tokens,
            threshold=model_output_token_cap,
            error_code=LLMModelLimitError.error_code,
            error_type="ModelLimitError",
            failure_kind="model_limit",
            message=(
                "OpenAI request exceeds model output token ceiling: "
                f"{max_output_tokens} > {model_output_token_cap}."
            ),
        )

    if (
        working_output_token_cap is not None
        and max_output_tokens is not None
        and max_output_tokens > working_output_token_cap
    ):
        return warnings, _build_guardrail_failure(
            metric="max_output_tokens",
            value=max_output_tokens,
            threshold=working_output_token_cap,
            error_code=LLMQualityError.error_code,
            error_type="WorkingLimitError",
            failure_kind="working_limit",
            message=(
                "OpenAI request exceeds working output token limit: "
                f"{max_output_tokens} > {working_output_token_cap}."
            ),
        )

    metrics = {
        "payload_bytes": payload_bytes,
        "schema_bytes": schema_bytes,
        "estimated_input_tokens": estimated_input_tokens,
    }
    for metric_name, metric_value in metrics.items():
        warn_threshold = thresholds.get(f"warn_{metric_name}")
        fail_threshold = thresholds.get(f"fail_{metric_name}")
        if fail_threshold is not None and metric_value > fail_threshold:
            if budget_source == "token_first" and metric_name == "estimated_input_tokens":
                failure = _build_guardrail_failure(
                    metric=metric_name,
                    value=metric_value,
                    threshold=fail_threshold,
                    error_code=LLMQualityError.error_code,
                    error_type="WorkingLimitError",
                    failure_kind="working_limit",
                    message=(
                        "OpenAI request exceeds working input token limit: "
                        f"{metric_value} > {fail_threshold}."
                    ),
                )
            else:
                failure = _build_guardrail_failure(
                    metric=metric_name,
                    value=metric_value,
                    threshold=fail_threshold,
                    error_code=LLMQualityError.error_code,
                    error_type="BudgetGuardrailError",
                    failure_kind="budget_guardrail",
                    message=(
                        f"OpenAI request exceeds fail-fast guardrail for {metric_name}: "
                        f"{metric_value} > {fail_threshold}."
                    ),
                )
            break
        if warn_threshold is not None and metric_value > warn_threshold:
            warning = {
                "metric": metric_name,
                "value": metric_value,
                "threshold": warn_threshold,
            }
            if budget_source == "token_first" and metric_name == "estimated_input_tokens":
                warning["limit_scope"] = "working"
            warnings.append(warning)
    return warnings, failure


def _build_guardrail_failure(
    *,
    metric: str,
    value: int,
    threshold: int,
    error_code: str,
    error_type: str,
    failure_kind: str,
    message: str,
) -> dict[str, Any]:
    return {
        "metric": metric,
        "value": value,
        "threshold": threshold,
        "message": message,
        "error_code": error_code,
        "error_type": error_type,
        "failure_kind": failure_kind,
    }
