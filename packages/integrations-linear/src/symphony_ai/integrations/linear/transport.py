from __future__ import annotations

import json
import random
import re
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

import certifi

from symphony_ai.shared.errors import (
    LinearGraphQLError,
    LinearTransportError,
    Spec2LinearError,
)

GraphQLTransport = Callable[[str, dict[str, Any]], dict[str, Any]]


class LinearGraphQLClient:
    def __init__(
        self,
        api_key: str,
        endpoint: str = "https://api.linear.app/graphql",
        timeout_seconds: float = 30.0,
        max_retries: int = 1,
        min_request_interval_seconds: float = 0.0,
        usage_limit_cooldown_seconds: int = 60,
        usage_limit_retries: int = 0,
        transport: GraphQLTransport | None = None,
        sleep: Callable[[float], None] | None = None,
        monotonic: Callable[[], float] | None = None,
        jitter: Callable[[], float] | None = None,
        diagnostics_limit: int = 10,
    ) -> None:
        if not api_key:
            raise Spec2LinearError("LINEAR_API_KEY is required for Linear provisioning.")
        self._api_key = api_key
        self._endpoint = endpoint
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._min_request_interval_seconds = max(min_request_interval_seconds, 0.0)
        self._usage_limit_cooldown_seconds = max(usage_limit_cooldown_seconds, 0)
        self._usage_limit_retries = max(usage_limit_retries, 0)
        self._transport = transport or self._default_transport
        self._sleep = sleep or time.sleep
        self._monotonic = monotonic or time.monotonic
        self._jitter = jitter or random.random
        self._uses_default_transport = transport is None
        self._diagnostics_limit = max(diagnostics_limit, 1)
        self._last_request_started_at: float | None = None
        self._execute_calls = 0
        self._transport_attempts = 0
        self._http_retries = 0
        self._graphql_usage_limit_retries = 0
        self._paced_sleep_seconds = 0.0
        self._cooldown_sleep_seconds = 0.0
        self._recent_diagnostics: list[dict[str, Any]] = []

    def execute(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._execute_calls += 1
        attempt = 0
        operation = _extract_operation_metadata(query)
        while True:
            payload = self._request_payload(query, variables or {})
            errors = payload.get("errors")
            if errors:
                messages = ", ".join(
                    str(item.get("message", "unknown error")) for item in errors
                )
                diagnostic = {
                    **operation,
                    "category": (
                        "usage_limit" if _is_usage_limit_message(messages) else "graphql"
                    ),
                    "retryable": _is_usage_limit_message(messages),
                    "attempt": attempt + 1,
                    "messages": [
                        str(item.get("message", "unknown error")) for item in errors
                    ],
                    "raw_response_excerpt": _truncate_response_excerpt(payload),
                }
                self._record_diagnostic(diagnostic)
                if (
                    _is_usage_limit_message(messages)
                    and attempt < self._usage_limit_retries
                ):
                    attempt += 1
                    self._graphql_usage_limit_retries += 1
                    self._sleep_for(
                        float(self._usage_limit_cooldown_seconds),
                        reason="cooldown",
                    )
                    continue
                raise LinearGraphQLError(
                    f"Linear GraphQL error: {messages}",
                    details=diagnostic,
                )
            data = payload.get("data")
            if not isinstance(data, dict):
                diagnostic = {
                    **operation,
                    "category": "graphql_payload",
                    "retryable": False,
                    "attempt": attempt + 1,
                    "messages": ["Linear GraphQL response does not contain data."],
                    "raw_response_excerpt": _truncate_response_excerpt(payload),
                }
                self._record_diagnostic(diagnostic)
                raise LinearGraphQLError(
                    "Linear GraphQL response does not contain data.",
                    details=diagnostic,
                )
            return data

    def stats(self) -> dict[str, Any]:
        return {
            "execute_calls": self._execute_calls,
            "transport_attempts": self._transport_attempts,
            "http_retries": self._http_retries,
            "graphql_usage_limit_retries": self._graphql_usage_limit_retries,
            "min_request_interval_seconds": self._min_request_interval_seconds,
            "usage_limit_cooldown_seconds": self._usage_limit_cooldown_seconds,
            "usage_limit_retries": self._usage_limit_retries,
            "paced_sleep_seconds": round(self._paced_sleep_seconds, 6),
            "cooldown_sleep_seconds": round(self._cooldown_sleep_seconds, 6),
            "recent_diagnostics": list(self._recent_diagnostics),
        }

    def _request_payload(
        self,
        query: str,
        variables: dict[str, Any],
    ) -> dict[str, Any]:
        if self._uses_default_transport:
            return self._default_transport(query, variables)
        self._apply_pacing()
        self._transport_attempts += 1
        return self._transport(query, variables)

    def _apply_pacing(self) -> None:
        now = self._monotonic()
        if (
            self._min_request_interval_seconds > 0
            and self._last_request_started_at is not None
        ):
            elapsed = now - self._last_request_started_at
            remaining = self._min_request_interval_seconds - elapsed
            if remaining > 0:
                self._sleep_for(remaining, reason="pacing")
                now = self._monotonic()
        self._last_request_started_at = now

    def _sleep_for(self, seconds: float, *, reason: str) -> None:
        if seconds <= 0:
            return
        if reason == "pacing":
            self._paced_sleep_seconds += seconds
        elif reason == "cooldown":
            self._cooldown_sleep_seconds += seconds
        self._sleep(seconds)

    def _default_transport(
        self,
        query: str,
        variables: dict[str, Any],
    ) -> dict[str, Any]:
        attempt = 0
        last_error: Exception | None = None
        last_diagnostic: dict[str, Any] | None = None
        operation = _extract_operation_metadata(query)
        while attempt < max(self._max_retries, 1):
            attempt += 1
            self._apply_pacing()
            self._transport_attempts += 1
            request = urllib.request.Request(
                self._endpoint,
                data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": self._api_key,
                    "User-Agent": "spec2linear/0.1.0",
                },
                method="POST",
            )
            context = ssl.create_default_context(cafile=certifi.where())
            try:
                with urllib.request.urlopen(
                    request,
                    context=context,
                    timeout=self._timeout_seconds,
                ) as response:
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                retryable = exc.code in {429, 500, 502, 503, 504}
                last_diagnostic = {
                    **operation,
                    "category": "http",
                    "retryable": retryable,
                    "attempt": attempt,
                    "status_code": exc.code,
                    "messages": [str(exc)],
                    "raw_response_excerpt": _truncate_response_excerpt(body),
                }
                self._record_diagnostic(last_diagnostic)
                if exc.code in {429, 500, 502, 503, 504} and attempt < self._max_retries:
                    self._http_retries += 1
                    self._sleep_for(self._backoff_delay(attempt), reason="pacing")
                    last_error = exc
                    continue
                raise LinearTransportError(
                    f"Linear GraphQL HTTP {exc.code}: {body}",
                    details=last_diagnostic,
                ) from exc
            except urllib.error.URLError as exc:
                last_diagnostic = {
                    **operation,
                    "category": "transport",
                    "retryable": attempt < self._max_retries,
                    "attempt": attempt,
                    "messages": [str(exc)],
                    "raw_response_excerpt": "",
                }
                self._record_diagnostic(last_diagnostic)
                if attempt < self._max_retries:
                    self._http_retries += 1
                    self._sleep_for(self._backoff_delay(attempt), reason="pacing")
                    last_error = exc
                    continue
                raise LinearTransportError(
                    f"Linear GraphQL transport error: {exc}",
                    details=last_diagnostic,
                ) from exc
        raise LinearTransportError(
            f"Linear GraphQL transport error: {last_error}",
            details=last_diagnostic or {},
        )

    def _backoff_delay(self, attempt: int) -> float:
        base_delay = min(0.25 * attempt, 2.0)
        jitter = self._jitter() * min(0.25, base_delay / 2 if base_delay else 0.0)
        return base_delay + jitter

    def _record_diagnostic(self, diagnostic: dict[str, Any]) -> None:
        self._recent_diagnostics.append(diagnostic)
        if len(self._recent_diagnostics) > self._diagnostics_limit:
            self._recent_diagnostics = self._recent_diagnostics[-self._diagnostics_limit :]


def _is_usage_limit_message(message: str) -> bool:
    lowered = message.lower()
    return "usage limit exceeded" in lowered or "rate limit" in lowered


def _extract_operation_metadata(query: str) -> dict[str, str]:
    match = re.search(
        r"\b(?P<kind>query|mutation)\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)",
        query,
    )
    if not match:
        return {
            "operation_kind": "unknown",
            "operation_name": "anonymous",
        }
    return {
        "operation_kind": str(match.group("kind")),
        "operation_name": str(match.group("name")),
    }


def _truncate_response_excerpt(payload: Any, *, limit: int = 600) -> str:
    if isinstance(payload, str):
        text = payload
    else:
        try:
            text = json.dumps(payload, ensure_ascii=True, sort_keys=True)
        except TypeError:
            text = str(payload)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."
