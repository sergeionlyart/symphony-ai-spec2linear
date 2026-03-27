from __future__ import annotations

from typing import Any

from .transport import LinearGraphQLClient


DEFAULT_PAGE_SIZE = 100


def fetch_paginated_root_connection(
    client: LinearGraphQLClient,
    query: str,
    *,
    root_key: str,
    connection_key: str,
    variables: dict[str, Any],
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any] | None:
    after: str | None = None
    merged_root: dict[str, Any] | None = None
    nodes: list[dict[str, Any]] = []

    while True:
        payload = client.execute(
            query,
            {
                **variables,
                "first": page_size,
                "after": after,
            },
        )
        root = payload.get(root_key)
        if not isinstance(root, dict):
            return None
        if merged_root is None:
            merged_root = {
                key: value for key, value in root.items() if key != connection_key
            }
        connection = root.get(connection_key)
        if not isinstance(connection, dict):
            break
        nodes.extend(
            node
            for node in connection.get("nodes", [])
            if isinstance(node, dict)
        )
        page_info = connection.get("pageInfo")
        if not isinstance(page_info, dict) or not bool(page_info.get("hasNextPage")):
            break
        next_cursor = page_info.get("endCursor")
        if not isinstance(next_cursor, str) or not next_cursor.strip():
            break
        after = next_cursor

    if merged_root is None:
        return None
    merged_root[connection_key] = {"nodes": nodes}
    return merged_root
