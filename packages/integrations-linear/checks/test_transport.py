from __future__ import annotations

import urllib.error

import pytest

from symphony_ai.integrations.linear.resolver import attach_metadata, parse_metadata
from symphony_ai.integrations.linear.pagination import fetch_paginated_root_connection
from symphony_ai.integrations.linear.transport import LinearGraphQLClient
from symphony_ai.shared.errors import LinearGraphQLError, LinearTransportError


def test_graphql_client_returns_data_from_transport() -> None:
    client = LinearGraphQLClient(
        api_key="token",
        transport=lambda query, variables: {
            "data": {"echo": {"query": query, "variables": variables}}
        },
    )

    payload = client.execute("query Ping { ping }", {"value": 1})

    assert payload["echo"]["query"] == "query Ping { ping }"
    assert payload["echo"]["variables"] == {"value": 1}


def test_graphql_client_raises_on_graphql_errors() -> None:
    client = LinearGraphQLClient(
        api_key="token",
        transport=lambda query, variables: {
            "errors": [{"message": "bad request"}],
            "data": None,
        },
    )

    with pytest.raises(LinearGraphQLError) as exc_info:
        client.execute("query Broken { broken }")

    assert exc_info.value.details["operation_name"] == "Broken"
    assert exc_info.value.details["category"] == "graphql"
    assert client.stats()["recent_diagnostics"][0]["operation_name"] == "Broken"


def test_graphql_client_retries_usage_limit_errors() -> None:
    payloads = iter(
        [
            {"errors": [{"message": "usage limit exceeded"}], "data": None},
            {"data": {"ok": True}},
        ]
    )
    slept: list[float] = []
    client = LinearGraphQLClient(
        api_key="token",
        usage_limit_cooldown_seconds=7,
        usage_limit_retries=1,
        transport=lambda query, variables: next(payloads),
        sleep=slept.append,
    )

    payload = client.execute("query Ping { ping }")

    assert payload == {"ok": True}
    assert slept == [7.0]
    assert client.stats()["graphql_usage_limit_retries"] == 1
    assert client.stats()["transport_attempts"] == 2


def test_graphql_client_raises_after_usage_limit_retries_are_exhausted() -> None:
    client = LinearGraphQLClient(
        api_key="token",
        usage_limit_cooldown_seconds=5,
        usage_limit_retries=1,
        transport=lambda query, variables: {
            "errors": [{"message": "rate limit exceeded"}],
            "data": None,
        },
        sleep=lambda seconds: None,
    )

    with pytest.raises(LinearGraphQLError, match="rate limit exceeded"):
        client.execute("query Ping { ping }")

    assert client.stats()["graphql_usage_limit_retries"] == 1
    assert client.stats()["transport_attempts"] == 2


def test_graphql_client_applies_pacing_between_execute_calls() -> None:
    clock = {"now": 100.0}
    slept: list[float] = []

    def _monotonic() -> float:
        return clock["now"]

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        clock["now"] += seconds

    client = LinearGraphQLClient(
        api_key="token",
        min_request_interval_seconds=1.0,
        transport=lambda query, variables: {"data": {"ok": True}},
        sleep=_sleep,
        monotonic=_monotonic,
    )

    client.execute("query Ping { ping }")
    clock["now"] += 0.2
    client.execute("query Pong { pong }")

    assert slept == pytest.approx([0.8])
    assert client.stats()["paced_sleep_seconds"] == pytest.approx(0.8)


def test_fetch_paginated_root_connection_merges_all_pages() -> None:
    payloads = iter(
        [
            {
                "data": {
                    "team": {
                        "id": "team-1",
                        "labels": {
                            "nodes": [{"id": "label-1", "name": "type/task"}],
                            "pageInfo": {
                                "hasNextPage": True,
                                "endCursor": "cursor-2",
                            },
                        },
                    }
                }
            },
            {
                "data": {
                    "team": {
                        "id": "team-1",
                        "labels": {
                            "nodes": [{"id": "label-2", "name": "area/platform"}],
                            "pageInfo": {
                                "hasNextPage": False,
                                "endCursor": None,
                            },
                        },
                    }
                }
            },
        ]
    )
    client = LinearGraphQLClient(
        api_key="token",
        transport=lambda query, variables: next(payloads),
    )

    payload = fetch_paginated_root_connection(
        client,
        "query TeamLabels($teamId: String!, $first: Int!, $after: String) { ... }",
        root_key="team",
        connection_key="labels",
        variables={"teamId": "team-1"},
    )

    assert payload == {
        "id": "team-1",
        "labels": {
            "nodes": [
                {"id": "label-1", "name": "type/task"},
                {"id": "label-2", "name": "area/platform"},
            ]
        },
    }


def test_graphql_client_raises_transport_error_for_url_failures(monkeypatch) -> None:
    client = LinearGraphQLClient(api_key="token", max_retries=1)

    def _raise_transport(*args, **kwargs):
        _ = (args, kwargs)
        raise urllib.error.URLError("boom")

    monkeypatch.setattr("urllib.request.urlopen", _raise_transport)

    with pytest.raises(LinearTransportError) as exc_info:
        client.execute("query Broken { broken }")

    assert exc_info.value.details["operation_name"] == "Broken"
    assert exc_info.value.details["category"] == "transport"


def test_graphql_client_captures_http_error_diagnostics(monkeypatch) -> None:
    client = LinearGraphQLClient(
        api_key="token",
        max_retries=1,
        jitter=lambda: 0.0,
    )

    class _FakeHTTPError(urllib.error.HTTPError):
        def __init__(self) -> None:
            super().__init__(
                url="https://api.linear.app/graphql",
                code=400,
                msg="bad request",
                hdrs=None,
                fp=None,
            )

        def read(self) -> bytes:
            return b'{"errors":[{"message":"query too complex"}]}'

    def _raise_http(*args, **kwargs):
        _ = (args, kwargs)
        raise _FakeHTTPError()

    monkeypatch.setattr("urllib.request.urlopen", _raise_http)

    with pytest.raises(LinearTransportError) as exc_info:
        client.execute("mutation ProjectCreate { projectCreate }")

    assert exc_info.value.details["operation_kind"] == "mutation"
    assert exc_info.value.details["operation_name"] == "ProjectCreate"
    assert exc_info.value.details["status_code"] == 400
    assert "query too complex" in exc_info.value.details["raw_response_excerpt"]


def test_metadata_roundtrip() -> None:
    markdown = attach_metadata(
        "# Title",
        {"entity": "issue", "temp_id": "TASK-01", "import_key": "spec2linear:test"},
    )

    metadata = parse_metadata(markdown)

    assert metadata["entity"] == "issue"
    assert metadata["temp_id"] == "TASK-01"
    assert metadata["import_key"] == "spec2linear:test"
